"""交付前验证 —— 反演 arch、本地冒烟测试、基线对比、登记注册表。

设计依据：ann_predict/README.md §四/§六、预测与脚本智能体设计.md 第零部分。

为什么放在交付这一步（而非训练脚本里）：
- 全都是【确定性】检查，不该交给 LLM 生成的代码去做（那等于把确定性检查交给
  不确定的生成过程）。
- 必须对【真正交付的那份权重】做。优化轮的 add_capacity/reduce_capacity 会改
  hidden_layers，且 .best 恢复后 model.pth 才是全局最优那一轮的权重 —— 所以本模块
  必须在 mining_memory 完成 .best 恢复【之后】调用。

四件事：
  1. derive arch → model_arch.json（补上 model_def_path 这个历史空洞，让模型可推理）
  2. smoke test  → 一条同时验证 arch 契约/可推理/artifacts 同源/scaler 配套
  3. baseline    → 回答"这个 ANN 到底有没有存在意义"
  4. register    → 冒烟通过后登记并保留指标评级（供预测子系统选模型）

依赖方向说明：本模块（训练侧）import ann_predict（预测侧）是刻意的 ——
冒烟测试必须走【真实推理路径】，若自己写一份平行实现，测的就不是用户实际会走的
那条路，等于没测。反向 import 不存在，无环。
"""
from __future__ import annotations

from v3.infra.i18n import t

import json
import os

from loguru import logger


def run_delivery_checks(
    artifacts: dict,
    state: dict,
    metrics: dict,
    verdict: dict,
    usability: str,
) -> dict:
    """跑全部交付前检查。返回 {arch, smoke, baseline, registered} 摘要。

    Args:
        artifacts: 已完成 .best 恢复的 model_artifacts（路径都指向正式文件名）
        state: MiningState
        metrics: 最终交付的指标（与 artifacts 同源）
        verdict: 最终交付的外评审结论（与 metrics 同源）
        usability: _assess_usability 的等级

    全程不抛异常 —— 交付流程不该被一个检查点的失败阻断。失败信息落在返回值里，
    由报告如实呈现。
    """
    result = {"arch": None, "smoke": None, "baseline": None, "registered": None}

    model_path = artifacts.get("model_path", "")
    if not model_path or not os.path.isfile(model_path):
        logger.warning("deliver_check: 无模型文件，跳过全部交付前验证")
        result["smoke"] = {"passed": False,
                           "reason": t('mining.deliver_check.no_model_weights_file_was_produced_verification')}
        return result

    artifacts_dir = os.path.dirname(model_path)
    task_type = state.get("task_type", "") or metrics.get("task_type", "")
    from ..sk_models import is_sklearn, model_label
    kind = state.get("model_kind") or "ann"
    if kind == "catboost":
        try:
            from .catboost_delivery import verify
            result["smoke"], test = verify(artifacts_dir, state["file_path"], metrics)
            metrics.update(test)
            with open(os.path.join(artifacts_dir, "test_metrics.json"), "w", encoding="utf-8") as f:
                json.dump(test, f, allow_nan=False)
            result["registered"] = _register(state, artifacts_dir, metrics, usability, result["smoke"], {})
        except Exception as error:
            result["smoke"] = {"passed": False, "reason": str(error)}
        return result
    if is_sklearn(kind):
        # 10-21：sklearn 模型没有"从权重反演网络结构"这一步；冒烟 / 基线 / 登记照走同一条真实推理路径
        return _sklearn_checks(result, artifacts_dir, state, metrics, verdict, usability,
                               task_type, kind, model_label(kind, task_type))
    plan = state.get("training_plan", {}) or {}
    # activation 是唯一无法从 state_dict 反演的字段（无参数），只能取自规划。
    # 这也是 arch 唯一的残留漂移风险点，由下面的冒烟测试确定性检出。
    activation = plan.get("activation", "relu")

    # ---- 1. 反演 arch 并落盘 ----
    try:
        from ...ann_predict.inference import derive_arch_from_file
        arch = derive_arch_from_file(model_path, activation=activation,
                                     task_type=task_type)
        arch_path = os.path.join(artifacts_dir, "model_arch.json")
        with open(arch_path, "w", encoding="utf-8") as f:
            json.dump(arch, f, ensure_ascii=False, indent=2)
        artifacts["model_arch_path"] = arch_path
        # 补上历史空洞：model_def_path 过去恒为 ""，导致交付的模型无法重建网络。
        # 现在指向 arch json —— 本地 builder 靠它按 mlp_v1 契约重建。
        artifacts["model_def_path"] = arch_path
        result["arch"] = arch
        logger.info(f"deliver_check: arch 已落盘 {arch_path}")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: arch 反演失败: {e}")
        result["smoke"] = {"passed": False, "reason": t('mining.deliver_check.failed_to_infer_network_architecture', v1=e)}
        return result

    # ---- 2. 冒烟测试 ----
    try:
        from ...ann_predict.inference import smoke_test
        smoke = smoke_test(artifacts_dir, activation=activation, task_type=task_type)
        result["smoke"] = smoke
        if smoke["passed"]:
            logger.info(f"deliver_check: 冒烟测试通过 — {smoke['reason']}")
        else:
            logger.warning(f"deliver_check: 冒烟测试未通过 — {smoke['reason']}")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 冒烟测试异常: {e}")
        result["smoke"] = {"passed": False, "reason": t('mining.deliver_check.smoke_test_failed', v1=e)}

    # ---- 3. 基线对比 ----
    try:
        from ...ann_predict.baseline import run_baseline
        ann_metric = verdict.get("primary_metric_value")
        if ann_metric is None:
            ann_metric = metrics.get("val_metric_final")
        result["baseline"] = run_baseline(
            artifacts_dir, task_type,
            ann_metric=float(ann_metric) if ann_metric is not None else None)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 基线对比异常: {e}")

    # ---- 4. 登记注册表（供预测子系统选模型）----
    try:
        result["registered"] = _register(state, artifacts_dir, metrics, usability,
                                        result["smoke"], result["baseline"])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 注册表登记异常: {e}")

    return result


def _sklearn_checks(result: dict, artifacts_dir: str, state: dict, metrics: dict, verdict: dict,
                    usability: str, task_type: str, kind: str, label: str) -> dict:
    """线性 / 随机森林的交付前检查：冒烟（真实推理路径重算指标）→ 基线 → 登记。"""
    try:
        from ...ann_predict.inference import smoke_test
        result["smoke"] = smoke_test(artifacts_dir, task_type=task_type)
        logger.info(f"deliver_check（{kind}）: 冒烟 {result['smoke'].get('passed')} — "
                    f"{result['smoke'].get('reason')}")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 冒烟测试异常: {e}")
        result["smoke"] = {"passed": False, "reason": t('mining.deliver_check.smoke_test_failed', v1=e)}
    try:
        from ...ann_predict.baseline import run_baseline
        m = verdict.get("primary_metric_value")
        if m is None:
            m = metrics.get("val_metric_final")
        result["baseline"] = run_baseline(artifacts_dir, task_type,
                                          ann_metric=float(m) if m is not None else None,
                                          model_kind=kind, model_label=label)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 基线对比异常: {e}")
    try:
        result["registered"] = _register(state, artifacts_dir, metrics, usability,
                                        result["smoke"], result["baseline"])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"deliver_check: 注册表登记异常: {e}")
    return result


def _register(state: dict, artifacts_dir: str, metrics: dict, usability: str,
              smoke: dict | None, baseline: dict | None) -> dict | None:
    """登记到模型注册表。缺少输入列信息或冒烟未通过时返回 None。"""
    from ...ann_predict.registry import register_model

    insight = state.get("mining_insight", {}) or {}
    # ★ 注册表匹配用【原始 Excel 列】，不是 one-hot 后的 feature_cols ——
    # 用户的新数据是原始列，拿展开后的 dummy 列名去匹配毫无意义。
    raw_numeric = list(insight.get("numeric_features", []) or [])
    raw_categorical = list(insight.get("categorical_features", []) or [])
    if not raw_numeric and not raw_categorical:
        logger.warning("deliver_check: 洞察未给出特征列，跳过注册表登记")
        return None

    return register_model(
        thread_id=state.get("thread_id", "unknown"),
        task_type=state.get("task_type", "") or metrics.get("task_type", ""),
        target_column=insight.get("target_column", ""),
        raw_numeric=raw_numeric,
        raw_categorical=raw_categorical,
        artifacts_dir=artifacts_dir,
        metrics=metrics,
        baseline_metrics=baseline or {},
        usability=usability,
        smoke_test_passed=bool((smoke or {}).get("passed")),
        model_kind=state.get("model_kind") or "ann",
    )


def format_for_report(checks: dict) -> list[str]:
    """把检查结果渲染成 report.md 的段落行。

    冒烟未通过时【标红并明说模型不可推理】—— 这正是过去会静默交付一个坏模型的地方，
    必须让用户看见，而不是等他自己发现。
    """
    lines: list[str] = []
    smoke = checks.get("smoke")
    arch = checks.get("arch")
    baseline = checks.get("baseline")

    if smoke or arch:
        lines += ["", t('mining.deliver_check.pre_delivery_verification_local_inference_check')]
    if arch:
        lines.append(
            t('mining.deliver_check.network_architecture_inferred_from_weights_input_output', v1=arch['in_dim'], v2=arch.get('hidden_layers'), v3=arch['out_dim'], v4=arch.get('activation'), v5=t('mining.deliver_check.with_batchnorm') if arch.get('use_batchnorm') else '', v6=t('mining.deliver_check.with_dropout') if arch.get('has_dropout') else ''))
    if smoke:
        if smoke.get("passed"):
            lines.append(t('mining.deliver_check.inference_check_passed', v1=smoke.get('reason', '')))
            if smoke.get("n_samples"):
                lines.append(t('mining.deliver_check.samples_checked_the_entire_validation_set_rerun', v1=smoke['n_samples']))
            if smoke.get("remapped"):
                lines.append(t('mining.deliver_check.weight_keys_differ_from_the_standard_template'))
        else:
            lines.append(t('mining.deliver_check.inference_check_failed', v1=smoke.get('reason', '')))
            lines.append(t('mining.deliver_check.this_model_may_be_unusable_for_prediction'))

    if baseline and baseline.get("note"):
        lines += ["", t('mining.deliver_check.baseline_comparison_is_this_model_worth_using'),
                  f"- {baseline['note']}"]

    reg = checks.get("registered")
    if reg:
        lines += ["", t('mining.deliver_check.registered_for_prediction_you_can_predict_on', v1=reg['model_id'])]
    return lines
