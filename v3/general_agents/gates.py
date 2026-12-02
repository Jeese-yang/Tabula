"""闸（任务书 3.2 / 3.4）。无结果不成闸：只认 gate.calls 里真实成功的调用、磁盘上真实存在的文件。

- GateMiddleware：每次工具调用登记进账本，结果末尾追加 〔call_id=xxx〕，预算，识别评审，
  只放行 reviewer 子智能体（其他子智能体的工具调用不经过本中间件、记不进账本，也没有确认）。
- record_verification / submit_deliverable：两个闸工具，闭包拿 GateState。
- 评审只报不拦：reviewed=False 照样能交付，交付记录里写"未经评审"。

HITL 在本中间件之后（graph.py:271），被拒绝的调用根本不执行、不经过这里 ——
所以拒绝由驱动方（runner.drive）调 gate.record_rejected 补记，ok=False，不能当证据。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware, hook_config
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command

from ..mcp_studio.probe import digest
from .config import OVERRUN_GRACE, max_approvals, max_repeat, max_seconds, max_tool_calls, review_timeout

# 用户拒绝时回给模型的话（坑 4：必须明说别重试）
REJECT_MSG = (_t('general.gates.the_user_explicitly_rejected_this_operation_do_not_retry_it'))
# 拒绝过的工具再被调用：不再问用户，直接回这句（10-17 真机：拒绝后模型换条命令再要确认，用户被问个不停）
BLOCKED_MSG = (_t('general.gates.the_user_has_already_rejected_tool_in_this_task_this'))
BUDGET_MSG = _t('general.gates.the_budget_is_exhausted_tool_call_or_time_limit_reached')
# 确认次数到上限：需要确认的操作不再问、不执行
APPROVAL_CAP_MSG = (_t('general.gates.the_approval_request_limit_for_this_task_n_has_been'))
# 原样重复的调用
REPEAT_MSG = (_t('general.gates.the_identical_call_same_tool_and_arguments_has_already_been'))
# 不计重复次数的：闸工具自己、计划（同样参数重复调是正常的）
REPEAT_EXEMPT = ("record_verification", "submit_deliverable", "write_todos", "remember")
VERIFY_REJECT = _t('general.gates.verification_record_rejected')
DELIVER_REJECT = _t('general.gates.delivery_rejected')
EXEMPT_FROM_BUDGET = ("submit_deliverable",)
REVIEWER = "reviewer"
# 不能当证据的调用：闸工具自己、计划、子智能体
NOT_EVIDENCE = ("record_verification", "submit_deliverable", "write_todos", "task", "remember")
_FAIL_PREFIXES = ("Error:", "Error ", REJECT_MSG[:8], BUDGET_MSG[:6], VERIFY_REJECT, DELIVER_REJECT)


def call_key(tool: str, args: dict) -> str:
    try:
        return tool + "|" + json.dumps(args or {}, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return tool + "|" + str(args)


@dataclass
class CallRecord:
    tool: str
    ok: bool
    digest: str
    args: dict = field(default_factory=dict)
    rejected: bool = False


@dataclass
class GateState:
    calls: dict[str, CallRecord] = field(default_factory=dict)
    verifications: list[dict] = field(default_factory=list)   # 所有被接受的登记（含 passed=False）
    reviewed: bool = False
    concerns: list[str] = field(default_factory=list)
    review_note: str = ""
    review_call: str = ""            # 最近一次评审的 call id，用来判断评审后产物有没有再改过
    tool_calls: int = 0
    started_at: float = field(default_factory=time.time)
    delivered: dict | None = None
    max_calls: int = field(default_factory=max_tool_calls)
    max_secs: int = field(default_factory=max_seconds)

    paused_secs: float = 0.0
    paused_at: float | None = None

    def pause(self) -> None:
        """进入等用户确认。HTTP 下用户可能隔很久才点，这段不算进时长预算。"""
        if self.paused_at is None:
            self.paused_at = time.time()

    def resume(self) -> None:
        if self.paused_at is not None:
            self.paused_secs += time.time() - self.paused_at
            self.paused_at = None

    def elapsed(self) -> float:
        now = self.paused_at if self.paused_at is not None else time.time()
        return now - self.started_at - self.paused_secs

    def over_budget(self) -> str:
        if self.tool_calls >= self.max_calls:
            return _t('general.gates.tool_call_limit_reached_v', v1=self.max_calls)
        if self.elapsed() >= self.max_secs:
            return _t('general.gates.elapsed_time_exceeded_v_s', v1=self.max_secs)
        return ""

    def passed_verifications(self) -> list[dict]:
        return [v for v in self.verifications if v.get("passed")]

    # ---- 防死循环（10-17 真机）----
    blocked: set[str] = field(default_factory=set)       # 用户拒绝过的工具名：本任务内再调用直接拒、不再问
    asked_ids: set[str] = field(default_factory=set)     # 已经弹过卡片的调用（resume 重跑 after_model 时要放行）
    approvals_asked: int = 0                             # 弹过几次确认卡片
    max_approvals: int = field(default_factory=max_approvals)
    repeats: dict[str, int] = field(default_factory=dict)   # 工具+参数 → 上次改动以来做过几次
    max_repeat: int = field(default_factory=max_repeat)
    overrun_rounds: int = 0                              # 预算用尽 / 已交付后模型还在调工具的轮数
    stop_reason: str = ""                                # 被强制结束的原因（空 = 正常结束）

    def record_rejected(self, call_id: str, tool: str, args: dict) -> None:
        self.calls[call_id] = CallRecord(tool=tool, ok=False, digest=_t('general.gates.user_rejected'), args=args, rejected=True)
        self.blocked.add(tool)

    def repeat_exceeded(self, tool: str, args: dict) -> bool:
        return self.repeats.get(call_key(tool, args), 0) >= self.max_repeat

    def note_call(self, tool: str, args: dict, ok: bool) -> None:
        """记一次真实执行。文件真改动了（写/改成功）→ 重新计数：之后同样的命令结果可能不同了。"""
        if ok and tool in ("write_file", "edit_file"):
            self.repeats.clear()
        if tool not in REPEAT_EXEMPT:
            k = call_key(tool, args)
            self.repeats[k] = self.repeats.get(k, 0) + 1


# ------------------------------------------------------------------ 结果判定

def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, dict):
                parts.append(str(c.get("text") or f"[{c.get('type', 'content')}]"))
        return "\n".join(parts)
    return str(content or "")


def result_ok(tool: str, msg: ToolMessage) -> bool:
    """有返回、非 isError、非空、非拒绝 / 预算 / 闸拒话术、命令退出码为 0。"""
    if getattr(msg, "status", "success") == "error":
        return False
    text = content_text(msg.content).strip()
    if not text or text.startswith(_FAIL_PREFIXES):
        return False
    if tool == "execute" and "[Command failed with exit code" in text:
        return False
    # 内置写工具的失败话术五花八门（"Cannot write to … already exists"、只读报错…），
    # 不以 Error 开头 → 按成功话术白名单判（filesystem.py 的 write_file / edit_file）
    ok_prefix = _WRITE_OK.get(tool)
    if ok_prefix and not text.startswith(ok_prefix):
        return False
    return True


_WRITE_OK = {"write_file": "Updated file ", "edit_file": "Successfully replaced "}


def parse_concerns(text: str) -> tuple[bool, list[str]]:
    """评审返回 → (算不算评审过, 疑点)。空 → 没评审过（不能降级成"通过"）。"""
    t = (text or "").strip()
    if not t:
        return False, []
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    items = [ln.lstrip("-•*· ").strip() for ln in lines if ln[:1] in "-•*·"]
    if items:
        return True, [i for i in items if i]
    if t.strip("。. ") in ("无", "没有", "无疑点", "none", "None"):
        return True, []
    return True, [digest(t, 300, 100)]   # 没按格式写：整段当一条疑点，不丢


def args_digest(args: Any, n: int = 300) -> str:
    try:
        s = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        s = str(args)
    return digest(s, head=n - 60, tail=50)


def text_only(msg: Any) -> Any:
    """工具返回里的非文本块（file / image / audio…）→ 文字说明。

    ★ 10-15 真机：评审调 filesystem_read_media_file，adapters 把它转成 {"type":"file"} 块，
      DeepSeek 直接 400（messages[15]: file must have a file_id or file_data），整个评审作废。
      对话模型是纯文本的，图片也一样不认 → 一律换成说明，不把二进制塞给模型。"""
    if not isinstance(msg, ToolMessage) or not isinstance(msg.content, list):
        return msg
    out, changed = [], False
    for c in msg.content:
        if isinstance(c, dict) and c.get("type") not in (None, "text"):
            mime = c.get("mime_type") or c.get("mimeType") or ""
            size = len(str(c.get("base64") or c.get("data") or ""))
            out.append({"type": "text", "text": _t('general.gates.v_content_v_v_binary_content_cannot_be_viewed_by', v1=c.get('type'), v2=mime, v3=_t('general.gates.approximately_v_bytes', v1=size * 3 // 4) if size else '')})
            changed = True
        else:
            out.append(c)
    return msg.model_copy(update={"content": out}) if changed else msg


def _with_call_id(msg: ToolMessage, call_id: str) -> ToolMessage:
    tag = f"\n〔call_id={call_id}〕"
    c = msg.content
    new = [*c, {"type": "text", "text": tag}] if isinstance(c, list) else (c or "") + tag
    return msg.model_copy(update={"content": new})


def _unwrap(res: Any, call_id: str) -> tuple[ToolMessage | None, Callable[[ToolMessage], Any]]:
    """ToolMessage 或 Command(update.messages 含本次的 ToolMessage) → (消息, 回装函数)。
    task / write_todos 返回的是 Command，不拆开就登记不了、也追加不了 call id。"""
    if isinstance(res, ToolMessage):
        return res, lambda m: m
    if isinstance(res, Command) and isinstance(res.update, dict):
        msgs = list(res.update.get("messages") or [])
        for i, m in enumerate(msgs):
            if isinstance(m, ToolMessage) and m.tool_call_id == call_id:
                def rewrap(new: ToolMessage, i=i, msgs=msgs) -> Command:
                    msgs2 = [*msgs[:i], new, *msgs[i + 1:]]
                    return Command(graph=res.graph, update={**res.update, "messages": msgs2},
                                   resume=res.resume, goto=res.goto)
                return m, rewrap
    return None, lambda m: res


# ------------------------------------------------------------------ 中间件

class GateMiddleware(AgentMiddleware):
    def __init__(self, gate: GateState, *, needs_approval: Callable[[str], bool] | None = None,
                 emit: Callable[[dict], None] | None = None):
        super().__init__()
        self.gate = gate
        self._needs = needs_approval or (lambda n: False)
        self._emit = emit or (lambda e: None)

    def _deny(self, name: str, call_id: str, args: dict, gate: str, why: str, text: str) -> ToolMessage:
        self.gate.calls[call_id] = CallRecord(tool=name, ok=False, digest=why, args=args)
        self._emit({"type": "gate_reject", "gate": gate, "reason": why, "tool": name})
        return ToolMessage(content=text, name=name, tool_call_id=call_id, status="error")

    async def awrap_tool_call(self, request, handler):
        tc = request.tool_call
        name, call_id, args = tc["name"], tc.get("id") or "", tc.get("args") or {}
        why = self.gate.over_budget()
        if why and name not in EXEMPT_FROM_BUDGET:
            return self._deny(name, call_id, args, "budget", why, f"{BUDGET_MSG}（{why}）")
        is_review = name == "task" and args.get("subagent_type") == REVIEWER
        if name == "task" and not is_review:
            return self._deny(name, call_id, args, "subagent", _t('general.gates.only_the_reviewer_subagent_is_allowed'),
                              _t('general.gates.error_only_the_reviewer_subagent_may_be_called_for_pre'))
        # 要确认的工具在 ApprovalMiddleware 里（弹卡片前）就判过重复了，这里不重复拦
        if not self._needs(name) and self.gate.repeat_exceeded(name, args):
            n = self.gate.max_repeat
            return self._deny(name, call_id, args, "repeat", _t('general.gates.the_identical_call_has_already_been_made_v_times', v1=n), REPEAT_MSG.format(n=n))
        self.gate.tool_calls += 1
        self._emit({"type": "tool_call", "call_id": call_id, "tool": name,
                    "args_digest": args_digest(args), "needs_approval": self._needs(name)})
        try:
            if is_review:
                res = await asyncio.wait_for(handler(request), review_timeout())
            else:
                res = await handler(request)
        except asyncio.TimeoutError:
            res = ToolMessage(content=_t('general.gates.error_review_did_not_return_within_v_s', v1=review_timeout()), name=name,
                              tool_call_id=call_id, status="error")
        except Exception as e:  # noqa: BLE001  兜底：不让单个工具把 agent 打崩
            res = ToolMessage(content=_t('general.gates.error_tool_v_raised_v_v', v1=name, v2=type(e).__name__, v3=e)[:1500],
                              name=name, tool_call_id=call_id, status="error")
        res = text_only(res)
        msg, rewrap = _unwrap(res, call_id)
        if msg is None:
            self.gate.calls[call_id] = CallRecord(tool=name, ok=True, digest=_t('general.gates.state_update'), args=args)
            return res
        text = content_text(msg.content)
        ok = result_ok(name, msg)
        d = digest(text)
        self.gate.calls[call_id] = CallRecord(tool=name, ok=ok, digest=d, args=args)
        self.gate.note_call(name, args, ok)
        if is_review:
            # 以最近一次评审为准（文件可能改过）；空 / 报错 / 超时 → 未经评审
            reviewed, concerns = parse_concerns(text) if ok else (False, [])
            self.gate.reviewed, self.gate.concerns = reviewed, concerns
            self.gate.review_note = "" if reviewed else (d if text.strip() else _t('general.gates.review_returned_no_content'))
            self.gate.review_call = call_id
            self._emit({"type": "review", "reviewed": reviewed, "concerns": concerns})
        self._emit({"type": "tool_result", "call_id": call_id, "tool": name, "ok": ok, "digest": d})
        return rewrap(_with_call_id(msg, call_id))


class ApprovalMiddleware(HumanInTheLoopMiddleware):
    """确认（HITL）+ 防死循环兜底。全由代码判，不靠话术（10-17 真机：拒绝后换条命令再要确认，用户被问个不停）。

    弹卡片前先拦掉这些调用（不弹卡、不执行，回一句说明给模型）：
      ① 用户在本任务里拒绝过的工具；
      ② 确认次数到 GENERAL_MAX_APPROVALS；
      ③ 原样重复超过 GENERAL_MAX_REPEAT（不然用户要为同一条命令反复点批准）。
    预算用尽 / 已交付后模型还在调工具：再给 OVERRUN_GRACE 轮，之后强制结束（jump_to end）。

    ★ 已经弹过卡片的调用（asked_ids）要放行：resume 时 after_model 会整个重跑，
      不放行的话 resume 值没人收，用户的批准 / 拒绝落空。
    """

    def __init__(self, interrupt_on: dict, gate: GateState, emit: Callable[[dict], None] | None = None):
        super().__init__(interrupt_on=interrupt_on)
        self.gate = gate
        self._emit = emit or (lambda e: None)

    def _why_blocked(self, tc: dict) -> str:
        name, args = tc["name"], tc.get("args") or {}
        if name in self.gate.blocked:
            return BLOCKED_MSG.format(tool=name)
        if self.gate.approvals_asked >= self.gate.max_approvals:
            return APPROVAL_CAP_MSG.format(n=self.gate.max_approvals)
        if self.gate.repeat_exceeded(name, args):
            return REPEAT_MSG.format(n=self.gate.max_repeat)
        return ""

    def _overrun(self, last: AIMessage) -> dict | None:
        """预算用尽或已交付后还在调工具：数轮次，超过宽限就强制结束。"""
        if not (self.gate.over_budget() or self.gate.delivered is not None):
            return None
        if all(tc["name"] in EXEMPT_FROM_BUDGET for tc in last.tool_calls) and self.gate.delivered is None:
            return None                     # 预算用尽后来交付，正是我们要的
        self.gate.overrun_rounds += 1
        if self.gate.overrun_rounds <= OVERRUN_GRACE:
            return None
        why = _t('general.gates.already_delivered') if self.gate.delivered is not None else self.gate.over_budget()
        self.gate.stop_reason = _t('general.gates.v_tools_were_still_being_called_so_the_task_was', v1=why)
        self._emit({"type": "gate_reject", "gate": "force_stop", "reason": self.gate.stop_reason})
        # 这一轮的工具调用都不执行：清掉 tool_calls，直接结束
        last.tool_calls = []
        return {"messages": [last], "jump_to": "end"}

    @hook_config(can_jump_to=["end"])
    def after_model(self, state, runtime):
        msgs = state["messages"]
        last = next((m for m in reversed(msgs) if isinstance(m, AIMessage)), None) if msgs else None
        if last is None or not last.tool_calls:
            return None
        stop = self._overrun(last)
        if stop is not None:
            return stop
        drop: list[tuple[dict, str]] = []
        for tc in last.tool_calls:
            if tc["name"] in self.interrupt_on and tc.get("id") not in self.gate.asked_ids:
                why = self._why_blocked(tc)
                if why:
                    drop.append((tc, why))
        ids = {tc.get("id") for tc, _ in drop}
        auto = []
        for tc, why in drop:
            cid = tc.get("id") or ""
            self.gate.calls[cid] = CallRecord(tool=tc["name"], ok=False, digest=_t('general.gates.blocked_by_system_loop_prevention'),
                                              args=tc.get("args") or {}, rejected=True)
            self._emit({"type": "gate_reject", "gate": "loop_guard", "reason": why.split("，")[0], "tool": tc["name"]})
            auto.append(ToolMessage(content=why, name=tc["name"], tool_call_id=cid, status="error"))
        # 剩下要弹卡片的：登记一次确认（resume 重跑时它们已在 asked_ids 里，不重复计数）
        ask = [tc for tc in last.tool_calls if tc["name"] in self.interrupt_on and tc.get("id") not in ids]
        new = [tc for tc in ask if tc.get("id") not in self.gate.asked_ids]
        if new:
            self.gate.approvals_asked += 1
            self.gate.asked_ids.update(tc.get("id") for tc in new)
        if not drop:
            return super().after_model(state, runtime)
        # ★ 被拦的调用要留在 AIMessage.tool_calls 里、配一条 ToolMessage（同 HITL 的 reject）：
        #   从 tool_calls 里删掉的话，这一轮看起来"没有工具调用" → agent 直接结束（verify wd_loop 实测）
        original = list(last.tool_calls)
        last.tool_calls = [tc for tc in original if tc.get("id") not in ids]
        res = super().after_model(state, runtime)       # 剩下的照常（可能还会弹卡片）
        kept = {tc.get("id") for tc in last.tool_calls}
        last.tool_calls = [tc for tc in original if tc.get("id") in ids or tc.get("id") in kept]
        rest = res["messages"][1:] if res else []
        return {"messages": [last, *auto, *rest]}

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state, runtime):
        return self.after_model(state, runtime)


class ReviewerGuard(AgentMiddleware):
    """reviewer 子智能体只读：deepagents 给子智能体默认挂了写文件和 execute，且没有 HITL。"""

    DENY = ("write_file", "edit_file", "execute")
    # 只读但会往用户文件夹写文件的 MCP 工具（10-19 真机：评审员截图存了个 review_check.png 在用户目录里）
    DENY_SUFFIX = ("_browser_take_screenshot",)

    async def awrap_tool_call(self, request, handler):
        tc = request.tool_call
        if tc["name"] in self.DENY or tc["name"].endswith(self.DENY_SUFFIX):
            return ToolMessage(content=_t('general.gates.error_review_is_read_only_do_not_write_files_or'),
                               name=tc["name"], tool_call_id=tc.get("id") or "", status="error")
        return text_only(await handler(request))


# ------------------------------------------------------------------ 闸工具

def _ws_file(ws: Path, p: str) -> tuple[Path | None, str]:
    """交付文件路径 → 本地真实路径。只认工作目录里的：/报告/a.md、相对路径、或工作目录下的完整路径。"""
    from .backends import to_virtual
    s, err = to_virtual(str(p).strip().replace("\\", "/"), ws)
    if err:
        return None, _t('general.gates.v_is_outside_the_working_directory_do_not_list_external', v1=p)
    # 不再兼容老写法 /workspace/x：现在 / 就是用户的文件夹，里面真可能有个 workspace 子目录
    s = s.lstrip("/")
    if not s or ".." in Path(s).parts or s.startswith("."):
        return None, _t('general.gates.v_is_an_invalid_path', v1=p)
    return ws / s, ""


def make_gate_tools(gate: GateState, ws: Path, *, emit: Callable[[dict], None] | None = None) -> list:
    out = emit or (lambda e: None)
    ws = Path(ws)

    def reject(gate_name: str, prefix: str, problems: list[str]) -> str:
        reason = _t('analysis.text.semicolon').join(problems)
        out({"type": "gate_reject", "gate": gate_name, "reason": reason})
        return _t('script.sandbox_verify.v_v', v1=prefix, v2=reason)

    @tool(description=_t('general.gates.register_verification_method_how_completion_was_checked_e_g_read'))
    def record_verification(method: str, evidence_call_ids: list[str], passed: bool, note: str = "") -> str:
        """登记一次验证。method：怎么验证的（如"读回写入的文件，内容与预期一致"）；
        evidence_call_ids：作为证据的工具调用 id（工具返回末尾 〔call_id=xxx〕 里的 xxx），必须是成功的真实调用；
        passed：验证是否通过；note：补充说明。交付前必须至少有一条通过的验证。"""
        ids = [str(i).strip().strip("〔〕").removeprefix("call_id=") for i in evidence_call_ids or []]
        probs = []
        if not ids:
            probs.append(_t('general.gates.no_calls_referenced_evidence_call_ids_is_empty'))
        for i in ids:
            rec = gate.calls.get(i)
            if rec is None:
                probs.append(_t('general.gates.call_v_does_not_exist', v1=i))
            elif rec.rejected:
                probs.append(_t('general.gates.call_v_v_was_rejected_by_the_user_and_was', v1=i, v2=rec.tool))
            elif rec.tool in NOT_EVIDENCE:
                probs.append(_t('general.gates.call_v_v_is_not_an_operation_that_obtains_real', v1=i, v2=rec.tool))
            elif not rec.ok:
                probs.append(_t('general.gates.call_v_v_has_no_successful_result', v1=i, v2=rec.tool))
        if probs:
            return reject("verification", VERIFY_REJECT, probs) + _t('general.gates.this_cannot_be_used_as_evidence_reference_actual_successful_calls')
        v = {"method": str(method), "evidence": [{"call_id": i, "tool": gate.calls[i].tool,
                                                   "digest": gate.calls[i].digest[:300]} for i in ids],
             "passed": bool(passed), "note": str(note or "")}
        gate.verifications.append(v)
        out({"type": "verification", **v})
        return (_t('general.gates.verification_recorded_passed') if passed else
                _t('general.gates.verification_recorded_failed_failed_verification_does_not_meet_delivery_requirements'))

    @tool(description=_t('general.gates.deliver_results_files_delivery_paths_inside_the_working_directory_e'))
    def submit_deliverable(files: list[str], summary: str) -> str:
        """交付。files：交付的文件（工作目录里的路径，如 /报告/汇总.md；没有新文件时可以为空列表）；
        summary：给用户的总结（做了什么、产物在哪、哪些没做成及原因）。
        必须先有至少一条通过的验证记录。"""
        probs = []
        if not gate.passed_verifications():
            probs.append(_t('general.gates.no_passed_verification_record_use_record_verification_to_reference_real'))
        real = []
        for p in files or []:
            lp, err = _ws_file(ws, p)
            if err:
                probs.append(err)
            elif not lp.is_file():
                probs.append(_t('general.gates.file_v_does_not_exist', v1=p))
            elif lp.stat().st_size == 0:
                probs.append(_t('general.gates.file_v_is_empty', v1=p))
            else:
                real.append(lp.relative_to(ws).as_posix())
        if probs:
            return reject("deliver", DELIVER_REJECT, probs)
        gate.delivered = {"files": real, "summary": str(summary), "at": time.time()}
        # 闸放行。最终交付记录是 runner.finish 发的 deliverable，两者别同名
        out({"type": "submitted", "files": real, "reviewed": gate.reviewed})
        note = "" if gate.reviewed else _t('general.gates.this_task_was_not_reviewed_the_delivery_record_will_state')
        return _t('general.gates.delivered_v_files_v_finish_with_a_brief_english_summary', v1=len(real), v2=note)

    return [record_verification, submit_deliverable]


# ------------------------------------------------------------------ 交付记录

_CHANGES = ("write_file", "edit_file", "execute")


def changed_after_review(gate: GateState, needs_approval: Callable[[str], bool] = lambda n: False) -> list[str]:
    """评审之后又成功执行的改动类调用。非空 → 疑点针对的是旧版本（G3 真机：模型照疑点改了文件）。"""
    if not gate.review_call:
        return []
    ids = list(gate.calls)
    after = ids[ids.index(gate.review_call) + 1:] if gate.review_call in ids else []
    return [gate.calls[i].tool for i in after
            if gate.calls[i].ok and (gate.calls[i].tool in _CHANGES or needs_approval(gate.calls[i].tool))]


def build_record(gate: GateState, *, thread_id: str, task: str, final_text: str, ws: Path,
                 rejected: list[str], needs_approval: Callable[[str], bool] = lambda n: False) -> dict:
    d = gate.delivered
    stale = changed_after_review(gate, needs_approval)
    return {
        "thread_id": thread_id, "task": task,
        "delivered": d is not None,
        "files": (d or {}).get("files", []),
        "summary": (d or {}).get("summary") or final_text,
        "final_text": final_text,
        "verifications": gate.verifications,
        "verified": bool(gate.passed_verifications()),
        "reviewed": gate.reviewed,
        "review_note": "" if gate.reviewed else (gate.review_note or _t('general.gates.this_task_was_not_reviewed')),
        "concerns": gate.concerns,
        # 评审后又改过产物：疑点可能已处理，也可能引入新问题，都没被再评审过
        "changed_after_review": stale,
        "stop_reason": gate.stop_reason,
        "approvals_asked": gate.approvals_asked,
        "rejected": rejected,
        "tool_calls": gate.tool_calls,
        "calls_ok": sum(1 for c in gate.calls.values() if c.ok),
        "calls_failed": sum(1 for c in gate.calls.values() if not c.ok and not c.rejected),
        "seconds": round(gate.elapsed(), 1),
        "waited_seconds": round(gate.paused_secs, 1),
        # 不再列整个目录的文件：用户选的文件夹可能有成千上万个文件
        "work_dir": Path(ws).resolve().as_posix(),
        "calls": {k: asdict(v) for k, v in gate.calls.items()},
    }
