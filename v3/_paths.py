"""运行时路径解析 —— 统一处理"开发态"与"PyInstaller 冻结态"的目录差异。

背景：skill_loader / skill_gen_agent 原本都用 `Path(__file__).parent.parent / "skills"`
定位 skills 目录。这在开发态没问题，但 PyInstaller 冻结后：
- 代码被打进 _internal/，__file__ 指向 _internal/v3/... —— 解析出的 skills 路径不存在。
- skills 目录既要读（内置 .md）又要写（生成变体 + _registry.json），不能放在只读的 _internal/。

所以冻结态把 skills 锚定到 exe 同级目录（与用户手放的 .env 并列、可读写）。
exe_builder 会把内置 .md 复制到 exe 同级的 skills/。

`.env` 的 `SKILLS_DIR` 可覆盖上述默认（后期管理 UI / 换盘要用）。留空走默认。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 冻结产物里。"""
    return getattr(sys, "frozen", False)


def get_skills_dir() -> Path:
    """skills 目录。每次调用读环境变量（换路径要重启进程，不必热切换）。

    优先级：
      1. SKILLS_DIR（绝对路径，或相对当前工作目录）
      2. 冻结态 = exe 同级 skills/
      3. 开发态 = v3/skills/
    """
    raw = (os.getenv("SKILLS_DIR") or "").strip()
    if raw:
        p = Path(raw)
        if not p.is_absolute():
            p = Path.cwd() / p
        return p.resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent / "skills"
    return Path(__file__).resolve().parent / "skills"


def lang_base(root: Path) -> Path:
    """skills 根 → 当前语言的基座目录。

    zh = 根本身（中文基座就在 skills/ 下，与改造前逐字节一致）；en = 根/en。
    根上的运行期文件（_registry.json、_trials.json、_viz_bases.yaml、generated/、previews/）
    两种语言共用，不经过这里。
    调用方传自己模块里的根（测试会把模块级 SKILLS_DIR 换成临时目录），不要在这里再读环境变量。
    """
    from .infra.i18n import DEFAULT_LANG, get_lang
    lang = get_lang()
    return root if lang == DEFAULT_LANG else root / lang


def get_base_dir() -> Path:
    """当前语言的基座目录 = lang_base(get_skills_dir())。读基座 .md / ml/ / general/ / mcp/*/SKILL.md 用这个。"""
    return lang_base(get_skills_dir())


def get_changelog_dir() -> Path:
    """开发日志（更新公告）目录，一个版本一个 .md。只读，规则同 skills：
      1. CHANGELOG_DIR
      2. 冻结态 = exe 同级 changelog/（build_exe 复制过去）
      3. 开发态 = v3/changelog/
    """
    raw = (os.getenv("CHANGELOG_DIR") or "").strip()
    if raw:
        p = Path(raw)
        if not p.is_absolute():
            p = Path.cwd() / p
        return p.resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent / "changelog"
    return Path(__file__).resolve().parent / "changelog"
