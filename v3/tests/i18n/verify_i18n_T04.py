"""Offline checks for the three T04 general skill translations.

Run: PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.i18n.verify_i18n_T04
Only reads the six skill files; no service imports, API calls, or runtime writes.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from v3.tests.i18n.verify_i18n_T12 import expected_headings, actual_headings, english_title


SKILLS = Path(__file__).resolve().parents[2] / "skills"
SOURCE_HASHES = {
    "document-reading": "33e74850d2f1391f87b5b0c1eb69aeeda22cf14dad2daaa3f2c5ebeae5eca584",
    "general-task": "ef8447293bd6cfac3c49fd0f1abbcd6cb72af8d545ebe0852dca5a67e98dc070",
    "mcp-usage": "834295e1d4cd1c733e365b496e8573b75a22e3c1f6eeb3d6cd578a383d2ddab4",
}
CJK = re.compile(
    "[\u2e80-\u2fdf\u3040-\u30ff\u3100-\u312f\u3130-\u318f"
    "\u31a0-\u31bf\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    "\u1100-\u11ff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff"
    "\uff66-\uff9f\U0001b000-\U0001b16f\U00020000-\U000323af]"
)
HEADING = re.compile(r"^#{1,6} ")
SELECTION = re.compile(r"^# 选定(?:列|方案):")
INLINE_TRANSLATIONS = {
    'sheet="名字"': 'sheet="SheetName"',
    'task(subagent_type="reviewer", description="用户原话：…\\n交付文件：/…\\n外部产物：…")':
        'task(subagent_type="reviewer", description="User\'s original request: …\\nDeliverable files: /…\\nExternal artifacts: …")',
    'submit_deliverable(files=[工作目录里的交付文件，如 /报告/汇总.md], summary=…)':
        'submit_deliverable(files=[deliverable files in the working directory, e.g. /reports/summary.md], summary=…)',
}


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse the flat string frontmatter used by these skills, rejecting duplicates."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("Missing frontmatter opening delimiter")
    end = lines.index("---", 1)
    values = {}
    for line in lines[1:end]:
        match = re.fullmatch(r"([A-Za-z_][\w-]*):\s+(.+)", line)
        if match is None:
            raise ValueError(f"Invalid frontmatter entry: {line!r}")
        key, raw = match.groups()
        if key in values:
            raise ValueError(f"Duplicate frontmatter key: {key}")
        value = json.loads(raw) if raw.startswith('"') else raw
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Empty or non-string frontmatter value: {key}")
        values[key] = value
    return values, "\n".join(lines[end + 1:])


def structure(body: str, translate_headings: bool = False) -> list[str]:
    """Keep heading/list/table markers in order to catch omitted or moved items."""
    result = []
    for line in body.splitlines():
        if HEADING.match(line):
            result.append(line.split(' ', 1)[0] + ' ' + english_title(line.split(' ', 1)[1]) if translate_headings else line)
        elif match := re.match(r"^(\s*(?:- |\d+\. ))", line):
            result.append(match.group())
        elif line.startswith("|"):
            result.append("|" * line.count("|"))
    return result


def main() -> int:
    passed = failed = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal passed, failed
        passed += bool(ok)
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if not ok else ""))

    for name, expected_hash in SOURCE_HASHES.items():
        zh_path = SKILLS / "general" / name / "SKILL.md"
        en_path = SKILLS / "en/general" / name / "SKILL.md"
        check(f"{name}: both files exist", zh_path.is_file() and en_path.is_file())
        if not zh_path.is_file() or not en_path.is_file():
            continue
        zh_bytes = zh_path.read_bytes()
        zh = zh_bytes.decode("utf-8")
        en = en_path.read_text(encoding="utf-8")
        check(f"{name}: Chinese source hash unchanged",
              hashlib.sha256(zh_bytes).hexdigest() == expected_hash)
        try:
            zh_meta, zh_body = frontmatter(zh)
            en_meta, en_body = frontmatter(en)
        except (ValueError, IndexError) as error:
            check(f"{name}: valid frontmatter", False, str(error))
            continue
        check(f"{name}: frontmatter key sets match", zh_meta.keys() == en_meta.keys())
        check(f"{name}: skill identifier unchanged", zh_meta.get("name") == en_meta.get("name") == name)
        description = en_meta.get("description", "")
        check(f"{name}: English description translated",
              bool(description) and description != zh_meta.get("description") and not CJK.search(description))
        check(f"{name}: all headings translated in order", expected_headings(zh_body) == actual_headings(en_body))
        check(f"{name}: selection contract lines unchanged",
              [line for line in zh_body.splitlines() if SELECTION.match(line)] ==
              [line for line in en_body.splitlines() if SELECTION.match(line)])
        residual = [f"{i}: {line}" for i, line in enumerate(en.splitlines(), 1)
                    if not HEADING.match(line) and not SELECTION.match(line) and CJK.search(line)]
        check(f"{name}: no CJK outside preserved contracts", not residual, repr(residual))
        zh_inline = re.findall(r"`([^`\n]+)`", zh_body)
        en_inline = re.findall(r"`([^`\n]+)`", en_body)
        check(f"{name}: tool names, parameters, commands and real paths unchanged",
              [INLINE_TRANSLATIONS.get(code, code) for code in zh_inline] == en_inline)
        check(f"{name}: heading/list/table structure unchanged", structure(zh_body, translate_headings=True) == structure(en_body))

    print(f"T04: {passed} passed / {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
