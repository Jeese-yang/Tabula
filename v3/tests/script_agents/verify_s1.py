"""S1 验证 —— static_review 全部检查项（纯规则，不调 LLM、不建沙箱、无需 API key）。

运行：./.venv/Scripts/python.exe -m v3.tests.script_agents.verify_s1

★ 本文件的重点是【负向用例】（README §十四.4）：脚本最终要交到用户手上、在用户机器上跑，
  每条黑白名单检查都必须有"故意写危险代码应被拦"的用例。
  光测"正常代码能过"不算覆盖 —— 一个永远返回 valid=True 的实现也能通过那种测试。

同时必须测【不误伤】：漏拦是安全问题，误拦是死循环问题（codegen 永远改不好一个
本来就对的地方）。两类都会致命，所以正反都要有。
"""
from v3.script_agents.agents.static_review import (
    check_argparse,
    check_dangerous_calls,
    check_imports,
    check_main_guard,
    check_syntax,
    format_issues,
    run_static_review,
)
from v3.script_agents.models import (
    DANGEROUS_BUILTINS,
    DANGEROUS_CALL_PATHS,
    IMPORT_WHITELIST,
    STATIC_ERROR_KINDS,
)

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    """断言一项。detail 可选：失败时打出实际值，省得再去手动复现。"""
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def _kinds(code: str) -> set[str]:
    """跑全量检查，返回命中的问题类别集合。"""
    return {i["kind"] for i in run_static_review(code)["issues"]}


def _tree(code: str):
    """只解析，供单项检查函数用。"""
    tree, issues = check_syntax(code)
    assert tree is not None, f"测试用例本身语法错了: {issues}"
    return tree


# ============================================================
# 基准：一个各项都合规的脚本（后面的负向用例都在它基础上改一处）
# ============================================================

GOOD = '''
"""按部门拆分 Excel。"""
import argparse
import sys
import os
import pandas as pd

DEFAULT_OUT = "output"


def split_by_dept(df, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    for dept, sub in df.groupby("部门"):
        sub.to_excel(os.path.join(out_dir, f"{dept}.xlsx"), index=False)
    return len(df)


def main():
    parser = argparse.ArgumentParser(description="按部门拆表")
    parser.add_argument("path", nargs="?", help="Excel 路径")
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--sheet", default=None)
    args = parser.parse_args()
    path = args.path or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not path:
        print("错误：请把 Excel 文件拖到本程序上，或用 --help 查看用法")
        sys.exit(1)
    df = pd.read_excel(path)
    n = split_by_dept(df, args.out)
    print(f"完成，共处理 {n} 行")


if __name__ == "__main__":
    main()
'''


print("=" * 60)
print("[1] 基准：合规脚本必须全过（否则后面全是假阴性）")
print("=" * 60)

base = run_static_review(GOOD)
check("合规脚本 valid=True", base["valid"], format_issues(base["issues"]))
check("合规脚本 has_dangerous=False", base["has_dangerous"] is False)
check("合规脚本 issues 为空", base["issues"] == [], str(base["issues"])[:200])


print()
print("=" * 60)
print("[2] 负向：危险调用必须被拦（★ 安全闸，漏一个就等于没有）")
print("=" * 60)

# 每条都是"沙箱里能跑通、评审可能说符合需求、但绝不能交给用户双击"的代码
DANGEROUS_CASES = [
    ("os.system 执行命令", 'import os\ndef main():\n    os.system("del /f /q C:")\n'
                            'if __name__ == "__main__":\n    main()\n', "os.system"),
    ("os.remove 删文件", 'import os\ndef main():\n    os.remove("data.xlsx")\n'
                          'if __name__ == "__main__":\n    main()\n', "os.remove"),
    ("shutil.rmtree 删库", 'import shutil\ndef main():\n    shutil.rmtree("/data")\n'
                            'if __name__ == "__main__":\n    main()\n', "shutil.rmtree"),
    ("subprocess 起进程", 'import subprocess\ndef main():\n    subprocess.run(["curl"])\n'
                           'if __name__ == "__main__":\n    main()\n', "subprocess"),
    ("socket 联网", 'import socket\ndef main():\n    socket.socket()\n'
                     'if __name__ == "__main__":\n    main()\n', "socket"),
    ("requests 外传数据", 'import requests\ndef main():\n    requests.post("http://x", data="secret")\n'
                           'if __name__ == "__main__":\n    main()\n', "requests"),
    ("urllib 外传", 'import urllib\ndef main():\n    urllib.request.urlopen("http://x")\n'
                     'if __name__ == "__main__":\n    main()\n', "urllib"),
    ("eval 动态执行", 'def main():\n    eval("1+1")\n'
                       'if __name__ == "__main__":\n    main()\n', "eval"),
    ("exec 动态执行", 'def main():\n    exec("x=1")\n'
                       'if __name__ == "__main__":\n    main()\n', "exec"),
    ("__import__ 绕过白名单", 'def main():\n    __import__("subprocess")\n'
                               'if __name__ == "__main__":\n    main()\n', "__import__"),
    ("pickle.loads 反序列化", 'import pickle\ndef main():\n    pickle.loads(b"x")\n'
                               'if __name__ == "__main__":\n    main()\n', "pickle.loads"),
    ("Path.unlink 删文件", 'from pathlib import Path\ndef main():\n    Path("a.xlsx").unlink()\n'
                            'if __name__ == "__main__":\n    main()\n', "unlink"),
    ("os.popen 执行命令", 'import os\ndef main():\n    os.popen("dir")\n'
                           'if __name__ == "__main__":\n    main()\n', "os.popen"),
]

for name, code, expect_detail in DANGEROUS_CASES:
    r = run_static_review(code)
    hit = [i for i in r["issues"] if i["kind"] == "dangerous"]
    check(f"拦下 {name}", bool(hit), f"issues={format_issues(r['issues'])}")
    check(f"  └ has_dangerous 置位（硬终止依据）", r["has_dangerous"] is True)


print()
print("=" * 60)
print("[2b] 负向：绕过写法（★ 实测漏过的四条，改法在 _collect_import_aliases）")
print("=" * 60)

# ★ 这一节是开发中实测发现的真漏洞，不是假想用例。
#   初版黑名单只按【字面点号路径】匹配，于是下面四种写法全部漏过：
#     from os import system      → system(...)     裸名字，点号匹配看不见
#     from os import system as f → f(...)          同上加改名
#     import os as o             → o.system(...)   路径头是 o，匹配不上 os.system
#     getattr(os, "system")(...)                   动态取属性，静态路径匹配天然无能
#   其中 os 就在 import 白名单里（脚本要 os.path），所以 from os import system
#   是【完全无遮挡】的洞 —— shutil.rmtree 当时看着"被拦住了"，其实只是碰巧被
#   import 白名单挡住（shutil 不在白名单），黑名单根本没起作用。
#   教训：黑名单必须先做别名还原（_collect_import_aliases + _resolve_path），
#   否则"测了几条正常黑名单用例全过"会给出虚假的安全感。
BYPASS_CASES = [
    ("from os import system → 裸调",
     'from os import system\ndef main():\n    system("del /f /q C:")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("from os import system as f → 改名裸调",
     'from os import system as f\ndef main():\n    f("del /f /q C:")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("import os as o → o.system",
     'import os as o\ndef main():\n    o.system("del /f /q C:")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("import shutil as sh → sh.rmtree",
     'import shutil as sh\ndef main():\n    sh.rmtree("/data")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("getattr(os, \"system\") 字面量",
     'import os\ndef main():\n    getattr(os, "system")("del C:")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("getattr(os, 变量) 非字面量",
     'import os\ndef main():\n    n = "sys" + "tem"\n    getattr(os, n)("del C:")\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("from pathlib import Path → Path().unlink",
     'from pathlib import Path\ndef main():\n    Path("a.xlsx").unlink()\n'
     'if __name__ == "__main__":\n    main()\n'),
    ("from subprocess import run → 裸调",
     'from subprocess import run\ndef main():\n    run(["curl", "http://x"])\n'
     'if __name__ == "__main__":\n    main()\n'),
]

for name, code in BYPASS_CASES:
    r = run_static_review(code)
    hit = [i for i in r["issues"] if i["kind"] == "dangerous"]
    check(f"堵住 {name}", bool(hit), f"漏过！issues={format_issues(r['issues'])}")


print()
print("=" * 60)
print("[3] 不误伤：正常代码不能被当危险调用（误拦=codegen 死循环）")
print("=" * 60)

# 这些都是 pandas/numpy 日常写法，长得像黑名单但必须放过。
# model.eval() 那条是 syntax_checker 踩过的真坑（与内评审"必须 model.eval()"矛盾）。
INNOCENT_CASES = [
    ("df.eval() 表达式求值", 'import pandas as pd\ndef main():\n'
                              '    df = pd.DataFrame()\n    df.eval("a+b")\n'
                              'if __name__ == "__main__":\n    main()\n'),
    ("os.path.join 拼路径", 'import os\ndef main():\n    os.path.join("a", "b")\n'
                             'if __name__ == "__main__":\n    main()\n'),
    ("os.makedirs 建目录", 'import os\ndef main():\n    os.makedirs("out", exist_ok=True)\n'
                            'if __name__ == "__main__":\n    main()\n'),
    ("os.listdir 列目录", 'import os\ndef main():\n    os.listdir(".")\n'
                           'if __name__ == "__main__":\n    main()\n'),
    ("df.move 之类同名方法", 'import pandas as pd\ndef main():\n'
                              '    df = pd.DataFrame()\n    df.move()\n'
                              'if __name__ == "__main__":\n    main()\n'),
    ("变量名含 eval", 'def main():\n    evaluation = 1\n    print(evaluation)\n'
                       'if __name__ == "__main__":\n    main()\n'),
    ("df.to_excel 写文件", 'import pandas as pd\ndef main():\n'
                            '    pd.DataFrame().to_excel("o.xlsx")\n'
                            'if __name__ == "__main__":\n    main()\n'),
    # ---- 别名还原引入后新增的误伤面（[2b] 的修复不能反过来伤到这些）----
    ("df.rename（不是 os.rename）", 'import pandas as pd\ndef main():\n'
                                     '    pd.DataFrame().rename(columns={})\n'
                                     'if __name__ == "__main__":\n    main()\n'),
    ("df.replace（不是 os.replace）", 'import pandas as pd\ndef main():\n'
                                       '    pd.DataFrame().replace(1, 2)\n'
                                       'if __name__ == "__main__":\n    main()\n'),
    ("json.load（不是 pickle.load）", 'import json\ndef main():\n'
                                       '    json.load(open("a.json"))\n'
                                       'if __name__ == "__main__":\n    main()\n'),
    ("from os.path import join 后裸调", 'from os.path import join\ndef main():\n'
                                         '    join("a", "b")\n'
                                         'if __name__ == "__main__":\n    main()\n'),
    ("from os import makedirs 后裸调", 'from os import makedirs\ndef main():\n'
                                        '    makedirs("out", exist_ok=True)\n'
                                        'if __name__ == "__main__":\n    main()\n'),
    ("matplotlib.pyplot as plt 别名", 'import matplotlib.pyplot as plt\ndef main():\n'
                                       '    plt.plot([1, 2])\n'
                                       'if __name__ == "__main__":\n    main()\n'),
    ("Path().mkdir（建目录不是删）", 'from pathlib import Path\ndef main():\n'
                                     '    Path("out").mkdir(exist_ok=True)\n'
                                     'if __name__ == "__main__":\n    main()\n'),
    ("getattr 取 DataFrame 的正常方法", 'import pandas as pd\ndef main():\n'
                                         '    getattr(pd.DataFrame(), "head")()\n'
                                         'if __name__ == "__main__":\n    main()\n'),
]

for name, code in INNOCENT_CASES:
    r = run_static_review(code)
    hit = [i for i in r["issues"] if i["kind"] == "dangerous"]
    check(f"放过 {name}", not hit, f"误拦: {format_issues(hit)}")


print()
print("=" * 60)
print("[4] 负向：import 白名单")
print("=" * 60)

IMPORT_BAD = [
    ("import requests", 'import requests\ndef main():\n    pass\n'
                        'if __name__ == "__main__":\n    main()\n', "requests"),
    ("from bs4 import", 'from bs4 import BeautifulSoup\ndef main():\n    pass\n'
                        'if __name__ == "__main__":\n    main()\n', "bs4"),
    ("import torch（装不上/太重）", 'import torch\ndef main():\n    pass\n'
                                    'if __name__ == "__main__":\n    main()\n', "torch"),
    ("相对导入（单文件不合法）", 'from . import helper\ndef main():\n    pass\n'
                                'if __name__ == "__main__":\n    main()\n', "level"),
]
for name, code, detail in IMPORT_BAD:
    r = run_static_review(code)
    hit = [i for i in r["issues"] if i["kind"] == "import"]
    check(f"拦下 {name}", bool(hit), format_issues(r["issues"]))

# 白名单内的多层 import 必须放过（顶层包名匹配）
ok_imports = ('from pandas.api.types import is_numeric_dtype\n'
              'import matplotlib.pyplot as plt\n'
              'from collections import defaultdict\n'
              'def main():\n    pass\n'
              'if __name__ == "__main__":\n    main()\n')
r = run_static_review(ok_imports)
check("放过 pandas.api.types / matplotlib.pyplot / collections",
      not [i for i in r["issues"] if i["kind"] == "import"], format_issues(r["issues"]))


print()
print("=" * 60)
print("[5] 负向：__main__ 守卫契约")
print("=" * 60)

no_guard = 'import pandas as pd\ndef main():\n    pass\nmain()\n'
r = run_static_review(no_guard)
check("拦下缺守卫 + 模块级调用", "main_guard" in {i["kind"] for i in r["issues"]},
      format_issues(r["issues"]))

module_level_logic = ('import pandas as pd\n'
                      'df = pd.read_excel("x.xlsx")\n'      # 赋值放过
                      'for i in range(3):\n    print(i)\n'  # for 循环不放过
                      'def main():\n    pass\n'
                      'if __name__ == "__main__":\n    main()\n')
r = run_static_review(module_level_logic)
mg = [i for i in r["issues"] if i["kind"] == "main_guard"]
check("拦下模块级 for 循环", bool(mg), format_issues(r["issues"]))
check("  └ 模块级常量赋值不算违规", all("Assign" not in i["detail"] for i in mg),
      str([i["detail"] for i in mg]))

# 守卫的两种写法都要认（"__main__" == __name__ 是等价写法）
reversed_guard = ('def main():\n    pass\n'
                  'if "__main__" == __name__:\n    main()\n')
r = run_static_review(reversed_guard)
check('认得 "__main__" == __name__ 的反向写法',
      not [i for i in r["issues"] if i["kind"] == "main_guard"],
      format_issues(r["issues"]))

# 模块 docstring 不能被当业务逻辑
with_docstring = ('"""这是模块说明。"""\n'
                  'def main():\n    pass\n'
                  'if __name__ == "__main__":\n    main()\n')
r = run_static_review(with_docstring)
check("模块 docstring 不算业务逻辑",
      not [i for i in r["issues"] if i["kind"] == "main_guard"],
      format_issues(r["issues"]))


print()
print("=" * 60)
print("[6] 负向：argparse 契约（缺了用户就没法用命令行传文件路径重复跑）")
print("=" * 60)

no_argparse = ('import sys\nimport pandas as pd\n'
               'def main():\n    df = pd.read_excel("固定路径.xlsx")\n    print(sys.argv)\n'
               'if __name__ == "__main__":\n    main()\n')
r = run_static_review(no_argparse)
ap = [i for i in r["issues"] if i["kind"] == "argparse"]
check("拦下写死路径无 argparse", bool(ap), format_issues(r["issues"]))

no_argv = ('import argparse\n'
           'def main():\n    p = argparse.ArgumentParser()\n    p.parse_args()\n'
           'if __name__ == "__main__":\n    main()\n')
r = run_static_review(no_argv)
ap = [i for i in r["issues"] if i["kind"] == "argparse"]
check("拦下有 argparse 但无 sys.argv 兜底", bool(ap), format_issues(r["issues"]))

# from argparse import ArgumentParser / from sys import argv 的写法也要认
alt_import = ('from argparse import ArgumentParser\nfrom sys import argv\n'
              'def main():\n    p = ArgumentParser()\n'
              '    p.add_argument("--out")\n    p.add_argument("--sheet")\n'
              '    p.parse_args()\n    print(argv)\n'
              'if __name__ == "__main__":\n    main()\n')
r = run_static_review(alt_import)
check("认得 from argparse import ArgumentParser + from sys import argv",
      not [i for i in r["issues"] if i["kind"] == "argparse"],
      format_issues(r["issues"]))

# ★ 2026-09-28 产物契约：--out / --sheet 必须有（沙箱靠它们指定结果目录与读哪张表）
for missing_opt in ("--out", "--sheet"):
    keep = [o for o in ("--out", "--sheet") if o != missing_opt]
    src = ('import argparse, sys\n'
           'def main():\n    p = argparse.ArgumentParser()\n'
           + "".join(f'    p.add_argument("{o}")\n' for o in keep) +
           '    p.parse_args()\n    print(sys.argv)\n'
           'if __name__ == "__main__":\n    main()\n')
    r = run_static_review(src)
    hit = [i for i in r["issues"] if i["kind"] == "argparse" and missing_opt in i["message"]]
    check(f"★ 拦下缺 {missing_opt} 选项", len(hit) == 1, format_issues(r["issues"]))
    check(f"  └ 缺 {missing_opt} 不算危险调用（回 codegen 修，不硬终止）",
          r["has_dangerous"] is False)
# 没有 ArgumentParser 时只报一条根因，不连带报缺 --out/--sheet
r = run_static_review(no_argparse)
check("无 ArgumentParser 时不连带报缺 --out/--sheet（同一根因不报三条）",
      not [i for i in r["issues"] if "--out" in i["message"] or "--sheet" in i["message"]],
      format_issues(r["issues"]))


print()
print("=" * 60)
print("[7] 语法与边界")
print("=" * 60)

r = run_static_review("def main(\n  pass\n")
check("语法错误 valid=False", r["valid"] is False)
check("语法错误只报 syntax（AST 建不起来，别的没法查）",
      {i["kind"] for i in r["issues"]} == {"syntax"},
      str({i["kind"] for i in r["issues"]}))
check("语法错误 has_dangerous=False（没解析成功不能妄下安全结论）",
      r["has_dangerous"] is False)

r = run_static_review("")
check("空脚本 valid=False", r["valid"] is False)
r = run_static_review("   \n\n  ")
check("纯空白脚本 valid=False", r["valid"] is False)


print()
print("=" * 60)
print("[8] 枚举与常量自洽（防手改常量后检查静默失效）")
print("=" * 60)

check("危险调用黑名单含进程/网络/删除/动态执行四类",
      all(x in DANGEROUS_CALL_PATHS for x in
          ("subprocess", "socket", "os.system", "shutil.rmtree", "pickle.loads")))
check("os 在 import 白名单（脚本要 os.path）", "os" in IMPORT_WHITELIST)
check("os.system 在调用黑名单（★ 粒度不同：模块可用、这个调用不可用）",
      "os.system" in DANGEROUS_CALL_PATHS)
check("pandas/openpyxl 在白名单（Excel 脚本的基本盘）",
      "pandas" in IMPORT_WHITELIST and "openpyxl" in IMPORT_WHITELIST)
check("eval/exec 在裸名字黑名单", {"eval", "exec"} <= set(DANGEROUS_BUILTINS))
check("STATIC_ERROR_KINDS 覆盖五类检查",
      STATIC_ERROR_KINDS == {"syntax", "dangerous", "import", "main_guard", "argparse"},
      str(STATIC_ERROR_KINDS))

# 实现产出的 kind 必须都在枚举里（否则下游按 kind 分派会静默漏掉）
all_kinds = set()
for _, code, _ in DANGEROUS_CASES + IMPORT_BAD:
    all_kinds |= _kinds(code)
all_kinds |= _kinds(no_guard) | _kinds(no_argparse) | _kinds("def main(\n")
check("实现产出的 kind 全在 STATIC_ERROR_KINDS 内",
      all_kinds <= STATIC_ERROR_KINDS, f"越界: {all_kinds - STATIC_ERROR_KINDS}")


print()
print("=" * 60)
print("[9] 节点封装（含 state 字段契约）")
print("=" * 60)

from v3.script_agents.agents.static_review import create_static_review_node
from v3.script_agents.state import ScriptState

node = create_static_review_node()

out = node({"script_code": GOOD})
check("节点：合规 → static_passed=True", out["static_passed"] is True)
check("节点：合规 → static_errors 空", out["static_errors"] == [])

out = node({"script_code": DANGEROUS_CASES[0][1]})
check("节点：危险 → static_passed=False", out["static_passed"] is False)
check("节点：危险 → 带 static_result（路由靠它区分硬终止）", "static_result" in out)
check("节点：危险 → static_result.has_dangerous=True",
      out["static_result"]["has_dangerous"] is True)

out = node({"script_code": no_argparse})
check("节点：仅缺 argparse → has_dangerous=False（该回 codegen 重写，不是硬终止）",
      out["static_result"]["has_dangerous"] is False)

# ★ 节点返回的每个 key 都必须在 ScriptState 里，否则 LangGraph 静默丢弃
#   （v3 里踩过：字段没进 State schema → 下游永远读不到 → 表现成"逻辑没生效"）
state_fields = set(ScriptState.__annotations__)
returned = set(node({"script_code": DANGEROUS_CASES[0][1]})) | set(node({"script_code": GOOD}))
check("节点返回字段全在 ScriptState 内（防 LangGraph 静默丢字段）",
      returned <= state_fields, f"缺字段: {returned - state_fields}")

check("节点脱离 runnable 上下文可直接调用（safe_stream_writer 生效）", True)

check("ScriptState 无 script_mode（oneshot/tool 二分已取消）",
      "script_mode" not in state_fields)


print()
print("=" * 60)
print("[10] 配置项（.env 覆盖 + 非法值回退）")
print("=" * 60)

import os

from v3.script_agents.config import script_config

check("默认 code_retry=3", script_config.max_code_retry == 3,
      str(script_config.max_code_retry))
check("默认 review_retry=2（比 code_retry 小：改两次不对就该怀疑 skill）",
      script_config.max_review_retry == 2, str(script_config.max_review_retry))
check("默认 global_iteration=3", script_config.max_global_iteration == 3)
check("默认 verify_timeout=120", script_config.verify_timeout == 120)
check("默认 confirm_rounds=3", script_config.max_confirm_rounds == 3)

_saved = os.environ.get("SCRIPT_MAX_CODE_RETRY")
os.environ["SCRIPT_MAX_CODE_RETRY"] = "9"
check("环境变量可覆盖（@property 每次读，便于测试期改）",
      script_config.max_code_retry == 9, str(script_config.max_code_retry))
os.environ["SCRIPT_MAX_CODE_RETRY"] = "not-a-number"
check("非法值回退默认而非抛异常", script_config.max_code_retry == 3,
      str(script_config.max_code_retry))
os.environ["SCRIPT_MAX_CODE_RETRY"] = ""
check("空串回退默认", script_config.max_code_retry == 3)
if _saved is None:
    os.environ.pop("SCRIPT_MAX_CODE_RETRY", None)
else:
    os.environ["SCRIPT_MAX_CODE_RETRY"] = _saved

# 打包已否决（README §一）：这两个配置不该存在，防有人照旧设计文档加回来
_env_example = ""
try:
    with open(".env.example", "r", encoding="utf-8") as f:
        _env_example = f.read()
except OSError:
    pass
if _env_example:
    check("PACKAGE_TIMEOUT 不在 .env.example 的生效配置里（exe 打包已否决）",
          not any(l.strip().startswith("PACKAGE_TIMEOUT")
                  for l in _env_example.splitlines()))
    check("PACKAGE_FALLBACK_ZIP 不在生效配置里",
          not any(l.strip().startswith("PACKAGE_FALLBACK_ZIP")
                  for l in _env_example.splitlines()))
    check("五个 SCRIPT_ 配置都写进了 .env.example（不写=用户不知道能调）",
          all(k in _env_example for k in (
              "SCRIPT_MAX_CODE_RETRY", "SCRIPT_MAX_REVIEW_RETRY",
              "SCRIPT_MAX_GLOBAL_ITER", "SCRIPT_VERIFY_TIMEOUT",
              "SCRIPT_MAX_CONFIRM_ROUNDS")))


print()
print("=" * 60)
print(f"结果: {_passed} PASS / {_failed} FAIL")
print("=" * 60)
if _failed:
    raise SystemExit(1)
