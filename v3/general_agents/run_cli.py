"""命令行驱动（任务书 3.7）。本期不接主智能体，只用它测。

    PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.general_agents.run_cli "任务" \
        [--dir 工作目录] [--file 路径] [--shell local|off] [--auto approve|reject] [--session 会话id]
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
import uuid

from dotenv import load_dotenv

from . import memory
from .agent import create_general_agent
from .backends import check_work_dir
from .config import SHELL_CHOICES, task_dir
from .gates import args_digest
from .runner import drive, save_record


def _print(ev: dict) -> None:
    t = ev.get("type")
    if t == "tool_call":
        mark = _t('general.run_cli.approval_required') if ev.get("needs_approval") else ""
        print(f"  [call] {ev['tool']}{mark} {ev['args_digest'][:160]}")
    elif t == "tool_result":
        d = ev["digest"].replace("\n", " ⏎ ")
        print(f"  [res ] {ev['tool']} {'ok' if ev['ok'] else 'FAIL'}: {d[:160]}")
    elif t == "todos":
        print("  [todo] " + " | ".join(f"{x.get('status', '')[:4]}:{x.get('content', '')[:30]}" for x in ev["todos"]))
    elif t == "ai":
        print(f"  [ai  ] {ev['text'][:600]}")
    elif t == "interrupt":
        print(_t('general.run_cli.approval_v_v', v1=ev['tool'], v2=args_digest(ev['args'], 400)))
    elif t == "deliverable" and "thread_id" in ev:
        return
    else:
        print(f"  [{t}] {json.dumps({k: v for k, v in ev.items() if k != 'type'}, ensure_ascii=False)[:300]}")


async def run(task: str, *, file: str | None, shell: str | None, auto: str | None, session: str = "",
              work_dir: str = "") -> dict:
    load_dotenv(os.getenv("V3_ENV_FILE") or ".env")
    root = None
    if work_dir:
        root, why = check_work_dir(work_dir)
        if root is None:
            raise SystemExit(_t('general.routes.working_directory_cannot_be_used_v', v1=why))
    tid = str(uuid.uuid4())   # 与 /route、/general 一致
    events: list[dict] = []

    def emit(ev: dict) -> None:
        events.append(ev)
        _print(ev)

    def decide(tool: str, args: dict) -> bool:
        if auto:
            print(_t('general.run_cli.auto_v', v1=_t('general.run_cli.approve') if auto == 'approve' else _t('general.routes.reject')))
            return auto == "approve"
        while True:
            a = input(_t('general.run_cli.approve_execution_y_n')).strip().lower()
            if a in ("y", "n"):
                return a == "y"

    h = await create_general_agent(thread_id=tid, base_url=os.getenv("BASE_URL", ""),
                                   api_key=os.getenv("API_KEY", ""), model=os.getenv("MODEL_NAME", ""),
                                   shell_backend=shell, emit=emit, session_id=session, work_dir=root)
    print(_t('general.run_cli.tid_v_shell_v_mcp_v_tools_v_approvals_required', v1=tid, v2=h.shell, v3=h.toolset.servers, v4=len(h.toolset.tools), v5=len(h.approvals)))
    print(_t('general.run_cli.working_directory_v', v1=h.workspace.resolve()))
    if file:
        # 同 /general：选了目录就不往里塞（不覆盖同名文件），放任务目录
        name = os.path.basename(file)
        up = (task_dir(tid) / "uploads" if h.user_dir else h.workspace) / name
        up.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, up)
        task += (_t('general.routes.user_uploaded_file_v_it_is_outside_the_working_directory', v1=up.resolve().as_posix()) if h.user_dir else
                 _t('general.routes.the_user_uploaded_file_is_available_at_v', v1=name))
    try:
        record = await drive(h, task, decide, emit)
    finally:
        h.close()
    p = save_record(tid, record, events)
    if memory.enabled():
        m = await memory.after_task(record, session_id=session, llm=h.llm)
        print(_t('general.run_cli.memory_v', v1=json.dumps(m, ensure_ascii=False)))
    from ..lesson_wiki.general import after_task as wiki_after_task   # T13
    print(_t('general.run_cli.knowledge_base_v', v1=wiki_after_task(record, h.lesson_injected, list(h.toolset.servers))))
    print(_t('general.run_cli.delivery_record_v', v1=p))
    keys = ("delivered", "files", "verified", "reviewed", "review_note", "concerns", "rejected",
            "tool_calls", "calls_ok", "calls_failed", "seconds")
    print(json.dumps({k: record[k] for k in keys}, ensure_ascii=False))
    return record


def main() -> int:
    ap = argparse.ArgumentParser(prog="v3.general_agents.run_cli")
    ap.add_argument("task")
    ap.add_argument("--dir", default="", help=_t('general.run_cli.working_directory_the_folder_selected_by_the_user_defaults_to'))
    ap.add_argument("--file")
    ap.add_argument("--shell", choices=SHELL_CHOICES)
    ap.add_argument("--auto", choices=("approve", "reject"))
    ap.add_argument("--session", default="", help=_t('general.run_cli.session_id_reuse_the_same_id_across_runs_for_a'))
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(run(a.task, file=a.file, shell=a.shell, auto=a.auto, session=a.session, work_dir=a.dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
