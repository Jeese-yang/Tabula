"""MCP 工坊离线验收（G1）。不调 LLM、不碰生产注册表和 .env。

用假 MCP server（_fake_server.py）跑真实 stdio 连接，planner / prose 用桩。
跑法（仓库根）：
    PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.studios.verify_mcp_studio
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

_PASS: list[str] = []
_FAIL: list[str] = []
FAKE = str(Path(__file__).resolve().parents[2] / "mcp_studio" / "_fake_server.py")
MPC_JSON = Path(__file__).resolve().parents[2] / "docs_开发日志" / "mpc.json"


def _ck(name: str, ok: bool, detail: str = "") -> None:
    (_PASS if ok else _FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  — {detail}"))


# ------------------------------------------------------------------ 纯函数

def test_risk() -> None:
    from mcp.types import ToolAnnotations
    from v3.mcp_studio.risk import classify
    print("\n[risk]")
    _ck("readOnlyHint=true → read", classify("read_file", ToolAnnotations(readOnlyHint=True)) == "read")
    _ck("destructiveHint=true → write（哪怕名字像读）",
        classify("get_x", ToolAnnotations(readOnlyHint=True, destructiveHint=True)) == "write")
    _ck("readOnlyHint=false → write", classify("git_status", ToolAnnotations(readOnlyHint=False)) == "write")
    _ck("无 annotations + get_* → read_guess", classify("get_issue") == "read_guess")
    _ck("camelCase listPullRequests → read_guess（pull request 是名词）",
        classify("listPullRequests") == "read_guess" and classify("get_pull_request") == "read_guess")
    _ck("…但 merge_pull_request / git_pull 仍是 write",
        classify("merge_pull_request") == "write" and classify("git_pull") == "write")
    _ck("读写动词都有 → write（写优先）", classify("read_and_delete") == "write")
    _ck("readOnly 声明但名字含写动词 → write（宁可多确认）",
        classify("create_report", ToolAnnotations(readOnlyHint=True)) == "write")
    _ck("看不出 → unknown", classify("frobnicate") == "unknown")
    _ck("postgres 的 query → read_guess", classify("query") == "read_guess")


def test_parse_import() -> None:
    from v3.mcp_studio.models import is_placeholder, normalize_name, parse_import
    print("\n[parse_import]")
    _ck("键名规范化 GitHub_Server → github-server", normalize_name("GitHub_Server") == "github-server")
    _ck("纯中文键 → 空（不替用户起名）", normalize_name("文件系统") == "")
    _ck("占位符识别", all(is_placeholder(v) for v in ("", "<token>", "your_key", "***", "xxx"))
        and not is_placeholder("ghp_abc123"))

    drafts = parse_import(json.loads(MPC_JSON.read_text(encoding="utf-8")))
    names = [d["name"] for d in drafts]
    _ck("mpc.json 解析出 4 个", names == ["filesystem", "git", "github", "postgres"], str(names))
    _ck("全部识别为 stdio 且无错", all(d.get("transport") == "stdio" and not d.get("error") for d in drafts),
        str([d.get("error") for d in drafts]))
    gh = drafts[2]
    _ck("github 的 env 键被抽出", list(gh["env"]) == ["GITHUB_PERSONAL_ACCESS_TOKEN"])

    one = parse_import({"name": "remote", "url": "https://x.example/mcp", "headers": {"Authorization": "Bearer t"}})
    _ck("单个表单 + url → streamable_http，header 进 headers_raw",
        one[0].get("transport") == "streamable_http" and one[0]["headers_raw"] == {"Authorization": "Bearer t"})
    sse = parse_import({"mcpServers": {"s": {"url": "https://x/sse", "type": "sse"}}})
    _ck("type=sse → sse", sse[0].get("transport") == "sse")
    bad = parse_import({"mcpServers": {"a": {"args": ["x"]}, "文件": {"command": "x"}, "A": {"command": "y"}}})
    _ck("缺 command / 中文名 / 规范化后重名 → 各自报错，互不影响",
        [bool(d.get("error")) for d in bad] == [True, True, True], str(bad))
    _ck("非对象入参 → 报错", parse_import([1, 2])[0].get("error"))


def test_skill_check() -> None:
    from v3.mcp_studio.skill_build import build_skill_md
    from v3.mcp_studio.skill_check import check_skill
    print("\n[skill_check]")
    schema = {"type": "object", "properties": {"note_id": {"type": "string"}}, "required": ["note_id"]}
    tools = [
        {"name": "get_note", "description": "读笔记", "risk": "read_guess", "required": ["note_id"],
         "input_schema": schema, "trial": {"tried": True, "ok": True, "args": {"note_id": "a"},
                                           "result_digest": "第一条笔记", "latency_ms": 5}},
        {"name": "delete_note", "description": "删", "risk": "write", "required": ["note_id"],
         "input_schema": schema, "trial": {"tried": False, "skip_reason": "写类"}},
    ]
    entry = {"transport": "stdio", "command": "python", "args": ["x.py"]}
    md = build_skill_md("fake", entry, tools, {"description": "测试: 带冒号 \"引号\" 的描述"})
    _ck("代码组装的 skill 自过校验", check_skill(md, "fake", tools) == [], str(check_skill(md, "fake", tools)))
    md_fb = build_skill_md("fake", entry, tools, None)
    _ck("LLM 文字缺失时兜底也自过", check_skill(md_fb, "fake", tools) == [])

    forged = md.replace('"note_id": "a"', '"note_id": "zzz"')
    _ck("示例入参被改 → 不是实录，拒",
        any("不是一次成功试调的实录" in e for e in check_skill(forged, "fake", tools)))
    _ck("frontmatter name 不对 → 拒", any("name 必须是" in e for e in check_skill(md, "other", tools)))
    no_unv = md.split("## 未验证的工具")[0]
    _ck("删掉未验证一节 → 拒", any("未验证" in e for e in check_skill(no_unv, "fake", tools)))
    ghost = md + '\n```json\n{"tool": "nope", "args": {}}\n```\n'
    _ck("示例里出现不存在的工具 → 拒", any("不存在" in e for e in check_skill(ghost, "fake", tools)))

    # 与 deepagents 的解析器对一遍：它解析失败会**静默跳过**整个 skill
    from deepagents.middleware.skills import _parse_skill_metadata
    meta = _parse_skill_metadata(md, "/skills/mcp/mcp-fake/SKILL.md", "mcp-fake")
    _ck("deepagents 能解析出 name/description",
        meta is not None and meta["name"] == "mcp-fake" and "冒号" in meta["description"], str(meta))


def test_classify_status() -> None:
    from v3.mcp_studio.models import classify_status
    print("\n[classify_status]")
    _ck("全成功 → ok", classify_status([{"tried": True, "ok": True}], True)[0] == "ok")
    _ck("有成功 + 写工具没试调 → 仍是 ok（写工具按设计不试调）",
        classify_status([{"tried": True, "ok": True}, {"tried": False, "triable": False}], True)[0] == "ok")
    _ck("有成功 + 只读工具没能试调 → degraded",
        classify_status([{"tried": True, "ok": True}, {"tried": False, "triable": True}], True)[0] == "degraded")
    _ck("有成功 + 只读工具试调失败 → degraded",
        classify_status([{"tried": True, "ok": True}, {"tried": True, "ok": False}], True)[0] == "degraded")
    _ck("0 成功（全失败）→ failed", classify_status([{"tried": True, "ok": False}], True)[0] == "failed")
    _ck("0 成功（全没试调）→ failed（无结果不成闸）", classify_status([{"tried": False}], True)[0] == "failed")
    _ck("有成功但 skill 不过 → failed", classify_status([{"tried": True, "ok": True}], False)[0] == "failed")


# ------------------------------------------------------------------ 端到端（真 stdio）

def _fake_entry(name: str, mode: str, env: dict | None = None) -> dict:
    return {"name": name, "transport": "stdio", "command": sys.executable,
            "args": [FAKE, mode], "env": env or {}}


async def _planner_ok(entry, tools, ctx):
    return {"get_note": {"note_id": "a"}, "search_notes": {"keyword": "第一"}}


async def _planner_none(entry, tools, ctx):
    return None


async def _planner_bad(entry, tools, ctx):
    return {"get_note": {"note_id": 123}}


async def _prose(entry, tools):
    return {"description": "假 server：读写笔记", "tool_notes": {"get_note": "note_id 先用 server_info 查"},
            "cautions": ["broken_status 当前不可用"]}


async def test_e2e() -> None:
    from v3.mcp_studio.registry import activation_problems, apply_mcp_command, get_entry, skill_path
    from v3.mcp_studio.verify_flow import verify_server
    print("\n[e2e 真 stdio]")

    def add(name, mode, env=None):
        r = apply_mcp_command({"action": "add", "draft": _fake_entry(name, mode, env)})
        assert r["ok"], r
        return r

    events: list[dict] = []
    add("fake", "normal")
    _ck("新增 → pending + 停用", get_entry("fake")["status"] == "pending" and not get_entry("fake")["enabled"])
    _ck("pending 不能激活", not apply_mcp_command({"action": "activate", "name": "fake"})["ok"])

    r = await verify_server("fake", planner=_planner_ok, prose_writer=_prose, emit=events.append)
    e = get_entry("fake")
    by = {t["name"]: t for t in e["tools"]}
    _ck("normal → degraded", r["status"] == "degraded", str(r))
    _ck("写类 delete_note 没被试调", by["delete_note"]["trial"].get("tried") is False)
    _ck("unknown frobnicate 没被试调", by["frobnicate"]["trial"].get("tried") is False)
    _ck("无 annotations 的 get_note 按 read_guess 试调成功",
        by["get_note"]["risk"] == "read_guess" and by["get_note"]["trial"].get("ok") is True)
    _ck("报错的 broken_status 记为失败且带原因",
        by["broken_status"]["trial"].get("ok") is False and "backend down" in by["broken_status"]["trial"].get("error", ""))
    _ck("SKILL.md 落盘", skill_path("fake").is_file())
    _ck("事件：有 mcp_step / mcp_trial / mcp_verified",
        {ev["type"] for ev in events} >= {"mcp_step", "mcp_trial", "mcp_verified"})
    _ck("注册表里没有凭证值字段", "env" not in e and "headers_raw" not in e)

    act = apply_mcp_command({"action": "activate", "name": "fake"})
    _ck("degraded 可激活", act["ok"] and get_entry("fake")["enabled"], str(act))

    # 篡改 SKILL.md：激活闸后端重验，不信磁盘上的 status
    sp = skill_path("fake")
    good = sp.read_text(encoding="utf-8")
    sp.write_text(good.replace('"note_id": "a"', '"note_id": "zzz"'), encoding="utf-8")
    _ck("SKILL.md 被改出非实录示例 → 激活闸拒",
        any("SKILL.md 校验不过" in p for p in activation_problems(get_entry("fake"))))
    sp.write_text(good, encoding="utf-8")

    # 重新验证：工具清单变了 → diff
    entry = get_entry("fake")
    entry_v2 = {**_fake_entry("fake", "v3")}
    add("fake", "v3")
    r2 = await verify_server("fake", planner=_planner_ok, prose_writer=_prose)
    _ck("重新验证给出 diff（+search_notes / -list_notes）",
        r2["diff"] == {"added": ["search_notes"], "removed": ["list_notes"]}, str(r2.get("diff")))
    _ = entry, entry_v2

    # 已激活的变成 failed → 自动停用
    apply_mcp_command({"action": "activate", "name": "fake"})
    add("fake", "allfail")
    # add 会把 enabled 重置为 False；为了测"验证结果导致自动停用"，直接把它置回 True
    from v3.mcp_studio import registry as reg
    ents = reg.load_registry()
    next(x for x in ents if x["name"] == "fake")["enabled"] = True
    reg._save(ents)
    r3 = await verify_server("fake", planner=_planner_ok)
    _ck("allfail → failed", r3["status"] == "failed", str(r3))
    _ck("已激活的变 failed → 自动停用并记原因",
        r3["auto_disabled"] and not get_entry("fake")["enabled"] and get_entry("fake").get("auto_disabled_reason"))
    _ck("failed 不能激活", not apply_mcp_command({"action": "activate", "name": "fake"})["ok"])

    add("wo", "writeonly")
    r = await verify_server("wo", planner=_planner_ok)
    _ck("只有写工具 → failed（没有可安全试调的工具）",
        r["status"] == "failed" and "没有可安全试调" in r["reason"], str(r))

    add("emp", "empty")
    r = await verify_server("emp", planner=_planner_ok)
    _ck("空返回不算可用证据 → failed", r["status"] == "failed", str(r))

    add("np", "normal")
    r = await verify_server("np", planner=_planner_none)
    gn = next(t for t in get_entry("np")["tools"] if t["name"] == "get_note")
    _ck("planner 返回 None → 有参工具标「规划没有完成」，不算成功",
        gn["trial"].get("tried") is False and "规划没有完成" in gn["trial"].get("skip_reason", ""), str(gn["trial"]))
    _ck("…但无参工具仍成功 → degraded（不整体作废）", r["status"] == "degraded", str(r))

    seen_prev: list[str] = []

    async def _planner_retry(entry, tools, ctx):
        # 第一次编错（不存在的 ID），看到上次报错后改对
        out = {}
        for t in tools:
            if t["name"] != "get_note":
                continue
            if t["trial"].get("tried"):
                seen_prev.append(t["trial"].get("error", ""))
                out["get_note"] = {"note_id": "a"}
            else:
                out["get_note"] = {"note_id": "zzz"}
        return out

    add("rt", "normal")
    await verify_server("rt", planner=_planner_retry)
    gn = next(t for t in get_entry("rt")["tools"] if t["name"] == "get_note")
    _ck("编参错了 → 带着报错重编一次 → 成功，并保留上次失败记录",
        gn["trial"].get("ok") is True and gn["trial"].get("previous", {}).get("args") == {"note_id": "zzz"}
        and seen_prev and "not found" in seen_prev[0], str(gn["trial"]))

    async def _planner_same(entry, tools, ctx):
        return {"get_note": {"note_id": "zzz"}}

    add("rs", "normal")
    await verify_server("rs", planner=_planner_same)
    gn = next(t for t in get_entry("rs")["tools"] if t["name"] == "get_note")
    _ck("重编出的入参和上次一样 → 不重调，保留失败",
        gn["trial"].get("ok") is False and "previous" not in gn["trial"], str(gn["trial"]))

    add("bp", "normal")
    await verify_server("bp", planner=_planner_bad)
    gn = next(t for t in get_entry("bp")["tools"] if t["name"] == "get_note")
    _ck("编出的入参不合 schema → 不调，标原因",
        gn["trial"].get("tried") is False and "schema" in gn["trial"].get("skip_reason", ""), str(gn["trial"]))

    r = apply_mcp_command({"action": "add", "draft": {
        "name": "nocmd", "transport": "stdio", "command": "definitely-not-a-cmd-xyz", "args": [], "env": {}}})
    r = await verify_server("nocmd")
    _ck("命令不存在 → failed 且说清楚", r["status"] == "failed" and "找不到命令" in r["reason"], str(r))

    r = apply_mcp_command({"action": "add", "draft": _fake_entry("cred", "normal", {"FAKE_TOKEN": "<your token>"})})
    _ck("占位符凭证不写 .env，记进 placeholders",
        r["placeholders"] == ["FAKE_TOKEN"] and "FAKE_TOKEN" not in os.environ, str(r))
    r = await verify_server("cred", planner=_planner_ok)
    _ck("凭证未填 → failed，原因点名键", r["status"] == "failed" and "FAKE_TOKEN" in r["reason"], str(r))

    r = apply_mcp_command({"action": "add", "draft": _fake_entry("cred2", "normal", {"FAKE_TOKEN2": "real-secret-1"})})
    env_text = Path(os.environ["V3_ENV_FILE"]).read_text(encoding="utf-8")
    yml = (Path(os.environ["SKILLS_DIR"]) / "mcp" / "_mcp_servers.yaml").read_text(encoding="utf-8")
    _ck("真凭证进 .env，注册表只有键名",
        "FAKE_TOKEN2=real-secret-1" in env_text and "real-secret-1" not in yml and "FAKE_TOKEN2" in yml)

    d = apply_mcp_command({"action": "delete", "name": "fake"})
    _ck("删除：条目和 skill 目录都没了，提示残留凭证键",
        d["ok"] and get_entry("fake") is None and not skill_path("fake").parent.exists())


def test_http() -> None:
    """G5 接口：只挂 mcp_router 的小 app（不 import v3.main，免得 load_dotenv 传染真凭证）。"""
    print("\n[HTTP 接口]")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from v3.mcp_studio.routes import mcp_router
    for k in ("API_KEY", "MODEL_NAME"):
        os.environ.pop(k, None)          # 不调 LLM：planner=None
    app = FastAPI()
    app.include_router(mcp_router)
    c = TestClient(app)
    form = {"mcpServers": {"hfake": {"command": sys.executable, "args": [FAKE, "normal"],
                                     "env": {"HFAKE_TOKEN": "<YOUR_TOKEN>"}},
                           "坏名字": {"command": "x"}}}
    evil = {"origin": "https://evil.example.com"}
    _ck("外部网页来源 → 403（新增会执行本机命令）",
        c.post("/mcp-servers", json=form, headers=evil).status_code == 403
        and c.get("/mcp-servers", headers=evil).status_code == 403)
    r = c.post("/mcp-servers", json=form, headers={"origin": "http://127.0.0.1:5173"})
    j = r.json()
    _ck("新增：合法的入表、非法名进 failed、占位凭证提示",
        r.status_code == 200 and [a["name"] for a in j["added"]] == ["hfake"]
        and j["added"][0]["placeholders"] == ["HFAKE_TOKEN"] and len(j["failed"]) == 1, j)
    _ck("坏 JSON → 400", c.post("/mcp-servers", content=b"{oops").status_code == 400)
    s = next(x for x in c.get("/mcp-servers").json()["servers"] if x["name"] == "hfake")
    _ck("列表：pending、停用、凭证只给键名和是否已填",
        s["status"] == "pending" and not s["enabled"] and s["credentials"] == [{"key": "HFAKE_TOKEN", "filled": False}], s)
    r = c.post("/mcp-servers/hfake/activate")
    _ck("没验证就激活 → 409", r.status_code == 409, r.json())

    # sse_starlette 的 AppStatus.should_exit_event 是模块级的，绑在第一次请求的事件循环上；
    # TestClient 每个请求新开一个循环 → 第二次 SSE 报 "bound to a different event loop"。
    # 只是测试环境的问题（真服务只有一个循环），每次 SSE 前清掉。
    from sse_starlette.sse import AppStatus

    def sse(path: str) -> str:
        AppStatus.should_exit_event = None
        with c.stream("POST", path) as resp:
            return "".join(resp.iter_text())

    # 凭证未填 → 验证在 preflight 就失败
    body = sse("/mcp-servers/hfake/verify")
    _ck("凭证未填：验证 SSE 走完、结论 failed", "event: mcp_verified" in body and '"status": "failed"' in body
        and "event: done" in body, body[-400:])

    os.environ["HFAKE_TOKEN"] = "x"
    body = sse("/mcp-servers/hfake/verify")
    events = [ln[7:] for ln in body.splitlines() if ln.startswith("event: ")]
    _ck("验证 SSE：metadata → mcp_step/mcp_trial → mcp_verified → done",
        events[0] == "metadata" and "mcp_trial" in events and events[-2:] == ["mcp_verified", "done"], events)
    d = c.get("/mcp-servers/hfake").json()
    _ck("详情：degraded（有参工具没模型编参）、带 SKILL.md 原文和未验证工具",
        d["status"] == "degraded" and d["skill_md"].startswith("---") and "get_note" in d["unverified"], d["status"])
    r = c.post("/mcp-servers/hfake/activate")
    _ck("验证后激活 → 200 enabled", r.status_code == 200 and r.json()["server"]["enabled"], r.json())
    _ck("停用 → 200", c.post("/mcp-servers/hfake/deactivate").json()["server"]["enabled"] is False)
    _ck("不存在的 → 404", c.post("/mcp-servers/nope/verify").status_code == 404
        and c.get("/mcp-servers/nope").status_code == 404)
    r = c.delete("/mcp-servers/hfake")
    _ck("删除：返回残留凭证键", r.status_code == 200 and r.json()["env_keys_left"] == ["HFAKE_TOKEN"], r.json())
    os.environ.pop("HFAKE_TOKEN", None)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="mcp_verify_")
    os.environ["SKILLS_DIR"] = str(Path(tmp) / "skills")
    os.environ["V3_ENV_FILE"] = str(Path(tmp) / ".env")
    os.environ["MCP_CONNECT_TIMEOUT"] = "30"
    os.environ.pop("FAKE_TOKEN", None)
    print(f"临时目录：{tmp}")
    test_risk()
    test_parse_import()
    test_skill_check()
    test_classify_status()
    asyncio.run(test_e2e())
    test_http()
    print(f"\n合计 {len(_PASS)} PASS / {len(_FAIL)} FAIL")
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
