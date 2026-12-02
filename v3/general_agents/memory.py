"""通用助手的记忆（10-15）。SQLite：memory/general.db，和分析/挖掘的记忆隔离，不进 history/。

两件事，存在同一个库里：
  1. 长期记忆 memories —— 跨会话。两类：
       preference  用户偏好 / 常用信息（常用目录、仓库路径、格式习惯）
       experience  工具经验（某工具这样调才成、某类调用会失败），带 server，server 停用后不注入
     写入：① 任务**交付成功**后由系统从交付记录里提取（无结果不成闸：只认通过验证的任务）；
           ② 用户明确说"记住…"时模型调 remember 工具。
     读取：每次任务开始，按最近使用取前 N 条注入 system prompt。
  2. 会话上下文 turns + conversations —— 同一个前端会话（session_id）里的多轮。
     每轮只存"用户原话 + 最终总结"，不存工具调用细节；超过阈值就用 langmem 的
     asummarize_messages 把早的轮次压成滚动摘要（RunningSummary 落库，下次接着压，不重复压）。
任务**内部**的上下文压缩不在这里：deepagents 自带 SummarizationMiddleware（agent.py 给模型设 profile 让它按比例触发）。

失败都不挡任务：记忆读写出错只记日志，任务照跑。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t
from v3.general_agents.prompts import load_prompt

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Awaitable, Callable

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel, Field, field_validator

from .config import _int

DB_PATH = Path("memory") / "general.db"      # 相对工作目录，同 memory_agent.MEMORY_DIR；测试会改它
KINDS = ("preference", "experience")
MAX_MEMORIES = 200                             # 超过按最久没用淘汰
INJECT_PREF, INJECT_EXP = 15, 10
CONV_KEEP_DAYS = 30
SUMMARY_TRIGGER = 2000                         # 会话原文超过这么多 token 就压
SUMMARY_TOKENS = 600
TURN_CHARS = 1500

# 疑似凭证的内容不进记忆（git diff / 读文件可能把 .env 内容带进总结）
_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{8,}|api[_\- ]?key|secret|password|passwd|token|密码|口令|密钥)", re.I)


def enabled() -> bool:
    return (__import__("os").getenv("GENERAL_MEMORY") or "true").strip().lower() not in ("0", "false", "no", "off")


def model_context() -> int:
    """对话模型的上下文窗口（token）。任务内压缩按它的 85% 触发。"""
    return _int("GENERAL_MODEL_CONTEXT", 64000)


# ------------------------------------------------------------------ 存储

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL, server TEXT NOT NULL DEFAULT '', content TEXT NOT NULL,
  source TEXT NOT NULL, source_tid TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, last_used_at REAL NOT NULL, uses INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ux_memories ON memories(kind, server, content);
CREATE TABLE IF NOT EXISTS conversations(
  session_id TEXT PRIMARY KEY, summary TEXT NOT NULL DEFAULT '',
  summarized_ids TEXT NOT NULL DEFAULT '[]', last_summarized_id TEXT, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS turns(
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
  thread_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_turns ON turns(session_id, created_at);
"""
_pruned: set[str] = set()


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(_SCHEMA)
    key = str(DB_PATH.resolve())
    if key not in _pruned:           # 每个进程清一次过期会话
        _pruned.add(key)
        cut = time.time() - CONV_KEEP_DAYS * 86400
        c.execute("DELETE FROM turns WHERE session_id IN (SELECT session_id FROM conversations WHERE updated_at < ?)", (cut,))
        c.execute("DELETE FROM conversations WHERE updated_at < ?", (cut,))
        c.commit()
    return c


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:300]


def add_memory(kind: str, content: str, *, server: str = "", source: str = "auto", tid: str = "") -> str:
    """返回空串 = 写入；否则是没写的原因。"""
    content = _clean(content)
    if kind not in KINDS:
        return _t('general.memory.kind_must_be_one_of_v', v1=KINDS)
    if len(content) < 4:
        return _t('general.memory.content_is_too_short')
    if _SECRET_RE.search(content):
        return _t('general.memory.possible_credentials_detected_not_saved')
    now = time.time()
    with closing(_conn()) as c:
        c.execute("""INSERT INTO memories(kind, server, content, source, source_tid, created_at, last_used_at)
                     VALUES(?,?,?,?,?,?,?)
                     ON CONFLICT(kind, server, content) DO UPDATE SET last_used_at=excluded.last_used_at""",
                  (kind, server if kind == "experience" else "", content, source, tid, now, now))
        n = c.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        if n > MAX_MEMORIES:
            c.execute("DELETE FROM memories WHERE id IN (SELECT id FROM memories ORDER BY last_used_at LIMIT ?)",
                      (n - MAX_MEMORIES,))
        c.commit()
    return ""


def list_memories() -> list[dict]:
    with closing(_conn()) as c:
        return [dict(r) for r in c.execute("SELECT * FROM memories ORDER BY last_used_at DESC")]


def delete_memory(mid: int) -> bool:
    with closing(_conn()) as c:
        n = c.execute("DELETE FROM memories WHERE id=?", (mid,)).rowcount
        c.commit()
    return n > 0


def clear_memories() -> int:
    with closing(_conn()) as c:
        n = c.execute("DELETE FROM memories").rowcount
        c.commit()
    return n


def recall(servers: list[str]) -> list[dict]:
    """注入用：偏好取最近用过的前 N 条；经验只取这次可用的 server 的。被取到的算"用过一次"。"""
    with closing(_conn()) as c:
        pref = [dict(r) for r in c.execute(
            "SELECT * FROM memories WHERE kind='preference' ORDER BY last_used_at DESC LIMIT ?", (INJECT_PREF,))]
        exp = []
        if servers:
            q = ",".join("?" * len(servers))
            exp = [dict(r) for r in c.execute(
                f"SELECT * FROM memories WHERE kind='experience' AND server IN ({q}) "
                "ORDER BY last_used_at DESC LIMIT ?", (*servers, INJECT_EXP))]
        ids = [m["id"] for m in pref + exp]
        if ids:
            c.execute(f"UPDATE memories SET uses=uses+1, last_used_at=? WHERE id IN ({','.join('?' * len(ids))})",
                      (time.time(), *ids))
            c.commit()
    return pref + exp


def add_turn(session_id: str, thread_id: str, task: str, answer: str) -> None:
    now = time.time()
    with closing(_conn()) as c:
        c.executemany("INSERT OR REPLACE INTO turns(id, session_id, role, content, thread_id, created_at) VALUES(?,?,?,?,?,?)",
                      [(f"{thread_id}:u", session_id, "user", task[:TURN_CHARS], thread_id, now),
                       (f"{thread_id}:a", session_id, "assistant", (answer or _t('general.memory.no_result'))[:TURN_CHARS], thread_id, now + 1e-3)])
        c.execute("""INSERT INTO conversations(session_id, updated_at) VALUES(?, ?)
                     ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at""", (session_id, now))
        c.commit()


def _load_conversation(session_id: str):
    with closing(_conn()) as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM turns WHERE session_id=? ORDER BY created_at", (session_id,))]
        conv = c.execute("SELECT * FROM conversations WHERE session_id=?", (session_id,)).fetchone()
    return rows, (dict(conv) if conv else None)


def _save_summary(session_id: str, rs) -> None:
    with closing(_conn()) as c:
        c.execute("UPDATE conversations SET summary=?, summarized_ids=?, last_summarized_id=? WHERE session_id=?",
                  (rs.summary, json.dumps(sorted(rs.summarized_message_ids)), rs.last_summarized_message_id, session_id))
        c.commit()


# ------------------------------------------------------------------ 会话上下文（langmem 滚动摘要）

_INIT_PROMPT = ChatPromptTemplate.from_messages([
    ("placeholder", "{messages}"),
    ("user", load_prompt('memory', 'summary')),
])
_EXIST_PROMPT = ChatPromptTemplate.from_messages([
    ("placeholder", "{messages}"),
    ("user", load_prompt('memory', 'summary_update')),
])


async def conversation_block(session_id: str, llm) -> str:
    """同一会话之前几轮的上下文。原文超过 SUMMARY_TRIGGER 就把早的轮次并入滚动摘要。"""
    if not session_id:
        return ""
    rows, conv = _load_conversation(session_id)
    if not rows:
        return ""
    msgs = [(HumanMessage if r["role"] == "user" else AIMessage)(content=r["content"], id=r["id"]) for r in rows]
    rs = None
    if conv and conv.get("summary"):
        from langmem.short_term import RunningSummary
        rs = RunningSummary(summary=conv["summary"], summarized_message_ids=set(json.loads(conv["summarized_ids"])),
                            last_summarized_message_id=conv["last_summarized_id"])
    try:
        from langmem.short_term import asummarize_messages
        res = await asummarize_messages(
            msgs, running_summary=rs, model=llm.bind(max_tokens=SUMMARY_TOKENS),
            max_tokens=SUMMARY_TRIGGER + SUMMARY_TOKENS, max_tokens_before_summary=SUMMARY_TRIGGER,
            max_summary_tokens=SUMMARY_TOKENS,
            initial_summary_prompt=_INIT_PROMPT, existing_summary_prompt=_EXIST_PROMPT)
        if res.running_summary is not None and res.running_summary is not rs:
            _save_summary(session_id, res.running_summary)
        rs = res.running_summary or rs
    except Exception as e:  # noqa: BLE001
        # 压缩失败：用旧摘要 + 最近几轮原文，不挡任务
        logger.warning(f"general memory: 会话 {session_id} 摘要压缩失败，退回旧摘要+最近原文：{type(e).__name__}: {e}")
    done = rs.summarized_message_ids if rs else set()
    recent = [m for m in msgs if m.id not in done][-8:]
    parts = []
    if rs and rs.summary:
        parts.append(_t('general.memory.earlier_conversation_summary_v', v1=rs.summary))
    for m in recent:
        parts.append((_t('general.memory.user') if isinstance(m, HumanMessage) else _t('general.memory.assistant')) + str(m.content))
    return "\n".join(parts)


def memory_block(servers: list[str]) -> str:
    lines = []
    for m in recall(servers):
        tag = _t('general.memory.preference') if m["kind"] == "preference" else _t('general.memory.experience_v', v1=m['server'])
        lines.append(f"- [{tag}] {m['content']}")
    return "\n".join(lines)


async def prompt_block(*, session_id: str, servers: list[str], llm) -> str:
    """拼进 system prompt 的整段。出错返回空串（不挡任务）。"""
    out = []
    try:
        mem = memory_block(servers)
        if mem:
            out.append(_t('general.memory.memory_saved_from_earlier_tasks_and_possibly_outdated_the_current') + mem)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"general memory: 读取长期记忆失败：{type(e).__name__}: {e}")
    try:
        conv = await conversation_block(session_id, llm)
        if conv:
            out.append(_t('general.memory.earlier_turns_in_this_conversation_the_context_referred_to_by') + conv)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"general memory: 读取会话上下文失败：{type(e).__name__}: {e}")
    return "\n\n".join(out)


# ------------------------------------------------------------------ 写入：remember 工具 + 交付后提取

def make_remember_tool(thread_id: str):
    @tool(description=_t('general.memory.store_a_preference_or_common_information_that_the_user_explicitly'))
    def remember(content: str) -> str:
        """把用户明确要求记住的偏好或常用信息存进长期记忆（例如"记住我的仓库在 D:/code/app"）。
        只在用户明确说"记住 / 以后都…"时调用；不要用它记任务结果、文件内容或密码密钥。"""
        why = add_memory("preference", content, source="user", tid=thread_id)
        return _t('general.memory.not_remembered_v', v1=why) if why else _t('general.memory.remembered')
    return remember


class MemoryItem(BaseModel):
    kind: str = Field(description=_t('general.memory.preference_or_experience'))
    server: str = Field(default="", description=_t('general.memory.for_experience_supply_the_relevant_mcp_server_name_e_g'))
    content: str = Field(description=_t('general.memory.one_english_sentence_at_most_words_understandable_outside_this_task'))


class MemoryUpdate(BaseModel):
    add: list[MemoryItem] = Field(default_factory=list, description=_t('general.memory.new_memories_to_add_empty_list_if_none'))
    obsolete: list[int] = Field(default_factory=list, description=_t('general.memory.ids_of_existing_memories_contradicted_by_facts_from_this_task'))

    @field_validator("add", "obsolete", mode="before")
    @classmethod
    def _coerce(cls, v):
        # LLM 偶尔把列表包成 JSON 字符串（review_verdict_str_list_bug 同类）
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except json.JSONDecodeError:
                return []
        return v if isinstance(v, list) else []


_EXTRACT_PROMPT = load_prompt('memory', 'extract')

Extractor = Callable[[str], Awaitable["MemoryUpdate | None"]]


def make_extractor(llm) -> Extractor:
    s = llm.with_structured_output(MemoryUpdate, method="function_calling", tool_choice="auto")

    async def run(prompt: str):
        return await s.ainvoke(prompt)
    return run


def _calls_text(record: dict) -> str:
    lines = []
    for c in list((record.get("calls") or {}).values())[-30:]:
        if c.get("tool") in ("read_file", "write_todos", "task", "record_verification", "submit_deliverable", "remember"):
            continue
        lines.append(_t('general.memory.v_v_v', v1=c['tool'], v2=_t('analysis.chart_insights.success') if c.get('ok') else _t('analysis.chart_insights.failed'), v3=str(c.get('digest', ''))[:160]))
    return "\n".join(lines) or _t('analysis.chart_insights.none')


async def after_task(record: dict, *, session_id: str, llm=None, extractor: Extractor | None = None) -> dict:
    """任务结束后：记一轮会话；交付成功的再提取长期记忆。返回 {turn, added, obsolete, skipped}（给测试和日志）。"""
    out = {"turn": False, "added": [], "obsolete": [], "skipped": ""}
    tid = record.get("thread_id", "")
    try:
        if session_id:
            add_turn(session_id, tid, record.get("task", ""), record.get("summary") or record.get("final_text") or "")
            out["turn"] = True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"general memory: 记会话失败：{type(e).__name__}: {e}")
    # 无结果不成闸：没交付、没通过验证的任务不提取（里面的"经验"没有被证实过）
    if not (record.get("delivered") and record.get("verified")):
        out["skipped"] = _t('general.memory.no_verified_delivery_from_this_task_skipping_extraction')
        return out
    if extractor is None:
        if llm is None:
            out["skipped"] = _t('general.memory.no_model')
            return out
        extractor = make_extractor(llm)
    try:
        existing = list_memories()[:60]
        prompt = _EXTRACT_PROMPT.format(
            existing="\n".join(f"- id={m['id']} [{m['kind']}{'·' + m['server'] if m['server'] else ''}] {m['content']}"
                               for m in existing) or _t('analysis.chart_insights.none'),
            task=record.get("task", "")[:1000], calls=_calls_text(record),
            summary=(record.get("summary") or "")[:1000])
        res = await extractor(prompt)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"general memory: 提取失败（本次任务没有被检查过有没有要记的）：{type(e).__name__}: {e}")
        out["skipped"] = _t('general.memory.extraction_failed')
        return out
    if res is None:
        logger.warning("general memory: 提取返回 None（本次任务没有被检查过有没有要记的）")
        out["skipped"] = _t('general.memory.extraction_returned_empty')
        return out
    known = {m["id"] for m in existing}
    for mid in res.obsolete:
        if mid in known and delete_memory(mid):
            out["obsolete"].append(mid)
    for it in res.add[:5]:
        why = add_memory(it.kind.strip().lower(), it.content, server=it.server.strip(), source="auto", tid=tid)
        if why:
            logger.info(f"general memory: 没记 {it.content[:40]}：{why}")
        else:
            out["added"].append(it.content)
    if out["added"] or out["obsolete"]:
        logger.info(f"general memory: 任务 {tid} 新记 {len(out['added'])} 条，作废 {len(out['obsolete'])} 条")
    return out
