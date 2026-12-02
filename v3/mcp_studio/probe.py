"""连接 MCP server：列工具 + 试调。纯 IO，不碰注册表。方案 4.1-4.2。

为什么不用 langchain_mcp_adapters 的 MultiServerMCPClient：
  - 它不暴露 errlog，stdio 子进程的 stderr 直接打到后端控制台，失败原因拿不到；
  - 一次验证要在同一个连接里先调无参工具、再让 LLM 编参、再调有参工具。
所以这里直接用 mcp SDK 的 ClientSession。智能体运行时仍走 adapters。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import json
import os
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, AsyncIterator, Awaitable, Callable

from loguru import logger
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from .places import expand_args
from .risk import TRIABLE, classify


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, "") or default)
    except ValueError:
        return default


def connect_timeout() -> float:
    # npx / uvx 首次启动要下载包（G0 实测 8.5s / 6.6s），给足余量
    return _env_float("MCP_CONNECT_TIMEOUT", 60.0)


def trial_timeout() -> float:
    return _env_float("MCP_TRIAL_TIMEOUT", 15.0)


def max_trials() -> int:
    return int(_env_float("MCP_MAX_TRIALS", 12))


def allow_stdio() -> bool:
    return (os.getenv("MCP_ALLOW_STDIO", "true") or "true").strip().lower() not in ("0", "false", "no", "off")


class ProbeError(Exception):
    """连接 / 列工具阶段的失败，message 是给用户看的人话。"""


# stderr 里这些行是噪声（G0：node 21 报一堆 EBADENGINE），不进失败原因
_NOISE = ("EBADENGINE", "npm WARN", "npm notice", "Downloading ", "Downloaded ", "Installed ")


def _stderr_tail(f, n: int = 6) -> str:
    try:
        f.flush()
        f.seek(0)
        lines = [ln.rstrip() for ln in f.read().splitlines()]
    except Exception:  # noqa: BLE001
        return ""
    lines = [ln for ln in lines if ln.strip() and not any(k in ln for k in _NOISE)]
    return "\n".join(lines[-n:])


def _leaf_error(e: BaseException) -> BaseException:
    # anyio 任务组把异常包成 ExceptionGroup，真原因在叶子上
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def resolve_secrets(entry: dict) -> tuple[dict[str, str], list[str]]:
    """从当前环境取 entry 需要的凭证。返回 ({env_key: value}, 缺失的键)。"""
    keys = list(entry.get("env_keys") or []) + list((entry.get("headers") or {}).values())
    vals, missing = {}, []
    for k in keys:
        v = os.getenv(k, "")
        if v.strip():
            vals[k] = v
        else:
            missing.append(k)
    return vals, missing


@asynccontextmanager
async def open_session(entry: dict, errlog) -> AsyncIterator[ClientSession]:
    secrets, _ = resolve_secrets(entry)
    transport = entry.get("transport", "stdio")
    scratch = None
    if transport == "stdio":
        cwd = entry.get("cwd") or None
        if cwd is None:
            # 浏览器类 server 会往 cwd 写快照 / 截图（10-19 Playwright：验证一次就在后端目录留下
            # .playwright-mcp/）→ 验证时给它一个用完即删的临时目录
            from ..general_agents.mcp_tools import is_stateful
            if is_stateful(entry):
                scratch = tempfile.mkdtemp(prefix="mcp_probe_")
                cwd = scratch
        params = StdioServerParameters(
            command=entry["command"], args=expand_args(entry.get("args") or []),
            env={k: secrets[k] for k in entry.get("env_keys") or [] if k in secrets} or None,
            cwd=cwd,
        )
        ctx = stdio_client(params, errlog=errlog)
    else:
        headers = {h: secrets[k] for h, k in (entry.get("headers") or {}).items() if k in secrets}
        if transport == "sse":
            ctx = sse_client(entry["url"], headers=headers or None)
        else:
            ctx = streamablehttp_client(entry["url"], headers=headers or None)
    try:
        async with ctx as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)


def preflight(entry: dict) -> str:
    """不连接就能判的失败。返回空串 = 可以去连。"""
    if entry.get("transport", "stdio") == "stdio":
        if not allow_stdio():
            return _t('mcpstudio.probe.local_process_stdio_mcp_is_disabled_mcp_allow_stdio_false')
        cmd = entry.get("command", "")
        if not shutil.which(cmd):
            hint = {"npx": "需要先安装 Node.js", "node": _t('mcpstudio.probe.install_node_js_first'),
                    "uvx": "需要先安装 uv", "uv": _t('mcpstudio.probe.install_uv_first')}.get(cmd.lower(), "")
            return _t('mcpstudio.probe.command_not_found_on_this_computer', p0=cmd) + (f"（{hint}）" if hint else "")
    _, missing = resolve_secrets(entry)
    if missing:
        return _t('mcpstudio.probe.credentials_missing_enter_them_in_configuration_settings', p0=', '.join(missing))
    return ""


def tool_text(result: Any) -> str:
    """CallToolResult → 纯文本（只取 text 块，其他类型记个占位）。"""
    parts = []
    for c in getattr(result, "content", None) or []:
        t = getattr(c, "text", None)
        parts.append(t if isinstance(t, str) else f"[{getattr(c, 'type', 'content')}]")
    sc = getattr(result, "structuredContent", None)
    if not parts and sc:
        parts.append(json.dumps(sc, ensure_ascii=False))
    return "\n".join(parts)


def digest(text: str, head: int = 400, tail: int = 150) -> str:
    """头尾都留（只取头部会丢掉结论 / 报错，见 review_evidence_gap）。"""
    text = text or ""
    if len(text) <= head + tail + 20:
        return text
    return _t('mcpstudio.probe.characters_omitted', p0=text[:head], p1=len(text) - head - tail, p2=text[-tail:])


Planner = Callable[[dict, list[dict], list[dict]], Awaitable[dict[str, dict] | None]]


async def run_probe(entry: dict, *, planner: Planner | None = None,
                    on_event: Callable[[dict], None] | None = None) -> dict:
    """连接 → 列工具 → 分级 → 试调无参读工具 → planner 编参 → 试调有参读工具。

    返回：{"ok": bool, "error": str, "tools": [...], "plan_note": str, "latency_ms": int}
      tools 项：{name, description, risk, required, input_schema,
                 trial: {tried, ok, args, latency_ms, error, result_digest, skip_reason}}
    ok=False 只表示连接 / 列工具失败；试调失败不算，由 classify_status 判。
    """
    emit = on_event or (lambda e: None)
    err = preflight(entry)
    if err:
        return {"ok": False, "error": err, "tools": []}

    t0 = time.time()
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as errlog:
        try:
            return await asyncio.wait_for(
                _probe_inner(entry, errlog, planner, emit, t0),
                timeout=connect_timeout() + trial_timeout() * (max_trials() + 1) + 60,
            )
        except ProbeError as e:
            tail = _stderr_tail(errlog)
            return {"ok": False, "error": str(e) + (_t('mcpstudio.probe.process_output', p0=tail) if tail else ""), "tools": []}
        except BaseException as e:  # noqa: BLE001 —— 子进程起不来时 SDK 抛的类型很杂
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            leaf = _leaf_error(e)
            tail = _stderr_tail(errlog)
            msg = (_t('mcpstudio.probe.overall_verification_timeout') if isinstance(leaf, (asyncio.TimeoutError, TimeoutError))
                   else _t('mcpstudio.probe.connection_failed', p0=type(leaf).__name__, p1=leaf))
            logger.warning(f"mcp probe {entry.get('name')}: {msg}")
            return {"ok": False, "error": msg + (_t('mcpstudio.probe.process_output', p0=tail) if tail else ""), "tools": []}


async def _probe_inner(entry, errlog, planner, emit, t0) -> dict:
    async with open_session_timed(entry, errlog) as session:
        emit({"step": "connect", "status": "ok", "detail": f"{int((time.time() - t0) * 1000)}ms"})
        try:
            listed = await asyncio.wait_for(session.list_tools(), timeout=connect_timeout())
        except asyncio.TimeoutError as e:
            raise ProbeError(_t('mcpstudio.probe.timed_out_listing_tools')) from e
        tools = []
        for tl in listed.tools:
            schema = tl.inputSchema or {}
            tools.append({
                "name": tl.name,
                "description": (tl.description or "").strip()[:600],
                "risk": classify(tl.name, tl.annotations),
                "required": list(schema.get("required") or []),
                "input_schema": schema,
                "trial": {"tried": False},
            })
        if not tools:
            raise ProbeError(_t('mcpstudio.probe.server_provided_no_tools'))
        emit({"step": "list_tools", "status": "ok", "detail": _t('mcpstudio.probe.tools', p0=len(tools))})

        triable = [t for t in tools if t["risk"] in TRIABLE]
        for t in tools:
            if t["risk"] not in TRIABLE:
                t["trial"]["skip_reason"] = _t('mcpstudio.probe.write_or_unknown_risk_tools_are_not_tested_during_registration')
        budget = max_trials()

        # 第一轮：无必填参数的读工具直接调。它们的输出（允许目录、仓库状态…）
        # 交给 planner 当上下文，有参工具的入参才编得对。
        noarg = [t for t in triable if not t["required"]][:budget]
        for t in noarg:
            await _trial(session, t, {}, emit)
        budget -= len(noarg)

        # 有参工具分两轮编参：第二轮带上第一轮的返回（列目录拿到真实文件名，读文件才编得对）
        # 有参工具最多三轮编参，每轮都带上已调通工具的返回当上下文
        # （列目录拿到真实文件名，读文件才编得对）。
        # 调过但失败的工具可以带着上次的入参和报错重编一次 —— G1 真机：第一轮把目录当文件
        # 喂给 read_file 得 EISDIR，这是编参错了，不是工具坏了。
        plan_note = ""
        pending = [t for t in triable if t["required"]]
        retried: set[str] = set()
        for rnd in range(3):
            batch = []
            for t in pending:
                tr = t["trial"]
                if not tr.get("tried"):
                    batch.append(t)
                elif tr.get("ok") is not True and t["name"] not in retried and rnd > 0:
                    batch.append(t)
            if not batch or budget <= 0 or planner is None:
                break
            batch = batch[:budget]
            ctx = [t for t in tools if t["trial"].get("ok")]
            try:
                plan = await planner(entry, batch, ctx)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"mcp plan_trials 第{rnd + 1}轮失败: {e}")
                plan = None
            if plan is None:
                plan_note = _t('mcpstudio.probe.trial_argument_planning_did_not_complete_no_llm_result_some_parameterized_tools_were_')
                for t in batch:
                    if not t["trial"].get("tried"):
                        t["trial"]["skip_reason"] = _t('mcpstudio.probe.trial_argument_planning_did_not_complete')
                break
            for t in batch:
                was_failed = t["trial"].get("tried")
                args = plan.get(t["name"])
                if args is None:
                    if not was_failed:
                        t["trial"]["skip_reason"] = _t('mcpstudio.probe.could_not_construct_trial_arguments')
                    continue
                bad = schema_error(t["input_schema"], args)
                if bad:
                    if not was_failed:
                        t["trial"]["skip_reason"] = _t('mcpstudio.probe.planned_arguments_violate_the_schema', p0=bad)
                    continue
                if was_failed:
                    if args == t["trial"].get("args"):
                        continue  # 同样的入参再调一遍没有意义
                    retried.add(t["name"])
                    t["trial"] = {"tried": False, "previous": {
                        "args": t["trial"].get("args"), "error": t["trial"].get("error", "")}}
                t["trial"].pop("skip_reason", None)
                await _trial(session, t, args, emit)
                budget -= 1
        if planner is None:
            for t in pending:
                t["trial"].setdefault("skip_reason", _t('mcpstudio.probe.trial_argument_planner_is_not_configured'))
        for t in triable:
            if not t["trial"].get("tried") and "skip_reason" not in t["trial"]:
                t["trial"]["skip_reason"] = _t('mcpstudio.probe.exceeded_the_trial_limit_of', p0=max_trials())
        return {"ok": True, "error": "", "tools": tools, "plan_note": plan_note,
                "latency_ms": int((time.time() - t0) * 1000)}


@asynccontextmanager
async def open_session_timed(entry, errlog):
    """open_session 加连接超时。超时 / 起不来 → ProbeError。"""
    cm = open_session(entry, errlog)
    try:
        session = await asyncio.wait_for(cm.__aenter__(), timeout=connect_timeout())
    except asyncio.TimeoutError as e:
        first = entry.get("transport") == "stdio" and entry.get("command") in ("npx", "uvx")
        raise ProbeError(_t('mcpstudio.probe.connection_timeout_s', p0=connect_timeout())
                         + (_t('mcpstudio.probe.the_first_launch_may_be_downloading_packages_try_verify_again_shortly') if first else "")) from e
    try:
        yield session
    finally:
        try:
            await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=10)
        except BaseException:  # noqa: BLE001 —— 关不掉也不能把结果吞了
            pass


async def _trial(session: ClientSession, tool: dict, args: dict, emit) -> None:
    t0 = time.time()
    tr = tool["trial"]
    tr.update({"tried": True, "args": args})
    try:
        res = await session.call_tool(tool["name"], args,
                                      read_timeout_seconds=timedelta(seconds=trial_timeout()))
        text = tool_text(res)
        if res.isError:
            tr.update({"ok": False, "error": digest(text, 300, 100) or _t('mcpstudio.probe.tool_returned_iserror')})
        elif not text.strip():
            # 无结果不成闸：空返回不能当"这个工具能用"的证据
            tr.update({"ok": False, "error": _t('mcpstudio.probe.empty_result_cannot_establish_usability')})
        else:
            tr.update({"ok": True, "result_digest": digest(text)})
    except BaseException as e:  # noqa: BLE001
        if isinstance(e, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        leaf = _leaf_error(e)
        tr.update({"ok": False, "error": f"{type(leaf).__name__}: {leaf}"[:400]})
    tr["latency_ms"] = int((time.time() - t0) * 1000)
    emit({"step": "trial", "tool": tool["name"], "risk": tool["risk"], "ok": tr["ok"],
          "latency_ms": tr["latency_ms"], "error": tr.get("error", "")})


def schema_error(schema: dict, args: Any) -> str:
    if not isinstance(args, dict):
        return _t('mcpstudio.probe.arguments_are_not_an_object')
    try:
        import jsonschema
        jsonschema.validate(args, schema or {"type": "object"})
    except Exception as e:  # noqa: BLE001
        return str(getattr(e, "message", e))[:200]
    return ""
