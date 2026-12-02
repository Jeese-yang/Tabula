"""脚本生成子图的 LangGraph 状态 —— 对齐 ann_agents/state.py 的 MiningState 风格。

total=False：所有字段可选，节点按需返回增量。
设计依据：README.md §二（流程）/ §六（重试与 skill 重生成）。

★ 没有 script_mode 字段 —— oneshot/tool 二分已取消（README §三），
  所有脚本统一按"可复用工具"标准：argparse + 三遍验证 + 统一 zip 交付。
"""
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages


class ScriptState(TypedDict, total=False):
    """脚本生成子图状态。

    与 MiningState / PredictState 完全独立（字段无重叠），由父图包装节点驱动，实现隔离。
    """
    # ---- 输入 ----
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str                    # 会话 ID（日志绑定 + 落盘目录 output/{tid}/script/）
    file_path: str                    # 本地 Excel 文件路径（必须有，脚本要处理它）
    file_name: str                    # 原始文件名（进 argparse 示例与说明.txt）
    user_intent: str                  # 用户的需求描述（route 层**重写后**的干净版）
    # 用户**原话**（未经 LLM 重写）。2026-09-15 新增，唯一消费方是教训沉淀与检索第③级。
    # ★ 必须与 user_intent 分开：那个是重写句（prompt / ScriptSpec 要它干净），
    #   教训侧要原话（lesson_meta:62 的字段定义）。实测重写句会把不同任务洗成
    #   同一个模板句，让"相同意图"检索失去分辨力。详见 v3/analysis_agents/state.py 的 user_raw。
    # ★ 必须声明在这里：LangGraph 静默丢弃 schema 外的 key（本项目已踩八次）。
    user_raw: str

    # ---- 数据画像（复用现有 data_profiler，供 intake/plan 知道有哪些列）----
    data_profile: dict                # DataProfiler 输出（★ 画像的是 source_sheet 那张）
    sandbox_id: str                   # Daytona sandbox ID

    # ---- 源 sheet 选择（2026-09-28，见 sheet_pick.py）----
    # 上传的是用户工作簿副本，处理过几次后会有多个 sheet；脚本与验证都按 source_sheet 读。
    sheet_candidates: list[dict]      # scan_sheets 结果 [{name, rows, cols, columns, active}]
    source_sheet: str                 # 本次处理的 sheet（空串 = 读不出 sheet 列表，按默认第一个）
    sheet_pick_needed: bool           # 是否要发 pick_sheet 中断问用户
    sheet_pick_reason: str            # 推荐理由（进 interrupt 话术）

    # ---- 需求结构化 + 确认中断（README §四）----
    script_spec: dict                 # ScriptSpec（需求理解的结构化形态）
    spec_confirmed: bool              # 是否已经用户确认（防重复中断）
    confirm_rounds: int               # 已确认轮数（对 script_config.max_confirm_rounds 兜底）
    revise_feedback: str              # 用户在 confirm_requirement 里给的修正意见（回灌 intake）

    # ---- 规划 ----
    script_plan: dict                 # 输入输出规格 / 处理步骤 / 依赖白名单子集

    # ---- 任务专属 skill（README §五：每次生成，不做复用查找）----
    skill_name: str                   # 本次生成的 skill 名（含 _v2 版本后缀）
    skill_content: str                # skill .md 全文（注入 codegen）
    skill_file_path: str              # skills/generated/script/{date}_{tid}/{name}.md
    skill_lessons: list[str]          # 生成 skill 时查阅到的历史教训（唯一跨任务通道）
    skill_revised: bool               # 是否已重生成过 skill（README §六：只重生成一次）

    # ---- 代码 ----
    script_code: str                  # 当前脚本全文

    # ---- 静态检查（确定性安全闸，README §八）----
    static_passed: bool
    static_errors: list[str]          # 语法 / 黑名单 / 白名单 / __main__ / argparse 问题清单
    static_result: dict               # StaticResult 全量。★ 必须有这个字段：路由靠
                                      # has_dangerous 区分"硬终止"与"回 codegen 重写"，
                                      # 只看 static_passed 这个布尔值分不出来

    # ---- 沙箱验证（三遍：真实 / 缺列 / 空表，README §三）----
    verify_result: dict               # VerifyResult（三遍各自的 stdout/exit_code/判定）
    verify_passed: bool
    verify_error: str                 # 供 codegen 重生成的失败信息（traceback 或"未优雅报错"）
    result_files: dict                # {文件名: base64}，真实文件那遍产出的结果

    # ---- 评审 ----
    script_review: dict               # ScriptReviewVerdict
    review_passed: bool

    # ---- 交付（README §七：统一 zip）----
    deliver_result: dict              # DeliverResult（产物路径清单）
    degraded: bool                    # 降级交付（评审没过但脚本能跑）→ 产物里必须留痕

    # ---- 死循环兜底（三件套，对齐 MiningState）----
    code_retry: int                   # 静态检查/沙箱执行失败重生成计数
    review_retry: int                 # 评审打回重生成计数
    global_iteration: int             # 全局迭代上限计数（防节点间互踢）

    # ---- 终止 ----
    blocked: bool                     # 硬终止（static_review 始终不过 → 绝不交付）
    block_reason: str                 # 终止原因（透传前端）

    # ---- 记忆沉淀 ----
    memory_entry: dict                # 本次任务经验条目

    # ---- 教训 wiki T04：跨节点累积的原始信号（lesson_wiki/harvest/script.py 写/读）----
    # ★ 必须声明：LangGraph 静默丢弃 schema 外 key，症状是事件一条都写不出来、不报错。
    # revise_feedback 会被 script_intake 用完清空，所以修正意见要另存一份累积列表。
    lesson_revise_log: list           # [{round, feedback, spec}]：confirm_spec 每次 revise 追加
    lesson_review_rejects: list       # [{round, issues}]：script_review 每次打回追加
    lesson_injected: list             # T10：本任务被注入进 prompt 的模式（任务结束写 hit / relapse）
