"""验证流程：connect → list_tools → classify_risk → plan_trials → run_trials
              → skill_write → skill_validate → commit。方案第四节。

为什么是固定顺序的 async 函数而不是 LangGraph 图：
  - 连接要跨"列工具 → 无参试调 → LLM 编参 → 有参试调"保持打开，图节点之间传不了活连接；
  - 没有 interrupt（用户 10-11 定：验证完入表停用，激活另按按钮），checkpoint 用不上。
顺序仍是写死的，每一步发一个事件，前端照样能画时间线。

结果只经 apply_mcp_command(action=result) 写盘。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

from typing import Awaitable, Callable

from loguru import logger

from .models import classify_status
from .risk import TRIABLE
from .probe import run_probe
from .registry import apply_mcp_command, get_entry
from .skill_build import build_skill_md
from .skill_check import check_skill

Emit = Callable[[dict], None]
ProseWriter = Callable[[dict, list[dict]], Awaitable[dict | None]]


async def verify_server(name: str, *, planner=None, prose_writer: ProseWriter | None = None,
                        emit: Emit | None = None, commit: bool = True) -> dict:
    """跑一遍验证并写回。返回 {status, reason, diff, auto_disabled, tools_ok, tools_failed,
    tools_skipped, prose_ok, skill_errors}。
    """
    out = emit or (lambda e: None)

    def step(s: str, status: str, detail: str = "") -> None:
        out({"type": "mcp_step", "name": name, "step": s, "status": status, "detail": detail})

    entry = get_entry(name)
    if entry is None:
        return {"status": "failed", "reason": _t('mcpstudio.registry.mcp_server_not_found')}

    step("connect", "running")

    def on_probe(ev: dict) -> None:
        if ev.get("step") == "trial":
            out({"type": "mcp_trial", "name": name, **{k: v for k, v in ev.items() if k != "step"}})
        else:
            step(ev["step"], ev["status"], ev.get("detail", ""))

    probe = await run_probe(entry, planner=planner, on_event=on_probe)
    if not probe.get("ok"):
        step("connect", "fail", probe.get("error", ""))
        return _commit(name, probe, "", "failed", probe.get("error", _t('mcpstudio.verify_flow.connection_failed')), commit, out,
                       extra={"prose_ok": None, "skill_errors": []})
    tools = probe["tools"]
    step("classify_risk", "ok", _risk_summary(tools))
    step("run_trials", "ok", _trial_summary(tools) + (f"；{probe['plan_note']}" if probe.get("plan_note") else ""))

    # skill：先用 LLM 文字；校验不过换代码兜底文字再来一次（最多 2 次）
    step("skill_write", "running")
    prose = None
    if prose_writer is not None and any(t["trial"].get("ok") for t in tools):
        prose = await prose_writer(entry, tools)
    prose_ok = prose is not None
    md, errs = "", []
    for attempt, p in enumerate((prose, None) if prose is not None else (None,)):
        md = build_skill_md(name, entry, tools, p)
        errs = check_skill(md, name, tools)
        if not errs:
            break
        logger.warning(f"mcp skill_validate {name} 第{attempt + 1}次不过: {errs}")
        if p is not None:
            prose_ok = False
    step("skill_validate", "fail" if errs else "ok", "；".join(errs[:3]))

    status, reason = classify_status(
        [{"tried": t["trial"].get("tried", False), "ok": t["trial"].get("ok"),
          "triable": t["risk"] in TRIABLE} for t in tools],
        skill_ok=not errs)
    if not prose_ok and status != "failed":
        # 说明文字是兜底的不影响能不能用，但要如实说
        reason = "；".join(x for x in (reason, _t('mcpstudio.verify_flow.skill_prose_uses_the_system_fallback_not_generated_by_the_llm')) if x)
    return _commit(name, probe, md, status, reason,
                   commit, out, extra={"prose_ok": prose_ok, "skill_errors": errs})


def _commit(name, probe, md, status, reason, commit, out, extra) -> dict:
    tools = probe.get("tools") or []
    summary = {
        "status": status, "reason": reason,
        "tools_ok": sum(1 for t in tools if t["trial"].get("ok") is True),
        "tools_failed": sum(1 for t in tools if t["trial"].get("tried") and t["trial"].get("ok") is not True),
        "tools_skipped": sum(1 for t in tools if not t["trial"].get("tried")),
        "diff": {}, "auto_disabled": False, **extra,
    }
    if commit:
        res = apply_mcp_command({"action": "result", "name": name, "probe": probe,
                                 "skill_md": md, "status": status, "reason": reason})
        if not res.get("ok"):
            summary.update({"status": "failed", "reason": _t('mcpstudio.verify_flow.failed_to_update_registry', p0=res.get('reason'))})
        else:
            summary.update({"diff": res.get("diff") or {}, "auto_disabled": res.get("auto_disabled", False)})
    out({"type": "mcp_verified", "name": name, **summary})
    return summary


def _risk_summary(tools: list[dict]) -> str:
    c: dict[str, int] = {}
    for t in tools:
        c[t["risk"]] = c.get(t["risk"], 0) + 1
    return "，".join(f"{k} {v}" for k, v in sorted(c.items()))


def _trial_summary(tools: list[dict]) -> str:
    ok = sum(1 for t in tools if t["trial"].get("ok") is True)
    tried = sum(1 for t in tools if t["trial"].get("tried"))
    return _t('mcpstudio.verify_flow.tested_succeeded_not_tested', p0=tried, p1=ok, p2=len(tools) - tried)
