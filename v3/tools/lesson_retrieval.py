"""教训检索层 —— 三个子系统读 `memory/lessons/` 的**唯一**入口（9.13 计划第二步）。

【这一层为什么单独存在】
`memory_agent.get_lessons_for_stage` 原本自己做了三件事：遍历目录、判"是不是同一份表"、
排序拼字符串。第一步（2026-09-13）把遍历收进了 `lesson_meta.iter_lesson_records`，
但**判据仍散在读侧**，而 `skill_scope.collect_rule_evidence` 是另一份判据
（它按列名找证据、数的是另一个指纹）。两份判据各自都自洽，一起改就会漂移。

⇒ 本模块把「怎么算相关」全部收进来。上面两个函数都变成薄壳：
  · `memory_agent.get_lessons_for_stage` → 调 `retrieve_lessons`（再补 entries 摘要）
  · `skill_scope.collect_rule_evidence`   → 调本模块同名函数

【★ 签名就是将来向量检索的签名】
第三步接向量库时，只换 `search_lessons` 的内部实现（`lesson` 字段做 embedding，
其余字段做 metadata filter），**上层 8 处调用方与两个薄壳一行不动**。
所以这里的参数刻意按"检索"的语义命名（stage / profile / intent / user_intent），
不暴露任何"目录""文件""行号"之类的实现细节 —— 那些一换实现就没有了。

【三级降级（现在是规则，将来换向量）】
    ① exact          schema_fingerprint 相同           = 同一份表，最相关
    ② similar_table  table_shape.columns 交集比例达标   = 换了份结构相似的表
    ③ similar_intent user_intent 相近（规则二元组 + 向量提级）= 同类分析诉求
    ④ other          都不沾                             = 仍然给，但排最后并标注来源
    ⑤ unknown        调用方一个线索都没给               = 无从分级，**不标注**

★ ④ 与 ⑤ 必须分开（否则会把"不知道"说成"来自其他数据集"）：
  调用方没传 profile/user_intent 时，我们**没有依据**断定这条教训来自别份数据。
  给它扣上"来自其他数据集"的标注是在向 LLM 陈述一件未经证实的事，
  且会让所有教训都带上不可信标记 = 等于全都不可信。
  （同类判据错误 2026-09-12 记过一次：兜底分支不能对"合法未知"和"非法输入"
  同样反应。这次是"未知"与"已知不同表"不能同样反应。）

★★ 五级**都返回**，只改顺序与标注，不做过滤。
  "别份数据上的教训"不等于错的教训 —— 形态性规则（`skill_scope` 判 morphological
  的那类）本来就是跨数据成立的，过滤掉等于把真证据扔了。
  这与"证据不足 ≠ 有问题"是同一条原则的反面：让 LLM 拿到标注自己取舍，
  而不是读侧替它拍板。

【为什么③先用规则实现，而不是空着等向量库】
留空的字段本项目已经栽过 6 次（`active` / `_raw_model` / `layout_type=tabs` / ...）：
"写了没人读"和"读了永远是空"的表现都是**静默的**。所以③先用字符二元组交集做，
准确度不高但**这条路是通的**；接向量时不会留下一条没人走过的分支。

【★ 向量接入（第三步，2026-09-14）：只增强③，且只能提级】
`_vector_intent_scores` → `lesson_vectorstore.promote_by_intent`：
  · **只作用于③**。①② 是确定性判据（schema 指纹相等 / 列名集合交集），
    换成相似度等于把"是不是同一份表"这个**事实**变成概率 —— 那是降级不是升级。
  · **只提级不降级**：规则判 ④ other 的，语义上确实相近才抬到 ③；
    规则已判 ③ 的，向量说分低也不动。开启一个可选增强不该让任何一条教训
    比原先更难被读到，否则"配了 embedding 之后效果变差"没人会往这里查。
  · 未启用 / 没配 key / 模型名错 / 端点不通 / 依赖缺失 → 返回 `{}`，
    规则结果**原样生效**，与启用前逐字节一致。降级只喊一次，不静默。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable

from loguru import logger
from ..infra.i18n import t

from .lesson_meta import WIKI_ONLY_STAGES, iter_lesson_records, schema_fingerprint

# ---- 相似度门槛（规则版；换向量后这两个常量会一起消失）----
# ② 相似表：列名集合的 Jaccard 交集比例。
#   0.5 = "一半以上的列是同一批"。定高了退化成只有精确匹配，
#   定低了会把"随便两张表都有个 id 列"也算相似 —— 那就等于没分级。
_SIMILAR_TABLE_MIN_JACCARD = 0.5
# ② 附加下限：至少共有这么多列。防"两张各 2 列的表共 1 列"就算 0.5 达标。
_SIMILAR_TABLE_MIN_SHARED = 2
# ③ 相似意图：用户原话的字符二元组 Jaccard。中文没有空格，按二元组切比按词切稳。
_SIMILAR_INTENT_MIN_JACCARD = 0.3

# 各级的来源标注。★ 精确命中**不加标注** —— 全都加等于全都不可信。
# ⚠ 非精确的三级都含"其他数据集"字样：下游 prompt 与断言靠它识别"这不是本表的经验"。
_TIER_NOTE = {
    "exact": "",
    "similar_table": t("wiki.classic.similar_table"),
    "similar_intent": t("wiki.classic.similar_intent"),
    "other": t("wiki.classic.other"),
    # ★ unknown 刻意**空标注**：调用方没给任何线索，我们并不知道这条是不是本表的。
    #   扣上"来自其他数据集"等于陈述未经证实的事，且会让全部教训都带不可信标记。
    "unknown": "",
}
# 排序时的级别权重（小的在前）。写成显式表而不是靠 dict 插入序，
# 免得将来加一级时顺序悄悄变了。
# unknown 与 other 同权：都排在有依据的三级之后，彼此之间无从比较，
# 靠 sort 的稳定性维持"新的在前"。
_TIER_RANK = {"exact": 0, "similar_table": 1, "similar_intent": 2,
              "other": 3, "unknown": 3}


def strip_version_suffix(stage: str) -> str:
    """剥掉 skill 名末尾的 _vN，得到根名（viz_category_v2 → viz_category）。

    ★ 为什么必须在**检索层**做（2026-08-18 修，9.13 第六节第 3 条要求搬到这里）：
      skill 升级产出的是**变体名**（`_next_version_name`：viz_category → viz_category_v2；
      ANN 侧同理 ann_classification_v7），但教训落盘时 `record["skill"]` 记的是
      **根 skill 名**（mining_memory 显式 re.sub 剥过，理由写在那里："教训始终挂根 skill"）。
      于是升级之后再查教训，拿变体名去精确匹配根名 → 一条都对不上 → 教训断代：
      恰恰是"升级过一次的 skill"最需要历史教训，却成了唯一查不到的。
      这个失效是**静默的**（只表现为"教训池突然空了"，无任何报错）。

    ⇒ 留在检索层而不是薄壳里，是为了让**将来的向量实现也必然经过它**。
      放在薄壳里，向量那条路会绕过去，而绕过去的表现同样是静默的。

    与 skill_gen_agent._next_version_name 用同一判据 `^(.*?)_v(\\d+)$` ——
    那边靠它生成、这边靠它还原，两处必须同源，否则命名与检索会各走各的。
    """
    m = re.match(r"^(.*?)_v(\d+)$", stage or "")
    return m.group(1) if m else (stage or "")


def _lessons_dir() -> Path:
    """教训目录。**在函数里 import**，且每次调用重新取属性。

    ★ 两个都不是洁癖：
      · 模块级 import 会与 `memory_agent` 形成循环（那边模块级 import 本模块拿
        `strip_version_suffix`）。
      · 每次重新取属性，是为了让测试里 `memory_agent.LESSONS_DIR = tmp` 这种
        打桩**真的生效**。缓存住就变成"打了桩但读的还是生产目录"，
        而那种假绿是本项目最常见的失效形态。
    """
    from ..agents.memory_agent import LESSONS_DIR
    return LESSONS_DIR


def _char_bigrams(s: str) -> set[str]:
    """字符二元组集合。中文没有空格，按二元组切比按空格切词稳得多。"""
    t = re.sub(r"\s+", "", str(s or ""))
    if len(t) < 2:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _profile_columns(profile: dict | None) -> set[str]:
    if not profile:
        return set()
    return {str(c.get("name", "")) for c in (profile.get("columns") or [])
            if c.get("name")}


def _record_columns(record: dict) -> set[str]:
    """记录里存的表列名。老记录没有 table_shape → 空集 → 只能落到 other 级。

    ⚠ `table_shape.columns` 可能被截断（宽表只记前 40 列，见 lesson_meta）。
      截断的表算相似度会偏低 —— 宁可少判一级（往 other 掉），
      也不要为了"看起来更准"去猜没记下来的列名。
    """
    shape = record.get("table_shape") or {}
    cols = shape.get("columns") or []
    return {str(c) for c in cols if c}


def _classify_tier(record: dict, *, want_fp: str, want_cols: set[str],
                   want_intent_grams: set[str]) -> tuple[str, float, str]:
    """一条记录属于哪一级。返回 (tier, score, 标注用的补充信息)。

    score 只用于**同级内**排序，不同级之间靠 `_TIER_RANK`，
    不把它们混成一个总分 —— 混成总分就会出现"相似度很高的异表教训压过本表教训"，
    而那正是这次改动要治的串味。
    """
    rec_fp = str(record.get("schema_fingerprint") or "")
    if want_fp and rec_fp and rec_fp == want_fp:
        return "exact", 1.0, ""

    if want_cols:
        rec_cols = _record_columns(record)
        shared = want_cols & rec_cols
        ratio = _jaccard(want_cols, rec_cols)
        if (len(shared) >= _SIMILAR_TABLE_MIN_SHARED
                and ratio >= _SIMILAR_TABLE_MIN_JACCARD):
            preview = "/".join(sorted(shared)[:3])
            return "similar_table", ratio, preview

    if want_intent_grams:
        sim = _jaccard(want_intent_grams, _char_bigrams(record.get("user_intent")))
        if sim >= _SIMILAR_INTENT_MIN_JACCARD:
            return "similar_intent", sim, ""

    return "other", 0.0, ""


def _vector_uid(record: dict) -> str:
    """一条记录在向量库里的 id。**转发**给 lesson_vectorstore，不在这里复算。

    ★ 两处各算一份 id 的后果是"写进去的 id 与查出来的 id 对不上" ——
      表现为向量检索恒查不到，而那是静默的（与"库是空的"长得一样）。
    """
    from .lesson_vectorstore import record_uid
    return record_uid(record)


def _vector_intent_scores(records: list[dict], user_intent: str, *,
                          lesson_dir, intent: str | None) -> dict[str, float]:
    """第③级的向量分数。不可用/未启用/出错一律返回 `{}`。

    ★ 在函数里 import：向量那套依赖（chromadb / langchain_openai）比较重，
      而 `EMBEDDING_ENABLED=false` 时根本不该为它付 import 成本。
    ★ 这里**不判阈值**（阈值在 lesson_vectorstore 里，达不到的不会返回）——
      两处都判就是两份判据，迟早一处改了另一处没改。
    """
    if not user_intent or not records:
        return {}
    try:
        from .lesson_vectorstore import promote_by_intent
        return promote_by_intent(records, user_intent,
                                 lesson_dir=lesson_dir, intent=intent)
    except Exception as e:                          # noqa: BLE001
        # ★ 连 import 都失败（依赖缺失）也不能拖垮检索 —— 规则路径必须还能走。
        #   但要留下一行：静默 except 会让"向量从来没生效过"永远发现不了。
        logger.warning(f"教训向量检索不可用，退回规则检索：{type(e).__name__}: {e}")
        return {}


def search_lessons(stage: str, *, limit: int = 10,
                   profile: dict | None = None,
                   intent: str | None = None,
                   user_intent: str = "",
                   lesson_dir: str | os.PathLike | None = None,
                   optimize_scene: dict | None = None) -> list[dict]:
    """★ 检索层的核心。返回带分级信息的命中列表（**不拼字符串**）。

    Returns:
        [{"record": 原始记录, "tier": exact|similar_table|similar_intent|other,
          "score": 同级内排序用, "note": 标注文案（精确级为空串）}, ...]

    ★★ 这个签名就是将来向量检索的签名：`lesson` 做 embedding、
      `intent`/`schema_fingerprint` 做 metadata filter、`profile`/`user_intent` 做 query。
      换实现时本函数体整体替换，`retrieve_lessons` 与两个薄壳都不用改。

    Args:
        stage: skill 名。传变体名（viz_category_v2）会被剥成根名，见 strip_version_suffix。
        profile: 当前任务的 data_profile。**不传就退化成"只有 other 级"**
                 （维持渐进迁移期老调用方的行为，不排序不标注）。
        intent: analysis | mining | script。传了就只读该子系统的桶（路径层过滤）。
        user_intent: 用户原话，③级的输入。拿不到就留空 —— **不要拿 LLM 转写的
                     摘要顶替**，那样比的是模型的话不是用户的话。
    """
    d = Path(lesson_dir) if lesson_dir is not None else _lessons_dir()
    stage = strip_version_suffix(stage)

    want_fp = schema_fingerprint(profile) if profile else ""
    want_cols = _profile_columns(profile) if profile else set()
    want_grams = _char_bigrams(user_intent) if user_intent else set()

    # ---- 先按 skill 收敛候选集（确定性，与向量无关）----
    # ★ 倒序遍历 = 新的在前。下面的 sort 是**稳定**的，所以同级同分内仍保持"新的在前"。
    #   不倒序就是悄悄把优先级翻成"老的在前"（而这不会有任何报错）。
    candidates: list[dict] = []
    for record in reversed(list(iter_lesson_records(d, intent=intent))):
        lesson_text = record.get("lesson")
        if not lesson_text:
            continue
        # ★ 教训 wiki 的过程事件（WIKI_ONLY_STAGES）不进 classic 检索，见 lesson_meta 注释
        if optimize_scene is not None:
            from ..lesson_wiki.round_evidence import valid_event
            scene = record.get("scene") or {}
            if (record.get("stage") != "optimize_round" or record.get("skill") != stage
                    or any(scene.get(k) != v for k, v in optimize_scene.items())
                    or not valid_event(record)):
                continue
        elif record.get("stage") in WIKI_ONLY_STAGES:
            continue
        # 匹配键仍是 skill（第二个分支是既有的子串兜底，不要动：
        # 有些教训正文里点了 skill 名但 skill 字段是别的变体）
        if not (record.get("skill") == stage or stage in lesson_text):
            continue
        candidates.append(record)

    # ---- 第③级的语义增强（9.13 第三步）----
    # ★ 只在这一处接向量：①② 是确定性判据（指纹相等 / 列名交集），
    #   换成相似度会把"是不是同一份表"这个**事实**变成概率，那是降级不是升级。
    # ★★ 拿到的分数只用来**提级**（other → similar_intent），不用来降级 ——
    #   见 lesson_vectorstore 模块 docstring。不可用时返回空 dict，
    #   规则结果原样生效（与未启用逐字节一致）。
    vec_scores = _vector_intent_scores(candidates, user_intent,
                                       lesson_dir=d, intent=intent)

    hits: list[dict] = []
    for record in candidates:
        if not want_fp and not want_cols and not want_grams:
            # 调用方什么线索都没给 → 无从分级。
            # ★ 归 unknown 而不是 other：other 会带上"来自其他数据集"的标注，
            #   而我们并不知道这条是不是本表的 —— 那是把"不知道"说成"已知不同"。
            #   也正是渐进迁移期老调用方（一行没改的那些）走的分支，
            #   它们的行为必须与改动前**逐字节一致**（不排序、不标注）。
            tier, score, extra = "unknown", 0.0, ""
        else:
            tier, score, extra = _classify_tier(
                record, want_fp=want_fp, want_cols=want_cols,
                want_intent_grams=want_grams)
            # ★ 向量只提级：规则判 other 的，若语义上确实相近就抬到 similar_intent。
            #   规则已判 ③ 的不动（向量说分低也不降），已判 ①② 的更不动
            #   —— 那两级是确定性事实，不接受概率覆盖。
            if tier == "other" and vec_scores:
                vs = vec_scores.get(_vector_uid(record))
                if vs is not None:
                    tier, score, extra = "similar_intent", vs, ""

        note = _TIER_NOTE[tier]
        if note and "{shared}" in note:
            note = note.format(shared=extra or t("wiki.classic.some"))
        # count = 同一个坑踩过几次（write_lesson 判重时累加），同级内当权重
        hits.append({"record": record, "tier": tier, "score": score,
                     "note": note,
                     "count": int(record.get("count", 1) or 1)})

    # 级别优先，同级内 score 降序，再 count 降序（踩得多的坑更该先看到）
    hits.sort(key=lambda h: (_TIER_RANK[h["tier"]], -h["score"], -h["count"]))

    if hits:
        # ★ 记 INFO 而不是 DEBUG：日志级别是 INFO，记 DEBUG 等于真机跑完
        #   也无法证明分级到底有没有生效（本项目留过这种证据缺口）。
        dist = {}
        for h in hits[:limit]:
            dist[h["tier"]] = dist.get(h["tier"], 0) + 1
        logger.info(f"lesson_retrieval: {stage} 命中 {len(hits)} 条，"
                    f"取前 {min(limit, len(hits))} 条，分级={dist}")
    return hits[:limit]


def retrieve_lessons(stage: str, limit: int = 10, *,
                     profile: dict | None = None,
                     intent: str | None = None,
                     user_intent: str = "",
                     lesson_dir: str | os.PathLike | None = None,
                     protected_out: dict | None = None,
                     bodies_out: dict | None = None) -> list[str]:
    """检索教训并拼成可直接注入 prompt 的字符串列表（带来源标注）。

    `memory_agent.get_lessons_for_stage` 的 `lessons/` 那一半就是本函数。
    """
    out: list[str] = []
    for hit in search_lessons(stage, limit=limit, profile=profile, intent=intent,
                              user_intent=user_intent, lesson_dir=lesson_dir):
        text = str(hit["record"].get("lesson") or "")
        if hit["note"]:
            text = f"{text}{hit['note']}"
        if text not in out:          # 去重（不同表可能沉淀出同一句话）
            if bodies_out is not None:
                # 保留原先按完整文本去重/排序；输出方只转换正文，说明稍后拼回。
                bodies_out[len(out)] = (str(hit["record"].get("lesson") or ""), hit["note"])
            if protected_out is not None:
                rec = hit["record"]
                protected_out[len(out)] = [*(rec.get("table_shape") or {}).get("columns", []),
                                            rec.get("x_column", ""), rec.get("y_column", "")]
            out.append(text)
        if len(out) >= limit:
            break
    return out


def collect_rule_evidence(rule_key: str, *,
                          lesson_dir: str | os.PathLike | None = None) -> dict:
    """收集某条排除规则在哪些 fingerprint 上出现过（`skill_scope` 的判据输入）。

    ★★ 为什么搬进检索层（9.13 第六节第 5 条 + 第二步）：
      它原本是**唯一绕过读侧统一入口**的地方 —— 自己 glob 目录、自己吃扁平字段。
      第一步把 glob 换成了 `iter_lesson_records`，但"怎么算相关"仍是第二份判据。
      收进来之后，读侧只有本模块一处知道教训长什么样、存在哪。

    ⚠ 但它的**查询维度与 retrieve_lessons 不同**，刻意不合并成一个函数：
      · `retrieve_lessons` 问的是"这个 skill 有哪些历史教训"（按 skill + 表相似度）
      · 本函数问的是"这条列级规则在几份**互不相同的数据**上都成立"（按列名 + 指纹去重）
      合成一个会让两种语义互相将就，而将就的那一方会静默地变松或变严。

    ★ 数的是 `file_fingerprint`（含行列数的老指纹），**不是 schema_fingerprint**：
      同一份表多了几行算另一份读数在这里是**对的**。
      换成 schema 指纹会把"同表多几行"也算成一份新证据 = 给形态性判定放水，
      而放水的代价是把某个用户的业务语境固化成全体用户的规则。

    Args:
        rule_key: "<skill>/<column>" 或裸列名。
        lesson_dir: 目录，None = 取 memory_agent.LESSONS_DIR。
                    ★ 留这个参数是为了让 `skill_scope` 继续用它自己的
                      `_lessons_dir()`（既有打桩点），别把两处目录来源拆成两份。

    Returns:
        {"fingerprints": [...], "occurrences": n, "sources": [文件路径...]}
    """
    out: dict[str, Any] = {"fingerprints": [], "occurrences": 0, "sources": []}
    d = Path(lesson_dir) if lesson_dir is not None else _lessons_dir()
    if not d.exists():
        return out

    key = (rule_key or "").strip().lower()
    if not key:
        return out
    # "viz_boxplot/客户身份证号" → 两段都要能对上；裸列名则只比列
    skill_part, _, col_part = key.partition("/")
    if not col_part:
        skill_part, col_part = "", skill_part

    for rec in iter_lesson_records(d):
        cols = {str(rec.get("x_column") or "").lower(),
                str(rec.get("y_column") or "").lower()}
        if col_part not in cols:
            continue
        if skill_part and skill_part != str(rec.get("skill") or "").lower():
            continue
        # ⚠ count 必须计入：改判重之后"重复的教训"不再是多条记录，
        #   只按行数数会让"同表反复 5 次仍是场景性"那条断言失去输入。
        out["occurrences"] += int(rec.get("count", 1) or 1)
        out["sources"].append(str(rec.get("_source") or ""))
        fp = str(rec.get("file_fingerprint") or "")
        if fp and fp not in out["fingerprints"]:
            out["fingerprints"].append(fp)
    return out
