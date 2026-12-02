"""通用子智能体的 .env 配置。每次调用现读（.env 可能在 import 之后才加载）。"""
from __future__ import annotations

import os
from pathlib import Path

# 10-16：沙箱去掉，命令只在本机选定目录里跑。local = 允许执行命令（每次确认）；off = 不允许
SHELL_CHOICES = ("local", "off")


def _int(key: str, default: int) -> int:
    raw = (os.getenv(key) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def shell_backend() -> str:
    # 老 .env 里的 daytona 按 local 处理（客户机升级不用改配置）
    v = (os.getenv("GENERAL_SHELL_BACKEND") or "local").strip().lower()
    return v if v in SHELL_CHOICES else "local"


# ---- 防死循环（10-17 真机：拒绝后换条命令再要确认，用户被问个不停）。.env 不设就用默认值 ----

def max_approvals() -> int:
    """一次任务最多弹几次确认卡片；到了以后需要确认的操作一律不执行、不再问。"""
    return _int("GENERAL_MAX_APPROVALS", 20)


def max_repeat() -> int:
    """同一调用（工具 + 参数完全一样）中间没有改动时最多做几次。"""
    return _int("GENERAL_MAX_REPEAT", 3)


# 预算用尽后模型还在调工具：再给这么多轮让它交付，之后强制结束（不开放配置）
OVERRUN_GRACE = 3


def max_tool_calls() -> int:
    return _int("GENERAL_MAX_TOOL_CALLS", 60)


def max_seconds() -> int:
    return _int("GENERAL_MAX_SECONDS", 900)


def review_timeout() -> int:
    return _int("GENERAL_REVIEW_TIMEOUT", 180)


def exec_timeout() -> int:
    """单条 shell 命令的默认超时（秒）。"""
    return _int("GENERAL_EXEC_TIMEOUT", 120)


def task_dir(thread_id: str) -> Path:
    """output/<tid>/general，与 main.py 一样相对当前工作目录。"""
    return Path("output") / thread_id / "general"


def workspace_dir(thread_id: str) -> Path:
    """用户没选目录时的默认工作目录（前端还没接"选择文件夹"时也能用）。"""
    return task_dir(thread_id) / "workspace"
