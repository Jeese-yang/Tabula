"""MCP 工坊 HTTP（任务书第四节）。

★ 文件名不能叫 http.py：_fake_server.py 等按文件路径启动的 stdio MCP 会把本目录放进 sys.path[0]，
  http.py 遮住标准库 http → starlette 导入失败、子进程起不来（G5 实测）。
照 cli.py 包一层，写盘只经 apply_mcp_command。

前端三步：POST /mcp-servers（新增）→ 立即 POST /mcp-servers/{name}/verify（SSE）→ POST …/activate。

★ 安全：新增 = 让后端以后去**执行一条本机命令**（stdio MCP），还会把凭证写进 .env。
  后端 CORS 是 "*"，任何网页都能发请求 → 全部接口复用设置页的来源校验
  （只接受 127.0.0.1 / localhost 页面或无 Origin 的本机调用）。后端只监听 127.0.0.1。
  凭证不回显：GET 只返回键名和"填没填"。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import json
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger
from sse_starlette.sse import EventSourceResponse

from ..infra.settings_http import _forbidden, _origin_ok
from .models import check_name, parse_import
from .registry import activation_problems, apply_mcp_command, get_entry, load_registry, skill_path

mcp_router = APIRouter(tags=["mcp-servers"])

_MAX_BODY = 256_000
# 同一个 server 同时只能有一次验证在跑（两次并发会互相覆盖注册表结果）
_verifying: set[str] = set()


def _summary(e: dict) -> dict:
    tools = e.get("tools") or []
    keys = list(e.get("env_keys") or []) + list((e.get("headers") or {}).values())
    return {
        "name": e["name"], "transport": e.get("transport"),
        "command": " ".join([e.get("command") or "", *(e.get("args") or [])]).strip()
        if e.get("transport") == "stdio" else "",
        "url": e.get("url") or "",
        "enabled": bool(e.get("enabled")), "status": e.get("status"), "reason": e.get("reason") or "",
        "auto_disabled_reason": e.get("auto_disabled_reason") or "",
        "tools_total": len(tools),
        "tools_ok": sum(1 for t in tools if (t.get("trial") or {}).get("ok") is True),
        "tools_write": sum(1 for t in tools if t.get("risk") == "write"),
        "unverified": [t["name"] for t in tools if (t.get("trial") or {}).get("ok") is not True],
        "credentials": [{"key": k, "filled": bool(os.getenv(k, "").strip())} for k in keys],
        "can_activate": not e.get("enabled") and e.get("status") in ("ok", "degraded"),
        "registered_at": e.get("registered_at") or "",
        "last_probe": e.get("last_probe") or {},
        "verifying": e["name"] in _verifying,
    }


def _err(code: int, error: str, msg: str, **kw) -> JSONResponse:
    return JSONResponse(status_code=code, content={"ok": False, "error": error, "reason": msg, **kw})


def _registry_or_500():
    try:
        return load_registry(), None
    except RuntimeError as e:   # 注册表解析失败：不能当空表
        return None, _err(500, "registry_broken", str(e))


@mcp_router.get("/mcp-servers")
async def list_mcp_servers(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    entries, err = _registry_or_500()
    if err:
        return err
    return {"servers": [_summary(e) for e in entries]}


@mcp_router.get("/mcp-servers/{name}")
async def get_mcp_server(name: str, request: Request):
    if not _origin_ok(request):
        return _forbidden()
    if check_name(name):
        return _err(400, "bad_name", check_name(name))
    e = get_entry(name)
    if e is None:
        return _err(404, "not_found", _t('mcpstudio.registry.mcp_server_not_found'))
    sp = skill_path(name)
    tools = [{k: t.get(k) for k in ("name", "description", "risk", "required", "trial")}
             for t in e.get("tools") or []]
    return {**_summary(e), "tools": tools,
            "activation_problems": activation_problems(e) if not e.get("enabled") else [],
            "skill_md": sp.read_text(encoding="utf-8") if sp.is_file() else ""}


@mcp_router.post("/mcp-servers")
async def add_mcp_servers(request: Request):
    """新增：body 是 mpc.json 形态 / 省略外层 / 单个表单，三种都行。同步返回，不验证。

    返回 {added:[{name, replaced, placeholders}], failed:[{name, reason}]}。
    前端拿到后对 added 里每个立即调 /verify。
    """
    if not _origin_ok(request):
        return _forbidden()
    raw = await request.body()
    if len(raw) > _MAX_BODY:
        return _err(400, "too_large", _t('mcpstudio.routes.configuration_exceeds_256_kb'))
    try:
        payload = json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        return _err(400, "bad_json", _t('mcpstudio.routes.invalid_json', p0=e))
    _, err = _registry_or_500()
    if err:
        return err
    added, failed = [], []
    for d in parse_import(payload):
        if d.get("name") in _verifying:
            failed.append({"name": d["name"], "reason": _t('mcpstudio.routes.verification_is_in_progress_wait_before_changing_configuration')})
            continue
        r = apply_mcp_command({"action": "add", "draft": d})
        if r["ok"]:
            added.append({"name": r["name"], "replaced": r.get("replaced", False),
                          "placeholders": r.get("placeholders", [])})
        else:
            failed.append({"name": d.get("name") or d.get("raw_key") or "", "reason": r.get("reason", "")})
    code = 200 if added else 400
    return JSONResponse(status_code=code, content={"ok": bool(added), "added": added, "failed": failed})


@mcp_router.post("/mcp-servers/{name}/verify")
async def verify_mcp_server(name: str, request: Request):
    """自动验证 / 重新验证。SSE：mcp_step / mcp_trial / mcp_verified，最后 done。"""
    if not _origin_ok(request):
        return _forbidden()
    if check_name(name):
        return _err(400, "bad_name", check_name(name))
    if get_entry(name) is None:
        return _err(404, "not_found", _t('mcpstudio.registry.mcp_server_not_found'))
    if name in _verifying:
        return _err(409, "busy", _t('mcpstudio.routes.this_mcp_server_is_being_verified'))
    _verifying.add(name)

    from .agents import create_planner, create_prose_writer
    from .verify_flow import verify_server
    b, k, m = os.getenv("BASE_URL", ""), os.getenv("API_KEY", ""), os.getenv("MODEL_NAME", "")
    # 没配模型也能验：无参工具照样试调，有参工具标"规划没有完成"，skill 文字走兜底
    planner = create_planner(b, k, m) if (k and m) else None
    prose = create_prose_writer(b, k, m) if (k and m) else None
    q: asyncio.Queue = asyncio.Queue()

    async def worker():
        try:
            res = await verify_server(name, planner=planner, prose_writer=prose, emit=q.put_nowait)
            q.put_nowait({"type": "_done", "result": res})
        except Exception as e:  # noqa: BLE001
            logger.warning(f"mcp verify {name} 异常：{e}")
            q.put_nowait({"type": "error", "error": f"{type(e).__name__}: {e}"})
            q.put_nowait({"type": "_done", "result": None})
        finally:
            _verifying.discard(name)

    async def gen():
        # 验证跑在独立 task 里：前端断开 SSE 也会跑完并写回注册表（不留 pending 半截状态）
        task = asyncio.create_task(worker())
        _ = task
        yield {"event": "metadata", "data": json.dumps({"name": name, "llm": bool(planner)}, ensure_ascii=False)}
        while True:
            ev = await q.get()
            if ev["type"] == "_done":
                yield {"event": "done", "data": json.dumps(
                    {"name": name, "result": ev["result"]}, ensure_ascii=False, default=str)}
                return
            yield {"event": ev["type"], "data": json.dumps(ev, ensure_ascii=False, default=str)}

    return EventSourceResponse(gen())


@mcp_router.post("/mcp-servers/{name}/activate")
async def activate_mcp_server(name: str, request: Request):
    if not _origin_ok(request):
        return _forbidden()
    if name in _verifying:
        return _err(409, "busy", _t('mcpstudio.routes.this_mcp_server_is_being_verified'))
    r = apply_mcp_command({"action": "activate", "name": name})
    if r["ok"]:
        return {"ok": True, "server": _summary(get_entry(name))}
    code = {"not_found": 404, "gate": 409}.get(r.get("error"), 400)
    return JSONResponse(status_code=code, content=r)


@mcp_router.post("/mcp-servers/{name}/deactivate")
async def deactivate_mcp_server(name: str, request: Request):
    if not _origin_ok(request):
        return _forbidden()
    r = apply_mcp_command({"action": "deactivate", "name": name})
    if r["ok"]:
        return {"ok": True, "server": _summary(get_entry(name))}
    return JSONResponse(status_code=404 if r.get("error") == "not_found" else 400, content=r)


@mcp_router.delete("/mcp-servers/{name}")
async def delete_mcp_server(name: str, request: Request):
    """删条目和 skill。.env 里的凭证不删，返回残留键名让前端提示用户。"""
    if not _origin_ok(request):
        return _forbidden()
    if name in _verifying:
        return _err(409, "busy", _t('mcpstudio.routes.this_mcp_server_is_being_verified'))
    r = apply_mcp_command({"action": "delete", "name": name})
    if r["ok"]:
        return r
    return JSONResponse(status_code=404 if r.get("error") == "not_found" else 400, content=r)
