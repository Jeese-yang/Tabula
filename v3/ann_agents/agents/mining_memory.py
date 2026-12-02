"""训练经验沉淀节点 —— 轻量落盘 memory entry + 写训练报告。

职责（见 docs_开发日志/模型训练智能体.md §12、lessons 注入机制）：
- 落 memory/entries/{date}/{thread_id}.json：任务类型、最终指标、诊断历程、采取动作。
- 追加 memory/lessons/：把"什么数据形态该怎么调"沉淀成教训，供 skill_select 下次注入。
- 写 output/{thread_id}/model/report.md：交付报告（指标 + 诊断结论 + 图清单）。

不调 LLM（确定性摘要），避免额外依赖；与 v3/agents/memory_agent 共用 memory/ 目录布局。
"""
from __future__ import annotations

from v3.infra.i18n import t

import json
import os
import hashlib
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from loguru import logger

from ...tools.lesson_meta import build_lesson_meta, write_lesson
from .._util import safe_stream_writer
from ..config import mining_config
from ..trajectory import delivery_trajectory
from ..trajectory_report import (
    actual_optimization_rounds,
    build_consolidation_summary,
    format_consolidation_progress,
    render_consolidation_markdown,
    render_trajectory_markdown,
)
from ..trajectory_snapshot import format_baseline_source_lines
from ..round_artifacts import publish_round

MEMORY_DIR = Path("memory")
ENTRIES_DIR = MEMORY_DIR / "entries"
LESSONS_DIR = MEMORY_DIR / "lessons"


def _assess_usability(task_type: str, metrics: dict, verdict: dict) -> tuple[str, str]:
    """判定交付模型的可用性，返回 (等级, 说明)。

    区分三档，避免把"根本没学会"的模型当成果交付误导用户：
    - usable：达标（passed）。
    - marginal：未达标但模型确实学到了东西（回归 r2>0.3 / 分类明显优于随机）。
    - unusable：模型无效 —— 回归 r2<=0（比直接猜均值还差）/ 分类不优于随机基线。
    """
    passed = verdict.get("passed", False)
    if passed:
        return "usable", t('mining.mining_memory.the_model_met_the_threshold_and_is')

    if task_type == "regression":
        r2 = metrics.get("r2")
        if r2 is None:
            return "unusable", t('mining.mining_memory.no_valid_r_metric_was_produced_training')
        if r2 <= 0:
            return ("unusable",
                    t('mining.mining_memory.validation_r_predictions_are_worse_than_simply', v1=r2))
        if r2 < 0.3:
            return ("marginal",
                    t('mining.mining_memory.validation_r_is_low_the_model_captures', v1=r2))
        return "marginal", t('mining.mining_memory.validation_r_is_below_the_threshold_but', v1=r2)

    # 分类：与随机基线比较（n_classes 未知时用 0.5 兜底）
    val = verdict.get("primary_metric_value", 0.0)
    n_classes = metrics.get("n_classes") or 2
    random_baseline = 1.0 / max(n_classes, 2)
    if val <= random_baseline + 1e-6:
        return ("unusable",
                t('mining.mining_memory.primary_metric_is_no_better_than_the', v1=val, v2=random_baseline))
    if val < random_baseline + 0.15:
        return "marginal", t('mining.mining_memory.primary_metric_is_slightly_above_the_random', v1=val, v2=random_baseline)
    return "marginal", t('mining.mining_memory.primary_metric_is_below_the_threshold_but', v1=val)


def _restore_best_artifacts(artifacts: dict, local_dir: str, thread_id: str) -> dict:
    """把全局最优产物的 .best 副本恢复回正式文件名，返回指向正式名的 artifacts。

    背景：每轮 sandbox_train 都写同一个 output/{tid}/model/*，后续非最优轮会覆盖它们。
    optimize_dispatch 刷新全局最优时立即冻结了一份 .best 副本；这里恢复回正式名，
    保证交给用户/前端的 model.pth 就是全局最优那一轮的权重（而非最后一轮）。

    诊断图同样恢复 —— 否则报告引用的 loss 曲线/混淆矩阵来自最后一轮，与最优指标对不上。
    """
    import shutil
    from .optimize_dispatch import _BACKUP_KEYS

    restoring_backup = any(str(path).endswith(".best") for path in artifacts.values())
    for key in _BACKUP_KEYS:
        best_path = artifacts.get(key)
        if best_path and best_path.endswith(".best") and os.path.exists(best_path):
            official = best_path[:-len(".best")]
            try:
                shutil.copy2(best_path, official)   # .best → 正式名（覆盖最后一轮的）
                artifacts[key] = official
            except Exception as e:  # noqa: BLE001
                logger.warning(f"mining_memory: 恢复最优产物 {key} 失败: {e}")

    if not restoring_backup:
        return artifacts
    for png in ("loss_curve.png", "metric_curve.png",
                "confusion_matrix.png", "pred_residual.png", "feature_importance.png"):
        best_png = os.path.join(local_dir, png + ".best")
        if os.path.exists(best_png):
            try:
                shutil.copy2(best_png, os.path.join(local_dir, png))
            except Exception as e:  # noqa: BLE001
                logger.warning(f"mining_memory: 恢复诊断图 {png} 失败: {e}")
    return artifacts


def _write_report(local_dir: str, state: dict, metrics: dict, verdict: dict,
                  delivery_checks: dict | None = None,
                  consolidation: dict | None = None) -> str:
    """生成交付报告 report.md。"""
    task_type = state.get("task_type", "unknown")
    plan = state.get("training_plan", {})
    charts = state.get("diagnostic_charts", {})
    usability, usability_note = _assess_usability(task_type, metrics, verdict)
    _grade_label = {"usable": t('mining.mining_memory.usable_threshold_met'),
                    "marginal": t('mining.mining_memory.marginally_usable_threshold_unmet'),
                    "unusable": t('mining.mining_memory.unusable_modeling_failed')}[usability]
    trajectory = state.get("training_trajectory")
    actual_rounds = actual_optimization_rounds(trajectory)
    if actual_rounds is not None:
        configured_limit = trajectory.get("max_optimize_iteration") if isinstance(trajectory, dict) else None
        if configured_limit is None:
            configured_limit = state.get("max_optimize_iteration")
        if configured_limit is None:
            configured_limit = mining_config.max_optimize_iteration
        rounds_line = t('mining.mining_memory.optimization_rounds_with_limit',
                        v1=actual_rounds, v2=configured_limit)
    else:
        rounds_line = t('mining.mining_memory.optimization_rounds', v1=state.get('optimize_iteration', 0))
    lines = [
        t('mining.mining_memory.model_training_report', v1=_title_label(plan)),
        "",
        t('mining.mining_memory.generated_at', v1=_now()),
        t('mining.mining_memory.task_type', v1=task_type),
        t('mining.mining_memory.target_column', v1=state.get('mining_insight', {}).get('target_column', '')),
        rounds_line,
        "",
        t('mining.mining_memory.final_metrics_validation_set'),
    ]
    # 各指标中文含义（分类 / 回归），让用户看懂每个数代表什么、越大越好还是越小越好
    _metric_desc = {
        "f1_macro": t('mining.mining_memory.macro_f_harmonic_mean_of_precision_and'),
        "recall_macro": t('mining.mining_memory.macro_recall_proportion_of_actual_samples_correctly'),
        "precision_macro": t('mining.mining_memory.macro_precision_proportion_of_predicted_positives_that'),
        "accuracy": t('mining.mining_memory.accuracy_overall_proportion_of_correct_predictions_can'),
        "r2": t('mining.mining_memory.coefficient_of_determination_r_proportion_of_target'),
        "rmse": t('mining.mining_memory.root_mean_squared_error_prediction_deviation_on'),
        "mae": t('mining.mining_memory.mean_absolute_error_average_absolute_prediction_deviation'),
    }
    for k in ("f1_macro", "recall_macro", "precision_macro", "accuracy", "r2", "rmse", "mae"):
        if metrics.get(k) is not None:
            desc = _metric_desc.get(k, "")
            lines.append(f"- {k}: {metrics[k]:.4f}" + (f" —— {desc}" if desc else ""))

    # held-out test（无偏泛化）：只对交付模型测一次，不参与优化选择。
    # val 与 test 的 gap 反映"优化在 val 上的选择偏差"——gap 越大，val 指标越虚高。
    _has_test = any(metrics.get(k) is not None
                    for k in ("test_f1_macro", "test_r2"))
    if _has_test:
        lines += ["", t('mining.mining_memory.held_out_test_unbiased_generalization_excluded_from')]
        n_test = metrics.get("test_n_samples")
        for k in ("test_f1_macro", "test_accuracy", "test_r2", "test_rmse"):
            if metrics.get(k) is not None:
                ci = metrics.get("test_ci95_halfwidth")
                suffix = t('mining.text.report_interval', v1=ci) if (ci is not None and k == "test_f1_macro") else ""
                lines.append(f"- {k}: {metrics[k]:.4f}{suffix}")
        if n_test is not None:
            lines.append(t('mining.mining_memory.test_samples', v1=n_test)
                         + (t('mining.mining_memory.few_samples_metrics_may_vary_substantially_refer') if n_test < 30 else ""))
        gap = metrics.get("val_test_gap")
        if gap is not None:
            _gap_note = (t('mining.mining_memory.val_is_substantially_inflated_relative_to_test') if gap > 0.1
                         else t('mining.mining_memory.val_and_test_are_close_the_generalization') if abs(gap) <= 0.1
                         else t('mining.mining_memory.test_is_higher_than_val_small_sample'))
            lines.append(t('mining.text.report_gap', v1=gap, v2=_gap_note))

    lines += [
        "",
        t('mining.mining_memory.primary_decision_metric_threshold', v1=verdict.get('primary_metric_name', ''), v2=verdict.get('primary_metric_value', 0), v3=verdict.get('threshold', 0)),
        t('mining.mining_memory.delivery_rating', v1=_grade_label),
        t('mining.mining_memory.rating_explanation', v1=usability_note),
        t('mining.mining_memory.diagnosis', v1=verdict.get('diagnosis', ''), v2=verdict.get('diagnosis_evidence', '')),
    ]
    trajectory_md = render_trajectory_markdown(trajectory, include_heading=True)
    if trajectory_md:
        lines += ["", trajectory_md]
    consolidation_md = render_consolidation_markdown(consolidation)
    if consolidation_md:
        lines += ["", consolidation_md]
    lines += [
        "",
        t('mining.mining_memory.training_configuration'),
    ]
    lines += _config_lines(plan)
    baseline_src = state.get("baseline_source") or (
        trajectory.get("baseline_source") if isinstance(trajectory, dict) else None
    )
    lines += format_baseline_source_lines(baseline_src)
    # 10-21：评级"不可用"时推荐换哪种模型（model.yaml 的 fallback_suggest）。只推荐，不自动换。
    _sugg = _fallback_suggestion(plan, usability, metrics)
    if _sugg:
        lines += ["", t('mining.mining_memory.suggestions'), f"- {_sugg}"]

    # 交付前验证（推理复核 + 基线对比 + 注册结果）插在诊断图之前 ——
    # "这个模型能不能用、值不值得用"比"有哪些图"重要，应当靠前。
    if delivery_checks:
        try:
            from .deliver_check import format_for_report
            lines += format_for_report(delivery_checks)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"mining_memory: 渲染交付验证段落失败: {e}")

    lines += ["", t('mining.mining_memory.diagnostic_charts')]
    for name in charts:
        lines.append(f"- {name}.png")
    report = "\n".join(lines)

    os.makedirs(local_dir, exist_ok=True)
    path = os.path.join(local_dir, "report.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(report)
    return path


def _title_label(plan: dict) -> str:
    """报告标题里的模型名：ANN 照旧写 "ANN "，线性 / 随机森林写自己的名字（10-22）。"""
    from ..sk_models import is_sklearn, model_label
    kind = plan.get("model_kind")
    if kind == "catboost":
        return "CatBoost"
    return model_label(kind, plan.get("task_type")) if is_sklearn(kind) else "ANN "


def _config_lines(plan: dict) -> list[str]:
    """训练配置段。ANN 的四行原样保留；线性 / 随机森林列它自己的参数（10-21）。"""
    from ..sk_models import is_sklearn, model_label, hp_changes
    kind = plan.get("model_kind")
    if kind == "catboost":
        shown = ("iterations", "depth", "learning_rate", "l2_leaf_reg", "class_weight", "transform")
        return [t("mining.mining_memory.parameters", v1=", ".join(f"{k}={plan[k]}" for k in shown if k in plan))]
    if is_sklearn(kind):
        shown = {k: v for k, v in hp_changes({}, plan).items()}
        if kind == "linear":
            # 线性家族：分类只用 C、回归只用 alpha，另一个是 plan 里的占位值，列出来会误导
            shown.pop("alpha" if plan.get("task_type") != "regression" else "C", None)
        params = t('mining.text.comma').join(f"{k}={plan.get(k)}" for k in shown)
        return [t('mining.mining_memory.model', v1=model_label(kind, plan.get('task_type'))), t('mining.mining_memory.parameters', v1=params or t('mining.mining_memory.default'))]
    return [
        t('mining.mining_memory.network_architecture', v1=plan.get('hidden_layers')),
        t('mining.mining_memory.loss_function_optimizer_learning_rate', v1=plan.get('loss_function'), v2=plan.get('optimizer'), v3=plan.get('learning_rate')),
        t('mining.mining_memory.regularization_dropout_batchnorm_weight_decay', v1=plan.get('use_dropout'), v2=plan.get('dropout_p'), v3=plan.get('use_batchnorm'), v4=plan.get('weight_decay')),
    ]


def _fallback_suggestion(plan: dict, usability: str, metrics: dict | None = None) -> str:
    """unusable 时的换模型建议；其余情况 / ANN 原有报告不加（ANN 也有 fallback_suggest，一并给）。"""
    if usability != "unusable":
        return ""
    from ..ml_models import get_model_meta
    from ..sk_models import model_label, imbalance_signal
    # ★ 10-25 真机：是否退货 482:18，模型全判"不退货"，报告却建议"换 ANN 再试" ——
    #   少数类太少是数据问题，换哪种模型都一样。这种情况改成说清数据问题。
    imb = imbalance_signal(metrics or {})
    if imb:
        return (t('mining.mining_memory.the_issue_is_the_data_rather_than', v1=imb['ratio'], v2=imb['minority_support']))
    kind = plan.get("model_kind") or "ann"
    sugg = get_model_meta(kind).get("fallback_suggest")
    if not sugg or sugg == kind:
        return ""
    return (t('mining.mining_memory.did_not_learn_the_patterns_in_this', v1=model_label(kind, plan.get('task_type')), v2=model_label(sugg, plan.get('task_type'))))


def _verdict_event_kwargs(state: dict, verdict: dict, metrics: dict, plan: dict,
                          delivery_checks: dict | None) -> dict:
    """train_verdict 记录的 L1 事件参数。失败返回 {}（= 旧形态记录照写，不丢教训）。"""
    try:
        from ...lesson_wiki.harvest.mining import verdict_event_fields
        return verdict_event_fields(state, verdict=verdict, metrics=metrics, plan=plan,
                                    delivery_checks=delivery_checks)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"mining_memory: verdict 事件字段提取失败，按旧形态写入: "
                       f"{type(e).__name__}: {e}")
        return {}


def _write_optimize_events(state: dict, train_skill: str, verdict: dict) -> list[dict]:
    """Publish comparable, high-impact transitions recorded by the training node."""
    if not state.get("training_rounds"):
        return []
    try:
        from ..ml_models import pick_train_skill, root_skill as _root_of
        from ...lesson_wiki.harvest.mining import harvest_optimize_events
        skill = train_skill or _root_of(pick_train_skill(
            state.get("selected_skills"), state.get("model_kind"), state.get("task_type")))
        events = harvest_optimize_events(state, skill=skill, verdict=verdict)
        tid = str(state.get("thread_id") or "")[:12]
        for ev in events:
            write_lesson(LESSONS_DIR, f"ann_opt_{tid}", ev)
        if events:
            logger.info(f"mining_memory: 沉淀 optimize 事件 {len(events)} 条 → {skill}")
        return events
    except Exception as e:  # noqa: BLE001
        logger.warning(f"mining_memory: optimize 事件沉淀失败（主流程照常）: "
                       f"{type(e).__name__}: {e}")
        return []


def _write_codegen_events(state: dict, train_skill: str) -> list[dict]:
    """写代码被打回的错误类别 → decision_point=train_codegen 的事件（T12）。失败只告警。"""
    try:
        from ..ml_models import pick_train_skill, root_skill as _root_of
        from ...lesson_wiki.harvest.mining import harvest_codegen_events
        skill = train_skill or _root_of(pick_train_skill(
            state.get("selected_skills"), state.get("model_kind"), state.get("task_type")))
        events = harvest_codegen_events(state, train_skill=skill)
        tid = str(state.get("thread_id") or "")[:12]
        for ev in events:
            write_lesson(LESSONS_DIR, f"ann_code_{tid}", ev)
        if events:
            logger.info(f"mining_memory: 沉淀 train_codegen 事件 {len(events)} 条")
        return events
    except Exception as e:  # noqa: BLE001
        logger.warning(f"mining_memory: train_codegen 事件沉淀失败（主流程照常）: "
            f"{type(e).__name__}: {e}")
        return []


def _write_trajectory_snapshot(state: dict, train_skill: str, verdict: dict, usability: str) -> dict | None:
    """A3: Persist one whole-task trajectory snapshot when at least one optimization round ran."""
    if not state.get("training_rounds") and not (state.get("training_trajectory") or {}).get("rounds"):
        return None
    try:
        from ..ml_models import pick_train_skill, root_skill as _root_of
        from ...lesson_wiki.harvest.mining import harvest_trajectory_snapshot
        skill = train_skill or _root_of(pick_train_skill(
            state.get("selected_skills"), state.get("model_kind"), state.get("task_type")))
        event = harvest_trajectory_snapshot(state, skill=skill, verdict=verdict, usability=usability)
        if event is None:
            return None
        tid = str(state.get("thread_id") or "")[:12]
        write_lesson(LESSONS_DIR, f"ann_snap_{tid}", event)
        logger.info(f"mining_memory: 沉淀 trajectory_snapshot → {skill}")
        return event
    except Exception as e:  # noqa: BLE001
        logger.warning(f"mining_memory: trajectory_snapshot 沉淀失败（主流程照常）: "
                       f"{type(e).__name__}: {e}")
        return None


def _now() -> str:
    """当前时间字符串（脚本内可用 datetime；workflow 环境才禁用）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def create_mining_memory_node():
    """返回训练经验沉淀节点（确定性，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：train_metrics/best_metrics / outer_review / mining_insight / training_plan /
          optimize_iteration / thread_id / diagnostic_charts
    写入：memory_entry；副作用：落 memory/entries、memory/lessons、report.md
    """
    def mining_memory_node(state: dict) -> dict:
        writer = safe_stream_writer()
        writer({"type": "progress", "message": t('mining.mining_memory.recording_training_experience')})
        thread_id = state.get("thread_id", "unknown")

        # 最终最优判定（关键修复 2026-07-29）：mining_memory 是唯一交付出口，但有两条进入
        # 路径——①不达标→optimize_dispatch(刷新 global_best)→超限交付；②【达标→outer_review
        # 直连 memory】，这条【绕过 optimize_dispatch】，达标轮的更优指标从没写进 global_best！
        # 故这里必须再比一次：global_best(跨轮最优) vs 当前轮 train_metrics，取真正最优的那轮，
        # 且 metrics/verdict/artifacts 三者同源（都取自胜出的那一轮），避免报告/模型对不上。
        from .optimize_dispatch import _val_metric
        global_best = state.get("global_best") or {}
        cur_metrics = {} if state.get("train_error") else state.get("train_metrics", {})
        best_metrics_gb = state.get("best_metrics", {})
        cur_verdict = state.get("outer_review", {})
        current_assets = state.get("model_artifacts") or {}
        saved_assets = state.get("best_artifacts") or global_best.get("artifacts") or {}
        # 当前轮（可能是达标直连的更优轮）优于历史 global_best → 用当前轮全套
        winning_round = None
        if cur_metrics and current_assets and (not saved_assets or
                                               _val_metric(cur_metrics) > _val_metric(best_metrics_gb)):
            metrics = dict(cur_metrics)
            verdict = cur_verdict
            _best_artifacts = current_assets
            winning_round = state.get("optimize_iteration", 0)
        elif best_metrics_gb and saved_assets:
            metrics = dict(best_metrics_gb)
            verdict = global_best.get("verdict") or (cur_verdict if cur_metrics == best_metrics_gb else {})
            _best_artifacts = saved_assets
            winning_round = global_best.get("round")
            if global_best:
                saved_config = global_best.get("config") or {}
                state = {**state, "training_plan": {}, "selected_skills": [], "preprocessing_code": "",
                         **saved_config,
                         "diagnostic_charts": dict.fromkeys(global_best.get("diagnostic_charts") or [])}
        elif cur_metrics:
            # Older runs can have valid training metrics but no downloadable model.
            metrics, verdict, _best_artifacts = dict(cur_metrics), cur_verdict, {}
        else:
            metrics, verdict, _best_artifacts = {}, {}, {}
        insight = state.get("mining_insight", {})
        plan = state.get("training_plan", {})
        task_type = state.get("task_type", "unknown")
        usability, usability_note = _assess_usability(task_type, metrics, verdict)
        local_dir = os.path.join("output", thread_id, "model")

        # 0. 先恢复最优产物（.best → 正式名），再做交付前验证、再写报告。
        # ★ 顺序至关重要（2026-07-30 调整）：
        #   - 验证必须针对【真正交付的那份权重】。优化轮的 add_capacity/reduce_capacity
        #     会改 hidden_layers，且 .best 恢复前 model.pth 还是"最后一轮"的权重。
        #     先验证会验错对象、把好模型判成坏模型。
        #   - 报告要包含验证结论（推理复核 / 基线对比），所以写报告必须最后。
        if state.get("model_kind") == "catboost" and _best_artifacts:
            from .catboost_delivery import publish
            artifacts = publish(_best_artifacts, local_dir)
        elif _best_artifacts.get("round_dir"):
            artifacts = publish_round(_best_artifacts, local_dir)
        else:
            artifacts = _restore_best_artifacts(dict(_best_artifacts), local_dir, thread_id)

        # 1. 交付前验证：反演 arch → 冒烟测试 → 基线对比 → 登记注册表
        try:
            from .deliver_check import run_delivery_checks
            delivery_checks = run_delivery_checks(
                artifacts, state, metrics, verdict, usability)
        except Exception as e:  # noqa: BLE001 — 检查点失败不阻断交付
            logger.warning(f"mining_memory: 交付前验证异常: {e}")
            delivery_checks = {}

        trajectory = delivery_trajectory(state, winning_round, artifacts)
        trajectory["delivery_verified"] = bool((delivery_checks.get("smoke") or {}).get("passed"))
        state = {**state, "training_trajectory": trajectory}

        # 2. 组装经验条目
        entry = {
            "thread_id": thread_id,
            "kind": "ann_training",
            "task_type": task_type,
            "target_column": insight.get("target_column", ""),
            "n_samples": insight.get("n_samples", 0),
            "n_features": insight.get("n_features", 0),
            "final_metrics": {k: v for k, v in metrics.items() if not isinstance(v, list)},
            "passed": verdict.get("passed", False),
            "usability": usability,
            "usability_note": usability_note,
            "diagnosis": verdict.get("diagnosis", ""),
            "optimize_iteration": state.get("optimize_iteration", 0),
            "final_plan": dict(plan) if _best_artifacts else {},
            "training_trajectory": trajectory,
            "created_at": _now(),
        }

        # 3. 落盘 entry（日期子目录，对齐 memory_agent 布局）
        if plan.get("model_kind") == "catboost":
            entry.update(kind="catboost_training")
        try:
            date_str = state.get("training_started_on") or datetime.now().strftime("%Y-%m-%d")
            date_dir = ENTRIES_DIR / date_str
            os.makedirs(date_dir, exist_ok=True)
            entry_id = str(thread_id) if state.get("training_started_on") else str(thread_id)[:12]
            if not re.fullmatch(r"[\w-]{1,128}", entry_id):
                entry_id = hashlib.sha256(str(thread_id).encode()).hexdigest()
            path = date_dir / f"ann_{entry_id}.json"
            with TemporaryDirectory(dir=date_dir) as staging:
                pending = Path(staging) / "entry.tmp"
                with pending.open("w", encoding="utf-8") as stream:
                    json.dump(entry, stream, ensure_ascii=False, indent=2)
                pending.replace(path)
        except Exception as e:
            logger.warning(f"mining_memory: 落盘 entry 失败: {e}")

        # 4. 沉淀教训（达标/不达标都记，供下次同类数据注入）
        # 教训归属【根 skill】（ann_classification/ann_regression）——即使本次用的是分级优化
        # 产出的 run-scoped 变体（ann_classification_v2），也把"什么数据特征下哪种结构有效"
        # 沉淀回共享根 skill 的 lessons，让通用知识安全累积，而不改写共享 skill 本身
        # （见 分级优化设计.txt §5）。
        verdict_written = False
        try:
            from ..ml_models import pick_train_skill, root_skill as _root_of, train_skill_for
            os.makedirs(LESSONS_DIR, exist_ok=True)
            root_skill = train_skill_for(state.get("model_kind"), task_type)
            # 本次实际训练用的 skill（可能是变体），用于判断是否经历了 skill 重写
            used_skill = pick_train_skill(state.get("selected_skills"), state.get("model_kind"), task_type)
            used_root = _root_of(used_skill)
            train_skill = used_root or root_skill   # 教训始终挂根 skill
            was_rewritten = used_skill != used_root  # 用了变体 = tier2 结构重写生效过
            if verdict.get("passed"):
                struct_note = (t('mining.mining_memory.architecture_produced_by_staged_optimization_variant', v1=used_skill)
                               if was_rewritten else "")
                from ..sk_models import is_sklearn, hp_changes as _sk_hp
                if state.get("model_kind") == "catboost":
                    _cfg = ", ".join(_config_lines(plan))
                elif is_sklearn(state.get("model_kind")):
                    # 10-21：线性 / 随机森林没有网络结构，记它自己的参数
                    _cfg = ",".join(f"{k}={plan.get(k)}" for k in _sk_hp({}, plan))
                else:
                    _cfg = f"{plan.get('hidden_layers')}+{plan.get('optimizer')}+lr{plan.get('learning_rate')}"
                lesson = (
                    t('mining.mining_memory.samples_features_using_met_the_threshold', v1=task_type, v2=insight.get('n_samples', 0), v3=insight.get('n_features', 0), v4=_cfg, v5=verdict.get('primary_metric_name'), v6=verdict.get('primary_metric_value', 0), v7=struct_note)
                )
            elif usability == "unusable":
                # 建模失败：沉淀更具体的失败信号，避免下次同类数据重蹈覆辙
                lesson = (
                    t('mining.mining_memory.samples_features_modeling_still_failed_after_optimization', v1=task_type, v2=insight.get('n_samples', 0), v3=insight.get('n_features', 0), v4=state.get('optimize_iteration', 0), v5=verdict.get('primary_metric_name'), v6=verdict.get('primary_metric_value', 0))
                )
            else:
                # ★ 10-24 真机：线性欠拟合也写成"更强正则"，方向反了（欠拟合加正则只会更差），
                #   这句会作为历史教训注入 codegen。建议按诊断给，认不出的诊断不给方向。
                _NEXT = {
                    "overfit": t('mining.mining_memory.next_time_prioritize_stronger_regularization_reduced_capacity'),
                    "underfit": t('mining.mining_memory.next_time_prioritize_increasing_capacity_or_feature'),
                    "imbalance": t('mining.mining_memory.next_time_prioritize_class_imbalance_class_weights'),
                }
                _next = _NEXT.get(str(verdict.get("diagnosis") or ""), t('mining.mining_memory.next_time_first_check_the_relationship_between'))
                lesson = (
                    t('mining.mining_memory.samples_the_threshold_was_still_unmet_after', v1=task_type, v2=insight.get('n_samples', 0), v3=state.get('optimize_iteration', 0), v4=verdict.get('diagnosis'), v5=_next)
                )
            # ★ 元数据（供后期按"相同文件/相同意图"检索，见 8.5开发流程.txt §A3/§B2）。
            #   必须在这里取：落盘之后 state 里的画像与用户原话就再也补不回来了。
            #   stage 固定 "train_verdict" —— 训练侧的教训都是从最终裁决里提炼的，
            #   与 script 侧那种"哪一步被拦下"的分环节语义不同。
            rec = {"skill": train_skill, "lesson": lesson, "thread_id": thread_id,
                   "at": _now(),
                   # 10-21：哪种模型的教训。按 skill 名天然隔离（rf_* 的教训不会注入 ann_*），
                   # 这个字段供以后共用的 ml_preprocessing 教训按模型优先。
                   "model_kind": state.get("model_kind") or "ann",
                   **build_lesson_meta(
                       intent="mining",
                       profile=state.get("data_profile") or {},
                       # ★ 2026-09-15：喂 user_raw（真原话）。该字段的定义是
                       #   "用户原话，不是 LLM 转写过的"（lesson_meta:62），
                       #   而 state["user_intent"] 是 route 重写句 —— 实测重写句
                       #   把不同任务洗成同一模板句，让第③级失去分辨力。
                       user_intent=state.get("user_raw", "") or "",
                       stage="train_verdict",
                       error_digest=("" if verdict.get("passed") else
                                     f"[{usability}] {verdict.get('diagnosis', '')}"),
                       # 教训 wiki T02：L1 事件字段（决策点/场景/动作/效果），提取逻辑在 lesson_wiki
                       **_verdict_event_kwargs(state, verdict, metrics, plan, delivery_checks),
                   )}
            # ★ 走公共 write_lesson：落到 lessons/<intent>/<schema_fp>.jsonl 追加一行
            #   （2026-09-13 前是一条一个 .json，靠文件名唯一防覆盖）。
            #   "同一 thread_id 隔天同一秒会覆盖"这个老病现在由**追加写**结构性排除，
            #   不再依赖时钟精度 —— ANN 的重训/优化循环一次会话内多次沉淀是常态。
            #   第 2 个参数（prefix）已不参与路径，只进日志，留着是为了三处签名一致。
            _p = write_lesson(LESSONS_DIR, f"ann_{str(thread_id)[:12]}", rec)
            verdict_written = True
            logger.info(f"mining_memory: 沉淀教训 → {train_skill} "
                        f"（{_p.parent.name}/{_p.name}）")
        except Exception as e:
            logger.warning(f"mining_memory: 沉淀教训失败: {e}")
            train_skill = ""

        # 4b. 教训 wiki T02：optimize 每轮一条 L1 事件（与 verdict 教训互不影响，各自 try）
        raw_opt = _write_optimize_events(state, train_skill, verdict)
        opt_events = raw_opt if isinstance(raw_opt, list) else []
        # 4c. 教训 wiki T12：写代码被打回的类别 → train_codegen 事件
        raw_code = _write_codegen_events(state, train_skill)
        code_events = raw_code if isinstance(raw_code, list) else []
        # 4d. A3：至少经历一轮优化的任务交付时沉淀一条整体轨迹快照
        raw_snap = _write_trajectory_snapshot(state, train_skill, verdict, usability)
        snap_event = raw_snap if isinstance(raw_snap, dict) else None

        consolidation = build_consolidation_summary(
            state,
            verdict_written=verdict_written,
            train_skill=train_skill,
            optimize_events=opt_events,
            codegen_events=code_events,
            snapshot_event=snap_event,
        )

        # 5. 写交付报告（含验证结论 + 实际经验沉淀判定）
        try:
            report_path = _write_report(local_dir, state, metrics, verdict,
                                        delivery_checks, consolidation=consolidation)
            logger.info(f"mining_memory: 报告已写 {report_path}")
        except Exception as e:
            logger.warning(f"mining_memory: 写报告失败: {e}")
            report_path = ""

        if report_path:
            artifacts["report_path"] = report_path

        progress_msg = format_consolidation_progress(consolidation)
        if progress_msg:
            writer({"type": "progress", "message": progress_msg})

        _smoke = (delivery_checks or {}).get("smoke") or {}
        _reg = (delivery_checks or {}).get("registered") or {}
        writer({"type": "memory_done", "passed": verdict.get("passed", False),
                "usability": usability, "usability_note": usability_note,
                # 让前端能明确区分"指标达标"与"模型真的能用于预测"这两件事
                "inference_ok": bool(_smoke.get("passed")),
                "inference_note": _smoke.get("reason", ""),
                "model_id": _reg.get("model_id", ""),
                "consolidation": consolidation})
        return {"memory_entry": entry, "model_artifacts": artifacts, "training_trajectory": trajectory,
                "delivery_checks": delivery_checks}

    return mining_memory_node
