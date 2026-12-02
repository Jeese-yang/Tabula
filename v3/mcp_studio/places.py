"""启动参数里的路径占位符。注册表只存占位符，启动 MCP 时才展开成这台机器的真实目录。

★ 10-15 用户：整个智能体打包成安装包给客户用，注册表里写死开发机路径（D:/agent_project/...）
  到了客户机要么不存在、要么范围太窄（filesystem 只能碰 output/mcp_fs，桌面写不了）。

  ${DESKTOP} ${DOCUMENTS} ${DOWNLOADS} ${HOME}   单个目录（Windows 按"已知文件夹"取，桌面被挪到 D 盘也对）
  ${USER_DIRS}                                    展开成多个参数：桌面、文档、下载 + .env 的 MCP_FS_DIRS
不存在的目录直接丢掉（filesystem server 遇到不存在的允许目录会起不来）。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_TOKEN = re.compile(r"\$\{([A-Z_]+)\}")
_SINGLE = ("DESKTOP", "DOCUMENTS", "DOWNLOADS", "HOME")
TOKENS = (*_SINGLE, "USER_DIRS")

# Windows 已知文件夹 GUID
_KNOWN = {"DESKTOP": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
          "DOCUMENTS": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
          "DOWNLOADS": "{374DE290-123F-4565-9164-39C4925E467B}"}
_FALLBACK = {"DESKTOP": "Desktop", "DOCUMENTS": "Documents", "DOWNLOADS": "Downloads"}


def _known_folder(guid: str) -> str:
    import ctypes
    from ctypes import wintypes
    import uuid as _uuid

    class GUID(ctypes.Structure):
        _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD),
                    ("d4", ctypes.c_ubyte * 8)]

    u = _uuid.UUID(guid)
    g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    p = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) != 0:
        return ""
    try:
        return p.value or ""
    finally:
        ctypes.windll.ole32.CoTaskMemFree(p)


def folder(name: str) -> str:
    """单个占位符 → 真实目录（正斜杠）。取不到返回空串。"""
    if name == "HOME":
        return Path.home().as_posix()
    raw = ""
    if sys.platform == "win32" and name in _KNOWN:
        try:
            raw = _known_folder(_KNOWN[name])
        except Exception:  # noqa: BLE001
            raw = ""
    if not raw and name in _FALLBACK:
        raw = str(Path.home() / _FALLBACK[name])
    return Path(raw).as_posix() if raw else ""


def extra_dirs() -> list[str]:
    """MCP_FS_DIRS：用户在设置页追加的目录，分号或换行分隔。"""
    raw = os.getenv("MCP_FS_DIRS") or ""
    return [s.strip().strip('"') for s in re.split(r"[;\n]", raw) if s.strip().strip('"')]


def user_dirs() -> list[str]:
    out: list[str] = []
    for d in [folder(n) for n in ("DESKTOP", "DOCUMENTS", "DOWNLOADS")] + extra_dirs():
        if not d or not Path(d).is_dir():
            continue
        p = Path(d).resolve().as_posix()
        if p.lower() not in (x.lower() for x in out):
            out.append(p)
    # 一个都没有时 filesystem server 起不来；退到用户主目录
    return out or [Path.home().resolve().as_posix()]


def has_tokens(args: list) -> bool:
    return any(_TOKEN.search(str(a)) for a in args or [])


def expand_args(args: list) -> list[str]:
    """${USER_DIRS} 单独占一个参数时展开成多个；其余占位符原地替换。未知占位符原样保留（验证时会报错）。"""
    out: list[str] = []
    for a in args or []:
        s = str(a)
        if s.strip() == "${USER_DIRS}":
            out.extend(user_dirs())
            continue
        out.append(_TOKEN.sub(lambda m: folder(m.group(1)) if m.group(1) in _SINGLE else m.group(0), s))
    return out


def expanded_dirs(args: list) -> list[str]:
    """展开后真实存在的目录参数 —— 给 prompt / skill 说"这次能碰哪些目录"。"""
    if not has_tokens(args):
        return []
    return [a for a in expand_args(args) if (":" in a or a.startswith("/")) and Path(a).is_dir()]
