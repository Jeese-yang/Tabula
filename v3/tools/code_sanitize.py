"""从 LLM 输出提取干净可执行 Python 代码 —— 确定性工具，不调 LLM。

**这套实现是踩了五轮真机 bug 才稳定下来的，务必单一事实源，不要复制**：
1. 顿号（、）→ 2. 箭头（→ ⇒ ↔）→ 3. 除号（÷ × ≥ ≤）→ 4. markdown 缩进代码块 →
5. "先中文说明再代码块"致说明文字被当代码（line 1 invalid syntax）

前四轮都在补黑名单，第五轮才明白**黑名单永远补不全**，于是改成
"映射表 + 代码区非 ASCII 一律清空格"的兜底策略（见 _map）。

原属 ann_agents/agents/train_codegen.py（ANN 训练侧）；脚本生成子系统同样需要，
故提升到 tools/ 共用（同 infra/streaming.py 抽 stream_think 的先例）。
train_codegen 保留下划线别名向后兼容。

**不适用于 markdown/skill 文件**：ann_agents/agents/skill_rewrite.py 另有一份
_sanitize_code_blocks，只做数学符号黑名单、不清非 ASCII —— 因为它处理的是 .md
（代码块外有大量正常中文），无状态机会误伤中文注释。那是刻意的分工，别合并。
"""
from __future__ import annotations

import ast
import re
import textwrap

from loguru import logger


# 全角标点 / 常见 Unicode 符号 → ASCII 映射（仅结构性符号，不含正常中文文本字符）。
# 箭头类（→ ⇒ ↔ 等）常被 LLM 夹带进注释（"relu → kaiming"）导致 SyntaxError:
# invalid character，统一 ASCII 化为 ->。
FULLWIDTH_MAP = {
    "，": ",", "。": ".", "；": ";", "：": ":", "、": ",",
    "（": "(", "）": ")", "［": "[", "］": "]", "｛": "{", "｝": "}",
    "「": '"', "」": '"', "『": '"', "』": '"', "《": "<", "》": ">",
    "“": '"', "”": '"', "‘": "'", "’": "'",
    "＝": "=", "＋": "+", "－": "-", "＊": "*", "／": "/", "＼": "\\",
    "％": "%", "！": "!", "？": "?", "＃": "#", "＠": "@", "＆": "&",
    "｜": "|", "＜": "<", "＞": ">", "～": "~", "｀": "`",
    "→": "->", "⇒": "=>", "←": "<-", "↔": "<->", "⇐": "<=",
    "—": "-", "–": "-", "…": "...", "·": ".",
    # 数学符号：LLM 爱写"数学正确"的符号但 Python 不认（÷×≥≤≠等）
    "÷": "/", "×": "*", "≥": ">=", "≤": "<=", "≠": "!=", "≈": "==",
    "√": "", "²": "**2", "³": "**3", "∗": "*", "−": "-", "＾": "**",
}


def fix_line_fullwidth(line: str) -> str:
    """替换单行中"字符串字面量之外"的全角标点为 ASCII。

    用简单状态机跟踪是否在引号内：引号内(字符串字面量)不动，引号外全部替换。
    注释(#)之后的全角标点一律替换（注释里的全角标点不影响运行但会因位于代码区触发
    解析器读取，统一 ASCII 化最安全）。
    """
    def _map(ch: str) -> str:
        """映射表优先；映射不到的非 ASCII 字符（代码区/注释区）一律替换空格。
        这是釜底抽薪的终极兜底——不再靠黑名单穷举 LLM 可能夹带的每个符号
        （÷×≥≤… 层出不穷），凡代码区出现的非 ASCII 都清掉，保证能过 Python 解析。
        字符串字面量内的中文由下方 in_str 分支保护，不走这里。"""
        if ch in FULLWIDTH_MAP:
            return FULLWIDTH_MAP[ch]
        return ch if ord(ch) < 128 else " "

    result = []
    in_str = False
    quote = ""
    in_comment = False
    for ch in line:
        if in_comment:
            result.append(_map(ch))
            continue
        if in_str:
            if ch == quote:
                in_str = False
            result.append(ch)  # 字符串内原样保留（含中文标点）
            continue
        # 引号外
        if ch in ("'", '"'):
            in_str = True
            quote = ch
            result.append(ch)
        elif ch == "#":
            in_comment = True
            result.append(_map(ch))
        else:
            result.append(_map(ch))
    return "".join(result)


def fix_fullwidth_punct(code: str) -> str:
    """兜底修正 LLM 夹带的全角标点（U+3002 等），避免 SyntaxError: invalid character。

    仅当代码用 AST 解析失败时才逐行清洗，且只替换 Python 注释(# 之后)与代码区的全角标点，
    保留字符串字面量内部的中文标点（如 print("完成。") 里的句号）。解析成功则原样返回，
    不动任何字符 —— 绝大多数情况下 prompt 已约束模型输出 ASCII，此函数不生效。
    """
    try:
        ast.parse(code)
        return code  # 能解析就不动，避免误伤字符串里的合法中文标点
    except SyntaxError:
        pass

    fixed = "\n".join(fix_line_fullwidth(line) for line in code.split("\n"))
    # 修完再验一次；若仍不能解析（说明是别的语法错，非标点），返回修正版让下游报真错
    try:
        ast.parse(fixed)
        logger.warning("code_sanitize: 检测到并修正了生成代码中的全角标点")
    except SyntaxError:
        pass
    return fixed


def _clean_block(s: str) -> str:
    """去掉块的公共前导缩进（markdown 缩进代码块）再去首尾空行。

    注意顺序：必须先 dedent 再 strip——strip 会先削掉第一行的前导空格，
    破坏 dedent 判断公共缩进的依据（导致后续行仍带缩进 → unexpected indent）。
    """
    s = s.strip("\n")            # 只去首尾空行，保留行首缩进
    s = textwrap.dedent(s)       # 去公共前导缩进；正常代码无公共缩进=no-op
    return s.strip()


def strip_code_fences(code: str) -> str:
    """从 LLM 输出提取纯 Python 代码。

    关键：LLM 重生成（尤其带 check_errors 反馈）时常先写一段中文说明再给代码块，
    此时代码块不在开头，只剥首尾围栏会把"说明文字+代码"整体当代码 → line 1
    invalid syntax（实测 575/346 字符残缺代码的根因）。故优先用正则提取所有
    ```python ...``` 代码块并拼接（取 fenced 内容），没有 fence 才回退剥首尾围栏。
    """
    # 优先提取 ```python ... ``` 或 ``` ... ``` 代码块内容（可能多段，全部拼接）。
    # 注意：不在此处对整串做 code.strip()——那会削掉无 fence 情况下首行的前导缩进，
    # 破坏下方 dedent 的公共缩进判断（导致 unexpected indent）。清洗全交给 _clean_block。
    blocks = re.findall(r"```(?:python)?\s*\n(.*?)```", code, flags=re.DOTALL)
    if blocks:
        code = "\n\n".join(_clean_block(b) for b in blocks)
    else:
        # 无围栏：剥首尾围栏标记后整体清洗（用 lstrip 只探测标记，不动缩进）
        s = code.strip("\n")
        stripped = s.lstrip()
        if stripped.startswith("```python"):
            s = stripped[len("```python"):]
        elif stripped.startswith("```"):
            s = stripped[3:]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
        code = _clean_block(s)
    # 首行绝不该缩进（Python 顶层）；dedent 后若首行仍有前导空白，lstrip 首行兜底
    if code[:1].isspace():
        lines = code.split("\n")
        lines[0] = lines[0].lstrip()
        code = "\n".join(lines)
    return fix_fullwidth_punct(code)
