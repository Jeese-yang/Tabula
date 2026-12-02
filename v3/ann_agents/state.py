"""ANN 训练子图的 LangGraph 状态 —— 对齐 v3/analysis_agents/state.py 的 SupervisorState 风格。

total=False：所有字段可选，节点按需返回增量。
设计依据：v3/docs_开发日志/模型训练智能体.md §4。
"""
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages


class MiningState(TypedDict, total=False):
    """ANN 训练主图状态。"""
    # ---- 输入 ----
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str                    # 会话 ID（日志绑定 + 落盘目录）
    file_path: str                    # 本地 Excel 文件路径
    file_name: str                    # 原始文件名
    user_intent: str                  # 用户目标描述（route 层**重写后**，注入洞察/规划）
    # 用户**原话**（未经 LLM 重写）。2026-09-15 新增，唯一消费方是教训沉淀与检索第③级。
    # ★ 必须与 user_intent 分开：那个是重写句（prompt 要它干净），
    #   教训侧要原话（lesson_meta:62 的字段定义）。实测重写句会把不同任务洗成
    #   同一个模板句，让"相同意图"检索失去分辨力。详见 v3/analysis_agents/state.py 的 user_raw。
    # ★ 必须声明在这里：LangGraph 静默丢弃 schema 外的 key（本项目已踩八次）。
    user_raw: str
    target_column: str | None         # 用户指定的标签列；None 则由洞察推断
    target_user_specified: bool       # 用户是否在入口显式指定了标签列（True 则跳过确认中断）
    target_confirmed: bool            # 标签列是否已经过用户确认（confirm_target 节点写，防重复中断）

    # ---- 数据画像（复用现有 data_profiler）----
    data_profile: dict                # DataProfiler 输出
    sandbox_id: str                   # Daytona sandbox ID

    # ---- 洞察 / 可建模性门控 ----
    mining_insight: dict              # MiningInsight
    can_model: bool                   # 门控结果，False → 终止
    task_type: str                    # MINING_TASK_TYPES 之一
    block_reason: str                 # 不可建模的原因（透传给前端/报告）

    # ---- 模型选择（10-21：一次任务一种模型，见 ml_models.py）----
    model_kind: str                   # skills/ml/<kind>/；缺省 = ann（原有行为）
    sandbox_dead: bool                # 10-22：沙箱没响应 / 模型取不回 → 直接交付已有最优

    # ---- 规划 ----
    training_plan: dict               # TrainingPlan
    selected_skills: list[str]        # skill_select 选出的 ML skill 集合
    baseline_source: dict | None      # A3：首轮基线借鉴历史轨迹快照时的来源与采纳记录

    # ---- 预处理 / 代码 ----
    preprocessing_code: str           # 通过验证的预处理代码
    training_code: str                # 通过验证的训练脚本
    training_code_skill: str          # Skill that generated the current CatBoost fitting function
    training_code_reused: bool

    # ---- 内评审（代码维度）----
    inner_review_passed: bool
    inner_review_issues: list[str]    # 代码问题清单（数据泄露/维度/危险调用等）
    code_retry: int                   # 训练代码重生成计数

    # ---- 沙箱训练产物 ----
    train_metrics: dict               # TrainMetrics
    diagnostic_charts: dict           # {"loss_curve": base64, "confusion": base64, ...}
    model_artifacts: dict             # ModelArtifacts（落盘信息）
    train_error: str | None           # 训练 traceback（用于重生成）
    training_data_sha256: str | None
    training_started_on: str         # 首次执行日期，跨日重放仍归入原任务条目
    training_rounds: list[dict]       # 实际执行的逻辑轮，0 为首次训练；同轮重试覆盖结果
    training_trajectory: dict         # 交付时关联任务、轮记录和胜出资产

    # ---- 外评审 / 优化 ----
    outer_review: dict                # MiningReviewVerdict
    passed: bool                      # 指标是否达标（回边路由依据）
    diagnosis: str                    # DIAGNOSES 之一
    optimize_directive: dict          # {actions, reason, new_hyperparams}
    should_retrain: bool              # optimize_dispatch 路由依据：True 回 codegen，False 交付
    best_metrics: dict                # 跨轮保留的 val 最优 TrainMetrics（超限交付用；mining_memory 消费）
    best_artifacts: dict              # 跨轮保留的 val 最优模型资产（mining_memory 消费）
    global_best: dict                 # 全局最优快照（分级优化唯一传递机制，见 分级优化设计.txt §2）：
                                      # {metric, artifacts, config:{skill,training_plan,preprocessing_code},
                                      #  tier, round}。交付 + 下一级暖启动种子 + 要打破的靶子三合一。
    # 教训 wiki T07：本任务被注入 prompt 的模式 [{pattern_id, signature, kind, decision_point, node}]，
    # 任务结束时据此写 hit / relapse 反馈。★ 必须声明，否则 LangGraph 静默丢弃。
    lesson_injected: list
    # 教训 wiki T12：写代码被打回的错误类别累积 [{src, skill_role, category, exc}]
    # （inner_review_issues / train_error 每轮会被覆盖或清空，所以要另外累积）。★ 必须声明。
    lesson_code_errors: list
    optimize_history: list            # 优化轨迹记忆：每轮 {iteration, val_metric, actions,
                                      # hp_changes, delta, effective}，喂回诊断 + 停滞检测。
                                      # delta/effective 对齐"全局最优基线"，非"上一轮"（见 §3）

    # ---- 死循环兜底（三件套，对齐 review_expert §4.2）----
    review_retry: int                 # 外评审回路计数
    optimize_iteration: int           # 优化轮次计数（每轮=一次重训）
    global_iteration: int             # 全局迭代上限计数（防 codegen↔optimize 互踢）

    # ---- 融合优化循环控制器（决策A，见 分级优化设计.txt §10）----
    no_improve: int                   # 连续多少轮没破全局最优（对 config.optimize_stall_patience）
    in_feature_stage: bool            # 是否已升级到特征工程阶段（plan 优化停滞后进入）
    feature_attempts: int             # 特征工程已试轮数（对 config.max_feature_attempts）
    retrain_target: str               # 重训回边目标：train_codegen（plan 优化）/
                                      # preprocessing_codegen（特征工程）
    feature_directive: str            # 特征工程指令（诊断给的"改什么特征"，注入 preprocessing prompt）
    skill_fixed: bool                 # 决策B：本次是否已做过 skill 模板修复（防重复修，只修一次）

    # ---- 记忆沉淀 ----
    memory_entry: dict                # 本次任务经验条目
    skill_lessons: dict               # skill_select 查阅到的历史教训 {skill: [lessons]}

    # ---- 交付前验证（mining_memory 写，见 ann_predict/README.md §六）----
    delivery_checks: dict             # {arch, smoke, baseline, registered}：
                                      # arch=从 state_dict 反演的网络结构（落 model_arch.json）
                                      # smoke=本地推理复核（验 arch契约/可推理/artifacts同源）
                                      # baseline=sklearn 基线对比（ANN 是否值得用）
                                      # registered=注册表记录（None=被拒，不可用于预测）
