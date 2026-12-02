"""code_sanitize 回归验证 —— 覆盖历史上踩过的五轮真机 bug（纯规则，不调 LLM）。

跑法（仓库根）：./.venv/Scripts/python.exe -m v3.tests.tools.verify_code_sanitize

背景：这套净化实现是 ANN 训练侧踩了五轮真机 bug 才稳定的，2026-07-30 从
ann_agents/agents/train_codegen.py 提升到 tools/code_sanitize.py 供脚本生成子系统共用。
提升属机械改动，但被提升的是已真机验证的稳定代码，故补这份专项验证锁住行为。
"""
from __future__ import annotations

import ast

from v3.tools.code_sanitize import strip_code_fences, fix_fullwidth_punct, FULLWIDTH_MAP

_passed = 0
_failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def parses(code: str) -> bool:
    """净化后的代码必须能过 Python 解析 —— 这是所有净化的最终目的。"""
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False


print("== 基础：围栏剥除 ==")
check("去 ```python 围栏", strip_code_fences("```python\nimport torch\n```") == "import torch")
check("去裸 ``` 围栏", strip_code_fences("```\nx=1\n```") == "x=1")
check("无围栏原样", strip_code_fences("y=2") == "y=2")

print("\n== 第5轮 bug：说明文字混入（line 1 invalid syntax 的根因）==")
# LLM 重生成时常"先中文说明再代码块"，只剥首尾围栏会把说明当代码
_with_prose = """好的，我来修复这个问题。主要改动是补上缺失的 fillna。

```python
import pandas as pd
df = pd.read_excel("a.xlsx")
```

以上代码已修复。"""
_r = strip_code_fences(_with_prose)
check("说明文字被剔除", "好的" not in _r and "以上代码" not in _r, _r[:80])
check("代码被保留", "import pandas" in _r and "read_excel" in _r)
check("结果可解析", parses(_r), _r[:120])

print("\n== 第5轮 bug：多代码块拼接 ==")
_multi = "先读数据：\n```python\nimport pandas as pd\n```\n再处理：\n```python\ndf = pd.DataFrame()\n```"
_r = strip_code_fences(_multi)
check("两块都在", "import pandas" in _r and "pd.DataFrame()" in _r)
check("说明文字剔除", "先读数据" not in _r and "再处理" not in _r)
check("拼接后可解析", parses(_r), _r[:120])

print("\n== 第4轮 bug：markdown 缩进代码块（unexpected indent）==")
_indented = "```python\n    import os\n    x = 1\n    if x:\n        print(x)\n```"
_r = strip_code_fences(_indented)
check("公共缩进被 dedent", _r.startswith("import os"), repr(_r[:40]))
check("内层缩进保留", "    print(x)" in _r, repr(_r))
check("dedent 后可解析", parses(_r), _r[:120])

# 首行缩进 + 无围栏（实测偶发于预处理代码）
_r2 = strip_code_fences("  import os\nx = 1")
check("无围栏首行缩进兜底", parses(_r2), repr(_r2))

print("\n== 第1轮 bug：顿号（U+3001）==")
_r = fix_fullwidth_punct("a = [1、2]")
check("顿号→逗号", "、" not in _r and parses(_r), repr(_r))

print("\n== 第2轮 bug：箭头（U+2192，常夹带在注释里）==")
_r = fix_fullwidth_punct("x = 1  # relu → kaiming 联动\ny = 2、3")
check("箭头被 ASCII 化", "→" not in _r, repr(_r))
check("箭头行可解析", parses(_r), repr(_r))

print("\n== 第3轮 bug：数学符号（÷ × ≥ ≤）==")
for bad, desc in [("÷", "除号"), ("×", "乘号"), ("≥", "大于等于"), ("≤", "小于等于")]:
    _r = fix_fullwidth_punct(f"a = 6 {bad} 2\n")
    check(f"{desc}({bad})被映射", bad not in _r, repr(_r))

print("\n== 终极兜底：映射表外的生僻非 ASCII（黑名单补不全的根治）==")
# 映射表里没有 ∑，代码区遇到应清成空格 → 至少变成普通 SyntaxError 而非 invalid character
_r = fix_fullwidth_punct("a = 1、2  # 求和 ∑ 符号\n")
check("生僻符号被清除", "∑" not in _r, repr(_r))
check("映射表确实不含它", "∑" not in FULLWIDTH_MAP)

print("\n== 关键边界：字符串字面量内的中文必须保留 ==")
_r = fix_fullwidth_punct('print("完成。")\nx = 1、2')
check("字符串内句号保留", '"完成。"' in _r, repr(_r))
check("代码区顿号已修", "、" not in _r.split("\n")[1], repr(_r))
check("整体可解析", parses(_r), repr(_r))

print("\n== 关键边界：能解析的代码一字不动（不误伤）==")
_ok = 'df = pd.read_excel("a.xlsx")  # 读取数据，中文注释里的逗号不该被动\nprint("完成。")'
check("可解析代码原样返回", fix_fullwidth_punct(_ok) == _ok)

print("\n== 向后兼容：train_codegen 下划线别名仍可用 ==")
from v3.ann_agents.agents.train_codegen import (
    _strip_code_fences, _fix_fullwidth_punct, _fix_line_fullwidth, _FULLWIDTH_MAP,
)
check("_strip_code_fences 是同一函数", _strip_code_fences is strip_code_fences)
check("_fix_fullwidth_punct 是同一函数", _fix_fullwidth_punct is fix_fullwidth_punct)
check("_FULLWIDTH_MAP 是同一对象", _FULLWIDTH_MAP is FULLWIDTH_MAP)
check("_fix_line_fullwidth 可调用", _fix_line_fullwidth("x = 1、2") == "x = 1,2")

print("\n" + "=" * 40)
print(f"结果: {_passed} PASS / {_failed} FAIL")
