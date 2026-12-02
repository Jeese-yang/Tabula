"""教训元数据构造器 —— 三个子系统写 memory/lessons/ 时共用的字段 schema。

【为什么单独一个模块（不在三处各写一份）】
写教训的那一刻，state 里躺着表结构、用户原话、失败原因；但历史上落盘只存了
5 个字段（skill/lesson/thread_id/task/created_at），其余全丢。这是**不可逆的损失**：
以后想给历史教训补元数据，已经没地方补了，只能从零重新积累。

三处写侧（script_memory / mining_memory / analysis_gen_code_subagent）字段必须**同名同义**，
否则将来按 file_fingerprint 或 intent 检索时，三个子系统的记录对不上号 ——
那等于三个互不相通的池子。故字段定义放这里做单一事实源，
同 tools/code_sanitize.py 抽公共净化逻辑的先例。

【与向量检索（后期工作）的关系】
本模块**只负责把已有信息写全**，纯 JSON，零新依赖 —— 不算 embedding、不建库。
字段名就是将来向量库的元数据 schema（见 docs_开发日志/8.5开发流程.txt §B2），
所以现在定下来之后不要改名：改名会让新旧记录无法一起检索。

【读侧兼容是硬要求】
memory_agent.get_lessons_for_stage 的匹配键仍是 record["skill"]，本模块不碰它。
旧格式记录（只有那 5 个字段）必须照样读得出来 —— 新字段一律当可选处理。

【落盘形态（2026-09-13 改）】
    memory/lessons/<intent>/<schema_fingerprint>.jsonl     一条教训一行
原先是一条教训一个 `.json` 平铺在 `lessons/` 下，三个子系统各一套文件名约定。
改动理由与取舍见 docs_开发日志/9.13开发流程.md，这里只记要点：

· **按 <intent>/<schema_fp> 归类** —— 检索单元是"哪个子系统 + 哪份表"。
  串味就是这么来的：读侧只按 skill 名匹配，于是"不要用 月收入 画散点"
  这种只对某份客户数据成立的教训，会被注入到分析销售数据的 prompt 里。
· **两个指纹都写，各有各的语义，不要合二为一**：
    - `file_fingerprint`  = fingerprint_profile()，含行列数。
      `skill_scope` 数"这条规则在几份互不相同的数据上成立"要用它，
      那里"行数变了算另一份数据"是**对的**（读数不可比）。
    - `schema_fingerprint` = 只按列名+dtype，决定落哪个 .jsonl。
      同一份表下个月多了几行 → 老指纹会变、新指纹不变，
      而"同一份表跨时间累积教训"要的正是后者。
  ⚠ 别拿 schema 指纹去喂 skill_scope：那会把"同表多几行"也算成一份新证据，
    等于给形态性判定放水（判错的代价是把某用户的业务语境固化成全体用户的规则）。
· **JSONL 追加而不是 JSON 单文件累积**：单文件累积要"读全文→改→写全文"，
  丢一条的表现是"少了一条、不报错"（铁律 7 那次静默覆盖同一失效模式）。
  一行 = 一个 chunk，也正好是将来灌向量库的迭代单位。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from loguru import logger

# 教训记录里【新增】的元数据字段名。
# ★ 不含 skill/lesson/thread_id/created_at —— 那 4 个是原有字段，
#   其中 skill 是读侧匹配键（memory_agent.get_lessons_for_stage），动它就全线失联。
META_FIELDS = (
    "file_fingerprint",   # 表结构指纹（含行列数）：skill_scope 数"几份不同数据"用它
    "schema_fingerprint", # 只按列名+dtype 的指纹：决定落哪个 .jsonl（跨时间累积）
    "table_shape",        # {"rows","cols","columns"}：表长什么样
    "user_intent",        # ★ 用户原话，不是 LLM 转写过的 task_summary
    "stage",              # 教训来自哪个环节（static_review/sandbox_verify/...）
    "error_digest",       # 失败原因摘要（截断，不塞整段 traceback）
    "intent",             # analysis | mining | script：跨子系统检索时区分来源
)

# 落盘目录名里 intent 的兜底值。空 intent 会让记录落到 lessons/ 根下，
# 那等于回到平铺形态、读侧按 intent 过滤时找不到 —— 显式给个桶，别静默。
_UNKNOWN_INTENT = "_unknown"
# 同理：没有画像 → 算不出 schema 指纹。**不要塞"空表的哈希"**
# （那会让所有无画像记录挤在同一桶里互相污染），单独一个桶装它们。
_NO_SCHEMA = "_noschema"

# 目录/文件名安全字符。intent 是内部枚举（analysis/mining/script），
# 但它来自 state，防一手路径穿越（"../"）与非法字符。
_SAFE_SEG = re.compile(r"[^0-9A-Za-z_.-]")

# 单字段截断上限。教训记录是要被整条读进 prompt 的，
# 塞一整段 traceback 会挤掉真正的教训正文。
_MAX_INTENT = 300
_MAX_DIGEST = 300
_MAX_COLUMNS = 40      # 列名最多记这么多个（宽表几百列时防记录膨胀）


# ============================================================
# L1 业务事件字段（2026-10-31，教训 wiki T01）
# ============================================================
# ★ 字段名定下就不改（总览约定 9）。全部可选：旧记录缺省，读侧用
#   derive_event_fields 派生，**不写回文件**（JSONL 是唯一事实源，约定 1）。
# ★ 写侧不传这些参数时，build_lesson_meta 的输出与 T01 之前**逐键一致**——
#   新字段只在显式传入时才出现，避免三处现有写侧的落盘内容悄悄变形。
EVENT_FIELDS = ("event_id", "decision_point", "kind", "scene",
                "action", "outcome", "evidence")

# 各子系统的决策点枚举。检索按 (intent, decision_point) 问，所以这里是单一事实源。
DECISION_POINTS: dict[str, tuple[str, ...]] = {
    "analysis": ("planning", "ui_design", "codegen", "review"),
    "mining": ("model_select", "planning", "train_codegen", "optimize", "review"),
    "script": ("intake", "codegen", "review"),
    "general": ("tool_use",),          # T13 通用助手：只接工具经验
}
# 认不出的决策点一律落这个值，**不猜**（猜错会把教训注入到错误的阶段）。
UNKNOWN_DECISION_POINT = "unknown"

LESSON_KINDS = ("anti_pattern", "practice", "pitfall")

# ★ 只供 wiki 引擎消费的 stage（T02 起各写入点新增的过程事件）。
#   classic 检索（lesson_retrieval.search_lessons）跳过它们：这些事件的 skill 字段
#   就是根 skill，不跳过就会被 classic 按 skill 匹配注入 prompt，一轮优化 6 条
#   直接占满注入额度 —— 那违反"classic 模式行为不变"（总览约定 2）。
#   T03/T04 新增的过程事件 stage 也登记到这里。
WIKI_ONLY_STAGES: frozenset[str] = frozenset({
    "optimize_round",      # T02 mining：optimize_history 每轮
    "trajectory_snapshot", # A3 mining：任务交付后的全局最优轨迹快照（wiki/classic 经专用入口检索，不进通用 classic prompt）
    "review_dispatch",     # T03 analysis：评审打回 → 重做后读数对比
    "review_pitfall",      # T03 analysis：评审发现的已知类别缺陷（核查清单）
    "review_choice",       # T03 analysis：用户在二选一中断里的选择
    "intake_revise",       # T04 script：需求确认 ≥2 轮
    "review_fixed",        # T04 script：评审打回后最终修好
    "wiki_feedback",       # T07 引擎：模式被注入（hit）/ 注入后又犯（relapse）的反馈事件
    "wiki_status",         # T11 引擎：手工标模式状态（absorbed / retired / active）
    "codegen_fix",         # T12 mining：写训练 / 预处理代码时被内评审或沙箱打回的错误类别
    "tool_fix",            # T13 general：通用助手工具调用 失败 → 换写法成功 的经历
})
OUTCOME_DIRECTIONS = ("lower", "higher")


def _num_or_none(v: Any, field: str) -> float | None:
    """before/after 只收数值；bool 不算数值（True 会被当成 1.0 混进 delta）。"""
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        logger.warning(f"lesson_meta: outcome.{field}={v!r} 不是数值，置 None")
        return None
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):   # nan/inf 进 effect 聚合会污染均值
        logger.warning(f"lesson_meta: outcome.{field}={v!r} 非有限数，置 None")
        return None
    return f


def normalize_outcome(outcome: dict | None) -> dict | None:
    """校验并规范化 outcome。**不抛异常**：非法子字段置 None 并记 warning。

    形态：{"metric": str, "before": float|None, "after": float|None,
           "direction": "lower"|"higher"|None, "effective": bool|None}

    ★ effect 只从读数算（约定 4），所以这里宁可置空也不"修正"——
      把 "85%" 之类猜成 0.85 会让一条伪读数进入 effect 聚合，且事后无从察觉。
    """
    if outcome is None:
        return None
    if not isinstance(outcome, dict):
        logger.warning(f"lesson_meta: outcome 不是 dict（{type(outcome).__name__}），置 None")
        return None
    direction = outcome.get("direction")
    if direction is not None and direction not in OUTCOME_DIRECTIONS:
        logger.warning(f"lesson_meta: outcome.direction={direction!r} 不合法，置 None")
        direction = None
    effective = outcome.get("effective")
    if effective is not None and not isinstance(effective, bool):
        logger.warning(f"lesson_meta: outcome.effective={effective!r} 不是 bool，置 None")
        effective = None
    return {
        "metric": str(outcome.get("metric") or ""),
        "before": _num_or_none(outcome.get("before"), "before"),
        "after": _num_or_none(outcome.get("after"), "after"),
        "direction": direction,
        "effective": effective,
    }


def _normalize_decision_point(intent: str, dp: str) -> str:
    allowed = DECISION_POINTS.get(intent, ())
    if dp in allowed:
        return dp
    logger.warning(f"lesson_meta: decision_point={dp!r} 不在 {intent or '<空>'} 的枚举里，"
                   f"记为 {UNKNOWN_DECISION_POINT}")
    return UNKNOWN_DECISION_POINT


def _normalize_kind(kind: str) -> str | None:
    if kind in LESSON_KINDS:
        return kind
    logger.warning(f"lesson_meta: kind={kind!r} 不合法，置 None")
    return None


def _normalize_action(action: Any) -> dict | None:
    if not isinstance(action, dict):
        logger.warning(f"lesson_meta: action 不是 dict（{type(action).__name__}），置 None")
        return None
    detail = action.get("detail")
    return {"category": str(action.get("category") or ""),
            "detail": detail if isinstance(detail, dict) else {}}


def _normalize_evidence(evidence: Any) -> dict | None:
    if not isinstance(evidence, dict):
        logger.warning(f"lesson_meta: evidence 不是 dict（{type(evidence).__name__}），置 None")
        return None
    normalized = {"source": str(evidence.get("source") or ""),
                  "thread_id": str(evidence.get("thread_id") or "")}
    if normalized["source"] == "training_round":
        for key in ("round", "parent_round", "validation_id", "parent_validation_id",
                    "parent_metric", "parent_direction", "status", "parent_status", "min_delta"):
            if key in evidence:
                normalized[key] = evidence[key]
    elif normalized["source"] == "trajectory_snapshot":
        for key in ("delivered_round", "highest_scoring_round", "selection_reason",
                    "optimize_rounds", "delivery_verified", "usability",
                    "leakage_warning", "eligible", "ineligible_reasons"):
            if key in evidence:
                normalized[key] = evidence[key]
    for key in ("retrieved_lessons", "applied_lessons"):
        if isinstance(evidence.get(key), list):
            normalized[key] = [item for item in evidence[key] if isinstance(item, str)]
    return normalized


def fingerprint_profile(profile: dict | None) -> str:
    """按【列名 + dtype + 行列数】算表结构指纹。

    与 memory_agent._compute_fingerprint 保持同样的构成，好让两边算出来的值可比。
    ★ 排序后再哈希：列顺序不同但结构相同的表应视为同一份
      （用户下个月导出的表列顺序可能变，但那是"同类文件"）。

    profile 为空时返回空串，而不是某个"空表的哈希" ——
    否则所有没画像的记录会挤在同一个指纹下，检索时互相污染。
    """
    if not profile:
        return ""
    columns = profile.get("columns") or []
    key_parts = [
        str(profile.get("row_count", 0)),
        str(profile.get("column_count", len(columns))),
        str(sorted(str(c.get("name", "")) for c in columns)),
        str(sorted(str(c.get("dtype", "")) for c in columns)),
    ]
    return hashlib.md5("|".join(key_parts).encode()).hexdigest()[:12]


def schema_fingerprint(profile: dict | None) -> str:
    """按【列名 + dtype】算表结构指纹 —— **不含行列数**。教训归类专用。

    ★ 与 fingerprint_profile 的区别就是"行数变了算不算同一份表"，
      两者刻意并存（2026-09-13）：

      | 场景 | fingerprint_profile | schema_fingerprint |
      |---|---|---|
      | 同一份表下个月多了几行 | 不同 | **同** ← 教训要的是这个 |
      | 改了一个列名          | 不同 | 不同 |

      教训层要"同一份表跨时间累积"，所以用本函数；
      `skill_scope` 要"这条规则在几份互不相同的数据上都成立"，
      那里"多了几行算另一份读数"是对的，**继续用 fingerprint_profile**。
      拿本函数去喂 scope 判定 = 给形态性判定放水，见模块 docstring。

    ⚠ 不含 column_count：列数是列名集合的函数，再算一遍是同一信息重复编码
      （而且列名重复时两者会不一致，那种表本来就该按列名集合归一）。

    profile 为空时返回空串（同 fingerprint_profile 的理由：
    不能让所有无画像记录挤在同一个"空表哈希"下互相污染）。
    """
    if not profile:
        return ""
    columns = profile.get("columns") or []
    if not columns:
        return ""
    key_parts = [
        str(sorted(str(c.get("name", "")) for c in columns)),
        str(sorted(str(c.get("dtype", "")) for c in columns)),
    ]
    return hashlib.md5("|".join(key_parts).encode()).hexdigest()[:12]


def table_shape_of(profile: dict | None) -> dict:
    """从画像提取表形状。列名只留前 _MAX_COLUMNS 个（宽表防膨胀）。"""
    if not profile:
        return {}
    columns = profile.get("columns") or []
    names = [str(c.get("name", "")) for c in columns if c.get("name")]
    shape: dict[str, Any] = {
        "rows": int(profile.get("row_count", 0) or 0),
        "cols": int(profile.get("column_count", len(columns)) or 0),
        "columns": names[:_MAX_COLUMNS],
    }
    if len(names) > _MAX_COLUMNS:
        shape["columns_truncated"] = True
    return shape


def build_lesson_meta(
    *,
    intent: str,
    profile: dict | None = None,
    user_intent: str = "",
    stage: str = "",
    error_digest: str = "",
    decision_point: str | None = None,
    kind: str | None = None,
    scene: dict | None = None,
    action: dict | None = None,
    outcome: dict | None = None,
    evidence: dict | None = None,
) -> dict:
    """构造教训记录的元数据部分（不含 skill/lesson/thread_id）。

    调用方把返回值 ** 展开进自己的记录 dict 即可：
        rec = {"skill": ..., "lesson": ..., "thread_id": ...,
               **build_lesson_meta(intent="script", profile=..., ...)}

    Args:
        intent: analysis | mining | script —— 哪个子系统写的
        profile: data_profile（没有就传 None，指纹与形状留空）
        user_intent: ★ 用户原话。拿不到就留空，**不要拿 LLM 转写的摘要顶替** ——
                     那样将来按"相同意图"检索时，比的是模型的话不是用户的话。
        stage: 教训来自哪个环节
        error_digest: 失败原因摘要
        decision_point / kind / scene / action / outcome / evidence:
            L1 业务事件字段（T01）。**只有显式传入（非 None）才出现在返回值里**，
            不传时输出与 T01 之前逐键一致。非法值置 None/unknown 并记 warning，不抛。
    """
    meta = {
        # 两个指纹并存，语义不同，见模块 docstring 与 schema_fingerprint 的表格。
        "file_fingerprint": fingerprint_profile(profile),
        "schema_fingerprint": schema_fingerprint(profile),
        "table_shape": table_shape_of(profile),
        "user_intent": str(user_intent or "")[:_MAX_INTENT],
        "stage": str(stage or ""),
        "error_digest": str(error_digest or "")[:_MAX_DIGEST],
        "intent": str(intent or ""),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _intent = str(intent or "")
    if decision_point is not None:
        meta["decision_point"] = _normalize_decision_point(_intent, str(decision_point))
    if kind is not None:
        meta["kind"] = _normalize_kind(str(kind))
    if scene is not None:
        if isinstance(scene, dict):
            meta["scene"] = dict(scene)
        else:
            logger.warning(f"lesson_meta: scene 不是 dict（{type(scene).__name__}），置 None")
            meta["scene"] = None
    if action is not None:
        meta["action"] = _normalize_action(action)
    if outcome is not None:
        meta["outcome"] = normalize_outcome(outcome)
    if evidence is not None:
        meta["evidence"] = _normalize_evidence(evidence)
    return meta


# 旧记录（T01 之前写的）按 stage 派生决策点。只列**确知**的映射，其余 unknown。
# script 侧所有现有 stage（static_review / sandbox_verify / script_review ...）
# 都来自 codegen 之后的检查环节，教训内容是"代码该怎么写"，故整体映射 codegen。
_LEGACY_STAGE_MAP: dict[tuple[str, str], str] = {
    ("analysis", "chart_unrealizable"): "codegen",
    ("mining", "train_verdict"): "planning",
}


def _legacy_event_id(record: dict) -> str:
    """旧记录没有 event_id → 派生一个**稳定**的（同一条记录每次读都得同一个值）。

    用 dedupe_key + first_seen：dedupe_key 在同文件内唯一，first_seen 区分
    极少数跨文件同键的情况。不用 uuid4：每次读都变的 id 无法做溯源。
    """
    key = str(record.get("dedupe_key") or dedupe_key(record))
    if key.startswith(("round|", "snapshot|")):
        return uuid.uuid5(uuid.NAMESPACE_URL, key).hex
    seed = f"{key}|{record.get('first_seen') or record.get('created_at') or ''}"
    return "legacy_" + hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]


def _mining_verdict_passed(record: dict) -> bool:
    """train_verdict 记录是否达标。

    ★ 不能只看 `"达标" in lesson`："仍未达标" 也包含"达标"两个字，
      9 条 mining 记录里有 6 条是未达标却会被判成 practice。
      达标模板是"…用 X 达标（指标=…）"，未达标模板必含"未达标"或"建模失败"。
      error_digest 为空也是达标（写侧 passed 时置空），两条都满足才算，防措辞漂移。
    """
    lesson = str(record.get("lesson") or "")
    text_ok = "达标" in lesson and "未达标" not in lesson and "建模失败" not in lesson
    return text_ok and not str(record.get("error_digest") or "")


def derive_event_fields(record: dict) -> dict:
    """返回补齐了 L1 事件字段的**副本**；原记录不改，也不写回文件。

    已有的字段一律保留（新记录自带的值优先），只补缺。
    映射（设计稿 §11.1）：
      analysis / chart_unrealizable → codegen / anti_pattern
      mining   / train_verdict      → planning / 达标 practice，否则 anti_pattern
                                      （outcome 留 None：没有 before/after，只算弱证据）
      script   / 任意 stage         → codegen / anti_pattern
      认不出                         → decision_point="unknown"，kind=None（不猜）
    """
    out = dict(record)
    intent = str(record.get("intent") or "")
    stage = str(record.get("stage") or "")

    if not out.get("event_id"):
        out["event_id"] = _legacy_event_id(record)

    if "decision_point" not in out or "kind" not in out:
        dp, kind = UNKNOWN_DECISION_POINT, None
        if intent == "script":
            dp, kind = "codegen", "anti_pattern"
        elif (intent, stage) in _LEGACY_STAGE_MAP:
            dp = _LEGACY_STAGE_MAP[(intent, stage)]
            if intent == "mining":
                kind = "practice" if _mining_verdict_passed(record) else "anti_pattern"
            else:
                kind = "anti_pattern"
        out.setdefault("decision_point", dp)
        out.setdefault("kind", kind)

    out.setdefault("scene", None)
    out.setdefault("action", None)
    out.setdefault("outcome", None)
    if "evidence" not in out:
        tid = str(record.get("thread_id") or "")
        out["evidence"] = {"source": f"legacy:{stage}" if stage else "legacy",
                           "thread_id": tid}
    return out


def _safe_seg(s: str, fallback: str) -> str:
    """把一段字符串洗成安全的路径片段。空/全非法字符时用 fallback。"""
    out = _SAFE_SEG.sub("", str(s or "").strip())
    # "." / ".." 洗完仍是合法字符但作为目录名是路径穿越
    return out if out and out not in (".", "..") else fallback


def lesson_file_for(lesson_dir: str | os.PathLike, record: dict) -> Path:
    """一条教训该落到哪个 `.jsonl`：`<lesson_dir>/<intent>/<schema_fp>.jsonl`。

    ★ 分桶键取自 record 自己的字段（`intent` / `schema_fingerprint`），
      不额外传参 —— 否则"写进去的桶"和"记录里写的元数据"会是两份口径，
      迟早漂移成"写到一处、读另一处，两边都不报错"（本项目栽过的形态）。

    缺字段时落到显式的兜底桶（`_unknown` / `_noschema`），**不落 lessons/ 根下**：
    落根下等于回到平铺形态，而读侧按 intent 目录过滤时会**静默漏掉**它们。
    """
    intent = _safe_seg(record.get("intent", ""), _UNKNOWN_INTENT)
    fp = _safe_seg(record.get("schema_fingerprint", ""), _NO_SCHEMA)
    return Path(lesson_dir) / intent / f"{fp}.jsonl"


def dedupe_key(record: dict) -> str:
    """一条教训的判重键。**确定性判据，不问 LLM。**

    为什么不问 LLM（同 skill_trials 模块头的理由）：判重是**写侧判据**，
    判错的后果是教训被静默吞掉（不报错、事后无从察觉），
    比多存一条重复严重得多。语义判重留给检索侧（向量 top-k 本身就是"类同的"）。

    ★★ 键必须**按 intent 分两支**（2026-09-13 复核时改的，初稿是单一键）：

        analysis        → (skill, chart_type, x_column, y_column, stage)
        mining / script → (skill, stage, 规范化 lesson 正文的哈希)

      原因：`chart_type` / `x_column` / `y_column` **只有 analysis 侧的记录有**。
      mining 的记录是 skill/lesson/thread_id/at + meta，script 是
      skill/lesson/thread_id/task + meta，三个图表字段全缺。
      用单一键的话，script 所有教训的键都会是
      ("script_codegen", None, None, None, <stage>) ——
      **同 stage 下每条新教训都被判成重复、正文丢掉**；
      ANN 同理（stage 恒 "train_verdict"）。那正好踩在上面那条理由上。

    ⚠ analysis 侧刻意**不**把 lesson 正文纳入键：那条正文是由
      chart_type/x_column/y_column/reason 拼出来的模板句，把它纳入等于
      让 reason 的措辞变化绕过判重（同一个坑换个措辞就又存一条）。
    """
    skill = str(record.get("skill") or "")
    stage = str(record.get("stage") or "")
    intent = str(record.get("intent") or "")

    # ★ 教训 wiki 过程事件（T03 加）：事件是**实例**，身份 = 哪一轮任务的哪条事件。
    #   analysis 的结构化键不看正文，评审事件又没有图表列 → 同 stage 全部撞成一条、正文丢掉；
    #   正文哈希不带 thread 又会让两次任务碰巧同数值的事件互吞。
    #   同一任务重复沉淀（节点重跑）仍判重；旧记录的 stage 不在集合里，键不变。
    evidence = record.get("evidence") or {}
    if stage == "optimize_round" and evidence.get("source") == "training_round":
        return f"round|{evidence.get('thread_id')}|{evidence.get('round')}"
    if stage == "trajectory_snapshot" and evidence.get("source") == "trajectory_snapshot":
        return f"snapshot|{evidence.get('thread_id') or record.get('thread_id') or ''}"
    if stage in WIKI_ONLY_STAGES:
        body = re.sub(r"\s+", " ", str(record.get("lesson") or "")).strip()
        digest = hashlib.md5(body.encode("utf-8")).hexdigest()[:16]
        return f"w|{stage}|{record.get('thread_id') or ''}|{digest}"

    if intent == "analysis":
        parts = (skill, str(record.get("chart_type") or ""),
                 str(record.get("x_column") or ""),
                 str(record.get("y_column") or ""), stage)
        return "a|" + "|".join(parts)

    # mining / script（以及任何未来的 intent）：没有结构化字段，退到正文哈希。
    # 规范化：折叠空白 + 去首尾，抵挡"只差一个换行/空格"的重复。
    body = re.sub(r"\s+", " ", str(record.get("lesson") or "")).strip()
    digest = hashlib.md5(body.encode("utf-8")).hexdigest()[:16]
    return f"o|{skill}|{stage}|{digest}"


def _parse_jsonl_line(line: str) -> list[dict]:
    """解析 JSONL 的一行。正常情况一行一个对象；粘连行（`}{`）也拆开。

    ★ 2026-09-17 真机：`mining/09260514d8dc.jsonl` 两段 JSON 粘在同一行
      （第一段写完没换行，第二段 `mode=a` 直接接上）。`json.loads` 报 Extra data，
      整行被跳过 → mining 桶读到 **0 条**，而日志还显示「沉淀教训 → 该文件」。
      那是静默的：写进去了、读不出来、不报错。

    拆法按花括号深度切，不靠正则：教训正文里本来就可能出现 `}{` 字面量。
    切出来仍 parse 失败的片段丢掉（单段坏了不影响同行其他段）。
    """
    s = (line or "").strip()
    if not s:
        return []
    try:
        rec = json.loads(s)
        return [rec] if isinstance(rec, dict) else []
    except json.JSONDecodeError:
        pass

    out: list[dict] = []
    buf: list[str] = []
    depth = 0
    in_str = False
    escape = False
    for ch in s:
        buf.append(ch)
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = "".join(buf).strip()
                buf = []
                try:
                    rec = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    return out


def iter_lesson_records(lesson_dir: str | os.PathLike,
                        intent: str | None = None) -> Iterator[dict]:
    """遍历教训记录。新的 `<intent>/<fp>.jsonl` 与旧的平铺 `*.json` 都读。

    ★ 兼容旧格式是硬要求：迁移脚本跑之前（或用户手上有老库时）
      读不到旧记录 = 教训池突然空了，而那是**静默的**。

    Args:
        intent: 只读某个子系统的桶（None = 全读）。目录分层的意义就在这 ——
                过滤在**路径层**完成，不必读进来再按字段筛。
    """
    d = Path(lesson_dir)
    if not d.exists():
        return

    # 新格式：<intent>/<schema_fp>.jsonl
    if intent:
        sub_dirs = [d / _safe_seg(intent, _UNKNOWN_INTENT)]
    else:
        sub_dirs = sorted(p for p in d.iterdir() if p.is_dir())
    for sub in sub_dirs:
        if not sub.is_dir():
            continue
        for f in sorted(sub.glob("*.jsonl")):
            try:
                with open(f, "r", encoding="utf-8") as fp:
                    for line in fp:
                        line = line.strip()
                        if not line:
                            continue
                        for rec in _parse_jsonl_line(line):
                            rec.setdefault("_source", str(f))
                            yield rec
            except OSError:
                continue

    # 旧格式：平铺 lessons/*.json（一条一个文件）
    for f in sorted(d.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(rec, dict):
            continue
        if intent and str(rec.get("intent") or "") != intent:
            continue
        rec.setdefault("_source", str(f))
        yield rec


def write_lesson(lesson_dir: str | os.PathLike, prefix: str, record: dict) -> Path:
    """把一条教训写进 `lessons/<intent>/<schema_fp>.jsonl`（追加一行）。返回该文件路径。

    命中判重 → 只把已有那行的 `count` +1、更新 `last_seen`，不追加新行。

    ★ `prefix` 参数保留但**已不参与落盘路径**（2026-09-13 改结构前它是文件名前缀）。
      没删签名是为了三处调用方不用同步改；日志里仍带上它，便于追溯来源。

    ★★ 关于"时间戳不是身份"（原 unique_lesson_path 的存在理由，铁律 7）：
      那个问题现在由**追加写**结构性地解决了 —— `mode="a"` 不可能覆盖已有内容，
      不再依赖时钟精度、也不需要探测占用让位。所以 `unique_lesson_path` 已删除，
      守它的三条断言改成守新形态（"连写 N 条 → N 行，冻住时钟也一样"）。

    ⚠ 读改写只发生在**判重命中**这一支，且用 `os.replace` 原子落盘：
      并发下最坏是某次 count 少加一次（count 只是权重信号），
      **教训正文永远只走追加、不可能被覆盖丢掉**。
      新增教训这一支是纯追加，没有读改写窗口。

    ★ 不吞异常：三处调用方各自都已经包了 try（教训落盘失败不该拖垮主流程），
      在这里再吞一层会让"一条都没写进去"变成静默的 —— 而那正是本函数要防的病。
    """
    path = lesson_file_for(lesson_dir, record)
    path.parent.mkdir(parents=True, exist_ok=True)

    key = dedupe_key(record)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ---- 判重：只在本文件内比（同 intent 同 schema_fp 才可能是同一个坑）----
    existing: list[dict] = []
    hit_idx = -1
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    existing.append(rec)
                    if hit_idx < 0 and rec.get("dedupe_key") == key:
                        hit_idx = len(existing) - 1
        except OSError:
            existing, hit_idx = [], -1

    if hit_idx >= 0:
        old = existing[hit_idx]
        if key.startswith(("round|", "snapshot|")):
            # 回放同一任务轮次或轨迹快照保留身份；即使措辞或指标被纠正，也只计一次。
            corrected = {**record, "created_at": old["created_at"], "event_id": old["event_id"],
                         "dedupe_key": key, "first_seen": old["first_seen"],
                         "last_seen": old["last_seen"], "count": 1}
            if corrected == old:
                return path
            old = existing[hit_idx] = corrected
        else:
            old["count"] = int(old.get("count", 1) or 1) + 1
        old["last_seen"] = now
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for rec in existing:
                rec.pop("_source", None)
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.replace(tmp, path)      # 原子替换：不会留下半截文件
        logger.debug(f"write_lesson: 判重命中（{prefix}），count={old['count']} "
                     f"→ {path.name}")
        return path

    # ★ T01：event_id 只在**追加新行**时生成；判重命中走上面那支，保留原 id
    #   （同一条教训的身份不随 count 增长而变，模式溯源靠它）。
    #   调用方自带 event_id 时尊重之（例如重放/迁移场景）。
    event_id = record.get("event_id") or (uuid.uuid5(uuid.NAMESPACE_URL, key).hex
                                         if key.startswith(("round|", "snapshot|")) else uuid.uuid4().hex)
    out = {**record, "event_id": str(event_id),
           "dedupe_key": key, "count": 1,
           "first_seen": now, "last_seen": now}
    out.pop("_source", None)
    # ★ 追加前确保文件以换行结尾。2026-09-17 真机：mining 那个 jsonl
    #   第一段写完没有 `\n`，第二段 `mode=a` 直接粘上去，读侧整行跳过。
    #   现在的 write 都带 `\n`，但磁盘上可能躺着历史脏文件，不能假设它干净。
    if path.exists() and path.stat().st_size > 0:
        with open(path, "rb") as rf:
            rf.seek(-1, os.SEEK_END)
            if rf.read(1) != b"\n":
                with open(path, "ab") as af:
                    af.write(b"\n")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False) + "\n")
    return path
