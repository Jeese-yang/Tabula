"""LangGraph 状态定义"""
from typing import Annotated, TypedDict
from langchain_core.messages import AnyMessage
from langgraph.graph import add_messages


class SupervisorState(TypedDict, total=False):
    """主管代理的状态。

    total=False：所有字段可选，节点按需返回部分字段即可。
    新增字段见 IMPLEMENTATION_PLAN.md §2.1。
    """
    # ---- 原有字段 ----
    messages: Annotated[list[AnyMessage], add_messages]
    file_path: str              # 本地 Excel 文件路径
    file_name: str              # 原始文件名
    data_profile: dict          # DataProfiler 输出的结构化数据
    analysis_plan: list[str]    # 分析计划：["loading", "cleaning", "stats", "viz"]
    sandbox_id: str             # Daytona sandbox ID
    executed_code: list[dict]   # 所有已执行的代码段
    chart_files: list[str]      # 生成的图表文件列表
    report: str                 # 最终 Markdown 报告
    thread_id: str              # 会话 ID
    streamlit_code: dict        # 各阶段的 Streamlit 代码片段 {"visualization": "..."}
    dashboard_url: str          # Streamlit 仪表盘预览 URL
    screenshots: dict           # 各阶段截图 {stage: base64_str}

    # ---- 新增：理解 & 规划 ----
    insight_report: dict        # InsightReport（insight_agent 输出）
    execution_plan: dict        # ExecutionPlan（规划子智能体输出）
    user_intent: str            # 用户任务意图（route 层**重写后**的干净描述）
    # ★★ 用户**原话**（前端发来的那句，未经 LLM 重写）。2026-09-15 新增。
    #   为什么必须与 user_intent 分成两个字段（真机两轮实测逼出来的）：
    #   两类消费方要的东西**相反**——
    #     · review_expert / ui_design 的 prompt、skill_trials 账本 → 要**重写后**的
    #       干净描述（去掉"那个啥、帮我看看"这类噪声，模型才好用）
    #     · 教训沉淀与检索第③级 → 要**原话**（lesson_meta 的字段注释早就写明
    #       "★ 用户原话，不是 LLM 转写过的"）
    #   挤在一个名字里的代价实测过：route 重写会把行列数与列名清单塞进句子，
    #   于是所有任务被洗成同一个模板句 ——
    #     同一诉求 用户原话 0.657 / 重写长句 0.420（阈值 0.45，差一点点）
    #     **两份完全不同的表**的重写长句彼此却有 0.616
    #   信噪是反的，调阈值救不回来（调到 0.42 以下先冲进来的是跨表噪声）。
    #   ⚠ 这不是"写了没人读"，是**读了但读的是错的那个** —— 8-31 补 user_intent
    #     时它只有 prompt 一个消费方，接 cleaned 是对的；第三步加了第二个
    #     消费方，两者要求相反，而这件事没人注意到。
    user_raw: str

    # ---- 新增：UI 设计 ----
    layout_plan: dict           # LayoutPlan（ui_design 子智能体输出，含 ChartSpec 列表）

    # ---- 新增：数据清洗 ----
    cleaning_code: str          # 通过验证的清洗代码
    cleaning_summary: str       # 清洗操作摘要（注入报告 + 记忆）

    # ---- 新增：外层评审 ----
    review_comparison: dict     # 外层评审结构化结论
    review_score: float         # 外层评审打分（1-10，支持小数）
    review_retry: int           # 外层评审回路计数
    supervisor_directive: dict  # 主管根据评审建议的分派 {target, reason, suggestion}
    global_iteration: int       # 全局迭代上限计数（防 A→B→A 互踢）
    visual_review_passed: bool  # 评审回边路由依据（外层评审是否通过）
    chart_results: list[dict]   # 分析子图回传的每图结果（评审依据之一）
    # 图表证据的确定性读数（tools/chart_evidence.compute_chart_metrics 产出）：
    # 列复用矩阵 / 图型分布 / 列覆盖率 / unrealizable 具体原因。
    # ★ 必须声明在这里：LangGraph 静默丢弃 schema 外的 key（同 SkillGenState._plan 的坑）。
    # 存在的意义：评审分数是饱和的（门槛 9 + "有瑕疵就扣到 8 以下"），改进前后都是 8 分以下，
    # 分数变化读不出"这轮重写有没有用"，只能靠这几个可比较的数字。
    chart_metrics: dict
    # 每张图的"读图得结论"（chart_insights 节点产出）：{chart_id: 结论文字}。
    # ★ 同样必须声明在这里（LangGraph 静默丢弃 schema 外 key，本项目已踩四次）。
    # 值是**纯文字**，不含代码：st.caption(...) 那层外壳由 _assemble_sections 用 !r 生成，
    # 这样 LLM 的输出空间里不存在"写坏代码"这个失败模式（它不产出可执行文本）。
    # 三个消费方：① app.py 每图下方的说明 ② 报告（此前完全不看图，只能从代码逻辑推趋势）
    # ③ review_expert 的"图文一致"判据（此前只有截图+报告两方，缺第三方对照）。
    chart_insights: dict

    # ---- 新增：外评审二选一中断（review_choice，2026-09-10）----
    # ★ 必须声明在这里：LangGraph **静默丢弃** schema 外的 key（本项目已踩六次：
    #   _plan / chart_metrics / chart_insights / _raw_model / 一图两名 / user_intent）。
    #   漏声明的症状不是报错，而是 refine_directive 永远读到空 feedback ——
    #   "用户写的意见被吞掉"且日志里毫无痕迹。
    review_choice_feedback: str  # 用户在中断里补充的意见（喂给 refine_directive）
    # 已经问过用户的那一轮 review_retry 值。
    # ★ 记轮次而不是 bool：MAX_REVIEW_RETRY=2 意味着评审最多判两轮不合格，
    #   用 bool 会让**第二轮不再问用户**（第一轮把它置 True 就再也回不去了），
    #   于是第二轮悄悄退回"LLM 单方面决定"—— 正是这次改动要消除的行为。
    review_choice_round: int
    # 教训 wiki T03：上一轮评审打回时的读数 {digest, round}，下一轮评审进门时
    # 与本轮读数配成"按评审建议重做有没有用"的事件（lesson_wiki/harvest/analysis.py）。
    # ★ 必须声明：漏了 LangGraph 静默丢弃，症状是分派事件一条都写不出来、不报错。
    lesson_review_pending: dict
    # 教训 wiki T10：本任务被注入进 prompt 的模式（任务结束时写 hit / relapse）。必须声明，理由同上。
    lesson_injected: list

    # ---- 新增：记忆 ----
    memory_entry: dict          # 本次任务沉淀的经验条目
    skill_lessons: dict         # skill_select 固定步骤查阅到的历史教训 {skill: [lessons]}


class CodeGenState(TypedDict, total=False):
    """代码生成子图的状态。

    total=False：节点按需返回部分字段。
    新增字段见 IMPLEMENTATION_PLAN.md §2.2（支持 ChartSpec 循环）。
    """
    # ---- 原有字段 ----
    data_profile: dict          # 数据结构
    analysis_plan: list[str]    # 分析计划
    file_path: str              # 本地数据文件路径（dry_run 需要）
    thread_id: str              # 会话 ID（用于日志 thread_id 绑定，透传自主图）
    current_stage: str          # 当前阶段：loading/cleaning/stats/viz
    current_stage_index: int    # 当前阶段索引（用于推进，避免 give_up 死循环）
    sandbox_id: str             # 沙箱 ID
    executed_code: list[dict]   # 已执行的代码段
    pending_code: str           # 待执行的代码
    pending_purpose: str        # 代码目的
    check_errors: list[str]     # 语法检查错误
    retry_count: int            # 当前代码段的重试次数
    chart_files: list[str]      # 生成的图表文件
    streamlit_code: dict        # 各阶段的 Streamlit 代码片段
    screenshots: dict           # 各阶段截图 {stage: base64_str}
    visual_review_result: str   # 视觉评审结果（JSON 字符串）
    visual_review_passed: bool  # 是否通过视觉评审
    visual_retry_count: int     # 视觉评审重试次数
    # 截图与用户所见不一致时的统计（2026-09-14，真机 32519bc8）：
    # {"charts_total", "charts_visible", "message"}。空/缺 = 一致。
    # ★ 必须在这里声明：LangGraph **静默丢弃** schema 外的 key
    #   （_plan / chart_metrics / chart_insights / _raw_model / user_intent
    #   已经栽过五次），漏声明的表现不是报错而是"这个守门恒不生效"。
    visibility_mismatch: dict

    # ---- 新增：ChartSpec 循环（见 IMPLEMENTATION_PLAN.md §3）----
    layout_plan: dict           # 透传，按 ChartSpec 循环的依据
    current_chart_index: int    # 按图推进的索引
    chart_results: list[dict]   # 每张图的生成结果 {chart_id, code, success, unrealizable, ...}
    _skip_current: bool         # 逃生口标记：当前 ChartSpec 不可实现，跳过代码生成/收集
    skill_lessons: dict         # skill_select 查阅到的历史教训 {skill: [lessons]}，透传给 codegen
    # 上游连接故障的当项重试计数（与 retry_count 分开记）。
    # ★ 分开的理由：retry_count 是"代码写错了"的预算，网络抖动不该消耗它 ——
    #   否则一次上游故障就把这张图的修错机会烧光（真机 8330fe33 就是这么丢图的）。
    _net_retry: int
    _retry_codegen: bool        # 网络重试标记：路由据此直接回 codegen，不进 error_handler
    # 用户**原话**（主图 SupervisorState.user_raw 的透传副本）。
    # ★ 必须声明在这里：LangGraph 静默丢弃 schema 外的 key（本项目已踩四次，
    #   _plan / chart_metrics / chart_insights / _raw_model）。
    # 唯一消费方是 unrealizable 教训的元数据 —— 教训按"相同意图"检索时靠这一维对号，
    # 此前它恒为空串，攒出来的教训永远匹配不上。
    # ★★ 2026-09-15：源头从 `user_intent`（route 重写句）换成 `user_raw`（原话）。
    #   字段名沿用 user_intent 是因为它对应教训记录里的 `user_intent` 元数据字段，
    #   而那个字段的定义一直是"用户原话，不是 LLM 转写过的"（lesson_meta:62）——
    #   所以这里改的是**喂对了源头**，不是改语义。理由详见 SupervisorState.user_raw。
    user_intent: str
