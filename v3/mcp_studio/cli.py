"""命令行注册（G1 真机 / 接口做好之前的手动入口）。三步与前端按钮一一对应。

    python -m v3.mcp_studio.cli add <mpc.json 或 json 串>   新增（并自动验证）
    python -m v3.mcp_studio.cli verify <name>                重新验证
    python -m v3.mcp_studio.cli activate <name>              激活
    python -m v3.mcp_studio.cli deactivate <name>
    python -m v3.mcp_studio.cli list
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def _print_event(ev: dict) -> None:
    t = ev.get("type")
    if t == "mcp_step":
        print(f"  [{ev['step']:>14}] {ev['status']:<7} {ev.get('detail', '')}")
    elif t == "mcp_trial":
        mark = "✓" if ev["ok"] else "✗"
        print(f"    {mark} {ev['tool']:<30} {ev['risk']:<10} {ev['latency_ms']}ms {ev.get('error', '')[:120]}")
    elif t == "mcp_verified":
        print(_t('mcpstudio.cli.succeeded_failed_not_tested', p0=ev['status'], p1=ev['tools_ok'], p2=ev['tools_failed'], p3=ev['tools_skipped'], p4=ev.get('reason', '')) + (f"  diff={ev['diff']}" if ev.get("diff") else ""))


async def _verify(name: str) -> dict:
    from .agents import create_planner, create_prose_writer
    from .verify_flow import verify_server
    b, k, m = os.getenv("BASE_URL", ""), os.getenv("API_KEY", ""), os.getenv("MODEL_NAME", "")
    print(_t('mcpstudio.cli.verify', p0=name))
    return await verify_server(name, planner=create_planner(b, k, m),
                               prose_writer=create_prose_writer(b, k, m), emit=_print_event)


def main(argv: list[str]) -> int:
    from ..infra.env_file import env_path
    load_dotenv(env_path())
    from .models import parse_import
    from .registry import apply_mcp_command, load_registry, registry_path

    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "add":
        src = rest[0]
        payload = json.loads(Path(src).read_text(encoding="utf-8") if Path(src).is_file() else src)
        names = []
        for d in parse_import(payload):
            r = apply_mcp_command({"action": "add", "draft": d})
            print(_t('mcpstudio.cli.add', p0=d.get('name') or d.get('raw_key'))
                  + ("ok" + (_t('mcpstudio.cli.replaced_old_configuration') if r.get("replaced") else "")
                     + (_t('mcpstudio.cli.placeholder_credentials_not_written', p0=r['placeholders']) if r.get("placeholders") else "")
                     if r["ok"] else _t('mcpstudio.cli.failed', p0=r['reason'])))
            if r["ok"]:
                names.append(d["name"])
        for n in names:
            asyncio.run(_verify(n))
        return 0
    if cmd == "verify":
        asyncio.run(_verify(rest[0]))
        return 0
    if cmd in ("activate", "deactivate"):
        r = apply_mcp_command({"action": cmd, "name": rest[0]})
        print((_t('general.routes.completed') if r["ok"] else _t('mcpstudio.cli.rejected', p0=r['reason'])))
        return 0 if r["ok"] else 1
    if cmd == "list":
        print(_t('mcpstudio.cli.registry', p0=registry_path()))
        for e in load_registry():
            tools = e.get("tools") or []
            ok = sum(1 for t in tools if (t.get("trial") or {}).get("ok"))
            print(_t('mcpstudio.cli.tools_successful_trials', p0=e['name'], p1=e['status'], p2=_t('mcpstudio.cli.activated') if e['enabled'] else _t('mcpstudio.cli.disabled'), p3=len(tools), p4=ok, p5=e.get('reason', '')))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
