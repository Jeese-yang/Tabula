"""MCP 注册表读写。**唯一写盘口是 apply_mcp_command**（方案 2.4）。

存储（SKILLS_DIR 下）：
  mcp/_mcp_servers.yaml        注册表，list[entry]
  mcp/mcp-<name>/SKILL.md      每个 server 一份

entry 字段见方案 3.1。凭证值只进 .env，entry 里只有键名：
  env_keys: [GITHUB_TOKEN]              stdio 子进程的环境变量
  headers:  {Authorization: MCP_X_AUTHORIZATION}   http header → .env 键
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import os
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from .._paths import get_skills_dir
from ..infra.env_file import update_env
from .models import (
    ACTIVATABLE, check_name, header_env_key, is_placeholder, skill_dir_name,
)
from .skill_check import check_skill

_lock = threading.RLock()


def mcp_dir() -> Path:
    return get_skills_dir() / "mcp"


def registry_path() -> Path:
    return mcp_dir() / "_mcp_servers.yaml"


def skill_path(name: str) -> Path:
    return mcp_dir() / skill_dir_name(name) / "SKILL.md"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_registry() -> list[dict]:
    p = registry_path()
    if not p.is_file():
        return []
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    except yaml.YAMLError as e:
        # 读坏了不能当"空表"：那样下一次写会把所有条目覆盖掉
        raise RuntimeError(_t('mcpstudio.registry.cannot_parse_the_mcp_registry_inspect', p0=p, p1=e)) from e
    return [e for e in data if isinstance(e, dict) and e.get("name")]


def get_entry(name: str) -> dict | None:
    return next((e for e in load_registry() if e["name"] == name), None)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _save(entries: list[dict]) -> None:
    head = ("# MCP server 注册表 —— 由 v3/mcp_studio/registry.apply_mcp_command 维护，不要手改。\n"
            "# 凭证不在这里：env_keys / headers 只是 .env 里的键名。\n")
    _atomic_write(registry_path(), head + yaml.safe_dump(entries, allow_unicode=True, sort_keys=False))


def _ok(action: str, name: str, **kw) -> dict:
    logger.info(f"apply_mcp_command 完成: {action} {name}")
    return {"ok": True, "action": action, "name": name, **kw}


def _fail(action: str, name: str, error: str, reason: str) -> dict:
    logger.warning(f"apply_mcp_command 拒绝: {action} {name} {error} — {reason}")
    return {"ok": False, "action": action, "name": name, "error": error, "reason": reason}


# ---------------------------------------------------------------- 激活闸

def activation_problems(entry: dict) -> list[str]:
    """激活闸（方案 4.3）。后端重查，不信调用方传来的状态。空列表 = 可以激活。"""
    probs: list[str] = []
    if entry.get("status") not in ACTIVATABLE:
        probs.append(_t('mcpstudio.registry.verification_status_is_only_ok_degraded_can_be_activated', p0=entry.get('status')))
    tools = entry.get("tools") or []
    if not any((t.get("trial") or {}).get("ok") is True for t in tools):
        probs.append(_t('mcpstudio.registry.no_recorded_successful_tool_trials'))
    sp = skill_path(entry["name"])
    if not sp.is_file():
        probs.append(_t('mcpstudio.registry.skill_md_is_missing'))
    else:
        errs = check_skill(sp.read_text(encoding="utf-8"), entry["name"], tools)
        if errs:
            probs.append(_t('mcpstudio.registry.skill_md_validation_failed') + "；".join(errs[:3]))
    keys = list(entry.get("env_keys") or []) + list((entry.get("headers") or {}).values())
    missing = [k for k in keys if not os.getenv(k, "").strip()]
    if missing:
        probs.append(_t('mcpstudio.registry.credentials_missing', p0=', '.join(missing)))
    return probs


# ---------------------------------------------------------------- 命令

def apply_mcp_command(cmd: dict[str, Any]) -> dict:
    """action:
      add       {draft}                 新增 / 覆盖配置，status=pending、enabled=false；凭证写 .env
      result    {name, probe, skill_md, status, reason}   验证结果写回
      activate  {name}                  过激活闸才 enabled=true
      deactivate{name}
      delete    {name}                  删条目 + skill 目录（.env 不动）
    """
    action = str(cmd.get("action") or "")
    with _lock:
        if action == "add":
            return _do_add(cmd.get("draft") or {})
        name = str(cmd.get("name") or "")
        if check_name(name):
            return _fail(action, name, "bad_name", check_name(name))
        entries = load_registry()
        idx = next((i for i, e in enumerate(entries) if e["name"] == name), -1)
        if idx < 0:
            return _fail(action, name, "not_found", _t('mcpstudio.registry.mcp_server_not_found'))
        entry = entries[idx]
        if action == "result":
            return _do_result(entries, idx, cmd)
        if action == "activate":
            probs = activation_problems(entry)
            if probs:
                return _fail(action, name, "gate", "；".join(probs))
            entry["enabled"] = True
            entry["auto_disabled_reason"] = ""
            _save(entries)
            return _ok(action, name)
        if action == "deactivate":
            entry["enabled"] = False
            _save(entries)
            return _ok(action, name)
        if action == "delete":
            entries.pop(idx)
            _save(entries)
            shutil.rmtree(skill_path(name).parent, ignore_errors=True)
            keys = list(entry.get("env_keys") or []) + list((entry.get("headers") or {}).values())
            return _ok(action, name, env_keys_left=keys)
        return _fail(action or "unknown", name, "invalid_action", _t('mcpstudio.registry.unknown_command'))


def _do_add(draft: dict) -> dict:
    name = str(draft.get("name") or "")
    if draft.get("error"):
        return _fail("add", name, "bad_draft", draft["error"])
    if check_name(name):
        return _fail("add", name, "bad_name", check_name(name))

    # 凭证：非占位符的值写 .env；占位符不写（验证时会报"凭证未填"）
    env = draft.get("env") or {}
    headers_raw = draft.get("headers_raw") or {}
    header_keys = {h: header_env_key(name, h) for h in headers_raw}
    writes = {k: v for k, v in env.items() if not is_placeholder(v)}
    writes.update({header_keys[h]: v for h, v in headers_raw.items() if not is_placeholder(v)})
    placeholders = [k for k, v in env.items() if is_placeholder(v)] + \
                   [header_keys[h] for h, v in headers_raw.items() if is_placeholder(v)]
    if writes:
        update_env(writes)

    entries = load_registry()
    old = next((e for e in entries if e["name"] == name), None)
    entry = {
        "name": name,
        "transport": draft.get("transport", "stdio"),
        "command": draft.get("command", ""),
        "args": list(draft.get("args") or []),
        "url": draft.get("url", ""),
        "env_keys": list(env.keys()),
        "headers": header_keys,
        "enabled": False,
        "status": "pending",
        "reason": "",
        "tools": (old or {}).get("tools", []),   # 保留旧快照，验证完才算 diff
        "skill": f"{skill_dir_name(name)}/SKILL.md",
        "registered_at": (old or {}).get("registered_at") or _now(),
        "last_probe": (old or {}).get("last_probe") or {},
    }
    entries = [e for e in entries if e["name"] != name] + [entry]
    _save(entries)
    return _ok("add", name, replaced=old is not None, placeholders=placeholders)


def _do_result(entries: list[dict], idx: int, cmd: dict) -> dict:
    entry = entries[idx]
    name = entry["name"]
    probe = cmd.get("probe") or {}
    status = cmd.get("status")
    if status not in ("ok", "degraded", "failed"):
        return _fail("result", name, "bad_status", f"status={status}")
    new_tools = probe.get("tools") or []
    old_names = {t["name"] for t in entry.get("tools") or []}
    new_names = {t["name"] for t in new_tools}
    diff = {"added": sorted(new_names - old_names), "removed": sorted(old_names - new_names)} \
        if old_names and new_tools else {}

    md = cmd.get("skill_md") or ""
    if status != "failed" and not md:
        return _fail("result", name, "no_skill", _t('mcpstudio.registry.non_failed_results_must_include_skill_md'))
    if md:
        _atomic_write(skill_path(name), md)
    if new_tools:
        # input_schema 太大不进 yaml？进：激活闸要用它重验 skill 示例
        entry["tools"] = [{
            "name": t["name"], "description": t.get("description", ""), "risk": t["risk"],
            "required": t.get("required", []), "input_schema": t.get("input_schema", {}),
            "trial": {k: v for k, v in (t.get("trial") or {}).items()},
        } for t in new_tools]
    entry["status"] = status
    entry["reason"] = cmd.get("reason", "")
    entry["last_probe"] = {"ok": bool(probe.get("ok")), "at": _now(),
                           "latency_ms": probe.get("latency_ms", 0), "error": probe.get("error", "")}
    auto_off = False
    if status == "failed" and entry.get("enabled"):
        entry["enabled"] = False
        entry["auto_disabled_reason"] = cmd.get("reason", "") or probe.get("error", "")
        auto_off = True
    _save(entries)
    return _ok("result", name, status=status, diff=diff, auto_disabled=auto_off)
