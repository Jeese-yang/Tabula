"""通用助手 HTTP。前端按钮切到"通用助手"模式后发 POST /general；**续跑走 POST /route**
（thread_id + resume_value），和图基工坊一样，不另开续跑口。

事件全部套用 /route 的既有形状（9-29 / 对接文档 6.0），前端不用新卡片：
  metadata {thread_id[, resumed]}
  progress {message}                    过程（计划、工具调用、结果、验证、评审…）
  interrupt {kind:"general_tool_approve", question, options:[approve, reject], thread_id, intent:"general"}
  chat_token {content} + chat_done      最终总结（含交付文件链接）
  error {message}
  done {thread_id}

一次任务 = 一个会话（agent + 闸账本 + MemorySaver），存进程内存：
等确认超过 GENERAL_SESSION_TTL（默认 1800s）没人理就清；后端重启全丢 → /route 照常回 409。

★ 和 MCP 工坊同一套来源校验：通用助手会执行命令、写本机文件。
★ 文件名不叫 http.py（见 mcp_studio/routes.py 开头）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from loguru import logger
from sse_starlette.sse import EventSourceResponse

from ..infra.settings_http import _forbidden, _origin_ok, missing_model_keys
from . import memory
from .config import _int
from .runner import RunState, build_resume, finish, save_record, stream_until_pause

general_router = APIRouter(tags=["general"])

INTENT = "general"
KIND = "general_tool_approve"
OPTIONS = [{"value": "approve", "label": _t('general.routes.approve_execution')}, {"value": "reject", "label": _t('general.routes.reject')}]
_MAX_UPLOAD = 50 * 1024 * 1024


def session_ttl() -> int:
    return _int("GENERAL_SESSION_TTL", 1800)


def max_sessions() -> int:
    return _int("GENERAL_MAX_SESSIONS", 3)


@dataclass
class Session:
    handle: object
    run: RunState
    events: list[dict] = field(default_factory=list)
    intr: dict | None = None             # 待确认的 interrupt（None = 没在等）
    busy: bool = False
    touched: float = field(default_factory=time.time)
    queue: asyncio.Queue | None = None   # 当前这条 SSE 的队列；没人在收时为 None
    pending_ai: str = ""                 # 还没发出去的模型发言（最后一句是收尾，不重复发）
    session_id: str = ""                 # 前端会话 id（多轮上下文、记忆按它归组）

    def emit(self, ev: dict) -> None:
        """闸、runner 的事件都走这里。agent 组装时就要拿到 emit，SSE 是之后才开的，
        resume 时又是另一条 SSE → 经会话转发给"当前那条"（G6 首测：直接给队列，闸事件全丢）。"""
        self.events.append(ev)
        if self.queue is not None:
            self.queue.put_nowait(ev)


_sessions: dict[str, Session] = {}
_lock = asyncio.Lock()
_factory_overrides: dict = {}            # 测试注入（llm=假模型、entries=假注册表…）
_last_closed: dict[str, dict] = {}       # 仅测试：模型最终看到的工具结果


def has_session(thread_id: str) -> bool:
    reap()
    return thread_id in _sessions


def _close(tid: str, why: str) -> None:
    s = _sessions.pop(tid, None)
    if s is None:
        return
    if _factory_overrides:
        try:
            from langchain_core.messages import ToolMessage
            msgs = s.handle.agent.get_state({"configurable": {"thread_id": tid}}).values.get("messages", [])
            _last_closed[tid] = {m.tool_call_id: str(m.content) for m in msgs if isinstance(m, ToolMessage)}
        except Exception:  # noqa: BLE001
            pass
    try:
        s.handle.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"general: 关闭会话 {tid} 失败：{e}")
    logger.info(f"general: 会话 {tid} 已清理（{why}）")


def reap(now: float | None = None) -> list[str]:
    """清掉超时没人理的会话。每次请求进来顺手跑一次，不起后台线程。"""
    now = now or time.time()
    ttl = session_ttl()
    stale = [t for t, s in _sessions.items() if not s.busy and now - s.touched > ttl]
    for t in stale:
        _close(t, _t('general.routes.no_activity_for_more_than_v_s', v1=ttl))
    return stale


def drop_all(why: str = _t('general.routes.configuration_changed')) -> int:
    """设置页改了模型 → 和 /route 的中断一起作废（main._drop_pending_interrupts 调）。"""
    tids = [t for t, s in _sessions.items() if not s.busy]
    for t in tids:
        _close(t, why)
    return len(tids)


# ------------------------------------------------------------------ 事件 → /route 形状

# 进度气泡的板块（10-20，给前端选气泡样式；对接文档第八节）。
#   think  模型调工具前说的话、评审结果、系统拦下 / 用户拒绝（用户定：review、guard 都归 think）
#   plan   列计划 / 更新进度
#   read   看目录、读文件、搜文件内容、读文档、语法检查、看网页内容（只读的浏览器操作）
#   write  新建 / 修改文件
#   run    执行命令
#   web    联网搜索、会改动网页状态的浏览器操作（点击、填表…）
#   verify 登记验证、交付
KINDS = ("think", "plan", "read", "write", "run", "web", "verify")
_READ_TOOLS = {"ls", "read_file", "glob", "grep", "read_document", "check_code"}
_WRITE_TOOLS = {"write_file", "edit_file"}
_VERIFY_TOOLS = {"record_verification", "submit_deliverable"}


def tool_kind(tool: str, risk: str = "") -> str:
    if tool in _READ_TOOLS:
        return "read"
    if tool in _WRITE_TOOLS:
        return "write"
    if tool == "execute":
        return "run"
    if tool in _VERIFY_TOOLS:
        return "verify"
    if tool == "write_todos":
        return "plan"
    if tool == "web_search":
        return "web"
    if tool in ("task", "remember"):
        return "think"
    # MCP：浏览器类按读写分；其他 MCP 只读算 read、写类算 write
    if "_browser_" in tool:
        return "read" if risk in ("read", "read_guess") else "web"
    return "read" if risk in ("read", "read_guess") else "write"


def _progress(msg: str, ev: dict, kind: str = "think") -> tuple[str, dict]:
    """kind 是新加的字段：旧前端不认也照常显示 message。"""
    return "progress", {"type": "progress", "message": msg, "kind": kind, "detail": ev}


def to_route_sse(s: Session, ev: dict) -> list[tuple[str, dict]]:
    """内部事件 → 0~N 条 /route 形状的 SSE。只有 progress / interrupt / chat_* / error 几种。"""
    t = ev.get("type")
    out: list[tuple[str, dict]] = []
    if t == "ai":
        # 先压着：下一条事件来了才当过程发；任务结束时它就是收尾语，被交付总结取代
        if s.pending_ai:
            out.append(_progress(s.pending_ai, {"type": "ai"}, "think"))
        s.pending_ai = ev["text"]
        return out
    if s.pending_ai and t != "deliverable":
        out.append(_progress(s.pending_ai, {"type": "ai"}, "think"))
        s.pending_ai = ""
    risk = (s.handle.toolset.risk.get(ev.get("tool", "")) if getattr(s, "handle", None) else "") or ""
    if t == "todos":
        mark = {"completed": "✓", "in_progress": "…"}
        items = _t('analysis.text.semicolon').join(f"{mark.get(x.get('status'), '·')}{x.get('content', '')}" for x in ev["todos"])
        out.append(_progress(_t('general.routes.plan_v', v1=items), ev, "plan"))
    elif t == "tool_call":
        if ev["tool"] in ("write_todos", "record_verification"):
            return out                  # 计划 / 验证有自己的事件（todos / verification），调用这一条不重复发
        out.append(_progress(_t('general.routes.calling_v_v', v1=ev['tool'], v2=ev['args_digest'][:120]), ev, tool_kind(ev["tool"], risk)))
    elif t == "tool_result":
        if ev["tool"] in ("write_todos", "record_verification", "task"):
            return out                  # 同上；评审结果走 review 事件
        if ev.get("digest") == _t('general.gates.user_rejected'):
            out.append(_progress(_t('general.routes.v_skipped_as_you_requested', v1=ev['tool']), ev, "think"))
        else:
            out.append(_progress(_t('general.routes.v_v_v', v1=ev['tool'], v2=_t('general.routes.completed') if ev['ok'] else _t('analysis.chart_insights.failed'), v3=ev['digest'][:120]), ev,
                                 tool_kind(ev["tool"], risk)))
    elif t == "verification":
        out.append(_progress(_t('general.routes.verification_v_v', v1=_t('script.sandbox_verify.passed') if ev['passed'] else _t('script.sandbox_verify.failed'), v2=ev['method']), ev, "verify"))
    elif t == "review":
        if not ev["reviewed"]:
            out.append(_progress(_t('general.routes.review_produced_no_result'), ev))
        else:
            c = ev["concerns"]
            out.append(_progress(_t('general.routes.review_concerns_2') + _t('analysis.text.semicolon').join(c) if c else _t('general.routes.review_no_concerns'), ev))
    elif t == "gate_reject":
        out.append(_progress(_t('general.routes.system_blocked_an_operation_v', v1=ev['reason']), ev))
    elif t == "mcp_unavailable":
        out.append(_progress(_t('general.routes.mcp_v_could_not_connect_this_time_v', v1=ev['name'], v2=ev['error'][:120]), ev))
    elif t == "interrupt":
        out.append(("interrupt", ev))
    elif t == "deliverable":
        s.pending_ai = ""
        text = _final_text(ev)
        out.append(("chat_token", {"type": "chat_token", "content": text}))
        out.append(("chat_done", {"type": "chat_done"}))
    elif t == "error":
        out.append(("error", {"type": "error", "message": ev.get("error", "")}))
    return out           # submitted 等其余内部事件不外发


# 不算"干活"的调用：计划、记偏好、看说明文档（skill）、联网搜索（搜完直接回答也是问答）
_CHAT_OK_TOOLS = {"write_todos", "remember", "web_search"}


def is_chat_only(rec: dict) -> bool:
    """这次是纯问答：除了计划 / 记偏好 / 读 skill 说明以外，没有任何工具调用，也没被强制结束。"""
    if rec.get("stop_reason"):
        return False
    for c in (rec.get("calls") or {}).values():
        tool = c.get("tool", "")
        if tool in _CHAT_OK_TOOLS:
            continue
        if tool == "read_file" and str((c.get("args") or {}).get("file_path", "")).startswith("/.skills/"):
            continue
        return False
    return True


def _final_text(rec: dict) -> str:
    parts = []
    if rec.get("stop_reason"):
        parts.append(f"（{rec['stop_reason']}。）")
    # 纯问答（没动过任何文件 / 命令 / 外部工具）本来就不走验证和交付，不加"没完成"的前缀
    # （10-14 起已知：问一句"怎么读 csv"，答对了开头却写着没完成）
    chat = rec["chat_only"] if "chat_only" in rec else is_chat_only(rec)
    if not rec.get("delivered") and not chat:
        parts.append(_t('general.routes.the_task_was_not_delivered_verification_did_not_pass'))
    parts.append(rec.get("summary") or rec.get("final_text") or _t('general.routes.task_ended'))
    files = rec.get("files") or []
    if files:
        if rec.get("user_dir"):
            # 产物就在用户选的文件夹里，给完整路径（/output 只挂了任务目录，下载链接打不开）
            root = rec.get("work_dir", "")
            parts.append(_t('general.routes.delivered_files') + "\n".join(f"- {root}/{f}" for f in files))
        else:
            base = f"/output/{rec['thread_id']}/general/workspace/"
            parts.append(_t('general.routes.delivered_files') + "\n".join(f"- [{f}]({base}{f})" for f in files))
    if rec.get("concerns"):
        parts.append(_t('general.routes.review_concerns') + "\n".join(f"- {c}" for c in rec["concerns"]))
    return "\n\n".join(parts)


def _cut(s: str, n: int) -> str:
    return s[:n] + ("…" if len(s) > n else "")


def _diff_lines(old: str, new: str, n: int = 12) -> str:
    """edit_file 的改动行：- 原文 / + 改为（10-16：覆盖时附改动行，沿用同一张卡片）。"""
    out = [f"   - {ln}" for ln in (old or "").splitlines()[:n]]
    out += [f"   + {ln}" for ln in (new or "").splitlines()[:n]]
    if len((old or "").splitlines()) > n or len((new or "").splitlines()) > n:
        out.append(_t('general.routes.only_the_first_v_lines_are_shown', v1=n))
    return "\n".join(_cut(x, 200) for x in out)


def _describe(r: dict) -> str:
    name, args = r["name"], r.get("args") or {}
    if name == "edit_file":
        every = _t('general.routes.all_occurrences') if args.get("replace_all") else ""
        return (_t('general.routes.edit_file_v_v_v', v1=args.get('file_path', ''), v2=every, v3=_diff_lines(str(args.get('old_string', '')), str(args.get('new_string', '')))))
    if name == "execute":
        return _t('general.routes.execute_command_v', v1=_cut(str(args.get('command', '')), 500))
    raw = json.dumps(args, ensure_ascii=False)
    return _t('script.sandbox_verify.v_v', v1=name, v2=_cut(raw, 300))


def _question(s: Session, intr: dict) -> str:
    lines = [f"{i}. {_describe(r)}" for i, r in enumerate(intr.get("action_requests", []), 1)]
    n = len(lines)
    head = _t('general.routes.the_general_assistant_needs_your_approval_for_the_following_operation') if n == 1 else _t('general.routes.the_general_assistant_needs_your_approval_for_these_v_operations', v1=n)
    return head + "\n" + "\n".join(lines)


async def _drive(tid: str, s: Session, inp, pre: list[dict] | None = None):
    q: asyncio.Queue = asyncio.Queue()
    for ev in pre or []:
        q.put_nowait(ev)
    s.queue = q

    async def worker():
        done = False
        try:
            intr = await stream_until_pause(s.handle, inp, s.run, s.emit)
            if intr is not None:
                s.intr = intr
                s.emit({"type": "interrupt", "kind": KIND, "question": _question(s, intr), "options": OPTIONS,
                        "thread_id": tid, "intent": INTENT, "resumable": True})
            else:
                rec = finish(s.handle, s.run, s.emit)
                save_record(tid, rec, s.events)
                done = True
                # 总结已经发出去了才做收尾（记忆提取 / 知识库编译），不让用户等
                q.put_nowait(None)
                if memory.enabled():
                    await memory.after_task(rec, session_id=s.session_id, llm=s.handle.llm)
                try:   # T13：工具经验写 L1 + 反馈 + 编译（内部已兜异常；这里再兜一层，不挡收尾）
                    from ..lesson_wiki.general import after_task as wiki_after_task
                    await asyncio.to_thread(wiki_after_task, rec, s.handle.lesson_injected,
                                            list(s.handle.toolset.servers))
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"general: 任务 {tid} 知识库收尾失败（任务照常）：{type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            logger.exception(f"general: 任务 {tid} 异常")
            s.emit({"type": "error", "error": _t('general.routes.general_assistant_error_v_v', v1=type(e).__name__, v2=e)[:800]})
            done = True
        finally:
            s.busy = False
            s.touched = time.time()
            s.queue = None
            if done:
                _close(tid, _t('general.routes.task_ended_2'))
            q.put_nowait(None)          # 已经发过一次也无妨：收到第一个 None 就结束了

    # 驱动跑在独立 task 里：前端断开 SSE 也会跑到下一个确认点或结束
    asyncio.create_task(worker())
    while True:
        ev = await q.get()
        if ev is None:
            break
        for name, data in to_route_sse(s, ev):
            yield {"event": name, "data": json.dumps(data, ensure_ascii=False, default=str)}
    yield {"event": "done", "data": json.dumps({"thread_id": tid})}


# ------------------------------------------------------------------ 接口

@general_router.post("/general")
async def general_start(request: Request, message: str = Form(""), file: UploadFile = File(None),
                        session_id: str = Form(""), work_dir: str = Form("")):
    """发起。字段与 /route 首程相同（message + 可选 file）；session_id 可选 = 前端会话 id，
    带上就能接着上一轮说（"刚才那个文件再加一行"），不带就是独立任务。
    work_dir 可选 = 用户选的本机文件夹（10-16）：读、改、执行命令都在这里；不带就用任务自己的目录。"""
    if not _origin_ok(request):
        return _forbidden()
    reap()
    if not message.strip():
        return JSONResponse(status_code=400, content={"error": _t('general.routes.please_enter_a_task')})
    root = None
    if work_dir.strip():
        from .backends import check_work_dir
        root, why = check_work_dir(work_dir)
        if root is None:
            return JSONResponse(status_code=400, content={"error": _t('general.routes.working_directory_cannot_be_used_v', v1=why), "code": "bad_work_dir"})
    miss = missing_model_keys()
    if miss and "llm" not in _factory_overrides:
        return JSONResponse(status_code=412, content={
            "error": _t('general.routes.no_chat_model_configured_enter_the_endpoint_url_api_key'),
            "code": "settings_required", "missing": miss})
    async with _lock:
        if len(_sessions) >= max_sessions():
            return JSONResponse(status_code=429, content={
                "error": _t('general.routes.the_limit_of_v_concurrent_general_assistant_tasks_has_been', v1=max_sessions())})
        # 和 /route 一样用 uuid4：/history、仪表盘都按 uuid 校验 thread_id（is_valid_thread_id）。
        # 10-14 前端反馈：原来的 g2026…_xxxx 形态存历史回 400，通用助手任务进不了历史。
        tid = str(uuid.uuid4())
        from .agent import create_general_agent
        box: dict = {}
        try:
            h = await create_general_agent(
                thread_id=tid, base_url=os.getenv("BASE_URL", ""), api_key=os.getenv("API_KEY", ""),
                model=os.getenv("MODEL_NAME", ""), emit=lambda ev: box["s"].emit(ev) if "s" in box else None,
                session_id=session_id.strip()[:100], work_dir=root, **_factory_overrides)
        except Exception as e:  # noqa: BLE001
            logger.exception("general: 组装失败")
            return JSONResponse(status_code=500, content={"error": _t('general.routes.general_assistant_could_not_start_v_v', v1=type(e).__name__, v2=e)[:500]})
        task = message.strip()
        if file is not None and file.filename:
            data = await file.read()
            if len(data) > _MAX_UPLOAD:
                h.close()
                return JSONResponse(status_code=400, content={"error": _t('general.routes.file_exceeds_mb')})
            # 上传的文件放任务目录，不往用户选的文件夹里塞（也不会覆盖那里的同名文件）
            name = os.path.basename(file.filename).replace("\\", "_")
            up = h.workspace / name
            if h.user_dir:
                from .config import task_dir
                up = task_dir(tid) / "uploads" / name
                up.parent.mkdir(parents=True, exist_ok=True)
            up.write_bytes(data)
            task += (_t('general.routes.user_uploaded_file_v_it_is_outside_the_working_directory', v1=up.resolve().as_posix()) if h.user_dir else
                     _t('general.routes.the_user_uploaded_file_is_available_at_v', v1=name))
        s = Session(handle=h, run=RunState(task=task), busy=True, session_id=session_id.strip()[:100])
        box["s"] = s
        _sessions[tid] = s
        # 组装时 MCP 连不上的提示在 box 就位前发生，补进事件
        for u in h.toolset.unavailable:
            s.events.append({"type": "mcp_unavailable", **u})
        pre = [e for e in s.events if e["type"] == "mcp_unavailable"]

    async def gen():
        yield {"event": "metadata", "data": json.dumps({"thread_id": tid}, ensure_ascii=False)}
        async for ev in _drive(tid, s, {"messages": [("user", task)]}, pre):
            yield ev

    return EventSourceResponse(gen())


def parse_answer(answer) -> bool:
    """/route 的 resume_value → 批准与否。写类操作，认不出的一律按拒绝（宁可不做）。
    批准：{action:"confirm"} / {action:"pick", value:"approve"}；拒绝：{action:"pick", value:"reject"}。"""
    if isinstance(answer, dict):
        act = answer.get("action")
        if act == "confirm":
            return True
        if act == "pick":
            return answer.get("value") == "approve"
    return False


def resume_response(thread_id: str, answer):
    """由 main.py 的 /route resume 分支调用（会话不存在时它不会调进来）。"""
    s = _sessions.get(thread_id)
    if s is None or s.intr is None or s.busy:
        return JSONResponse(status_code=409, content={
            "error": _t('general.routes.thread_v_has_no_resumable_interrupt_it_may_have_completed', v1=thread_id)})
    ok = parse_answer(answer)
    s.busy, s.touched = True, time.time()
    intr, s.intr = s.intr, None
    pre: list[dict] = []

    def emit(ev: dict) -> None:
        s.events.append(ev)
        pre.append(ev)

    async def gen():
        yield {"event": "metadata", "data": json.dumps({"thread_id": thread_id, "resumed": True})}
        cmd = await build_resume(s.handle, intr, [ok] * len(intr.get("action_requests", [])), s.run, emit)
        async for ev in _drive(thread_id, s, cmd, pre):
            yield ev

    return EventSourceResponse(gen())


# ------------------------------------------------------------------ 记忆（用户可查可删）

@general_router.get("/general/memories")
async def memories_list(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    keys = ("id", "kind", "server", "content", "source", "created_at", "last_used_at", "uses")
    return {"enabled": memory.enabled(),
            "items": [{k: m[k] for k in keys} for m in memory.list_memories()]}


@general_router.delete("/general/memories/{mid}")
async def memories_delete(request: Request, mid: int):
    if not _origin_ok(request):
        return _forbidden()
    if not memory.delete_memory(mid):
        return JSONResponse(status_code=404, content={"error": _t('general.routes.memory_not_found')})
    return {"ok": True}


@general_router.delete("/general/memories")
async def memories_clear(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    return {"ok": True, "deleted": memory.clear_memories()}
