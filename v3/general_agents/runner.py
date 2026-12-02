"""驱动一次任务：stream → interrupt → 决策 → resume，直到结束。

拆成三步给两个驱动方用：
  run_cli / verify：drive() 一口气跑完，决策走回调；
  routes（HTTP）：stream_until_pause() 跑到中断就返回，等前端 POST resume 再 build_resume() 续跑。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import json
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from langgraph.types import Command

from .config import task_dir
from .gates import REJECT_MSG, build_record

# (tool, args) → True 批准 / False 拒绝
Decide = Callable[[str, dict], Awaitable[bool] | bool]


@dataclass
class RunState:
    task: str
    final_text: str = ""
    rejected: list[str] = field(default_factory=list)


def cfg_of(h) -> dict:
    return {"configurable": {"thread_id": h.thread_id}, "recursion_limit": 200}


async def stream_until_pause(h, inp, run: RunState, emit: Callable[[dict], None]) -> dict | None:
    """跑到中断或结束。中断返回 interrupt 值（含 action_requests），结束返回 None。"""
    intr = None
    async for ev in h.agent.astream(inp, cfg_of(h), stream_mode="updates"):
        for node, upd in ev.items():
            if node == "__interrupt__":
                intr = upd[0].value
                continue
            if not isinstance(upd, dict):
                continue
            todos = upd.get("todos")
            if todos:
                emit({"type": "todos", "todos": getattr(todos, "value", todos)})
            msgs = upd.get("messages", [])
            msgs = getattr(msgs, "value", msgs)  # 坑 5：Overwrite 包装
            for m in msgs if isinstance(msgs, list) else []:
                if getattr(m, "type", "") == "ai" and isinstance(m.content, str) and m.content.strip():
                    run.final_text = m.content
                    emit({"type": "ai", "text": m.content})
    if intr is not None:
        h.gate.pause()       # 等用户确认的时间不算进时长预算
    return intr


def approval_requests(h, intr: dict) -> list[dict]:
    """给前端 / 命令行看的待确认清单。"""
    return [{"tool": r["name"], "args": r["args"], "risk": h.toolset.risk.get(r["name"], "write")
             if r["name"] != "execute" else "execute",
             "description": r.get("description", "")} for r in intr.get("action_requests", [])]


async def build_resume(h, intr: dict, approve: list[bool], run: RunState,
                       emit: Callable[[dict], None]) -> Command:
    """按顺序把每个待确认调用的决定装成 resume。拒绝话术由后端定（坑 4），不收前端传的。"""
    reqs = intr.get("action_requests", [])
    if len(approve) != len(reqs):
        raise ValueError(_t('general.runner.expected_v_decisions_received_v', v1=len(reqs), v2=len(approve)))
    pending = await _pending_tool_calls(h)
    decisions = []
    for req, ok in zip(reqs, approve):
        if ok:
            decisions.append({"type": "approve"})
            continue
        decisions.append({"type": "reject", "message": REJECT_MSG})
        run.rejected.append(req["name"])
        # 被拒的调用不经过 GateMiddleware（HITL 在它之后），在这里补记
        cid = next((c["id"] for c in pending if c["name"] == req["name"] and c["args"] == req["args"]), "")
        if cid:
            h.gate.record_rejected(cid, req["name"], req["args"])
        emit({"type": "tool_result", "call_id": cid, "tool": req["name"], "ok": False, "digest": _t('general.gates.user_rejected')})
    h.gate.resume()
    return Command(resume={"decisions": decisions})


def finish(h, run: RunState, emit: Callable[[dict], None]) -> dict:
    record = build_record(h.gate, thread_id=h.thread_id, task=run.task, final_text=run.final_text,
                          ws=h.workspace, rejected=run.rejected, needs_approval=h.needs_approval)
    # 总结里交付文件给完整路径还是 /output 下载链接，看这个（routes._final_text）
    record["user_dir"] = bool(getattr(h, "user_dir", False))
    # 纯问答（没动过文件 / 命令 / 外部工具）：总结不加"没完成"前缀。事件里不带 calls（太大），先算好
    from .routes import is_chat_only
    record["chat_only"] = is_chat_only(record)
    emit({"type": "deliverable", **{k: v for k, v in record.items() if k != "calls"}})
    return record


async def drive(h, task: str, decide: Decide, emit: Callable[[dict], None]) -> dict:
    run = RunState(task=task)
    inp: object = {"messages": [("user", task)]}
    while True:
        intr = await stream_until_pause(h, inp, run, emit)
        if intr is None:
            break
        approve = []
        for req in intr["action_requests"]:
            emit({"type": "interrupt", "kind": "general_tool_approve", "tool": req["name"], "args": req["args"]})
            ok = decide(req["name"], req["args"])
            if hasattr(ok, "__await__"):
                ok = await ok
            approve.append(bool(ok))
        inp = await build_resume(h, intr, approve, run, emit)
    return finish(h, run, emit)


async def _pending_tool_calls(h) -> list[dict]:
    try:
        st = await h.agent.aget_state(cfg_of(h))
        last = next(m for m in reversed(st.values.get("messages", [])) if getattr(m, "type", "") == "ai")
        return list(last.tool_calls or [])
    except Exception:  # noqa: BLE001
        return []


def save_record(thread_id: str, record: dict, events: list[dict]) -> str:
    d = task_dir(thread_id)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "deliverable.json"
    p.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (d / "events.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False, default=str) for e in events), encoding="utf-8")
    return str(p.resolve())
