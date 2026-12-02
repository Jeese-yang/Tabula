"""S4 验证 —— 接入主图 + 对接文档三方一致性，不调 LLM、不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.script_agents.verify_s4

两件事：
1. **接入正确**：router 认 script、主管图有 script 分支、resume 能驱动脚本子图。
2. **文档不说谎**（对齐 ann_predict/_doc_selftest 的做法）：
   对接文档是给前端看的【契约】，文档写错比不写更坑 ——
   前端照着 `data.zip` 写下载按钮，代码里没这字段就是运行时报错，
   而这类错误在后端自测里永远不会暴露（后端自己不读自己的文档）。

★ 断言一律落在【真实生效的对象】上，不是它的文本表示。
  这个项目已经栽过三次（见 script_agents/README.md 的 S1/S2/S3 完成记录）：
  最近一次就是"在 main.py 源码里搜字符串"通过了、改成查真实集合才发现事件没登记。
  所以事件名查 _ROUTE_SSE_EVENTS 集合、路由查编译后的图、意图查 ROUTE_INTENTS。
"""
from __future__ import annotations

import glob
import inspect
import os
import re

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


DOC_PATH = os.path.join("v3", "docs_开发日志", "对接文档.txt")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _script_src() -> str:
    """script_agents 下所有 py 源码拼一起（找 writer/interrupt 用）。"""
    return "".join(_read(f) for f in glob.glob(
        os.path.join("v3", "script_agents", "**", "*.py"), recursive=True))


def main() -> int:
    print("=" * 60)
    print("S4 验证：接入主图 + 对接文档一致性")
    print("=" * 60)

    doc = _read(DOC_PATH)
    src = _script_src()

    # ============================================================
    print("\n[1] 路由接入（intent 枚举 + 规则兜底 + prompt 判据）")
    from v3.agents.router_agent import (
        ROUTE_INTENTS, _ANALYSIS_KWS, _SCRIPT_KWS, _SYSTEM_PROMPT, _rule_based_route,
    )

    check("★ ROUTE_INTENTS 含 script（查真实集合，不是搜源码）",
          "script" in ROUTE_INTENTS, str(sorted(ROUTE_INTENTS)))
    check("LLM prompt 里有 script 的定位说明", "script：" in _SYSTEM_PROMPT)
    # ★ prompt 里列举的子智能体必须与 ROUTE_INTENTS 严格一致。
    #   原先 prompt 写"五个子智能体"却列了 6 个（加 script 之前就已脱节）——
    #   这种数字与列表不同步的措辞会让 LLM 误以为漏了一个，故改成不带计数。
    # 直接按"行首 - <名字>："提取，不靠上下文措辞定位（措辞一改断言就废）。
    # prompt 里同样格式的还有 RouteDecision 各字段的说明行，先排掉。
    _FIELD_BULLETS = {"cleaned_query", "target_column", "confidence",
                      "needs_clarify", "clarify_question", "reasoning", "intent"}
    _listed = set(re.findall(r"^- ([a-z_]+)：", _SYSTEM_PROMPT,
                             re.MULTILINE)) - _FIELD_BULLETS
    check("★ prompt 列举的意图与 ROUTE_INTENTS 一致（防列表与枚举脱节）",
          _listed == ROUTE_INTENTS,
          f"prompt={sorted(_listed)} 枚举={sorted(ROUTE_INTENTS)}")
    check("prompt 不写死子智能体个数（数字会随新增而脱节）",
          not re.search(r"[一二三四五六七八九]个子智能体", _SYSTEM_PROMPT))
    check("LLM prompt 里有 analysis vs script 的判据",
          "analysis 与 script" in _SYSTEM_PROMPT)
    check("prompt 说明了区别在交付物（谁来跑）",
          "我们这边跑" in _SYSTEM_PROMPT and "用户自己跑" in _SYSTEM_PROMPT)

    prof = {"row_count": 10, "column_count": 2,
            "columns": [{"name": "部门"}, {"name": "金额"}]}
    ROUTE_CASES = [
        ("帮我写个脚本按部门拆表", "script", "明确要脚本"),
        ("做个工具，以后每个月我自己跑", "script", "复用信号"),
        ("生成一个批量去重的程序", "script", "程序+批量"),
        ("帮我拆分这个表", "script", "纯搬运整形"),
        ("写个脚本分析这个表", "script", "★ script 词优先于 analysis 词"),
        # ---- A2 新增：四种数据加工形态都要能进 script ----
        ("帮我按地区汇总销售额和订单数", "script", "★ 形态②汇总出新表"),
        ("做个透视表，行是地区列是月份", "script", "★ 形态②透视"),
        ("加一列利润率等于利润除以金额", "script", "★ 形态③加计算列"),
        ("帮我算一列占比", "script", "★ 形态③算一列"),
        ("按客户身份证号去重，保留最新一条", "script", "★ 形态④去重"),
        ("把这个表清洗一下，去掉空行", "script", "★ 形态④清洗"),
        ("按地区分组统计一下总额", "script", "★ 复合词『分组统计』收，裸『统计』不收"),
        ("这列日期格式转换成年月日", "script", "格式转换"),
        # ---- 反向：这些必须仍判 analysis（防新词把分析需求吞掉）----
        ("分析一下这个表的销售趋势", "analysis", "要结论"),
        ("看看这数据有什么规律", "analysis", "要规律"),
        ("帮我做个可视化仪表盘", "analysis", "★ 要图不要表"),
        ("统计一下各部门情况", "analysis", "★★ 裸『统计』是中立词，不能被 script 抢走"),
        ("这个数据说明了什么问题", "analysis", "★ 要结论"),
        ("生成一份分析报告", "analysis", "★ 要报告"),
        ("训练一个模型预测销售额", "mining", "不能被 script 抢走"),
    ]
    for msg, expect, why in ROUTE_CASES:
        got = _rule_based_route(msg, True, prof).intent
        check(f"规则兜底：{msg!r} → {expect}（{why}）", got == expect, f"实际 {got}")

    # ★ 中立词一律不能进 script 词表（A2 扩表时定的判据）：
    #   判断标准是"这个词单独出现时是否已指明产出是一张新表"。
    #   宁可漏判（用户会再说一遍/走歧义中断），不要错判（用户要报告却拿到脚本）。
    for neutral, why in (("处理", "『处理下这个表』两义"),
                         ("统计", "『统计各部门情况』两义，且它在 _ANALYSIS_KWS 里"),
                         ("计算", "『计算增长率』可能只是想知道数值"),
                         ("分析", "analysis 的核心词")):
        check(f"★ _SCRIPT_KWS 不含中立词『{neutral}』（{why}）",
              neutral not in _SCRIPT_KWS)
    # ★ 两个词表不能有交集：同一个词既在 script 又在 analysis，
    #   意味着命中它的句子走哪条全看判断顺序 —— 那是隐式的、改一行顺序就翻的行为。
    _overlap = set(_SCRIPT_KWS) & set(_ANALYSIS_KWS)
    check("★ _SCRIPT_KWS 与 _ANALYSIS_KWS 无交集（否则分流靠判断顺序碰运气）",
          not _overlap, f"重叠 {sorted(_overlap)}")
    check("_SCRIPT_KWS 含交付物名词与复用信号",
          {"脚本", "工具", "程序"} <= set(_SCRIPT_KWS)
          and {"以后", "每个月"} <= set(_SCRIPT_KWS))
    check("★ _SCRIPT_KWS 覆盖四种数据加工形态（A2）",
          {"拆表", "合并"} <= set(_SCRIPT_KWS)          # ①
          and {"汇总", "透视", "分组统计"} <= set(_SCRIPT_KWS)   # ②
          and {"加一列", "算一列", "计算列"} <= set(_SCRIPT_KWS)  # ③
          and {"去重", "清洗", "填充"} <= set(_SCRIPT_KWS),      # ④
          str(sorted(_SCRIPT_KWS)))

    # ★ 硬防线①（LLM 误判 chat 时的确定性纠偏）必须也认 script 词。
    #   2026-08-05 之前这里只查 mining/analysis/predict，于是"帮我按地区汇总"
    #   被误判 chat 后无人纠偏（那三个词表都不含"汇总"），一路留在 chat 里。
    _route_src = inspect.getsource(
        __import__("v3.agents.router_agent", fromlist=["create_router"]).create_router)
    check("★ 有文件纠偏分支查了 _SCRIPT_KWS（否则加工类需求误判 chat 后无人救）",
          "_SCRIPT_KWS" in _route_src)
    check("★ mining+analysis 双命中的歧义分支排在 script 之前"
          "（真歧义要让用户选，不能因句里有『汇总』就归 script）",
          _route_src.index("hit_mining and hit_analysis")
          < _route_src.index("elif hit_script"))

    # prompt 侧：四种加工形态与"要表还是要结论"判据都要写进去
    check("★ prompt 写了『要表 → script，要结论 → analysis』这条主判据",
          "一张新的表" in _SYSTEM_PROMPT and "一段结论" in _SYSTEM_PROMPT)
    check("prompt 列出了四种数据加工形态",
          "拆表/合表" in _SYSTEM_PROMPT and "分组汇总出新表" in _SYSTEM_PROMPT
          and "加计算列" in _SYSTEM_PROMPT and "清洗去重" in _SYSTEM_PROMPT)
    check("★ prompt 提醒『汇总/计算』最易误判成 analysis",
          "很容易误判成 analysis" in _SYSTEM_PROMPT)

    # ---- 硬防线②b：规则与 LLM 在 analysis/script 分歧 → 视为歧义问用户 ----
    # ★ 2026-08-06 真机："按主力品类汇总每个品类近一年投诉总次数"
    #   LLM 判 analysis(0.97)、规则判 script（命中"汇总"），两者矛盾但当时无人调解：
    #   硬防线① 只在 intent 是 chat 时才跑（hit_script 根本没参与），
    #   规则兜底只在 LLM 抛异常时才用 —— 于是 LLM 高置信直接赢，用户拿到分析报告。
    #   这句话确实是真歧义（没有任何交付物信号），本该走 route_interrupt 让用户选。
    print()
    print("  ── 规则/LLM 分歧 → 澄清（★ 真机漏判：高置信也不该替用户拍板）──")
    import v3.agents.router_agent as _R

    _PROF = {"row_count": 2800, "column_count": 3,
             "columns": [{"name": "主力品类"}, {"name": "投诉次数"}, {"name": "日期"}]}

    class _FakeResult:
        def __init__(self, intent):
            self.intent = intent
            self.cleaned_query = "x"
            self.target_column = ""
            self.confidence = 0.97      # ★ 高置信：证明判据不看 confidence
            self.needs_clarify = False
            self.clarify_question = ""
            self.reasoning = "r"

    def _route_with(llm_intent, msg, has_file=True):
        """把 router_agent 自己引用的 ChatOpenAI 换掉（★ 打在模块属性上，
        不是 langchain_openai 上 —— 后者对已 import 的名字无效，实测会静默走真网络）。"""
        _orig = _R.ChatOpenAI

        class _Stub:
            def __init__(self, **kw):
                pass

            def with_structured_output(self, *a, **k):
                return type("L", (), {"invoke": lambda s, m: _FakeResult(llm_intent)})()

        _R.ChatOpenAI = _Stub
        try:
            return _R.create_router("http://x", "k", "m")(
                msg, has_file=has_file, profile=_PROF)
        finally:
            _R.ChatOpenAI = _orig

    _DISPUTED = "按“主力品类”汇总每个品类所有用户的近一年投诉总次数"
    check("前提：规则对这句判 script（命中『汇总』）",
          _rule_based_route(_DISPUTED, True, _PROF).intent == "script")
    _d = _route_with("analysis", _DISPUTED)
    check("★★ LLM=analysis 而规则=script → needs_clarify=True（交用户选，别替他拍板）",
          _d["needs_clarify"] is True, str(_d))
    check("★ 分歧时 intent 保持 LLM 的判断（interrupt 里用户可改，不擅自改写）",
          _d["intent"] == "analysis", str(_d))
    # 反向：一致时不能无端澄清（否则每次都弹框，体验更糟）
    for _li, _msg, _why in (
        ("analysis", "分析一下销售趋势和规律", "都判 analysis"),
        ("script", "帮我写个脚本按品类拆表", "都判 script"),
    ):
        check(f"一致（{_why}）→ 不澄清",
              _route_with(_li, _msg)["needs_clarify"] is False)
    check("★ mining 不掺和这条判据（训练/分析二义另有硬防线①）",
          _route_with("mining", "训练模型预测投诉次数")["intent"] == "mining")
    check("★ 无文件时不掺和（谈不上数据加工）",
          _route_with("analysis", _DISPUTED, has_file=False)["needs_clarify"] is False)

    # 下游必须真的会 interrupt：needs_clarify + analysis + 有文件 → route_interrupt
    _sup = inspect.getsource(
        __import__("v3.graph.supervisor", fromlist=["x"]).create_supervisor_agent)
    check("★ 下游 route_dispatch 对 needs_clarify+有文件走 route_interrupt（不是无状态 clarify）",
          "route_interrupt" in _sup and "if not has_file else" in _sup)

    # ============================================================
    print("\n[2] 主管图接入（★ 查编译后的图，不是源码）")
    import v3.main as m

    check("script_agent 构建成功", m.script_agent is not None,
          m._script_build_error)
    check("main_agent 构建成功", m.main_agent is not None,
          m._main_agent_build_error)

    g = m.main_agent.get_graph()
    nodes = {n for n in g.nodes if n not in ("__start__", "__end__")}
    edges = {(e.source, e.target) for e in g.edges}
    check("主管图有 script 节点", "script" in nodes, str(sorted(nodes)))
    check("route → script 边存在", ("route", "script") in edges)
    check("★ route_interrupt → script 边存在（歧义选了'生成脚本'要能进去）",
          ("route_interrupt", "script") in edges)
    check("script → END 边存在", ("script", "__end__") in edges)

    # resume：confirm_requirement 在子图内发起，resume 必须能直接驱动脚本子图
    check("★ _resumable_agent('script') 能拿到脚本子图（否则 resume 找不到图会 409）",
          m._resumable_agent("script") is not None)
    check("_resumable_agent 其余意图未被破坏",
          all(m._resumable_agent(i) is not None
              for i in ("__route__", "mining", "analysis", "predict")))

    # /health 暴露就绪状态
    import asyncio

    health = asyncio.run(m.health())
    check("/health 有 script_agent_ready", "script_agent_ready" in health,
          str(sorted(health)))
    check("/health 的 script_agent_ready 为 True", health.get("script_agent_ready"))

    # ============================================================
    print("\n[3] 事件名三方一致（文档 = 代码发出 = SSE 白名单）")
    from v3.main import _ROUTE_SSE_EVENTS, _SCRIPT_SSE_EVENTS

    for ev in ("script_intake_done", "skill_generated", "script_verified",
               "script_delivered"):
        in_doc = ev in doc
        emitted = f'"type": "{ev}"' in src
        listed = ev in _ROUTE_SSE_EVENTS
        check(f"{ev} 三方一致", in_doc and emitted and listed,
              f"文档={in_doc} 代码发出={emitted} 白名单={listed}")

    check("_SCRIPT_SSE_EVENTS 全部并入 _ROUTE_SSE_EVENTS",
          _SCRIPT_SSE_EVENTS <= _ROUTE_SSE_EVENTS,
          str(_SCRIPT_SSE_EVENTS - _ROUTE_SSE_EVENTS))

    # 反向：代码发出的每个事件都必须登记，防"新增事件忘登记"（登记漏了会静默降级成 progress）。
    # ★ 只扫 writer({...}) 里的 type —— 不能扫全文的 '"type": "..."'：
    #   script_memory 落盘的 entry 里也有个 type 字段（"script_generation"），
    #   那是记忆条目的类型、不是 SSE 事件，扫全文会把它当漏登记的事件误报。
    emitted_all = set(re.findall(r'writer\(\{\s*"type":\s*"([a-z_]+)"', src)) - {
        "progress", "think", "think_done"}
    check("★ 代码发出的事件全部已登记（反向查，防新增事件忘登记）",
          emitted_all <= _ROUTE_SSE_EVENTS,
          f"未登记: {emitted_all - _ROUTE_SSE_EVENTS}")
    check("反向扫描确实抓到了事件（防正则写错导致空集恒过）",
          len(emitted_all) >= 4, str(emitted_all))

    # ============================================================
    print("\n[4] interrupt kind 与 resume 动作（文档 = 代码）")
    check("文档写了 confirm_requirement", "confirm_requirement" in doc)
    check("代码真的 interrupt 发出 confirm_requirement",
          '"kind": "confirm_requirement"' in src)
    check("★ 文档说明它是【必经流程】而非异常兜底（前端不实现会卡住）",
          "必经流程" in doc and "卡住" in doc)

    from v3.script_agents.agents.script_intake import _resolve_answer

    check("文档写的 action=confirm 代码认",
          '"action":"confirm"' in doc.replace(" ", "")
          and _resolve_answer({"action": "confirm"}) == ("confirm", ""))
    check("文档写的 action=revise 代码认",
          '"action":"revise"' in doc.replace(" ", "")
          and _resolve_answer({"action": "revise", "feedback": "x"}) == ("revise", "x"))
    # 文档承诺的三条容错必须真的存在
    check("容错：revise 无 feedback → confirm（文档承诺）",
          _resolve_answer({"action": "revise"}) == ("confirm", ""))
    check("容错：裸字符串 → revise 的 feedback（文档承诺）",
          _resolve_answer("改成按月份") == ("revise", "改成按月份"))
    check("容错：空/None → confirm（文档承诺）",
          _resolve_answer(None) == ("confirm", "")
          and _resolve_answer("") == ("confirm", ""))

    # ambiguous_intent 的 script 选项
    from v3.graph import supervisor as sup

    sup_src = inspect.getsource(sup)
    check("ambiguous_intent 会给出 script 选项",
          '"value": "script"' in sup_src)
    check("文档说明 options 是动态列表（前端不能硬编码两个按钮）",
          "动态" in doc and "不要硬编码" in doc)

    # ============================================================
    print("\n[5] 文档承诺的字段 = 代码真的返回")
    from v3.script_agents.agents import deliver as dl

    dl_src = inspect.getsource(dl)
    # script_delivered 事件字段
    for field in ("review_passed", "degraded", "degraded_note", "zip",
                  "script", "result_count", "zip_failed"):
        check(f"script_delivered.{field}：文档写了且代码发了",
              field in doc and f'"{field}"' in dl_src)

    # script_verified 事件字段
    from v3.script_agents.agents import sandbox_verify as sv

    sv_src = inspect.getsource(sv)
    for field in ("all_passed", "cases", "output_files"):
        check(f"script_verified.{field}：文档写了且代码发了",
              field in doc and f'"{field}"' in sv_src)
    for case in ("real", "missing_col", "empty"):
        check(f"文档写了验证 case {case}", f'"{case}"' in doc or case in doc)

    # ★ 事件里的 cases[].reason 与 state 里的 verdict_reason 是【同一个东西两个名字】
    #   （发事件时改了名）。这个不一致坑过一次：真机断言按 verdict_reason 读事件，
    #   永远拿到空串，于是"保真检查有没有跑"根本没验到、却显示 FAIL。
    #   前端只看得到事件，所以文档必须写 reason；这里断言两边都在。
    check("★ 事件用 cases[].reason（不是 verdict_reason）",
          '"reason": c["verdict_reason"]' in sv_src)
    check("文档写的是 reason（前端按事件字段读）",
          "reason" in doc and "{case, passed, reason}" in doc)

    # interrupt summary 字段（前端按固定 key 读）
    from v3.script_agents.agents.script_intake import _spec_summary_for_user

    summary_keys = set(_spec_summary_for_user({}))
    for k in ("task_summary", "input_columns", "steps", "output_desc", "deps"):
        check(f"confirm_requirement.summary.{k}：文档写了且代码有",
              k in doc and k in summary_keys)

    # GET 端点返回字段
    ep_src = inspect.getsource(m.get_script_artifact)
    for field in ("zip", "script", "results", "readme", "readme_text",
                  "degraded", "zip_failed"):
        check(f"GET /script/artifact 返回 {field}：文档写了且代码有",
              field in doc and f'"{field}"' in ep_src)

    # ============================================================
    print("\n[6] 端点与路径（文档写的 URL 真的注册了）")
    routes = {getattr(r, "path", "") for r in m.app.routes}
    check("★ /script/artifact/{thread_id} 已注册（查真实路由表）",
          "/script/artifact/{thread_id}" in routes,
          str(sorted(p for p in routes if "script" in p)))
    check("文档写了这个端点", "/script/artifact/{thread_id}" in doc)
    check("文档写了产物走 /output 静态路径", "/output/" in doc)

    # ============================================================
    print("\n[7] 文档必须交代的两件事（不说就是坑用户）")
    # ★ 2026-08-03：原第 1 条是"文档要写明需要装 Python"。已改成相反的要求 ——
    #   交付物里 result/ 是零依赖的，前端要**先展示结果**，不要把装 Python 摆在前面
    #   （那是想重复跑的人才关心的，说明.txt 里写清楚就够）。
    check("★ 文档要求前端先展示结果、脚本在后（结果零依赖，脚本才要 Python）",
          "结果在前" in doc and "脚本在后" in doc)
    check("文档说明了 results 的 URL 要走 GET 才有（事件里只有 result_count）",
          "result_count" in doc and "走 GET" in doc)
    check("★ 文档要求 degraded=true 时显著提示",
          "degraded" in doc and "显著提示" in doc)
    check("★ 文档写明 readme_text 是纯文本不是 markdown（丢给渲染器会错乱）",
          "纯文本" in doc)
    check("文档说明了 zip_failed 的降级处理",
          "zip_failed" in doc and "分别下载" in doc)

    # ============================================================
    print("\n[8] think stage 与文档一致")
    check("文档写了 script_intake stage", '"script_intake"' in doc)
    check("文档写了 script_review stage", '"script_review"' in doc)
    check("代码真的发 stage=script_intake",
          'stage="script_intake"' in src)
    check("代码真的发 stage=script_review",
          'stage="script_review"' in src)
    check("★ 文档提示 think 在 interrupt 之前（前端要先收束气泡再弹框）",
          "先让思考气泡收束" in doc or "本中断【之前】" in doc)

    # ============================================================
    print("\n[9] 变更摘要与总览（前端只看开头也不会漏）")
    check("头部有 2026-08-03 变更摘要", "2026-08-03 变更摘要" in doc)
    check("摘要提到新 intent", "intent 多一种 script" in doc)
    check("摘要提到新 interrupt kind", "新增 1 种 interrupt kind" in doc)
    check("摘要提到新端点", "GET /script/artifact/{thread_id}" in doc)
    check("摘要提到 /health 新字段", "script_agent_ready" in doc)
    check("接口清单里有脚本生成分组", "脚本生成" in doc)
    check("route_decision.intent 枚举已含 script",
          "chat | analysis | mining | predict | script" in doc)
    check("文档顶部日期已更新", "截至 2026-08-03" in doc)

    print()
    print("=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
