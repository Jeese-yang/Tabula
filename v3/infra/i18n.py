"""运行时语言 + 用户可见文案。

语言由 .env 的 APP_LANG 决定（zh | en），进程启动时定，改了要重启。
不用 LANG：那是系统 locale 变量（终端里常见 zh_CN.UTF-8），load_dotenv 默认不覆盖已有
环境变量，.env 里写 LANG=en 不会生效；强行覆盖又会改掉子进程的 locale。

文案在 v3/i18n/{lang}.json，用 t(key, **kwargs) 取。缺 key 返回 key 本身并告警，
漏翻在日志里现形。
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from loguru import logger

SUPPORTED = ("zh", "en")
DEFAULT_LANG = "zh"
ENV_KEY = "APP_LANG"

_lock = threading.Lock()
_catalogs: dict[str, dict[str, str]] = {}
_warned_invalid: set[str] = set()
_warned_missing: set[tuple[str, str]] = set()


def get_lang() -> str:
    """当前语言。缺省或非法值 → zh（非法值每种只告警一次）。"""
    raw = (os.getenv(ENV_KEY) or "").strip().lower()
    if raw in SUPPORTED:
        return raw
    if raw and raw not in _warned_invalid:
        _warned_invalid.add(raw)
        logger.warning(f"i18n: {ENV_KEY}={raw!r} 不支持（可选 {'/'.join(SUPPORTED)}），按 {DEFAULT_LANG}")
    return DEFAULT_LANG


def i18n_dir() -> Path:
    """文案目录。冻结态 = exe 同级 i18n/（打包时复制），开发态 = v3/i18n/。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "i18n"
    return Path(__file__).resolve().parent.parent / "i18n"


def _catalog(lang: str) -> dict[str, str]:
    cat = _catalogs.get(lang)
    if cat is not None:
        return cat
    with _lock:
        cat = _catalogs.get(lang)
        if cat is not None:
            return cat
        path = i18n_dir() / f"{lang}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("顶层不是对象")
            cat = {str(k): str(v) for k, v in data.items()}
        except Exception as e:  # noqa: BLE001  文案坏了不能拖垮主流程
            logger.error(f"i18n: 读 {path} 失败，按空表处理（所有文案将显示为 key）: {e}")
            cat = {}
        _catalogs[lang] = cat
        return cat


def t(key: str, **kwargs) -> str:
    """取当前语言的文案。kwargs 走 str.format。

    缺 key → 返回 key 本身 + warning（每个 key 每种语言只告警一次）。
    格式化失败 → 返回未格式化原文 + warning，不抛。
    """
    lang = get_lang()
    text = _catalog(lang).get(key)
    if text is None:
        if (lang, key) not in _warned_missing:
            _warned_missing.add((lang, key))
            logger.warning(f"i18n: 缺文案 key={key!r} lang={lang}")
        return key
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError, AttributeError) as e:
        logger.warning(f"i18n: 文案 {key!r}({lang}) 格式化失败 {e!r}，返回原文")
        return text


def reset_cache() -> None:
    """仅供测试：清空已加载的文案与告警记录。"""
    with _lock:
        _catalogs.clear()
        _warned_invalid.clear()
        _warned_missing.clear()
