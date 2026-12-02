"""通用子智能体 system prompt（任务书 3.1；10-16 改为"选定目录"模式）。"""
from __future__ import annotations

from pathlib import Path
import re

from loguru import logger
from v3.infra.i18n import DEFAULT_LANG, get_lang

PROMPT_DIR = Path(__file__).with_suffix("")
_MARKER = re.compile(r"<!-- prompt:([a-z_]+) -->\n")


def load_prompt(node: str, part: str = "system") -> str:
    """按语言读取提示词；资源缺失时告警并退回中文。"""
    path = PROMPT_DIR / get_lang() / f"{node}.md"

    def read(source: Path) -> str:
        content = source.read_text(encoding="utf-8")
        markers = list(_MARKER.finditer(content))
        for i, marker in enumerate(markers):
            if marker.group(1) == part:
                end = markers[i + 1].start() if i + 1 < len(markers) else len(content)
                return content[marker.end():end]
        raise KeyError(f"{node}.{part}")

    try:
        return read(path)
    except (OSError, UnicodeError, KeyError) as exc:
        logger.warning(f"i18n: 读取提示词 {path} ({part}) 失败，退回 zh: {exc}")
        return read(PROMPT_DIR / DEFAULT_LANG / f"{node}.md")



GENERAL_PROMPT = load_prompt('assistant', 'system')

SHELL_NOTE = {
    "local": load_prompt('assistant', 'shell_local'),
    "off": load_prompt('assistant', 'shell_off'),
}

GATE_NOTE = load_prompt('assistant', 'gate')

REVIEWER_PROMPT = load_prompt('assistant', 'reviewer')


MEMORY_NOTE = load_prompt('assistant', 'memory')


# 没配 Tavily key 时加进 system prompt（10-20 真机：只靠工具返回那句话管不住 ——
# 用户说"搜一下今天的新闻"，模型拿到"没开通"后自己开浏览器去爬新闻站，跑了 3 条命令、要了 3 次确认）
SEARCH_OFF_NOTE = load_prompt('assistant', 'search_off')


def build_prompt(*, shell: str, root: str, mcp_index: str, gate_note: str = GATE_NOTE,
                 memory: str | None = None, search_on: bool = True) -> str:
    """memory=None：记忆关闭（没有 remember 工具）；字符串（可以为空）：记忆开着，非空时附在末尾。
    search_on=False：没配 Tavily key，加 SEARCH_OFF_NOTE。"""
    p = GENERAL_PROMPT.format(root=root, shell_note=SHELL_NOTE.get(shell, SHELL_NOTE["off"]),
                              mcp_index=mcp_index, gate_note=gate_note)
    if not search_on:
        from .web_search import TAVILY_SITE
        p += SEARCH_OFF_NOTE.format(site=TAVILY_SITE)
    if memory is None:
        return p
    p += MEMORY_NOTE
    return p + ("\n\n" + memory if memory else "")
