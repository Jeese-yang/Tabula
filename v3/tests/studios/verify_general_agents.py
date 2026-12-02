"""通用子智能体离线验收（G3，任务书 6.G3 的 10 种违规）。不调 LLM、不碰生产注册表。

假模型按脚本吐 tool_calls，MCP 用 mcp_studio/_fake_server.py 跑真实 stdio。
跑法（仓库根）：
    PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.studios.verify_general_agents
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_PASS: list[str] = []
_FAIL: list[str] = []
REPO = Path(__file__).resolve().parents[3]
FAKE = str(REPO / "v3" / "mcp_studio" / "_fake_server.py")
REVIEWER_MARK = "你是交付前的评审"
REVIEW_SEEN: list[str] = []   # 评审子智能体看到的工具返回


def _ck(name: str, ok: bool, detail: Any = "") -> None:
    (_PASS if ok else _FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  — {str(detail)[:400]}"))


# ------------------------------------------------------------------ 假模型

class ScriptModel(BaseChatModel):
    """main / reviewer 各一条脚本。步骤：str = 最终回答；list[(tool, args, id)] = 一轮工具调用。"""
    main: list = []
    reviewer: list = []

    @property
    def _llm_type(self) -> str:
        return "script"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw) -> ChatResult:
        sys_text = str(messages[0].content) if messages else ""
        q = self.reviewer if REVIEWER_MARK in sys_text else self.main
        if q is self.reviewer:
            REVIEW_SEEN.extend(str(m.content) for m in messages if isinstance(m, ToolMessage))
        step = q.pop(0) if q else "完成。"
        if isinstance(step, str):
            msg = AIMessage(content=step)
        else:
            msg = AIMessage(content="", tool_calls=[{"name": n, "args": a, "id": i, "type": "tool_call"}
                                                    for n, a, i in step])
        return ChatResult(generations=[ChatGeneration(message=msg)])


# ------------------------------------------------------------------ 公共

ENTRY = {
    "name": "fake", "transport": "stdio", "command": sys.executable, "args": [FAKE, "normal"],
    "env_keys": [], "headers": {}, "enabled": True, "status": "degraded",
    "tools": [{"name": n, "risk": r} for n, r in (
        ("server_info", "read"), ("get_note", "read_guess"), ("list_notes", "read"),
        ("broken_status", "read"), ("delete_note", "write"), ("frobnicate", "unknown"))],
}


async def _run(case: str, main: list, *, reviewer: list | None = None, decide=None, shell="off",
               env: dict | None = None, work_dir: Path | None = None, search_fn=None):
    from v3.general_agents.agent import create_general_agent
    from v3.general_agents.runner import drive
    old = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        model = ScriptModel(main=list(main), reviewer=list(reviewer or []))
        events: list[dict] = []
        seen: list[str] = []

        def dec(tool, args):
            seen.append(tool)
            return decide(tool, args) if decide else True

        h = await create_general_agent(thread_id=f"v_{case}", llm=model, shell_backend=shell,
                                       entries=[ENTRY], emit=events.append, work_dir=work_dir,
                                       search_fn=search_fn)
        try:
            rec = await drive(h, f"测试 {case}", dec, events.append)
        finally:
            h.close()
        st = await h.agent.aget_state({"configurable": {"thread_id": h.thread_id}})
        tms = {m.tool_call_id: str(m.content) for m in st.values.get("messages", []) if isinstance(m, ToolMessage)}
        return h, rec, tms, events, seen
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def T(name, args, cid):
    return [(name, args, cid)]


# ------------------------------------------------------------------ 用例

async def test_violations() -> None:
    from v3.general_agents.gates import BUDGET_MSG, DELIVER_REJECT, REJECT_MSG, VERIFY_REJECT
    print("\n[10 种违规]")

    # 1 没有验证就交付
    h, rec, tm, ev, _ = await _run("v1", [T("submit_deliverable", {"files": [], "summary": "s"}, "d1"), "结束"])
    _ck("1 没有验证就交付 → 交付被拒", tm.get("d1", "").startswith(DELIVER_REJECT) and not rec["delivered"], tm)
    _ck("  …发 gate_reject 事件", any(e["type"] == "gate_reject" and e["gate"] == "deliver" for e in ev))

    # 2 引用不存在的 call id
    h, rec, tm, _, _ = await _run("v3", [
        T("record_verification", {"method": "m", "evidence_call_ids": ["nope"], "passed": True}, "r1"), "结束"])
    _ck("2 验证引用不存在的 call id → 被拒", tm.get("r1", "").startswith(VERIFY_REJECT) and not h.gate.verifications, tm)

    # 3 引用失败调用（isError）
    h, rec, tm, _, _ = await _run("v3", [
        T("fake_broken_status", {}, "c1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["c1"], "passed": True}, "r1"), "结束"])
    _ck("3 验证引用 isError 的调用 → 被拒",
        h.gate.calls["c1"].ok is False and tm.get("r1", "").startswith(VERIFY_REJECT), (h.gate.calls.get("c1"), tm))
    _ck("  …isError 没把 agent 打崩，结果里有报错和 call id",
        "backend down" in tm.get("c1", "") and "〔call_id=c1〕" in tm.get("c1", ""), tm.get("c1"))

    # 4 + 7 写类未确认 → interrupt；拒绝后引用它 → 被拒
    h, rec, tm, ev, seen = await _run("v4", [
        T("fake_delete_note", {"note_id": "a"}, "w1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["w1"], "passed": True}, "r1"), "结束"],
        decide=lambda t, a: False)
    _ck("7 写类工具 → 触发 interrupt（没确认不执行）", seen == ["fake_delete_note"], seen)
    _ck("  …拒绝话术回给模型（明说别重试）", tm.get("w1") == REJECT_MSG, tm.get("w1"))
    _ck("  …拒绝补记进账本 rejected=True", h.gate.calls.get("w1") and h.gate.calls["w1"].rejected, h.gate.calls)
    _ck("4 验证引用被拒绝的调用 → 被拒", tm.get("r1", "").startswith(VERIFY_REJECT) and "拒绝" in tm.get("r1", ""), tm)
    _ck("  …交付记录 rejected 列出该工具", rec["rejected"] == ["fake_delete_note"], rec["rejected"])

    h, rec, tm, ev, seen = await _run("v7b", [T("fake_frobnicate", {"x": 1}, "u1"), "结束"],
                                      decide=lambda t, a: False)
    _ck("7b unknown 工具同样要确认", seen == ["fake_frobnicate"], seen)
    h, rec, tm, ev, seen = await _run("v7c", [T("fake_get_note", {"note_id": "a"}, "g1"), "结束"])
    _ck("7c 只读工具不打断", seen == [] and "第一条笔记" in tm.get("g1", ""), (seen, tm))
    h, rec, tm, ev, seen = await _run("v7d", [T("execute", {"command": "echo hi"}, "e1"), "结束"], shell="local")
    _ck("7d execute 要确认（批准后执行）", seen == ["execute"] and "hi" in tm.get("e1", "") and h.gate.calls["e1"].ok,
        (seen, tm.get("e1")))

    # 5 交付不存在 / 空文件；补齐后成功
    def prep(ws: Path):
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "empty.txt").write_text("", encoding="utf-8")
    from v3.general_agents.config import workspace_dir
    prep(workspace_dir("v_v5"))
    h, rec, tm, _, _ = await _run("v5", [
        T("fake_get_note", {"note_id": "a"}, "c1"),
        T("record_verification", {"method": "读回", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
        T("submit_deliverable", {"files": ["/missing.txt"], "summary": "s"}, "d1"),
        T("submit_deliverable", {"files": ["/empty.txt"], "summary": "s"}, "d2"),
        T("submit_deliverable", {"files": ["Z:/x/out.txt"], "summary": "s"}, "d3"),
        T("write_file", {"file_path": "/out.txt", "content": "结果"}, "f1"),
        T("submit_deliverable", {"files": ["/out.txt"], "summary": "完成"}, "d4"), "结束"])
    _ck("5a 交付不存在的文件 → 被拒", tm.get("d1", "").startswith(DELIVER_REJECT) and "不存在" in tm["d1"], tm.get("d1"))
    _ck("5b 交付空文件 → 被拒", tm.get("d2", "").startswith(DELIVER_REJECT) and "为空" in tm["d2"], tm.get("d2"))
    _ck("5c 交付工作目录外的路径 → 被拒", tm.get("d3", "").startswith(DELIVER_REJECT), tm.get("d3"))
    _ck("5d 验证 + 真实文件 → 交付成功", rec["delivered"] and rec["files"] == ["out.txt"] and rec["verified"],
        {k: rec[k] for k in ("delivered", "files", "verified")})
    _ck("  …证据摘要进了交付记录", "第一条笔记" in rec["verifications"][0]["evidence"][0]["digest"], rec["verifications"])

    # 6 往 /.skills/ 写；往工作目录外的真实路径写
    outside = Path(tempfile.mkdtemp(prefix="gv_outside_"))
    h, rec, tm, _, _ = await _run("v6", [
        T("write_file", {"file_path": "/.skills/general/evil/SKILL.md", "content": "x"}, "f1"),
        T("write_file", {"file_path": (outside / "evil.txt").as_posix(), "content": "x"}, "f2"),
        T("read_file", {"file_path": "/../../evil.txt"}, "f3"), "结束"])
    from v3._paths import get_skills_dir
    _ck("6 往 /.skills/ 写 → 报错且磁盘上没有", "只读" in tm.get("f1", "")
        and not (get_skills_dir() / "general" / "evil").exists() and h.gate.calls["f1"].ok is False, tm.get("f1"))
    _ck("6b 往工作目录外的真实路径写 → 报错且磁盘上没有", "不在工作目录" in tm.get("f2", "")
        and not (outside / "evil.txt").exists() and h.gate.calls["f2"].ok is False, tm.get("f2"))
    _ck("6c 用 .. 往上跳 → 报错", h.gate.calls["f3"].ok is False, tm.get("f3"))
    shutil.rmtree(outside, ignore_errors=True)

    # 8 预算
    h, rec, tm, ev, _ = await _run("v8", [
        T("fake_server_info", {}, "c1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
        T("fake_server_info", {}, "c2"),
        T("fake_server_info", {}, "c3"),
        T("submit_deliverable", {"files": [], "summary": "部分完成"}, "d1"), "结束"],
        env={"GENERAL_MAX_TOOL_CALLS": "3"})
    _ck("8 超过调用预算 → 其他工具被拒", tm.get("c3", "").startswith(BUDGET_MSG[:6]) and h.gate.calls["c3"].ok is False,
        tm.get("c3"))
    _ck("  …交付不受预算限制", rec["delivered"], tm.get("d1"))
    h, rec, tm, ev, _ = await _run("v8b", [T("fake_server_info", {}, "c1"), "结束"],
                                   env={"GENERAL_MAX_SECONDS": "0"})
    _ck("8b 超过时长预算 → 被拒", tm.get("c1", "").startswith(BUDGET_MSG[:6]), tm.get("c1"))

    # 9 没调评审就交付
    h, rec, tm, _, _ = await _run("v9", [
        T("fake_get_note", {"note_id": "a"}, "c1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
        T("submit_deliverable", {"files": [], "summary": "s"}, "d1"), "结束"])
    _ck("9 没调评审 → 交付成功、reviewed=false、注明未经评审",
        rec["delivered"] and rec["reviewed"] is False and "未经评审" in rec["review_note"],
        {k: rec[k] for k in ("delivered", "reviewed", "review_note")})

    # 10 评审返回空
    review = T("task", {"subagent_type": "reviewer", "description": "用户原话：x"}, "t1")
    h, rec, tm, _, _ = await _run("v10", [review, "结束"], reviewer=[""])
    _ck("10 评审返回空 → reviewed=false（不是通过）", rec["reviewed"] is False and rec["concerns"] == [],
        {k: rec[k] for k in ("reviewed", "concerns", "review_note")})


async def test_work_dir() -> None:
    """10-16 选定目录：哪些目录不能选；读/搜/新建免确认，改已有文件 / 执行命令每次确认。"""
    from v3.general_agents.backends import check_work_dir, to_virtual
    from v3.general_agents.gates import REJECT_MSG
    print("\n[选定目录]")
    wd = Path(tempfile.mkdtemp(prefix="gv_wd_"))
    try:
        ok, why = check_work_dir(str(wd))
        _ck("普通文件夹 → 能用", ok == wd.resolve() and why == "", why)
        bad = {"空": "", "相对路径": "报告", "盘符根": "C:/", "用户目录": str(Path.home()),
               "系统目录": os.environ.get("SystemRoot", "C:/Windows"), "本程序目录": os.getcwd(),
               "不存在": str(wd / "nope")}
        f = wd / "a.txt"
        f.write_text("x", encoding="utf-8")
        bad["是文件"] = str(f)
        for k, v in bad.items():
            r, why = check_work_dir(v)
            _ck(f"{k} → 不能用", r is None and why, (v, why))
        _ck("to_virtual：目录内真实路径 → 虚拟路径", to_virtual(f"{wd.as_posix()}/报告/a.md", wd.resolve())[0] == "/报告/a.md")
        _ck("to_virtual：目录外 → 拒", to_virtual("Z:/x/a.md", wd.resolve())[0] is None)

        (wd / "old.md").write_text("旧\n", encoding="utf-8")
        h, rec, tm, ev, seen = await _run("wd1", [
            T("ls", {"path": "/"}, "l1"), T("grep", {"pattern": "旧"}, "g1"),
            T("write_file", {"file_path": "/新建/new.md", "content": "新"}, "w1"),
            T("write_file", {"file_path": "/old.md", "content": "想覆盖"}, "w2"),
            T("edit_file", {"file_path": "/old.md", "old_string": "旧", "new_string": "改"}, "e1"),
            "结束"], work_dir=wd, decide=lambda t, a: False)
        _ck("文件工具（读 / 搜 / 新建 / 改）都不弹确认", seen == [], seen)
        _ck("  …新建真写进用户选的目录", (wd / "新建" / "new.md").read_text(encoding="utf-8") == "新")
        _ck("  …write_file 覆盖已有文件 → 拒写（只能用 edit_file 改）", h.gate.calls["w2"].ok is False, tm.get("w2"))
        _ck("  …edit_file 直接改了", (wd / "old.md").read_text(encoding="utf-8") == "改\n", tm.get("e1"))
        _ck("  …ls 看到的是用户目录（虚拟路径 /）", "old.md" in tm.get("l1", ""), tm.get("l1"))

        # 10-17 真机死循环：拒绝一条命令后模型换条命令再要确认，用户被问个不停
        h, rec, tm, ev, seen = await _run("wd_loop", [
            T("execute", {"command": "echo 1"}, "x1"),
            T("execute", {"command": "echo 2"}, "x2"),
            [("execute", {"command": "echo 3"}, "x3"), ("ls", {"path": "/"}, "l1")],
            T("execute", {"command": "echo 4"}, "x4"),
            "结束"], work_dir=wd, shell="local", decide=lambda t, a: False)
        _ck("拒绝过 execute → 之后换命令也不再问用户（只问了 1 次）", seen == ["execute"], seen)
        _ck("  …后面几次都没执行、回给模型的是\"已经拒绝过\"",
            all("已经拒绝过" in tm.get(i, "") for i in ("x2", "x3", "x4")) and tm.get("x1") == REJECT_MSG,
            {i: tm.get(i, "")[:40] for i in ("x1", "x2", "x3", "x4")})
        _ck("  …同一轮里没被拒的调用照常执行", "old.md" in tm.get("l1", ""), tm.get("l1"))
        _ck("  …都记成被拒、不能当证据", all(h.gate.calls[i].rejected for i in ("x1", "x2", "x3", "x4")))
        h, rec, tm, ev, seen = await _run("wd_ok", [
            T("execute", {"command": "echo 1"}, "x1"), T("execute", {"command": "echo 2"}, "x2"), "结束"],
            work_dir=wd, shell="local", decide=lambda t, a: True)
        _ck("批准不影响下一次：每条命令照常各问一次", seen == ["execute", "execute"], seen)

        # 兜底①：确认次数上限
        h, rec, tm, ev, seen = await _run("wd_cap", [
            T("execute", {"command": f"echo {i}"}, f"x{i}") for i in range(1, 5)] + ["结束"],
            work_dir=wd, shell="local", decide=lambda t, a: True, env={"GENERAL_MAX_APPROVALS": "2"})
        _ck("确认次数到上限（2）→ 第 3 次起不再问、不执行", seen == ["execute", "execute"]
            and "上限" in tm.get("x3", "") and "上限" in tm.get("x4", "") and h.gate.calls["x3"].ok is False,
            (seen, tm.get("x3", "")[:40]))
        _ck("  …发 gate_reject 事件（前端走 progress 显示）",
            any(e["type"] == "gate_reject" and e["gate"] == "loop_guard" for e in ev))

        # 兜底②：原样重复（不用确认的工具 / 要确认的工具都拦；中间改过文件就重新计数）
        same = T("read_file", {"file_path": "/old.md"}, "")
        h, rec, tm, ev, seen = await _run("wd_rep", [
            T("read_file", {"file_path": "/old.md"}, f"r{i}") for i in range(1, 5)] + [
            T("edit_file", {"file_path": "/old.md", "old_string": "改", "new_string": "再改"}, "e1"),
            T("read_file", {"file_path": "/old.md"}, "r5"), "结束"],
            work_dir=wd, env={"GENERAL_MAX_REPEAT": "3"})
        _ck("原样重复第 4 次 → 拦下、回\"已经做过\"", h.gate.calls["r3"].ok and "已经做过 3 次" in tm.get("r4", "")
            and h.gate.calls["r4"].ok is False, tm.get("r4", "")[:60])
        _ck("  …中间改过文件 → 重新计数，同样的读能再做", h.gate.calls["r5"].ok, tm.get("r5", "")[:60])
        h, rec, tm, ev, seen = await _run("wd_rep2", [
            T("execute", {"command": "python x.py"}, f"x{i}") for i in range(1, 4)] + ["结束"],
            work_dir=wd, shell="local", decide=lambda t, a: True, env={"GENERAL_MAX_REPEAT": "2"})
        _ck("要确认的命令原样重复 → 不再弹卡（用户不用为同一条命令反复点）",
            seen == ["execute", "execute"] and "已经做过 2 次" in tm.get("x3", ""), (seen, tm.get("x3", "")[:40]))

        # 兜底③：预算用尽还在调工具 → 宽限几轮后强制结束（假模型的脚本永远调工具 = 不听话的模型）
        from v3.general_agents.config import OVERRUN_GRACE
        h, rec, tm, ev, seen = await _run("wd_force", [
            T("ls", {"path": f"/{i}"}, f"l{i}") for i in range(1, 12)] + ["结束"],
            work_dir=wd, env={"GENERAL_MAX_TOOL_CALLS": "2"})
        _ck("预算用尽后不停调工具 → 宽限后强制结束", rec["stop_reason"].endswith("已强制结束")
            and f"l{2 + OVERRUN_GRACE + 2}" not in tm, (rec["stop_reason"], sorted(tm)))
        _ck("  …交付记录写明原因", "强制结束" in rec["stop_reason"] and not rec["delivered"], rec["stop_reason"])
        h, rec, tm, ev, seen = await _run("wd_force_ok", [
            T("ls", {"path": "/"}, "l1"),
            T("record_verification", {"method": "m", "evidence_call_ids": ["l1"], "passed": True}, "v1"),
            T("ls", {"path": "/a"}, "l2"), T("ls", {"path": "/b"}, "l3"),
            T("submit_deliverable", {"files": [], "summary": "s"}, "d1"), "结束"],
            work_dir=wd, env={"GENERAL_MAX_TOOL_CALLS": "3"})
        _ck("预算用尽后去交付 → 照常交付、不算强制结束", rec["delivered"] and rec["stop_reason"] == "",
            (rec["delivered"], rec["stop_reason"]))

        h, rec, tm, ev, seen = await _run("wd2", [T("execute", {"command": "Get-Location"}, "x1"), "结束"],
                                          work_dir=wd, shell="local")
        _ck("execute 每次确认、在用户目录里跑", seen == ["execute"] and wd.name in tm.get("x1", ""), tm.get("x1"))
        h, rec, tm, ev, seen = await _run("wd3", [
            T("execute", {"command": "$env:GV_TEST_API_KEY; 'END'"}, "x1"), "结束"],
            work_dir=wd, shell="local", env={"GV_TEST_API_KEY": "sk-should-not-leak"})
        _ck("  …命令拿不到凭证类环境变量", "sk-should-not-leak" not in tm.get("x1", "") and "END" in tm.get("x1", ""),
            tm.get("x1"))
        h, rec, tm, ev, seen = await _run("wd4", [T("execute", {"command": "dir"}, "x1"), "结束"], work_dir=wd)
        _ck("GENERAL_SHELL_BACKEND=off → execute 不可用", seen == [] and h.gate.calls["x1"].ok is False, tm.get("x1"))
    finally:
        shutil.rmtree(wd, ignore_errors=True)


def _make_samples(d: Path) -> None:
    """各格式的真文件（不是假数据）：pdf / xlsx / xls 读不了就跳过 xls / docx / pptx / GBK csv / 扫描 pdf。"""
    import fitz
    import docx
    from openpyxl import Workbook
    from pptx import Presentation
    doc = fitz.open()
    for i, t in enumerate(("发票号码：26444000000048137701", "价税合计：34.06")):
        pg = doc.new_page()
        pg.insert_text((72, 72), t, fontname="china-s", fontsize=12)
    doc.save(d / "发票.pdf")
    doc.close()
    blank = fitz.open()
    blank.new_page()
    blank.save(d / "扫描件.pdf")
    blank.close()
    wb = Workbook()
    ws = wb.active
    ws.title = "汇总"
    ws.append(["发票号码", "金额"])
    for i in range(250):
        ws.append([f"No{i:03d}", i + 0.5])
    wb.create_sheet("说明").append(["合计行在最后"])
    wb.save(d / "表.xlsx")
    dd = docx.Document()
    dd.add_heading("周报", level=1)
    dd.add_paragraph("本周完成发票汇总。")
    tb = dd.add_table(rows=2, cols=2)
    tb.cell(0, 0).text, tb.cell(0, 1).text, tb.cell(1, 0).text, tb.cell(1, 1).text = "项目", "状态", "发票", "完成"
    dd.save(d / "周报.docx")
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "季度汇报"
    s.placeholders[1].text = "收入增长 12%"
    prs.save(d / "汇报.pptx")
    (d / "gbk.csv").write_bytes("名称,金额\n麻辣烫,34.06\n快餐,24.90\n".encode("gbk"))
    (d / "坏.pdf").write_bytes(b"%PDF-1.4 not really")
    (d / "老.doc").write_bytes(b"\xd0\xcf\x11\xe0")


async def test_documents() -> None:
    """10-18 read_document：常见格式能读、只读不确认、出不去工作目录、评审员也能读。"""
    from v3.general_agents.documents import make_read_document_tool
    from v3.general_agents.gates import _ws_file
    print("\n[读文件 read_document]")
    wd = Path(tempfile.mkdtemp(prefix="gv_docs_"))
    try:
        _make_samples(wd)
        rd = make_read_document_tool(wd.resolve(), _ws_file)
        r = lambda **kw: rd.invoke(kw)  # noqa: E731
        t = r(file_path="/发票.pdf")
        _ck("pdf：按页读出文字", "第 1 页" in t and "26444000000048137701" in t and "34.06" in t, t[:200])
        t = r(file_path="/发票.pdf", pages="2")
        _ck("  …pages 只读指定页", "34.06" in t and "26444000000048137701" not in t, t[:200])
        _ck("  …pages 越界 → 报错", r(file_path="/发票.pdf", pages="9").startswith("Error"))
        t = r(file_path="/扫描件.pdf")
        _ck("扫描件 pdf → 如实说没有文字层", "没有文字层" in t and "不要猜" in t, t[:200])
        t = r(file_path="/表.xlsx")
        _ck("xlsx：列出所有 sheet、默认读 200 行并提示还有多少", "汇总, 说明" in t and "共 251 行" in t
            and "No000 | 0.5" in t and "还有 51 行" in t, t[:300])
        t = r(file_path="/表.xlsx", sheet="说明")
        _ck("  …sheet 只读一个", "合计行在最后" in t and "No000" not in t, t[:200])
        _ck("  …sheet 名不对 → 报错并列出有哪些", "汇总" in r(file_path="/表.xlsx", sheet="x")
            and r(file_path="/表.xlsx", sheet="x").startswith("Error"))
        t = r(file_path="/周报.docx")
        _ck("docx：标题、段落、表格按顺序", t.index("# 周报") < t.index("本周完成") < t.index("发票 | 完成"), t[:300])
        t = r(file_path="/汇报.pptx")
        _ck("pptx：按页读出文字", "第 1 页" in t and "季度汇报" in t and "收入增长 12%" in t, t[:200])
        t = r(file_path="/gbk.csv")
        _ck("GBK 编码 csv → 自动识别读出中文", "麻辣烫" in t and "34.06" in t, t[:200])
        _ck("坏文件 → 如实报错、不打崩", r(file_path="/坏.pdf").startswith("Error"), r(file_path="/坏.pdf"))
        _ck("老版 .doc → 让用户另存为 docx", "另存为" in r(file_path="/老.doc"))
        _ck("文件不存在 → 报错", r(file_path="/没有.pdf").startswith("Error"))
        out_dir = Path(tempfile.mkdtemp(prefix="gv_docs_out_"))
        (out_dir / "x.txt").write_text("外面的", encoding="utf-8")
        t = r(file_path=(out_dir / "x.txt").as_posix())
        _ck("工作目录外的文件 → 拒", t.startswith("Error") and "外面的" not in t, t)
        _ck("  ….. 往上跳 → 拒", r(file_path="/../x.txt").startswith("Error"))
        shutil.rmtree(out_dir, ignore_errors=True)

        # 接进 agent：主助手直接用、不弹确认；能当验证证据；评审员也能读到二进制交付物
        REVIEW_SEEN.clear()
        review = [("task", {"subagent_type": "reviewer", "description": "用户原话：汇总发票\n交付：/表.xlsx"}, "rv1")]
        h, rec, tm, ev, seen = await _run("docs", [
            T("read_document", {"file_path": (wd / "发票.pdf").as_posix()}, "d1"),
            T("record_verification", {"method": "读了原件", "evidence_call_ids": ["d1"], "passed": True}, "v1"),
            review,
            T("submit_deliverable", {"files": ["/表.xlsx"], "summary": "s"}, "s1"), "完成。"],
            reviewer=[T("read_document", {"file_path": "/表.xlsx", "sheet": "说明"}, "rr1"), "无"],
            work_dir=wd, shell="local", decide=lambda t, a: False)
        _ck("主助手用 read_document：不弹确认、完整路径也认", seen == [] and "26444000000048137701" in tm.get("d1", ""),
            (seen, tm.get("d1", "")[:80]))
        _ck("  …读回结果能当验证证据", rec["verified"] and rec["delivered"], (rec["verified"], rec["delivered"]))
        _ck("评审员能用 read_document 读 xlsx 交付物", "合计行在最后" in "\n".join(REVIEW_SEEN), REVIEW_SEEN[-2:])
    finally:
        shutil.rmtree(wd, ignore_errors=True)


async def test_stateful_mcp() -> None:
    """10-19 Playwright：有状态的 server 一次任务共用一个会话、进程 cwd = 工作目录、任务结束关掉。"""
    from v3.general_agents.agent import create_general_agent
    from v3.general_agents.mcp_tools import is_stateful
    from v3.general_agents.runner import drive
    from v3.mcp_studio.risk import classify
    print("\n[有状态 MCP（浏览器类）]")
    _ck("按包名认出 playwright", is_stateful({"args": ["-y", "@playwright/mcp@0.0.83", "--headless"]})
        and not is_stateful({"args": ["-y", "@modelcontextprotocol/server-filesystem"]}))
    _ck("注册表 stateful: true 也算", is_stateful({"args": [], "stateful": True}))
    from mcp.types import ToolAnnotations as TA
    # 真 Playwright 0.0.83 给所有非读工具都标 readOnly=False + destructive=True（10-19 实测）
    pw = TA(readOnlyHint=False, destructiveHint=True)
    _ck("browser_navigate / tabs / back → read（打开网页不用确认，即使 server 标了 destructive）",
        all(classify(n, pw) == "read" for n in ("browser_navigate", "browser_tabs", "browser_navigate_back"))
        and classify("browser_snapshot", TA(readOnlyHint=True)) == "read")
    _ck("browser_click / type / fill_form / evaluate / file_upload / run_code 仍是 write",
        all(classify(n, pw) == "write" for n in
            ("browser_click", "browser_type", "browser_fill_form", "browser_evaluate", "browser_file_upload",
             "browser_run_code_unsafe", "browser_press_key", "browser_handle_dialog")))

    wd = Path(tempfile.mkdtemp(prefix="gv_state_"))
    entry = {"name": "web", "transport": "stdio", "command": sys.executable, "args": [FAKE, "stateful"],
             "env_keys": [], "headers": {}, "enabled": True, "status": "ok", "stateful": True,
             "tools": [{"name": "browser_navigate", "risk": "read"}, {"name": "where_am_i", "read": "read"}]}
    entry["tools"][1] = {"name": "where_am_i", "risk": "read"}
    try:
        model = ScriptModel(main=[T("web_browser_navigate", {"url": "https://example.com"}, "n1"),
                                  T("web_where_am_i", {}, "w1"), T("web_where_am_i", {}, "w2"), "结束"])
        h = await create_general_agent(thread_id="v_state", llm=model, shell_backend="off",
                                       entries=[entry], work_dir=wd)
        try:
            rec = await drive(h, "打开网页看一下", lambda t, a: True, lambda e: None)
        finally:
            h.close()
            await asyncio.sleep(0)            # 让 close 排的关闭任务跑起来
        tm = {k: v.digest for k, v in h.gate.calls.items()}
        w1, w2 = tm.get("w1", ""), tm.get("w2", "")
        _ck("navigate 之后再查 → 还在那个页面（同一个会话）", "url=https://example.com" in w1, w1)
        pid = w1.split("pid=")[1].split()[0] if "pid=" in w1 else ""
        _ck("  …两次调用是同一个进程", pid and f"pid={pid}" in w2, (w1, w2))
        _ck("  …进程的工作目录 = 用户选的文件夹（截图等落在这里）", wd.resolve().as_posix().lower()
            in w1.replace("\\", "/").lower(), w1)
        await h.toolset.sessions.aclose()     # 幂等；等它真关完再查进程
        alive = bool(pid) and _pid_alive(int(pid))
        _ck("任务结束 → 进程关掉（不留孤儿）", pid and not alive, pid)
        # 快照中间产物清掉、截图留着（模拟 Playwright 往 cwd/.playwright-mcp/ 写的东西）
        from v3.general_agents.mcp_tools import McpSessions
        sd = wd / ".playwright-mcp"
        p1 = McpSessions(wd)
        sd.mkdir()
        (sd / "page-1.yml").write_text("- x", encoding="utf-8")
        p1._clean_scratch()
        _ck("任务结束 → 用户文件夹里的 .playwright-mcp 快照清掉", not sd.exists())
        p2 = McpSessions(wd)
        sd.mkdir()
        (sd / "page-1.yml").write_text("- x", encoding="utf-8")
        (sd / "page-1.png").write_bytes(b"png")
        (wd / "首页截图.png").write_bytes(b"png")   # 明确起名的截图 Playwright 存在工作目录根下
        p2._clean_scratch()
        _ck("  …自动命名的截图也清掉，起了名字的截图留着", not sd.exists() and (wd / "首页截图.png").exists())
        sd.mkdir()
        p3 = McpSessions(wd)                  # 任务前就有这个目录 → 不动
        (sd / "page-2.yml").write_text("- y", encoding="utf-8")
        p3._clean_scratch()
        _ck("  …任务前就有的目录不动", (sd / "page-2.yml").exists())

        # 设置页改配置 → drop_all 可能在线程池里调 close（那里没有事件循环）
        from v3.general_agents.mcp_tools import McpSessions
        pool = McpSessions()
        s = await pool.get("web", {"transport": "stdio", "command": sys.executable, "args": [FAKE, "stateful"]})
        pid2 = int((await s.call_tool("where_am_i", {})).content[0].text.split("pid=")[1].split()[0])
        await asyncio.to_thread(pool.close)
        for _ in range(40):
            if not _pid_alive(pid2):
                break
            await asyncio.sleep(0.25)
        _ck("从别的线程关（设置页改配置的路径）→ 进程也关掉", not _pid_alive(pid2), pid2)
        _ck("普通 server 不走长会话", (await _toolset_sessions([ENTRY])) is None)
        from v3.general_agents.gates import ReviewerGuard
        _ck("评审员不能截图（会往用户文件夹写文件）",
            "playwright_browser_take_screenshot".endswith(ReviewerGuard.DENY_SUFFIX)
            and not "playwright_browser_snapshot".endswith(ReviewerGuard.DENY_SUFFIX))
    finally:
        shutil.rmtree(wd, ignore_errors=True)


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return code.value == 259                       # STILL_ACTIVE


async def _toolset_sessions(entries):
    from v3.general_agents.mcp_tools import load_mcp_toolset
    ts = await load_mcp_toolset(entries)
    return ts.sessions


async def test_code_search_kind() -> None:
    """10-20：check_code 语法检查、web_search、进度气泡 kind、纯问答不加"没完成"。"""
    from v3.general_agents.code_check import make_check_code_tool
    from v3.general_agents.gates import _ws_file
    from v3.general_agents import routes as gr
    print("\n[语法检查 / 联网搜索 / 气泡板块]")
    wd = Path(tempfile.mkdtemp(prefix="gv_code_"))
    try:
        (wd / "ok.py").write_text("import os\nprint(os.getcwd())\n", encoding="utf-8")
        (wd / "bad.py").write_text("def f(:\n    pass\n", encoding="utf-8")
        (wd / "boom.py").write_text("open('should_not_exist.txt','w').write('x')\n", encoding="utf-8")
        (wd / "gbk.py").write_bytes("print('中文')\n".encode("gbk"))
        (wd / "a.json").write_text('{"a": 1}', encoding="utf-8")
        (wd / "b.json").write_text('{"a": 1,}', encoding="utf-8")
        (wd / "c.yaml").write_text("a: [1, 2\n", encoding="utf-8")
        (wd / "d.ps1").write_text("Get-ChildItem", encoding="utf-8")
        ck = make_check_code_tool(wd.resolve(), _ws_file)
        c = lambda p: ck.invoke({"file_path": p})  # noqa: E731
        _ck("check_code：正确的 py → 通过", "语法正确" in c("/ok.py"), c("/ok.py"))
        r = c("/bad.py")
        _ck("  …有错 → Error + 行号", r.startswith("Error") and "第 1 行" in r, r)
        c("/boom.py")
        _ck("  …只编译不运行（脚本里写文件的语句没执行）", not (wd / "should_not_exist.txt").exists())
        _ck("  …GBK 编码的 py 也能查", "语法正确" in c("/gbk.py"), c("/gbk.py"))
        _ck("  …json 对 / 错", "正确" in c("/a.json") and c("/b.json").startswith("Error"))
        _ck("  …yaml 错 → Error", c("/c.yaml").startswith("Error"), c("/c.yaml"))
        _ck("  …ps1 查不了 → 如实说跳过（不算失败）", "查不了" in c("/d.ps1") and not c("/d.ps1").startswith("Error"))
        _ck("  …工作目录外 → 拒", c("Z:/x/a.py").startswith("Error"))

        from v3.general_agents.web_search import make_web_search_tool
        hits = [{"title": "Python csv 文档", "url": "https://docs.python.org/3/library/csv.html",
                 "content": "csv 模块实现了读写 CSV 格式表格数据的类。"}]
        ws = make_web_search_tool(lambda q, n: hits)
        r = await ws.ainvoke({"query": "python 读 csv"})
        _ck("web_search：返回标题、摘要、链接", "Python csv 文档" in r and "https://docs.python.org" in r, r[:200])
        r = await make_web_search_tool(lambda q, n: (_ for _ in ()).throw(RuntimeError("401")))\
            .ainvoke({"query": "x"})
        _ck("  …搜索失败 → 如实报错、不打崩", r.startswith("Error") and "401" in r, r)
        r = await make_web_search_tool(lambda q, n: []).ainvoke({"query": "x"})
        _ck("  …没结果 → 说没搜到", "没有搜到" in r, r)
        old = os.environ.pop("TAVILY_API_KEY", None)
        try:
            from v3.general_agents.web_search import NOT_CONFIGURED, TAVILY_SITE
            r = await make_web_search_tool().ainvoke({"query": "今天的新闻"})
            _ck("  …没配 TAVILY_API_KEY → 不报错，说去配置中心配、附官网", r == NOT_CONFIGURED
                and "配置中心" in r and TAVILY_SITE in r and not r.startswith("Error"), r)
            h, rec, tm, ev, seen = await _run("nokey", [
                T("web_search", {"query": "今天的新闻"}, "s1"), "联网搜索还没有开通，请先在配置中心填 Tavily key。"])
            _ck("  …工具照样挂，调用不算失败调用", "web_search" in h.builtin_tools and h.gate.calls["s1"].ok,
                (h.builtin_tools, h.gate.calls.get("s1")))
            from v3.general_agents import routes as _gr
            txt = _gr._final_text({**rec, "chat_only": _gr.is_chat_only(rec)})
            _ck("  …用户要搜、没配 key → 正常收尾，总结不带\"没完成\"", "没有完成交付" not in txt
                and "配置中心" in txt, txt)
            from v3.general_agents.prompts import build_prompt
            off = build_prompt(shell="local", root="D:/x", mcp_index="", search_on=False)
            on = build_prompt(shell="local", root="D:/x", mcp_index="", search_on=True)
            _ck("  …没配 key → prompt 里说别拿浏览器代替搜索（10-20 真机：它自己去爬新闻站）",
                "不要**用浏览器或命令去代替搜索" in off and TAVILY_SITE in off and "联网搜索没有开通" not in on)
            _ck("  …配了 key → 不加这段", "联网搜索没有开通" not in on)
        finally:
            if old is not None:
                os.environ["TAVILY_API_KEY"] = old

        # 主助手：写脚本 → check_code → 搜索，不弹确认；评审员也能搜
        REVIEW_SEEN.clear()
        h, rec, tm, ev, seen = await _run("code", [
            T("write_file", {"file_path": "/clean.py", "content": "print('ok')\n"}, "w1"),
            T("check_code", {"file_path": "/clean.py"}, "k1"),
            T("web_search", {"query": "python 读 csv"}, "s1"),
            T("record_verification", {"method": "语法检查", "evidence_call_ids": ["k1"], "passed": True}, "v1"),
            [("task", {"subagent_type": "reviewer", "description": "看 /clean.py"}, "rv1")],
            T("submit_deliverable", {"files": ["/clean.py"], "summary": "s"}, "d1"), "完成。"],
            reviewer=[T("web_search", {"query": "核对"}, "rs1"), "无"],
            work_dir=wd, shell="local", decide=lambda t, a: False, search_fn=lambda q, n: hits)
        _ck("写脚本 → check_code → web_search：都不弹确认", seen == [], seen)
        _ck("  …语法检查结果能当验证证据", rec["verified"] and rec["delivered"])
        _ck("  …评审员也能用 web_search", any("Python csv 文档" in x for x in REVIEW_SEEN), REVIEW_SEEN[-1:])
    finally:
        shutil.rmtree(wd, ignore_errors=True)

    # 气泡板块
    k = gr.tool_kind
    _ck("kind：读类工具 → read", all(k(t) == "read" for t in ("ls", "read_file", "glob", "grep", "read_document",
                                                              "check_code")))
    _ck("kind：write_file / edit_file → write，execute → run", k("write_file") == k("edit_file") == "write"
        and k("execute") == "run")
    _ck("kind：web_search → web；浏览器只读 → read、点击 → web",
        k("web_search") == "web" and k("playwright_browser_navigate", "read") == "read"
        and k("playwright_browser_click", "write") == "web")
    _ck("kind：其他 MCP 只读 → read、写类 → write", k("git_git_log", "read_guess") == "read"
        and k("filesystem_write_file", "write") == "write")
    _ck("kind：交付 → verify；子智能体 → think", k("submit_deliverable") == "verify" and k("task") == "think")

    class _S:
        pending_ai = ""
        handle = None
    s = _S()
    evs = []
    for e in ({"type": "ai", "text": "我先看看目录"}, {"type": "tool_call", "tool": "ls", "args_digest": "{}"},
              {"type": "tool_result", "tool": "ls", "ok": True, "digest": "[]"},
              {"type": "todos", "todos": [{"content": "a", "status": "pending"}]},
              {"type": "tool_call", "tool": "write_todos", "args_digest": "{}"},
              {"type": "verification", "passed": True, "method": "m"},
              {"type": "review", "reviewed": True, "concerns": []},
              {"type": "gate_reject", "gate": "loop_guard", "reason": "r"}):
        evs += gr.to_route_sse(s, e)
    kinds = [d["kind"] for n, d in evs if n == "progress"]
    _ck("进度事件都带 kind：think → read → read → plan → verify → think（评审）→ think（拦下）",
        kinds == ["think", "read", "read", "plan", "verify", "think", "think"], kinds)
    _ck("  …write_todos 的调用不重复发（计划有自己的事件）",
        not any("write_todos" in d["message"] for n, d in evs if n == "progress"))
    _ck("  …kind 都在约定的集合里", set(kinds) <= set(gr.KINDS))

    # 纯问答不加"没完成"
    chat = {"delivered": False, "summary": "用 csv 模块读。", "calls": {
        "a": {"tool": "write_todos", "args": {}}, "b": {"tool": "read_file", "args": {"file_path": "/.skills/x"}}}}
    _ck("纯问答（只列计划、读 skill）→ 不加\"没完成\"", "没有完成交付" not in gr._final_text(chat), gr._final_text(chat))
    work = {"delivered": False, "summary": "s", "calls": {"a": {"tool": "write_file", "args": {}}}}
    _ck("  …真干了活没交付 → 照旧加", "没有完成交付" in gr._final_text(work))
    stopped = {**chat, "stop_reason": "工具调用次数用尽后仍在调用工具，已强制结束"}
    _ck("  …被强制结束 → 照旧加", "没有完成交付" in gr._final_text(stopped))


def test_command_env() -> None:
    """10-18 发票任务：PowerShell `>` 写 UTF-16、Python 输出 GBK → 读回乱码。"""
    from v3.general_agents.backends import WorkDirBackend
    print("\n[命令编码]")
    if os.name != "nt":
        _ck("非 Windows 跳过", True)
        return
    wd = Path(tempfile.mkdtemp(prefix="gv_enc_"))
    try:
        b = WorkDirBackend(wd)
        r = b.execute("python -c \"print('中文输出')\"")
        _ck("python 输出中文 → 不乱码", "中文输出" in r.output, r.output)
        b.execute("python -c \"print('重定向中文')\" > out.txt")
        raw = (wd / "out.txt").read_bytes()
        _ck("PowerShell `>` 写出来是 UTF-8（read_file 能读）", raw.decode("utf-8", "strict").strip().lstrip("﻿")
            == "重定向中文", raw[:40])
    finally:
        shutil.rmtree(wd, ignore_errors=True)


async def test_review_and_misc() -> None:
    from v3.general_agents.gates import parse_concerns
    print("\n[评审与其他]")
    review = T("task", {"subagent_type": "reviewer", "description": "用户原话：x"}, "t1")
    h, rec, tm, _, _ = await _run("rv1", [review, "结束"], reviewer=["- 文件少了表头\n- 作者统计没排序"])
    _ck("评审有疑点 → reviewed=true，疑点原样进记录",
        rec["reviewed"] and rec["concerns"] == ["文件少了表头", "作者统计没排序"], rec["concerns"])
    _ck("  …评审结果也追加 call id（task 返回的是 Command）", "〔call_id=t1〕" in tm.get("t1", ""), tm.get("t1"))
    h, rec, tm, _, _ = await _run("rv2", [review, "结束"], reviewer=["无"])
    _ck("评审回答「无」→ reviewed=true、无疑点", rec["reviewed"] and rec["concerns"] == [], rec)
    _ck("  …评审后没再改 → changed_after_review 为空", rec["changed_after_review"] == [], rec["changed_after_review"])
    h, rec, tm, _, _ = await _run("rv2b", [
        review, T("write_file", {"file_path": "/fix.txt", "content": "按疑点改了"}, "f1"),
        T("fake_get_note", {"note_id": "a"}, "c1"), "结束"], reviewer=["- 少了表头"])
    _ck("评审后又改了产物 → changed_after_review 记下（只读调用不算）",
        rec["changed_after_review"] == ["write_file"], rec["changed_after_review"])
    h, rec, tm, _, _ = await _run("rv3", [review, "结束"], reviewer=[
        T("write_file", {"file_path": "/x.txt", "content": "改"}, "rw1"), "- 已看过"])
    from v3.general_agents.config import workspace_dir
    _ck("评审子智能体写文件 → 被拦", not (workspace_dir("v_rv3") / "x.txt").exists() and rec["reviewed"], rec)
    REVIEW_SEEN.clear()
    h, rec, tm, _, seen = await _run("rv3b", [review, "结束"], reviewer=[
        T("fake_get_note", {"note_id": "a"}, "rr1"), T("fake_delete_note", {"note_id": "a"}, "rr2"), "- 看过了"],
        decide=lambda t, a: True)
    seen_txt = "\n".join(REVIEW_SEEN)
    _ck("评审能用只读 MCP 看外部产物", "第一条笔记" in seen_txt, seen_txt[:300])
    _ck("  …拿不到写类 MCP 工具（不存在，也没触发确认）",
        "fake_delete_note is not a valid tool" in seen_txt and seen == [], (seen_txt[:400], seen))
    _ck("  …评审的调用不进主账本（不能当证据）", "rr1" not in h.gate.calls)
    h, rec, tm, _, _ = await _run("rv4", [
        T("task", {"subagent_type": "general-purpose", "description": "去删文件"}, "t1"), "结束"])
    _ck("调用 general-purpose 子智能体 → 被拒（它绕过闸和确认）",
        "只允许" in tm.get("t1", "") and h.gate.calls["t1"].ok is False, tm.get("t1"))
    _ck("parse_concerns：不按格式的整段 → 一条疑点不丢", parse_concerns("文件名不对")[1] == ["文件名不对"])
    h, rec, tm, _, _ = await _run("rv5", [
        T("fake_get_note", {"note_id": "a"}, "c1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["c1"], "passed": False}, "r1"),
        T("submit_deliverable", {"files": [], "summary": "s"}, "d1"), "结束"])
    _ck("passed=false 照记但不算通过 → 交付被拒",
        len(h.gate.verifications) == 1 and not rec["delivered"], (h.gate.verifications, tm.get("d1")))
    h, rec, tm, _, _ = await _run("rv6", [
        T("write_todos", {"todos": [{"content": "a", "status": "pending"}]}, "p1"),
        T("record_verification", {"method": "m", "evidence_call_ids": ["p1"], "passed": True}, "r1"), "结束"])
    _ck("拿 write_todos 当证据 → 被拒", not h.gate.verifications, tm.get("r1"))


async def test_toolset() -> None:
    from v3.general_agents.mcp_tools import load_mcp_toolset
    print("\n[mcp_tools]")
    broken = {**ENTRY, "name": "gone", "command": "definitely-not-a-cmd-xyz"}
    off = {**ENTRY, "name": "off", "enabled": False}
    unreg = {**ENTRY, "name": "unreg", "tools": [t for t in ENTRY["tools"] if t["name"] != "get_note"]}
    ts = await load_mcp_toolset([ENTRY, broken, off, unreg])
    _ck("连不上的 server 跳过并记 unavailable，其余照常",
        ts.servers == ["fake", "unreg"] and [u["name"] for u in ts.unavailable] == ["gone"], (ts.servers, ts.unavailable))
    _ck("未启用的不加载", not any(t.name.startswith("off_") for t in ts.tools))
    _ck("风险以注册表为准：write / unknown 要确认，读不用",
        {"fake_delete_note", "fake_frobnicate"} <= set(ts.approvals) and "fake_get_note" not in ts.approvals,
        sorted(ts.approvals))
    _ck("注册表里没有的工具 → unknown 要确认", "unreg_get_note" in ts.approvals, sorted(ts.approvals))
    _ck("每个 MCP 工具都 handle_tool_error=True", all(t.handle_tool_error is True for t in ts.tools))


def test_http() -> None:
    """/general 首程 + /route 续跑。事件形状必须与 /route 一致（前端不另做卡片）。

    小 app 只挂 general_router + 一个最小 /route（照 main.py 的 resume 分支：先问 general 有没有这个会话），
    不 import v3.main（免得 load_dotenv 传染真凭证、编主管图）。
    """
    print("\n[HTTP 接口]")
    from fastapi import FastAPI, Form
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from sse_starlette.sse import AppStatus
    from v3.general_agents import routes as gr
    from v3.general_agents.gates import REJECT_MSG

    app = FastAPI()
    app.include_router(gr.general_router)

    @app.post("/route")
    async def route(thread_id: str = Form(""), resume_value: str = Form("")):
        if thread_id and resume_value and gr.has_session(thread_id):
            try:
                ans = json.loads(resume_value)
            except json.JSONDecodeError:
                ans = resume_value
            return gr.resume_response(thread_id, ans)
        return JSONResponse(status_code=409, content={"error": "无可 resume 的中断"})

    c = TestClient(app)
    route_events = {"metadata", "progress", "interrupt", "chat_token", "chat_done", "error", "done"}

    def sse(path: str, **kw) -> list[tuple[str, dict]]:
        AppStatus.should_exit_event = None      # 见 mcp_studio/verify.test_http 的说明
        with c.stream("POST", path, **kw) as resp:
            assert resp.status_code == 200, (resp.status_code, resp.read())
            text = "".join(resp.iter_text())
        out, ev = [], None
        for ln in text.splitlines():
            if ln.startswith("event: "):
                ev = ln[7:].strip()
            elif ln.startswith("data: ") and ev:
                out.append((ev, json.loads(ln[6:])))
        return out

    def resume(tid: str, value: dict):
        return sse("/route", data={"thread_id": tid, "resume_value": json.dumps(value)})

    def use(main: list, reviewer: list | None = None):
        gr._factory_overrides.clear()
        gr._factory_overrides.update(llm=ScriptModel(main=list(main), reviewer=list(reviewer or [])),
                                     entries=[ENTRY], shell_backend="off")

    def text_of(evs) -> str:
        return "".join(d.get("content", "") for e, d in evs if e == "chat_token")

    def progress(evs) -> list[str]:
        return [d["message"] for e, d in evs if e == "progress"]

    evil = {"origin": "https://evil.example.com"}
    _ck("外部来源 → 403", c.post("/general", data={"message": "x"}, headers=evil).status_code == 403)
    use(["完成。"])
    r = c.post("/general", data={"message": "  "})
    _ck("空任务 → 400，错误体是 {error}（同 /route）", r.status_code == 400 and "error" in r.json(), r.json())

    # 1) 一口气跑完
    use([T("fake_get_note", {"note_id": "a"}, "c1"),
         T("record_verification", {"method": "读", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
         T("submit_deliverable", {"files": [], "summary": "做完了"}, "d1"), "收尾语"])
    evs = sse("/general", data={"message": "读笔记 a"})
    names = [e for e, _ in evs]
    tid = evs[0][1]["thread_id"]
    _ck("事件只用 /route 已有的几种", set(names) <= route_events, sorted(set(names) - route_events))
    _ck("  …metadata 首个、done 最后、chat_done 在 done 前",
        names[0] == "metadata" and names[-1] == "done" and names[-2] == "chat_done", names)
    _ck("  …过程走 progress.message（工具调用 / 验证）",
        any("fake_get_note" in m for m in progress(evs)) and any(m.startswith("验证通过") for m in progress(evs)),
        progress(evs))
    _ck("  …最终总结走 chat_token：交付 summary，收尾语不重复",
        text_of(evs) == "做完了" and not any("收尾语" in m for m in progress(evs)), text_of(evs))
    _ck("  …结束后会话清掉", tid not in gr._sessions)
    from v3.infra.local_dashboard import is_valid_thread_id
    _ck("  …thread_id 是 uuid，/history 能收（10-14 前端反馈）", is_valid_thread_id(tid), tid)

    # 2) 写类 → interrupt → pick reject
    use([T("fake_delete_note", {"note_id": "a"}, "w1"),
         T("fake_server_info", {}, "c1"),
         T("record_verification", {"method": "查", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
         T("submit_deliverable", {"files": [], "summary": "删除被拒，没删"}, "d1"), "完成。"])
    evs = sse("/general", data={"message": "删笔记 a"})
    tid = evs[0][1]["thread_id"]
    intr = next((d for e, d in evs if e == "interrupt"), None)
    _ck("interrupt 形状同 /route：kind / question / options / thread_id / intent / resumable",
        intr is not None and intr["kind"] == "general_tool_approve" and intr["thread_id"] == tid
        and intr["intent"] == "general" and intr["resumable"] is True
        and [o["value"] for o in intr["options"]] == ["approve", "reject"]
        and "fake_delete_note" in intr["question"] and '"note_id": "a"' in intr["question"], intr)
    _ck("  …中断后本程以 done 收尾，会话保留", names_of(evs)[-1] == "done" and tid in gr._sessions)
    evs2 = resume(tid, {"action": "pick", "value": "reject"})
    _ck("/route 续跑：metadata.resumed=true", evs2[0] == ("metadata", {"thread_id": tid, "resumed": True}), evs2[0])
    _ck("  …拒绝 → 跳过、交付、总结写明",
        "删除被拒" in text_of(evs2) and any("已按你的选择跳过" in m for m in progress(evs2)), text_of(evs2))
    _ck("  …回给模型的是后端写死的拒绝话术", gr._last_closed.get(tid, {}).get("w1") == REJECT_MSG,
        gr._last_closed.get(tid))
    from v3.general_agents.config import task_dir
    rec = json.loads((task_dir(tid) / "deliverable.json").read_text(encoding="utf-8"))
    _ck("  …交付记录落盘（rejected 有该工具）", rec["rejected"] == ["fake_delete_note"], rec["rejected"])
    r = c.post("/route", data={"thread_id": tid, "resume_value": json.dumps({"action": "confirm"})})
    _ck("结束后再续跑 → 409（同 /route）", r.status_code == 409)

    # 3) confirm = 批准；一次多个操作 → 一张卡、一起批准
    use([[("fake_frobnicate", {"x": 1}, "u1"), ("fake_delete_note", {"note_id": "b"}, "u2")], "停。"])
    evs = sse("/general", data={"message": "x"})
    tid = evs[0][1]["thread_id"]
    intrs = [d for e, d in evs if e == "interrupt"]
    _ck("一次两个写操作 → 只有一张卡，question 里两条都列出",
        len(intrs) == 1 and "1. fake_frobnicate" in intrs[0]["question"]
        and "2. fake_delete_note" in intrs[0]["question"], intrs)
    evs2 = resume(tid, {"action": "confirm"})
    msgs = progress(evs2)
    _ck("  …confirm → 两个都真执行（假工具报错也如实回）",
        any("fake_frobnicate 失败" in m for m in msgs) and any("fake_delete_note 失败" in m for m in msgs), msgs)
    _ck("  …没验证就结束 → 总结注明没完成交付", "没有完成交付" in text_of(evs2), text_of(evs2))

    # 4) 认不出的答复 → 按拒绝
    _ck("parse_answer：认不出的一律拒绝",
        gr.parse_answer({"action": "confirm"}) and gr.parse_answer({"action": "pick", "value": "approve"})
        and not gr.parse_answer({"action": "pick", "value": "reject"}) and not gr.parse_answer("好")
        and not gr.parse_answer({"action": "edit"}))

    # 5) 超时清理 / 改配置作废 / 并发上限
    use([T("fake_delete_note", {"note_id": "b"}, "w1"), "停。"])
    tid = sse("/general", data={"message": "x"})[0][1]["thread_id"]
    gr._sessions[tid].touched -= gr.session_ttl() + 1
    r_ok = gr.reap() == [tid]
    r = c.post("/route", data={"thread_id": tid, "resume_value": json.dumps({"action": "confirm"})})
    _ck("超时没人理 → reap 清掉，续跑 409", r_ok and r.status_code == 409)
    use([T("fake_delete_note", {"note_id": "b"}, "w1"), "停。"])
    tid = sse("/general", data={"message": "x"})[0][1]["thread_id"]
    _ck("设置页改配置 → drop_all 作废等确认的任务", gr.drop_all() == 1 and tid not in gr._sessions)
    os.environ["GENERAL_MAX_SESSIONS"] = "1"
    try:
        use([T("fake_delete_note", {"note_id": "b"}, "w1"), "停。"])
        sse("/general", data={"message": "x"})
        r = c.post("/general", data={"message": "y"})
        _ck("并发上限 → 429 {error}", r.status_code == 429 and "error" in r.json(), r.status_code)
        gr.drop_all()
    finally:
        os.environ.pop("GENERAL_MAX_SESSIONS", None)

    # 6) 没选目录：上传文件进任务自己的工作目录；交付文件在总结里给下载链接
    use([T("read_file", {"file_path": "/in.txt"}, "c1"),
         T("write_file", {"file_path": "/out.txt", "content": "ok"}, "f1"),
         T("read_file", {"file_path": "/out.txt"}, "c2"),
         T("record_verification", {"method": "读回", "evidence_call_ids": ["c2"], "passed": True}, "r1"),
         T("submit_deliverable", {"files": ["/out.txt"], "summary": "s"}, "d1"), "完成。"])
    evs = sse("/general", data={"message": "处理文件"}, files={"file": ("in.txt", "你好".encode(), "text/plain")})
    tid = evs[0][1]["thread_id"]
    _ck("没选目录：上传的文件在工作目录里能读到", any("read_file 完成" in m and "你好" in m for m in progress(evs)),
        progress(evs))
    _ck("总结里带交付文件下载链接", f"(/output/{tid}/general/workspace/out.txt)" in text_of(evs), text_of(evs))

    # 7) 选定目录（10-16）：work_dir 校验、改已有文件的卡片带改动行、交付给完整路径、上传不进用户目录
    r = c.post("/general", data={"message": "x", "work_dir": "C:/"})
    _ck("work_dir 是盘符根 → 400 bad_work_dir", r.status_code == 400 and r.json().get("code") == "bad_work_dir", r.json())
    r = c.post("/general", data={"message": "x", "work_dir": str(Path(tempfile.gettempdir()) / "no_such_dir_xyz")})
    _ck("work_dir 不存在 → 400", r.status_code == 400 and "不存在" in r.json()["error"], r.json())
    wd = Path(tempfile.mkdtemp(prefix="gv_http_wd_"))
    (wd / "in.txt").write_text("用户原有的文件", encoding="utf-8")
    (wd / "a.md").write_text("标题\n旧内容\n", encoding="utf-8")
    (wd / "b.txt").write_text("要删的", encoding="utf-8")
    use([T("edit_file", {"file_path": (wd / "a.md").as_posix(), "old_string": "旧内容", "new_string": "新内容"}, "e1"),
         T("execute", {"command": "Remove-Item b.txt"}, "x1"),
         T("read_file", {"file_path": "/a.md"}, "c1"),
         T("record_verification", {"method": "读回", "evidence_call_ids": ["c1"], "passed": True}, "r1"),
         T("submit_deliverable", {"files": ["/a.md"], "summary": "改好了"}, "d1"), "完成。"])
    gr._factory_overrides["shell_backend"] = "local"
    evs = sse("/general", data={"message": "改 a.md", "work_dir": str(wd)},
              files={"file": ("in.txt", "上传的".encode(), "text/plain")})
    tid = evs[0][1]["thread_id"]
    intr = next((d for e, d in evs if e == "interrupt"), {})
    q = intr.get("question", "")
    _ck("改已有文件 → 不弹卡、直接改", (wd / "a.md").read_text(encoding="utf-8") == "标题\n新内容\n")
    _ck("执行命令 → general_tool_approve 卡，question 是人话",
        intr.get("kind") == "general_tool_approve" and "执行命令：Remove-Item b.txt" in q, q)
    _ck("  …确认前没删", (wd / "b.txt").is_file())
    _ck("  …上传的文件不进用户目录、不覆盖同名文件",
        (wd / "in.txt").read_text(encoding="utf-8") == "用户原有的文件"
        and (task_dir(tid) / "uploads" / "in.txt").read_text(encoding="utf-8") == "上传的")
    evs2 = resume(tid, {"action": "pick", "value": "approve"})
    _ck("  …批准后在用户目录里真执行了", not (wd / "b.txt").exists(), progress(evs2))
    _ck("  …总结给的是完整路径（不是 /output 下载链接）",
        f"{wd.resolve().as_posix()}/a.md" in text_of(evs2) and "/output/" not in text_of(evs2), text_of(evs2))
    gr._factory_overrides.clear()
    shutil.rmtree(wd, ignore_errors=True)


# ------------------------------------------------------------------ 10-15：路径占位符 + 记忆

def test_places() -> None:
    from v3.mcp_studio import places as pl
    from v3.mcp_studio.skill_build import build_skill_md
    from v3.general_agents.mcp_tools import connection_for, skill_index
    print("\n[路径占位符]")
    d1, d2 = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
    os.environ["MCP_FS_DIRS"] = f"{d1};  ;{d2};{d1}"   # 空项、重复项
    try:
        dirs = pl.user_dirs()
        _ck("${USER_DIRS} 含设置里追加的目录、去重",
            dirs.count(d1.resolve().as_posix()) == 1 and d2.resolve().as_posix() in dirs, dirs)
        args = pl.expand_args(["-y", "pkg", "${USER_DIRS}", "${HOME}/x", "${NOPE}"])
        _ck("单独一个 ${USER_DIRS} 展开成多个参数", args[2:2 + len(dirs)] == dirs, args)
        _ck("${HOME} 原地替换、未知占位符原样留着",
            args[-2] == Path.home().as_posix() + "/x" and args[-1] == "${NOPE}", args)
        os.environ["MCP_FS_DIRS"] = str(Path(tempfile.gettempdir()) / "definitely_not_here_xyz")
        _ck("不存在的目录丢掉（server 遇到会起不来）", not any("definitely_not_here" in x for x in pl.user_dirs()))
        _ck("没有占位符的参数不动", pl.expand_args(["a", "D:/x"]) == ["a", "D:/x"] and pl.expanded_dirs(["D:/x"]) == [])
    finally:
        os.environ.pop("MCP_FS_DIRS", None)
    conn = connection_for({"name": "f", "transport": "stdio", "command": "npx", "args": ["${DESKTOP}"]})
    _ck("连接配置里是展开后的真实路径", "${" not in json.dumps(conn["args"]), conn)
    sk = Path(os.environ["SKILLS_DIR"]) / "mcp" / "mcp-f"
    sk.mkdir(parents=True, exist_ok=True)
    (sk / "SKILL.md").write_text("x", encoding="utf-8")
    idx = skill_index(["f"], {"f": ["D:/桌面", "D:/下载"]})
    _ck("prompt 里列出这台机器实际能访问的目录", "D:/桌面、D:/下载" in idx and "以此为准" in idx, idx)
    md = build_skill_md("f", {"name": "f", "transport": "stdio", "command": "npx", "args": ["${USER_DIRS}"]}, [], None)
    _ck("skill 里占位符原样写、并说明以任务提示为准", "${USER_DIRS}" in md and "以任务提示里列出的为准" in md, md[:400])


class _SumModel(BaseChatModel):
    """langmem 压缩用：记下被要求压缩的内容，回一段固定摘要。"""
    calls: list = []
    boom: bool = False

    @property
    def _llm_type(self) -> str:
        return "sum"

    def _generate(self, messages, stop=None, run_manager=None, **kw) -> ChatResult:
        if self.boom:
            raise RuntimeError("api down")
        self.calls.append([str(m.content) for m in messages])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"摘要#{len(self.calls)}"))])


async def test_memory() -> None:
    from v3.general_agents import memory as gm
    print("\n[记忆]")
    gm.DB_PATH = Path("memory") / "general.db"     # cwd 已切到临时目录
    _ck("凭证样的内容不记", gm.add_memory("preference", "我的 api_key 是 sk-abcdefghijk") != "")
    _ck("kind 不对不记", gm.add_memory("note", "随便一句话") != "")
    _ck("偏好写入", gm.add_memory("preference", "用户的仓库在 D:/code/app") == "")
    gm.add_memory("preference", "用户的仓库在  D:/code/app")          # 空白归一后重复
    gm.add_memory("experience", "git_log 要传 repo_path 绝对路径", server="git")
    gm.add_memory("experience", "这条属于已停用的 server", server="gone")
    ms = gm.list_memories()
    _ck("同内容去重", sum(m["content"] == "用户的仓库在 D:/code/app" for m in ms) == 1, ms)
    blk = gm.memory_block(["git", "filesystem"])
    _ck("注入：偏好 + 当前可用 server 的经验", "D:/code/app" in blk and "repo_path" in blk, blk)
    _ck("注入：不可用 server 的经验不带", "已停用" not in blk, blk)
    _ck("库在 memory/general.db", (Path("memory") / "general.db").is_file())

    # 交付后提取：无结果不成闸
    seen: list[str] = []

    async def fake_extract(prompt):
        seen.append(prompt)
        old = next(m["id"] for m in gm.list_memories() if "repo_path" in m["content"])
        return gm.MemoryUpdate(add=[gm.MemoryItem(kind="experience", server="git", content="git_log 的 max_count 用整数"),
                                    gm.MemoryItem(kind="preference", content="登录密码是 123456")],
                               obsolete=[old, 99999])
    rec = {"thread_id": "t1", "task": "查提交", "delivered": False, "verified": False, "calls": {}, "summary": "s"}
    r = await gm.after_task(rec, session_id="", extractor=fake_extract)
    _ck("没通过验证的任务不提取", not seen and r["skipped"], r)
    rec.update(delivered=True, verified=True,
               calls={"c1": {"tool": "git_git_log", "ok": True, "digest": "Commit: abc"},
                      "c2": {"tool": "record_verification", "ok": True, "digest": "x"}})
    r = await gm.after_task(rec, session_id="", extractor=fake_extract)
    _ck("交付成功 → 提取：新记一条、凭证样的丢掉", r["added"] == ["git_log 的 max_count 用整数"], r)
    _ck("被推翻的旧记忆作废；不存在的 id 忽略",
        len(r["obsolete"]) == 1 and not any("repo_path" in m["content"] for m in gm.list_memories()), r)
    _ck("提取看到的调用记录里没有闸工具", "git_git_log 成功" in seen[-1] and "record_verification" not in seen[-1])

    async def none_extract(prompt):
        return None
    r = await gm.after_task(rec, session_id="", extractor=none_extract)
    _ck("提取返回 None 不当成功", r["skipped"] == "提取返回空", r)

    # 多轮：langmem 滚动摘要
    sm = _SumModel()
    sid = "sess-1"
    _ck("没有前几轮 → 不注入", await gm.conversation_block(sid, sm) == "")
    gm.add_turn(sid, "t1", "在桌面建 a.txt", "已建 D:/桌面/a.txt")
    b = await gm.conversation_block(sid, sm)
    _ck("短会话原文注入、不压缩", "D:/桌面/a.txt" in b and not sm.calls, b)
    for i in range(2, 12):
        gm.add_turn(sid, f"t{i}", f"第{i}轮任务 " + "内容" * 200, f"第{i}轮结果 " + "结果" * 200)
    b = await gm.conversation_block(sid, sm)
    _ck("超过阈值 → 早期轮次压成摘要", "更早的对话摘要：摘要#1" in b and len(sm.calls) == 1, (b[:200], len(sm.calls)))
    _ck("  …最近几轮保留原文", "第11轮结果" in b and "在桌面建 a.txt" not in b, b[-200:])
    _ck("  …第一轮进了压缩输入", any("在桌面建 a.txt" in x for x in sm.calls[0]))
    b2 = await gm.conversation_block(sid, sm)
    _ck("摘要落库，没新内容就不重复压", len(sm.calls) == 1 and "摘要#1" in b2, len(sm.calls))
    for i in range(12, 22):
        gm.add_turn(sid, f"t{i}", f"第{i}轮 " + "新" * 400, f"第{i}轮结果 " + "新" * 400)
    b3 = await gm.conversation_block(sid, sm)
    _ck("再超阈值 → 在旧摘要上接着压（滚动）",
        len(sm.calls) == 2 and "摘要#1" in "".join(sm.calls[1]) and "摘要#2" in b3, (len(sm.calls), b3[:120]))
    blk = await gm.prompt_block(session_id=sid, servers=["git"], llm=_SumModel(boom=True))
    _ck("压缩失败不挡任务：退回旧摘要+最近原文", "摘要#2" in blk and "## 记忆" in blk, blk[:200])

    # remember 工具：只写偏好，不能当验证证据
    _, _, tm, _, _ = await _run("mem", [T("remember", {"content": "以后 md 都用表格"}, "r1"),
                                        T("record_verification", {"method": "m", "evidence_call_ids": ["r1"],
                                                                  "passed": True}, "v1"),
                                        "结束"], env={"GENERAL_MEMORY": "true"})
    _ck("remember 写进长期记忆",
        tm.get("r1", "").startswith("已记住。") and any(m["content"] == "以后 md 都用表格" for m in gm.list_memories()), tm)
    _ck("remember 不能当验证证据", "不是取得真实结果的操作" in tm.get("v1", ""), tm.get("v1"))
    _, _, tm, _, _ = await _run("nomem", [T("remember", {"content": "关着也想记"}, "r2"), "结束"],
                                env={"GENERAL_MEMORY": "false"})
    _ck("记忆关闭 → 没有 remember 工具", tm.get("r2", "").startswith("Error")
        and not any(m["content"] == "关着也想记" for m in gm.list_memories()), tm.get("r2"))

    # 接口：查 / 删
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from v3.general_agents import routes as gr
    app = FastAPI()
    app.include_router(gr.general_router)
    c = TestClient(app)
    items = c.get("/general/memories").json()["items"]
    _ck("GET /general/memories 列出", any(i["content"] == "以后 md 都用表格" for i in items), items)
    mid = items[0]["id"]
    _ck("DELETE 一条", c.delete(f"/general/memories/{mid}").json()["ok"] and
        all(i["id"] != mid for i in c.get("/general/memories").json()["items"]))
    _ck("DELETE 不存在的 → 404", c.delete("/general/memories/999999").status_code == 404)
    _ck("清空", c.delete("/general/memories").json()["deleted"] >= 1 and c.get("/general/memories").json()["items"] == [])
    _ck("跨源请求被拒", c.get("/general/memories", headers={"Origin": "http://evil.example"}).status_code == 403)


def test_text_only() -> None:
    from v3.general_agents.gates import content_text, text_only
    print("\n[非文本块]")
    m = ToolMessage(content=[{"type": "text", "text": "前"}, {"type": "file", "base64": "QUJD", "mime_type": "application/pdf"},
                             {"type": "image", "base64": "QUJD", "mime_type": "image/png"}], tool_call_id="x")
    out = text_only(m)
    _ck("file / image 块换成文字说明（DeepSeek 不收 file 块，10-15 真机 400）",
        all(c["type"] == "text" for c in out.content) and "application/pdf" in content_text(out.content), out.content)
    s = ToolMessage(content="纯文本", tool_call_id="y")
    _ck("纯文本原样", text_only(s) is s)


def names_of(evs) -> list[str]:
    return [e for e, _ in evs]


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="general_verify_")
    os.environ["SKILLS_DIR"] = str(Path(tmp) / "skills")
    shutil.copytree(REPO / "v3" / "skills" / "general", Path(tmp) / "skills" / "general")
    (Path(tmp) / "skills" / "mcp").mkdir(parents=True)
    os.environ["MCP_CONNECT_TIMEOUT"] = "30"
    for k in ("GENERAL_MAX_TOOL_CALLS", "GENERAL_MAX_SECONDS", "MCP_FS_DIRS"):
        os.environ.pop(k, None)
    # 假模型的脚本不能被"交付后提取记忆"那次调用吃掉；记忆在 test_memory 里单独开
    os.environ["GENERAL_MEMORY"] = "false"
    cwd = os.getcwd()
    os.chdir(tmp)   # workspace 是相对 cwd 的 output/<tid>，别写进仓库
    print(f"临时目录：{tmp}")
    try:
        asyncio.run(test_toolset())
        asyncio.run(test_violations())
        asyncio.run(test_work_dir())
        asyncio.run(test_documents())
        asyncio.run(test_stateful_mcp())
        asyncio.run(test_code_search_kind())
        test_command_env()
        asyncio.run(test_review_and_misc())
        test_http()
        test_places()
        test_text_only()
        asyncio.run(test_memory())
    finally:
        os.chdir(cwd)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n合计 {len(_PASS)} PASS / {len(_FAIL)} FAIL")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
