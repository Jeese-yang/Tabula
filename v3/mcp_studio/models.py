"""MCP 工坊的数据约定：server 名规则、mpc.json 导入解析、状态枚举。纯函数，无 IO。"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import re
from typing import Any

# status 生命周期：pending（刚新增未验证）→ ok / degraded / failed
STATUSES = ("pending", "ok", "degraded", "failed")
ACTIVATABLE = ("ok", "degraded")
TRANSPORTS = ("stdio", "streamable_http", "sse")

# deepagents SkillsMiddleware：skill 名 1-64 位、小写字母数字与单连字符、与目录同名。
# skill 目录是 mcp-<name>，所以 name 本身最长 64 - 4。
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
NAME_MAX = 60

# env 值是占位符 → 视为未填（不写 .env，验证时报"凭证未填"）
_PLACEHOLDER_RE = re.compile(r"^\s*(<.*>|your[_\- ].*|xxx+|\*+|changeme|todo)\s*$", re.I)


def normalize_name(raw: str) -> str:
    """mpc.json 的键 → 合法 server 名。转小写、非法字符换连字符、折叠重复连字符。

    规范化后为空（如纯中文键）返回空串，由调用方报错，不替用户起名。
    """
    s = re.sub(r"[^a-z0-9]+", "-", str(raw or "").strip().lower()).strip("-")
    return s[:NAME_MAX].rstrip("-")


def check_name(name: str) -> str:
    """合法返回空串，否则返回人话原因。"""
    if not name:
        return _t('mcpstudio.models.name_is_empty_use_lowercase_letters_digits_and_hyphens')
    if len(name) > NAME_MAX:
        return _t('mcpstudio.models.name_exceeds_characters', p0=NAME_MAX)
    if not _NAME_RE.match(name):
        return _t('mcpstudio.models.name_must_contain_only_lowercase_letters_digits_and_single_hyphens_no_leading_or_trai')
    return ""


def skill_dir_name(name: str) -> str:
    return f"mcp-{name}"


def is_placeholder(value: Any) -> bool:
    return value is None or str(value).strip() == "" or bool(_PLACEHOLDER_RE.match(str(value)))


def env_key_ok(key: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key or "")))


def parse_import(payload: Any) -> list[dict]:
    """解析新增入参 → 条目草稿列表。每项要么是合法草稿，要么带 error。

    接受三种形态：
      - {"mcpServers": {key: cfg, ...}}（Claude Desktop 格式，mpc.json）
      - {key: cfg, ...}（省略外层）
      - 单个表单：{"name": ..., "transport"/"command"/"url": ...}

    返回项：{"name", "transport", "command", "args", "url",
             "env": {k: v}（含占位符，由 registry 决定写不写 .env）,
             "headers_raw": {header: v}（同上，registry 给每个 header 分配 .env 键）, "error"?}
    凭证值只出现在返回值的 env 里，**不进注册表**。
    """
    if not isinstance(payload, dict) or not payload:
        return [{"name": "", "error": _t('mcpstudio.models.input_is_not_a_json_object')}]

    if "mcpServers" in payload:
        servers = payload.get("mcpServers")
        if not isinstance(servers, dict) or not servers:
            return [{"name": "", "error": _t('mcpstudio.models.mcpservers_is_empty_or_not_an_object')}]
        items = list(servers.items())
    elif "name" in payload and any(k in payload for k in ("command", "url", "transport")):
        items = [(payload.get("name"), payload)]
    else:
        items = list(payload.items())

    out: list[dict] = []
    seen: set[str] = set()
    for raw_key, cfg in items:
        name = normalize_name(raw_key)
        draft: dict[str, Any] = {"name": name, "raw_key": str(raw_key)}
        if not isinstance(cfg, dict):
            draft["error"] = _t('mcpstudio.models.configuration_is_not_an_object')
            out.append(draft)
            continue
        err = check_name(name)
        if err:
            draft["error"] = f"「{raw_key}」{err}"
            out.append(draft)
            continue
        if name in seen:
            draft["error"] = _t('mcpstudio.models.duplicates_another_imported_item_both_normalize_to', p0=raw_key, p1=name)
            out.append(draft)
            continue
        seen.add(name)

        url = str(cfg.get("url") or "").strip()
        transport = str(cfg.get("transport") or cfg.get("type") or "").strip().lower()
        if transport in ("http", "streamable-http", "streamablehttp"):
            transport = "streamable_http"
        if not transport:
            transport = "streamable_http" if url else "stdio"
        if transport not in TRANSPORTS:
            draft["error"] = _t('mcpstudio.models.unsupported_transport', p0=transport)
            out.append(draft)
            continue

        command = str(cfg.get("command") or "").strip()
        args = cfg.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, (str, int, float)) for a in args):
            draft["error"] = _t('mcpstudio.models.args_must_be_an_array_of_strings')
            out.append(draft)
            continue
        args = [str(a) for a in args]
        if transport == "stdio" and not command:
            draft["error"] = _t('mcpstudio.models.stdio_requires_command')
            out.append(draft)
            continue
        if transport != "stdio" and not url:
            draft["error"] = _t('mcpstudio.models.requires_url', p0=transport)
            out.append(draft)
            continue

        env = cfg.get("env") or {}
        headers = cfg.get("headers") or {}
        if not isinstance(env, dict) or not isinstance(headers, dict):
            draft["error"] = _t('mcpstudio.models.env_headers_must_be_objects')
            out.append(draft)
            continue
        bad = [k for k in env if not env_key_ok(k)]
        if bad:
            draft["error"] = _t('mcpstudio.models.invalid_environment_variable_names', p0=', '.join(map(str, bad)))
            out.append(draft)
            continue

        draft.update({
            "transport": transport,
            "command": command if transport == "stdio" else "",
            "args": args if transport == "stdio" else [],
            "url": url if transport != "stdio" else "",
            "env": {str(k): ("" if v is None else str(v)) for k, v in env.items()},
            # headers 一律当凭证处理（Authorization 之类），值也进 .env
            "headers_raw": {str(k): ("" if v is None else str(v)) for k, v in headers.items()},
        })
        out.append(draft)
    return out


def classify_status(trials: list[dict], skill_ok: bool) -> tuple[str, str]:
    """按试调实录与 skill 校验结果判 status。返回 (status, reason)。

    无结果不成闸：0 个工具试调成功 → failed，哪怕工具描述写得再好。
    """
    ok_n = sum(1 for t in trials if t.get("ok") is True)
    tried = [t for t in trials if t.get("tried")]
    if ok_n == 0:
        if not tried:
            return "failed", _t('mcpstudio.models.no_read_only_tools_can_be_tested_safely_server_usability_cannot_be_established')
        return "failed", _t('mcpstudio.models.all_read_only_tool_trials_failed', p0=len(tried))
    if not skill_ok:
        return "failed", _t('mcpstudio.models.skill_failed_validation_on_both_generation_attempts')
    # 写类 / unknown 工具按设计就不试调，不算降级（否则凡有写工具的 server 永远到不了 ok）。
    # 降级只看「本该试调的只读工具」：调了失败，或没编出入参没调成。
    failed_n = sum(1 for t in tried if t.get("ok") is not True)
    untried_read = sum(1 for t in trials if not t.get("tried") and t.get("triable"))
    if failed_n or untried_read:
        parts = []
        if failed_n:
            parts.append(_t('mcpstudio.models.read_only_tool_trials_failed', p0=failed_n))
        if untried_read:
            parts.append(_t('mcpstudio.models.read_only_tools_could_not_be_tested', p0=untried_read))
        return "degraded", "；".join(parts)
    return "ok", ""


def header_env_key(name: str, header: str) -> str:
    """http header 的值存进 .env 用的键：MCP_<NAME>_<HEADER>。"""
    return re.sub(r"[^A-Z0-9]+", "_", f"MCP_{name}_{header}".upper()).strip("_")
