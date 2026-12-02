"""L2 模式库（SQLite，派生物）（T05）。

位置：`<memory>/lessons_wiki.db`，与 `lessons/` 同级、**不放进 lessons/ 里**
（同 lessons_vec 的理由：lessons/ 会被 iter_lesson_records 遍历）。
目录取 `memory_agent.LESSONS_DIR.parent`，每次现取属性 → 测试打桩 LESSONS_DIR 即可隔离。

删掉 db 用 `python -m v3.lesson_wiki.rebuild` 从 JSONL 恢复（约定 1）。

表：
  patterns          一行一个模式；effect / stats / examples / skills 存 JSON
  pattern_versions  每次模式变更前的旧快照（可回滚）
  instances         event_id → pattern_id，附带重算 effect / scope 要用的事件读数
  edges             图谱边（src, dst, type）
  compile_state     event_id → 内容哈希（增量编译：哈希没变就跳过）
  feedback          反馈事件（T07）event_id → (pattern_id, hit|relapse)；
                    模式的 hit_count / relapse_count = 这里的行数，不做 +1（幂等、可重建）
  llm_attempts      LLM 归纳失败计数（T08）pattern_id → (basis, attempts)。只在 L2：
                    重建清零的后果只是"多重试几次"，不影响正确性；不进 snapshot
  judged_pairs      近似判定记忆（T09）pair_key → decision / confidence / config_hash / text_hash
  pattern_vectors   模式文字的嵌入缓存（T09）(pattern_id, model) → text_hash / vec
                    这两张**重建不清**、不进 snapshot；边与 retired 状态由 dedup.apply_judgments 从它重放

T08 新增列：patterns.text_source（template | llm）、patterns.text_basis（文本依据的信息键 JSON）、
pattern_versions.change（这一版 → 下一版的变更原因 / 模型 JSON，文本变更才有）。
老库在 _connect 里 ALTER 补列（库是派生物，也可以直接重建）。

★ 单写者：后端会并发跑多个任务，编译写库必须串行（设计稿 §12）。
  进程内用一把锁；跨进程靠 SQLite busy_timeout（CLI 重建与后端同时跑时排队）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DB_NAME = "lessons_wiki.db"
WRITE_LOCK = threading.RLock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS patterns (
    id TEXT PRIMARY KEY,
    pattern_key TEXT UNIQUE NOT NULL,
    signature TEXT NOT NULL,
    intent TEXT NOT NULL,
    decision_point TEXT NOT NULL,
    kind TEXT NOT NULL,
    scope TEXT NOT NULL,
    title TEXT NOT NULL,
    rule TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    instead TEXT NOT NULL DEFAULT '',
    effect TEXT NOT NULL,
    examples TEXT NOT NULL,
    skills TEXT NOT NULL,
    stats TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_patterns_lookup ON patterns(intent, decision_point, status);
CREATE INDEX IF NOT EXISTS idx_patterns_sig ON patterns(signature);
CREATE TABLE IF NOT EXISTS pattern_versions (
    pattern_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (pattern_id, version)
);
CREATE TABLE IF NOT EXISTS instances (
    event_id TEXT PRIMARY KEY,
    pattern_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_instances_pattern ON instances(pattern_id);
CREATE TABLE IF NOT EXISTS edges (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    type TEXT NOT NULL,
    PRIMARY KEY (src, dst, type)
);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS compile_state (
    event_id TEXT PRIMARY KEY,
    hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    event_id TEXT PRIMARY KEY,
    pattern_id TEXT NOT NULL,
    type TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_pattern ON feedback(pattern_id);
CREATE TABLE IF NOT EXISTS llm_attempts (
    pattern_id TEXT PRIMARY KEY,
    basis TEXT NOT NULL,
    attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS judged_pairs (
    pair_key TEXT PRIMARY KEY,
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    decision TEXT NOT NULL,
    confidence TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    config_hash TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    judged_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS status_overrides (
    pattern_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    absorber TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    event_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pattern_vectors (
    pattern_id TEXT NOT NULL,
    model TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    vec TEXT NOT NULL,
    PRIMARY KEY (pattern_id, model)
);
"""

# T08 补列：(表, 列, 定义)
_MIGRATIONS = (
    ("patterns", "text_source", "TEXT NOT NULL DEFAULT 'template'"),
    ("patterns", "text_basis", "TEXT NOT NULL DEFAULT ''"),
    ("pattern_versions", "change", "TEXT NOT NULL DEFAULT ''"),
)

_TABLES = ("patterns", "pattern_versions", "instances", "edges", "compile_state", "feedback")
# clear_all 清，snapshot 不比。
# status_overrides（T11）：手工标状态，由 L1 的 wiki_status 事件重放出来（重建后照样恢复）；
# meta：最近编译时间等观测值
_AUX_TABLES = ("llm_attempts", "status_overrides", "meta")
# T09：重建也不清（贵：每条都花过 LLM / embedding）。失效靠 config_hash / text_hash 判，不靠删
_KEEP_TABLES = ("judged_pairs", "pattern_vectors")
_JSON_COLS = ("effect", "examples", "skills", "stats")


def default_db_path() -> Path:
    from ..agents.memory_agent import LESSONS_DIR
    return Path(LESSONS_DIR).parent / DB_NAME


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(_SCHEMA)
    for table, col, ddl in _MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    return conn


@contextmanager
def open_db(db_path: str | Path | None = None, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """打开模式库。write=True 时持有进程内写锁，并在一个事务里提交。"""
    path = Path(db_path) if db_path is not None else default_db_path()
    if write:
        WRITE_LOCK.acquire()
    try:
        conn = _connect(path)
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.commit()
        except Exception:
            if write:
                conn.rollback()
            raise
        finally:
            conn.close()
    finally:
        if write:
            WRITE_LOCK.release()


def clear_all(conn: sqlite3.Connection) -> None:
    for t in _TABLES + _AUX_TABLES:
        conn.execute(f"DELETE FROM {t}")


def dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def row_to_pattern(row: sqlite3.Row) -> dict:
    d = dict(row)
    for k in _JSON_COLS:
        d[k] = json.loads(d[k]) if d.get(k) else ({} if k in ("effect", "stats") else [])
    return d


def get_pattern(conn: sqlite3.Connection, pattern_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM patterns WHERE id=?", (pattern_id,)).fetchone()
    return row_to_pattern(r) if r else None


def list_patterns(conn: sqlite3.Connection, *, intent: str | None = None,
                  decision_point: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM patterns WHERE 1=1", []
    if intent:
        sql += " AND intent=?"
        args.append(intent)
    if decision_point:
        sql += " AND decision_point=?"
        args.append(decision_point)
    return [row_to_pattern(r) for r in conn.execute(sql + " ORDER BY id", args)]


def snapshot(conn: sqlite3.Connection) -> dict:
    """整库内容的确定性快照（verify 比较"增量 vs 重建"用）。"""
    out = {}
    order = {"patterns": "id", "pattern_versions": "pattern_id, version",
             "instances": "event_id", "edges": "src, dst, type", "compile_state": "event_id",
             "feedback": "event_id"}
    for t in _TABLES:
        out[t] = [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY {order[t]}")]
    return out
