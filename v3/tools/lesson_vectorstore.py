"""教训向量索引 —— 检索层第③级「相似意图」的实现（9.13 计划第三步，2026-09-14）。

【这一层只负责一件事：把"诉求是否相近"判得准一点】
检索层五级里，只有第③级是**模糊判断**：
    ① exact          schema 指纹相等        —— 确定性，向量帮不上忙
    ② similar_table  列名集合交集           —— 确定性，向量帮不上忙
    ③ similar_intent 用户诉求相近           —— ★ 唯一需要语义的一级
    ④/⑤ other / unknown                    —— 兜底，无判据可言
所以本模块**不是"把教训搬进向量库"**，而是专门替换③的字符二元组实现。
⚠ 别把①②也改成向量：拿相似度去判"是不是同一份表"会把确定性判据变成概率判据，
  而那两级的语义恰恰要求确定（"同一份表"是事实，不是相似度）。

【★ embed 的是 user_intent，不是 lesson 正文 —— 与 9.13 原计划不同】
计划原文写的是"`lesson` 字段做 embedding"。**实测否掉了**（2026-09-14，千问 flash）：

    query 是用户原话，被检索侧若是「原话 + 教训正文」拼接：
        同一对诉求（"各部门销售额" vs "每个部门的营收对比"）  0.735 → 0.314
        跨类噪声（分析 vs 训练模型 / 拆表）                    0.18 ~ 0.42
    信号掉进噪声区间，门槛无处可放。

原因不是模型不行，是**比错了东西**：③问的是"用户诉求是否相近"，
query 是用户的话，那被比的一侧就该也是用户的话。拿原话去比教训正文
（"不要用 x_column='员工编号'"这种句子）是跨语域比较，相似度被正文稀释。
⇒ 文档 = `record["user_intent"]`，教训正文只作为 metadata 带着走。
  没有 user_intent 的记录**不进索引**（进了也没有可比的东西），
  它们照旧走规则路径落到 ④ —— 与启用前逐字节一致。

【★★ 向量只能"提级"，不能"降级"】
`promote_by_intent` 返回的分数只用来把规则判成 ④ other 的记录**升到** ③；
规则已经判成 ③ 的，向量说分低也不动它。
理由：开启一个可选增强不该让任何一条教训比原先更难被读到 ——
否则"配了 embedding 之后效果变差"这种事没人会往这里查。
代价是规则版二元组的误判（中文二元组 ≥0.3 偏松）留着；那是③本身的精度问题，
不该由"是否启用向量"顺带改变，要改就单独改规则阈值。

【JSONL 仍是唯一事实源】
本模块**不写 JSONL、不参与写侧**。索引是**读侧派生物**：
  · 向量库删了/坏了 → `--reindex` 从 JSONL 重灌，零损失
  · 反过来不成立 —— 所以任何"只进了向量库没进 JSONL"的路径都是 bug
索引条目的 id 取自写侧的判重身份（intent + schema 指纹 + dedupe_key），
所以"同一条教训 count 加一"不会产生第二个向量。

【失败一律降级，且只喊一次】
任何一步失败（没配 key / 模型名错 / 端点不通 / Chroma 起不来）→
`logger.error` 说清原因 + 本进程内永久降级回规则检索。
★ 不静默：本项目已吃过 7 次"读了永远是空"的静默失效，
  向量检索恰恰是最容易得这个病的地方（查不到东西和没启用长得一模一样）。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from loguru import logger

from ..config import embedding_config
from .lesson_meta import dedupe_key as _dedupe_key

# Chroma 集合名。★ 有格式约束（3-512 字符、首尾须字母数字），
# 实测传 "x" 会被 chromadb 1.4 直接拒（InvalidArgumentError）—— 别改短。
_COLLECTION = "lesson_intents"

# 向量库落盘目录名（挂在 lessons/ 的**同级**，不在里面）。
# ★ 不放进 lessons/ 内部：那里被 iter_lesson_records 全目录遍历，
#   多一个装二进制的子目录会让"遍历教训"和"遍历索引"共用一棵树，
#   迟早出现"把索引文件当教训读"的事故。
_VEC_DIRNAME = "lessons_vec"

# 进程级降级闩。一旦置位就不再尝试（也不再刷日志）。
_disabled_reason: str | None = None
_lock = threading.RLock()
_client_cache: dict[str, Any] = {}
_embeddings_cache: list[Any] = []
# 已确认在库里的 id（进程内缓存，避免每次检索都 get 全量）
_known_ids: dict[str, set[str]] = {}

# ---- 查询向量缓存（2026-09-16 加）----
# ★ 为什么需要它：一轮任务里 `skill_select._consult_lessons` 要查 5 个 skill，
#   每个 skill 调一次 `search_lessons`，而**用户原话是同一句** ——
#   实测（`_diag_embed_cost`）每轮 embed_query 5 次、其中 4 次是重复的同一句话。
#   教训侧的入库成本早就是增量的（进程重启后也是 0 条），查询侧这 5→1 才是真浪费。
# ⚠ 只缓存**查询**向量，不缓存文档向量：文档侧本来就靠"库里有没有这个 id"去重，
#   再加一层缓存是两份判据。
# ⚠ 按文本内容做 key，不按 skill/轮次：同一句话不论谁来问都是同一个向量，
#   而按轮次做 key 就要求调用方传"轮次"这个它不该知道的东西。
_query_vec_cache: dict[str, list[float]] = {}
# 上限：防长时间运行的进程里无限堆积（每条 1024 float ≈ 8KB，256 条约 2MB）。
_QUERY_CACHE_MAX = 256


# ============================================================
# 身份：与写侧判重同源
# ============================================================

def record_uid(record: dict) -> str:
    """一条教训在向量库里的 id。

    ★ 取自**写侧的判重身份**（intent + schema 指纹 + dedupe_key），不是行号、
      不是文件名、不是时间戳：
      · 行号/文件名会因为判重命中时的整文件重写而变（write_lesson 的读改写那一支）
      · 时间戳不是身份（铁律 7，本项目为此栽过一次静默覆盖）
      同源的好处是"同一个坑又踩一次"只让 count 加一，**不产生第二个向量**。

    老记录可能没有 `dedupe_key` 字段（迁移前的平铺格式）→ 现算一个，
    与 write_lesson 用的是同一个函数，不会算出第二种口径。
    """
    key = record.get("dedupe_key") or _dedupe_key(record)
    raw = "|".join([
        str(record.get("intent") or ""),
        str(record.get("schema_fingerprint") or ""),
        str(key),
    ])
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _doc_text(record: dict) -> str:
    """进索引的文本 = **用户原话**。见模块 docstring 的实测理由。

    返回空串表示"这条不该进索引"（没有原话就没有可比的东西）。
    """
    return str(record.get("user_intent") or "").strip()


# ============================================================
# 可用性：探测一次，失败说清原因
# ============================================================

def disabled_reason() -> str | None:
    """本进程当前是否已降级，以及为什么。None = 仍在用向量。"""
    return _disabled_reason


def _degrade(reason: str, *, level: str = "error") -> None:
    """置降级闩。★ 只喊一次 —— 每次检索都刷同一条 error 会把真问题埋掉。"""
    global _disabled_reason
    with _lock:
        if _disabled_reason is not None:
            return
        _disabled_reason = reason
        getattr(logger, level)(f"教训向量检索已降级为规则检索：{reason}")


def _get_embeddings():
    """拿 embedding 客户端（懒建 + 探测一次）。失败返回 None 并置降级闩。"""
    if _disabled_reason is not None:
        return None
    with _lock:
        if _embeddings_cache:
            return _embeddings_cache[0]

        if not embedding_config.enabled:
            # ★ 用户主动关闭 ≠ 出错：用 info 级，且措辞要能与"配错了"区分开。
            #   两者在日志里长一样的话，"我明明开了却没生效"就无从排查。
            _degrade("EMBEDDING_ENABLED=false（用户主动关闭，非故障）", level="info")
            return None
        model = embedding_config.model_name
        if not model:
            _degrade("EMBEDDING_MODEL_NAME 未配置", level="warning")
            return None
        if not embedding_config.api_key or not embedding_config.base_url:
            _degrade("EMBEDDING_API_KEY / BASE_URL 均未配置，且 VISION_* 也为空",
                     level="warning")
            return None

        try:
            from langchain_openai import OpenAIEmbeddings
            emb = OpenAIEmbeddings(
                model=model,
                base_url=embedding_config.base_url,
                api_key=embedding_config.api_key,
                # ★ 必须关掉：这个开关会让 langchain 用 tiktoken 先给文本分词
                #   （按 OpenAI 的词表）。非 OpenAI 模型名在 tiktoken 里查不到，
                #   会去联网下词表或直接抛错 —— 而那个报错长得像"端点不通"，
                #   会把排查方向带到网络上去。
                check_embedding_ctx_length=False,
            )
            # ---- 探测：拿一小段文本真的调一次 ----
            # ★ 不能只检查"配了没有"就当可用。模型名写错的表现是**检索永远查不到**，
            #   与"库是空的"一模一样；花一次调用把它变成一条明确的 error 是值当的。
            vec = emb.embed_query("教训检索可用性探测")
            if not vec:
                _degrade(f"embedding 探测返回空向量（model={model}）")
                return None
            logger.info(f"教训向量检索已启用：model={model}, dim={len(vec)}")
        except Exception as e:                      # noqa: BLE001
            _degrade(f"embedding 探测失败（model={model}）：{type(e).__name__}: {e}")
            return None

        _embeddings_cache.append(emb)
        return emb


def probe() -> tuple[bool, str]:
    """显式探测（供 main.py 启动时与 CLI 用）。返回 (是否可用, 说明)。

    ⚠ 与 `_get_embeddings` 共用同一条路径、同一个降级闩 —— 不是第二份判据。
      写成两份"看起来更独立"的检查，就会出现"启动说可用、检索时不可用"。
    """
    if _get_embeddings() is None:
        return False, _disabled_reason or "未知原因"
    return True, f"model={embedding_config.model_name}"


# ============================================================
# Chroma 客户端：WAL + busy_timeout
# ============================================================

def _vec_dir(lesson_dir: str | os.PathLike) -> Path:
    """向量库目录：`<lesson_dir 同级>/<lesson_dir 名>_vec/`。

    生产：`memory/lessons` → `memory/lessons_vec`（与此前一致，不迁移）。

    ★★ 2026-09-16 修：原实现是 `父目录/lessons_vec`，**只看父目录、丢掉了
      lesson_dir 自己的名字**。后果是两个不同的教训目录只要父目录相同，
      就**共用同一个向量库**：
        %TEMP%/x_abc/  → %TEMP%/lessons_vec
        %TEMP%/y_def/  → %TEMP%/lessons_vec   ← 同一个！
      表现极隐蔽：新建一个空的临时教训目录，`count` 却是 33 ——
      别的测试灌进去的向量被当成自己的，而**检索结果照样"看起来对"**
      （id 对不上的会被 `wanted` 过滤掉，只是白查一遍）。
      发现它是因为 `_diag_embed_cost` 报"0 条入库"：那批教训早被前几次
      跑同一个 `%TEMP%/lessons_vec` 时灌过了。
    ⇒ 带上目录名，让不同教训目录各自独立。
    """
    p = Path(lesson_dir)
    return p.parent / f"{p.name}_vec"


def _prepare_sqlite(vec_dir: Path) -> None:
    """开 WAL + busy_timeout。**必须在 Chroma 打开它之前做。**

    ★ 换成 Chroma **不等于**并发问题自动解决：Chroma 本地模式底下也是 SQLite
      （`chroma.sqlite3`），默认 journal_mode=delete —— 实测确认。
      delete 模式下写会独占整个库，同时来的读直接 `database is locked`。
    ★ WAL 是**库级持久属性**，设一次就写进文件头，Chroma 后续打开会沿用
      （实测：预置 WAL → Chroma 建集合读写 → 再查仍是 wal）。
      所以这里"抢在前面设"是有效的，不是碰运气。
    ⚠ busy_timeout 相反，它是**连接级**的，设在这个临时连接上对 Chroma 自己的
      连接无效。所以并发靠的是 WAL（读不阻塞写）+ 上层 `_lock` 串行化本进程的写，
      不是靠这行 timeout —— 别以为设了 timeout 就万事大吉。
    """
    vec_dir.mkdir(parents=True, exist_ok=True)
    db = vec_dir / "chroma.sqlite3"
    try:
        con = sqlite3.connect(str(db))
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA busy_timeout=10000")
        finally:
            con.close()
    except sqlite3.Error as e:
        # 不致命：拿不到 WAL 只是并发差一点，不该因此关掉整个向量检索
        logger.warning(f"教训向量库 WAL 预置失败（并发下可能锁库）：{e}")


def _get_store(lesson_dir: str | os.PathLike):
    """拿 Chroma 向量库句柄（按目录缓存）。失败返回 None 并置降级闩。"""
    if _disabled_reason is not None:
        return None
    emb = _get_embeddings()
    if emb is None:
        return None

    vec_dir = _vec_dir(lesson_dir)
    key = str(vec_dir.resolve()) if vec_dir.exists() else str(vec_dir)
    with _lock:
        if key in _client_cache:
            return _client_cache[key]
        try:
            _prepare_sqlite(vec_dir)
            from langchain_chroma import Chroma
            store = Chroma(
                collection_name=_COLLECTION,
                embedding_function=emb,
                persist_directory=str(vec_dir),
                # 余弦：与 min_score 那条实测门槛同一把尺子。
                # 默认是 l2，换尺子会让阈值失去意义（而且不会报错）。
                collection_metadata={"hnsw:space": "cosine"},
            )
        except Exception as e:                      # noqa: BLE001
            _degrade(f"Chroma 打开失败（{vec_dir}）：{type(e).__name__}: {e}")
            return None
        _client_cache[key] = store
        _known_ids.setdefault(key, set())
        return store


def _cache_key(lesson_dir: str | os.PathLike) -> str:
    vec_dir = _vec_dir(lesson_dir)
    return str(vec_dir.resolve()) if vec_dir.exists() else str(vec_dir)


# ============================================================
# 增量灌库 + 检索
# ============================================================

def _ensure_indexed(store, lesson_dir, records: list[dict]) -> None:
    """把还没进库的记录补进去（一次 embed 调用批量做完）。

    ★ 为什么是"检索时增量"而不是"写侧同步入库"：
      写侧一行不改是第三步的硬约束（JSONL 是唯一事实源，向量是读侧派生物）。
      若把入库塞进写侧，教训落盘就会依赖一个可能挂掉的网络调用 ——
      而写侧失败的后果是**教训永久丢失**，比检索差一点严重得多。
    ⚠ 代价是首次检索某个 skill 时会多一次 embedding 调用。可接受：
      新教训是稀疏事件，命中缓存后后续检索零额外开销。
    """
    from langchain_core.documents import Document

    key = _cache_key(lesson_dir)
    known = _known_ids.setdefault(key, set())

    pending: dict[str, dict] = {}
    for rec in records:
        text = _doc_text(rec)
        if not text:
            continue                      # 没有用户原话 → 不进索引（见模块 docstring）
        uid = record_uid(rec)
        if uid in known or uid in pending:
            continue
        pending[uid] = rec
    if not pending:
        return

    with _lock:
        try:
            # 先问库里已经有哪些（进程刚起来时缓存是空的，但库可能早就灌过）
            existing = set(store.get(ids=list(pending.keys()), include=[])["ids"])
        except Exception as e:                      # noqa: BLE001
            _degrade(f"向量库读取失败：{type(e).__name__}: {e}")
            return
        known |= existing
        todo = {k: v for k, v in pending.items() if k not in existing}
        if not todo:
            return

        docs = []
        for uid, rec in todo.items():
            docs.append(Document(
                id=uid,
                page_content=_doc_text(rec),
                metadata={
                    # metadata 只放**过滤/回溯**要用的标量。
                    # ⚠ Chroma 的 metadata 不接受 None 与嵌套结构，一律转成串。
                    "intent": str(rec.get("intent") or ""),
                    "skill": str(rec.get("skill") or ""),
                    "stage": str(rec.get("stage") or ""),
                    "schema_fingerprint": str(rec.get("schema_fingerprint") or ""),
                    "source": str(rec.get("_source") or ""),
                },
            ))
        try:
            store.add_documents(docs, ids=list(todo.keys()))
            known |= set(todo.keys())
            logger.info(f"教训向量索引：新增 {len(docs)} 条（共知 {len(known)} 条）")
        except Exception as e:                      # noqa: BLE001
            _degrade(f"向量库写入失败：{type(e).__name__}: {e}")


def _embed_query_cached(text: str) -> list[float] | None:
    """把查询文本转成向量，**同一句话在本进程内只调一次 API**。

    ★ 命中缓存 = 零 API 调用。一轮任务查 5 个 skill 但用户原话只有一句，
      实测能把 embed_query 从 5 次降到 1 次（`_diag_embed_cost` 可复验）。
    ⚠ 失败返回 None 并置降级闩 —— 不返回零向量：零向量与任何向量的余弦是 0/0，
      numpy 会给 nan，而 `nan >= floor` 恒 False ⇒ 表现成"什么都没匹配上"，
      又是一个静默失效。宁可明确降级回规则检索。
    """
    key = text.strip()
    if not key:
        return None
    with _lock:
        hit = _query_vec_cache.get(key)
    if hit is not None:
        return hit

    emb = _get_embeddings()
    if emb is None:
        return None
    try:
        vec = emb.embed_query(key)
    except Exception as e:                          # noqa: BLE001
        _degrade(f"查询向量化失败：{type(e).__name__}: {e}")
        return None
    if not vec:
        _degrade("查询向量化返回空向量")
        return None
    with _lock:
        # 朴素容量控制：满了就整体清空，不做 LRU。
        # ★ 一轮任务只有 1~2 句不同的原话，256 条够用几百轮；
        #   为这点收益引入 LRU 是过度设计，而清空的代价只是下一句重算一次。
        if len(_query_vec_cache) >= _QUERY_CACHE_MAX:
            _query_vec_cache.clear()
        _query_vec_cache[key] = vec
    return vec


def promote_by_intent(records: list[dict], user_intent: str, *,
                      lesson_dir: str | os.PathLike,
                      intent: str | None = None) -> dict[str, float]:
    """按语义相近度给记录打分，返回 `{record_uid: 余弦相似度}`。

    ★★ 名字叫 promote 是刻意的：调用方只用它**提级**（④ other → ③ similar_intent），
      不用它降级。见模块 docstring「向量只能提级」。

    只返回达到 `EMBEDDING_MIN_SCORE` 的条目 —— 没达到的不出现在返回值里，
    调用方不需要也不应该自己再判一次阈值（那就是第二份判据）。

    任何异常都返回 `{}`（= 本次不提级，规则结果原样生效），并置降级闩。
    """
    if not user_intent or not records:
        return {}
    store = _get_store(lesson_dir)
    if store is None:
        return {}

    _ensure_indexed(store, lesson_dir, records)
    if _disabled_reason is not None:
        return {}

    # 只在本次候选集里找 —— 传 filter 给 Chroma 而不是拿全库 top-k 再过滤：
    # 全库 top-k 会被别的 skill / 别的子系统的教训占满名额，
    # 表现是"库越大越查不到"（静默）。
    wanted = {record_uid(r) for r in records if _doc_text(r)}
    if not wanted:
        return {}

    where = {"intent": intent} if intent else None
    k = max(embedding_config.top_k, min(len(wanted), 100))
    try:
        # ★ 先拿查询向量（缓存命中则零 API 调用），再用 by_vector 查 ——
        #   不用 `similarity_search_with_score(text)`，那个每次都会重新 embed 文本。
        #   一轮任务查 5 个 skill、用户原话只有一句，这里省掉 4 次调用。
        qv = _embed_query_cached(user_intent)
        if qv is None:
            return {}
        with _lock:
            hits = store.similarity_search_by_vector_with_relevance_scores(
                qv, k=k, filter=where)
    except Exception as e:                          # noqa: BLE001
        _degrade(f"向量检索失败：{type(e).__name__}: {e}")
        return {}

    floor = embedding_config.min_score
    out: dict[str, float] = {}
    for doc, distance in hits:
        uid = getattr(doc, "id", None) or (doc.metadata or {}).get("uid")
        if not uid or uid not in wanted:
            continue
        # ★ Chroma 在 cosine 空间返回的是**距离**（1 - 余弦相似度），不是相似度。
        #   直接把它当分数用会让阈值方向反过来（越不像分越高），
        #   而那不会报错、只会让③级挑出最不相关的几条。
        score = 1.0 - float(distance)
        if score >= floor and score > out.get(uid, -1.0):
            out[uid] = score
    return out


# ============================================================
# 全量重灌（CLI）
# ============================================================

def reindex(lesson_dir: str | os.PathLike | None = None) -> dict:
    """从 JSONL 全量重灌向量库。返回统计。

    ★ 存在的理由：JSONL 是唯一事实源，所以"向量库能从零重建"必须是一条**跑过的**路，
      而不是纸面保证。删掉 `memory/lessons_vec/` 再跑一次本函数应当完全恢复。
    """
    from .lesson_meta import iter_lesson_records

    if lesson_dir is None:
        from ..agents.memory_agent import LESSONS_DIR
        lesson_dir = LESSONS_DIR
    lesson_dir = Path(lesson_dir)

    from .lesson_meta import WIKI_ONLY_STAGES
    # wiki 过程事件不进 classic 检索（见 lesson_meta.WIKI_ONLY_STAGES），也就不必 embed
    records = [r for r in iter_lesson_records(lesson_dir)
               if _doc_text(r) and r.get("stage") not in WIKI_ONLY_STAGES]
    stat = {"records_with_intent": len(records), "indexed": 0,
            "skipped_no_intent": 0, "ok": False, "reason": ""}
    total = sum(1 for _ in iter_lesson_records(lesson_dir))
    stat["skipped_no_intent"] = total - len(records)

    store = _get_store(lesson_dir)
    if store is None:
        stat["reason"] = _disabled_reason or "不可用"
        return stat

    key = _cache_key(lesson_dir)
    _known_ids[key] = set()
    _ensure_indexed(store, lesson_dir, records)
    if _disabled_reason is not None:
        stat["reason"] = _disabled_reason
        return stat
    stat["indexed"] = len(_known_ids.get(key, set()))
    stat["ok"] = True
    return stat


def reset_runtime() -> None:
    """设置页改了 EMBEDDING_* 后调用：丢掉缓存的客户端和降级闩，下次检索按新配置重建。"""
    _reset_for_test()


def _reset_for_test() -> None:
    """清掉进程级缓存与降级闩。**仅供 verify 用。**

    ⚠ 有它才能在一个进程里跑"降级路径"和"可用路径"两组断言。
      没有的话，第一条断言一置闩，后面全部变成"测降级"，而那种假绿最难发现。
    """
    global _disabled_reason
    with _lock:
        _disabled_reason = None
        _client_cache.clear()
        _embeddings_cache.clear()
        _known_ids.clear()
        # ★ 查询向量缓存也要清：不清的话"模拟进程重启"那类断言会用上一轮的向量，
        #   于是测不到真实的调用次数（假绿）。
        _query_vec_cache.clear()


if __name__ == "__main__":                          # pragma: no cover
    import sys

    from dotenv import load_dotenv
    load_dotenv()

    if "--probe" in sys.argv:
        ok, why = probe()
        print(f"{'可用' if ok else '不可用'}：{why}")
        sys.exit(0 if ok else 1)

    if "--reindex" in sys.argv:
        st = reindex()
        print(f"重灌{'成功' if st['ok'] else '失败'}："
              f"有原话的记录 {st['records_with_intent']} 条 → 入库 {st['indexed']} 条，"
              f"无原话跳过 {st['skipped_no_intent']} 条"
              + (f"，原因：{st['reason']}" if st["reason"] else ""))
        sys.exit(0 if st["ok"] else 1)

    print("用法：python -m v3.tools.lesson_vectorstore [--probe | --reindex]")
