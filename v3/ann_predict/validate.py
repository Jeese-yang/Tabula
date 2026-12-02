"""预测输入校验 —— 新数据能不能喂给这个模型。

设计依据：README.md §三、设计文档 1.3。

两档：
- hard：阻断。缺必需列 / 空表 / 数值列不可转数值 / 未见类别占比过高。
  → 上层发 interrupt(kind=invalid_input) 让用户决定换文件还是强行继续。
- warn：放行但记录，写进结果文件的备注列。

★ 分布漂移检测几乎免费：scaler.pkl 里就存着训练集的 mean_/scale_
（= 训练集均值与标准差），不需额外落盘任何东西。

纯 pandas/numpy（无 torch、无 LLM），可独立单测。
"""
from __future__ import annotations

from v3.infra.i18n import t

import numpy as np
import pandas as pd
from loguru import logger

from .config import predict_config


def _issue(level: str, code: str, message: str, **detail) -> dict:
    """构造一条 ValidationIssue。"""
    return {"level": level, "code": code, "message": message, "detail": detail}


def validate_input(
    df: pd.DataFrame,
    record: dict,
    scaler=None,
    train_profile: dict | None = None,
) -> dict:
    """校验新数据能否用于该模型的预测。返回 ValidationResult。

    Args:
        df: 新数据（原始 Excel 读入，未做任何处理）
        record: 注册表里的 ModelRecord（提供 raw_numeric / raw_categorical / target_column）
        scaler: 训练时的 StandardScaler，用于分布漂移检测（None 则跳过该项）
        train_profile: 训练时的数据画像，用于缺失率对比（None 则跳过该项）

    Returns:
        ValidationResult：{ok, issues, n_rows, hard_count, warn_count}
        ok=False 时上层必须 interrupt，不能硬着头皮预测。
    """
    issues: list[dict] = []
    n_rows = len(df)

    # ---- 1. 空表（hard）----
    if n_rows == 0:
        issues.append(_issue("hard", "empty_data", t('predict.validate.the_dataset_is_empty_no_rows_to')))
        return _result(issues, n_rows)

    required_num = list(record.get("raw_numeric", []))
    required_cat = list(record.get("raw_categorical", []))
    required = required_num + required_cat
    cols = set(df.columns)

    # ---- 2. 必需列缺失（hard）----
    # 缺列不可补：模型的输入维度是固定的，缺一列就没法构造特征矩阵。
    missing = [c for c in required if c not in cols]
    if missing:
        issues.append(_issue(
            "hard", "missing_columns",
            t('predict.validate.missing_input_columns_required_by_the_model', v1=len(missing), v2=missing[:8])
            + ("…" if len(missing) > 8 else ""),
            missing=missing, required=required,
        ))
        # 缺列已是致命问题，后续逐列检查无意义，直接返回
        return _result(issues, n_rows)

    # ---- 3. 数值列不可转数值（hard）----
    # 训练时这些列是数值；新数据若同名列变成了文本（如"1,234"带千分位、"暂无"），
    # astype(float32) 会崩。这里提前查明并指出具体列与样例值，比让它在推理时崩有用得多。
    for col in required_num:
        s = df[col]
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s):
            continue
        coerced = pd.to_numeric(s, errors="coerce")
        # 原本非空但转换后变 NaN 的 = 真正无法解析的值
        bad_mask = coerced.isna() & s.notna()
        bad_ratio = float(bad_mask.mean())
        if bad_ratio > 0:
            samples = s[bad_mask].astype(str).unique()[:3].tolist()
            level = "hard" if bad_ratio > 0.5 else "warn"
            issues.append(_issue(
                level, "non_numeric",
                t('predict.validate.of_values_in_numeric_column_cannot_be', v1=col, v2=bad_ratio, v3=samples) + (t('predict.validate.prediction_is_unavailable') if level == "hard"
                                       else t('predict.validate.these_values_will_be_treated_as_missing')),
                column=col, bad_ratio=round(bad_ratio, 4), samples=samples,
            ))

    # ---- 4. 未见类别（warn，占比超阈值升 hard）----
    # 训练时 get_dummies 展开的 dummy 列名形如 "城市_北京"。新数据出现训练时没见过的
    # 取值（如"城市_西安"），reindex(fill_value=0) 后该行这一列的所有 dummy 全为 0，
    # 语义上等于"未知类别"——模型会给一个没有依据的预测。故占比高时必须拦。
    seen = {} if record.get("model_kind") == "catboost" else _seen_categories(record, required_cat)
    for col in required_cat:
        known = seen.get(col)
        if not known:
            continue   # 拿不到该列的已知取值（feature_cols 缺失），跳过不误报
        actual = df[col].dropna().astype(str)
        if actual.empty:
            continue
        unseen_mask = ~actual.isin(known)
        unseen_ratio = float(unseen_mask.mean())
        if unseen_ratio > 0:
            samples = actual[unseen_mask].unique()[:5].tolist()
            level = "hard" if unseen_ratio > predict_config.unseen_cat_ratio else "warn"
            issues.append(_issue(
                level, "unseen_category",
                t('predict.validate.of_rows_in_categorical_column_contain_values', v1=col, v2=unseen_ratio, v3=samples)
                + (t('predict.validate.predictions_for_these_rows_are_unreliable') if level == "hard" else t('predict.validate.prediction_confidence_is_lower_for_these_rows')),
                column=col, unseen_ratio=round(unseen_ratio, 4), samples=samples,
            ))

    # ---- 5. 数值分布漂移（warn）----
    if scaler is not None:
        issues.extend(_check_drift(df, required_num, scaler, record))

    # ---- 6. 缺失率异常升高（warn）----
    if train_profile:
        issues.extend(_check_missing_rate(df, required, train_profile))

    # ---- 7. 目标列已存在（warn，且是个有用的提示）----
    # 新数据里带着目标列 = 用户可能其实想训练/回测，而不是预测。
    # 不拦（预测时忽略该列即可），但提示一句，并说明可以做回测。
    target = record.get("target_column", "")
    if target and target in cols:
        issues.append(_issue(
            "warn", "target_present",
            t('predict.validate.the_data_already_contains_target_column_it', v1=target),
            column=target,
        ))

    return _result(issues, n_rows)


def _seen_categories(record: dict, cat_cols: list[str]) -> dict[str, set[str]]:
    """从 feature_cols.json 反推每个类别列在训练时见过哪些取值。

    get_dummies 产出的列名是 "{原列名}_{取值}"，故按前缀切出取值集合。
    注意：原列名本身可能含下划线（如 "客户_等级"），所以必须用 removeprefix 精确切，
    不能 split("_")[1] —— 那会把 "客户_等级_VIP" 切成 "等级"。
    """
    feature_cols = record.get("feature_cols") or []
    if not feature_cols:
        return {}
    seen: dict[str, set[str]] = {}
    for col in cat_cols:
        prefix = f"{col}_"
        vals = {fc[len(prefix):] for fc in feature_cols if fc.startswith(prefix)}
        if vals:
            seen[col] = vals
    return seen


def _check_drift(df: pd.DataFrame, num_cols: list[str], scaler, record: dict) -> list[dict]:
    """数值分布漂移：新数据某列均值偏离训练集均值超过 N 个训练 std。

    ★ 几乎免费 —— StandardScaler 拟合后就存着 mean_（训练集各列均值）和
    scale_（训练集各列标准差），不需要额外落盘训练数据的任何统计量。

    注意 scaler 是在【one-hot 编码后的 feature_cols 顺序】上 fit 的，
    所以要按 feature_cols 里的位置去取对应的 mean_/scale_，不能按 num_cols 的顺序。
    """
    issues: list[dict] = []
    feature_cols = record.get("feature_cols") or []
    means = getattr(scaler, "mean_", None)
    scales = getattr(scaler, "scale_", None)
    if means is None or scales is None or not feature_cols:
        return issues
    if len(feature_cols) != len(means):
        logger.debug("validate: feature_cols 与 scaler 维度不一致，跳过漂移检测")
        return issues

    pos = {c: i for i, c in enumerate(feature_cols)}
    threshold = predict_config.drift_std
    for col in num_cols:
        i = pos.get(col)
        if i is None:
            continue   # 数值列理应直接出现在 feature_cols 里；不在则跳过
        s = pd.to_numeric(df[col], errors="coerce").dropna()
        if s.empty:
            continue
        train_mean, train_std = float(means[i]), float(scales[i])
        if train_std <= 1e-12:
            continue   # 训练时该列是常量，谈不上漂移
        z = abs(float(s.mean()) - train_mean) / train_std
        if z > threshold:
            issues.append(_issue(
                "warn", "distribution_drift",
                t('predict.validate.numeric_column_differs_substantially_from_training_mean', v1=col, v2=z, v3=s.mean(), v4=train_mean),
                column=col, z_score=round(z, 2),
                new_mean=float(s.mean()), train_mean=train_mean,
            ))
    return issues


def _check_missing_rate(df: pd.DataFrame, cols: list[str],
                        train_profile: dict) -> list[dict]:
    """缺失率显著高于训练时 → 告警。

    训练时缺失走中位数/众数填充，新数据缺失也会同样填充，但若缺失率从 2% 涨到 60%，
    等于大半行的该特征都是编造的填充值，预测质量必然下降。
    """
    issues: list[dict] = []
    train_null = {}
    for c in train_profile.get("columns", []) or []:
        name = c.get("name")
        # data_profiler 的字段名兼容处理（null_ratio / null_count+row_count）
        if "null_ratio" in c:
            train_null[name] = float(c.get("null_ratio") or 0.0)
        elif "null_count" in c and train_profile.get("row_count"):
            train_null[name] = float(c["null_count"]) / max(train_profile["row_count"], 1)
    if not train_null:
        return issues

    delta_threshold = predict_config.missing_ratio_delta
    for col in cols:
        if col not in df.columns or col not in train_null:
            continue
        new_ratio = float(df[col].isna().mean())
        delta = new_ratio - train_null[col]
        if delta > delta_threshold:
            issues.append(_issue(
                "warn", "missing_rate_up",
                t('predict.validate.missing_rate_increased_substantially_for_column_new', v1=col, v2=new_ratio, v3=train_null[col]),
                column=col, new_ratio=round(new_ratio, 4),
                train_ratio=round(train_null[col], 4),
            ))
    return issues


def _result(issues: list[dict], n_rows: int) -> dict:
    """汇总成 ValidationResult。"""
    hard = [i for i in issues if i["level"] == "hard"]
    warn = [i for i in issues if i["level"] == "warn"]
    if hard:
        logger.warning(f"validate: {len(hard)} 个阻断问题, {len(warn)} 个告警")
    elif warn:
        logger.info(f"validate: 通过，带 {len(warn)} 个告警")
    return {
        "ok": not hard,
        "issues": issues,
        "n_rows": n_rows,
        "hard_count": len(hard),
        "warn_count": len(warn),
    }


def summarize(result: dict) -> str:
    """把校验结果压成一段可读中文（给用户看 / 进 interrupt 的 question）。"""
    if result["ok"] and not result["issues"]:
        return t('predict.validate.data_validation_passed_rows', v1=result['n_rows'])
    lines = []
    hard = [i for i in result["issues"] if i["level"] == "hard"]
    warn = [i for i in result["issues"] if i["level"] == "warn"]
    if hard:
        lines.append(t('predict.validate.the_following_issues_prevent_normal_prediction'))
        lines += [f"  · {i['message']}" for i in hard]
    if warn:
        lines.append(t('predict.validate.the_following_issues_do_not_block_prediction') if hard else t('predict.validate.note'))
        lines += [f"  · {i['message']}" for i in warn]
    return "\n".join(lines)
