"""分析提示词读取，以及报告模板的兼容入口。"""

from pathlib import Path
import re

from loguru import logger

from v3.infra.i18n import DEFAULT_LANG, get_lang
from v3.infra.skill_contracts import expand_contracts


PROMPT_DIR = Path(__file__).with_suffix("")
_MARKER = re.compile(r"<!-- prompt:([a-z_]+) -->\n")


def load_prompt(node: str, part: str = "system") -> str:
    """按语言读取节点模板；缺失文件或段落时告警并退回中文。"""
    lang = get_lang()
    path = PROMPT_DIR / lang / f"{node}.md"

    def read(source: Path) -> str:
        content = source.read_text(encoding="utf-8")
        markers = list(_MARKER.finditer(content))
        for i, marker in enumerate(markers):
            if marker.group(1) == part:
                end = markers[i + 1].start() if i + 1 < len(markers) else len(content)
                return expand_contracts(content[marker.end():end])
        raise KeyError(f"{node}.{part}")

    try:
        return read(path)
    except (OSError, UnicodeError, KeyError) as exc:
        logger.warning(f"analysis i18n: 读取提示词 {path} ({part}) 失败，退回 zh: {exc}")
        return read(PROMPT_DIR / DEFAULT_LANG / f"{node}.md")


REPORT_SYSTEM_PROMPT = load_prompt('generate_report', 'system')

REPORT_PROMPT_TEMPLATE = load_prompt('generate_report', 'user')
