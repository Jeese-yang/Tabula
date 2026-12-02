"""本地 Streamlit 仪表盘部署管理 — 取代沙箱部署，让仪表盘可长期访问

生命周期（2026-09-27，见 docs_开发日志/9.27开发流程.md 第三节）：
- 按需拉起：历史里的仪表盘不重新生成代码，磁盘上的 app.py + 数据副本直接 streamlit run
- 闲置回收：后台每分钟看端口上有没有 ESTABLISHED 连接，连续 N 分钟没人连就停
- 数量上限：同时最多 M 个，超了先停最久没人连的
- 孤儿清理：后端重启后按 dashboard.json 里的 pid 清掉上一轮留下的进程（先核 cmdline）
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from loguru import logger

from .i18n import t


def _insight_line(text: str) -> str:
    """把一条"读图得结论"渲染成一行 Streamlit 代码。

    ★ 这个函数是"注入结论不会引入幻觉"的全部依据，两条设计要点：
      ① **LLM 只产出纯文字**，`st.caption(...)` 这层外壳由这里确定性生成。
         LLM 的输出空间里因此不存在"写坏代码"这个失败模式 —— 它压根不产出可执行文本。
         （对照反面做法：让 LLM 重写整段代码再插一句，那是拿语法正确性赌运气。）
      ② 用 `!r` 而不是 f-string 拼引号：结论里出现单双引号、换行、反斜杠、
         甚至 `df['利润']` 这种片段，repr 都会转义掉，不可能破坏语法。
         实测 3 个真实 thread 的 18 个 viz 片段 + 含引号/换行/反斜杠的恶意文本，
         原片段 / 追加后 / 组装进 with 块后三关 ast.parse 全过。
    用 st.caption 而非 st.markdown：小字灰色，视觉上从属于上方图表而不与图标题抢层级。
    """
    return f"st.caption({str(text).strip()!r})"


# 标题里的图标（10-16 用户反馈：图表标题前有 🥧🔗 之类的符号）。
# ★ 不能只删 skill 样例里的 emoji：真机那个 🥧 哪个 skill 里都没有，是模型自己加的。
#   所以组装时确定性地剥。只剥 st.title / header / subheader 这几行，别处的字符串
#   （列名、数据值）可能真带符号，动了会查不到列。emoji 在 Python 里只能出现在字符串 / 注释里，
#   删掉不会破坏语法。不剥箭头（"季度→月份"是正常写法）。
_TITLE_LINE_RE = re.compile(r"^\s*st\.(?:sidebar\.)?(?:title|header|subheader)\(")
_TITLE_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]+ ?")


def _strip_title_emoji(code: str) -> str:
    return "\n".join(_TITLE_EMOJI_RE.sub("", ln) if _TITLE_LINE_RE.match(ln) else ln
                     for ln in code.splitlines())


# 侧边栏 KPI 防截断（10-16 用户反馈："客单价均值 1,…"、"月均访问…"）：
# 侧边栏窄，st.metric 默认大字号 + 单行省略号。缩字号、允许换行，数字和标签都显示全。
# 放在组装层而不是 skill 里：模型照旧写 2×2 网格也不会再被截断。
_KPI_CSS = (
    "st.markdown('''<style>\n"
    "[data-testid=\"stSidebar\"] [data-testid=\"stMetricValue\"] {font-size: 1.5rem;}\n"
    "[data-testid=\"stSidebar\"] [data-testid=\"stMetricValue\"] *,\n"
    "[data-testid=\"stSidebar\"] [data-testid=\"stMetricLabel\"] * {\n"
    "  white-space: normal !important; overflow: visible !important;\n"
    "  text-overflow: clip !important; word-break: break-all;}\n"
    "</style>''', unsafe_allow_html=True)\n\n"
)


def _lookup_insight(insights: dict, stage: str) -> str:
    """按段名取该图的结论，**同时接受带/不带 `viz_` 前缀两种写法**。

    ★ 这是 2026-08-27 真机 ef1acb68 的 bug 落点（结论产出 6/6 但页面上一条没有）：
      同一张图在系统里有两个名字，两个模块各用一个 ——
        · streamlit_code 的 key（本函数的 stage）是 `viz_chart_01`
          （analysis_gen_code_subagent.py 存片段时加了 `viz_` 前缀：f"viz_{chart['chart_id']}"）
        · chart_results 里的 chart_id 是裸的 `chart_01`（同文件两处 append 都不带前缀）
      chart_insights 节点的 valid_ids 取自 chart_results，于是产出 {chart_01: ...}，
      而这里拿 viz_chart_01 去查 —— 六条全部对不上、全被当"未知 chart_id"丢掉。
      两边各自都"按自己的数据源正确工作"，所以谁都没报错。
    修法上刻意做成**双口径都认**而不是只在上游改前缀：上游那两个命名各有既有依赖
    （key 要和 analysis_plan 对齐、chart_id 要和 layout_plan 对齐，见 _ordered_stages 注释），
    统一其中任何一个都会牵动别处；而这里是两种命名唯一的交汇点，在交汇点兼容最省事、
    也最抗上游再次改名。
    """
    if not insights:
        return ""
    if stage in insights:
        return insights[stage] or ""
    # viz_chart_01 → chart_01
    if stage.startswith("viz_") and stage[4:] in insights:
        return insights[stage[4:]] or ""
    # chart_01 → viz_chart_01（反向，防上游哪天改成带前缀）
    if f"viz_{stage}" in insights:
        return insights[f"viz_{stage}"] or ""
    return ""


def _assemble_sections(streamlit_code: dict, analysis_plan: list[str] | None = None,
                       chart_insights: dict | None = None,
                       layout_type: str = "two_col") -> str:
    """把各阶段片段组装成 app.py 主体（不含 import/数据加载头）。

    布局规则（源头解决"一行一图"问题）：
    - data_cleaning / dashboard_layout：整宽置顶，原样拼接
    - 所有 viz_* 段：一律包进 st.columns(2) 两列网格，每行 2 张图，
      页面更矮更紧凑，full_page 截图也更容易截全

    ★★★ 2026-09-14 决定：**不再支持 Tabs 布局**（layout_type 只影响不到这里）。

      为什么去掉（真机 32519bc8 实测）：6 张图被切成 `图表 1-4` / `图表 5-6`
      两个 Tab，用户打开仪表盘落在第一个 Tab，**只看到 4 张图**，
      以为"MIN_CHARTS=6 没生效"。而 6 张正是 MIN_CHARTS 的默认值，
      也就是最常见的情形 —— 这个体验问题几乎每次都会出现。

      更要紧的是它制造了**评审对象 ≠ 交付对象**：Streamlit 的 tab 面板
      全都在 DOM 里（靠 CSS 隐藏），截图代码把视口撑到内容全高再 full_page，
      于是**截图里 6 张全在**、多模态评审据此打了 9 分，
      而用户实际只能看到 4 张。评审分数与用户所见脱钩，
      比"排版不好看"严重得多：它让整条评审回路评的是一个交付不出去的版本。

    ⚠ 同步把 `tabs` 从 **规划侧**（ui_design_agent 的 prompt 与
      LayoutPlanModel.layout_type 描述）也删掉了，不是只在这里忽略它。
      只在渲染层忽略 = 让 LLM 继续产出一个没人实现的值，
      那正是 B14 那个病（"规划了但渲染层不实现"），2026-09-09 刚修过一次：
      当时评审读截图发现"没有 Tabs 分层"判 target=ui_design，
      **那是真实缺陷不是误判**，因为规划层的决定和渲染层的实现脱钩了。
      ⇒ 通用教训（这次是反向应用同一条）：**规划字段要么在渲染层真的用一遍，
        要么从规划侧一起删掉**。留着一个渲染层不认的枚举值，
        下游迟早又会因为"规划了没兑现"被扣分，而且没人看得出扣分原因。

    viz 片段本身是智能体生成的 `st.subheader(...) + st.plotly_chart(...)`，
    这里只是在其外层包一个 `with cols[i]:` 缩进，不改片段内容。

    viz 片段本身是智能体生成的 `st.subheader(...) + st.plotly_chart(...)`，
    这里只是在其外层包一个 `with cols[i]:` 缩进，不改片段内容。

    chart_insights: {chart_id: 结论文字}，逐图追加到该图代码末尾（见 _insight_line）。
    ★ 为什么在**组装时**注入，而不是把结论写回 streamlit_code[stage]：
      · 幂等 —— 重复部署不会把同一句追加两次（写回则每次 deploy 都叠一层）
      · 抗重生成 —— multimodal_review 未通过时会 `streamlit_code.pop(skill)`
        把片段整个丢掉重生成（见 agents/multimodal_review.py），
        结论若写在片段里会随之消失且没人补；存在 state 里则图重做了结论照样跟上
      · 不污染 dry_run/评审看到的"代码本身"（结论是呈现层，不是分析逻辑）
      对不上号的 chart_id 一律**丢弃不插**（查表，不猜不修），
      因此 LLM 编一个 viz_chart_07 出来也只是没人用，不会画到别的图下面。
    """
    ordered = _ordered_stages(streamlit_code, analysis_plan)
    insights = chart_insights or {}

    head_parts: list[str] = []      # data_cleaning / dashboard_layout
    viz_parts: list[tuple[str, str]] = []  # [(stage, code), ...]
    for stage in ordered:
        code = streamlit_code.get(stage, "")
        if not code:
            continue
        code = _strip_title_emoji(code)
        if stage.startswith("viz_"):
            viz_parts.append((stage, code))
        else:
            head_parts.append(f"# ===== {stage} =====\n{code}")

    sections = list(head_parts)

    # ★ 给了结论却一条都没挂上 → 必须告警（2026-08-27 真机 ef1acb68 的教训）：
    #   那轮日志里"产出 6/6 条图表结论"和"app.py 写入"紧挨着、中间一片安静，
    #   于是键名对不上这个 bug 悄悄跑了五轮。
    #   "全部对不上"和"本来就没有结论"在日志里长得一样，是它能藏这么久的直接原因。
    #   这里只报不修：把不匹配暴露出来，而不是猜上游想说哪张图。
    if insights and viz_parts:
        _matched = [s for s, _ in viz_parts if _lookup_insight(insights, s)]
        if not _matched:
            logger.error(
                f"读图结论一条都没挂上（键名对不上，页面将没有任何结论说明）："
                f"结论的 key={sorted(insights)[:8]}，而图表段名={[s for s, _ in viz_parts][:8]}"
            )
        elif len(_matched) < len(insights):
            logger.warning(
                f"部分读图结论没挂上：{len(_matched)}/{len(insights)} 条匹配到图表段，"
                f"未匹配的 key={sorted(set(insights) - set(_matched) - {s[4:] for s in _matched})[:8]}"
            )

    # viz 段：一律两列网格。★ 不再按 layout_type 分支（2026-09-14，见 docstring）：
    #   Tabs 会把图藏在非当前面板里，用户看不到、而截图能截到（tab 面板都在 DOM 里），
    #   造成评审对象 ≠ 交付对象。
    if viz_parts:
        # layout_type 只用来记一笔日志：万一将来又有人往里传 tabs，
        # 日志能说明"传了但按设计忽略"，而不是让它变成一个静默无效的参数。
        if layout_type == "tabs":
            logger.info("local_dashboard: layout_type=tabs 已不再支持，"
                        "按两列网格渲染（Tabs 会把图藏进非当前面板，"
                        "用户看不到但截图截得到）")
        sections.append(t("dashboard.template.viz_grid"))
        sections.extend(_render_viz_grid(viz_parts, insights, indent=""))

    return "\n\n".join(sections)




def _render_viz_grid(viz_parts: list[tuple[str, str]], insights: dict,
                     indent: str) -> list[str]:
    """把一组 viz 片段按"每行 2 张"的网格渲染成代码行，返回 section 列表。

    indent：外层缩进前缀（顶层网格传 ""，Tab 内部网格传 "    "，
    这样同一份逻辑既能用在两列网格模式，也能嵌进每个 Tab 内部）。
    """
    out: list[str] = []
    for row_start in range(0, len(viz_parts), 2):
        row = viz_parts[row_start:row_start + 2]
        n = len(row)
        out.append(f"{indent}_viz_cols = st.columns({n})")
        for col_idx, (stage, code) in enumerate(row):
            # 读图结论追加在该段末尾（缩进前追加，随片段一起进 with 块）。
            # 18/18 个真实片段都以一条基准缩进的顶层语句收尾（那行 print），
            # 所以追加不会掉进片段内部的 if/for 块里。
            _ins = _lookup_insight(insights, stage)
            if _ins and str(_ins).strip():
                code = code.rstrip() + "\n\n" + _insight_line(_ins)
            # 把片段每行缩进 4 空格（+ 外层 indent），放进 with 块
            indented = "\n".join(
                (indent + "    " + ln if ln.strip() else ln)
                for ln in code.splitlines()
            )
            out.append(
                f"{indent}with _viz_cols[{col_idx}]:\n"
                f"{indent}    # ----- {stage} -----\n"
                f"{indented}"
            )
    return out


# ★ `_render_viz_tabs` 已于 2026-09-14 删除（连同 `_TAB_CHUNK_SIZE`）。
#   不是"暂时不调用"而是整个删掉：留着一个没人调的渲染分支，
#   下一个人会以为 Tabs 是支持的，改回去就又踩一遍
#   "截图 6 张 / 用户 4 张"（真机 32519bc8）。
#   删除理由见 _assemble_sections 的 docstring；要恢复的话，
#   必须**同时**解决截图与所见不一致（Playwright 逐 tab 点击分别截图，
#   或截图前把全部面板展开），否则评审又会在评一个交付不出去的版本。


def _ordered_stages(streamlit_code: dict, analysis_plan: list[str] | None) -> list[str]:
    """选出 streamlit_code 中实际存在的段，并按正确顺序排列。

    顺序约定：data_cleaning 先（提供 df），然后 dashboard_layout（标题/KPI/筛选），
    最后是所有 viz_* 段。

    ⚠️ viz 片段直接从 streamlit_code 的 key 收集（不依赖 analysis_plan）——
    因为 ChartSpec 循环存入的 key 是 viz_chart_01/02...（chart_id），
    而 analysis_plan 里是 viz_category/viz_trend...（Skill 名），两者对不上。
    早期版本遍历 analysis_plan 匹配会漏掉所有 viz 片段，导致 app.py 无图。
    """
    result: list[str] = []
    seen: set[str] = set()

    # 1. 前置段固定顺序
    for s in ["data_cleaning", "dashboard_layout"]:
        if s in streamlit_code and s not in seen:
            result.append(s)
            seen.add(s)

    # 2. 所有 viz_* 段：先按 analysis_plan 里出现的顺序（若能对上），
    #    再补齐 streamlit_code 中剩余的 viz_ 段（按 key 排序，保证 chart_01→02→03）
    if analysis_plan:
        for s in analysis_plan:
            if s.startswith("viz_") and s in streamlit_code and s not in seen:
                result.append(s)
                seen.add(s)
    for s in sorted(k for k in streamlit_code if k.startswith("viz_")):
        if s not in seen:
            result.append(s)
            seen.add(s)

    # 3. 兜底：老 thread 可能用 "visualization" 单一 key
    if "visualization" in streamlit_code and "visualization" not in seen:
        result.append("visualization")
        seen.add("visualization")

    return result


def _build_app_code(streamlit_code: dict, data_path: str,
                    analysis_plan: list[str] | None = None,
                    chart_insights: dict | None = None,
                    layout_type: str = "two_col") -> str:
    """组装最终 app.py 代码（DATA_PATH 指向本地数据文件）。

    chart_insights 非空时，会**整批做一次 ast.parse 校验**：解析失败则丢掉全部结论、
    退回无结论版本重组（见下）。这样最坏情况是"页面上没有结论"，
    而不是"仪表盘白屏" —— 呈现层的增强不该有能力搞坏交付物本体。
    """
    body = _assemble_sections(streamlit_code, analysis_plan, chart_insights, layout_type)

    # ★ 结论注入的安全网：整批校验，坏了就全部丢弃、退回无结论版本。
    #   `_insight_line` 用 repr 转义，理论上不可能产出坏语法（18 个真实片段 ×
    #   含引号/换行/反斜杠的恶意文本已实测全过），但"理论上不可能"在本项目里
    #   已经翻过车（校验器凭想象加规则、锁死整条路径）——所以这里放一道确定性关卡：
    #   宁可少一句说明，也不能让呈现层的增强把仪表盘搞白屏。
    #   注意用 all-or-nothing 而非逐条剔除：真出问题时说不准是哪条，
    #   逐条试探会把"坏在哪"猜错，还多写一堆猜测逻辑。
    if chart_insights:
        import ast as _ast
        try:
            _ast.parse(body)
        except SyntaxError as e:
            logger.error(
                f"注入读图结论后 app.py 语法异常（已丢弃全部 {len(chart_insights)} 条结论、"
                f"退回无结论版本，仪表盘不受影响）: {e}"
            )
            body = _assemble_sections(streamlit_code, analysis_plan, None, layout_type)

    # Windows 路径里的反斜杠用正斜杠替换，避免转义问题
    safe_data_path = data_path.replace("\\", "/")

    return (
        "import streamlit as st\n"
        "import plotly.express as px\n"
        "import plotly.graph_objects as go\n"
        "import pandas as pd\n"
        "import os\n\n"
        f"st.set_page_config(page_title={t('dashboard.page_title')!r}, layout='wide')\n\n"
        + _KPI_CSS +
        f"DATA_PATH = r'{safe_data_path}'\n"
        "if os.path.exists(DATA_PATH):\n"
        "    df = pd.read_excel(DATA_PATH, engine='openpyxl')\n"
        "else:\n"
        f"    st.error(f{t('dashboard.data_not_found', path='{DATA_PATH}')!r})\n"
        "    st.stop()\n\n"
        + body
    )


def dry_run_app_code(streamlit_code: dict, data_path: str,
                     analysis_plan: list[str] | None = None,
                     timeout: float = 30.0,
                     layout_type: str = "two_col") -> tuple[bool, str, list[str]]:
    """用 streamlit AppTest 无头执行 app.py，返回 (success, error_msg, failing_stages)。

    在视觉评审前调用：能在 5-10 秒内发现「热力图选了非数值列 → ValueError」这类
    运行期错误，省下多模态评审 + 错误截图的成本。

    failing_stages: 报错时尝试根据 traceback 文本匹配定位到具体的 viz_* 段名。

    ★ layout_type 必须跟真正部署时一致（默认 two_col 是兼容旧调用点的保守值，
    不是"不需要传"）：dry_run 验证的是"这份代码能不能跑"，验证时和部署时的
    包装结构不一样，dry_run 通过就不能代表部署后也不报错。
    ⚠ 2026-09-14 起 Tabs 已移除、所有取值都出两列网格，两边结构必然一致；
      但仍要传同一个值 —— 哪天 single_col/mixed 真的分化出不同包装，
      这条一致性要求会立刻重新生效，而"忘了传"是查不出来的（两边都不报错）。
    """
    from streamlit.testing.v1 import AppTest

    # 写到临时 app.py，AppTest 需要文件路径
    import tempfile
    app_code = _build_app_code(streamlit_code, data_path, analysis_plan,
                               layout_type=layout_type)
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    )
    try:
        tmp.write(app_code)
        tmp.close()

        at = AppTest.from_file(tmp.name, default_timeout=timeout)
        at.run()

        # AppTest 的 exception 收集所有 st.exception/未捕获异常
        if at.exception:
            messages = [str(e.value) for e in at.exception]
            error_msg = "; ".join(messages[:3])
            # ★★ 环境/依赖层错误：重写 viz 代码没有意义（真机烧了两次重试配额后放弃，
            #   而同一份 app.py 部署后其实跑得起来）。判为**通过 dry_run**，
            #   把问题交给后面真实的截图+视觉评审去看 —— 那条路走的是真浏览器，
            #   不受 AppTest 这套序列化限制。
            #   ⚠ 必须 logger.error 显式记一笔：静默放行会让"依赖版本坏了"
            #     变成查不出来的问题。
            if is_env_level_error(error_msg):
                logger.error(
                    f"dry_run 遇到环境/依赖层错误，**跳过本次预检**（重写代码无用）: "
                    f"{error_msg[:200]}。判据见 local_dashboard.is_env_level_error；"
                    f"当前 numpy/pandas/streamlit 版本组合可能与 AppTest 不兼容。")
                return True, "", []
            failing_stages = _locate_failing_stages(error_msg, streamlit_code, analysis_plan)
            logger.warning(f"dry_run 发现异常: {error_msg[:200]}; 定位到段: {failing_stages}")
            return False, error_msg, failing_stages

        # 检查 st.error 调用（应用层主动报告的错误）
        if at.error:
            messages = [e.value for e in at.error if e.value]
            if messages:
                error_msg = "; ".join(messages[:3])
                failing_stages = _locate_failing_stages(error_msg, streamlit_code, analysis_plan)
                logger.warning(f"dry_run 发现 st.error: {error_msg[:200]}")
                return False, error_msg, failing_stages

        logger.info("dry_run 通过：app.py 可正常渲染")
        return True, "", []
    except Exception as e:
        # AppTest 自身异常（超时等）也算失败
        logger.warning(f"dry_run 执行异常: {e}")
        return False, str(e), []
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


# 环境/依赖层错误：与"哪个 viz 段的代码怎么写"无关，重试代码多少次都一样。
# ★ 真机 4603f38f（2026-09-14）：`numpy string dtypes are not allowed` 连报两次，
#   烧掉全部两次视觉重试配额后"放弃修复"，而最终部署的 app.py 在 AppTest 下
#   **0 异常** —— 也就是说那两轮重试是纯浪费，且掩盖了真实原因（依赖版本组合）。
#   判据只收"确定与代码无关"的那几类，不做模糊匹配：错报成环境问题会让
#   真正的代码 bug 被放行，比多重试一轮严重。
_ENV_ERROR_MARKERS = (
    "numpy string dtypes are not allowed",   # numpy 2.x + pandas/pyarrow 序列化组合
    "no module named",                        # 缺依赖
    "dll load failed",                        # 本机库加载失败
    "cannot import name",                     # 版本不匹配的 import
)


def is_env_level_error(error_msg: str) -> bool:
    """这条错误是不是"环境/依赖层"的（与 viz 段代码无关）。

    用途：dry_run 判负时区分"该重写代码"与"重写也没用"。
    ⚠ 只认白名单里的确定标记 —— 宁可漏判（多重试一轮）也不错判
      （把真代码 bug 当环境问题放行，那是把缺陷交付出去）。
    """
    low = (error_msg or "").lower()
    return any(m in low for m in _ENV_ERROR_MARKERS)


def _locate_failing_stages(error_msg: str, streamlit_code: dict,
                           analysis_plan: list[str] | None) -> list[str]:
    """根据异常文本定位到具体的 viz_* 段。

    策略：把异常里出现的列名/方法名与每个段的代码做匹配，命中最多的段就是 failing。
    匹配不到时返回所有 viz_* 段（保守起见）。

    ⚠ 环境层错误（见 is_env_level_error）不该走这里的启发式：
      `numpy string dtypes` 这种文本里没有任何列名，启发式会凭
      巧合命中的字面量（比如某段里的 'str'）把它错配到某个 viz 段，
      真机就把它误报成了 viz_chart_01 —— 定位错了，修的方向也就错了。
    """
    err_lower = error_msg.lower()
    candidates = []
    for stage, code in streamlit_code.items():
        if not stage.startswith("viz_") or not code:
            continue
        # 简单启发式：异常文本中是否包含该段独有的列名 / 字符串字面量
        score = 0
        # 提取段中所有 'xxx' 形式的字符串字面量做匹配
        import re
        literals = re.findall(r"['\"]([^'\"]{2,30})['\"]", code)
        for lit in literals:
            if lit.lower() in err_lower:
                score += 1
        if score > 0:
            candidates.append((stage, score))
    if candidates:
        candidates.sort(key=lambda x: x[1], reverse=True)
        # 取分数最高的几个段
        return [c[0] for c in candidates[:2]]
    # 兜底：返回所有 viz_ 段。
    # ★★ 2026-09-14 修（真机 4603f38f 日志 "定位到段: []"）：
    #   原来是 `for s in (analysis_plan or []) if ... and s in streamlit_code`，
    #   而 `analysis_plan` 里是 **skill 名**（viz_trend / viz_category），
    #   `streamlit_code` 的 key 是 **chart_id**（viz_chart_01/02…），
    #   两者永远对不上 ⇒ 兜底**恒返回空列表**，"保守起见返回所有段"从来没生效过。
    #   ⚠ 这个坑 `_ordered_stages` 的注释里早就写明并修好了（见那里 206-208 行），
    #     但同一个坑在本函数漏修 —— 铁律 16：同一个坏模式不止一处。
    #   ⇒ 直接从 streamlit_code 的 key 取，不经 analysis_plan。
    return sorted(s for s in streamlit_code if s.startswith("viz_") and streamlit_code[s])



def _find_free_port(start: int = 8510, end: int = 8600) -> int:
    """从 start 起扫描第一个可用端口（用 connect 检测是否有人在监听）"""
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            try:
                s.connect(("127.0.0.1", port))
                # 连接成功 → 端口被占用
                continue
            except (ConnectionRefusedError, OSError, socket.timeout):
                # 连接失败 → 端口空闲
                return port
    raise RuntimeError(t("dashboard.ports_busy", start=start, end=end))


def _wait_port_ready(host: str, port: int, timeout: float = 30.0,
                     proc: subprocess.Popen | None = None) -> tuple[bool, str]:
    """阻塞等待端口可连接。proc 提前退出会立即返回，避免空等。
    返回 (ready, reason)。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        # 子进程已退出 → 立即停止等待
        if proc is not None and proc.poll() is not None:
            return False, t("dashboard.process_exited", code=proc.returncode)
        try:
            with socket.create_connection((host, port), timeout=1):
                return True, ""
        except (OSError, socket.timeout):
            time.sleep(0.5)
    return False, t("dashboard.port_timeout", timeout=timeout)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        logger.warning(f"{name} 不是数字，按默认值 {default} 处理")
        return default


# tid 只认 uuid 形态：它会被拼进 output/<tid>/ 路径，放行任意字符串就是路径穿越。
_TID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def is_valid_thread_id(thread_id: str) -> bool:
    return bool(_TID_RE.match(thread_id or ""))


_DATA_PATH_RE = re.compile(r"^DATA_PATH = r'(.*)'$", re.MULTILINE)


def _app_data_path(app_path: Path) -> str | None:
    """从已生成的 app.py 里读出 DATA_PATH（_build_app_code 写死的那一行）。"""
    try:
        m = _DATA_PATH_RE.search(app_path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(1) if m else None


def _is_our_streamlit(cmdline: list[str], app_path: Path | None = None,
                      output_root: Path | None = None) -> bool:
    """这条 cmdline 是不是"我们起的 streamlit 在跑某个 output/<tid>/dashboard/app.py"。

    ★ 杀进程前必须过这一关：pid 会被系统复用（backend_zombie_listener 那次的教训），
      只凭 dashboard.json 里记的 pid 去 kill，可能杀掉一个无关进程。
    app_path 给了就要求精确是这个 app.py；否则要求 app.py 在 output_root 之下。
    """
    if not cmdline or "streamlit" not in cmdline or "run" not in cmdline:
        return False
    try:
        target = cmdline[cmdline.index("run") + 1]
    except IndexError:
        return False
    norm = os.path.normcase(os.path.abspath(target))
    if app_path is not None:
        return norm == os.path.normcase(str(app_path.resolve()))
    if output_root is not None:
        root = os.path.normcase(str(output_root.resolve())) + os.sep
        return (norm.startswith(root)
                and norm.endswith(os.path.normcase(os.path.join("dashboard", "app.py"))))
    return False


def _update_dashboard_json(output_root: Path, thread_id: str, **fields) -> None:
    """合并写 output/<tid>/dashboard.json（保留已有字段，只覆盖传入的）。"""
    path = output_root / thread_id / "dashboard.json"
    info: dict = {}
    try:
        if path.exists():
            info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning(f"dashboard.json 读取失败，按空记录重写: {e}")
    info.update({"thread_id": thread_id, **fields})
    try:
        path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning(f"dashboard.json 写入失败: {e}")


def _check_streamlit_available() -> str | None:
    """检查 streamlit 是否可在当前 Python 环境导入，不可用返回错误说明，否则 None。"""
    try:
        import importlib.util
        if importlib.util.find_spec("streamlit") is None:
            return t("dashboard.install_streamlit", python=sys.executable)
    except Exception as e:
        return t("dashboard.streamlit_check_failed", error=e)
    return None


class LocalDashboardManager:
    """管理本地 Streamlit 子进程的生命周期（按 thread_id 索引）。

    设计：仪表盘子进程**独立于 FastAPI 父进程**存活——
    - 不注册 atexit 自动清理（否则 uvicorn reload 会误杀刚启动的仪表盘）
    - Windows 下用 CREATE_NO_WINDOW 创建独立进程组（不弹 cmd 窗口，见 _spawn 注释）
    - 回收走三条路：前端信号（stop / cleanup-all）、闲置回收（reap_idle）、
      后端重启时清孤儿（cleanup_orphans）。前端信号不可能全覆盖
      （Excel 崩溃、在系统浏览器里看），所以后两条是兜底，不是可选项。

    线程安全：接口在 FastAPI 线程池里调、回收在后台线程里跑，所有改表操作都持 _lock。
    """

    def __init__(self, output_root: str = "output"):
        self._processes: dict[str, subprocess.Popen] = {}
        self._ports: dict[str, int] = {}
        self._log_files: dict[str, "io.TextIOBase"] = {}
        # 最近一次"有人在看"的时间（启动时刻算一次，给刚起的实例留满 N 分钟）
        self._last_seen: dict[str, float] = {}
        self._roots: dict[str, Path] = {}
        self._output_root = Path(output_root)
        self._lock = threading.RLock()
        self._reaper: threading.Thread | None = None
        self._reaper_stop = threading.Event()

    # ------------------------------------------------------------------ 配置
    @staticmethod
    def idle_seconds() -> float:
        """连续多久没有连接就回收（DASHBOARD_IDLE_MINUTES，默认 10 分钟）。"""
        return _env_float("DASHBOARD_IDLE_MINUTES", 10) * 60

    @staticmethod
    def max_running() -> int:
        """同时在跑的上限（DASHBOARD_MAX_RUNNING，默认 3，最少 1）。"""
        return max(1, int(_env_float("DASHBOARD_MAX_RUNNING", 3)))

    # ------------------------------------------------------------------ 部署
    def deploy(
        self,
        thread_id: str,
        streamlit_code: dict,
        data_path: str,
        output_root: str = "output",
        wait_ready: bool = False,
        wait_timeout: float = 30.0,
        analysis_plan: list[str] | None = None,
        chart_insights: dict | None = None,
        layout_type: str = "two_col",
    ) -> str:
        """组装 app.py、复制数据、启动 Streamlit，返回访问 URL。

        wait_ready=False（默认）：启动后立即返回，不阻塞主流程。仅做"子进程立即崩溃"的快速校验。
        wait_ready=True：阻塞等到端口就绪，子进程崩溃会立刻 raise。

        layout_type：来自 `layout_plan["layout_type"]`（ui_design_agent 的规划结果），
        决定 viz 图表用两列网格还是 Tabs 分层。默认 "two_col" 是**兼容旧调用点的
        保守值**，不是"可以不传"——调用方应该把真实的 layout_type 传进来，
        否则规划层选了 tabs、这里还是老老实实两列网格（这正是 2026-09-09
        真机连续三轮被评审判 target=ui_design 的根因，见 _assemble_sections）。
        """
        # 依赖预检 — 缺 streamlit 直接 fail-fast，不进静默等待
        missing = _check_streamlit_available()
        if missing:
            raise RuntimeError(missing)

        dashboard_dir = Path(output_root) / thread_id / "dashboard"
        dashboard_dir.mkdir(parents=True, exist_ok=True)

        # 拷贝数据文件到 dashboard 目录（与 app.py 同级，便于打包/迁移）
        src_data = Path(data_path)
        if not src_data.exists():
            raise FileNotFoundError(t("dashboard.data_missing", path=data_path))
        local_data = dashboard_dir / src_data.name
        if not local_data.exists() or local_data.stat().st_mtime < src_data.stat().st_mtime:
            shutil.copy2(src_data, local_data)

        # 写入 app.py（使用绝对路径，避免 cwd 切换后找不到文件）
        app_code = _build_app_code(streamlit_code, str(local_data.resolve()),
                                   analysis_plan, chart_insights, layout_type)
        app_path = (dashboard_dir / "app.py").resolve()
        app_path.write_text(app_code, encoding="utf-8")
        logger.info(f"本地 app.py 已写入: {app_path}")

        return self._spawn(thread_id, Path(output_root), wait_ready, wait_timeout)

    def relaunch(self, thread_id: str, output_root: str | None = None,
                 wait_timeout: float = 30.0) -> str:
        """把磁盘上已有的仪表盘重新跑起来（历史记录打开时用），返回 URL。

        不重新生成代码：`output/<tid>/dashboard/app.py` 和数据副本都在，直接 streamlit run。
        已经在跑就直接返回现有 URL（并发两次打开同一个 tid 只会起一个进程）。
        文件不全 → FileNotFoundError（接口层翻成 404）；起不来 → RuntimeError。
        阻塞到端口就绪才返回：返回的 URL 必须当场能打开，否则前端 iframe 拿到的是个死链接。
        """
        if not is_valid_thread_id(thread_id):
            raise ValueError(t("dashboard.invalid_thread_id", thread_id=repr(thread_id)))
        root = Path(output_root) if output_root else self._output_root
        with self._lock:
            url = self.get_url(thread_id)
            if url:
                self._last_seen[thread_id] = time.time()
                return url

            app_path = root / thread_id / "dashboard" / "app.py"
            if not app_path.is_file():
                raise FileNotFoundError(t("dashboard.code_missing", path=app_path))
            data = _app_data_path(app_path)
            if not data or not Path(data).is_file():
                raise FileNotFoundError(t("dashboard.app_data_missing", path=data or t("dashboard.no_data_path")))

            missing = _check_streamlit_available()
            if missing:
                raise RuntimeError(missing)
            logger.info(f"按需拉起历史仪表盘: thread={thread_id}")
            return self._spawn(thread_id, root, wait_ready=True, wait_timeout=wait_timeout)

    def _spawn(self, thread_id: str, root: Path, wait_ready: bool,
               wait_timeout: float) -> str:
        """启动 root/<tid>/dashboard/app.py，登记进程并写回 dashboard.json。"""
        with self._lock:
            # 清理所有已死的残留进程（释放它们占的端口）
            self._reap_dead()
            # 同 thread 重复部署 → 先停旧进程
            if thread_id in self._processes:
                self.stop(thread_id)
            # 数量上限：先腾位置再起新的
            self._enforce_cap(exclude=thread_id)

            dashboard_dir = root / thread_id / "dashboard"
            app_path = (dashboard_dir / "app.py").resolve()

            # 选端口、启动 Streamlit。stderr/stdout 落到日志文件，方便排错
            port = _find_free_port()
            log_path = (dashboard_dir / "streamlit.log").resolve()
            log_fp = open(log_path, "w", encoding="utf-8")

            cmd = [
                sys.executable, "-m", "streamlit", "run", str(app_path),
                f"--server.port={port}",
                "--server.address=127.0.0.1",
                "--server.headless=true",
                "--browser.gatherUsageStats=false",
                # 关掉 streamlit 自己对 app.py 的文件监视（已由我们组装好，不需要它再 watch）
                "--server.fileWatcherType=none",
            ]
            logger.info(f"启动本地 Streamlit: {' '.join(cmd)}")
            # Windows 下 CREATE_NO_WINDOW + CREATE_NEW_PROCESS_GROUP：子进程有自己的（隐藏）控制台，
            # 父 uvicorn 重启 / 关掉后端窗口都不影响 streamlit 服务。
            # ★ 不能用 DETACHED_PROCESS（2026-09-27 真机）：.venv\Scripts\python.exe 是 uv 的
            #   启动器，它会再起一个真正的 python.exe。DETACHED 让启动器没有控制台，
            #   于是那个子进程被 Windows 分配一个**新的可见 cmd 窗口**；用户关掉它，
            #   streamlit 就死了、仪表盘打不开。CREATE_NO_WINDOW 给的是隐藏控制台，子进程继承它。
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                creationflags = 0
            proc = subprocess.Popen(
                cmd,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                cwd=str(dashboard_dir.resolve()),
                creationflags=creationflags,
                close_fds=True,
                # Linux/Mac: 让子进程做 session leader，父进程死也不会传 SIGHUP
                start_new_session=os.name != "nt",
            )
            self._processes[thread_id] = proc
            self._ports[thread_id] = port
            self._log_files[thread_id] = log_fp
            self._last_seen[thread_id] = time.time()
            self._roots[thread_id] = root

        if wait_ready:
            ready, reason = _wait_port_ready("127.0.0.1", port, timeout=wait_timeout, proc=proc)
            if not ready:
                tail = self._read_log_tail(log_path)
                self.stop(thread_id)
                raise RuntimeError(t("dashboard.start_failed", reason=reason, log_path=log_path,
                                     tail=tail or t("dashboard.empty_log")))
        else:
            # 非阻塞模式：仅做 1.5s 内的崩溃快速检测，避免静默拿到一个死链接
            time.sleep(1.5)
            if proc.poll() is not None:
                tail = self._read_log_tail(log_path)
                self.stop(thread_id)
                raise RuntimeError(t("dashboard.process_quit", code=proc.returncode, log_path=log_path,
                                     tail=tail or t("dashboard.empty_log")))

        url = f"http://127.0.0.1:{port}"
        # pid/port 写回 dashboard.json：后端重启后内存表没了，只能靠它找到并清掉这个进程
        _update_dashboard_json(root, thread_id, dashboard_url=url, pid=proc.pid,
                               port=port, running=True)
        logger.info(f"本地 Streamlit 已启动 (wait_ready={wait_ready}): pid={proc.pid}, url={url}")
        return url

    @staticmethod
    def _read_log_tail(log_path: Path, n_chars: int = 1500) -> str:
        try:
            if log_path.exists():
                text = log_path.read_text(encoding="utf-8", errors="replace")
                return text[-n_chars:]
        except Exception:
            pass
        return ""

    def wait_ready(self, thread_id: str, timeout: float = 30.0) -> bool:
        """非阻塞 deploy 后调用，确认端口已就绪"""
        proc = self._processes.get(thread_id)
        port = self._ports.get(thread_id)
        if proc is None or port is None:
            return False
        ready, _ = _wait_port_ready("127.0.0.1", port, timeout=timeout, proc=proc)
        return ready

    # ------------------------------------------------------------------ 停止
    def stop(self, thread_id: str) -> None:
        with self._lock:
            proc = self._processes.pop(thread_id, None)
            self._ports.pop(thread_id, None)
            self._last_seen.pop(thread_id, None)
            root = self._roots.pop(thread_id, self._output_root)
            log_fp = self._log_files.pop(thread_id, None)
        if proc is None:
            if log_fp:
                try: log_fp.close()
                except Exception: pass
            return
        if proc.poll() is None:
            try:
                # 连子进程一起停：uv 启动器下面还有一个真正跑 streamlit 的 python.exe。
                # 实测停启动器时子进程会跟着退，这里仍按进程树停，不赌启动器的行为。
                _kill_tree(proc.pid)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
            except Exception as e:
                logger.warning(f"停止 Streamlit 失败: {e}")
        if log_fp:
            try: log_fp.close()
            except Exception: pass
        _update_dashboard_json(root, thread_id, pid=None, running=False)
        logger.info(f"本地 Streamlit 已停止: thread={thread_id}")

    def is_running(self, thread_id: str) -> bool:
        proc = self._processes.get(thread_id)
        return proc is not None and proc.poll() is None

    def get_url(self, thread_id: str) -> str | None:
        """在跑才给 URL；进程死了返回 None（不能再把一个死链接交出去）。"""
        if not self.is_running(thread_id):
            return None
        port = self._ports.get(thread_id)
        return f"http://127.0.0.1:{port}" if port else None

    def list_active(self) -> list[dict]:
        now = time.time()
        active = []
        with self._lock:
            for tid, proc in list(self._processes.items()):
                running = proc.poll() is None
                seen = self._last_seen.get(tid)
                active.append({
                    "thread_id": tid,
                    "port": self._ports.get(tid),
                    "pid": proc.pid,
                    "running": running,
                    "idle_seconds": round(now - seen) if seen else None,
                })
        return active

    def cleanup_all(self) -> None:
        for tid in list(self._processes.keys()):
            self.stop(tid)

    def _reap_dead(self) -> None:
        """清理所有已退出的子进程，释放它们占的端口记录"""
        with self._lock:
            dead = [tid for tid, proc in self._processes.items() if proc.poll() is not None]
        for tid in dead:
            logger.info(f"清理已退出的 Streamlit 残留: thread={tid}")
            self.stop(tid)

    # ------------------------------------------------------------------ 闲置回收
    def _refresh_activity(self) -> None:
        """端口上有 ESTABLISHED 连接 = 有人在看（iframe 和系统浏览器都算），刷新 last_seen。

        ★ 按端口认，不按 pid 认：记下的 pid 是 uv 启动器，真正监听的是它的子进程。
        """
        with self._lock:
            port_to_tid = {p: t for t, p in self._ports.items() if self.is_running(t)}
        if not port_to_tid:
            return
        try:
            import psutil
            conns = psutil.net_connections(kind="tcp")
        except Exception as e:                       # noqa: BLE001
            # 查不了连接就不回收：宁可多留一个进程，也不能把正在看的仪表盘关掉
            logger.warning(f"仪表盘闲置检测失败，本轮不回收: {type(e).__name__}: {e}")
            now = time.time()
            with self._lock:
                for tid in port_to_tid.values():
                    self._last_seen[tid] = now
            return
        busy = {c.laddr.port for c in conns
                if c.status == "ESTABLISHED" and c.laddr and c.laddr.port in port_to_tid}
        now = time.time()
        with self._lock:
            for port in busy:
                tid = port_to_tid[port]
                if tid in self._last_seen:
                    self._last_seen[tid] = now

    def reap_idle(self) -> list[str]:
        """停掉连续闲置超过阈值的仪表盘，返回被停掉的 tid。"""
        self._reap_dead()
        self._refresh_activity()
        limit = self.idle_seconds()
        now = time.time()
        with self._lock:
            idle = [t for t, seen in self._last_seen.items() if now - seen >= limit]
        for tid in idle:
            logger.info(f"仪表盘闲置超过 {limit / 60:g} 分钟，回收: thread={tid}")
            self.stop(tid)
        return idle

    def _enforce_cap(self, exclude: str | None = None) -> None:
        """在跑数量达到上限时，先停最久没人连的，给即将启动的那个腾位置。"""
        self._refresh_activity()
        with self._lock:
            running = [t for t in self._processes if self.is_running(t) and t != exclude]
            overflow = len(running) - (self.max_running() - 1)
            victims = sorted(running, key=lambda t: self._last_seen.get(t, 0))[:max(0, overflow)]
        for tid in victims:
            logger.info(f"仪表盘数量达到上限 {self.max_running()}，停掉最久没人连的: thread={tid}")
            self.stop(tid)

    def start_reaper(self, interval: float = 60.0) -> None:
        """后台每 interval 秒跑一次 reap_idle（守护线程，重复调用不会起第二个）。"""
        if self._reaper and self._reaper.is_alive():
            return
        self._reaper_stop.clear()

        def _loop():
            while not self._reaper_stop.wait(interval):
                try:
                    self.reap_idle()
                except Exception as e:                # noqa: BLE001
                    logger.warning(f"仪表盘闲置回收异常: {type(e).__name__}: {e}")

        self._reaper = threading.Thread(target=_loop, name="dashboard-reaper", daemon=True)
        self._reaper.start()
        logger.info(f"仪表盘闲置回收已启动：每 {interval:g}s 检查，闲置 "
                    f"{self.idle_seconds() / 60:g} 分钟回收，上限 {self.max_running()} 个")

    def stop_reaper(self) -> None:
        self._reaper_stop.set()

    # ------------------------------------------------------------------ 孤儿进程
    def cleanup_orphans(self, output_root: str | None = None) -> list[int]:
        """后端启动时清掉上一轮留下的 streamlit（内存表已丢，只能从磁盘和进程表找回）。

        两个来源：
          ① 各 dashboard.json 里记的 pid —— 必须活着且 cmdline 正是这个 tid 的 app.py 才杀；
          ② 进程表里 cmdline 指向 output/<tid>/dashboard/app.py 的 streamlit —— 覆盖
             旧版本没写 pid、或 dashboard.json 被覆盖掉的情况。
        ★ 两个来源都以 cmdline 为准，pid 只是线索：pid 会被系统复用，
          只凭 pid 去 kill 可能误杀无关进程（backend_zombie_listener 的教训）。
        本管理器自己登记的进程不碰。返回被杀掉的 pid。
        """
        root = Path(output_root) if output_root else self._output_root
        if not root.is_dir():
            return []
        try:
            import psutil
        except ImportError:
            logger.warning("未安装 psutil，跳过孤儿仪表盘清理")
            return []

        with self._lock:
            own = {p.pid for p in self._processes.values()}
        # 自己登记的是 uv 启动器，它下面那个真正的 python 也是 streamlit run 同一个 app.py，一并排除
        for pid in list(own):
            try:
                own.update(c.pid for c in psutil.Process(pid).children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        victims: dict[int, str] = {}

        for info_path in root.glob("*/dashboard.json"):
            tid = info_path.parent.name
            try:
                pid = json.loads(info_path.read_text(encoding="utf-8")).get("pid")
            except (OSError, ValueError):
                continue
            if not isinstance(pid, int) or pid in own:
                continue
            app_path = root / tid / "dashboard" / "app.py"
            try:
                cmd = psutil.Process(pid).cmdline()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            if _is_our_streamlit(cmd, app_path=app_path):
                victims[pid] = tid
            else:
                logger.info(f"dashboard.json 记的 pid={pid} 已被别的进程复用，不动它: thread={tid}")

        for p in psutil.process_iter(["pid", "cmdline"]):
            pid = p.info["pid"]
            if pid in own or pid in victims:
                continue
            cmd = p.info.get("cmdline") or []
            if _is_our_streamlit(cmd, output_root=root):
                victims[pid] = Path(cmd[cmd.index("run") + 1]).parent.parent.name

        killed = []
        for pid, tid in victims.items():
            if _kill_tree(pid):
                killed.append(pid)
                logger.info(f"清掉孤儿仪表盘进程: pid={pid}, thread={tid}")
            if is_valid_thread_id(tid) and (root / tid / "dashboard.json").exists():
                _update_dashboard_json(root, tid, pid=None, running=False)
        if killed:
            logger.info(f"孤儿仪表盘清理完成：{len(killed)} 个进程")
        return killed


def _kill_tree(pid: int, timeout: float = 5.0) -> bool:
    """停掉 pid 及其全部子进程。进程已不存在返回 False。"""
    try:
        import psutil
        parent = psutil.Process(pid)
        procs = parent.children(recursive=True) + [parent]
    except Exception:                                  # noqa: BLE001
        return False
    for p in procs:
        try: p.terminate()
        except Exception: pass
    import psutil
    _gone, alive = psutil.wait_procs(procs, timeout=timeout)
    for p in alive:
        try: p.kill()
        except Exception: pass
    return True


# 模块级单例
_manager = LocalDashboardManager()


def deploy_local_dashboard(thread_id: str, streamlit_code: dict, data_path: str,
                           wait_ready: bool = False,
                           analysis_plan: list[str] | None = None,
                           chart_insights: dict | None = None,
                           layout_type: str = "two_col") -> str:
    return _manager.deploy(thread_id, streamlit_code, data_path,
                           wait_ready=wait_ready, analysis_plan=analysis_plan,
                           chart_insights=chart_insights, layout_type=layout_type)


def wait_dashboard_ready(thread_id: str, timeout: float = 30.0) -> bool:
    return _manager.wait_ready(thread_id, timeout=timeout)


def stop_local_dashboard(thread_id: str) -> None:
    _manager.stop(thread_id)


def get_dashboard_manager() -> LocalDashboardManager:
    return _manager
