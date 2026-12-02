"""script_skill_gen 节点 —— 每次任务生成一个专属 skill（LLM）。

README §五 定的策略：**每次都生成，不做"先查有没有能复用的"**。

★ 这个策略有个必须正视的连带后果：
  skill 不复用 → 上一个任务踩的坑不会通过 skill 传到下一个任务
  → **跨任务学习只剩 `memory/lessons/` 这一条通道**。
  （analysis 侧还有共享 skill 兜底，这边没有。）
  所以本节点必须注入 get_lessons_for_stage 的历史教训，
  且 script_memory 必须写【可迁移的】教训而不是流水账。

落盘：skills/generated/script/{date}_{short_tid}/{name}.md
**不写 skills/_registry.json** —— 注册表是给 skill_loader 做复用发现的，
任务专属 skill 定义上不复用，登记进去只会让注册表膨胀成一堆一次性文件。

重生成（README §六）：code_retry / review_retry 超限且未 skill_revised 时回到本节点，
带上失败信息生成 _v2。这是"反复同错强烈暗示 skill 模板有缺陷"的处理，
对齐 ANN 侧 skill_fix 的哲学（有具体失败才修、带着失败信息修）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.infra.skill_contracts import missing_sections, localize_headings
from v3.script_agents.prompts import load_prompt

import re
from datetime import datetime
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from ..._paths import get_base_dir, get_skills_dir
from ...tools.code_sanitize import FULLWIDTH_MAP
from .._util import call_llm_with_retry, safe_stream_writer
from ..models import IMPORT_WHITELIST

SKILLS_DIR = get_skills_dir()
BASE_SKILL_PATH = get_base_dir() / "script_excel_tool.md"
# 专属 skill 落在 generated/script/ 下，与 analysis 侧的 viz skill 分开放，
# 避免 skill_loader 递归发现 generated/ 时把一次性脚本 skill 当可复用 viz skill。
GENERATED_SCRIPT_DIR = SKILLS_DIR / "generated" / "script"

# 生成的 skill 必须有这些章节（轻量校验，对齐 ann_agents/skill_rewrite 的做法：
# 脚本 skill 格式与 viz 不同，不套用 skill_gen_agent 的占位符校验）
REQUIRED_SECTIONS = ("description", "examples", "constraints", "output")


_SYSTEM_PROMPT = load_prompt('script_skill_gen', 'system')

_USER_TEMPLATE = load_prompt('script_skill_gen', 'user')

_LESSONS_BLOCK = load_prompt('script_skill_gen', 'lessons')

_FIX_BLOCK = load_prompt('script_skill_gen', 'fix')


# ============================================================
# 辅助
# ============================================================

def _read_base_skill() -> str:
    """读基座 skill。缺失不致命 —— 降级为空，LLM 仍能按 prompt 里的铁律生成。"""
    try:
        return BASE_SKILL_PATH.read_text(encoding="utf-8")
    except OSError as e:
        logger.warning(f"script_skill_gen: 读基座 skill 失败（{e}），降级为无基座生成")
        return _t('script.script_skill_gen.base_skill_unavailable')


def _skill_name(spec: dict) -> str:
    """任务专属 skill 名：script_{script_name}。"""
    raw = (spec.get("script_name") or "excel_task").strip()
    safe = re.sub(r"[^0-9a-zA-Z_]+", "_", raw).strip("_").lower() or "excel_task"
    return f"script_{safe}"


def _next_version(name: str) -> str:
    """thread 内的版本递增：script_x → script_x_v2 → script_x_v3。

    ★ 与 skill_gen_agent._next_version_name 的区别：那个查内置列表 + 注册表 +
      整个 generated/ 目录（因为 viz skill 是**跨任务复用**的，全局唯一性有意义）。
      这里的专属 skill 不复用也不进注册表，版本号只在【本 thread 目录内】递增。
      套用那个函数会去查一堆无关位置，还会因为注册表里没有记录而永远返回 _v2。
    """
    m = re.match(r"^(.*?)_v(\d+)$", name)
    if m:
        return f"{m.group(1)}_v{int(m.group(2)) + 1}"
    return f"{name}_v2"


def _validate(content: str) -> list[str]:
    """轻量校验（对齐 skill_rewrite._lightweight_validate 的思路）。

    脚本 skill 与 viz skill 格式不同（无 plotly 占位符），所以不套用
    skill_gen_agent._validate_skill_md，只查章节 + 代码块 + 那几条硬契约。
    """
    errors = []
    for sec in missing_sections(content, REQUIRED_SECTIONS):
        errors.append(_t('script.script_skill_gen.missing_section_v', v1=sec))

    m = re.search(r"```python\n(.*?)```", content, re.DOTALL)
    if not m:
        errors.append(_t('mining.skill_rewrite.missing_a_python_reference_example_code_block'))
        return errors

    code = m.group(1)
    if "argparse" not in code:
        errors.append(_t('script.script_skill_gen.reference_example_lacks_argparse_users_pass_the_file_path'))
    if "sys.argv" not in code:
        errors.append(_t('script.script_skill_gen.reference_example_lacks_a_sys_argv_fallback'))
    if '__name__' not in code or "__main__" not in code:
        errors.append(_t('script.script_skill_gen.reference_example_lacks_a_main_guard'))
    if "sys.exit" not in code:
        errors.append(_t('script.script_skill_gen.reference_example_lacks_sys_exit_with_a_nonzero_status'))

    mixed = _mixed_shapes(code)
    if mixed:
        errors.append(
            _t('script.script_skill_gen.reference_example_mixes_v_processing_shapes_v_choose_one', v1=len(mixed), v2=_t('analysis.text.list_separator').join(_SHAPE_LABELS[name] for name in mixed)))
    return errors


# 四种业务形状的代码标志（基座 skill「业务逻辑的四种形状」一节）。
# ★ 为什么要查这个：script_skill_gen 是【在基座上改】，基座并列摆了四个 process() 骨架。
#   LLM 没做选择时会把多个骨架一起抄下来 —— 代码照样能过语法与 argparse 检查
#   （四条硬检查查的是脚手架，不是业务段），但产出会很怪：既拆了一堆文件、
#   又生成一张汇总表，用户不知道该看哪个。这条检查专门拦这种"没做选择"。
_SHAPE_MARKERS = {
    # ① 逐组写多个 sheet：分组之后【在循环里】写（sheet 或文件）。
    #   光有 groupby 不算 —— 形状②③④ 也可能用 groupby 做聚合。
    "逐组写多个 sheet": (
        re.compile(r"for\s+[^\n]*\bin\s+[^\n]*\.groupby\("),
        re.compile(r"\.to_excel\(|\.to_csv\("),
    ),
    # ② 汇总成一张表：pivot_table 或 agg（多列聚合）
    "汇总成一张表": (re.compile(r"\.pivot_table\(|\.agg\("),),
    # ③ 原表加计算列：见 _adds_new_column（不能用单条正则，理由在那儿）
    "原表加计算列": (),
    # ④ 过滤清洗后输出：去重/丢缺失
    "过滤清洗后输出": (re.compile(r"\.drop_duplicates\(|\.dropna\("),),
}

_SHAPE_LABELS = {
    "逐组写多个 sheet": _t('script.script_skill_gen.shape_split_sheets'),
    "汇总成一张表": _t('script.script_skill_gen.shape_summary'),
    "原表加计算列": _t('script.script_skill_gen.shape_add_columns'),
    "过滤清洗后输出": _t('script.script_skill_gen.shape_filter'),
}

# `<var>[<key>] = <rhs>` 一行。捕获被赋值的**变量名**（df / agg / sub…）用于第 2 条判据。
# key 可以是字面量（"利润率"）或变量（NEW_COL）。
_ASSIGN_LINE = re.compile(
    r"""^\s*(?P<var>[A-Za-z_]\w*)\s*\[\s*(?P<key>"[^"]+"|'[^']+'|[A-Za-z_]\w*)\s*\]\s*=\s*(?P<rhs>.+)$""",
    re.MULTILINE,
)

# 只把这些变量名当"**原表**"看。形状③ 的定义是"在原表上加列"，
# 所以判据只认原表变量（df / data / table…）。
# ★ 刻意**不含** agg/pivot/summary/result 这类【聚合结果】变量：
#   `agg["占比"] = agg["金额"] / agg["金额"].sum()` 是在汇总表上加派生列，
#   语义上仍然是形状②"汇总成一张表"，不是形状③。
#   第一版把 agg 也算进来，于是"汇总 + 算占比"这种极常见的写法被判混用②+③。
# ★ 也不含 sub/kept 这类【子集】变量：那是筛选后的中间结果。
# 同时排除普通容器：`result["ok"] = True`（dict）不该被当成加列。
_FRAME_VARS = re.compile(r"^(df\w*|\w*_df|data|data_\w*|table|table_\w*|raw\w*)$")


def _is_written_out(code: str, var: str) -> bool:
    """这个变量之后有没有被写出成文件（to_excel / to_csv）。

    形状③ 的本质是"**产出里多了这一列**"。中间辅助列（算完只为筛选/分组）
    赋给的那个变量最终不会被直接写出，或者写出的是另一个聚合结果。
    """
    if re.search(rf"\b{re.escape(var)}\s*\.\s*to_(?:excel|csv)\s*\(", code):
        return True
    # with pd.ExcelWriter(...) as w: var.to_excel(w, ...) 也算（上面那条已覆盖）；
    # 另有 `var.to_excel` 被赋给中间变量再写的情况，保守不认（宁可漏报）。
    return False


def _adds_new_column(code: str) -> bool:
    """是否在给表【新增一列算出来的值】（形状③ 的标志）。

    ★ 不能只查 `df[...] = ...`：那个写法在**每一种**形状里都有，
      因为原地清洗长得一模一样（`df["部门"] = df["部门"].ffill()` 是形状① 必须做的，
      `df["日期"] = pd.to_datetime(df["日期"])` 是形状④ 必须做的）。
      第一版就是这么写的，结果基座自己的形状①、④ 骨架全被误判成"混用了形状③"。

    判据落在语义上，两条都要满足：
      1. **赋值目标不出现在右侧** —— 出现就是拿这列自己算自己（原地清洗），不算③
      2. **这一列进了最终产出** —— 见下

    ★★ 第 2 条是 2026-08-06 真机补的（"按品类汇总投诉总次数"被误判成混用②+③）：
      形状②的正常实现里常有一个**中间辅助列**，例如
          df["是否近一年"] = df["日期"] >= cutoff   # 只为下一行筛选
          sub = df[df["是否近一年"]]
          agg = sub.groupby("品类").agg({"投诉次数": "sum"})
      只看第 1 条，这行完全符合"凭别的列算出新列"→ 判成形状③ → 与 agg 一起
      被判"混用"，把一份**其实正确**的 skill 降级成了基座。
      形状③ 的本质是"**产出里多了这一列**"；中间辅助列只是过程变量，不该算。

    判据（保守，宁可漏报）：赋值给的那个变量名，之后要有一次 to_excel/to_csv。
    分不出来时（没有任何写出调用）按"不是形状③"处理 —— 漏报只是这版产出略怪，
    误报会白烧一轮 LLM 并把正确的 skill 降级掉。
    """
    for m in _ASSIGN_LINE.finditer(code):
        var, key = m.group("var"), m.group("key").strip("\"'")
        if not key or not _FRAME_VARS.match(var):
            continue          # 不是表变量（普通 dict/list）→ 与业务形状无关
        if key in m.group("rhs"):
            continue          # 条件 1：自己算自己 = 原地清洗
        if not _is_written_out(code, var):
            continue          # 条件 2：这一列没进产出 = 中间辅助列
        return True
    return False


def _mixed_shapes(code: str) -> list[str]:
    """返回代码里同时出现的业务形状名（≥2 个就是没做选择）。

    ★ 判据刻意保守（宁可漏报不误报）：误报的代价是把一份**能跑的** skill 打回重做，
      白烧一轮 LLM 还可能连续失败触发升级；漏报只是这一版产出略怪，
      后面还有沙箱验证和评审两道关。所以：
      · 形状① 要求"循环里写文件"两个条件同时成立，不是光有 groupby
        （形状②③④ 也会用 groupby 做聚合）；
      · 形状③ 要求赋值目标不出现在右侧（排掉原地清洗，见 _adds_new_column）。
    """
    hit = []
    for name, pats in _SHAPE_MARKERS.items():
        ok = all(p.search(code) for p in pats) if pats else False
        if name == "原表加计算列":
            ok = _adds_new_column(code)
        if ok:
            hit.append(name)
    return hit if len(hit) >= 2 else []


def _sanitize_code_line(line: str) -> str:
    """修一行代码里的全角符号：**字符串字面量内一字不动，注释内只做符号映射**。

    ★ 两个现成函数都不能直接用，各差一点（这是实测踩出来的，别"简化"回去）：

    1. `code_sanitize.fix_line_fullwidth`：字符串感知是对的，但对代码/注释区的
       非 ASCII **一律清空格**。那是 codegen 场景的正确兜底（只要能被 Python 解析），
       但 skill 的代码块里有大量**中文注释**，而注释正是要教给 LLM、
       并最终随脚本交到用户手上的东西。
       实测：`# 合并单元格读进来是 NaN，先 ffill` → `#      NaN,   ffill`。

    2. `skill_rewrite._sanitize_code_blocks`（无脑 str.replace 整块）：保住了注释，
       但**不区分字符串字面量**，于是把字符串里的成对符号也换掉、直接改坏语法。
       实测（就是本函数写错第一版时炸出来的）：
         print(f"结果在「{args.out}」目录下。")
         → print(f"结果在"{args.out}"目录下.")   ← SyntaxError
       ⚠️ `skill_rewrite._UNICODE_FIX` 里也有 `"「": '"'`，同样的隐患，
          只是 ANN 的两个 skill 代码块里目前没有全角字符，所以是**休眠的**。

    所以这里要的是：字符串内 → 完全不动；注释内 → 只查 FULLWIDTH_MAP（保中文）；
    代码区（引号外、非注释）→ 只查 FULLWIDTH_MAP（同样保中文，因为下游
    codegen 的 strip_code_fences 才是"必须能解析"的关口，这里不必激进）。
    """
    out: list[str] = []
    in_str = False
    quote = ""
    in_comment = False

    for ch in line:
        if in_str:
            # 字符串字面量内原样保留（中文、全角标点都不动）
            out.append(ch)
            if ch == quote:
                in_str = False
            continue
        if in_comment:
            # 注释内只做符号映射，中文保留
            out.append(FULLWIDTH_MAP.get(ch, ch))
            continue
        if ch in ("'", '"'):
            in_str = True
            quote = ch
            out.append(ch)
        elif ch == "#":
            in_comment = True
            out.append(ch)
        else:
            out.append(FULLWIDTH_MAP.get(ch, ch))
    return "".join(out)


def _sanitize(content: str) -> str:
    """把 ```python 代码块里的全角/Unicode 符号 ASCII 化，正文（块外）一字不动。

    块外不动的理由同 skill_rewrite：.md 正文有大量正常中文，
    箭头/破折号出现在说明文字里不影响任何东西。
    """
    def _fix_block(m: re.Match) -> str:
        code = m.group(1)
        fixed = "\n".join(_sanitize_code_line(l) for l in code.split("\n"))
        return "```python\n" + fixed + "```"

    return re.sub(r"```python\n(.*?)```", _fix_block, content, flags=re.DOTALL)


def _write_skill(content: str, name: str, thread_id: str) -> str:
    """落盘到 skills/generated/script/{date}_{short_tid}/{name}.md。"""
    short = (thread_id or "unknown")[:8]
    day = datetime.now().strftime("%Y-%m-%d")
    out_dir = GENERATED_SCRIPT_DIR / f"{day}_{short}"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.md"
    path.write_text(content, encoding="utf-8")
    return str(path)


# ============================================================
# 节点工厂
# ============================================================

def create_script_skill_gen_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回任务专属 skill 生成节点。

    节点签名：(state: dict) -> dict
    读取：state["script_spec"]、state["script_plan"]、state["data_profile"]、
          state["thread_id"]、state["skill_name"]/["skill_content"]（重生成时）、
          state["static_errors"]/["verify_error"]/["script_review"]（重生成的失败信息）
    写入：state["skill_name"]、state["skill_content"]、state["skill_file_path"]、
          state["skill_lessons"]、state["skill_revised"]、
          重生成时归零 state["code_retry"]/["review_retry"]
    """
    llm = ChatOpenAI(base_url=base_url, api_key=api_key, model=model, temperature=0.2)

    def script_skill_gen_node(state: dict) -> dict:
        writer = safe_stream_writer()
        spec: dict = state.get("script_spec") or {}
        plan: dict = state.get("script_plan") or {}
        profile: dict = state.get("data_profile") or {}
        thread_id: str = state.get("thread_id", "")

        # 是否重生成：已有 skill 且带着失败信息回来（README §六）
        is_revise = bool(state.get("skill_content")) and _failure_text(state) != ""
        prev_name = state.get("skill_name", "")
        name = _next_version(prev_name) if (is_revise and prev_name) else _skill_name(spec)

        # ★ 跨任务学习的唯一通道（README §五）：skill 不复用，教训必须靠这里传
        # ★ 2026-09-15 改喂 user_raw（原话）：教训里存的是原话，查询侧也须是原话。
        _lw_injected: list = []
        lessons = _load_lessons(profile=state.get("data_profile") or None,
                                user_intent=state.get("user_raw", "") or "",
                                state=state, injected_out=_lw_injected)

        # ★ 2026-09-18：查阅结果单独发 lessons_consulted，0 条也发。
        #   以前只夹在 skill_generated.lessons_used 里，且前端 N=0 时整段不渲染
        #   —— 用户真机两次脚本都 lessons=0，看起来像「没查」。
        writer({
            "type": "lessons_consulted",
            "skills": ["script_codegen"],
            "total": len(lessons),
            "message": (_t('script.script_skill_gen.consulted_v_historical_lessons', v1=len(lessons))
                        if lessons else _t('analysis.skill_select.no_past_experience_available_for_reference_yet')),
        })

        writer({"type": "progress",
                "message": (_t('script.script_skill_gen.the_previous_script_repeatedly_failed_regenerating_the_skill_template', v1=name)
                            if is_revise else _t('script.script_skill_gen.generating_a_script_template_for_this_task'))})
        logger.info(f"script_skill_gen 开始（revise={is_revise}, name={name}, "
                    f"lessons={len(lessons)}）")

        try:
            from .script_intake import _format_columns_detail

            lessons_block = _LESSONS_BLOCK.format(
                lessons="\n".join(f"- {l}" for l in lessons)) if lessons else ""
            fix_block = _FIX_BLOCK.format(
                failure=_failure_text(state),
                previous_skill=state.get("skill_content", "")[:6000],
            ) if is_revise else ""

            # ★ 上游抖动先当场退避重试再谈降级（2026-08-06 真机：一次 502/503
            #   把 plan/skill_gen/codegen 三个节点全打成降级或失败）。
            resp, _err = call_llm_with_retry(lambda: llm.invoke([
                SystemMessage(content=_SYSTEM_PROMPT.format(
                    whitelist=_t('analysis.text.list_separator').join(sorted(IMPORT_WHITELIST)))),
                HumanMessage(content=_USER_TEMPLATE.format(
                    base_skill=_read_base_skill(),
                    task_summary=spec.get("task_summary", ""),
                    required_columns=_t('analysis.text.list_separator').join(spec.get("required_columns", [])) or _t('script.script_codegen.unspecified'),
                    steps="\n".join(f"  {i}. {s}" for i, s in
                                    enumerate(spec.get("steps", []), 1)) or _t('script.script_codegen.none'),
                    output_desc=spec.get("output_desc", ""),
                    output_file=(spec.get("output_files") or ["处理结果.xlsx"])[0],
                    output_shape=spec.get("output_shape") or "other",
                    input_spec=plan.get("input_spec", ""),
                    output_spec=plan.get("output_spec", ""),
                    impl_steps="\n".join(f"  {i}. {s}" for i, s in
                                         enumerate(plan.get("impl_steps", []), 1)) or _t('script.script_codegen.none'),
                    error_handling="\n".join(f"  - {e}" for e in
                                             plan.get("error_handling", [])) or _t('script.script_codegen.none'),
                    deps=_t('analysis.text.list_separator').join(plan.get("deps", [])),
                    columns_detail=_format_columns_detail(profile),
                    lessons_block=lessons_block,
                    fix_block=fix_block,
                )),
            ]), stage="script_skill_gen", writer=writer)
            if _err is not None:
                raise _err
            content = localize_headings(_sanitize(_strip_wrapper(resp.content or "")))
            errors = _validate(content)
            if errors:
                # 不重试 LLM：基座 skill 本身满足全部契约（_skill_selftest 27/0 验过），
                # 拿它兜底比再赌一次 LLM 靠谱，也省一次调用。
                logger.warning(f"script_skill_gen: 生成的 skill 未过校验 {errors}，降级用基座")
                writer({"type": "progress",
                        "message": _t('script.script_skill_gen.the_generated_template_violates_the_contract_using_the_general')})
                content = _read_base_skill()
                name = f"{name}_fallback_base"
        except Exception as e:
            logger.warning(f"script_skill_gen LLM 调用失败，降级用基座 skill: {e}")
            writer({"type": "progress", "message": _t('script.script_skill_gen.template_generation_fallback_using_the_general_base_template')})
            content = _read_base_skill()
            name = f"{_skill_name(spec)}_fallback_base"

        content = localize_headings(content)
        try:
            path = _write_skill(content, name, thread_id)
            logger.info(f"script_skill_gen: skill 已落盘 {path}")
        except OSError as e:
            # 落盘失败不致命：content 在 state 里，codegen 照样能用
            logger.warning(f"script_skill_gen: skill 落盘失败（{e}），仅内存传递")
            path = ""

        out = {
            "skill_name": name,
            "skill_content": content,
            "skill_file_path": path,
            "skill_lessons": lessons,
        }
        from ...lesson_wiki.consult import merged_injected
        out.update(merged_injected(state, _lw_injected))
        if is_revise:
            # ★ 重生成后归零两个计数器并置位 skill_revised（README §六：只重生成一次，
            #   避免"改 skill → 还是错 → 再改 skill"的无限升级）
            out.update({"skill_revised": True, "code_retry": 0, "review_retry": 0})
            writer({"type": "progress", "message": _t('script.script_skill_gen.skill_template_regenerated_v_retrying_script_generation', v1=name)})

        writer({"type": "skill_generated", "skill_name": name,
                "revised": is_revise, "lessons_used": len(lessons),
                "message": _t('script.script_skill_gen.script_template_ready_v', v1=name)})
        return out

    return script_skill_gen_node


# ============================================================
# 失败信息与教训
# ============================================================

def _failure_text(state: dict) -> str:
    """把本轮失败信息拼成一段，供重生成时定位问题。

    三个来源对应三种失败（README §六的两个计数器）：
      static_errors  静态检查不过（语法/黑白名单/契约）
      verify_error   沙箱执行失败或未优雅报错
      script_review  评审打回的具体问题
    """
    parts = []
    if state.get("static_errors"):
        parts.append(_t('script.script_skill_gen.static_check_issues') + "\n".join(
            f"  - {e}" for e in state["static_errors"][:10]))
    if state.get("verify_error"):
        parts.append(_t('script.script_skill_gen.sandbox_verification_failed_v', v1=str(state['verify_error'])[:1500]))
    review = state.get("script_review") or {}
    if review and not review.get("passed", True):
        issues = review.get("issues") or []
        parts.append(_t('script.script_skill_gen.review_issues') + "\n".join(f"  - {i}" for i in issues[:10]))
        if review.get("suggestion"):
            parts.append(_t('script.script_skill_gen.review_suggestions_v', v1=review['suggestion']))
    return "\n\n".join(parts)


def _load_lessons(limit: int = 10, profile: dict | None = None,
                  user_intent: str = "", *, state: dict | None = None,
                  injected_out: list | None = None) -> list[str]:
    """读历史教训（跨任务学习的唯一通道，README §五）。

    memory/ 是运行时目录（相对 cwd，且 gitignore），冷启动第一个任务拿不到教训是
    预期行为 —— get_lessons_for_stage 对目录不存在有兜底，返回空列表。

    ★ profile 传下去做"同一份表优先"，intent="script" 只读脚本侧的桶
      （2026-09-13 治串味）。不传也能跑，只是回到"不分表混排"的老行为。
    ★ user_intent = 用户需求原文，喂检索层第③级"相似意图"（2026-09-14）。
      脚本侧尤其需要它：同一份表可以派生出无数种脚本诉求，光靠表指纹分不开。
    """
    try:
        from ...agents.memory_agent import get_lessons_for_stage
        # 教训 wiki T10：给了 decision_point → wiki 模式先查模式库（codegen 只给 anti_pattern），
        #   空或异常退回 classic；classic 下这两个参数不读，返回值逐字节不变。
        return get_lessons_for_stage("script_codegen", limit=limit,
                                     profile=profile, intent="script",
                                     user_intent=user_intent,
                                     decision_point="codegen", state=state,
                                     injected_out=injected_out)
    except Exception as e:
        logger.warning(f"script_skill_gen: 读历史教训失败（{e}），本次无教训注入")
        return []


def _strip_wrapper(text: str) -> str:
    """去掉 LLM 偶尔把整个 .md 包进 ``` 的外层围栏。

    只处理"整体被包起来"这一种情况 —— 不能用 strip_code_fences，
    那个是提取代码块，会把 .md 的正文全丢掉只留 python 代码。
    """
    s = (text or "").strip()
    if not s.startswith("```"):
        return s
    lines = s.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return s
