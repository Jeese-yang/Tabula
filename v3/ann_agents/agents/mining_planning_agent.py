"""训练规划节点 —— 产出 TrainingPlan（保守基线 + 优化轮次覆写）。

职责（见 docs_开发日志/模型训练智能体.md §6、§10）：
1. 初始规划：基于 mining_insight 产出保守基线 TrainingPlan
   （[128,256,128] + relu + kaiming + Adam + lr=1e-3 + batch=32 + 早停 +
    分类 cross_entropy / 回归 mse）。
2. 优化覆写：optimize_dispatch 拿到外评审的 optimize_directive 后，
   调 apply_optimize_directive 把诊断动作落成新超参覆写 TrainingPlan。

设计对齐 v3/analysis_agents/agents/planning_agent.py：with_structured_output + 确定性兜底，
LLM 输出经 _sanitize 校验（枚举锁死、激活↔初始化联动）防漂移。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.ann_agents.prompts import load_prompt

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from ...tools.llm_coerce import coerce_float, coerce_int, coerce_int_list
from ..config import mining_config
from ..models import (
    TrainingPlan, MiningInsight,
    LOSS_FUNCTIONS, WEIGHT_INITS, LR_SCHEDULERS, OPTIMIZE_ACTIONS,
)


# ============================================================
# Pydantic 模型（with_structured_output）
# ============================================================

class TrainingPlanModel(BaseModel):
    """with_structured_output 使用的训练规划模型。"""
    hidden_layers: list[int] = Field(
        description=t('mining.mining_planning.neurons_per_hidden_layer_e_g_layers')
    )
    activation: str = Field(description=t('mining.mining_planning.activation_function_relu_tanh'))
    optimizer: str = Field(description=t('mining.mining_planning.optimizer_adam_sgd_rmsprop_default_adam'))
    learning_rate: float = Field(description=t('mining.mining_planning.learning_rate_e_g'))
    batch_size: int = Field(description=t('mining.mining_planning.batch_size_e_g'))
    num_epochs: int = Field(description=t('mining.mining_planning.training_epochs_e_g'))
    use_dropout: bool = Field(description=t('mining.mining_planning.whether_to_use_dropout_true_for_limited'))
    dropout_p: float = Field(description=t('mining.mining_planning.dropout_probability_when_unused'))
    use_batchnorm: bool = Field(description=t('mining.mining_planning.whether_to_use_batchnorm'))
    planner_reasoning: str = Field(description=t('mining.mining_planning.one_sentence_rationale_for_the_hyperparameter_choices'))

    # ★ 数值超参兜底（同 review_expert.score，2026-09-01 真机 22ea00cd）：
    #   任一字段类型不合 → 整个规划节点降级退回保守基线，**那一轮优化白跑**
    #   （优化循环靠 optimize_directive 覆写这些超参，覆写作废＝没优化）。
    #   见过的形态：batch_size=32.0、num_epochs="50轮"、
    #   hidden_layers="128, 256, 128"（写成一句话）、hidden_layers=[128.0, 256.0]。
    #   `_sanitize` 随后会做范围/枚举校验，这里只保证**类型不炸**、能走到它。
    #   判据见 tools/llm_coerce.py。
    @field_validator("hidden_layers", mode="before")
    @classmethod
    def _coerce_layers(cls, v):
        return coerce_int_list(v)

    @field_validator("batch_size", "num_epochs", mode="before")
    @classmethod
    def _coerce_ints(cls, v):
        # default=0：交给 _sanitize 按范围兜回默认值，不在这里替它决定
        return coerce_int(v, default=0)

    @field_validator("learning_rate", "dropout_p", mode="before")
    @classmethod
    def _coerce_floats(cls, v):
        return coerce_float(v, default=0.0)


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = load_prompt('mining_planning', 'system')

_USER_TEMPLATE = load_prompt('mining_planning', 'user')


# ============================================================
# 确定性基线（LLM 失败时兜底 / 作为 sanitize 参考）
# ============================================================

def build_baseline_plan(insight: MiningInsight) -> TrainingPlan:
    """确定性组装保守基线 TrainingPlan（对齐 day06/02 优化版的成熟配置）。"""
    task_type = insight.get("task_type", "multi_cls")
    n_samples = insight.get("n_samples", 0)
    is_imbalanced = insight.get("is_imbalanced", False)

    # 损失函数按任务类型（二分类统一走 cross_entropy）
    loss_function = "mse" if task_type == "regression" else "cross_entropy"
    # 样本少 → 小网络 + dropout 防过拟合
    if n_samples < 200:
        hidden_layers, use_dropout, dropout_p, batch_size = [64, 128, 64], True, 0.3, 16
    else:
        hidden_layers, use_dropout, dropout_p, batch_size = [128, 256, 128], False, 0.0, mining_config.default_batch_size

    return TrainingPlan(
        task_type=task_type,
        hidden_layers=hidden_layers,
        activation="relu",
        loss_function=loss_function,
        optimizer="adam",
        learning_rate=mining_config.default_learning_rate,
        weight_decay=0.0,
        batch_size=batch_size,
        num_epochs=mining_config.default_num_epochs,
        use_dropout=use_dropout,
        dropout_p=dropout_p,
        use_batchnorm=len(hidden_layers) >= 3,
        weight_init="kaiming",  # 配 relu
        lr_scheduler=None,
        lr_scheduler_params={},
        use_early_stopping=True,
        early_stop_patience=mining_config.early_stop_patience,
        val_split=0.2,
        use_class_weight=bool(is_imbalanced and task_type != "regression"),
        grad_clip=None,
        planner_reasoning=(
            t('mining.mining_planning.deterministic_baseline_task_loss_network_sample_size', v1=task_type, v2=loss_function, v3=hidden_layers, v4=n_samples)
        ),
    )


def _init_for_activation(activation: str) -> str:
    """激活↔初始化联动：relu→kaiming，tanh→xavier（day04/01 结论）。"""
    return "xavier" if activation == "tanh" else "kaiming"


def _sanitize_plan(m: TrainingPlanModel, insight: MiningInsight) -> TrainingPlan:
    """校验并组装 LLM 输出：枚举锁死、损失按任务类型、激活↔初始化联动。"""
    task_type = insight.get("task_type", "multi_cls")
    activation = m.activation if m.activation in ("relu", "tanh") else "relu"
    optimizer = m.optimizer if m.optimizer in ("adam", "sgd", "rmsprop") else "adam"
    # 损失函数由任务类型决定，不让 LLM 乱选（分类必 cross_entropy）
    loss_function = "mse" if task_type == "regression" else "cross_entropy"
    # 网络层校验：非空、每层为正整数
    hidden = [h for h in m.hidden_layers if isinstance(h, int) and h > 0] or [128, 256, 128]

    return TrainingPlan(
        task_type=task_type,
        hidden_layers=hidden,
        activation=activation,
        loss_function=loss_function,
        optimizer=optimizer,
        learning_rate=m.learning_rate if m.learning_rate > 0 else mining_config.default_learning_rate,
        weight_decay=0.0,
        batch_size=m.batch_size if m.batch_size > 0 else mining_config.default_batch_size,
        num_epochs=m.num_epochs if m.num_epochs > 0 else mining_config.default_num_epochs,
        use_dropout=m.use_dropout,
        dropout_p=m.dropout_p if 0 <= m.dropout_p < 1 else 0.0,
        use_batchnorm=m.use_batchnorm,
        weight_init=_init_for_activation(activation),
        lr_scheduler=None,
        lr_scheduler_params={},
        use_early_stopping=True,
        early_stop_patience=mining_config.early_stop_patience,
        val_split=0.2,
        use_class_weight=bool(insight.get("is_imbalanced") and task_type != "regression"),
        grad_clip=None,
        planner_reasoning=m.planner_reasoning,
    )


# ============================================================
# 优化覆写（供 optimize_dispatch 调用，见 §10 诊断树）
# ============================================================

def apply_optimize_directive(plan: TrainingPlan, directive: dict) -> TrainingPlan:
    """将外评审的优化 directive 落成新超参，覆写 TrainingPlan。

    directive: {"recommended_actions": [...], "new_hyperparams": {...}, "reason": ...}
    - 先按 new_hyperparams 精确覆写已知字段；
    - 再按 recommended_actions 做启发式调整（LLM 没给具体值时的兜底）。
    保持激活↔初始化联动、枚举合法。
    """
    new_plan: TrainingPlan = dict(plan)  # type: ignore
    actions = [a for a in directive.get("recommended_actions", []) if a in OPTIMIZE_ACTIONS]
    hp = directive.get("new_hyperparams", {}) or {}

    # 1. 精确覆写（只接受已知且合法的字段）
    for key in ("hidden_layers", "activation", "learning_rate", "batch_size",
                "num_epochs", "use_dropout", "dropout_p", "use_batchnorm",
                "weight_decay", "optimizer", "grad_clip", "lr_scheduler",
                "lr_scheduler_params", "use_class_weight"):
        if key in hp:
            new_plan[key] = hp[key]

    # 2. 损失函数（枚举校验；分类恒 cross_entropy）
    if "loss_function" in hp and hp["loss_function"] in LOSS_FUNCTIONS:
        if new_plan["task_type"] == "regression":
            new_plan["loss_function"] = hp["loss_function"]

    # 3. 启发式动作兜底（LLM 未给具体值时）
    for act in actions:
        if act == "add_capacity" and "hidden_layers" not in hp:
            # 限制单层最大 256：沙箱 CPU 限流严重，[512,1024,512] 会超时
            new_plan["hidden_layers"] = [min(h * 2, 256) for h in new_plan["hidden_layers"]]
        elif act == "reduce_capacity" and "hidden_layers" not in hp:
            new_plan["hidden_layers"] = [max(16, h // 2) for h in new_plan["hidden_layers"]]
        elif act == "add_regularization":
            if not new_plan.get("use_dropout"):
                new_plan["use_dropout"], new_plan["dropout_p"] = True, 0.4
            new_plan["use_batchnorm"] = True
            if new_plan.get("weight_decay", 0) == 0:
                new_plan["weight_decay"] = 1e-4
        elif act == "tune_lr" and "learning_rate" not in hp:
            # 无方向时保守减半（多数不达标是发散/震荡）
            new_plan["learning_rate"] = new_plan["learning_rate"] * 0.5
        elif act == "more_epochs" and "num_epochs" not in hp:
            new_plan["num_epochs"] = int(new_plan["num_epochs"] * 1.5)
        elif act == "change_optimizer" and "optimizer" not in hp:
            # 必须真的【换】一个，不能恒设 adam：基线本来就是 adam，恒设等于什么都没做
            # —— 该动作白耗一轮训练（几分钟沙箱开销），且 no_improve 计数照样 +1，
            # 把停滞升级的预算也一起耗掉。adam 卡住时换 SGD+momentum 是常规解法。
            cur = new_plan.get("optimizer", "adam")
            new_plan["optimizer"] = "sgd" if cur == "adam" else "adam"
        elif act == "change_loss" and new_plan["task_type"] == "regression":
            new_plan["loss_function"] = "smooth_l1"
        elif act == "fix_init":
            new_plan["weight_init"] = _init_for_activation(new_plan["activation"])
        elif act == "balance_data" and new_plan["task_type"] != "regression":
            new_plan["use_class_weight"] = True
        elif act == "grad_explode" or act == "tune_batch_size":
            pass  # 由 hp 精确控制

    # 激活↔初始化联动保持一致
    new_plan["weight_init"] = _init_for_activation(new_plan["activation"])
    new_plan["planner_reasoning"] = (
        t('mining.mining_planning.optimization_override_actions_reason', v1=actions, v2=directive.get('reason', '')[:80])
    )
    return new_plan  # type: ignore


# ============================================================
# 节点工厂（初始规划）
# ============================================================

def create_mining_planning_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回可挂到 ANN 训练主图的训练规划节点。

    节点签名：(state: dict) -> dict
    读取：state["mining_insight"]
    写入：state["training_plan"]（TrainingPlan）
    """
    llm = ChatOpenAI(
        base_url=base_url, api_key=api_key, model=model, temperature=0.1,
    ).with_structured_output(TrainingPlanModel, method="function_calling", tool_choice="auto")

    def mining_planning_node(state: dict) -> dict:
        writer = get_stream_writer()
        insight: MiningInsight = state.get("mining_insight", {})

        # 10-21：线性 / 随机森林参数少、经验默认值稳 → 确定性基线，不调 LLM（ANN 照旧）
        from ..sk_models import is_sklearn, build_sklearn_plan, model_label
        from ..trajectory_snapshot import (
            apply_snapshot_to_plan, build_baseline_source, emit_snapshot_lookup_event,
            extract_reusable_params, format_snapshot_prompt, lookup_baseline_snapshot,
        )
        kind = state.get("model_kind")
        task_type = state.get("task_type") or insight.get("task_type")
        from ...lesson_wiki.consult import consult, merged_injected
        snapshot_match = lookup_baseline_snapshot(state)
        suggested_hp: dict = {}
        initial_unadopted: dict[str, str] = {}
        if snapshot_match is not None:
            suggested_hp, initial_unadopted = extract_reusable_params(
                kind or "ann", task_type,
                (snapshot_match.get("detail") or {}).get("training_plan"), insight,
            )
            if not suggested_hp:
                snapshot_match = None

        if kind == "catboost":
            from ..catboost_plan import baseline
            consult("mining", "planning", state, node="mining_planning", writer=writer, inject=False)
            emit_snapshot_lookup_event(writer, snapshot_match)
            plan = baseline(insight)
            out: dict = {"training_plan": plan}
            if snapshot_match is not None:
                plan = apply_snapshot_to_plan("catboost", plan, suggested_hp)
                out["training_plan"] = plan
                out["baseline_source"] = build_baseline_source(
                    snapshot_match, suggested_hp, initial_unadopted, plan,
                )
            writer({"type": "planning_done", "task_type": plan["task_type"],
                    "model_kind": kind, "model_label": "CatBoost"})
            return out
        if is_sklearn(kind):
            # 教训 wiki T07：确定性基线无 prompt → 只查阅不注入（classic 下什么都不做）
            consult("mining", "planning", state, node="mining_planning", writer=writer, inject=False)
            emit_snapshot_lookup_event(writer, snapshot_match)
            plan = build_sklearn_plan(kind, insight)
            out = {"training_plan": plan}
            if snapshot_match is not None:
                plan = apply_snapshot_to_plan(kind, plan, suggested_hp)
                out["training_plan"] = plan
                out["baseline_source"] = build_baseline_source(
                    snapshot_match, suggested_hp, initial_unadopted, plan,
                )
            logger.info(f"mining_planning（{kind}）: {plan}")
            writer({"type": "planning_done", "task_type": plan["task_type"],
                    "model_kind": kind, "model_label": model_label(kind, plan["task_type"]),
                    "reasoning": plan["planner_reasoning"]})
            return out

        writer({"type": "progress", "message": t('mining.mining_planning.planning_the_training_configuration')})
        logger.info("mining_planning_node 开始运行")
        # 教训 wiki T07：wiki 模式下把经验知识库附在用户 prompt 末尾（classic 下 _lw_text=""）
        _lw_text, _lw_injected = consult("mining", "planning", state, node="mining_planning",
                                         writer=writer)
        emit_snapshot_lookup_event(writer, snapshot_match)
        _snap_text = format_snapshot_prompt(snapshot_match, suggested_hp) if snapshot_match is not None else ""

        try:
            user_prompt = _USER_TEMPLATE.format(
                task_type=insight.get("task_type", "multi_cls"),
                n_samples=insight.get("n_samples", 0),
                n_features=insight.get("n_features", 0),
                n_classes=insight.get("n_classes") or t('mining.mining_planning.not_applicable_to_regression'),
                is_imbalanced=insight.get("is_imbalanced", False),
                notes=insight.get("notes", "")[:300],
            )
            if _lw_text:
                user_prompt = f"{user_prompt}\n\n{_lw_text}"
            if _snap_text:
                user_prompt = f"{user_prompt}\n\n{_snap_text}"
            result: TrainingPlanModel = llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=user_prompt),
            ])
            plan = _sanitize_plan(result, insight)
            if snapshot_match is not None:
                plan = apply_snapshot_to_plan("ann", plan, suggested_hp, only_non_schema=True)
            logger.info(
                f"mining_planning 完成: task={plan['task_type']}, loss={plan['loss_function']}, "
                f"layers={plan['hidden_layers']}, lr={plan['learning_rate']}, "
                f"opt={plan['optimizer']}, init={plan['weight_init']}"
            )
            writer({"type": "planning_done", "task_type": plan["task_type"],
                    "hidden_layers": plan["hidden_layers"], "loss": plan["loss_function"]})
        except Exception as e:
            logger.warning(f"mining_planning LLM 调用失败，降级: {e}")
            writer({"type": "progress", "message": t('mining.mining_planning.training_planning_running_in_fallback_mode_baseline')})
            plan = build_baseline_plan(insight)
            if snapshot_match is not None:
                plan = apply_snapshot_to_plan("ann", plan, suggested_hp, only_non_schema=False)
            _lw_injected = []           # LLM 没跑通 → 经验没进 prompt，不计 hit

        out = {"training_plan": plan, **merged_injected(state, _lw_injected)}
        if snapshot_match is not None:
            out["baseline_source"] = build_baseline_source(
                snapshot_match, suggested_hp, initial_unadopted, plan,
            )
        return out

    return mining_planning_node
