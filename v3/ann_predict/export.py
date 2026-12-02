"""预测输入读取与结果导出公共逻辑 —— 供 POST /predict 与 /route 预测分支共用。

职责：
1. 单 sheet 表格读取：前端在入口统一保证单任务单 sheet，此处按模型类型读取数据。
2. 规范结果 sheet 命名：按目标列生成合法的 Excel 工作表名（清洗非法字符、
   截断到 31 字符上限），便于插件侧 InsertWorkbookSheets 追加到当前工作簿。
3. 统一结果落盘与摘要：原表 + 预测列（+ 分类置信度）+ 校验备注写入
   output/{thread_id}/predict/result.xlsx，汇总告警/分布/result_sheets 元数据。
"""
from __future__ import annotations

import os
import re

import numpy as np
import pandas as pd

from v3.infra.i18n import t

# Excel 工作表名禁止字符：\ / ? * [ ] : 以及控制字符；最大长度 31
_INVALID_SHEET_CHARS = re.compile(r'[\x00-\x1f\\/*?:\[\]]+')
_MAX_SHEET_LEN = 31


def sanitize_sheet_name(target: str) -> str:
    """按目标列生成合法的 Excel 结果工作表名（<= 31 字符，无非法字符）。"""
    clean_target = (target or "").strip() or t("predict.run_predict.predicted_value")
    raw = t("predict.run_predict.prediction", v1=clean_target)
    name = _INVALID_SHEET_CHARS.sub("_", raw)
    name = re.sub(r"\s+", " ", name).strip().strip("'")
    if len(name) > _MAX_SHEET_LEN:
        name = name[:_MAX_SHEET_LEN].rstrip().rstrip("'")
    if not name:
        fallback = _INVALID_SHEET_CHARS.sub("_", t("predict.run_predict.predicted_value")).strip().strip("'")
        name = (fallback or "Prediction")[:_MAX_SHEET_LEN]
    return name


def read_predict_dataframe(file_path: str, *, model_kind: str = "") -> pd.DataFrame:
    """读取待预测单 sheet Excel 表格。"""
    if model_kind == "catboost":
        from ..ann_agents.catboost_input import read_workbook
        return read_workbook(file_path)
    return pd.read_excel(file_path)


def write_predict_result(
    df: pd.DataFrame,
    result: dict,
    record: dict,
    thread_id: str,
    *,
    validation: dict | None = None,
    force_predict: bool = False,
) -> tuple[str, dict, pd.DataFrame]:
    """写预测结果 xlsx（带规范 sheet 名），返回 (磁盘路径, 摘要字典, 结果 DataFrame)。"""
    out_dir = os.path.join("output", thread_id, "predict")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "result.xlsx")

    target = record.get("target_column") or t("predict.run_predict.predicted_value")
    sheet_name = sanitize_sheet_name(target)
    out = df.copy()

    summary: dict = {
        "n_rows": int(len(out)),
        "warnings": [],
        "note": "",
        "sheet_name": sheet_name,
        "result_url": f"/output/{thread_id}/predict/result.xlsx",
    }

    if result["task"] == "classification":
        out[t("predict.run_predict.prediction", v1=target)] = result["labels"]
        out[t("predict.run_predict.prediction_confidence")] = np.round(result["confidence"], 4)
        # 预测分布：全落一类是模型退化的强信号，必须显式呈现
        vc = pd.Series(result["labels"]).value_counts()
        dist = {str(k): int(v) for k, v in vc.items()}
        summary["distribution"] = dist
        if len(dist) == 1 and len(out) > 1:
            only = next(iter(dist))
            summary["note"] = t(
                "predict.run_predict.all_rows_were_predicted_as_if_unexpected",
                v1=len(out),
                v2=only,
            )
        low = float((np.asarray(result["confidence"], dtype=float) < 0.5).mean()) if len(out) else 0.0
        if low > 0.3:
            summary["warnings"].append(
                t("predict.run_predict.of_rows_have_prediction_confidence_below_these", v1=low)
            )
    else:
        out[t("predict.run_predict.prediction", v1=target)] = np.round(result["values"], 6)
        vals = np.asarray(result["values"], dtype=float)
        if vals.size:
            summary["distribution"] = {
                "min": round(float(vals.min()), 4),
                "max": round(float(vals.max()), 4),
                "mean": round(float(vals.mean()), 4),
            }

    # 校验备注：把 warn 级问题写进表里（每行同一句，便于用户导出/插表后仍看得到上下文）
    val = validation or {}
    warn_msgs = [i["message"] for i in val.get("issues", []) if i["level"] == "warn"]
    if force_predict:
        hard_msgs = [i["message"] for i in val.get("issues", []) if i["level"] == "hard"]
        # 用户选了强行继续 —— 必须在结果里留痕，否则这份表流传出去看不出有问题
        warn_msgs = [
            t("predict.run_predict.prediction_continued_despite_known_issues", v1=m)
            for m in hard_msgs
        ] + warn_msgs
        summary["warnings"].append(
            t("predict.run_predict.prediction_was_forced_despite_blocking_data_issues")
        )
    if warn_msgs:
        out[t("predict.run_predict.data_validation_notes")] = t("analysis.text.semicolon").join(warn_msgs)
        summary["warnings"].extend(warn_msgs)

    # 对齐时补 0 的 dummy 列（= 训练时见过但新数据没有的类别）也值得提一句
    align = result.get("align") or {}
    if align.get("dummy_filled"):
        summary["warnings"].append(
            t(
                "predict.run_predict.new_data_lacks_categories_seen_during_training",
                v1=len(align["dummy_filled"]),
            )
        )
    if result.get("remapped"):
        summary["warnings"].append(
            t("predict.run_predict.model_weight_keys_differ_from_the_standard")
        )

    out.to_excel(path, index=False, sheet_name=sheet_name)
    summary["result_sheets"] = [
        {"name": sheet_name, "rows": int(len(out)), "cols": int(len(out.columns))}
    ]
    return path, summary, out
