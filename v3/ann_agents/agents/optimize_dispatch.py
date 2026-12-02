"""优化分派节点 —— 诊断驱动地覆写 TrainingPlan，回 train_codegen 重训。

职责（见 docs_开发日志/模型训练智能体.md §10、§13）：
- 读外评审的 optimize_directive，调 apply_optimize_directive 覆写 TrainingPlan。
- 跨轮保留 val 最优（best_metrics/best_artifacts），交付时用最优而非最后一版
  （训练随机性大，最后一版不一定最好）。
- 死循环兜底三件套：
  * optimize_iteration 计数（config.max_optimize_iteration）
  * global_iteration 全局上限（防 codegen↔optimize 互踢）
  * 超限 → accept：不再优化，标记交付当前最优。

路由约定（供主图条件边读）：返回 should_retrain=True → 回 train_codegen；
False → 进入交付（memory → assets → END）。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.ann_agents.prompts import load_prompt

import os

from langgraph.config import get_stream_writer
from loguru import logger

from ..config import mining_config
from .._util import safe_stream_writer
from ..models import TrainMetrics
from .mining_planning_agent import apply_optimize_directive


def _val_metric(metrics: TrainMetrics) -> float:
    """取跨轮比较用的 val 主指标（越大越好；回归 r2、分类 val_metric_final）。"""
    if not metrics:
        return -1e9
    v = metrics.get("val_metric_final")
    if v is None:
        v = metrics.get("r2") if metrics.get("task_type") == "regression" else metrics.get("f1_macro")
    return float(v) if v is not None else -1e9


def _snapshot_config(state: dict) -> dict:
    """从当前 state 抽出"产出本轮模型的配置快照"，供下一级暖启动复制种子。

    见 分级优化设计.txt §2：进任一级都从 global_best.config 复制，只改本级维度。
    """
    return {
        # 训练用的 skill（原生名 或 run-scoped 变体名）；取列表末位训练 skill 更稳，
        # 但 selected_skills 含 ml_optimization 等辅料，这里整份存，重训时按需取。
        "selected_skills": list(state.get("selected_skills") or []),
        "training_plan": dict(state.get("training_plan") or {}),
        "preprocessing_code": state.get("preprocessing_code", ""),
    }


# 需要随全局最优一起冻结成 .best 副本的产物 key（与 sandbox_train._ARTIFACT_KEYS 对应）。
# 判据：该文件会被后续轮次覆盖，且交付/推理时必须与最优权重同源。
#   model/scaler/target_scaler/metrics —— 直接决定推理正确性
#   feature_cols/label_map/split_data  —— 特征工程轮重跑预处理会换掉它们
# ★ split_data.npz 必须在列：它是交付前冒烟测试的数据源。若最优模型来自 plan 轮、
#   而 npz 已被特征工程轮换成新切分（维度/列都变了），冒烟测试会拿新数据测老模型 →
#   维度不匹配直接失败，把一个好模型误判成坏模型。
# ★ 历史坑：这张表里原本就写着 target_scaler_path，但 sandbox_train 从没产出过这个 key，
#   所以备份一直是空转。key 名对不上造成的静默失效，比报错难发现得多。
_BACKUP_KEYS = (
    "model_path", "scaler_path", "metrics_path", "target_scaler_path",
    "feature_cols_path", "label_map_path", "split_data_path",
    "feature_importance_path",   # 10-21：线性 / 随机森林的系数 / 重要性，报告要和最优轮同源
)


def _backup_best_artifacts(artifacts: dict) -> dict:
    """把本轮最优的产物文件备份成 *.best 副本，返回指向副本的新 artifacts。

    关键 bug 修复（2026-07-27）：每轮 sandbox_train 都写同一个 output/{tid}/model/model.pth，
    后续非最优轮次会覆盖它。若 global_best.artifacts 只记原路径，交付时磁盘上的 model.pth
    早已是"最后一轮"的权重，而非最优轮——指标(0.5673)与权重文件对不上。故刷新全局最优时
    立即复制一份 .best 副本冻结，交付用副本，后续覆盖原文件不影响。
    """
    import shutil
    backed = dict(artifacts)
    for key in _BACKUP_KEYS:
        src = artifacts.get(key)
        if src and os.path.exists(src):
            dst = src + ".best"
            try:
                shutil.copy2(src, dst)
                backed[key] = dst
            except Exception as e:  # noqa: BLE001 — 备份失败保留原路径，不阻断
                logger.warning(f"optimize_dispatch: 备份最优产物 {key} 失败: {e}")
    # 诊断图也冻结（loss/metric 曲线、混淆矩阵、残差图）——否则报告引用的是最后一轮的图，
    # 与最优轮指标对不上。从 model_path 推导产物目录，备份同目录的诊断 png。
    model_p = artifacts.get("model_path")
    if model_p:
        model_dir = os.path.dirname(model_p.replace(".best", ""))
        for png in ("loss_curve.png", "metric_curve.png", "confusion_matrix.png", "pred_residual.png",
                    "feature_importance.png"):
            src = os.path.join(model_dir, png)
            if os.path.exists(src):
                try:
                    shutil.copy2(src, src + ".best")
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"optimize_dispatch: 备份诊断图 {png} 失败: {e}")
    return backed


# 判定"有效改善"的最小增量：单一事实源在 config.optimize_min_delta（.env）。

# 决策A 优化循环融合（见 分级优化设计.txt §10）：不再分三级 tier，因为真实成本只有一个
# 跳变——【plan 覆写】(超参+结构，都是一次 train_codegen 重训、原 skill) vs 【特征工程】
# (重跑 preprocessing_codegen)。诊断驱动地做 plan 覆写为常规循环；停滞才升级到特征工程
# (最贵的最后手段)。不再重写代码(skill_rewrite 退出常规循环，其能力留给决策B的"skill修复")。

# plan 可覆写的全部优化动作（超参 + 结构 + 正则 + 类不平衡，都靠 apply_optimize_directive
# 覆写 TrainingPlan、用原 skill 重训，零代码重写风险）。诊断给的动作裁剪到这个集合内。
_PLAN_ACTIONS = {
    "tune_lr", "tune_batch_size", "more_epochs", "change_loss", "balance_data",
    "add_capacity", "reduce_capacity", "add_regularization", "change_optimizer", "fix_init",
}

# 诊断没给任何 plan 动作时的兜底（保证每轮真跑一次，而非空转）。tune_lr 最保守通用。
_FALLBACK_ACTION = ["tune_lr"]

# 优化动作 → 用户可读的中文方向（前端展示，让用户看懂"这轮往哪调"，而非机器术语）。
_ACTION_LABEL = {
    "tune_lr": t('mining.optimize_dispatch.adjust_learning_rate'),
    "tune_batch_size": t('mining.optimize_dispatch.adjust_batch_size'),
    "more_epochs": t('mining.optimize_dispatch.increase_training_epochs'),
    "change_loss": t('mining.optimize_dispatch.change_loss_function'),
    "balance_data": t('mining.optimize_dispatch.address_class_imbalance_add_class_weights'),
    "add_capacity": t('mining.optimize_dispatch.increase_network_capacity_deeper_wider'),
    "reduce_capacity": t('mining.optimize_dispatch.reduce_network_capacity_prevent_overfitting'),
    "add_regularization": t('mining.optimize_dispatch.increase_regularization_dropout_batchnorm_weight_decay'),
    "change_optimizer": t('mining.optimize_dispatch.change_optimizer'),
    "fix_init": t('mining.optimize_dispatch.adjust_weight_initialization'),
    "reduce_regularization": t('mining.optimize_dispatch.reduce_regularization'),   # 10-21：线性模型
}

# 诊断结论 → 中文（outer_review 给的 diagnosis 病因）
_DIAGNOSIS_LABEL = {
    "underfit": t('mining.optimize_dispatch.underfitting_insufficient_learning_capacity'),
    "overfit": t('mining.optimize_dispatch.overfitting_good_training_performance_poor_generalization'),
    "imbalance": t('mining.optimize_dispatch.class_imbalance'),
    "unstable": t('mining.optimize_dispatch.unstable_training_gradient_issues'),
    "ok": t('mining.optimize_dispatch.metrics_met_the_threshold'),
}


def _humanize_actions(actions: list) -> str:
    """把动作列表译成中文方向短语，供前端展示。"""
    labels = [_ACTION_LABEL.get(a, a) for a in actions]
    return t('analysis.text.list_separator').join(labels) if labels else t('mining.optimize_dispatch.fine_tune_hyperparameters')


def _filter_plan_actions(actions: list, model_kind: str | None = None) -> list:
    """把诊断给的动作裁剪到 plan 可覆写集合，保序去重。特征工程类动作不在此列。

    10-21：可覆写集合来自 model.yaml 的 plan_actions；ANN 的 = _PLAN_ACTIONS（verify_models 锁住）。
    """
    from ..ml_models import get_model_meta
    allowed = set(get_model_meta(model_kind).get("plan_actions") or _PLAN_ACTIONS)
    seen, clean = set(), []
    for a in actions:
        if a in allowed and a not in seen:
            clean.append(a); seen.add(a)
    return clean


def _hp_changes(old_plan: dict, new_plan: dict) -> dict:
    """对比新旧 plan，提取本轮实际改动的超参（供轨迹记忆可读展示）。"""
    watch = ("hidden_layers", "learning_rate", "batch_size", "num_epochs",
             "use_dropout", "dropout_p", "use_batchnorm", "weight_decay",
             "optimizer", "loss_function", "use_class_weight")
    changes = {}
    for k in watch:
        ov, nv = old_plan.get(k), new_plan.get(k)
        if ov != nv:
            changes[k] = f"{ov}→{nv}"
    return changes


def _seed_plan_from_best(global_best: dict, fallback_plan: dict) -> dict:
    """升级进新级时，从全局最优快照复制 training_plan 作暖启动种子。
    无快照（还没产出过有效模型）则回退当前 plan。见 §2 铁律1。"""
    cfg = (global_best or {}).get("config") or {}
    seed = cfg.get("training_plan")
    return dict(seed) if seed else dict(fallback_plan or {})


def summarize_history(rounds: list) -> str:
    """Render executed actions next to their own validation result for visual review."""
    import json
    if not rounds:
        return t('mining.optimize_dispatch.first_training_round_no_optimization_history_yet')
    fields = ("round", "parent_round", "status", "actions", "parameter_changes",
              "metric_name", "metric_value", "delta")
    return "\n".join(json.dumps({k: row.get(k) for k in fields}, ensure_ascii=False)
                     for row in rounds)


def create_optimize_dispatch_node():
    """返回优化分派节点（确定性，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：training_plan / optimize_directive / train_metrics / model_artifacts /
          optimize_iteration / global_iteration / global_best / best_metrics /
          selected_skills / preprocessing_code
    写入：training_plan（覆写）/ optimize_iteration / global_iteration /
          global_best（全局最优快照，含 config 种子）/ best_metrics / best_artifacts
          （兼容下游 mining_memory）/ should_retrain / passed（超限强制 True 交付）/
          inner_review_issues（清空，避免旧问题串味）

    融合优化循环（决策A，见 分级优化设计.txt §10）：确定性决定"继续 plan 优化 / 升级
    特征工程 / 交付"。每次调用处理一轮训练结果：
      · 刷新全局最优快照 global_best（交付 + 停滞后暖启动种子 + 要打破的靶子三合一）。
      · global_best 既判交付、又判进步（effective = 本轮是否破全局最优 + min_delta）。
      · 常规循环：诊断驱动做 plan 覆写（超参/结构/正则/类不平衡都在此，原 skill 重训）。
      · 连续 stall_patience 轮没破 global_best → 升级特征工程（重跑 preprocessing，最贵手段）。
      · 特征工程也试满 max_feature_attempts / 达全局上限 → 交付 global_best。
    LLM 只在 _PLAN_ACTIONS 里管"改什么"，越界（特征类）动作在 plan 阶段被过滤。
    """
    def optimize_dispatch_node(state: dict) -> dict:
        writer = safe_stream_writer()
        opt_iter = state.get("optimize_iteration", 0)
        global_iter = state.get("global_iteration", 0)
        cur_metrics: TrainMetrics = state.get("train_metrics", {})
        history = list(state.get("optimize_history") or [])
        min_delta = mining_config.optimize_min_delta
        cur_val = _val_metric(cur_metrics)

        # 融合循环状态：no_improve=连续没破全局最优的轮数；in_feature_stage=是否已进特征工程；
        # feature_attempts=特征工程已试轮数。
        no_improve = state.get("no_improve", 0)
        in_feature_stage = state.get("in_feature_stage", False)
        feature_attempts = state.get("feature_attempts", 0)

        updates: dict = {}

        # ---- 1. 全局最优基线（进步/交付双靶子；先读旧快照，本轮更优再刷新）----
        global_best = dict(state.get("global_best") or {})
        baseline_val = global_best.get("metric")
        if baseline_val is None:
            bv = _val_metric(state.get("best_metrics") or {})
            baseline_val = bv if bv > -1e8 else None

        best_metrics = state.get("best_metrics") or {}
        # improved = 本轮是否刷新全局最优（含 min_delta 容差）。首轮 best 空(_val_metric=-1e9)恒 True。
        improved = cur_val > _val_metric(best_metrics) + min_delta
        save_best = improved or (state.get("model_kind") == "catboost" and cur_val > _val_metric(best_metrics))
        rounds = state.get("training_rounds") or []
        if rounds and rounds[-1]["round"] == opt_iter and rounds[-1]["status"] == "succeeded":
            decision = {"score": cur_val, "previous_best_score": baseline_val,
                        "min_delta": min_delta, "retained_as_best": save_best}
            updates["training_rounds"] = [*rounds[:-1], {**rounds[-1], "snapshot_decision": decision}]
        if save_best:
            best_metrics = cur_metrics
            # 冻结本轮产物为 .best 副本，防后续非最优轮次覆盖 model.pth（指标权重对不上的 bug）
            current_assets = state.get("model_artifacts") or {}
            best_artifacts = (dict(current_assets) if current_assets.get("round_dir") or state.get("model_kind") == "catboost"
                              else _backup_best_artifacts(current_assets))
            global_best = {
                "metric": cur_val, "artifacts": best_artifacts,
                "config": _snapshot_config(state),
                "stage": "feature" if in_feature_stage else "plan", "round": opt_iter,
                # 存本轮的外评审裁决，保证 mining_memory 报告的 metrics 与 verdict 同源
                # （否则报告顶部用最优指标、下半部 verdict 用最后一轮，自相矛盾）
                "verdict": dict(state.get("outer_review") or {}),
                "diagnostic_charts": list(state.get("diagnostic_charts") or {}),
            }
            updates["best_metrics"] = best_metrics
            updates["best_artifacts"] = best_artifacts
            updates["global_best"] = global_best
            logger.info(f"optimize_dispatch: 刷新全局最优 val={cur_val:.4f}（round={opt_iter}）,"
                        f" 已冻结最优产物副本")

        # ---- 2. 进步判定：effective 直接对齐 improved（本轮是否刷新全局最优）----
        # 关键修复(2026-07-30)：旧逻辑 effective 用 baseline_val 判，而首轮 baseline=None →
        # effective=False → no_improve 从 0 白涨到 1，于是 round1 才第一次真正优化就 no_improve=2
        # 被判停滞、提前升级特征工程（实测 round1 仅掉一轮就升级的 bug）。改为 effective=improved：
        # 首轮刷新最优 improved=True → no_improve=0，与"是否刷新全局最优"单一语义一致。
        delta = (cur_val - baseline_val) if isinstance(baseline_val, (int, float)) else None
        effective = improved
        if effective:
            no_improve = 0          # 刷新了全局最优，还在爬坡，重置耐心
        else:
            no_improve += 1         # 本轮没刷新全局最优
        traj_entry = {
            "iteration": opt_iter,
            "stage": "feature" if in_feature_stage else "plan",
            "val_metric": cur_val, "baseline_metric": baseline_val,
            "delta": delta, "effective": effective if baseline_val is not None else None,
            "actions": [], "hp_changes": {},
            # 教训 wiki T02：本轮选动作所依据的诊断（只追加键，已有字段不变）。
            # 事件提取要把"诊断 → 动作 → 下一轮读数"配成一条，history 里不留诊断就配不出来。
            "diagnosis": str(state.get("diagnosis") or ""),
            "diagnosis_evidence": (state.get("outer_review") or {}).get("diagnosis_evidence", ""),
            "reason": (state.get("optimize_directive") or {}).get("reason", ""),
            "parent_round": opt_iter,
        }

        def _deliver(reason: str, stalled: bool = False) -> dict:
            """交付 global_best：终态。"""
            history.append(traj_entry)
            if stalled:
                writer({"type": "optimize_stalled",
                        "message": t('mining.optimize_dispatch.optimization_exhausted_delivering_the_current_best', v1=reason),
                        "rounds": opt_iter})
            else:
                writer({"type": "progress", "message": t('mining.optimize_dispatch.delivering_the_current_best_model', v1=reason)})
            logger.info(f"optimize_dispatch: 交付最优 val={_val_metric(best_metrics):.4f}（{reason}）")
            updates.update({
                "should_retrain": False,
                "passed": bool((global_best.get("verdict") or {}).get("passed"))
                if state.get("model_kind") == "catboost" else True,
                "optimize_directive": {"recommended_actions": ["accept"],
                                       "new_hyperparams": {}, "reason": reason},
                "optimize_history": history,
            })
            return updates

        # ---- 3. 全局硬顶：任一上限触顶 → 交付 ----
        if opt_iter >= mining_config.max_optimize_iteration or \
           global_iter >= mining_config.max_global_iteration:
            logger.warning(
                f"optimize_dispatch: 达全局上限（opt={opt_iter}/{mining_config.max_optimize_iteration}, "
                f"global={global_iter}/{mining_config.max_global_iteration}）")
            return _deliver(t('mining.optimize_dispatch.optimization_round_limit_reached'))

        # ---- 4. 诊断无可执行动作（诊断 ok 但未达标 / 明确放弃）→ 交付 ----
        directive = state.get("optimize_directive", {})
        raw_actions = directive.get("recommended_actions", [])
        if not raw_actions or raw_actions == ["accept"]:
            logger.info("optimize_dispatch: 诊断无可执行动作，交付当前最优")
            return _deliver(t('mining.optimize_dispatch.no_actionable_optimization_steps_from_diagnosis'))

        # ---- 5. 未停滞：常规 plan 优化循环（诊断驱动覆写超参/结构，原 skill 重训）----
        from ..sk_models import is_sklearn
        _kind = state.get("model_kind")
        if _kind == "catboost":
            from ..catboost_plan import adjust, next_transform, weight_feedback
            plan = state["training_plan"]
            traj_entry["evaluated_plan"] = plan
            traj_entry["validation_confusion"] = cur_metrics.get("confusion_matrix")
            moderate = weight_feedback(plan, cur_metrics, history)
            if moderate and plan.get("class_weight") == "balanced":
                traj_entry["weight_overshoot"] = True
            if moderate:
                raw_actions = ["moderate_class_weight", *raw_actions]
            if moderate:
                raw_actions = ["moderate_class_weight", *[a for a in raw_actions
                                                          if a not in ("balance_data", "moderate_class_weight")]]
            if plan.get("class_weight") == "sqrt_balanced" and any(h.get("weight_overshoot") for h in history):
                raw_actions = [a for a in raw_actions if a != "balance_data"]
            tried = [entry.get("evaluated_plan") for entry in history]
            raw_actions = [a for a in dict.fromkeys(raw_actions)
                           if adjust(plan, [a])[1] and adjust(plan, [a])[0] not in tried]
            # Local class-weight feedback takes precedence over cross-task evidence.
            if moderate and "moderate_class_weight" in raw_actions:
                raw_actions = ["moderate_class_weight"]
                traj_entry.update(retrieved_lessons=[], applied_lessons=[])
            else:
                raw_actions = _select_with_experience(
                    state, raw_actions, lambda group: adjust(plan, group)[0], traj_entry, writer, single=True)
            new_plan, action = adjust(plan, raw_actions)
            reason = directive.get("reason", "")
            if action == "moderate_class_weight":
                reason = t("mining.optimize_dispatch.moderate_weight")
            if not action or (action != "moderate_class_weight" and no_improve >= mining_config.optimize_stall_patience):
                if feature_attempts >= mining_config.max_feature_attempts:
                    return _deliver(t('mining.optimize_dispatch.plan_optimization_and_feature_engineering_are_both'), stalled=True)
                plan = _seed_plan_from_best(global_best, plan)
                new_plan = next_transform(plan, state["mining_insight"], feature_attempts,
                                          best_metrics.get("feature_importance"))
                if new_plan is None:
                    return _deliver(t('mining.optimize_dispatch.no_actionable_optimization_steps_from_diagnosis'))
                reason = t("mining.optimize_dispatch.feature_from_best")
                action = "escalate→feature"
                in_feature_stage = True
                feature_attempts += 1
                no_improve = 0
                traj_entry["parent_metric"] = global_best.get("metric")
                traj_entry["parent_round"] = global_best.get("round")
            else:
                traj_entry["parent_metric"] = cur_val
            changes = {k: v for k, v in new_plan.items() if v != plan.get(k)}
            traj_entry.update(actions=[action], hp_changes=changes, reason=reason)
            if action == "escalate→feature" and raw_actions:
                # Stagnation forced this path regardless of the ranked candidate.
                traj_entry["applied_lessons"] = []
            history.append(traj_entry)
            writer({"type": "optimize", "iteration": opt_iter + 1, "actions": [action],
                    "stage": "feature" if in_feature_stage else "plan", "hp_changes": changes,
                    "reason": reason})
            updates.update(training_plan=new_plan, no_improve=no_improve, in_feature_stage=in_feature_stage,
                           feature_attempts=feature_attempts, optimize_iteration=opt_iter + 1,
                           global_iteration=global_iter + 1, optimize_history=history, should_retrain=True,
                           retrain_target="train_codegen", code_retry=0, train_error=None)
            return updates
        if no_improve < mining_config.optimize_stall_patience:
            plan_actions = _filter_plan_actions(raw_actions, _kind)
            if not plan_actions and is_sklearn(_kind):
                # ★ 10-21 新增（设计稿第三节第 3 步）：诊断要的动作本模型一个都做不了
                #   （如线性模型欠拟合 → add_capacity，线性模型没有容量可加）。
                #   ANN 用 tune_lr 兜底是因为它总有超参可调；这里兜底只会训出一样的模型，
                #   白耗 patience 轮 → 直接升级特征工程。
                logger.info(f"optimize_dispatch: {_kind} 没有可用的 plan 动作（诊断给 {raw_actions}），"
                            f"直接升级特征工程")
                if feature_attempts >= mining_config.max_feature_attempts:
                    return _deliver(t('mining.optimize_dispatch.hyperparameter_tuning_was_ineffective_and_feature_engineering'), stalled=True)
                return _escalate_feature(
                    state, updates, history, traj_entry, directive, global_best,
                    feature_attempts, opt_iter, global_iter, writer, no_action=True)
            if not plan_actions:
                plan_actions = _FALLBACK_ACTION
                logger.info(f"optimize_dispatch: 诊断动作 {raw_actions} 无 plan 可覆写项，"
                            f"用兜底 {plan_actions}")
            original_actions = plan_actions
            old_plan = state.get("training_plan", {})
            def build_plan(group):
                if is_sklearn(_kind):
                    from ..sk_models import apply_sklearn_directive
                    return apply_sklearn_directive(old_plan, group)
                scoped = _scope_directive(directive, group, original_actions)
                return apply_optimize_directive(old_plan, scoped)
            plan_actions = _select_with_experience(state, original_actions, build_plan, traj_entry, writer)
            if not plan_actions:
                if feature_attempts >= mining_config.max_feature_attempts:
                    return _deliver(t('mining.optimize_dispatch.no_actionable_optimization_steps_from_diagnosis'))
                return _escalate_feature(state, updates, history, traj_entry, directive, global_best,
                                         feature_attempts, opt_iter, global_iter, writer, no_action=True)
            directive = _scope_directive(directive, plan_actions, original_actions)
            return _retrain_plan(
                state, updates, history, traj_entry, directive, plan_actions,
                no_improve, feature_attempts, in_feature_stage,
                opt_iter, global_iter, delta, writer)

        # ---- 6. plan 已停滞 → 升级特征工程（最贵手段）；特征也试满则交付 ----
        if feature_attempts >= mining_config.max_feature_attempts:
            return _deliver(t('mining.optimize_dispatch.plan_optimization_and_feature_engineering_are_both'), stalled=True)

        return _escalate_feature(
            state, updates, history, traj_entry, directive, global_best,
            feature_attempts, opt_iter, global_iter, writer)

    return optimize_dispatch_node


# ============================================================
# 分级控制器的两条分支（本级继续 / 升级下一级）
# ============================================================

def _select_with_experience(state, actions, build_plan, entry, writer, *, single=False):
    from ...config import lesson_config
    from ..round_experience import select_actions
    chosen, retrieved, applied = select_actions(state, actions, build_plan, single=single)
    entry.update(retrieved_lessons=retrieved, applied_lessons=applied)
    if lesson_config.engine == "wiki" or state.get("model_kind") == "catboost":
        if retrieved and applied:
            msg = t("mining.optimize_dispatch.round_exp_applied", v1=len(retrieved), v2=len(applied))
        elif retrieved:
            msg = t("mining.optimize_dispatch.round_exp_consulted", v1=len(retrieved))
        else:
            msg = t("mining.optimize_dispatch.round_exp_none")
        logger.info(f"optimize_dispatch: 单轮优化经验检索 retrieved={len(retrieved)}, "
                    f"applied={len(applied)}, actions={actions}→{chosen}")
        writer({"type": "lessons_consulted", "decision_point": "optimize", "node": "optimize_dispatch",
                "total": len(retrieved), "injected": False, "applied_lessons": applied,
                "message": msg})
    return chosen


def _scope_directive(directive, group, original):
    """When pruning ANN actions, retain only explicit overrides belonging to those actions."""
    scoped = {**directive, "recommended_actions": group}
    if group != original and directive.get("new_hyperparams"):
        fields = {"add_capacity": ("hidden_layers", "activation"), "reduce_capacity": ("hidden_layers",),
                  "add_regularization": ("use_dropout", "dropout_p", "use_batchnorm", "weight_decay"),
                  "tune_lr": ("learning_rate", "lr_scheduler", "lr_scheduler_params", "grad_clip"),
                  "change_optimizer": ("optimizer",), "more_epochs": ("num_epochs",),
                  "change_loss": ("loss_function",), "tune_batch_size": ("batch_size",),
                  "balance_data": ("use_class_weight",), "fix_init": ("activation",)}
        keep = {field for action in group for field in fields.get(action, ())}
        scoped["new_hyperparams"] = {k: v for k, v in directive["new_hyperparams"].items() if k in keep}
    return scoped


def _retrain_plan(state, updates, history, traj_entry, directive, plan_actions,
                  no_improve, feature_attempts, in_feature_stage,
                  opt_iter, global_iter, delta, writer) -> dict:
    """常规 plan 优化：诊断驱动覆写 TrainingPlan（超参/结构/正则），回 train_codegen 重训。

    融合循环（决策A）：超参与结构不再分级，都在这一步靠 apply_optimize_directive 覆写、
    用原 skill 重训（零代码重写风险）。stall_patience 由主循环用 no_improve 判定。
    """
    old_plan = state.get("training_plan", {})
    from ..sk_models import is_sklearn, apply_sklearn_directive, hp_changes as _sk_hp_changes
    if is_sklearn(state.get("model_kind")):
        new_plan = apply_sklearn_directive(old_plan, plan_actions)
        hp_changes = _sk_hp_changes(old_plan, new_plan)
    else:
        scoped_directive = {**directive, "recommended_actions": plan_actions}
        new_plan = apply_optimize_directive(old_plan, scoped_directive)
        hp_changes = _hp_changes(old_plan, new_plan)
    traj_entry["actions"] = plan_actions
    traj_entry["hp_changes"] = hp_changes
    history.append(traj_entry)

    logger.info(
        f"optimize_dispatch: plan 优化 round {opt_iter+1}, actions={plan_actions}, "
        f"layers {old_plan.get('hidden_layers')}→{new_plan.get('hidden_layers')}, "
        f"lr {old_plan.get('learning_rate')}→{new_plan.get('learning_rate')}"
        + (f"（Δvs最优 {delta:+.4f}, 停滞{no_improve}轮）" if isinstance(delta, (int, float)) else ""))

    # 用户可读的优化方向：病因 + 本轮调整方向 + 为何重新生成代码
    diag = state.get("diagnosis", "")
    diag_label = _DIAGNOSIS_LABEL.get(diag, diag) if diag else ""
    action_label = _humanize_actions(plan_actions)
    human_msg = (
        t('mining.optimize_dispatch.optimization_round', v1=opt_iter + 1)
        + (t('mining.optimize_dispatch.diagnosed_as', v1=diag_label) if diag_label else t('mining.text.colon'))
        + t('mining.optimize_dispatch.adjustment_direction_regenerating_training_code_with_the', v1=action_label)
    )
    writer({"type": "progress", "message": human_msg})
    writer({"type": "optimize", "iteration": opt_iter + 1, "stage": "plan",
            "actions": plan_actions, "action_labels": [_ACTION_LABEL.get(a, a) for a in plan_actions],
            "diagnosis": diag, "diagnosis_label": diag_label,
            "hp_changes": hp_changes, "reason": directive.get("reason", "")[:120]})

    updates.update({
        "training_plan": new_plan,
        "no_improve": no_improve,
        "in_feature_stage": in_feature_stage, "feature_attempts": feature_attempts,
        "optimize_iteration": opt_iter + 1, "global_iteration": global_iter + 1,
        "optimize_history": history, "should_retrain": True,
        "retrain_target": "train_codegen",
        "inner_review_issues": [], "training_code": "", "code_retry": 0, "train_error": None,
    })
    return updates


def _escalate_feature(state, updates, history, traj_entry, directive, global_best,
                      feature_attempts, opt_iter, global_iter, writer, no_action: bool = False) -> dict:
    """plan 优化停滞 → 升级特征工程（最贵手段）：从 global_best 种子暖启动，回
    preprocessing_codegen 重跑预处理 + 全量重训。不改 plan（结构/超参用全局最优的）。

    no_action=True：不是停滞，而是本模型没有可用的 plan 动作（如线性欠拟合）直接升级 ——
    只影响日志和播报措辞，流程完全一样。
    """
    seed_plan = _seed_plan_from_best(global_best, state.get("training_plan", {}))
    traj_entry["actions"] = ["escalate→feature"]
    has_best_plan = bool((global_best.get("config") or {}).get("training_plan"))
    traj_entry["parent_round"] = global_best.get("round") if has_best_plan else opt_iter
    traj_entry["reason"] = (t('mining.optimize_dispatch.this_model_has_no_adjustable_hyperparameters_that')
                            if no_action else
                            t('mining.optimize_dispatch.hyperparameter_architecture_optimization_is_exhausted_moving_to'))
    history.append(traj_entry)

    _why = "本模型没有可调的超参动作" if no_action else "plan 优化停滞"
    logger.warning(f"optimize_dispatch: {_why}，升级特征工程"
                   f"（第 {feature_attempts+1} 次），从全局最优种子暖启动")
    writer({"type": "progress", "message": traj_entry["reason"]})

    updates.update({
        "training_plan": seed_plan,
        "in_feature_stage": True,
        "feature_attempts": feature_attempts + 1,
        "no_improve": 0,          # 进特征工程重置停滞计数，给它 stall_patience 轮机会
        "optimize_iteration": opt_iter + 1, "global_iteration": global_iter + 1,
        "optimize_history": history, "should_retrain": True,
        "retrain_target": "preprocessing_codegen",
        "preprocessing_code": "",   # 清空强制重生成特征工程代码
        "inner_review_issues": [], "training_code": "", "code_retry": 0, "train_error": None,
        "feature_directive": (
            load_prompt('optimize_dispatch', 'features').format(v1=directive.get('reason', '')[:150])
        ),
    })
    return updates
