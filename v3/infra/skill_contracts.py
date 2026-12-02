"""Skill 的双语结构契约。生产按 APP_LANG，消费兼容两种语言的历史产物。

只识别登记过的章节和结构化注释，不翻译正文、列名或历史文件。
提示词用 [[contract:section_id]] 引用标题，避免与 str.format 冲突。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .i18n import get_lang

# 固定的协议词表，同时供生成端、消费者和基座资源维护者使用。
SECTIONS = {
    "description": ("描述", "Description"),
    "examples": ("参考案例", "Examples"),
    "constraints": ("约束条件", "Constraints"),
    "output": ("输出要求", "Output"),
    "when_to_use": ("何时使用", "When to use"),
    "important_notes": ("重要说明", "Important notes"),
    "column_selection": ("列选择策略", "Column selection strategy"),
    "context": ("上下文感知", "Context awareness"),
    "design": ("设计哲学", "Design philosophy"),
    "unverified": ("未验证的工具", "Unverified tools"),
    "parameters": ("参数", "Parameters"),
    "tunable_parameters": ("可调参数", "Tunable parameters"),
    "failure_modes": ("常见失败模式", "Common failure modes"),
    "metrics": ("怎么读指标", "How to interpret metrics"),
    "feature_engineering": ("特征工程方向", "Feature engineering directions"),
    "diagnostics": ("诊断决策树", "Diagnostic decision tree"),
    "coordination": ("关键联动规则", "Key coordination rules"),
    "business_shapes": ("业务逻辑的四种形状", "Four business logic patterns"),
    "output_contract": ("输出契约", "Output contract"),
    "plan": ("1. 规划", "1. Planning"),
    "execute": ("2. 执行", "2. Execution"),
    "read_back": ("3. 读回验证", "3. Read-back verification"),
    "review": ("4. 评审", "4. Review"),
    "deliver": ("5. 交付", "5. Delivery"),
    "batch_extraction": ("批量提取", "Batch extraction"),
    "choose_tool": ("挑工具", "Choose a tool"),
    "which_tool": ("用哪个工具", "Which tool to use"),
    "example_arguments": ("照着示例填参数", "Fill arguments from examples"),
    "user_denied": ("被用户拒绝", "User denied the request"),
    "read_failure": ("读不出来时", "When reading fails"),
    "call_failure": ("调用失败", "Call failure"),
}
MARKERS = {"columns": ("选定列", "Selected columns"),
           "plan": ("选定方案", "Selected plan")}
_ALIASES = {name.casefold(): key for key, names in SECTIONS.items() for name in names}
_ALIASES.update({"reference examples": "examples", "output requirements": "output",
                 "未验证": "unverified"})
_SUFFIX = re.compile(r"\s*[（(][^）)]*[）)]\s*$")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
MARKER_RE = re.compile(r"#\s*(选定列|选定方案|Selected columns|Selected plan)\s*[:：]\s*(.+)", re.I)
_TOKEN = re.compile(r"\[\[contract:([a-z_]+)\]\]")


def _label(names: tuple[str, str], lang: str | None = None) -> str:
    return dict(zip(("zh", "en"), names))[lang or get_lang()]


def heading(section: str, lang: str | None = None, level: int = 2) -> str:
    return "#" * level + " " + _label(SECTIONS[section], lang)


def marker(kind: str, lang: str | None = None) -> str:
    return "# " + _label(MARKERS[kind], lang) + ":"


def section_id(title: str) -> str:
    """未知章节保持原文；不能把两个未知标题当作同一节。"""
    bare = _SUFFIX.sub("", title).strip()
    return _ALIASES.get(bare.casefold(), bare)


@dataclass(frozen=True)
class Section:
    level: int
    title: str
    identity: str
    start: int
    end: int


def sections(content: str) -> list[Section]:
    """仅正文 ATX 标题；代码围栏中的示例标题不能满足校验。"""
    out = []
    fence = ""
    offset = 0
    for line in content.splitlines(keepends=True):
        raw = line.rstrip("\r\n")
        f = _FENCE.match(raw)
        if f:
            if not fence:
                fence = f[1]
            elif f[1][0] == fence[0] and len(f[1]) >= len(fence) and not f[2].strip():
                fence = ""
        elif not fence:
            h = _HEADING.match(raw)
            if h:
                out.append(Section(len(h[1]), h[2], section_id(h[2]), offset, offset + len(raw)))
        offset += len(line)
    return out


def missing_sections(content: str, required: tuple[str, ...], *, title: bool = False) -> list[str]:
    parsed = sections(content)
    found = {s.identity for s in parsed if s.level == 2}
    missing = [heading(key) for key in required if key not in found]
    if title and not any(s.level == 1 for s in parsed):
        missing.insert(0, "# ")
    return missing


def section_body(content: str, identity: str) -> str | None:
    parsed = sections(content)
    for i, item in enumerate(parsed):
        if item.identity == identity and 2 <= item.level <= 4:
            end = next((s.start for s in parsed[i + 1:] if s.level <= item.level), len(content))
            return content[item.end:end]
    return None


def is_metadata_key(key: str) -> bool:
    # 保留历史中文键的包含匹配；英文用完整键，避免误伤 strategy_column 等列角色。
    key = key.strip().casefold()
    return any(k in key for k in ("策略", "图表类型", "方案", "barmode")) or key in {
        "strategy", "chart type", "chart_type", "barmode", "plan"}


def expand_contracts(prompt: str) -> str:
    def expand(match):
        key = match[1]
        return marker(key[7:]) if key.startswith("marker_") else heading(key)
    return _TOKEN.sub(expand, prompt)


def localize_headings(content: str) -> str:
    """新产物写入前归一已知标题；保留正文、代码、括号说明和未知标题。"""
    for item in reversed(sections(content)):
        if item.identity in SECTIONS:
            suffix = _SUFFIX.search(item.title)
            replacement = heading(item.identity, level=item.level)
            if suffix:
                replacement += suffix[0]
            # 已经是目标语言时不改排版（中文历史行为保持）。
            if section_id(item.title) == item.identity and item.title.startswith(
                    _label(SECTIONS[item.identity])):
                continue
            content = content[:item.start] + replacement + content[item.end:]
    return content
