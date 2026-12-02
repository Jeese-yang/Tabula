"""开发日志（类似 Steam 的更新公告）：一个版本一个 .md，后端只读，按版本号倒序给前端。

文件约定（目录见 _paths.get_changelog_dir）：
- 文件名 = 版本号：v0.2.0.md / 0.2.0.md / v1.0.0-beta.md。认不出版本号的文件跳过并告警。
- 第一行 `# 标题` 可选，没有就用 "v{版本号}" 当标题。
- 正文最后一个非空行写日期 YYYY-MM-DD（也认 2026/10/26、2026.10.26），解析后从正文里去掉；
  没写日期 → date 为 null，不报错。
- 正文是 markdown，前端直接用现有的 Markdown 渲染。
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from loguru import logger

from .._paths import get_changelog_dir

_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.]+))?$", re.I)
_DATE_RE = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s*$")
_MAX_BYTES = 1024 * 1024        # 单篇上限：公告不会这么大，超了多半是放错了文件


def parse_version(stem: str) -> tuple | None:
    """'v1.2.10' → 排序键；认不出 → None。

    正式版排在同号预发布版之后（1.0.0 > 1.0.0-beta），数字段按数值比（1.10 > 1.9）。"""
    m = _VERSION_RE.match(stem.strip())
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums = nums + (0,) * (4 - len(nums)) if len(nums) < 4 else nums   # 1.2 与 1.2.0 同序
    pre = m.group(2)
    return (nums, 1, "") if not pre else (nums, 0, pre.lower())


def parse_entry(path: Path) -> dict | None:
    key = parse_version(path.stem)
    if key is None:
        logger.warning(f"开发日志：文件名不是版本号，跳过 {path.name}")
        return None
    if path.stat().st_size > _MAX_BYTES:
        logger.warning(f"开发日志：{path.name} 超过 1MB，跳过")
        return None
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    lines = text.strip().split("\n")

    title = ""
    if lines and lines[0].startswith("# "):
        title = lines.pop(0)[2:].strip()

    date = None
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and (m := _DATE_RE.match(lines[-1])):
        y, mo, d = (int(x) for x in m.groups())
        date = f"{y:04d}-{mo:02d}-{d:02d}"
        lines.pop()

    version = path.stem[1:] if path.stem[:1] in "vV" else path.stem
    return {"version": version, "title": title or f"v{version}", "date": date,
            "content": "\n".join(lines).strip(), "_key": key}


def list_entries(root: Path | None = None) -> list[dict]:
    """全部条目，版本号倒序（最新在前）。坏文件跳过，不拖垮整页。"""
    root = root or get_changelog_dir()
    if not root.is_dir():
        return []
    out = []
    for p in root.glob("*.md"):
        try:
            e = parse_entry(p)
        except (OSError, UnicodeDecodeError) as ex:
            logger.warning(f"开发日志读取失败，跳过 {p.name}: {ex}")
            continue
        if e:
            out.append(e)
    out.sort(key=lambda e: e["_key"], reverse=True)
    for e in out:
        e.pop("_key")
    return out


changelog_router = APIRouter(tags=["changelog"])


@changelog_router.get("/changelog")
def get_changelog():
    """全部版本（含正文），最新在前。latest = 最新版本号，没有日志时为 null。"""
    items = list_entries()
    return {"latest": items[0]["version"] if items else None, "items": items}


@changelog_router.get("/changelog/{version}")
def get_changelog_one(version: str):
    """单个版本。version 带不带 v 都行。"""
    want = parse_version(version)
    if want is None:
        return JSONResponse(status_code=400, content={"error": "版本号格式不对（如 0.2.0 或 v0.2.0）"})
    for e in list_entries():
        if parse_version(e["version"]) == want:
            return e
    return JSONResponse(status_code=404, content={"error": f"没有 {version} 的开发日志"})
