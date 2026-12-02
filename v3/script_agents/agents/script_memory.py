"""script_memory 节点 —— 沉淀教训（确定性，不调 LLM）。

★★ 本节点在这个子系统里的地位比在别处高得多（README §五）：
  skill **每次都新生成、不复用**，所以"上一个任务踩的坑"不会通过 skill 传给下一个任务。
  **`memory/lessons/` 是唯一的跨任务学习通道**。这里写得好不好，直接决定
  下一个任务的 script_skill_gen 能不能少踩一个坑。
  （analysis 侧还有共享 skill 兜底，这边没有。）

所以本节点的核心纪律是：**写可迁移的教训，不写本次任务的流水账**。
  ✅ "缺列检查要在 ffill 之前做，否则 KeyError 先炸"     ← 换个任务照样成立
  ❌ "本次拆了 12 个部门 sheet"                          ← 对下一个任务毫无价值

判据（`_is_transferable`）：教训必须落在"某类输入形态 → 该怎么写"上，
而不是"这次跑出了什么数"。所以本节点只从**失败信号**里提炼
（静态检查拦了什么、沙箱哪遍没过、评审打回什么、skill 是否重生成过），
不从"成功产出了几个文件"里编教训。

对齐 ann_agents/agents/mining_memory.py 的落盘布局（entries/ 按日期 + lessons/ 平铺）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import json
import os
import re
from datetime import datetime
from pathlib import Path

from loguru import logger

from ...tools.lesson_meta import build_lesson_meta, write_lesson
from .._util import safe_stream_writer

# 与 memory_agent / mining_memory 同一个运行时目录（相对 cwd = analysis_agent/，已 gitignore）。
# 冷启动时不存在是正常的，读侧 get_lessons_for_stage 对此有兜底。
MEMORY_DIR = Path("memory")
ENTRIES_DIR = MEMORY_DIR / "entries"
LESSONS_DIR = MEMORY_DIR / "lessons"

# ★ 教训挂在 "script_codegen" 这个 stage 名下 —— 必须与 script_skill_gen._load_lessons
#   里 get_lessons_for_stage("script_codegen") 的参数一致，否则写进去的教训永远读不出来
#   （这类"写一个名字、读另一个名字"的静默失联，verify_s2 有断言守）。
LESSON_STAGE = "script_codegen"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# 教训提炼（纯规则）
# ============================================================

# 静态检查 kind → 可迁移的教训模板。
# 这些是"写脚本时该注意什么"，与具体任务无关，所以可以模板化。
_STATIC_LESSON = {
    "dangerous": _t('script.script_memory.do_not_include_file_deletion_network_process_creation_or'),
    "import": _t('script.script_memory.use_only_allowlisted_libraries_pandas_numpy_openpyxl_xlsxwriter_matplotlib'),
    "main_guard": _t('script.script_memory.put_business_logic_inside_main_with_an_if_name'),
    "argparse": _t('script.script_memory.use_an_argparse_positional_argument_with_a_sys_argv'),
    "syntax": _t('script.script_memory.generated_code_must_parse_as_python_do_not_use'),
}

# 沙箱验证失败的特征 → 教训。按 verdict_reason 里的关键词匹配。
_VERIFY_LESSON = [
    (("退出码 0", "以退出码 0", _t('script.script_memory.match_zero_exit')),
     _t('script.script_memory.invalid_input_missing_columns_empty_table_must_exit_nonzero')),
    (("traceback",),
     _t('script.script_memory.catch_all_exceptions_with_try_except_and_convert_them')),
    (("不是中文", "中文提示", _t('script.script_memory.match_wrong_language')),
     _t('script.script_memory.error_messages_must_be_in_english_for_excel_users')),
    (("没有任何提示", "没有提示", _t('script.script_memory.match_no_message')),
     _t('script.script_memory.print_an_explanation_before_a_nonzero_exit_exiting_alone')),
    (("没产出", "没有产出", _t('script.script_memory.match_no_files')),
     _t('script.script_memory.the_original_data_run_must_write_a_result_file')),
    (("超时", _t('script.script_memory.match_timeout')),
     _t('script.script_memory.avoid_interactive_input_calls_or_potential_infinite_loops_the')),
]


def _lessons_from_state(state: dict) -> list[str]:
    """从本轮的失败信号里提炼可迁移教训。

    ★ 只从失败提炼，不从成功编造 —— "这次产出了 12 个文件"对下一个任务没有信息量，
      写进 lessons 只会挤占注入额度（get_lessons_for_stage 有 limit）。
    """
    out: list[str] = []

    # 1. 静态检查拦下的问题（kind 是确定的枚举，直接映射）
    static_result = state.get("static_result") or {}
    for issue in static_result.get("issues", []):
        tip = _STATIC_LESSON.get(issue.get("kind"))
        if tip and tip not in out:
            out.append(tip)

    # 2. 三遍验证未过的原因
    verify = state.get("verify_result") or {}
    for case in verify.get("cases", []):
        if case.get("passed"):
            continue
        reason = (case.get("verdict_reason") or "").lower()
        raw = case.get("verdict_reason") or ""
        for keywords, tip in _VERIFY_LESSON:
            if any(k in raw or k.lower() in reason for k in keywords):
                if tip not in out:
                    out.append(tip)

    # 3. 评审打回的问题（LLM 写的自然语言，直接收录但要过可迁移性判据）
    review = state.get("script_review") or {}
    if not review.get("passed", True):
        for issue in (review.get("issues") or [])[:5]:
            text = str(issue).strip()
            if text and _is_transferable(text) and text not in out:
                out.append(text)

    return out


# 含这些词的多半是本次任务的流水账，不是可迁移知识。
# ★ 2026-08-03 真机实测：第一版规则太松，4 条沉淀里 3 条是流水账 ——
#   评审打回的意见天然是"针对这一版代码"的（提函数名、提具体文件名、说"当前脚本"），
#   直接收录等于把一次性内容塞进唯一的跨任务通道，还会挤掉真有用的
#   （get_lessons_for_stage 有 limit）。故判据加严到下面三类。
_SPECIFIC_HINTS = re.compile(
    r"\d+\s*(行|列|个文件|个 sheet|个部门|个地区)"   # 具体计数
    r"|本次|这次|当前(脚本|代码|实现|运行|版本)|该文件|此文件|上一版|这一版"
    r"|`[^`]+`"                                      # 反引号引用的具体标识符/文件名
    r"|\.xlsx|\.xls|\.csv"                           # 具体文件名
)

_LANG_SPECIFIC_HINTS = re.compile(_t('script.script_memory.specific_hints_pattern'))

# 代码标识符特征：LLM 提到的**自定义** snake_case 函数名（write_region_files 那种）
# —— 那是"这一版代码"的细节，换个任务就不存在了。
# ★ 白名单排除通用 API：sys.exit / pd.read_excel / df.to_excel / os.makedirs 这些
#   出现在可迁移教训里是**正常且必要**的（"必须 sys.exit(1) 非零退出"就是通用做法）。
#   第一版没排除，直接误滤掉了内置模板里的教训 —— 那些恰恰是最该保留的。
_GENERIC_APIS = (
    "sys.exit", "pd.read_excel", "pd.to_numeric", "pd.to_datetime",
    "df.to_excel", "os.makedirs", "os.path", "read_excel", "to_excel",
    "ffill", "groupby", "dropna", "astype",
)
# ★ 不要求后面跟括号：LLM 常裸写函数名（"write_region_files 的异常分支被截断"）。
#   第一版写成 r"...\s*\(" 就漏掉了这种最常见的形态。
_SNAKE_FUNC = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+){1,})\b")


def _mentions_custom_function(text: str) -> bool:
    """是否提到了本次代码的自定义函数名（而非通用 API）。"""
    for m in _SNAKE_FUNC.finditer(text):
        name = m.group(1)
        if not any(g in name or name in g for g in _GENERIC_APIS):
            return True
    return False


def _failure_stage(state: dict) -> str:
    """教训主要来自哪个环节（进 lesson 记录的 stage 字段，供后期按环节检索）。

    ★ 与 LESSON_STAGE 是两个不同的东西，别混：
      LESSON_STAGE（"script_codegen"）是**读侧匹配键**，写死不能动；
      这里的 stage 是**元数据**，说明这条教训是在哪一步踩出来的。

    按严重性排序返回最靠前的一个：静态检查被拦 > 沙箱没过 > 评审打回。
    三者都没有（成功流程）返回空串 —— 那种情况本来也不产出教训。
    """
    if (state.get("static_result") or {}).get("issues"):
        return "static_review"
    verify = state.get("verify_result") or {}
    if any(not c.get("passed") for c in verify.get("cases", [])):
        return "sandbox_verify"
    if not (state.get("script_review") or {}).get("passed", True):
        return "script_review"
    return ""


def _error_digest(state: dict) -> str:
    """失败原因摘要（进 lesson 记录的 error_digest 字段）。

    只取最能说明问题的一两条，**不塞整段 traceback** ——
    这条记录将来会被整条读进 prompt，长文本会挤掉教训正文本身。
    """
    parts: list[str] = []

    for issue in (state.get("static_result") or {}).get("issues", [])[:2]:
        kind = issue.get("kind", "")
        msg = str(issue.get("message", ""))[:80]
        parts.append(_t('script.script_memory.static_v_v', v1=kind, v2=msg) if msg else _t('script.script_memory.static_v', v1=kind))

    verify = state.get("verify_result") or {}
    for case in verify.get("cases", []):
        if case.get("passed"):
            continue
        reason = str(case.get("verdict_reason") or "")[:80]
        parts.append(_t('script.script_memory.sandbox_v_v', v1=case.get('case', '?'), v2=reason))
        if len(parts) >= 3:
            break

    if state.get("blocked") and state.get("block_reason"):
        parts.append(_t('script.script_memory.stopped_v', v1=str(state['block_reason'])[:80]))

    return " | ".join(parts[:3])


def _is_transferable(text: str) -> bool:
    """判断一条教训是否值得跨任务保留。

    ★ 宁可漏收也不错收（这个不对称是刻意的）：
      lessons 是本子系统**唯一**的跨任务通道（skill 每次重生成、不复用），
      且注入有条数上限。收进一条"本次拆了 12 个部门"就挤掉一条真有用的；
      而漏收一条只是少学一点 —— 下次同类失败还会再沉淀一次。
    """
    if len(text) < 12:
        return False
    if _SPECIFIC_HINTS.search(text) or _LANG_SPECIFIC_HINTS.search(text):
        return False
    if _mentions_custom_function(text):
        return False
    # 太长的多半是把评审意见整段抄下来（含大量本次上下文），截断也没法变通用
    if len(text) > 200:
        return False
    return True


def _codegen_event_kwargs(state: dict) -> dict:
    """失败教训的 L1 事件参数。失败返回 {}（= 按旧形态写，不丢教训）。"""
    try:
        from ...lesson_wiki.harvest.script import codegen_event_kwargs
        return codegen_event_kwargs(state)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"script_memory: 事件字段提取失败，按旧形态写入: {type(e).__name__}: {e}")
        return {}


def _write_wiki_events(state: dict) -> None:
    try:
        from ...lesson_wiki.harvest.script import harvest_events
        events = harvest_events(state)
        tid = str(state.get("thread_id") or "")[:8]
        for ev in events:
            write_lesson(LESSONS_DIR, f"script_ev_{tid}", ev)
        if events:
            logger.info(f"script_memory: 沉淀 wiki 事件 {len(events)} 条")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"script_memory: wiki 事件沉淀失败（主流程照常）: {type(e).__name__}: {e}")


# ============================================================
# 节点工厂
# ============================================================

def create_script_memory_node():
    """返回记忆沉淀节点（确定性，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：script_spec / script_plan / skill_name / static_result / verify_result /
          script_review / code_retry / review_retry / skill_revised / degraded
    写入：memory_entry；副作用：落 memory/entries/、memory/lessons/
    """

    def script_memory_node(state: dict) -> dict:
        writer = safe_stream_writer()
        thread_id = str(state.get("thread_id", "unknown"))
        spec: dict = state.get("script_spec") or {}
        review: dict = state.get("script_review") or {}
        verify: dict = state.get("verify_result") or {}

        lessons = _lessons_from_state(state)

        # ★ 教训元数据（供后期按"相同文件/相同意图"检索，见 8.5开发流程.txt §A3/§B2）。
        #   必须在**这里**取：写教训的这一刻 state 里还有画像和用户原话，
        #   落盘之后就再也补不回来了。
        meta = build_lesson_meta(
            intent="script",
            profile=state.get("data_profile") or {},
            # ★ 用户原话，不是 spec["task_summary"]（那是 LLM 转写的）。
            #   将来按"相同意图"检索时，比的必须是用户怎么说的。
            # ★★ 2026-09-15：改读 `user_raw`。此前读的 `user_intent` 其实也是
            #   LLM 转写的（route 层的 cleaned_query）—— 这条注释一直是对的，
            #   只是喂进来的值不符合它。实测重写句把不同任务洗成同一模板句。
            user_intent=state.get("user_raw", "") or "",
            stage=_failure_stage(state),
            error_digest=_error_digest(state),
            # 教训 wiki T04：失败教训补 decision_point=codegen + scene（提取逻辑在 lesson_wiki）
            **_codegen_event_kwargs(state),
        )

        entry = {
            "type": "script_generation",
            "thread_id": thread_id,
            "task_summary": spec.get("task_summary", ""),
            "script_name": spec.get("script_name", ""),
            "required_columns": spec.get("required_columns", []),
            "steps_count": len(spec.get("steps", [])),
            "deps": spec.get("deps", []),
            "skill_name": state.get("skill_name", ""),
            "skill_revised": bool(state.get("skill_revised")),
            "confirm_rounds": state.get("confirm_rounds", 0),
            "code_retry": state.get("code_retry", 0),
            "review_retry": state.get("review_retry", 0),
            "verify_summary": verify.get("summary", ""),
            "verify_passed": bool(state.get("verify_passed")),
            "review_passed": bool(review.get("passed")),
            "degraded": bool(state.get("degraded")),
            "blocked": bool(state.get("blocked")),
            "block_reason": state.get("block_reason", ""),
            "lessons_learned": lessons,
            "created_at": _now(),
        }

        # ---- 落 entry（日期子目录，对齐 memory_agent / mining_memory 布局）----
        try:
            date_dir = ENTRIES_DIR / datetime.now().strftime("%Y-%m-%d")
            os.makedirs(date_dir, exist_ok=True)
            with open(date_dir / f"script_{thread_id[:12]}.json", "w",
                      encoding="utf-8") as f:
                json.dump(entry, f, ensure_ascii=False, indent=2)
        except OSError as e:
            logger.warning(f"script_memory: 落盘 entry 失败: {e}")

        # ---- 落 lessons（★ 唯一的跨任务通道，见模块 docstring）----
        written = 0
        if lessons:
            try:
                os.makedirs(LESSONS_DIR, exist_ok=True)
                for i, lesson in enumerate(lessons):
                    record = {
                        # ★ skill 字段必须是 LESSON_STAGE：读侧按
                        #   record["skill"] == stage 精确匹配（memory_agent
                        #   get_lessons_for_stage），写别的名字就永远读不出来
                        "skill": LESSON_STAGE,
                        "lesson": lesson,
                        "thread_id": thread_id,
                        "task": spec.get("task_summary", "")[:100],
                        # ★ meta 放在最后展开：它带 created_at，覆盖上面没关系
                        #   （同一时刻的两个时间戳），但反过来会丢掉元数据。
                        **meta,
                    }
                    # ★ 走公共 write_lesson：落到 lessons/<intent>/<schema_fp>.jsonl
                    #   追加一行（2026-09-13 起）。原先靠文件名唯一防覆盖，
                    #   `_{i}` 区分同一批的多条、却挡不住"同一秒跑完两次任务"；
                    #   现在"不覆盖"由 append 结构性保证，prefix 只进日志不进路径。
                    #   ⚠ script 侧同一批的多条教训正文各不相同 → 判重键不同
                    #     （dedupe_key 对 script/mining 走正文哈希），不会互相吞掉。
                    write_lesson(LESSONS_DIR, f"script_{thread_id[:8]}_{i}", record)
                    written += 1
            except OSError as e:
                logger.warning(f"script_memory: 落盘 lessons 失败: {e}")

        # ---- 教训 wiki T04：需求修正 / 打回后修好 事件（与上面互不影响，各自 try）----
        _write_wiki_events(state)

        logger.info(f"script_memory: entry 已落盘，沉淀 {written} 条教训")
        if written:
            writer({"type": "progress",
                    "message": _t('script.script_memory.saved_v_lessons_for_similar_tasks_in_the_future', v1=written)})
        return {"memory_entry": entry}

    return script_memory_node
