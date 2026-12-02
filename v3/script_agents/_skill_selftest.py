"""基座 skill 自测 —— 直接 exec / 真跑 `skills/script_excel_tool.md` 的参考代码。

运行：./.venv/Scripts/python.exe -m v3.script_agents._skill_selftest

★ 为什么必须有这个（README §十四.5，预测侧的血泪教训）：
  skill 参考代码是 markdown 文本，平时只当提示词喂给 LLM，【从不本地执行】。
  往里加的代码属于"写完没验过"状态 —— 有 bug 要么在沙箱里炸（浪费一轮），
  要么静默产出错误结果。预测侧靠同款自测抓到过"分类泄露排行归一化错导致
  每次都误报标签泄露"的真 bug。

本文件用真实 Excel 跑六个场景，判据不是"能跑"而是【三遍验证的那套标准】：
真实文件跑成功且有产出、异常输入优雅报错（非零退出 + 可读中文 + 无裸 traceback）。
这也顺带证明了基座 skill 自己就满足它教给 LLM 的那些约束。
"""
from __future__ import annotations

import os
import pathlib
import re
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


SKILL_PATH = pathlib.Path(__file__).resolve().parents[1] / "skills" / "script_excel_tool.md"


def _extract_code(md: str) -> str:
    blocks = re.findall(r"```python\n(.*?)```", md, re.DOTALL)
    assert blocks, "基座 skill 里没有 ```python 代码块"
    return blocks[0]


def _all_code_blocks(md: str) -> list[str]:
    """所有 ```python 代码块。第 0 块是 ## 参考案例（完整脚本），
    其后是「业务逻辑的四种形状」里的各个 process() 骨架。"""
    return re.findall(r"```python\n(.*?)```", md, re.DOTALL)


def _splice_process(full_script: str, process_impl: str) -> str:
    """把某个形状的 process() 骨架接进完整脚手架，得到一个可真跑的脚本。

    ★ 为什么要拼：四种形状的骨架在 skill 里只是 process() 一个函数，
      单独 exec 什么也验不到。而"骨架能不能真跑"必须验 ——
      这些代码平时只当提示词喂给 LLM、从不本地执行，等于"写完没验过"状态
      （本文件开头那条教训）。原来只测了形状①（=参考案例），
      另外三个是 A1 新加的，一行都没跑过。

    做法：把参考案例里的 def process(...) 整段替换掉，其余（parse_args /
    load_excel / main / 常量）原样保留 —— 这也正是 LLM 被要求的做法。
    """
    marker = "\ndef process("
    start = full_script.index(marker)
    # process 之后的下一个模块级 def 就是替换区间的终点
    rest = full_script[start + len(marker):]
    nxt = rest.index("\ndef ")
    end = start + len(marker) + nxt
    return full_script[:start] + "\n" + process_impl.strip() + "\n" + full_script[end:]


def main() -> int:
    import pandas as pd

    print("=" * 60)
    print("基座 skill 自测（skills/script_excel_tool.md 的参考代码真跑一遍）")
    print("=" * 60)

    md = SKILL_PATH.read_text(encoding="utf-8")
    code = _extract_code(md)

    # ---- [1] 静态检查：基座 skill 必须自己就满足它教给 LLM 的约束 ----
    print("\n[1] 基座代码过 static_review（教什么就得自己做到）")
    from v3.script_agents.agents.static_review import format_issues, run_static_review

    r = run_static_review(code)
    check("参考代码通过 static_review", r["valid"], format_issues(r["issues"]))
    check("无危险调用", r["has_dangerous"] is False)

    # ---- [2] 真跑六个场景 ----
    print("\n[2] 真实 Excel 端到端（判据=三遍验证那套标准）")
    tmp = tempfile.mkdtemp(prefix="skill_selftest_")
    py = sys.executable
    script = os.path.join(tmp, "split_by_dept.py")
    pathlib.Path(script).write_text(code, encoding="utf-8")

    def run(args, cwd=tmp):
        return subprocess.run(
            [py, script] + args, capture_output=True, text=True,
            encoding="utf-8", errors="replace", cwd=cwd, timeout=120,
        )

    def graceful(res) -> bool:
        """优雅报错 = 非零退出 + 无裸 traceback + 有中文提示。"""
        return (res.returncode != 0
                and "Traceback" not in (res.stderr or "")
                and bool((res.stdout or "").strip()))

    try:
        # case1: 真实文件。刻意含合并单元格效果（部门只有首行有值，其余是 NaN）
        p1 = os.path.join(tmp, "real.xlsx")
        pd.DataFrame({"部门": ["销售", None, None, "技术", None],
                      "金额": [1, 2, 3, 4, 5],
                      "姓名": list("abcde")}).to_excel(p1, index=False)
        r1 = run([p1])
        check("real: 跑成功（exit 0）", r1.returncode == 0,
              (r1.stderr or r1.stdout)[:200])
        out_dir = os.path.join(tmp, "输出结果")
        produced = sorted(os.listdir(out_dir)) if os.path.isdir(out_dir) else []
        # ★ 2026-09-28 产物契约：一个 xlsx，每组一个 sheet（前端按 sheet 插进工作簿）
        check("real: 只产出一个结果文件", produced == ["各部门数据.xlsx"], str(produced))
        sheets1 = (pd.read_excel(os.path.join(out_dir, produced[0]), sheet_name=None)
                   if produced else {})
        # ★ 合并单元格没 ffill 会多出一个空白分组 / 漏行 —— 这是 skill 里专门教的一条
        check("real: 合并单元格 ffill 生效（只有 2 个部门 sheet，无空白组）",
              sorted(sheets1) == ["技术", "销售"], str(sorted(sheets1)))
        check("real: sheet 里没有 Unnamed 列（index=False 生效）",
              not any(str(c).startswith("Unnamed") for df in sheets1.values() for c in df.columns))
        check("real: 5 行全部落到分组里（没漏行）", "共 5 行" in (r1.stdout or ""),
              (r1.stdout or "")[-200:])

        # case2: 缺必需列 → 必须优雅报错
        p2 = os.path.join(tmp, "missing.xlsx")
        pd.DataFrame({"金额": [1, 2], "姓名": ["a", "b"]}).to_excel(p2, index=False)
        r2 = run([p2])
        check("missing_col: 优雅报错（非零退出 + 无裸 traceback）", graceful(r2),
              f"rc={r2.returncode} stderr={(r2.stderr or '')[:150]}")
        check("missing_col: 报错里列出了实际有哪些列（告诉用户怎么办）",
              "金额" in (r2.stdout or ""), (r2.stdout or "")[:200])

        # case3: 空表（只有表头）→ 必须优雅报错
        p3 = os.path.join(tmp, "empty.xlsx")
        pd.DataFrame({"部门": [], "金额": []}).to_excel(p3, index=False)
        r3 = run([p3])
        check("empty: 优雅报错", graceful(r3),
              f"rc={r3.returncode} stderr={(r3.stderr or '')[:150]}")

        # case4: 不传参数（模拟用户直接双击）→ 必须提示用法
        r4 = run([])
        check("no_args: 优雅报错并提示用法", graceful(r4),
              f"rc={r4.returncode} out={(r4.stdout or '')[:150]}")
        check("no_args: 提示里说了怎么用（命令行用法）",
              "python" in (r4.stdout or ""), (r4.stdout or "")[:200])

        # case5: 文件不存在
        r5 = run(["不存在的文件.xlsx"])
        check("not_found: 优雅报错", graceful(r5),
              f"rc={r5.returncode} stderr={(r5.stderr or '')[:150]}")

        # case6: 表头带空格 + 分组值含 sheet 名非法字符 + 超长同前缀名（截断后撞名）
        #        都是 skill 里专门教的（表头 strip、sheet 名清洗、31 字符截断撞名加序号）
        p6 = os.path.join(tmp, "dirty.xlsx")
        long_a, long_b = "长" * 31 + "甲", "长" * 31 + "乙"
        pd.DataFrame({"部门 ": ["A/B", "C:D", "E[F]", long_a, long_b],
                      "金额": [1, 2, 3, 4, 5]}).to_excel(p6, index=False)
        r6 = run([p6, "--out", "out6"])
        check("dirty: 表头带尾随空格仍能识别列（strip 生效）",
              r6.returncode == 0, (r6.stderr or r6.stdout)[:200])
        out6 = os.path.join(tmp, "out6")
        p6_files = sorted(os.listdir(out6)) if os.path.isdir(out6) else []
        names6 = (list(pd.read_excel(os.path.join(out6, p6_files[0]), sheet_name=None))
                  if p6_files else [])
        check("dirty: sheet 名非法字符被清洗（Excel 才写得出来）",
              {"AB", "CD", "EF"} <= set(names6), str(names6))
        check("★ dirty: 超长名截断后撞名 → 加序号区分，两组都在（没有互相覆盖）",
              len(names6) == 5 and len(set(names6)) == 5
              and all(len(n) <= 31 for n in names6), str(names6))

        # case7: ★ 多 sheet 工作簿 + --sheet（2026-09-28：上传的是用户工作簿副本，
        #        处理过几次后会有好几张 sheet，脚本必须读用户选的那张）
        p7 = os.path.join(tmp, "multi.xlsx")
        with pd.ExcelWriter(p7) as w:
            pd.DataFrame({"x": [1]}).to_excel(w, sheet_name="上次结果", index=False)
            pd.DataFrame({"部门": ["财务", "法务"], "金额": [1, 2]}).to_excel(
                w, sheet_name="原始数据", index=False)
        r7 = run([p7, "--out", "out7", "--sheet", "原始数据"])
        check("multi: --sheet 指定第二张也能跑（第一张没有部门列）",
              r7.returncode == 0, (r7.stderr or r7.stdout)[:200])
        out7 = os.path.join(tmp, "out7")
        f7 = sorted(os.listdir(out7)) if os.path.isdir(out7) else []
        n7 = list(pd.read_excel(os.path.join(out7, f7[0]), sheet_name=None)) if f7 else []
        check("multi: 读的确实是指定那张（产出 财务/法务 两个 sheet）",
              sorted(n7) == ["法务", "财务"], str(n7))
        r7b = run([p7, "--sheet", "不存在"])
        check("multi: --sheet 不存在 → 优雅报错并列出有哪些 sheet",
              graceful(r7b) and "原始数据" in (r7b.stdout or ""),
              (r7b.stdout or "")[:200])

        # ---- [3] --help 必须可用（用户重复跑时唯一的自助入口）----
        print("\n[3] CLI 契约")
        rh = run(["--help"])
        check("--help 可用且退出码 0", rh.returncode == 0,
              f"rc={rh.returncode}")
        check("--help 输出里有用法说明", "usage" in (rh.stdout or "").lower(),
              (rh.stdout or "")[:150])

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- [3b] 净化不能改坏代码（★ 实测炸过，见 _sanitize_code_line 的注释）----
    print("\n[3b] _sanitize 净化后代码仍可解析（字符串字面量不能被动）")
    import ast as _ast

    from v3.script_agents.agents.script_skill_gen import _sanitize, _validate

    sanitized_md = _sanitize(md)
    sanitized_code = _extract_code(sanitized_md)
    try:
        _ast.parse(sanitized_code)
        check("基座代码过 _sanitize 后仍可 AST 解析", True)
    except SyntaxError as e:
        check("基座代码过 _sanitize 后仍可 AST 解析", False, f"{e}")
    check("_sanitize 后仍过 _validate", _validate(sanitized_md) == [],
          str(_validate(sanitized_md)))
    # ★ 这一条是真炸过的：无脑 str.replace 整块会把字符串里的「」换成 ASCII 引号，
    #   print(f"结果在「{x}」目录下") → print(f"结果在"{x}"目录下") → SyntaxError
    check("字符串字面量里的「」未被改成 ASCII 引号（曾致 SyntaxError）",
          "「" in sanitized_code or "「" not in code,
          "字符串内全角括号被误改")
    check("代码块里的中文注释未被清成空格（注释要交到用户手上）",
          "合并单元格" in sanitized_code, "中文注释被清掉了")

    # 构造一个含全角符号的用例，验净化确实在干活（不是什么都不做就"通过"）
    dirty = ('# 说明：relu → kaiming，用全角＋号\n'
             'x = 1 ＋ 2\n'
             'print(f"完成：共 {n} 行，写到「{p}」")\n')
    fixed = _sanitize("```python\n" + dirty + "```")
    fixed_code = _extract_code(fixed)
    check("净化确实生效：全角＋已变 ASCII", "＋" not in fixed_code, fixed_code)
    check("净化确实生效：注释里箭头已变 ->", "->" in fixed_code, fixed_code)
    check("净化后仍保留注释中文", "说明" in fixed_code, fixed_code)
    try:
        _ast.parse(fixed_code)
        check("含全角的脏代码净化后可解析", True)
    except SyntaxError as e:
        check("含全角的脏代码净化后可解析", False, f"{e} — {fixed_code!r}")

    # ---- [3c] ★ 四种形状的骨架各自真跑（A1 新增，原来只测了形状①）----
    print("\n[3c] ★ 业务逻辑四种形状：每种都拼进脚手架真跑一遍")
    from v3.script_agents.agents.script_skill_gen import _mixed_shapes

    blocks = _all_code_blocks(md)
    check("基座有 4 个 python 代码块（参考案例 + 三个形状骨架）",
          len(blocks) == 4, f"实际 {len(blocks)} 个")
    # ★ 每个骨架单独看都必须【只命中一种形状】。否则 LLM 抄一个骨架就自带混用，
    #   _validate 会把一份本来正确的 skill 打回 —— 基座自己得先干净。
    for i, b in enumerate(blocks):
        check(f"代码块{i} 自身不混用形状（基座得自己先干净）",
              _mixed_shapes(b) == [], str(_mixed_shapes(b)))

    # 形状②③④ 的骨架拼进脚手架跑真数据。判据仍是三遍验证那套。
    # ★ 2026-09-28 产物契约：骨架都写脚手架的 OUT_FILE（一个 xlsx），不再各起文件名 ——
    #   否则 LLM 照抄骨架会留下与 spec.output_files 不一致的名字。
    _OUT = "各部门数据.xlsx"
    for i, b in enumerate(blocks[1:], 1):
        check(f"代码块{i}（形状骨架）写的是 OUT_FILE（不另起文件名）",
              "os.path.join(out_dir, OUT_FILE)" in b)
    SHAPE_CASES = [
        # (骨架下标, 名字, 输入 DataFrame 构造, 期望产出文件名, 额外断言)
        (1, "形状②汇总成一张表",
         {"部门": ["销售", None, "技术", "技术"], "金额": ["1,200", "300", "40", "5"],
          "姓名": list("abcd")},
         _OUT, "个分组"),
        (2, "形状③原表加计算列",
         {"利润": [10, 20, 0, 5], "金额": [100, 0, 50, 25],
          "部门": ["A", "B", "C", "D"]},
         _OUT, "新增列"),
        # ★ 每个夹具都必须带脚手架 REQUIRED_COLUMNS 里的「部门」——
        #   骨架只换 process()，load_excel 的必需列校验照旧生效，
        #   缺了会在校验处优雅报错退出（那是脚手架在正常工作，不是骨架的问题）。
        (3, "形状④过滤清洗后输出",
         {"客户身份证号": ["110101199003078888", "110101199003078888", "0012345"],
          "日期": ["2026-01-01", "2026-03-01", "2026-02-01"], "金额": [1, 2, 3],
          "部门": ["销售", "销售", "技术"]},
         _OUT, "去重"),
    ]
    for idx, label, data, want_file, want_word in SHAPE_CASES:
        spliced = _splice_process(code, blocks[idx])
        # 拼出来的脚本要先过 static_review 与 AST —— 不然真跑失败分不清是骨架
        # 有 bug 还是拼接拼坏了
        rs = run_static_review(spliced)
        check(f"{label}: 拼接后过 static_review", rs["valid"],
              format_issues(rs["issues"]))

        t2 = tempfile.mkdtemp(prefix="shape_")
        try:
            sp = os.path.join(t2, "shape.py")
            pathlib.Path(sp).write_text(spliced, encoding="utf-8")
            xl = os.path.join(t2, "in.xlsx")
            pd.DataFrame(data).to_excel(xl, index=False)
            rr = subprocess.run([py, sp, xl], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", cwd=t2,
                                timeout=120)
            check(f"{label}: 真跑成功（exit 0）", rr.returncode == 0,
                  (rr.stderr or rr.stdout)[:250])
            od = os.path.join(t2, "输出结果")
            got = sorted(os.listdir(od)) if os.path.isdir(od) else []
            check(f"{label}: 只产出一个结果文件 {want_file}（产物契约）",
                  got == [want_file], str(got))
            check(f"{label}: 打印了处理情况（含『{want_word}』）",
                  want_word in (rr.stdout or ""), (rr.stdout or "")[:250])

            # 逐形状的专属检查 —— 这些正是各骨架注释里那些 ★ 要防的坑
            if want_file in got:
                res = pd.read_excel(os.path.join(od, want_file), dtype=str)
                if idx == 1:
                    # ② 多级索引必须已摊平：列名里不该有元组痕迹
                    check("形状②: 列名已摊平（无多级索引残留）",
                          not any("(" in c and "," in c for c in res.columns),
                          str(list(res.columns)))
                    check("形状②: 分组键还在（reset_index 生效）",
                          "部门" in res.columns, str(list(res.columns)))
                    # "1,200" 这种文本金额必须被 to_numeric 处理掉，不能变字符串拼接
                    check("★ 形状②: 文本金额没被当字符串拼接",
                          not any("1,2003" in str(v) for v in res.values.ravel()),
                          str(res.values.ravel())[:200])
                elif idx == 2:
                    # ③ 分母 0 必须留空而不是 inf
                    check("★ 形状③: 分母为 0 的行留空而不是 inf",
                          not any("inf" in str(v).lower() for v in res.values.ravel()),
                          str(res.values.ravel())[:200])
                    check("形状③: 原有列都还在（没被重建弄丢）",
                          {"利润", "金额", "部门"} <= set(res.columns),
                          str(list(res.columns)))
                    check("形状③: 行数与原表一致（加列不该丢行）",
                          len(res) == len(data["利润"]), f"{len(res)} 行")
                elif idx == 3:
                    # ④ 去重必须真的删了行，且 ID 列不能被写坏
                    check("★ 形状④: 真的删掉了重复行（subset 显式生效）",
                          len(res) == 2, f"{len(res)} 行")
                    ids = set(res["客户身份证号"].dropna())
                    check("★ 形状④: ID 列没被写坏（18 位身份证 + 前导零）",
                          ids <= set(data["客户身份证号"]), str(ids))
                    check("★ 形状④: 保留的是最新一条（按日期排过序）",
                          "2026-03-01" in str(res.values.ravel()),
                          str(res.values.ravel())[:200])
        finally:
            shutil.rmtree(t2, ignore_errors=True)

    # ---- [4] skill 文本自身的契约（LLM 会照抄这些约束）----
    print("\n[4] skill 文本契约（改 skill 时别把这些教条删了）")
    for must in ("argparse", "sys.argv", '__name__ == "__main__"',
                 "sys.exit(1)", "ffill", "utf-8-sig", "index=False"):
        check(f"skill 文本提到 {must}", must in md)
    check("skill 列出了 import 白名单", "pandas" in md and "openpyxl" in md)
    check("skill 列出了危险调用禁令", "subprocess" in md and "os.system" in md)
    # ★ 2026-08-03 真机暴露：原措辞是"dtype=str 只在需要时用"（在警告别乱用），
    #   没说【什么时候必须用】，于是 LLM 写了裸 read_excel、身份证号被静默改坏。
    check("★ skill 把 ID 列 dtype=str 写成硬要求（不是'可选项'）",
          "ID_COLUMNS" in md and "硬要求" in md)
    check("★ skill 举了具体的损坏例子（抽象规则记不住）",
          "110101199003078896" in md and "0012345" in md)
    check("skill 同时警告了反面（计算列不能 dtype=str）",
          "字符串拼接" in md)
    check("参考代码真的用了 ID_COLUMNS 读表",
          "ID_COLUMNS" in code and "dtype=dtypes" in code)
    check("skill 强调代码区必须 ASCII（中文只在字符串/注释）", "ASCII" in md)
    check("skill 说明了 sheet 名 31 字符限制", "31" in md)

    # ---- [4b] 多形状契约（A1 新增）----
    print("\n[4b] 多形状契约（基座必须把『选一个』说清楚）")
    check("★ skill 有『业务逻辑的四种形状』一节",
          "业务逻辑的四种形状" in md)
    for shape in ("逐组写多个 sheet", "汇总成一张表", "原表加计算列", "过滤清洗后输出"):
        check(f"skill 列出了形状「{shape}」", shape in md)
    # ★ 这条最关键：不写明"互斥、选一个"，LLM 会把四个骨架全抄下来
    check("★ skill 明确四种形状是【选一个】而非拼在一起",
          "选一种" in md and "互斥" in md)
    check("skill 给了怎么选的依据（按用户想拿到什么）",
          "用户想要的东西" in md or "用户最后想拿到什么" in md)
    check("skill 说明脚手架部分照抄、只换 process()",
          "process()" in md and "照抄" in md)
    # 各形状特有的坑必须在文本里（LLM 会照抄这些注释）
    for pit, why in (("reset_index", "形状②多级索引/分组键"),
                     ("to_numeric", "形状②聚合列必须是数字"),
                     ("mask", "形状③分母为 0 不能产出 inf"),
                     ("subset", "形状④不给 subset 等于没去重")):
        check(f"skill 写了 {pit}（{why}）", pit in md)
    check("★ skill 要求清洗类必须打印删了多少行（静默删数据最坏）",
          "删掉" in md and "静默删数据" in md)

    # ★ S6 已砍掉 运行.bat（交付物只有 result/ + .py + 说明.txt）。
    #   基座里若还写着"拖到 运行.bat 上"，LLM 会照抄进 docstring，
    #   用户拿到的脚本里写着一个压缩包里根本不存在的文件。
    check("★ 基座不再提 运行.bat（S6 已砍掉，措辞漂移会误导用户）",
          "运行.bat" not in md, "仍有 运行.bat 的措辞")

    print()
    print("=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
