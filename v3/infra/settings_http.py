"""设置页接口：读写 .env + 测试模型连接（2026-09-29）。

  GET  /settings                 分组清单 + 当前值（密钥只给打码值）
  PUT  /settings                 改一部分；值为 null = 恢复默认
  POST /settings/test/llm        测对话模型（连通 + 结构化输出）
  POST /settings/test/vision     测视觉模型（连通 + 结构化输出 + 看图）

★ 安全：
  - 只接受插件自己的页面（127.0.0.1 / localhost 源）或无 Origin 的本机调用。
    后端 CORS 是 *，不拦的话用户浏览器里任何网页都能把 BASE_URL 改成自己的地址，
    之后每张上传的表都会发过去。
  - 密钥永远不回传明文。测试时 Key 留空 = 用已保存的 Key，但只允许发往已保存的那个地址，
    否则“填个自己的地址 + 用已保存的 Key”就能把 Key 套走。
"""
from __future__ import annotations

import math
import os
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel

from . import model_probe
from .env_file import env_path, update_env
from .i18n import get_lang, t
from .settings_schema import BY_KEY, MODEL_KEYS, REQUIRED_KEYS, SETTINGS, Setting, get_groups

settings_router = APIRouter(tags=["settings"])

# 进程内配置版本号：每次 PUT /settings 实际写入后自增，供 /health 轻量检测变更
_rev_lock = threading.Lock()
_settings_revision = 0


def get_settings_revision() -> int:
    return _settings_revision

# 由 main 注入：重建智能体 / 丢弃等待中的中断。避免这里反向 import main。
_rebuild_hook: Callable[[], None] | None = None
_drop_interrupts_hook: Callable[[], int] | None = None


def set_settings_hooks(*, rebuild: Callable[[], None], drop_interrupts: Callable[[], int]) -> None:
    global _rebuild_hook, _drop_interrupts_hook
    _rebuild_hook, _drop_interrupts_hook = rebuild, drop_interrupts


# ------------------------------------------------------------------ 来源校验
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:          # C# 壳层 / curl / 同源导航
        return True
    try:
        return (urlparse(origin).hostname or "") in _LOCAL_HOSTS
    except ValueError:
        return False


def _forbidden() -> JSONResponse:
    return JSONResponse(status_code=403, content={
        "error": t("settings.error.forbidden_origin"), "code": "forbidden_origin"})


# ------------------------------------------------------------------ 取值 / 校验
def mask_secret(v: str) -> str:
    v = v or ""
    if not v:
        return ""
    if len(v) < 12:
        return "****"
    return f"{v[:3]}****{v[-4:]}"


def _raw(key: str) -> str | None:
    """当前生效的原始字符串（os.environ，load_dotenv 已把 .env 灌进来）。None = 没配。"""
    v = os.environ.get(key)
    if v is None or v.strip() == "":
        return None
    return v.strip()


def _parse(s: Setting, raw: str) -> Any:
    """字符串 → 类型值。非法抛 ValueError（消息给用户看）。"""
    kind = s.type
    if kind in ("str", "secret"):
        if s.key.endswith("BASE_URL") and raw and not raw.lower().startswith(("http://", "https://")):
            raise ValueError(t("settings.error.url"))
        return raw
    if kind == "bool":
        low = raw.lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
        raise ValueError(t("settings.error.bool"))
    if kind == "enum":
        if raw not in s.options:
            raise ValueError(t("settings.error.enum", options=' / '.join(s.options)))
        return raw
    try:
        val: float | int = int(raw) if kind == "int" else float(raw)
    except ValueError:
        raise ValueError(t("settings.error.int" if kind == "int" else "settings.error.number")) from None
    if isinstance(val, float) and not math.isfinite(val):
        raise ValueError(t("settings.error.number"))
    if s.min is not None and val < s.min:
        raise ValueError(t("settings.error.min", value=f"{s.min:g}"))
    if s.max is not None and val > s.max:
        raise ValueError(t("settings.error.max", value=f"{s.max:g}"))
    return val


def _item(s: Setting) -> dict:
    d = s.to_dict()
    raw = _raw(s.key)
    d["is_set"] = raw is not None
    d["invalid"] = False
    if s.type == "secret":
        d["value"] = mask_secret(raw or "")
        d.pop("default", None)
        return d
    if raw is None:
        d["value"] = s.default
        d["is_default"] = True
        return d
    try:
        d["value"] = _parse(s, raw)
        d["is_default"] = d["value"] == s.default
    except ValueError:
        # 代码读到非法值时会退回默认，这里如实告诉前端
        d["value"], d["is_default"], d["invalid"], d["raw"] = s.default, True, True, raw
    return d


def missing_required() -> list[dict]:
    return [{"key": k, "label": BY_KEY[k].label, "group": BY_KEY[k].group}
            for k in REQUIRED_KEYS if _raw(k) is None]


def missing_model_keys() -> list[str]:
    return [k for k in MODEL_KEYS if _raw(k) is None]


def snapshot() -> dict:
    miss = missing_required()
    groups = []
    for g in get_groups():
        items = [_item(s) for s in SETTINGS if s.group == g["id"]]
        groups.append({**g, "items": items})
    vision_on = all(_raw(k) for k in ("VISION_BASE_URL", "VISION_API_KEY", "VISION_MODEL_NAME"))
    return {
        "ready": not miss,
        "missing_required": miss,
        "app_lang": get_lang(),
        "revision": _settings_revision,
        "features": {
            "vision": vision_on,
            "web_search": _raw("TAVILY_API_KEY") is not None,
            "sandbox": _raw("DAYTONA_API_KEY") is not None,
            "embedding": (_raw("EMBEDDING_ENABLED") or "").lower() in ("1", "true", "yes", "on"),
        },
        "env_file_exists": env_path().is_file(),
        "groups": groups,
    }


# ------------------------------------------------------------------ 接口
@settings_router.get("/settings")
def get_settings(request: Request):
    if not _origin_ok(request):
        return _forbidden()
    return snapshot()


class SettingsUpdate(BaseModel):
    values: dict[str, Any]


def _to_env_str(s: Setting, v: Any) -> str:
    if s.type == "bool":
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v).strip()
    if isinstance(v, bool):          # 防 True 被当成 1
        raise ValueError(t("settings.error.type"))
    return str(v).strip()


@settings_router.put("/settings")
def put_settings(body: SettingsUpdate, request: Request):
    if not _origin_ok(request):
        return _forbidden()

    errors: dict[str, str] = {}
    changes: dict[str, str | None] = {}
    for key, v in body.values.items():
        s = BY_KEY.get(key)
        if s is None:
            errors[key] = t("settings.error.unknown")
            continue
        if v is None:
            if s.required:
                errors[key] = t("settings.error.required")
            else:
                changes[key] = None
            continue
        try:
            sv = _to_env_str(s, v)
        except ValueError as e:
            errors[key] = str(e)
            continue
        if s.type == "secret":
            cur = _raw(key) or ""
            if sv == mask_secret(cur) and cur:
                continue                 # 前端把打码值原样送回 = 没改
        if sv == "":
            if s.required:
                errors[key] = t("settings.error.required")
                continue
            changes[key] = None if s.default != "" else ""
            continue
        try:
            _parse(s, sv)
        except ValueError as e:
            errors[key] = str(e)
            continue
        changes[key] = sv

    if errors:
        # 一项不合法就一项都不写，免得存进去半套配置
        return JSONResponse(status_code=422, content={
            "error": t("settings.error.invalid"), "code": "invalid", "errors": errors})

    # 只保留真的变了的
    effective = {k: v for k, v in changes.items() if (v or None) != _raw(k)}
    if not effective:
        return {"ok": True, "changed": [], "rebuilt": False, "restart_required": False,
                "embedding_reset": False, "dropped_interrupts": 0, "settings": snapshot()}

    try:
        update_env(effective)
    except OSError as e:
        logger.error(f"写 .env 失败：{e}")
        return JSONResponse(status_code=500, content={
            "error": t("settings.error.write_failed", error=e), "code": "write_failed"})

    global _settings_revision
    with _rev_lock:
        _settings_revision += 1

    applies = {BY_KEY[k].apply for k in effective}
    # APP_LANG 在进程启动期被各模块的顶层 load_prompt()/Pydantic Schema 捕获，
    # 仅进程内 rebuild 无法刷新全部模块，需要由宿主/前端冷重启后端进程才能全链路生效。
    restart_required = "APP_LANG" in effective
    rebuilt, dropped, emb_reset = False, 0, False
    if "rebuild" in applies and _rebuild_hook:
        if _drop_interrupts_hook:
            dropped = _drop_interrupts_hook()
        _rebuild_hook()
        rebuilt = True
    if "embedding" in applies:
        try:
            from ..tools.lesson_vectorstore import reset_runtime
            reset_runtime()
            emb_reset = True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"重置经验检索缓存失败：{e}")
    logger.info(f"设置已更新：{sorted(effective)} rebuilt={rebuilt} restart_required={restart_required} dropped={dropped}")
    return {"ok": True, "changed": sorted(effective), "rebuilt": rebuilt,
            "restart_required": restart_required,
            "embedding_reset": emb_reset, "dropped_interrupts": dropped,
            "settings": snapshot()}


class ProbeRequest(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = model_probe.DEFAULT_TIMEOUT


def _norm_url(u: str) -> str:
    return (u or "").strip().rstrip("/").lower()


def _resolve(body: ProbeRequest, prefix: str) -> tuple[dict | None, JSONResponse | None]:
    saved_url = _raw(f"{prefix}BASE_URL") or ""
    saved_key = _raw(f"{prefix}API_KEY") or ""
    saved_model = _raw(f"{prefix}MODEL_NAME") or ""
    url = body.base_url.strip() or saved_url
    model = body.model.strip() or saved_model
    key = body.api_key.strip()
    if not key or (saved_key and key == mask_secret(saved_key)):
        if saved_key and _norm_url(url) != _norm_url(saved_url):
            return None, JSONResponse(status_code=400, content={
                "error": t("settings.error.key_required"),
                "code": "key_required"})
        key = saved_key
    return {"base_url": url, "api_key": key, "model": model,
            "timeout": max(5.0, min(float(body.timeout or 30), 90.0))}, None


@settings_router.post("/settings/test/llm")
async def test_llm(body: ProbeRequest, request: Request):
    if not _origin_ok(request):
        return _forbidden()
    args, err = _resolve(body, "")
    if err:
        return err
    return await model_probe.probe(args["base_url"], args["api_key"], args["model"],
                                   vision=False, timeout=args["timeout"])


@settings_router.post("/settings/test/vision")
async def test_vision(body: ProbeRequest, request: Request):
    if not _origin_ok(request):
        return _forbidden()
    args, err = _resolve(body, "VISION_")
    if err:
        return err
    return await model_probe.probe(args["base_url"], args["api_key"], args["model"],
                                   vision=True, timeout=args["timeout"])
