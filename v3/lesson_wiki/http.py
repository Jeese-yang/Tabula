"""经验知识库接口（T11）：图谱 / 模式详情 / 重建 / 手工标状态。前缀 /lessons。

  GET  /lessons/graph?intent=&decision_point=&status=&limit=   {nodes, edges, stats}
  GET  /lessons/pattern/{id}                                   规则全文 + effect + 版本 + 实例
  POST /lessons/rebuild                                        后台全量重建；进行中再调 → 409
  GET  /lessons/rebuild                                        重建任务状态
  POST /lessons/pattern/{id}/status  {status, absorber?, note?} 手工标 absorbed / retired / active

★ 只读派生库（SQLite）；唯一的写是 POST status —— 它**先写 L1 事件**（stage=wiki_status），
  再编译进模式库，所以重建后手工状态照样恢复（约定 1：JSONL 是唯一事实源）。
★ 安全：与 /settings 同一来源校验（只收插件本机页面 / 无 Origin 的本机调用）。
  图谱和详情会带出**列名和用户原话**（模式文字、实例 lesson、user_raw），不能放给任意网页读。
★ 库不存在 / 为空 → 200 + 空图，不建库（GET 不产生副作用）。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger
from ..infra.i18n import t
from pydantic import BaseModel

from . import store as S
from .compiler import MANUAL_STATUSES, STATUS_STAGE

lessons_router = APIRouter(tags=["lessons"])

# 测试打桩用：None = 默认（memory_agent.LESSONS_DIR 及其同级的 lessons_wiki.db）
_LESSON_DIR: Path | None = None
_DB_PATH: Path | None = None

GRAPH_EDGE_TYPES = ("applies_at", "about_skill", "variant_of", "conflicts_with",
                    "supersedes", "absorbed_by")
_KINDS = ("practice", "anti_pattern", "pitfall")
_ALL_STATUSES = ("active", "absorbed", "retired")
_DEFAULT_LIMIT, _MAX_LIMIT = 500, 2000


def _lesson_dir() -> Path:
    if _LESSON_DIR is not None:
        return _LESSON_DIR
    from ..agents.memory_agent import LESSONS_DIR
    return Path(LESSONS_DIR)


def _db_path() -> Path:
    return _DB_PATH if _DB_PATH is not None else _lesson_dir().parent / S.DB_NAME


def _origin_ok(request: Request) -> bool:
    from ..infra.settings_http import _origin_ok as ok
    return ok(request)


def _err(status: int, code: str, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": msg, "code": code})


def _forbidden() -> JSONResponse:
    return _err(403, "forbidden_origin", t("wiki.http.forbidden"))


# ============================================================
# 标签（给前端直接显示；签名本身是机器格式）
# ============================================================

_INTENT_LABELS = {key: t(f"wiki.intent.{key}")
                  for key in ("analysis", "mining", "script", "general")}
_DP_KEYS = ("model_select", "planning", "train_codegen", "optimize", "review",
            "ui_design", "codegen", "intake", "tool_use")


def _dp_label(dp: str) -> str:
    return t(f"wiki.dp.{dp}") if dp in _DP_KEYS else dp



def _empty_stats() -> dict:
    return {"patterns": 0, "by_kind": {k: 0 for k in _KINDS},
            "by_status": {s: 0 for s in _ALL_STATUSES}, "by_intent": {},
            "events": 0, "dedupe_ratio": None, "last_compiled_at": None,
            "truncated": False}


def _stats(conn) -> dict:
    st = _empty_stats()
    st["patterns"] = conn.execute("SELECT COUNT(*) FROM patterns").fetchone()[0]
    for k, n in conn.execute("SELECT kind, COUNT(*) FROM patterns GROUP BY kind"):
        st["by_kind"][k] = n
    for s, n in conn.execute("SELECT status, COUNT(*) FROM patterns GROUP BY status"):
        st["by_status"][s] = n
    st["by_intent"] = {i: n for i, n in conn.execute(
        "SELECT intent, COUNT(*) FROM patterns GROUP BY intent")}
    # 去重率口径同 rebuild：编译进模式的事件数 / 模式数
    st["events"] = conn.execute("SELECT COUNT(*) FROM instances").fetchone()[0]
    st["dedupe_ratio"] = round(st["events"] / st["patterns"], 3) if st["patterns"] else None
    row = conn.execute("SELECT value FROM meta WHERE key='last_compiled_at'").fetchone()
    st["last_compiled_at"] = row[0] if row else None
    return st


def _pattern_node(p: dict) -> dict:
    stats = p.get("stats") or {}
    return {"id": p["id"], "type": "pattern", "label": p.get("title") or p["signature"],
            "kind": p["kind"], "intent": p["intent"], "decision_point": p["decision_point"],
            "status": p["status"], "scope": p.get("scope", ""),
            "weight": int(stats.get("count", 0) or 0),
            "instances": int(stats.get("instances", 0) or 0),
            "hit_count": int(stats.get("hit_count", 0) or 0),
            "relapse_count": int(stats.get("relapse_count", 0) or 0),
            "effect": p.get("effect") or {}, "skills": p.get("skills") or [],
            "text_source": p.get("text_source", "template"),
            "updated_at": p.get("updated_at", "")}


def _aux_node(nid: str) -> dict:
    """非模式节点：dp:<intent>/<dp> | skill:<name> | absorber:<name>。"""
    typ, _, rest = nid.partition(":")
    if typ == "dp":
        intent, _, dp = rest.partition("/")
        return {"id": nid, "type": "decision_point", "intent": intent, "decision_point": dp,
                "label": f"{_INTENT_LABELS.get(intent, intent)} · {_dp_label(dp)}"}
    if typ == "skill":
        return {"id": nid, "type": "skill", "label": rest}
    if typ == "absorber":
        return {"id": nid, "type": "absorber", "label": rest}
    return {"id": nid, "type": typ or "unknown", "label": rest or nid}


def build_graph(conn, *, intent: str | None, decision_point: str | None,
                status: str | None, limit: int) -> dict:
    pats = S.list_patterns(conn, intent=intent, decision_point=decision_point)
    if status:
        wanted = {s.strip() for s in status.split(",") if s.strip()}
        pats = [p for p in pats if p["status"] in wanted]
    # 超限：按权重留前 limit 个（大的先画），stats.truncated 标出来
    truncated = len(pats) > limit
    if truncated:
        pats = sorted(pats, key=lambda p: (-int((p.get("stats") or {}).get("count", 0) or 0),
                                           p["id"]))[:limit]
    ids = {p["id"] for p in pats}
    nodes = {p["id"]: _pattern_node(p) for p in pats}
    edges = []
    if ids:
        qmarks = ",".join("?" * len(ids))
        types = ",".join("?" * len(GRAPH_EDGE_TYPES))
        rows = conn.execute(
            f"SELECT src, dst, type FROM edges WHERE type IN ({types}) AND src IN ({qmarks})"
            f" ORDER BY src, dst, type", (*GRAPH_EDGE_TYPES, *sorted(ids))).fetchall()
        for r in rows:
            src, dst, typ = r["src"], r["dst"], r["type"]
            if dst.startswith("pat_"):
                if dst not in ids:          # 另一端被过滤掉 → 不出边（保证两端都在 nodes 里）
                    continue
            elif dst not in nodes:
                nodes[dst] = _aux_node(dst)
            edges.append({"source": src, "target": dst, "type": typ})
    st = _stats(conn)
    st["truncated"] = truncated
    st["shown"] = {"patterns": len(ids), "nodes": len(nodes), "edges": len(edges)}
    return {"nodes": list(nodes.values()), "edges": edges, "stats": st}


# ============================================================
# 路由
# ============================================================

@lessons_router.get("/lessons/graph")
def lessons_graph(request: Request, intent: str = "", decision_point: str = "",
                  status: str = "", limit: int = _DEFAULT_LIMIT):
    if not _origin_ok(request):
        return _forbidden()
    limit = max(1, min(int(limit or _DEFAULT_LIMIT), _MAX_LIMIT))
    db = _db_path()
    empty = {"nodes": [], "edges": [], "stats": {**_empty_stats(),
                                                 "shown": {"patterns": 0, "nodes": 0, "edges": 0}}}
    if not db.exists():
        return {**empty, "empty_reason": "no_db"}
    try:
        with S.open_db(db) as conn:
            g = build_graph(conn, intent=intent or None, decision_point=decision_point or None,
                            status=status or None, limit=limit)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.http: 读图谱失败: {type(e).__name__}: {e}")
        return _err(500, "graph_failed", t("wiki.http.graph_failed", error=type(e).__name__))
    if not g["stats"]["patterns"]:
        g["empty_reason"] = "no_patterns"
    return g


@lessons_router.get("/lessons/pattern/{pattern_id}")
def lessons_pattern(request: Request, pattern_id: str, instance_limit: int = 50):
    if not _origin_ok(request):
        return _forbidden()
    db = _db_path()
    if not db.exists():
        return _err(404, "not_found", t("wiki.http.not_found"))
    instance_limit = max(1, min(int(instance_limit or 50), 500))
    with S.open_db(db) as conn:
        p = S.get_pattern(conn, pattern_id)
        if p is None:
            return _err(404, "not_found", t("wiki.http.not_found"))
        versions = [{"version": r["version"], "created_at": r["created_at"],
                     "change": r["change"] if "change" in r.keys() else "",
                     "snapshot": json.loads(r["snapshot"])}
                    for r in conn.execute("SELECT * FROM pattern_versions WHERE pattern_id=?"
                                          " ORDER BY version DESC", (pattern_id,))]
        n_inst = conn.execute("SELECT COUNT(*) FROM instances WHERE pattern_id=?",
                              (pattern_id,)).fetchone()[0]
        rows = conn.execute("SELECT event_id, payload FROM instances WHERE pattern_id=?"
                            " ORDER BY seq DESC, event_id LIMIT ?", (pattern_id, instance_limit)).fetchall()
        rel = [{"source": r["src"], "target": r["dst"], "type": r["type"]}
               for r in conn.execute("SELECT src, dst, type FROM edges WHERE (src=? OR dst=?)"
                                     " AND type != 'derived_from' ORDER BY type, src, dst",
                                     (pattern_id, pattern_id))]
        override = conn.execute("SELECT status, absorber, note, at FROM status_overrides"
                                " WHERE pattern_id=?", (pattern_id,)).fetchone()
        fb = {r["type"]: r["n"] for r in conn.execute(
            "SELECT type, COUNT(*) AS n FROM feedback WHERE pattern_id=? GROUP BY type", (pattern_id,))}

    # 实例的 thread_id / created_at 不在 payload 里 → 回 L1 补（只补本页这几条）
    want = {r["event_id"] for r in rows}
    l1 = _l1_by_event_id(p["intent"], want)
    instances = []
    snapshot_event = None
    for r in rows:
        pl = json.loads(r["payload"])
        if snapshot_event is None and isinstance(pl.get("snapshot_event"), dict):
            snapshot_event = pl["snapshot_event"]
        rec = l1.get(r["event_id"], {})
        instances.append({
            "event_id": r["event_id"],
            "thread_id": str(rec.get("thread_id") or (rec.get("evidence") or {}).get("thread_id") or ""),
            "created_at": str(rec.get("created_at") or pl.get("first_seen") or ""),
            "lesson": pl.get("lesson", ""), "skill": pl.get("skill", ""),
            "count": pl.get("count", 1), "outcome": pl.get("outcome"),
            "user_raw": pl.get("user_raw", ""), "columns": pl.get("columns", []),
            "stage": str(rec.get("stage") or ""),
        })
    trajectory = None
    trajectory_markdown = None
    if isinstance(snapshot_event, dict):
        detail = (snapshot_event.get("action") or {}).get("detail") or {}
        if isinstance(detail, dict):
            trajectory = {
                "thread_id": str(snapshot_event.get("thread_id") or ""),
                "model_kind": detail.get("model_kind"),
                "task_type": detail.get("task_type"),
                "target_column": detail.get("target_column"),
                "numeric_features": list(detail.get("numeric_features") or []),
                "categorical_features": list(detail.get("categorical_features") or []),
                "rounds": list(detail.get("rounds") or []),
                "delivered_round": detail.get("delivered_round"),
                "highest_scoring_round": detail.get("highest_scoring_round"),
                "selection_reason": detail.get("selection_reason"),
                "delivery_verified": detail.get("delivery_verified"),
                "optimize_rounds": detail.get("optimize_rounds"),
                "training_plan": dict(detail.get("training_plan") or {}),
                "eligible": detail.get("eligible"),
                "ineligible_reasons": list(detail.get("ineligible_reasons") or []),
            }
            from ..ann_agents.trajectory_report import render_trajectory_markdown
            trajectory_markdown = render_trajectory_markdown(trajectory, include_heading=False)
    pattern = {k: v for k, v in p.items() if k != "pattern_key"}
    pattern["intent_label"] = _INTENT_LABELS.get(p["intent"], p["intent"])
    pattern["decision_point_label"] = _dp_label(p["decision_point"])
    return {"pattern": pattern, "versions": versions, "relations": rel,
            "instances": instances, "instances_total": n_inst,
            "feedback": {"hit": fb.get("hit", 0), "relapse": fb.get("relapse", 0)},
            "manual_status": dict(override) if override else None,
            "trajectory_markdown": trajectory_markdown,
            "trajectory": trajectory}


def _l1_by_event_id(intent: str, event_ids: set[str]) -> dict[str, dict]:
    if not event_ids:
        return {}
    from ..tools.lesson_meta import derive_event_fields, iter_lesson_records
    out = {}
    try:
        for r in iter_lesson_records(_lesson_dir(), intent=intent):
            eid = derive_event_fields(r).get("event_id")
            if eid in event_ids:
                out[eid] = r
                if len(out) == len(event_ids):
                    break
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.http: 回读 L1 实例失败（详情缺 thread_id）: {type(e).__name__}: {e}")
    return out


# ------------------------------------------------------------ 重建（后台，单飞）
_rebuild_lock = threading.Lock()
_rebuild_state: dict = {"state": "idle", "started_at": None, "finished_at": None,
                        "result": None, "error": None}


def _run_rebuild() -> None:
    from .compiler import rebuild
    try:
        stat = rebuild(lesson_dir=_lesson_dir(), db_path=_db_path())
        _rebuild_state.update(state="done", result={k: v for k, v in stat.items()
                                                    if k not in ("touched_ids",)}, error=None)
        logger.info(f"lesson_wiki.http: 重建完成 {stat.get('compiled')} 事件 → {stat.get('patterns')} 模式")
    except Exception as e:  # noqa: BLE001
        _rebuild_state.update(state="failed", error=f"{type(e).__name__}: {e}")
        logger.error(f"lesson_wiki.http: 重建失败（模式库可能为空，可再次重建）: {type(e).__name__}: {e}")
    finally:
        _rebuild_state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _rebuild_lock.release()


@lessons_router.post("/lessons/rebuild")
def lessons_rebuild(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    if not _rebuild_lock.acquire(blocking=False):
        return JSONResponse(status_code=409, content={
            **_rebuild_state, "error": t("wiki.http.rebuild_running"), "code": "rebuild_running"})
    _rebuild_state.update(state="running", started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                          finished_at=None, result=None, error=None)
    try:
        threading.Thread(target=_run_rebuild, name="lesson-wiki-rebuild", daemon=True).start()
    except Exception as e:  # noqa: BLE001
        _rebuild_state.update(state="failed", error=f"{type(e).__name__}: {e}")
        _rebuild_lock.release()
        return _err(500, "rebuild_failed", t("wiki.http.rebuild_failed"))
    return JSONResponse(status_code=202, content=dict(_rebuild_state))


@lessons_router.get("/lessons/rebuild")
def lessons_rebuild_status(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    return dict(_rebuild_state)


# ------------------------------------------------------------ 手工标状态
class StatusBody(BaseModel):
    status: str
    absorber: str = ""      # absorbed 时可填：吸收它的基座 skill 名或守卫函数名
    note: str = ""


@lessons_router.post("/lessons/pattern/{pattern_id}/status")
def lessons_set_status(request: Request, pattern_id: str, body: StatusBody):
    if not _origin_ok(request):
        return _forbidden()
    st = (body.status or "").strip()
    if st not in MANUAL_STATUSES:
        return _err(400, "bad_status", t("wiki.http.bad_status", values="/".join(MANUAL_STATUSES)))
    if _rebuild_lock.locked():
        return _err(409, "rebuild_running", t("wiki.http.rebuild_wait"))
    db = _db_path()
    if not db.exists():
        return _err(404, "not_found", t("wiki.http.not_found"))
    with S.open_db(db) as conn:
        p = S.get_pattern(conn, pattern_id)
    if p is None:
        return _err(404, "not_found", t("wiki.http.not_found"))

    from ..tools.lesson_meta import build_lesson_meta, write_lesson
    from .compiler import compile_events
    absorber = body.absorber.strip()[:200] if st == "absorbed" else ""
    rec = {"skill": f"wiki_{p['intent']}",
           # 正文带时间 → 判重键唯一（同一模式反复改状态，每次都是新事件，后写的生效）
           "lesson": f"[status] {pattern_id} -> {st} @ {time.time():.6f}",
           "thread_id": "", "pattern_id": pattern_id, "status": st, "absorber": absorber,
           "note": body.note.strip()[:500],
           **build_lesson_meta(intent=p["intent"], stage=STATUS_STAGE,
                               evidence={"source": "manual_status"})}
    try:
        path = write_lesson(_lesson_dir(), "wiki_status", rec)
        # 只编译这一条（从文件里读回带 event_id 的那行）
        from ..tools.lesson_meta import iter_lesson_records
        mine = [r for r in iter_lesson_records(_lesson_dir(), intent=p["intent"])
                if r.get("stage") == STATUS_STAGE and r.get("lesson") == rec["lesson"]]
        stat = compile_events(mine, db_path=db)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.http: 改状态失败 {pattern_id}->{st}: {type(e).__name__}: {e}")
        return _err(500, "status_failed", t("wiki.http.status_failed", error=type(e).__name__))
    with S.open_db(db) as conn:
        now = S.get_pattern(conn, pattern_id)
    logger.info(f"lesson_wiki.http: {pattern_id} 手工标 {st}"
                + (f"（吸收者 {absorber}）" if absorber else "") + f"，事件写入 {path.name}")
    return {"pattern_id": pattern_id, "status": (now or {}).get("status"),
            "absorber": absorber or None, "status_events": stat.get("status_events", 0)}
