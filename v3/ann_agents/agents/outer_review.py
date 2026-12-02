"""外评审节点 —— 指标裁决 + 多模态读诊断图 + 诊断结论。

职责（见 docs_开发日志/模型训练智能体.md §9）：
- 指标裁决（过/不过，一个数）：按 task_type 分流，与 .env 阈值比。
  * 分类：f1_macro（默认，防 recall 刷分）或 recall_macro
  * 回归：r2 ≥ 阈值
  裁决由系统按阈值判定，不看 LLM 自评（对齐 review_expert）。
- 诊断（定方向，看图）：有视觉模型 → 多模态读损失/指标/混淆矩阵曲线；
  否则 → 纯规则从 loss_history 读欠拟合/过拟合/梯度问题。
- 输出 MiningReviewVerdict：达标则 passed=True 交付；否则给诊断+优化动作回 optimize_dispatch。

以 v3/analysis_agents/agents/review_expert.py 为模板：结构化输出 + 超限兜底 + 视觉可选 + 降级。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.ann_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field

from ..config import mining_config
from ..models import MiningReviewVerdict, TrainMetrics, DIAGNOSES, OPTIMIZE_ACTIONS
from ...infra.streaming import stream_think
from .optimize_dispatch import _ACTION_LABEL, _DIAGNOSIS_LABEL


# ============================================================
# 指标裁决（确定性，按 task_type 分流）
# ============================================================

def _primary_metric(metrics: TrainMetrics, task_type: str) -> tuple[str, float, float, bool]:
    """返回 (指标名, 指标值, 阈值, 是否达标)。裁决只看这一个数，系统按阈值判。"""
    threshold = mining_config.mining_pass_threshold
    if task_type == "regression":
        val = metrics.get("r2")
        val = float(val) if val is not None else -1e9
        return "r2", val, threshold, val >= threshold
    # 分类：默认 f1_macro，允许 .env 切 recall_macro
    metric_name = mining_config.mining_pass_metric
    val = metrics.get(metric_name)
    val = float(val) if val is not None else 0.0
    return metric_name, val, threshold, val >= threshold


def _suspect_leakage(metric_name: str, metric_val: float, metrics: TrainMetrics,
                     task_type: str) -> tuple[bool, str]:
    """判断达标指标是否"好得可疑"（典型标签泄露信号），返回 (是否可疑, 告警文本)。

    只对分类任务判：真实业务分类几乎不可能 val 指标 ≥0.99；若还极早收敛
    （best_epoch 很小）或类不平衡，更坐实是某个特征直接泄露了答案。
    回归 r2 达标不套用此规则（回归高 r2 未必异常）。
    """
    if task_type == "regression":
        return False, ""
    if metric_val < 0.99:
        return False, ""
    reasons = [t('mining.outer_review.is_nearly_perfect', v1=metric_name, v2=metric_val)]
    best_epoch = metrics.get("best_epoch")
    if isinstance(best_epoch, int) and best_epoch <= 5:
        reasons.append(t('mining.outer_review.peaked_at_epoch_converged_too_quickly', v1=best_epoch))
    # 类不平衡下的完美分类尤其可疑
    cm = metrics.get("confusion_matrix")
    if isinstance(cm, list) and len(cm) == 2:
        try:
            pos = cm[1][0] + cm[1][1]
            total = sum(sum(r) for r in cm)
            if total and pos / total < 0.15:
                reasons.append(t('mining.outer_review.the_positive_class_has_only_samples_yet', v1=pos, v2=total))
        except Exception:
            pass
    warn = (t('mining.outer_review.suspiciously_good_metrics_a_typical_sign_of') + t('analysis.text.semicolon').join(reasons)
            + t('mining.outer_review.check_whether_the_features_include_target_variants'))
    return True, warn


# ============================================================
# 规则诊断（无视觉模型时的兜底，从曲线数值读方向）
# ============================================================

def _rule_diagnose(metrics: TrainMetrics) -> tuple[str, str, list[str]]:
    """从 train/val 曲线数值粗判诊断结论。返回 (diagnosis, evidence, actions)。"""
    train_final = metrics.get("train_metric_final")
    val_final = metrics.get("val_metric_final")
    loss_hist = metrics.get("loss_history", []) or []
    val_loss_hist = metrics.get("val_loss_history", []) or []

    # 梯度问题：loss 出现 NaN / 不降
    if loss_hist:
        if any(_is_nan(x) for x in loss_hist):
            return "grad_explode", t('mining.outer_review.training_loss_contains_nan_inf_suspected_exploding'), ["tune_lr", "change_loss"]
        # loss 几乎不降（首尾接近）
        if len(loss_hist) >= 3 and loss_hist[-1] >= loss_hist[0] * 0.98:
            return "grad_vanish", t('mining.outer_review.training_loss_barely_decreases_suspected_vanishing_gradients'), ["fix_init", "tune_lr"]

    # 欠拟合 vs 过拟合（需要 train/val 主指标）
    if train_final is not None and val_final is not None:
        gap = train_final - val_final
        if train_final < 0.6 and val_final < 0.6:
            return ("underfit", t('mining.outer_review.train_val_are_both_low_insufficient_capacity', v1=train_final, v2=val_final),
                    ["add_capacity", "more_epochs"])
        if gap > 0.15:
            return ("overfit", t('mining.outer_review.train_is_much_higher_than_val_gap', v1=train_final, v2=val_final, v3=gap),
                    ["add_regularization", "reduce_capacity"])

    # val loss 回升（过拟合信号）
    if len(val_loss_hist) >= 5:
        best = min(val_loss_hist)
        if val_loss_hist[-1] > best * 1.1:
            return ("overfit", t('mining.outer_review.validation_loss_has_risen_above_its_minimum'),
                    ["add_regularization"])

    return "ok", t('mining.outer_review.no_obvious_underfitting_overfitting_or_gradient_anomalies'), []


def _is_nan(x) -> bool:
    try:
        return x != x  # NaN != NaN
    except Exception:
        return False


# ============================================================
# 视觉诊断（可选，读诊断图 PNG）
# ============================================================

class VisionDiagnosisModel(BaseModel):
    """视觉模型读诊断图后的结构化诊断。"""
    diagnosis: str = Field(description=t('mining.outer_review.diagnosis_ok_underfit_overfit_grad_vanish_grad'))
    diagnosis_evidence: str = Field(description=t('mining.outer_review.specific_evidence_from_the_curves_confusion_matrix'))
    recommended_actions: list[str] = Field(
        description=t('mining.outer_review.optimization_actions_selected_from_add_capacity_reduce')
    )
    new_hyperparams: dict = Field(description=t('mining.outer_review.suggested_new_hyperparameter_key_value_pairs_override'), default_factory=dict)


_VISION_SYSTEM = load_prompt('outer_review', 'system')

# 回归任务专属提示：禁用分类专属诊断/动作（imbalance/balance_data 对回归无意义），
# 并提醒大量级目标的典型病征（loss 数值极大 + r2 恒负 = 目标未标准化 / lr 不匹配）。
_REGRESSION_HINT = load_prompt('outer_review', 'regression')

# 分类专属诊断/动作，回归任务时从视觉模型输出里过滤掉
_CLASSIFICATION_ONLY_DIAGNOSES = {"imbalance"}
_CLASSIFICATION_ONLY_ACTIONS = {"balance_data"}


# ============================================================
# 评审思考文本（观察 → 反思 → 决策，用真实指标/诊断字段组织，不套模板腔）
# ============================================================

def _diagnosis_cn(diag: str) -> str:
    """诊断结论转中文，补 optimize_dispatch 里没有的梯度类键。"""
    extra = {"grad_vanish": t('mining.outer_review.vanishing_gradients_learning_rate_too_low'), "grad_explode": t('mining.outer_review.exploding_gradients_nan_loss')}
    return _DIAGNOSIS_LABEL.get(diag) or extra.get(diag) or diag


def _fmt(v) -> str:
    """指标值格式化：数值保留 4 位，None/异常回退占位。"""
    try:
        return f"{float(v):.4f}"
    except (TypeError, ValueError):
        return "—"


def _review_think_text(
    verdict: MiningReviewVerdict, metrics: TrainMetrics, retry_round: int,
    suspicious: bool = False,
) -> str:
    """把一次外评审组织成"观察→反思→决策"的连贯思考。

    素材全部来自真实字段：primary_metric/threshold（观察）、train/val 指标 + diagnosis +
    diagnosis_evidence（反思）、recommended_actions/new_hyperparams（决策）。
    刻意不写"观察：/反思："这类标签，让它读起来像专家在 review，而非贴标签。
    """
    name = verdict["primary_metric_name"] or t('mining.outer_review.primary_metric')
    val = _fmt(verdict["primary_metric_value"])
    thr = _fmt(verdict["threshold"])
    passed = verdict["passed"]
    round_prefix = t('mining.outer_review.round_review', v1=retry_round) if retry_round > 0 else ""

    # —— 观察：这轮拿到的成绩 ——
    obs = t('mining.outer_review.after_this_training_run_is_against_a', v1=round_prefix, v2=name, v3=val, v4=thr)
    train_f = metrics.get("train_metric_final")
    val_f = metrics.get("val_metric_final")
    if train_f is not None and val_f is not None:
        obs += t('mining.outer_review.training_score_validation_score', v1=_fmt(train_f), v2=_fmt(val_f))
    best_epoch = metrics.get("best_epoch")
    if isinstance(best_epoch, int) and best_epoch > 0:
        obs += t('mining.outer_review.the_best_epoch_was', v1=best_epoch)

    # —— 达标交付（含疑似泄露分支）——
    if passed:
        if suspicious:
            return (obs + t('mining.outer_review.the_metrics_look_unusually_good') + (verdict["diagnosis_evidence"] or t('mining.outer_review.nearly_perfect'))
                    + t('mining.outer_review.i_suspect_the_features_include_variants_of'))
        return (obs + t('mining.outer_review.the_threshold_is_met_and_generalization_is'))

    # —— 不达标：反思病因 + 决策方向 ——
    diag_cn = _diagnosis_cn(verdict["diagnosis"])
    evidence = (verdict["diagnosis_evidence"] or "").rstrip(t('analysis.text.full_stop'))
    reflect = t('mining.outer_review.the_threshold_was_not_met_the_curves', v1=diag_cn) + (t('mining.text.review_evidence', v1=evidence) if evidence else t('analysis.text.full_stop'))

    actions = verdict.get("recommended_actions") or []
    action_cn = t('analysis.text.list_separator').join(_ACTION_LABEL.get(a, a) for a in actions) if actions else t('mining.optimize_dispatch.fine_tune_hyperparameters')
    decide = t('mining.outer_review.next_round_i_plan_to', v1=action_cn)
    new_hp = verdict.get("new_hyperparams") or {}
    if new_hp:
        hp_str = t('mining.text.comma').join(f"{k}→{v}" for k, v in list(new_hp.items())[:4])
        decide += t('mining.outer_review.specifically', v1=hp_str)
    decide += t('mining.outer_review.then_retrain_and_check_again')
    return obs + reflect + decide


# ============================================================
# 节点工厂
# ============================================================

def create_outer_review_node(
    base_url: str, api_key: str, model: str = "gpt-4.1",
    vision_base_url: str = "", vision_api_key: str = "", vision_model: str = "",
):
    """返回外评审节点。

    节点签名：(state: dict) -> dict
    读取：train_metrics / diagnostic_charts / task_type / review_retry
    写入：outer_review / passed / diagnosis / optimize_directive / review_retry
    """
    use_vision = bool(vision_base_url and vision_api_key and vision_model)
    vision_llm = None
    if use_vision:
        vision_llm = ChatOpenAI(
            base_url=vision_base_url, api_key=vision_api_key,
            model=vision_model, temperature=0.1, timeout=180,
        ).with_structured_output(VisionDiagnosisModel, method="function_calling", tool_choice="auto")

    # async：为了用 stream_think 流式吐"观察→反思→决策"的评审思考（sleep 让出事件循环）。
    async def outer_review_node(state: dict) -> dict:
        writer = get_stream_writer()
        review_retry = state.get("review_retry", 0)
        metrics: TrainMetrics = state.get("train_metrics", {})
        task_type = state.get("task_type") or metrics.get("task_type", "multi_cls")

        # 训练失败/无指标 → 判不达标，交给优化循环（或超限兜底）
        if not metrics:
            logger.warning("outer_review: 无 train_metrics，判不达标")
            return _fail_verdict(state, t('mining.outer_review.training_produced_no_metrics'), diagnosis="underfit",
                                 actions=["add_capacity"], review_retry=review_retry)

        # 1. 指标裁决（确定性）
        metric_name, metric_val, threshold, passed = _primary_metric(metrics, task_type)
        writer({"type": "progress",
                "message": t('mining.outer_review.outer_review_vs_threshold', v1=metric_name, v2=metric_val, v3=threshold)})
        logger.info(f"outer_review: {metric_name}={metric_val:.4f}, threshold={threshold}, passed={passed}")

        if passed:
            # "好得可疑"兜底告警：分类指标接近满分（尤其类不平衡时）常是标签泄露，
            # 而非模型真强。仍判 passed（阈值确实达到），但显式告警提示核查特征。
            suspicious, warn = _suspect_leakage(metric_name, metric_val, metrics, task_type)
            diag_evidence = t('mining.outer_review.metrics_met_the_threshold') if not suspicious else warn
            verdict = MiningReviewVerdict(
                passed=True, primary_metric_name=metric_name, primary_metric_value=metric_val,
                threshold=threshold, diagnosis="ok", diagnosis_evidence=diag_evidence,
                recommended_actions=[], new_hyperparams={},
                reason=(t('mining.outer_review.the_primary_validation_metric_reached_the_threshold') if not suspicious
                        else t('mining.outer_review.metrics_met_the_threshold_but_target_leakage')),
            )
            if suspicious:
                verdict["leakage_warning"] = True
                logger.warning(f"outer_review: 指标好得可疑 — {warn}")
                writer({"type": "leakage_warning", "metric": metric_name,
                        "value": metric_val, "message": warn})
            # 评审思考：达标（含疑似泄露）的观察→决策
            await stream_think(writer,
                               _review_think_text(verdict, metrics, review_retry, suspicious),
                               stage="outer_review")
            writer({"type": "final_review", "passed": True,
                    "metric": metric_name, "value": metric_val,
                    "suspicious": suspicious})
            return {"outer_review": verdict, "passed": True, "diagnosis": "ok",
                    "optimize_directive": {"recommended_actions": [], "new_hyperparams": {},
                                           "reason": t('mining.outer_review.threshold_met')}}

        # 2. 不达标 → 诊断（视觉优先，规则兜底）；注入优化轨迹让诊断避免重复无效动作
        from ..sk_models import is_sklearn, rule_diagnose as _sk_rule_diagnose
        if is_sklearn(state.get("model_kind")) or state.get("model_kind") == "catboost":
            # 10-21：线性 / 随机森林没有损失曲线，读图提示也是按 ANN 写的 → 只用规则诊断
            # （阈值来自 model.yaml.diagnose，如随机森林 overfit_gap=0.3）。动作白名单在 optimize_dispatch 过滤。
            diagnosis, evidence, actions = _sk_rule_diagnose(metrics, state.get("model_kind"),
                                                             state.get("training_plan") or {})
            new_hp = {}
            # 教训 wiki T07：规则诊断没有 prompt → 只查阅不注入（classic 下什么都不做）
            from ...lesson_wiki.consult import consult
            _, _lw_injected = consult("mining", "review", state, node="outer_review",
                                      writer=writer, inject=False)
            if state.get("model_kind") == "catboost" and vision_llm and state.get("diagnostic_charts"):
                import asyncio
                diagnosis, evidence, actions = await asyncio.to_thread(
                    _catboost_diagnosis, vision_llm, state, (diagnosis, evidence, actions))
        else:
            # 教训 wiki T07：有视觉模型且有图才会进 prompt；classic 下 _lw_text 为 ""
            from ...lesson_wiki.consult import consult
            _use_prompt = bool(vision_llm and state.get("diagnostic_charts"))
            _lw_text, _lw_injected = consult("mining", "review", state, node="outer_review",
                                             writer=writer, inject=_use_prompt)
            import asyncio
            diagnosis, evidence, actions, new_hp = await asyncio.to_thread(
                _diagnose,
                vision_llm, state.get("diagnostic_charts", {}), metrics, task_type,
                state.get("training_rounds") or [], lessons_text=_lw_text)

        verdict = MiningReviewVerdict(
            passed=False, primary_metric_name=metric_name, primary_metric_value=metric_val,
            threshold=threshold, diagnosis=diagnosis, diagnosis_evidence=evidence,
            recommended_actions=actions, new_hyperparams=new_hp,
            reason=t('mining.outer_review.is_below_threshold_diagnosis', v1=metric_name, v2=metric_val, v3=threshold, v4=diagnosis),
        )
        if state.get("model_kind") == "catboost":
            verdict["reason"] = evidence
        # 评审思考：不达标的观察→反思(诊断+证据)→决策(优化方向)
        await stream_think(writer,
                           _review_think_text(verdict, metrics, review_retry),
                           stage="outer_review")
        writer({"type": "final_review", "passed": False, "diagnosis": diagnosis,
                "metric": metric_name, "value": metric_val})
        return {
            "outer_review": verdict, "passed": False, "diagnosis": diagnosis,
            "optimize_directive": {"recommended_actions": actions,
                                   "new_hyperparams": new_hp, "reason": verdict["reason"]},
            "review_retry": review_retry + 1,
            **_merged_injected(state, _lw_injected),
        }

    return outer_review_node


def _catboost_diagnosis(vision_llm, state, fallback):
    import json
    from ...agents.skill_loader import get_skill_content
    from ..ml_models import get_model_meta
    from .optimize_dispatch import summarize_history

    meta = get_model_meta("catboost")
    plan = state["training_plan"]
    regression = plan["task_type"] == "regression"
    allowed = [action for action in meta["plan_actions"] if not (regression and action == "balance_data")]
    metrics = state["train_metrics"]
    context = {"plan": plan, "metrics": metrics, "allowed_actions": allowed,
               "history": summarize_history(state.get("training_rounds") or [])}
    content = [{"type": "text", "text": json.dumps(context, ensure_ascii=False)}]
    curve = state["diagnostic_charts"].get("loss_curve")
    if curve:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{curve}"}})
    try:
        result = vision_llm.invoke([SystemMessage(content=get_skill_content(meta["optimization_skill"])),
                                    HumanMessage(content=content)])
        actions = [action for action in result.recommended_actions if action in allowed]
        diagnoses = {"overfit", "underfit"} if regression else {"overfit", "underfit", "imbalance"}
        if actions and result.diagnosis in diagnoses and result.diagnosis_evidence.strip():
            return result.diagnosis, result.diagnosis_evidence, actions
    except Exception as error:
        logger.warning(f"CatBoost optimization Skill: {error}")
    return fallback


def _merged_injected(state: dict, new: list) -> dict:
    from ...lesson_wiki.consult import merged_injected
    return merged_injected(state, new)


def _diagnose(vision_llm, charts: dict, metrics: TrainMetrics, task_type: str = "multi_cls",
              training_rounds: list | None = None, *, lessons_text: str = ""):
    """诊断：有视觉模型且有图 → 多模态读图；否则规则兜底。
    返回 (diagnosis, evidence, actions, new_hyperparams)。

    回归任务会过滤掉分类专属的 imbalance 诊断和 balance_data 动作（对回归无意义），
    并在 prompt 里注入回归提示，避免视觉模型给出自相矛盾/不对症的建议。
    optimize_history：优化轨迹记忆，注入 prompt 让诊断看见历史、避免重复无效动作。"""
    is_regression = task_type == "regression"
    if vision_llm and charts:
        try:
            traj_text = ""
            if training_rounds and any(row.get("round") for row in training_rounds):
                from .optimize_dispatch import summarize_history
                traj_text = (load_prompt('outer_review', 'history')
                             + summarize_history(training_rounds))
            # 教训 wiki T07：wiki 模式下附经验知识库的核查清单（classic 下为空串，prompt 不变）
            lw = f"\n\n{lessons_text}" if lessons_text else ""
            content = [{"type": "text",
                        "text": load_prompt('outer_review', 'user') + traj_text + lw}]
            for name in ("loss_curve", "metric_curve", "confusion_matrix", "pred_residual"):
                if name in charts:
                    content.append({"type": "image_url",
                                    "image_url": {"url": f"data:image/png;base64,{charts[name]}"}})
            system = _VISION_SYSTEM.format(task_hint=_REGRESSION_HINT if is_regression else "")
            result: VisionDiagnosisModel = vision_llm.invoke([
                SystemMessage(content=system),
                HumanMessage(content=content),
            ])
            diagnosis = result.diagnosis if result.diagnosis in DIAGNOSES else "underfit"
            actions = [a for a in result.recommended_actions if a in OPTIMIZE_ACTIONS]
            # 回归任务：剔除分类专属诊断/动作（视觉模型偶尔对回归误判 imbalance）
            if is_regression:
                if diagnosis in _CLASSIFICATION_ONLY_DIAGNOSES:
                    logger.warning(f"outer_review: 回归任务收到分类专属诊断 {diagnosis}，改判 underfit")
                    diagnosis = "underfit"
                actions = [a for a in actions if a not in _CLASSIFICATION_ONLY_ACTIONS]
            actions = actions or ["tune_lr" if is_regression else "add_capacity"]
            logger.info(f"outer_review: 视觉诊断={diagnosis}, actions={actions}")
            return diagnosis, result.diagnosis_evidence, actions, result.new_hyperparams or {}
        except Exception as e:
            logger.warning(f"outer_review: 视觉诊断失败，转规则兜底: {e}")

    diagnosis, evidence, actions = _rule_diagnose(metrics)
    return diagnosis, evidence, (actions or ["add_capacity"]), {}


def _fail_verdict(state, reason, diagnosis, actions, review_retry):
    """构造不达标 verdict（训练失败等场景）。"""
    verdict = MiningReviewVerdict(
        passed=False, primary_metric_name="", primary_metric_value=0.0,
        threshold=mining_config.mining_pass_threshold, diagnosis=diagnosis,
        diagnosis_evidence=reason, recommended_actions=actions,
        new_hyperparams={}, reason=reason,
    )
    return {"outer_review": verdict, "passed": False, "diagnosis": diagnosis,
            "optimize_directive": {"recommended_actions": actions,
                                   "new_hyperparams": {}, "reason": reason},
            "review_retry": review_retry + 1}
