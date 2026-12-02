"""三遍验证自测 —— 在**本机**跑 sandbox_verify 的 harness 与判定逻辑。

运行：./.venv/Scripts/python.exe -m v3.script_agents._verify_selftest

★ 为什么值得单独一个自测（而不是等真机跑）：
  `_HARNESS` 是一大段在沙箱内执行的代码字符串，平时不被任何测试碰到。
  它一旦有 bug，表现是"验证结果拿不到 / 判定全过"，而**判定全过就是放行**——
  等于三遍验证形同虚设。这与 static_review 那个"看着拦住了其实是白名单挡的"
  是同一类风险（见 memory static_review_blacklist_bypass）。

  harness 本身不依赖 Daytona（只用 pandas + subprocess + os），所以能在本机跑，
  把 sandbox 的 run_code 换成本地 subprocess 即可。真机差异只剩沙箱环境本身。

★ 重点是【负向】：坏脚本必须被抓住，且给出可指导修复的理由。
  只测"好脚本能过"的话，一个永远返回 passed=True 的判定也能通过。
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from v3.script_agents.agents.sandbox_verify import (
    _MARK,
    _HARNESS,
    build_harness,
    _failure_feedback,
    _has_cjk,
    _judge,
    _looks_graceful,
    _parse_harness_output,
    _summarize,
)
from v3.script_agents.models import VERIFY_CASES

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


SKILL_PATH = pathlib.Path(__file__).resolve().parents[1] / "skills" / "script_excel_tool.md"


def _run_harness(code: str, drop_col: str = "部门", rows: int = 3, timeout: int = 60,
                 id_cols: list[str] | None = None, extra_cols: dict | None = None):
    """本机跑一遍 harness，返回 parsed 结果（判定前）。

    id_cols / extra_cols：验数据保真检查时用（造带身份证号那类列的数据）。
    """
    import pandas as pd

    from v3.script_agents.id_columns import fidelity_check_snippet

    tmp = tempfile.mkdtemp(prefix="verify_selftest_")
    try:
        script = os.path.join(tmp, "user_script.py")
        pathlib.Path(script).write_text(code, encoding="utf-8")

        src = os.path.join(tmp, "src.xlsx")
        data = {
            "部门": (["销售", "技术", "运营"] * rows)[:rows],
            "金额": list(range(1, rows + 1)),
            "姓名": [chr(97 + i) for i in range(rows)],
        }
        if extra_cols:
            data.update({k: v[:rows] for k, v in extra_cols.items()})
        pd.DataFrame(data).to_excel(src, index=False)

        harness = build_harness(
            base_dir=os.path.join(tmp, "work"), script=script, src_xlsx=src,
            drop_col=drop_col, timeout=timeout, id_cols=id_cols or [])
        hp = os.path.join(tmp, "harness.py")
        pathlib.Path(hp).write_text(harness, encoding="utf-8")
        r = subprocess.run([sys.executable, hp], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout * 4 + 120)
        parsed = _parse_harness_output(r.stdout or "")
        return parsed, r
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _judge_all(parsed: dict) -> list[dict]:
    for rec in parsed.get("cases", []):
        ok, reason = _judge(rec)
        rec["passed"], rec["verdict_reason"] = ok, reason
    return parsed.get("cases", [])


# ============================================================
# 坏脚本样本（每个对应一类"沙箱能跑通但绝不该放行"的缺陷）
# ============================================================

_GOOD_TAIL = '''
if __name__ == "__main__":
    main()
'''

BAD_SCRIPTS = {
    # 缺列时 KeyError 裸崩 —— 用户看到一堆 traceback 不知所措
    "裸 traceback（异常没捕获）": '''
import argparse, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or sys.argv[1]
    df = pd.read_excel(path)
    print(df["部门"].nunique())
    df.to_excel(_os.path.join(a.out, "out.xlsx"), index=False)
''' + _GOOD_TAIL,

    # ★ 最危险的一类：吞掉一切异常、永远 exit 0
    #   用户以为处理成功了，实际什么都没做 —— 比崩掉更坏（崩了至少知道有问题）
    "静默成功（异常输入也 exit 0）": '''
import argparse, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    try:
        df = pd.read_excel(a.path or sys.argv[1])
        if "部门" in df.columns and len(df):
            df.to_excel(_os.path.join(a.out, "out.xlsx"), index=False)
    except Exception:
        pass
    print("done")
''' + _GOOD_TAIL,

    # 报错都对，但真实文件那遍只打印不写文件 —— 用户拿不到结果
    "真实文件不产出任何文件": '''
import argparse, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not path:
        print("错误：请指定文件"); sys.exit(1)
    df = pd.read_excel(path)
    if "部门" not in df.columns:
        print("错误：缺少列 部门"); sys.exit(1)
    if df.empty:
        print("错误：表里没有数据"); sys.exit(1)
    print(f"处理了 {len(df)} 行")
''' + _GOOD_TAIL,

    # 交付对象是中文用户，英文报错等于没提示
    "英文报错（中文用户看不懂）": '''
import argparse, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    df = pd.read_excel(path)
    if "部门" not in df.columns:
        print("ERROR: missing column"); sys.exit(1)
    if df.empty:
        print("ERROR: empty sheet"); sys.exit(1)
    df.to_excel(_os.path.join(a.out, "out.xlsx"), index=False)
    print("ok")
''' + _GOOD_TAIL,

    # 非零退出但一句话都不说
    "静默失败（非零退出无提示）": '''
import argparse, sys
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    df = pd.read_excel(path)
    if "部门" not in df.columns or df.empty:
        sys.exit(1)
    df.to_excel(_os.path.join(a.out, "out.xlsx"), index=False)
    print("完成")
''' + _GOOD_TAIL,
}


def main() -> int:
    print("=" * 60)
    print("三遍验证自测（本机跑 sandbox_verify 的 harness 与判定）")
    print("=" * 60)

    # ---- [1] 好脚本：基座 skill 的代码必须三遍全过 ----
    print("\n[1] 基准：合格脚本三遍全过（否则后面全是假阴性）")
    md = SKILL_PATH.read_text(encoding="utf-8")
    good = re.findall(r"```python\n(.*?)```", md, re.DOTALL)[0]

    parsed, raw = _run_harness(good)
    if parsed is None:
        check("harness 返回可解析的结果 JSON", False,
              f"stdout尾={(raw.stdout or '')[-300:]} stderr={(raw.stderr or '')[-300:]}")
        print(f"\n结果: {_passed} PASS / {_failed} FAIL")
        return 1
    check("harness 返回可解析的结果 JSON", True)
    check("harness 自身无错误", not parsed.get("harness_error"),
          str(parsed.get("harness_error"))[:300])

    cases = _judge_all(parsed)
    check("三遍都执行到了（real/missing_col/empty）",
          {c["case"] for c in cases} == VERIFY_CASES,
          str({c["case"] for c in cases}))
    for rec in cases:
        check(f"合格脚本 {rec['case']} 通过", rec["passed"], rec["verdict_reason"])
    check("real 那遍取回了结果文件", len(parsed.get("result_files") or {}) > 0,
          str(list(parsed.get("result_files") or {})))
    # ★ 变体合成正确性：缺列/空表那两遍不该产出文件
    for rec in cases:
        if rec["case"] != "real":
            check(f"{rec['case']} 没有产出文件（异常输入不该写出东西）",
                  not rec.get("output_files"), str(rec.get("output_files")))

    # ---- [2] 坏脚本必须被抓住（★ 判定全过就是放行，等于验证形同虚设）----
    print("\n[2] 负向：坏脚本必须被抓住，且理由能指导修复")
    for label, code in BAD_SCRIPTS.items():
        p2, r2 = _run_harness(code)
        if p2 is None:
            check(f"抓住「{label}」", False, f"harness 未返回结果: {(r2.stderr or '')[-200:]}")
            continue
        c2 = _judge_all(p2)
        failed = [c for c in c2 if not c["passed"]]
        check(f"抓住「{label}」", bool(failed),
              "三遍全过 = 放行了坏脚本！")
        if failed:
            # 反馈必须带上具体原因，否则 codegen 只能猜
            fb = _failure_feedback(c2)
            check(f"  └ 反馈含可指导修复的信息", len(fb) > 20 and any(
                k in fb for k in ("退出码", "traceback", "中文", "产出", "提示", "结果表")), fb[:200])

    # ---- [2b] 数据保真（★ 2026-08-03 真机暴露的真 bug）----
    print("\n[2b] 数据保真：ID 列被静默写坏必须被抓住（真机暴露的 bug）")
    # 真机跑出的脚本用裸 pd.read_excel，于是：
    #   110101199003078888 → 110101199003078896（float 精度改末位）
    #   0012345            → 12345（前导零丢失）
    # 三遍验证原本全过、评审放行、用户拿到的表已经是错的 —— 静默且严重。
    _ID_HEAD = '''
import argparse, sys, os
import pandas as pd
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not path:
        print("错误：请指定文件"); sys.exit(1)
'''
    _ID_TAIL = '''
    if "部门" not in df.columns:
        print("错误：缺少必需的列 部门"); sys.exit(1)
    if df.empty:
        print("错误：文件里没有数据"); sys.exit(1)
    with pd.ExcelWriter(_os.path.join(a.out, "结果.xlsx")) as w:
        for k, sub in df.groupby("部门"):
            sub.to_excel(w, sheet_name=str(k), index=False)
    print("完成 " + str(len(df)) + " 行")
if __name__ == "__main__":
    main()
'''
    _NAIVE = _ID_HEAD + "    df = pd.read_excel(path)\n" + _ID_TAIL
    _SAFE = _ID_HEAD + (
        '    ID_COLUMNS = ["客户身份证号", "订单编号"]\n'
        "    _h = pd.read_excel(path, nrows=0)\n"
        "    df = pd.read_excel(path, dtype={c: str for c in ID_COLUMNS"
        " if c in _h.columns})\n") + _ID_TAIL

    _ID_DATA = {
        "客户身份证号": ["110101199003078888", "310101198512121234",
                        "440301200001015678"],
        "订单编号": ["0012345", "0067890", "0011111"],
    }
    _ID_COLS = ["客户身份证号", "订单编号"]

    p_bad, _ = _run_harness(_NAIVE, id_cols=_ID_COLS, extra_cols=_ID_DATA)
    if p_bad is None:
        check("★ 裸 read_excel 被保真检查抓住", False, "harness 未返回结果")
    else:
        real_bad = [c for c in _judge_all(p_bad) if c["case"] == "real"]
        rb = real_bad[0] if real_bad else {}
        fid = rb.get("fidelity") or {}
        check("保真检查真的跑了（checked=True，不是被 except 吞掉）",
              fid.get("checked") is True, str(fid))
        check("★ 裸 read_excel 判为不通过（三遍验证原本会放它过去）",
              rb.get("passed") is False, str(rb.get("verdict_reason"))[:200])
        check("★ 报错说清了是数据被改坏 + 怎么修（codegen 要照着改）",
              "数据被改坏" in str(rb.get("verdict_reason"))
              and "dtype" in str(rb.get("verdict_reason")),
              str(rb.get("verdict_reason"))[:250])
        check("检出了身份证号列的损坏", "客户身份证号" in str(fid.get("detail")),
              str(fid.get("detail"))[:200])
        check("检出了前导零编号的损坏", "订单编号" in str(fid.get("detail")),
              str(fid.get("detail"))[:200])

    p_good, _ = _run_harness(_SAFE, id_cols=_ID_COLS, extra_cols=_ID_DATA)
    if p_good is None:
        check("★ 带 dtype=str 的脚本通过", False, "harness 未返回结果")
    else:
        real_good = [c for c in _judge_all(p_good) if c["case"] == "real"]
        rg = real_good[0] if real_good else {}
        check("★ 带 dtype=str 的脚本通过（不误伤正确写法）",
              rg.get("passed") is True, str(rg.get("verdict_reason"))[:250])
        check("通过时理由里标注了 ID 列保真",
              "保真" in str(rg.get("verdict_reason")),
              str(rg.get("verdict_reason"))[:150])

    # 无 ID 列时不应因为"没东西可查"而报错或误判
    p_noid, _ = _run_harness(_SAFE.replace(
        'ID_COLUMNS = ["客户身份证号", "订单编号"]', "ID_COLUMNS = []"), id_cols=[])
    if p_noid:
        real_noid = [c for c in _judge_all(p_noid) if c["case"] == "real"]
        check("无 ID 列时 real 仍正常通过（保真检查不添乱）",
              real_noid and real_noid[0].get("passed") is True,
              str(real_noid[0].get("verdict_reason") if real_noid else ""))

    # ---- [2c] 重试轮复用工作目录（★ 2026-08-03 真机暴露的第二个 bug）----
    print("\n[2c] 重试轮不能误判'没产出'（沙箱在多轮之间是复用的）")
    # 真机实测：第 1 轮通过，第 2~4 轮全被判"跑完了但没产出任何文件"——
    # 因为 case 目录跨轮复用，上一轮的产出还在，snapshot 的 after-before 差集为空。
    # 后果：一个**完全正确**的脚本被判失败，白耗重试预算，还可能触发
    # skill 重生成或降级交付。修法是每轮先 rmtree 再建目录。
    _SUBDIR_SCRIPT = '''
import argparse, os, sys
import pandas as pd
OUT = "拆分结果"
def main():
    p = argparse.ArgumentParser(); p.add_argument("path", nargs="?"); p.add_argument("--out", default="."); p.add_argument("--sheet"); a = p.parse_args()
    import os as _os; _os.makedirs(a.out, exist_ok=True)
    path = a.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not path:
        print("错误：请指定文件"); sys.exit(1)
    df = pd.read_excel(path)
    if "部门" not in df.columns:
        print("错误：缺少必需的列 部门"); sys.exit(1)
    if df.empty:
        print("错误：文件里没有数据"); sys.exit(1)
    d = os.path.join(a.out, OUT)
    os.makedirs(d, exist_ok=True)
    with pd.ExcelWriter(os.path.join(d, "结果.xlsx")) as w:
        for k, sub in df.groupby("部门"):
            sub.to_excel(w, sheet_name=str(k), index=False)
    print("完成 " + str(len(df)) + " 行")
if __name__ == "__main__":
    main()
'''
    import pandas as _pd

    _tmp2 = tempfile.mkdtemp(prefix="verify_reuse_")
    try:
        _s = os.path.join(_tmp2, "user_script.py")
        pathlib.Path(_s).write_text(_SUBDIR_SCRIPT, encoding="utf-8")
        _src = os.path.join(_tmp2, "src.xlsx")
        _pd.DataFrame({"部门": ["销售", "销售", "技术"],
                       "金额": [1, 2, 3]}).to_excel(_src, index=False)
        _base = os.path.join(_tmp2, "work")   # ★ 两轮共用，模拟沙箱复用

        _rounds = []
        for _r in (1, 2):
            _h = build_harness(base_dir=_base, script=_s, src_xlsx=_src,
                               drop_col="部门", timeout=60)
            _hp = os.path.join(_tmp2, "h.py")
            pathlib.Path(_hp).write_text(_h, encoding="utf-8")
            _rr = subprocess.run([sys.executable, _hp], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=300)
            _p = _parse_harness_output(_rr.stdout or "")
            if _p is None:
                _rounds.append(None)
                continue
            _real = [c for c in _judge_all(_p) if c["case"] == "real"]
            _rounds.append(_real[0] if _real else None)

        check("第 1 轮 real 通过", _rounds[0] and _rounds[0].get("passed") is True,
              str(_rounds[0] and _rounds[0].get("verdict_reason"))[:200])
        check("★ 第 2 轮（复用同一工作目录）real 仍然通过 —— 不能误判'没产出'",
              _rounds[1] and _rounds[1].get("passed") is True,
              str(_rounds[1] and _rounds[1].get("verdict_reason"))[:250])
        check("★ 产出写在子目录里也能被检测到（LLM 常这么写）",
              _rounds[1] and any("/" in f or "\\" in f
                                 for f in (_rounds[1].get("output_files") or [])),
              str(_rounds[1] and _rounds[1].get("output_files")))
        # 反向：去掉清理逻辑应该复现出 bug（证明这条断言真的在守东西）
        _broken = _HARNESS.replace(
            "        if os.path.isdir(d):\n"
            "            shutil.rmtree(d, ignore_errors=True)\n", "")
        check("harness 里确实有每轮清理逻辑（防被'优化'掉）", _broken != _HARNESS)
    finally:
        shutil.rmtree(_tmp2, ignore_errors=True)

    # ---- [3] 判定函数的单元边界 ----
    print("\n[3] 判定逻辑边界")
    check("_has_cjk 认中文", _has_cjk("错误：缺少列"))
    check("_has_cjk 不把英文当中文", not _has_cjk("ERROR: missing column"))

    ok, why = _looks_graceful({"case": "empty", "exit_code": 0, "stdout": "错误：空表"})
    check("exit 0 不算优雅报错（哪怕有中文提示）", not ok, why)
    ok, why = _looks_graceful({"case": "empty", "exit_code": 1,
                               "stderr": "Traceback (most recent call last):\n..."})
    check("裸 traceback 不算优雅报错", not ok, why)
    ok, why = _looks_graceful({"case": "empty", "exit_code": 1, "stdout": "", "stderr": ""})
    check("非零退出但无提示不算优雅报错", not ok, why)
    ok, why = _looks_graceful({"case": "empty", "exit_code": 1, "stdout": "ERROR: empty"})
    check("英文提示不算优雅报错（交付对象是中文用户）", not ok, why)
    ok, why = _looks_graceful({"case": "empty", "exit_code": 1, "stdout": "错误：表里没有数据"})
    check("非零退出 + 中文提示 = 优雅报错", ok, why)
    ok, why = _looks_graceful({"case": "empty", "exit_code": 1, "timed_out": True})
    check("超时不算优雅报错", not ok, why)

    # ---- [3b] ★ 摘要摘的是【真正的错误提示】（2026-08-06 真机打回的根因）----
    print("\n[3b] ★ 错误提示的摘取（这句话会成为评审判 robustness 的主要证据）")
    # 脚本几乎总是先打一句"正在读取 Excel 文件: xxx"再做校验，所以 stdout 首行通常是进度。
    # 原先摘首行 → verify_summary 写成"优雅报错：正在读取 Excel 文件: ..." →
    # 评审据此判"报错提示无法指导用户"，把一份【其实正确】的脚本打回。
    _REAL = ("正在读取 Excel 文件: /home/daytona/script_verify/missing_col/输入.xlsx\n"
             "错误：文件缺少必需的列：年龄\n"
             "文件里实际有这些列：用户编号、姓名、城市")
    ok, why = _looks_graceful({"case": "missing_col", "exit_code": 1, "stdout": _REAL})
    check("★ 真机形态：判合格", ok, why)
    check("★★ 摘要跳过进度行（不能是『正在读取』）",
          "正在读取" not in why, why)
    check("★★ 摘要含错误主句（缺了哪一列）",
          "缺少" in why and "年龄" in why, why)
    check("★ 摘要含补充说明（实际有哪些列 —— 那是『该怎么办』）",
          "实际有" in why, why)

    # 报错就在首行的情况不能被改坏
    ok, why = _looks_graceful({
        "case": "missing_col", "exit_code": 1,
        "stdout": "缺少必需列：产品类别。文件实际列名为：订单编号、客户身份证号。"})
    check("报错在首行时照样摘全", ok and "产品类别" in why, why)

    # ★ 只有进度打印 → 必须判不合格。
    #   原先摘首行会写成"优雅报错：正在读取 ..."，把"脚本没说为什么失败"这个真缺陷盖住。
    ok, why = _looks_graceful({
        "case": "empty", "exit_code": 1,
        "stdout": "正在读取 Excel 文件: x.xlsx"})
    check("★★ 只有进度打印 → 判不合格（原先会被误判成优雅报错）", not ok, why)
    check("不合格理由点明『只有进度信息』", "进度" in why, why)

    # 进度行夹在中间时要取主句，不能取末行
    ok, why = _looks_graceful({
        "case": "empty", "exit_code": 1,
        "stdout": "正在读取 Excel 文件: x.xlsx\n读取成功：0 行\n"
                  "错误：没有数据行\n请补充数据后重试。"})
    check("★ 多行进度夹在中间：摘到主句而不是末行",
          ok and "没有数据行" in why, why)

    # ---- [3c] ★ 产出结构证据（真机打回的第二个原因：评审拿不到列名/行数）----
    print("\n[3c] ★ 产出结构证据（describe_outputs_safe，在沙箱里读产出表头）")
    import ast as _ast

    import pandas as _pd

    # ★ 只导入 fidelity_check_snippet：_HARNESS 已在模块顶部导入。
    #   在函数体里再 import 它会让 Python 把 _HARNESS 当成【整个函数的局部变量】，
    #   于是前面 [2c] 段用到它的地方直接 UnboundLocalError —— 函数级 import 的经典坑。
    from v3.script_agents.agents.sandbox_verify import fidelity_check_snippet

    # harness 是 .format 模板，先渲染再验语法 —— 它整段是要送进沙箱执行的，
    # 语法错在那边表现为"整遍验证 harness_error"，很难定位到是这里写坏了。
    _src = build_harness(base_dir="/tmp/v", script="s.py", src_xlsx="in.xlsx",
                         src_sheet="原始数据", drop_col="年龄", timeout=60,
                         id_cols=["订单编号"])
    try:
        _ast.parse(_src)
        check("harness 渲染后语法合法（要送进沙箱执行）", True)
    except SyntaxError as e:
        check("harness 渲染后语法合法（要送进沙箱执行）", False, str(e))
    check("harness 含 describe_outputs_safe", "describe_outputs_safe" in _src)
    check("★ real 那遍会调用它（另两遍是异常输入，本不该有产出）",
          'rec["output_shapes"] = describe_outputs_safe' in _src)

    # 从 harness 源码里抽出函数本地真跑 —— 同 §十四.5 的思路：
    # 沙箱里的代码平时没人本地执行，写完等于没验过。
    _i, _j = _src.index("def describe_outputs_safe"), _src.index("def main()")
    _ns: dict = {"SRC_SHEET": ""}
    exec("import os, json\nimport pandas as pd\n", _ns)
    _exec_src = _src[_i:_j]

    _t = tempfile.mkdtemp(prefix="shapes_")
    try:
        _pd.DataFrame({"用户编号": ["001", "002"], "姓名": ["a", "b"],
                       "年龄": [30, 40], "城市": ["x", "y"]}).to_excel(
            os.path.join(_t, "in.xlsx"), index=False)
        _out = os.path.join(_t, "out")
        os.makedirs(_out, exist_ok=True)
        # 产出：删掉了「年龄」列
        _pd.DataFrame({"用户编号": ["001", "002"], "姓名": ["a", "b"],
                       "城市": ["x", "y"]}).to_excel(
            os.path.join(_out, "结果.xlsx"), index=False)
        _pd.DataFrame({"地区": ["A"], "合计": [1]}).to_csv(
            os.path.join(_out, "汇总.csv"), index=False)

        _ns["SRC_XLSX"] = os.path.join(_t, "in.xlsx")
        exec("def _read_src():\n    return pd.read_excel(SRC_XLSX)\n" + _exec_src, _ns)
        got = _ns["describe_outputs_safe"](_out, os.path.join(_t, "in.xlsx"))
        check("读出源表列名（用于和产出对比）",
              got.get("src_columns") == ["用户编号", "姓名", "年龄", "城市"],
              str(got.get("src_columns")))
        _files = {o["file"]: o for o in got.get("outputs", [])}
        check("xlsx 产出被读到（列名 + 行列数）",
              any(f.endswith(".xlsx") for f in _files), str(list(_files)))
        check("★ csv 产出也被读到（不只认 Excel）",
              any(f.endswith(".csv") for f in _files), str(list(_files)))
        _x = next((o for f, o in _files.items() if f.endswith(".xlsx")), {})
        check("产出行列数正确", _x.get("rows") == 2 and _x.get("cols") == 3, str(_x))
        check("★ 删掉的列确实不在产出列名里（这就是评审要的证据）",
              "年龄" not in (_x.get("columns") or []), str(_x.get("columns")))

        # 渲染给评审看的文本
        from v3.script_agents.agents.script_review import _format_output_shapes
        txt = _format_output_shapes(got)
        check("★★ 渲染文本点明『源表有但产出里没有的列：年龄』（删列类的直接证据）",
              "源表有但产出里没有的列" in txt and "年龄" in txt, txt[:200])
        check("渲染文本含行列数", "2 行" in txt and "3 列" in txt, txt[:200])

        agg = _format_output_shapes({
            "src_columns": ["地区", "金额"],
            "outputs": [{"file": "汇总.xlsx", "sheet": "S", "rows": 5, "cols": 2,
                         "columns": ["地区", "金额_sum"]}]})
        check("★ 汇总类：点明产出里新增的列（形状②的证据）",
              "产出里新增的列" in agg and "金额_sum" in agg, agg[:200])

        # ★ 读不到时的措辞：必须说"无从核对"，不能说"（无）"——
        #   后者会被评审读成"产出是空的"，反而诱发一次错误打回。
        for empty_in in (None, {}, {"outputs": []}):
            t2 = _format_output_shapes(empty_in)
            check(f"★ 读不到产出结构（{type(empty_in).__name__}）时说明『无从核对』而非『无』",
                  "无从核对" in t2 and "不要因此判定结果有误" in t2, t2[:120])

        check("目录不存在时不抛异常（读失败不能拖垮整遍验证）",
              (_ns.update(SRC_XLSX="/nope.xlsx") or _ns["describe_outputs_safe"])("/nonexistent_dir", "/nope.xlsx") == {
                  "src_columns": [], "outputs": []})
    finally:
        shutil.rmtree(_t, ignore_errors=True)

    # 评审 prompt 必须真的用上这些证据，且明确"证据不足≠有问题"
    from v3.script_agents.agents.script_review import _SYSTEM_PROMPT, _USER_TEMPLATE
    check("★ 评审 prompt 有『产出文件的结构』一节", "产出文件的结构" in _USER_TEMPLATE)
    check("prompt 里 output_shapes 占位符已接上", "{output_shapes}" in _USER_TEMPLATE)
    check("★★ prompt 明确『证据不足 ≠ 有问题』（真机两次第一轮打回的直接诱因）",
          "证据不足" in _SYSTEM_PROMPT)
    check("★ prompt 要求证据不足时写 suggestion 而不是判 false",
          "suggestion" in _SYSTEM_PROMPT and "反推" in _SYSTEM_PROMPT)
    check("prompt 指引用产出结构判 correctness",
          "并排给你" in _SYSTEM_PROMPT or "产出文件的结构" in _SYSTEM_PROMPT)
    check("★ prompt 要求看报错原文而非只看摘要", "以原文为准" in _SYSTEM_PROMPT)

    ok, why = _judge({"case": "real", "exit_code": 0, "output_files": []})
    check("real: exit 0 但无产出 → 不通过", not ok, why)
    ok, why = _judge({"case": "real", "exit_code": 0, "output_files": ["a.xlsx"]})
    check("real: exit 0 且有产出 → 通过", ok, why)
    ok, why = _judge({"case": "real", "exit_code": 1, "stderr": "boom",
                      "output_files": ["a.xlsx"]})
    check("real: 非零退出 → 不通过（哪怕有产出）", not ok, why)

    # ---- [4] 输出解析的健壮性 ----
    print("\n[4] harness 输出解析（stdout 里会混入别的东西）")
    check("无标记 → None", _parse_harness_output("random output") is None)
    check("标记后跟 JSON → 解析出来",
          (_parse_harness_output(f'pip noise\n{_MARK}\n{{"cases": []}}') or {}).get("cases") == [])
    check("标记前有噪声也能解析",
          _parse_harness_output(f'WARNING: xxx\nsome log\n{_MARK}\n{{"a": 1}}') == {"a": 1})
    check("标记后 JSON 再跟噪声也能解析",
          (_parse_harness_output(f'{_MARK}\n{{"a": 1}}\ntrailing log') or {}).get("a") == 1)
    check("标记后为空 → None", _parse_harness_output(f"x\n{_MARK}\n") is None)
    check("标记后是坏 JSON → None",
          _parse_harness_output(f"{_MARK}\nnot json at all") is None)

    # ---- [5] 汇总文本 ----
    print("\n[5] 汇总文本（进评审的判断依据）")
    summary = _summarize([
        {"case": "real", "passed": True, "verdict_reason": "跑通并产出 2 个文件"},
        {"case": "missing_col", "passed": False, "verdict_reason": "裸 traceback"},
        {"case": "empty", "passed": True, "verdict_reason": "优雅报错"},
    ])
    check("汇总含三遍中文名", all(k in summary for k in ("真实文件", "缺少一列", "空表")), summary)
    check("汇总区分通过/未通过", "通过" in summary and "未通过" in summary, summary)

    print()
    print("=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
