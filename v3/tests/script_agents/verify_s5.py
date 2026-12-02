"""S5 验证 —— 2026-09-28 定位收窄：产物契约（一个结果 Excel）+ 源 sheet 选择。不调 LLM、不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.script_agents.verify_s5

覆盖"流程成功了但没有 Excel / 是错的文件"的每一条入口：
  [1] _judge_result：结果表的确定性判据（没写 / 多个 / 打不开 / 空 / Unnamed / 形状行数）
  [2] harness 本机真跑：写到 --out 之外、只写 csv、写多个文件 → 都判不合格
  [3] sandbox_verify 节点：健壮性两遍不过不阻断；real 不过绝不带产物
  [4] sheet_pick：扫描 / 推荐 / payload / 答复解析 + 多 sheet 工作簿端到端
  [5] pick_sheet 节点：单 sheet 不中断、点名不中断、改选后重画像
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


import pandas as pd  # noqa: E402

from v3.script_agents.agents.sandbox_verify import (  # noqa: E402
    _judge, _judge_result, _parse_harness_output, build_harness,
)

REPO = pathlib.Path(__file__).resolve().parents[3]
SKILL_PATH = REPO / "v3" / "skills" / "script_excel_tool.md"


def _info(**kw):
    base = {"xlsx": ["结果.xlsx"], "others": [], "open_error": "", "src_rows": 10,
            "src_columns": ["部门", "金额"], "too_large": False,
            "sheets": [{"name": "S", "rows": 3, "cols": 2, "columns": ["部门", "金额"]}]}
    base.update(kw)
    return base


print("=" * 60)
print("[1] _judge_result：结果表的确定性判据")
print("=" * 60)
ok, why = _judge_result(_info())
check("基准：一个能打开的非空 xlsx → 合格", ok, why)
ok, why = _judge_result(_info(xlsx=[], others=["out.csv", "log.txt"]))
check("★ 没写 xlsx（只写了 csv）→ 不合格，且点名输出目录里有什么", not ok and "out.csv" in why, why)
ok, why = _judge_result(_info(xlsx=["a.xlsx", "b.xlsx"]))
check("★ 写了两个 xlsx → 不合格，并教用 ExcelWriter 分 sheet", not ok and "ExcelWriter" in why, why)
ok, why = _judge_result(_info(open_error="File is not a zip file"))
check("★ 打不开（不是真 xlsx）→ 不合格", not ok, why)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 0, "cols": 2, "columns": ["a", "b"]}]))
check("★ 所有 sheet 0 行 → 不合格（空表不是结果）", not ok and "空" in why, why)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 3, "cols": 3,
                                       "columns": ["Unnamed: 0", "部门", "金额"]}]))
check("★ 有 Unnamed 列 → 不合格并指出 index=False", not ok and "index=False" in why, why)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 11, "cols": 2, "columns": []}]),
                        "summary")
check("★ 汇总后行数比源表还多 → 不合格", not ok and "比源表" in why, why)
ok, _ = _judge_result(_info(sheets=[{"name": "S", "rows": 11, "cols": 2, "columns": []}]),
                      "other")
check("形状 other 不做行数核对（宁可漏报不误报）", ok)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 9, "cols": 3,
                                       "columns": ["部门", "金额", "利润率"]}]), "add_columns")
check("★ 加计算列却少了行 → 不合格", not ok and "行数" in why, why)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 10, "cols": 2,
                                       "columns": ["部门", "利润率"]}]), "add_columns")
check("★ 加计算列却丢了原有列 → 不合格并点名丢的列", not ok and "金额" in why, why)
ok, why = _judge_result(_info(sheets=[{"name": "S", "rows": 10, "cols": 3,
                                       "columns": ["部门", "金额", "利润率"]}]), "add_columns")
check("加计算列：行数不变 + 原列都在 → 合格", ok, why)
ok, why = _judge({"case": "real", "exit_code": 0, "output_files": ["x"],
                  "result": _info(xlsx=[])})
check("★ _judge：exit 0 但结果表不合格 → real 不通过", not ok and "结果不合格" in why, why)


print()
print("=" * 60)
print("[2] harness 本机真跑：只认 --out 里的一个 xlsx")
print("=" * 60)

_HEAD = '''
import argparse, os, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?")
    p.add_argument("--out", default="输出"); p.add_argument("--sheet")
    a = p.parse_args()
    df = pd.read_excel(a.path, sheet_name=a.sheet or 0)
    if "部门" not in df.columns:
        print("错误：缺少必需的列 部门"); sys.exit(1)
    if df.empty:
        print("错误：文件里没有数据"); sys.exit(1)
    os.makedirs(a.out, exist_ok=True)
'''
_TAIL = '''
    print("完成")
if __name__ == "__main__":
    main()
'''
SCRIPTS = {
    "写到 --out 之外（当前目录）": _HEAD + '    df.to_excel("结果.xlsx", index=False)\n' + _TAIL,
    "只写 csv": _HEAD + '    df.to_csv(os.path.join(a.out, "r.csv"), index=False)\n' + _TAIL,
    "每组写一个文件（旧形状①）": _HEAD + (
        '    for k, s in df.groupby("部门"):\n'
        '        s.to_excel(os.path.join(a.out, str(k) + ".xlsx"), index=False)\n') + _TAIL,
    "忘了 index=False": _HEAD + '    df.to_excel(os.path.join(a.out, "r.xlsx"))\n' + _TAIL,
}
GOOD = _HEAD + (
    '    with pd.ExcelWriter(os.path.join(a.out, "r.xlsx")) as w:\n'
    '        for k, s in df.groupby("部门"):\n'
    '            s.to_excel(w, sheet_name=str(k), index=False)\n') + _TAIL


def _run(code: str, *, multi_sheet: bool = False, sheet: str = ""):
    tmp = tempfile.mkdtemp(prefix="s5_")
    try:
        sp = os.path.join(tmp, "s.py")
        pathlib.Path(sp).write_text(code, encoding="utf-8")
        src = os.path.join(tmp, "src.xlsx")
        data = pd.DataFrame({"部门": ["销售", "技术", "销售"], "金额": [1, 2, 3]})
        if multi_sheet:
            with pd.ExcelWriter(src) as w:
                pd.DataFrame({"x": [1, 2, 3, 4, 5]}).to_excel(w, sheet_name="上次结果", index=False)
                data.to_excel(w, sheet_name="原始数据", index=False)
        else:
            data.to_excel(src, index=False)
        h = build_harness(base_dir=os.path.join(tmp, "work"), script=sp, src_xlsx=src,
                          src_sheet=sheet, drop_col="部门", timeout=60)
        hp = os.path.join(tmp, "h.py")
        pathlib.Path(hp).write_text(h, encoding="utf-8")
        r = subprocess.run([sys.executable, hp], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=400)
        return _parse_harness_output(r.stdout or ""), r
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _real(parsed):
    rec = next(c for c in parsed["cases"] if c["case"] == "real")
    return rec, _judge(rec, "split_sheets")


parsed, raw = _run(GOOD)
check("harness 返回可解析结果", parsed is not None and not parsed.get("harness_error"),
      (raw.stderr or "")[-300:] + str((parsed or {}).get("harness_error")))
if parsed:
    rec, (ok, why) = _real(parsed)
    check("基准：一个 xlsx、每组一个 sheet → real 通过", ok, why)
    check("★ 取回的恰好是那一个结果表", list(parsed.get("result_files") or {}) == ["r.xlsx"],
          str(list(parsed.get("result_files") or {})))
    check("结果信息带 sheet 清单", [s["name"] for s in rec["result"]["sheets"]] == ["技术", "销售"],
          str(rec["result"]["sheets"]))
    check("读出源表行数（形状核对用）", rec["result"]["src_rows"] == 3, str(rec["result"]["src_rows"]))
    shapes = rec.get("output_shapes") or {}
    check("★ 给评审的结构带前几行数据（判数对不对的直接证据）",
          any(o.get("head") for o in shapes.get("outputs", [])), str(shapes)[:300])

for label, code in SCRIPTS.items():
    p, r = _run(code)
    if not p:
        check(f"抓住「{label}」", False, (r.stderr or "")[-200:])
        continue
    rec, (ok, why) = _real(p)
    check(f"★ 抓住「{label}」", not ok, why)
    # 产物是否流向交付由节点把关（real 不过 → result_files 清空），见 [3]

# ★ 多 sheet 工作簿：harness 必须按选定 sheet 跑脚本（传 --sheet）
p, r = _run(GOOD, multi_sheet=True, sheet="原始数据")
if p:
    rec, (ok, why) = _real(p)
    check("★ 多 sheet 源 + 选定『原始数据』→ harness 传了 --sheet，real 通过", ok, why)
    check("  └ 源表行数按选定 sheet 读（3 行，不是第一张的 5 行）",
          rec["result"]["src_rows"] == 3, str(rec["result"]["src_rows"]))
p, r = _run(GOOD, multi_sheet=True, sheet="")
if p:
    rec, (ok, why) = _real(p)
    check("对照：不传 sheet 时脚本读第一张（没有部门列）→ real 不通过", not ok, why)


print()
print("=" * 60)
print("[3] sandbox_verify 节点：只有 real 阻断")
print("=" * 60)

from v3.script_agents.agents import sandbox_verify as sv  # noqa: E402


class _FakeSandbox:
    """把 run_code 换成本机跑 harness（与 _verify_selftest 同一思路）。"""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="s5node_")
        self._sandbox = object()

    def upload_file(self, local, remote):
        pass

    def run_code(self, code, timeout=60, truncate_stdout=True):
        # 沙箱路径换成本机临时目录
        code = code.replace(sv._SANDBOX_DIR, self.tmp.replace("\\", "/"))
        hp = os.path.join(self.tmp, "h.py")
        pathlib.Path(hp).write_text(code, encoding="utf-8")
        r = subprocess.run([sys.executable, hp], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=400)

        class R:
            exit_code = r.returncode
            stdout = r.stdout
            stderr = r.stderr
        return R()


def _node_run(code, spec_shape="split_sheets"):
    fake = _FakeSandbox()
    src = os.path.join(fake.tmp, "input.xlsx")
    pd.DataFrame({"部门": ["销售", "技术"], "金额": [1, 2]}).to_excel(src, index=False)
    # 节点会把脚本写进 _SANDBOX_SCRIPT、数据传到沙箱：本机版直接落到对应位置
    node = sv.create_sandbox_verify_node(fake)
    state = {"script_code": code, "file_path": src, "thread_id": "s5",
             "script_spec": {"required_columns": ["部门"], "output_shape": spec_shape},
             "data_profile": {"columns": []}, "code_retry": 0}
    try:
        return node(state)
    finally:
        shutil.rmtree(fake.tmp, ignore_errors=True)


_probe = None
try:
    _probe = _node_run(GOOD)
except Exception as e:  # noqa: BLE001
    print(f"  (节点级本机跑不起来：{e!r}，跳过 [3]；[1][2] 已覆盖判定逻辑)")

if _probe is not None and _probe.get("verify_result"):
    out = _probe
    vr = out["verify_result"]
    check("合格脚本 → verify_passed", out["verify_passed"] is True, out.get("verify_error", "")[:300])
    check("★ verify_result.result_ok / result_xlsx / result_sheets 齐全",
          vr["result_ok"] and vr["result_xlsx"] == "r.xlsx" and len(vr["result_sheets"]) == 2,
          json.dumps({k: vr[k] for k in ("result_ok", "result_xlsx", "result_sheets")},
                     ensure_ascii=False))

    # 缺列时裸崩（健壮性差）但 real 做对了 → 仍通过，不烧重试
    soft = GOOD.replace('    if "部门" not in df.columns:\n        print("错误：缺少必需的列 部门"); sys.exit(1)\n', "")
    out = _node_run(soft)
    check("★ 缺列那遍裸 traceback、但结果表合格 → verify_passed（健壮性不阻断）",
          out["verify_passed"] is True, out.get("verify_error", "")[:300])
    check("  └ 不增加 code_retry", "code_retry" not in out, str(out.get("code_retry")))
    check("  └ all_passed=False 如实留痕（进评审 + 说明.txt）",
          out["verify_result"]["all_passed"] is False)

    for _lbl, _code in SCRIPTS.items():
        _o = _node_run(_code)
        check(f"★ 节点：「{_lbl}」→ 不通过且不带任何产物（不合格的不流向交付）",
              _o["verify_passed"] is False and _o["result_files"] == {}
              and _o["verify_result"]["result_files"] == {}, str(_o.get("result_files"))[:100])

    out = _node_run(SCRIPTS["只写 csv"])
    check("★ 只写 csv → verify_passed=False", out["verify_passed"] is False)
    check("  └ result_files 为空（不合格产物不流向交付）", out["result_files"] == {})
    check("  └ code_retry+1（回 codegen 修）", out.get("code_retry") == 1)
    check("  └ 反馈只讲 real 的问题（先把表做对）", "[real]" in out["verify_error"]
          and "[missing_col]" not in out["verify_error"], out["verify_error"][:300])
elif _probe is not None:
    print(f"  (节点返回 {str(_probe)[:200]}，跳过 [3])")


print()
print("=" * 60)
print("[4] sheet_pick：扫描 / 推荐 / payload / 答复解析")
print("=" * 60)

from v3.script_agents.sheet_pick import (  # noqa: E402
    AUTO_CONFIRM_SECONDS, build_pick_payload, recommend_sheet, resolve_sheet_answer,
    scan_sheets,
)

S = [{"name": "原始数据", "rows": 100, "cols": 5, "columns": ["a"], "active": False},
     {"name": "各部门汇总", "rows": 6, "cols": 3, "columns": ["b"], "active": True},
     {"name": "空白", "rows": 0, "cols": 0, "columns": [], "active": False}]

name, why, ask = recommend_sheet(S, "")
check("★ 多个有数据的 sheet → 要问用户", ask is True)
check("推荐活动 sheet（用户正在看的那张）", name == "各部门汇总" and "当前打开" in why, f"{name} {why}")
name, why, ask = recommend_sheet(S, "帮我把原始数据按部门拆开")
check("★ 用户点名了 sheet → 直接用、不中断", name == "原始数据" and ask is False, f"{name} {ask}")
S2 = [dict(s, active=False) for s in S]
name, why, _ = recommend_sheet(S2, "")
check("没有活动 sheet 信息 → 推荐数据最多的", name == "原始数据" and "最多" in why, f"{name} {why}")
name, _, ask = recommend_sheet([S[0], S[2]], "")
check("★ 只有一个有数据的 sheet → 不中断", name == "原始数据" and ask is False)
check("读不出 sheet 列表 → 不中断、按默认", recommend_sheet([], "") == ("", "", False))
name, _, _ = recommend_sheet([{"name": "销售", "rows": 1, "cols": 1, "columns": []},
                              {"name": "销售明细", "rows": 1, "cols": 1, "columns": []}],
                             "处理销售明细")
check("点名匹配长名优先（『销售』不抢『销售明细』）", name == "销售明细", name)

pl = build_pick_payload(S, "各部门汇总", "你当前打开的就是这个 sheet")
check("payload.kind = pick_sheet", pl["kind"] == "pick_sheet")
check("★ 推荐项排第一", pl["options"][0]["value"] == "各部门汇总")
check("空 sheet 不进选项", all(o["value"] != "空白" for o in pl["options"]))
check("只有推荐项带理由（没评估过的不编理由）",
      pl["options"][0]["reason"] and not pl["options"][1]["reason"])
check("★ 带 auto_confirm_seconds（前端倒计时，后端不计时）",
      pl["auto_confirm_seconds"] == AUTO_CONFIRM_SECONDS == 20)
check("选项 label 带行列数（用户凭它认出哪张是哪张）", "100 行" in pl["options"][1]["label"])

for ans, want, label in [
    ({"action": "confirm"}, "各部门汇总", "confirm → 推荐项"),
    ("confirm", "各部门汇总", "裸 confirm → 推荐项"),
    (None, "各部门汇总", "None → 推荐项"),
    ("", "各部门汇总", "空串 → 推荐项"),
    ({"action": "pick", "sheet": "原始数据"}, "原始数据", "pick → 选定项"),
    ("原始数据", "原始数据", "裸 sheet 名 → 选定项"),
    ({"action": "pick", "sheet": "不存在"}, "各部门汇总", "★ pick 不存在的 sheet → 推荐项（不卡住）"),
    (123, "各部门汇总", "非法类型 → 推荐项"),
]:
    check(f"答复解析：{label}", resolve_sheet_answer(ans, S, "各部门汇总") == want)

# 端到端：真实多 sheet 工作簿（含活动 sheet / 隐藏 sheet）
from openpyxl import Workbook  # noqa: E402

_t = tempfile.mkdtemp(prefix="s5scan_")
try:
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "原始数据"
    ws1.append(["部门", "金额"])
    for i in range(5):
        ws1.append(["销售", i])
    ws2 = wb.create_sheet("上次结果")
    ws2.append(["部门", "合计"])
    ws2.append(["销售", 10])
    ws3 = wb.create_sheet("辅助")
    ws3.append(["x"])
    ws3.append([1])
    ws3.sheet_state = "hidden"
    wb.active = 1
    fp = os.path.join(_t, "book.xlsx")
    wb.save(fp)

    got = scan_sheets(fp)
    check("scan：列出可见 sheet（隐藏的不摆给用户选）",
          [s["name"] for s in got] == ["原始数据", "上次结果"], str(got))
    check("scan：行数正确", [s["rows"] for s in got] == [5, 1], str([s["rows"] for s in got]))
    check("★ scan：认出活动 sheet（SaveCopyAs 保留了用户正在看哪张）",
          [s["active"] for s in got] == [False, True], str([s["active"] for s in got]))
    check("scan：读坏文件返回空列表（不抛）", scan_sheets(os.path.join(_t, "nope.xlsx")) == [])

    from v3.infra.data_profiler import profile_excel

    prof = profile_excel(fp, sheet_name="上次结果")
    check("★ profile_excel 按选定 sheet 画像", prof["active_sheet"] == "上次结果"
          and prof["row_count"] == 1 and [c["name"] for c in prof["columns"]] == ["部门", "合计"],
          f"{prof['active_sheet']} {prof['row_count']}")
    prof0 = profile_excel(fp)
    check("profile_excel 不传 sheet 时行为不变（第一个）",
          prof0["active_sheet"] == "原始数据" and prof0["row_count"] == 5)
    check("profile_excel 传不存在的 sheet → 退回第一个（不抛）",
          profile_excel(fp, sheet_name="没有")["active_sheet"] == "原始数据")
finally:
    shutil.rmtree(_t, ignore_errors=True)


print()
print("=" * 60)
print("[5] pick_sheet 节点（真 LangGraph interrupt / resume）")
print("=" * 60)

import asyncio  # noqa: E402

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command  # noqa: E402

from v3.script_agents.graph import script_graph as sg  # noqa: E402
from v3.script_agents.state import ScriptState  # noqa: E402

# 取出图里的 pick_sheet 节点函数（闭包里无外部依赖），单独组一张小图验 interrupt 语义
_agent = sg.create_script_agent("http://x", "k", "dk")
_pick_fn = _agent.builder.nodes["pick_sheet"].runnable.func if hasattr(
    _agent.builder.nodes["pick_sheet"].runnable, "func") else None
check("能取到 pick_sheet 节点函数", _pick_fn is not None)

if _pick_fn:
    _t = tempfile.mkdtemp(prefix="s5pick_")
    try:
        fp = os.path.join(_t, "b.xlsx")
        with pd.ExcelWriter(fp) as w:
            pd.DataFrame({"部门": ["a"] * 3, "金额": [1, 2, 3]}).to_excel(w, sheet_name="原始数据", index=False)
            pd.DataFrame({"部门": ["a"], "合计": [6]}).to_excel(w, sheet_name="上次结果", index=False)

        g = StateGraph(ScriptState)
        g.add_node("pick_sheet", _pick_fn)
        g.add_edge(START, "pick_sheet")
        g.add_edge("pick_sheet", END)
        mini = g.compile(checkpointer=MemorySaver())
        cands = scan_sheets(fp)

        async def _go(init, answer, tid):
            cfg = {"configurable": {"thread_id": tid}}
            intr = None
            async for ch in mini.astream(init, config=cfg, stream_mode="updates"):
                if "__interrupt__" in ch:
                    intr = ch["__interrupt__"][0].value
            if intr is None:
                return None, mini.get_state(cfg).values
            async for _ in mini.astream(Command(resume=answer), config=cfg, stream_mode="updates"):
                pass
            return intr, mini.get_state(cfg).values

        base = {"file_path": fp, "sheet_candidates": cands, "source_sheet": "原始数据",
                "sheet_pick_needed": True, "sheet_pick_reason": "这个 sheet 的数据最多",
                "data_profile": {"active_sheet": "原始数据"}}
        intr, st = asyncio.run(_go(base, {"action": "pick", "sheet": "上次结果"}, "p1"))
        check("★ 需要选时发 interrupt(kind=pick_sheet)", (intr or {}).get("kind") == "pick_sheet",
              str(intr)[:200])
        check("★ resume 选『上次结果』→ source_sheet 更新", st.get("source_sheet") == "上次结果",
              str(st.get("source_sheet")))
        check("★ 改选后按新 sheet 重画像（intake 看到的是对的列）",
              (st.get("data_profile") or {}).get("active_sheet") == "上次结果"
              and "合计" in [c["name"] for c in st["data_profile"].get("columns", [])])
        check("resume 后 sheet_pick_needed 复位（不会重复问）", st.get("sheet_pick_needed") is False)

        intr, st = asyncio.run(_go(base, {"action": "confirm"}, "p2"))
        check("confirm → 用推荐项、不重画像", st.get("source_sheet") == "原始数据"
              and st["data_profile"] == {"active_sheet": "原始数据"})

        intr, st = asyncio.run(_go(dict(base, sheet_pick_needed=False), None, "p3"))
        check("★ 不需要选时不中断（单 sheet / 点名）", intr is None)
    finally:
        shutil.rmtree(_t, ignore_errors=True)


print()
print("=" * 60)
print(f"结果: {_passed} PASS / {_failed} FAIL")
print("=" * 60)
if _failed:
    raise SystemExit(1)
