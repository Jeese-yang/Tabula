"""工具风险分级 —— 纯规则，不交给 LLM。方案 4.2。

级别：
  write       destructiveHint=true / readOnlyHint=false / 名字命中写类动词 → 不试调，运行时每次确认
  read        readOnlyHint=true                                         → 试调，运行时直接调
  read_guess  无 annotations，名字命中读类动词                          → 试调，运行时直接调
  unknown     以上都不是                                                → 不试调，运行时每次确认

写类判据优先：名字里读写动词都有（read_and_delete）→ write。
"""
from __future__ import annotations

import re
from typing import Any

TRIABLE = ("read", "read_guess")
NEEDS_APPROVAL = ("write", "unknown")

_WRITE_VERBS = {
    "create", "update", "delete", "remove", "rm", "write", "edit", "put", "post", "patch",
    "push", "pull", "merge", "move", "mv", "rename", "copy", "send", "exec", "execute", "run",
    "commit", "add", "reset", "checkout", "revert", "rebase", "drop", "insert", "upsert",
    "set", "save", "upload", "publish", "deploy", "install", "kill", "stop", "start",
    "restart", "close", "open", "approve", "reject", "assign", "fork", "clone", "apply",
    "modify", "replace", "truncate", "clear", "purge", "archive", "lock", "unlock",
    "enable", "disable", "grant", "revoke", "invite", "comment", "reply", "mark", "tag",
}
_READ_VERBS = {
    "get", "list", "read", "search", "query", "find", "describe", "show", "status", "log",
    "diff", "fetch", "lookup", "view", "info", "inspect", "count", "check", "browse",
    "tree", "ls", "cat", "head", "stat", "whoami", "ping", "version", "explain", "preview",
}


# 人工核过的少数已知工具，优先于 annotations 和动词规则（10-19 Playwright：它给所有非读工具都标
# destructiveHint=true，连 browser_navigate 也是 → 打开个网页也要用户确认）。
# 只放"不改本机文件、不往网站提交任何东西"的；点击、填表、按键、上传、跑页面脚本都不放。
# 键是不带 server 前缀的工具名。
KNOWN_READ = {
    "browser_navigate", "browser_navigate_back", "browser_tabs", "browser_snapshot",
    "browser_take_screenshot", "browser_wait_for", "browser_resize", "browser_close",
    "browser_console_messages", "browser_network_requests", "browser_network_request", "browser_find",
}


def _tokens(name: str) -> list[str]:
    # camelCase 拆开再按非字母数字切：getFileInfo / get_file_info / get-file-info 一样
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or ""))
    s = s.lower()
    # "pull request" 是名词，不是 git pull（否则 GitHub 的 list_pull_requests 全被当写类）
    s = re.sub(r"pull[^a-z0-9]*requests?", "pullrequest", s)
    return [t for t in re.split(r"[^a-z0-9]+", s) if t]


def _ann(annotations: Any) -> dict:
    if annotations is None:
        return {}
    if isinstance(annotations, dict):
        return annotations
    dump = getattr(annotations, "model_dump", None)
    return dump(exclude_none=True) if callable(dump) else {}


def classify(tool_name: str, annotations: Any = None) -> str:
    ann = _ann(annotations)
    toks = set(_tokens(tool_name))
    if tool_name in KNOWN_READ:
        return "read"
    if ann.get("destructiveHint") is True or ann.get("readOnlyHint") is False:
        return "write"
    if toks & _WRITE_VERBS:
        return "write"
    if ann.get("readOnlyHint") is True:
        return "read"
    if toks & _READ_VERBS:
        return "read_guess"
    return "unknown"
