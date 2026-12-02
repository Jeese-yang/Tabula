"""T13 验收：通用助手工具经验（供给 + 适配器 + 注入 + 反馈）。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T13

  [1] 失败→成功 1 条、类别正确、fixed=True；只失败 fixed=False；拒绝 / 预算 / 重复拦截不产出
  [2] ★ 脱敏：不出现工作目录绝对路径、用户名；值截断
  [3] tool_fix 在 WIKI_ONLY_STAGES，classic 检索看不到
  [4] 适配器：srv=A 的模式，可用服务含 A 能召回、只有 B 召回不到；条数受限
  [5] ★ classic / 空库：create_general_agent 的 system prompt 与改动前一致；有库时追加工具经验段
  [6] 只记 relapse（又犯）；用了没错 / 没调用都不记；措辞用"当时"
  [7] 真机报错原文归类 + 工作目录外路径脱敏 + 脚本 bug 不收
  [8] 注入取最新的已修复实例（首次没修好、后来修好 → prompt 里要有成功写法）
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"
os.environ["LESSON_ENGINE"] = "classic"
os.environ["GENERAL_MEMORY"] = "false"

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


HOME = "C:\\Users\\zhangsan"
WD = "C:/Users/zhangsan/Desktop/发票整理"


def _c(tool, ok, digest, args=None, rejected=False):
    return {"tool": tool, "ok": ok, "digest": digest, "args": args or {}, "rejected": rejected}


def _record(tid, calls, task="把桌面发票整理成表"):
    return {"thread_id": tid, "task": task, "work_dir": WD,
            "calls": {f"c{i}": c for i, c in enumerate(calls)}}


REC_MAIN = _record("t13_main", [
    _c("read_file", False, "Error: File '/发票/1月.pdf' not found", {"file_path": "/发票/1月.pdf"}),
    _c("ls", True, "1月发票.pdf", {"path": "/"}),
    _c("read_file", True, "内容……", {"file_path": "/1月发票.pdf"}),
    _c("git_git_status", False, "Error: validation error: Field required repo_path",
       {"x": "C:\\Users\\zhangsan\\Desktop\\发票整理\\repo"}),
    _c("git_git_status", False, "Error: validation error: Field required repo_path", {}),
    # 只失败：从没成功
    _c("execute", False, "'jq' 不是内部或外部命令，也不是可运行的程序 [Command failed with exit code 1]",
       {"command": "jq . " + "C:\\Users\\zhangsan\\Desktop\\发票整理\\a.json " + "x" * 200}),
    # 不该产出的
    _c("execute", False, "用户拒绝", {"command": "del *"}, rejected=True),
    _c("write_file", False, "工具调用已达 60 次", {"file_path": "/a"}),
    _c("ls", False, "同样的调用已做过 3 次", {"path": "/"}),
    _c("record_verification", False, "Error: 验证记录被拒", {}),
])
SERVERS = ["git", "fs"]


def main() -> int:  # noqa: C901
    from loguru import logger
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import general as G
    from v3.lesson_wiki import store as S
    from v3.lesson_wiki.adapter import get_adapter
    from v3.lesson_wiki.harvest import general as H
    from v3.tools import lesson_meta as LM

    print("=" * 60)
    print("T13：通用助手工具经验")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t13_"))
    old_dir = MA.LESSONS_DIR
    msgs: list[str] = []
    sink = logger.add(lambda m: msgs.append(str(m)), level="INFO")
    try:
        lessons = tmp / "memory" / "lessons"
        MA.LESSONS_DIR = lessons
        db = lessons.parent / S.DB_NAME

        # ====================================================
        print("\n[1] 供给")
        evs = H.harvest_tool_events(REC_MAIN, servers=SERVERS, home=HOME)
        by = {(e["scene"]["server"], e["scene"]["tool"], e["scene"]["err"]): e for e in evs}
        check("产出 3 条（read_file 路径不存在 / git 参数缺失 / execute 命令不存在）",
              set(by) == {("builtin", "read_file", "path_missing"), ("git", "git_status", "bad_args"),
                          ("builtin", "execute", "cmd_not_found")}, f"{list(by)}")
        rf = by.get(("builtin", "read_file", "path_missing")) or {}
        det = (rf.get("action") or {}).get("detail") or {}
        check("★ 失败→成功：fixed=True，ok_args 是成功那次的参数，正文带成功写法",
              det.get("fixed") is True and det.get("ok_args") == {"file_path": "/1月发票.pdf"}
              and "/1月发票.pdf" in rf.get("lesson", ""), f"{det} / {rf.get('lesson')}")
        g = by.get(("git", "git_status", "bad_args")) or {}
        gd = g["action"]["detail"] if g else {}
        check("同类错误聚合：git 失败 2 次 → times=2、fixed=False（没成功过）、无 ok_args",
              gd.get("times") == 2 and gd.get("fixed") is False and "ok_args" not in gd, f"{gd}")
        check("事件字段：intent/dp/stage/kind",
              all((e["intent"], e["decision_point"], e["stage"], e["kind"])
                  == ("general", "tool_use", "tool_fix", "pitfall") for e in evs))
        check("被拒绝 / 预算 / 重复拦截 / 闸工具不产出",
              not any(e["scene"]["tool"] in ("record_verification",) for e in evs)
              and by.get(("builtin", "execute", "cmd_not_found"), {}).get("action", {})
                    .get("detail", {}).get("times") == 1
              and not any(e["scene"]["tool"] == "write_file" for e in evs)
              and sum(1 for e in evs if e["scene"]["tool"] == "ls") == 0)
        cls = H.classify_tool_error
        check("分类表抽查", [cls(s)[0] for s in (
            "Error: D:/x 不在工作目录 D:/w 里", "UnicodeDecodeError: 'utf-8' codec can't decode",
            "Error: Command timed out after 120 seconds", "PermissionError: [Errno 13] Permission denied",
            "Error: String not found in file: 'abc'", "ClosedResourceError", "Error: 工具 x 抛异常：KeyError: 'a'")]
              == ["path_outside", "encoding", "timeout", "permission", "edit_no_match", "mcp_down", "other"])
        check("other 带异常类型", cls("Error: 工具 x 抛异常：KeyError: 'a'") == ("other", "KeyError"))
        check("server 拆分：最长前缀；对不上 → builtin",
              H.split_tool("git_git_status", ["git", "git_git"]) == ("git_git", "status")
              and H.split_tool("read_file", SERVERS) == ("builtin", "read_file"))

        # ====================================================
        print("\n[2] 脱敏")
        blob = json.dumps(evs, ensure_ascii=False)
        check("★ 不出现工作目录 / 主目录绝对路径（正反斜杠都查）",
              all(s.lower() not in blob.lower() for s in
                  (WD, WD.replace("/", "\\\\"), "C:\\\\Users\\\\zhangsan", "C:/Users/zhangsan")), blob[:300])
        check("★ 不出现用户名", "zhangsan" not in blob.lower())
        check("工作目录换成 {WORK_DIR}", "{WORK_DIR}" in blob)
        ex = by[("builtin", "execute", "cmd_not_found")]["action"]["detail"]["fail_args"]["command"]
        check("值截断到 80 字", len(ex) <= H.VALUE_MAX and ex.endswith("…"), f"{len(ex)} {ex}")
        check("不存工具返回原文", "不是内部或外部命令" not in blob and "内容……" not in blob)
        check("scrub_text：工作目录在主目录下时优先换工作目录",
              H.scrub_text(WD + "/a.txt", work_dir=WD, home=HOME) == "{WORK_DIR}/a.txt"
              and H.scrub_text("C:\\Users\\zhangsan\\Downloads\\b", work_dir=WD, home=HOME) == "~\\Downloads\\b")

        # ====================================================
        print("\n[3] WIKI_ONLY_STAGES / classic")
        check("tool_fix 登记", "tool_fix" in LM.WIKI_ONLY_STAGES)
        check("决策点枚举有 general/tool_use", LM.DECISION_POINTS.get("general") == ("tool_use",))
        stat = G.after_task(REC_MAIN, [], SERVERS, lesson_dir=lessons, db_path=db, home=HOME)
        check("after_task 写 3 条 L1 并编译", stat["events"] == 3 and (stat["compiled"] or {}).get("compiled") == 3,
              f"{stat}")
        n_l1 = sum(1 for _ in LM.iter_lesson_records(lessons, intent="general"))
        check("L1 落在 lessons/general/", n_l1 == 3 and (lessons / "general").is_dir(), f"{n_l1}")
        os.environ["LESSON_ENGINE"] = "classic"
        cl = MA.get_lessons_for_stage("tool_builtin", limit=10, intent="general")
        cl2 = MA.get_lessons_for_stage("tool_git", limit=10)
        check("★ classic 检索看不到 tool_fix 事件", cl == [] and cl2 == [], f"{cl} {cl2}")
        check("classic：prompt_section 返回空、不查库", G.prompt_section(SERVERS, db_path=db) == ("", []))

        # ====================================================
        print("\n[4] 适配器召回")
        os.environ["LESSON_ENGINE"] = "wiki"
        ad = get_adapter("general")
        check("签名格式", ad.signature(rf) == "general|tool_use|srv:builtin|tool:read_file|err:path_missing",
              ad.signature(rf))
        hits = G.search_tool_patterns(["git"], limit=5, db_path=db)
        srvs = sorted(G._scene_of_sig(h["pattern"]["signature"])["server"] for h in hits)
        check("★ 可用服务含 git → git + builtin 都召回", srvs == ["builtin", "builtin", "git"], f"{srvs}")
        hits_b = G.search_tool_patterns(["fs"], limit=5, db_path=db)
        check("★ 只有 fs → git 的经验召回不到",
              all("srv:git|" not in h["pattern"]["signature"] for h in hits_b) and len(hits_b) == 2,
              f"{[h['pattern']['signature'] for h in hits_b]}")
        check("条数受 limit", len(G.search_tool_patterns(["git"], limit=1, db_path=db)) == 1)
        os.environ["LESSON_PER_DECISION_LIMIT"] = "2"
        txt, inj = G.prompt_section(["git"], db_path=db)
        check("LESSON_PER_DECISION_LIMIT=2 → 2 条，轮流取（git 也有份）",
              len(inj) == 2 and {i["server"] for i in inj} == {"git", "builtin"}, f"{inj}")
        os.environ.pop("LESSON_PER_DECISION_LIMIT", None)
        txt, inj = G.prompt_section(["git"], db_path=db)
        check("段落标题 + 成功写法示例", txt.startswith("## 工具经验") and "/1月发票.pdf" in txt, txt)

        # ====================================================
        print("\n[5] system prompt 逐字节")
        from v3.tests.studios.verify_general_agents import ScriptModel
        from v3.general_agents import agent as AG
        from v3.general_agents.prompts import build_prompt
        from v3.general_agents.web_search import enabled as search_enabled
        wd = tmp / "wd"
        wd.mkdir()

        async def _build(tid):
            h = await AG.create_general_agent(thread_id=tid, llm=ScriptModel(main=[]), shell_backend="off",
                                              entries=[], work_dir=wd)
            h.close()
            return h
        base = build_prompt(shell="off", root=wd.resolve().as_posix(),
                            mcp_index=AG.skill_index([], {}, set()), memory=None, search_on=search_enabled())
        os.environ["LESSON_ENGINE"] = "classic"
        h1 = asyncio.run(_build("t13_p1"))
        check("★ classic：prompt 与改动前（直接 build_prompt）逐字节一致、不注入",
              h1.system_prompt == base and h1.lesson_injected == [])
        os.environ["LESSON_ENGINE"] = "wiki"
        empty = tmp / "empty" / "memory" / "lessons"
        MA.LESSONS_DIR = empty
        h2 = asyncio.run(_build("t13_p2"))
        check("★ wiki + 空库：prompt 逐字节一致", h2.system_prompt == base and h2.lesson_injected == [])
        MA.LESSONS_DIR = lessons
        h3 = asyncio.run(_build("t13_p3"))
        check("wiki + 有库：前缀不变、末尾追加工具经验段（无 MCP → 只有 builtin）",
              h3.system_prompt.startswith(base) and "## 工具经验" in h3.system_prompt[len(base):]
              and h3.lesson_injected and all(i["server"] == "builtin" for i in h3.lesson_injected),
              f"{h3.lesson_injected}")
        bad = lessons.parent / "bad.db"
        bad.write_text("not sqlite")
        msgs.clear()
        check("模式库损坏 → 不注入、告警", G.prompt_section(["git"], db_path=bad) == ("", [])
              and any("查阅工具经验失败" in m for m in msgs))

        # ====================================================
        print("\n[6] 只记 relapse（2026-11-12 真机：hit 判不准，不再记）")
        _, inj = G.prompt_section(["git"], db_path=db)
        rec2 = _record("t13_fb", [
            _c("read_file", True, "ok", {"file_path": "/1月发票.pdf"}),                        # 用了、没错 → 不记
            _c("git_git_status", False, "Error: validation error: Field required repo_path", {}),  # 又犯 → relapse
            # execute 没调用 → 不记
        ])
        evs2 = H.harvest_tool_events(rec2, servers=SERVERS, home=HOME)
        fb = G.build_feedback(rec2, inj, evs2)
        t = {(f["pattern_signature"].split("|tool:")[1].split("|")[0]): f["feedback_type"] for f in fb}
        check("★ git_status 又犯 → relapse；read_file（没错）/ execute（没调用）→ 都不记",
              t == {"git_status": "relapse"} and all(f["feedback_type"] == "relapse" for f in fb), f"{t}")
        check("没注入的不算（空 injected → 空）", G.build_feedback(rec2, [], evs2) == [])
        st2 = G.after_task(rec2, inj, SERVERS, lesson_dir=lessons, db_path=db, home=HOME)
        with S.open_db(db) as conn:
            pats = {p["signature"]: p for p in S.list_patterns(conn, intent="general")}
        git_p = pats["general|tool_use|srv:git|tool:git_status|err:bad_args"]["stats"]
        rf_p = pats["general|tool_use|srv:builtin|tool:read_file|err:path_missing"]["stats"]
        check("relapse 落 L1 并编译进计数；read_file 的 hit 始终为 0",
              st2["feedback"] == 1 and git_p.get("relapse_count") == 1 and rf_p.get("hit_count") == 0
              and git_p.get("instances") == 2, f"{st2} {rf_p} {git_p}")
        check("措辞用'当时'不用'本次 / 本任务'（会注入到以后的任务里）",
              "当时失败" in rf["lesson"] and "本次" not in rf["lesson"] and "本任务" not in rf["lesson"],
              rf["lesson"])
        msgs.clear()
        st3 = G.after_task({"thread_id": "t13_bad", "calls": "oops"}, None, SERVERS,
                           lesson_dir=lessons, db_path=db)
        check("坏记录不抛、告警写清哪一步", st3["events"] == 0 and any("任务后提取事件失败" in m for m in msgs),
              f"{st3}")
        check("没失败的任务：0 事件、不编译", G.after_task(_record("t13_ok", [_c("ls", True, "a")]), [], SERVERS,
                                               lesson_dir=lessons, db_path=db)["compiled"] is None)

        # ====================================================
        print("\n[7] 真机报错原文（2026-11-10 真机 + 历史 54 个任务）")
        real = [
            ("Error executing tool git_status: D:\\桌面", None, "not_git_repo"),
            ("Error executing tool git_log: D:\\桌面\\bate", None, "not_git_repo"),
            ("Cannot write to /_make_xlsx.py because it already exists. Read and then make an edit, "
             "or write to a new path.", None, "file_exists"),
            ("Error reading file '/23.7.pdf': 'utf-8' codec can't decode byte 0xe2 in position 10: "
             "invalid continuation byte", {"file_path": "/23.7.pdf"}, "binary_file"),
            ("Error reading file '/_dump.txt': 'utf-8' codec can't decode byte 0xff in position 0: "
             "invalid start byte", {"file_path": "/_dump.txt"}, "encoding"),
            ("[stderr] UnicodeEncodeError: 'gbk' codec can't encode character '\\xa5' in position 1: "
             "illegal multibyte sequence\n[Command failed with exit code 1]", {"command": "python -c ..."},
             "console_encoding"),
            ("[stderr] Traceback (most recent call last):\n[stderr]   File \"D:\\x\\_make_xlsx.py\", line 68\n"
             "[stderr] StopIteration\n[Command failed with exit code 1]", {"command": "python _make_xlsx.py"},
             "script_bug"),
            ("[stderr] ModuleNotFoundError: No module named 'fitz'\n[Command failed with exit code 1]",
             {"command": "python a.py"}, "module_missing"),
        ]
        got = [cls(t, a)[0] for t, a, _ in real]
        check("★ 真机报错逐条归类正确", got == [w for _, _, w in real], f"{got}")
        rec7 = {"thread_id": "t13_real", "task": "最近有提交记录吗", "work_dir": "D:/桌面/发票",
                "calls": {"a": _c("git_git_status", False, "Error executing tool git_status: D:\\桌面",
                                  {"repo_path": "D:/桌面"}),
                          "b": _c("execute", False, real[6][0], {"command": "python _make_xlsx.py"}),
                          "c": _c("git_git_log", False, "Error executing tool git_log: D:\\桌面\\bate",
                                  {"repo_path": "D:/桌面/bate", "max_count": 5})}}
        ev7 = H.harvest_tool_events(rec7, servers=["git"], home=HOME)
        check("★ 脚本自身 bug（Traceback 退出）不收", [e["scene"]["tool"] for e in ev7] == ["git_status", "git_log"],
              f"{[e['scene'] for e in ev7]}")
        check("git 非仓库：规则讲清怎么做，不是'报过 错误'",
              all("git 仓库" in e["lesson"] and "报过 错误" not in e["lesson"] for e in ev7), ev7[0]["lesson"])
        b7 = json.dumps(ev7, ensure_ascii=False)
        check("★ 工作目录外的绝对路径只留最后一级（D:/桌面 → …/桌面）",
              "D:/桌面" not in b7 and "D:\\\\桌面" not in b7 and "…/bate" in b7, b7[:400])
        check("other 规则无异常名时措辞通顺",
              "报过 错误" not in H.TOOL_ERROR_RULES["other"].format(exc="")
              and "（KeyError）" in H.TOOL_ERROR_RULES["other"].format(exc="（KeyError）"))
        check("scrub_text：工作目录内 / 外各自处理",
              H.scrub_text("D:/桌面/发票/a.pdf 和 C:\\Windows\\win.ini", work_dir="D:/桌面/发票", home=HOME)
              == "{WORK_DIR}/a.pdf 和 …/win.ini")

        # ====================================================
        print("\n[8] 注入取最新的已修复实例（rule 只认首个实例的坑）")
        db8 = tmp / "m8" / "memory" / S.DB_NAME
        les8 = db8.parent / "lessons"
        nr = "Error executing tool git_status: D:\\桌面"
        # 第 1 次：只失败，没修好
        G.after_task(_record("t13_8a", [_c("git_git_status", False, nr, {"repo_path": "D:/桌面"})]),
                     [], ["git"], lesson_dir=les8, db_path=db8, home=HOME)
        # 第 2 次：同样的坑，换到仓库目录后成功
        G.after_task(_record("t13_8b", [_c("git_git_status", False, nr, {"repo_path": "D:/桌面"}),
                                        _c("git_git_status", True, "On branch main",
                                           {"repo_path": WD + "/repo"})]),
                     [], ["git"], lesson_dir=les8, db_path=db8, home=HOME)
        with S.open_db(db8) as conn:
            p8 = [p for p in S.list_patterns(conn, intent="general")
                  if "tool:git_status|err:not_git_repo" in p["signature"]]
        check("两次任务合进同一个模式", len(p8) == 1 and p8[0]["stats"].get("instances") == 2,
              f"{[(p['signature'], p['stats']) for p in p8]}")
        check("前提：模式 rule 仍是首个实例（没修好）的那句 —— 这正是要绕开的",
              p8 and G.FIXED_MARK not in p8[0]["rule"] and "当时没有换成功" in p8[0]["rule"],
              p8[0]["rule"] if p8 else "")
        txt8, inj8 = G.prompt_section(["git"], db_path=db8)
        check("★ 注入的是第 2 次的成功写法（带 {WORK_DIR}/repo），不是'没有换成功'",
              G.FIXED_MARK in txt8 and "{WORK_DIR}/repo" in txt8 and "没有换成功" not in txt8, txt8)
        check("反馈键不受影响：injected 仍指向这个模式",
              [i["pattern_id"] for i in inj8] == [p8[0]["id"]] if p8 else False, f"{inj8}")
        pr = G.pick_rule_text
        check("pick_rule_text 优先级：最新已修复 > rule 已修复 > 最新实例 > rule",
              pr({"rule": "R", "examples": ["新", f"旧{G.FIXED_MARK}x"]}) == f"旧{G.FIXED_MARK}x"
              and pr({"rule": f"R{G.FIXED_MARK}y", "examples": ["新"]}) == f"R{G.FIXED_MARK}y"
              and pr({"rule": "R", "examples": ["新", "旧"]}) == "新"
              and pr({"rule": "R", "examples": []}) == "R"
              and pr({"rule": "", "examples": None}) == "")
    finally:
        logger.remove(sink)
        MA.LESSONS_DIR = old_dir
        for k in ("LESSON_ENGINE", "LESSON_PER_DECISION_LIMIT"):
            os.environ.pop(k, None)
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
