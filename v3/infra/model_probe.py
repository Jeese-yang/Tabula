"""设置页的“测试连接”——验证一组 地址 + Key + 模型 在本系统里能不能用。

光能聊天不够：所有智能体都用
  ChatOpenAI(...).with_structured_output(X, method="function_calling", tool_choice="auto")
拿结构化结果。模型不支持工具调用，或者字段类型乱给，真实任务里就会整轮降级，
而且降级是静默的（见 memory: structured_output_none / review_verdict_str_list_bug）。
所以这里用和生产**同一种调用方式**逐步测：

  对话模型：① 连通  ② 结构化输出（含 int / list[str] / bool 三种字段）
  视觉模型：① 连通  ② 结构化输出  ③ 看图（随机颜色+形状的图，两项都要说对）

前一步没过，后面的步骤标 skipped（没测 ≠ 没问题，要让前端分得清）。
"""
from __future__ import annotations

import asyncio
import base64
import random
import struct
import time
import zlib

import openai
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from .i18n import t
from ..agents.prompts import load_prompt

DEFAULT_TIMEOUT = 30.0


def _build_probe_answer() -> type[BaseModel]:
    """按当前 APP_LANG 动态构造结构化输出探针（避免 import 期写死旧语言描述）。"""
    class ProbeAnswer(BaseModel):
        __doc__ = t("probe.schema.structured")
        total: int = Field(description=t("probe.schema.total"))
        words: list[str] = Field(description=t("probe.schema.words"))
        ok: bool = Field(description=t("probe.schema.ok"))
    return ProbeAnswer


def _build_vision_answer() -> type[BaseModel]:
    """按当前 APP_LANG 动态构造看图探针。"""
    class VisionAnswer(BaseModel):
        __doc__ = t("probe.schema.vision")
        color: str = Field(description=t("probe.schema.color"))
        shape: str = Field(description=t("probe.schema.shape"))
    return VisionAnswer


# 保留模块级符号兼容旧导入；实际探测走 _build_* 动态生成
ProbeAnswer = _build_probe_answer()
VisionAnswer = _build_vision_answer()


def _probe_prompt(part: str) -> str:
    return load_prompt("model_probe", part).rstrip("\n")


# ------------------------------------------------------------------ 测试图
# ★ 颜色和形状每次随机（2026-09-29 真机）：最初固定发红色圆形，纯文本模型 deepseek-v4-flash
#   没看图也答“红色 / 圆形”照样通过 —— 固定答案是可以猜的。4 色 × 2 形、两项都要对，
#   瞎猜过关的概率 1/8；前端再点一次测试就又是另一张图。
COLORS: dict[str, tuple[tuple[int, int, int], tuple[str, ...]]] = {
    "红色": ((220, 20, 20), ("红", "red")),
    "绿色": ((20, 160, 40), ("绿", "green")),
    "蓝色": ((20, 60, 220), ("蓝", "blue")),
    "黄色": ((240, 200, 0), ("黄", "yellow")),
}
SHAPES: dict[str, tuple[str, ...]] = {
    "圆形": ("圆", "circle", "round"),
    "正方形": ("方", "square", "矩", "rect"),
}
_COLOR_LABELS = {"红色": "probe.color.red", "绿色": "probe.color.green",
                 "蓝色": "probe.color.blue", "黄色": "probe.color.yellow"}
_SHAPE_LABELS = {"圆形": "probe.shape.circle", "正方形": "probe.shape.square"}
PROBE_SIZE = 96


def probe_png(color: str, shape: str, size: int = PROBE_SIZE) -> bytes:
    """白底、中间一个实心色块的 PNG。手写编码，不依赖 PIL（冻结包里少一个依赖）。"""
    rgb = bytes(COLORS[color][0])
    c, r2, half = size / 2, (size * 0.36) ** 2, size * 0.30
    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filter: none
        for x in range(size):
            dx, dy = x - c + 0.5, y - c + 0.5
            inside = (dx * dx + dy * dy <= r2) if shape == "圆形" else (abs(dx) <= half and abs(dy) <= half)
            raw += rgb if inside else b"\xff\xff\xff"

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def _matches(answer: str, words: tuple[str, ...]) -> bool:
    a = (answer or "").lower()
    return any(w in a for w in words)


# ------------------------------------------------------------------ 错误翻译
def _provider_msg(e: Exception) -> str:
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:300]
        if isinstance(err, str):
            return err[:300]
    return str(e)[:300]


def classify_error(e: Exception, *, stage: str = "") -> tuple[str, str]:
    """异常 → (code, 给用户看的话)。顺序按 MRO 由具体到宽泛。"""
    raw = _provider_msg(e)
    low = raw.lower()
    if isinstance(e, openai.AuthenticationError):
        return "auth", t("probe.error.auth")
    if isinstance(e, openai.PermissionDeniedError):
        return "permission", t("probe.error.permission", raw=raw)
    if isinstance(e, openai.NotFoundError):
        if "model" in low:
            return "model_not_found", t("probe.error.model_not_found", raw=raw)
        return "bad_url", t("probe.error.not_found")
    if isinstance(e, openai.RateLimitError):
        return "rate_limit", t("probe.error.rate_limit", raw=raw)
    if isinstance(e, openai.APITimeoutError):
        return "timeout", t("probe.error.timeout")
    if isinstance(e, openai.APIConnectionError):
        return "network", t("probe.error.network")
    if isinstance(e, openai.BadRequestError):
        if stage == "vision" and any(w in low for w in ("image", "vision", "multimodal", "图片")):
            return "no_vision", t("probe.error.no_vision", raw=raw)
        if stage == "structured" and any(w in low for w in ("tool", "function")):
            return "no_tool_call", t("probe.error.no_tool_call", raw=raw)
        return "bad_request", t("probe.error.bad_request", raw=raw)
    if isinstance(e, openai.APIStatusError):
        return "server_error", t("probe.error.server_error", status=getattr(e, 'status_code', '?'), raw=raw)
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return "timeout", t("probe.error.timeout")
    name = type(e).__name__
    if name in ("OutputParserException", "ValidationError") or "validation error" in low:
        return "bad_schema", t("probe.error.bad_schema")
    if name in ("UnsupportedProtocol", "InvalidURL", "LocalProtocolError"):
        return "bad_url", t("probe.error.url_format")
    return "unknown", f"{name}: {raw}"


# ------------------------------------------------------------------ 步骤
_LABEL_KEYS = {"connect": "probe.step.connect", "structured": "probe.step.structured",
               "vision": "probe.step.vision"}


def _step(name: str, ok: bool | None, code: str = "", message: str = "",
          t0: float | None = None, detail: dict | None = None) -> dict:
    return {
        "name": name, "label": t(_LABEL_KEYS[name]), "ok": ok, "code": code, "message": message,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000) if t0 else 0,
        "detail": detail or {},
    }


def _llm(base_url: str, api_key: str, model: str, timeout: float) -> ChatOpenAI:
    # max_retries=0：测试要的是“这组配置本身行不行”，重试只会把 401 拖成半分钟
    return ChatOpenAI(base_url=base_url, api_key=api_key, model=model,
                      timeout=timeout, max_retries=0)



def _unpack(out) -> tuple[object | None, str]:
    """include_raw=True 的结果 → (parsed, 失败类型)。

    ★ 为什么要 include_raw：不开的话“没调工具”和“调了但参数不是合法 JSON”
      都是安静地返回 None，分不出来（本机假服务实测）。前者要换模型，后者多半是模型太弱/
      服务商截断，给用户的建议不同。
    """
    if not isinstance(out, dict):
        return out, ""
    parsed = out.get("parsed")
    if parsed is not None:
        return parsed, ""
    raw = out.get("raw")
    if (out.get("parsing_error") is not None or getattr(raw, "invalid_tool_calls", None)
            or getattr(raw, "tool_calls", None)):
        return None, "bad_schema"
    return None, "no_tool_call"


async def _connect(llm: ChatOpenAI, timeout: float) -> dict:
    t0 = time.perf_counter()
    try:
        resp = await asyncio.wait_for(llm.ainvoke(_probe_prompt("connect")), timeout + 5)
    except Exception as e:  # noqa: BLE001
        code, msg = classify_error(e, stage="connect")
        return _step("connect", False, code, msg, t0)
    text = resp.content if isinstance(resp.content, str) else str(resp.content)
    return _step("connect", True, "", t("probe.connected"), t0, {"reply": text[:80]})


async def _structured(llm: ChatOpenAI, timeout: float) -> dict:
    t0 = time.perf_counter()
    s = llm.with_structured_output(_build_probe_answer(), method="function_calling", tool_choice="auto",
                                   include_raw=True)
    try:
        out = await asyncio.wait_for(s.ainvoke([HumanMessage(content=_probe_prompt("structured"))]), timeout + 5)
    except Exception as e:  # noqa: BLE001
        code, msg = classify_error(e, stage="structured")
        return _step("structured", False, code, msg, t0)
    r, why = _unpack(out)
    if why == "bad_schema":
        return _step("structured", False, "bad_schema", t("probe.error.bad_schema"), t0)
    if r is None:
        # ★ 生产里最隐蔽的一种：不抛异常，安静地返回 None
        return _step("structured", False, "no_tool_call",
                     t("probe.structured_no_call"), t0)
    got = {"total": r.total, "words": list(r.words), "ok": r.ok}
    words = [w.strip() for w in r.words]
    if r.total == 42 and sorted(words) == sorted(t("probe.expected_words").split(",")) and r.ok is True:
        return _step("structured", True, "", t("probe.structured_ok"), t0, got)
    return _step("structured", False, "bad_values",
                 t("probe.bad_values"), t0, got)


async def _vision(llm: ChatOpenAI, timeout: float) -> dict:
    t0 = time.perf_counter()
    color, shape = random.choice(list(COLORS)), random.choice(list(SHAPES))
    b64 = base64.b64encode(probe_png(color, shape)).decode()
    s = llm.with_structured_output(_build_vision_answer(), method="function_calling", tool_choice="auto",
                                   include_raw=True)
    msg = HumanMessage(content=[
        {"type": "text", "text": _probe_prompt("vision")},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
    ])
    try:
        out = await asyncio.wait_for(s.ainvoke([msg]), timeout + 5)
    except Exception as e:  # noqa: BLE001
        code, m = classify_error(e, stage="vision")
        return _step("vision", False, code, m, t0)
    r, why = _unpack(out)
    if why == "bad_schema":
        return _step("vision", False, "bad_schema", t("probe.error.bad_schema"), t0)
    if r is None:
        return _step("vision", False, "no_tool_call",
                     t("probe.vision_no_call"), t0)
    expected = t("probe.image", color=t(_COLOR_LABELS[color]), shape=t(_SHAPE_LABELS[shape]))
    got = {"color": r.color, "shape": r.shape, "expected": expected}
    if _matches(r.color, COLORS[color][1]) and _matches(r.shape, SHAPES[shape]):
        return _step("vision", True, "", t("probe.vision_ok", expected=expected), t0, got)
    return _step("vision", False, "cannot_see_image",
                 t("probe.cannot_see_image", expected=expected, color=r.color, shape=r.shape), t0, got)


async def probe(base_url: str, api_key: str, model: str, *, vision: bool = False,
                timeout: float = DEFAULT_TIMEOUT) -> dict:
    """跑全部步骤。返回 {ok, model, steps[], message}。不抛异常。"""
    names = ["connect", "structured"] + (["vision"] if vision else [])
    miss = [n for n, v in ((t("settings.base_url.label"), base_url), ("API Key", api_key),
                         (t("settings.model_name.label"), model))
            if not (v or "").strip()]
    if miss:
        steps = [_step(n, None, "skipped", t("probe.not_tested")) for n in names]
        return {"ok": False, "model": model, "steps": steps,
                "message": t("probe.missing", fields=t("analysis.text.list_separator").join(miss))}
    if not base_url.strip().lower().startswith(("http://", "https://")):
        steps = [_step(n, None, "skipped", t("probe.not_tested")) for n in names]
        steps[0] = _step("connect", False, "bad_url", t("probe.error.url"))
        return {"ok": False, "model": model, "steps": steps, "message": steps[0]["message"]}

    llm = _llm(base_url.strip(), api_key.strip(), model.strip(), timeout)
    steps = [await _connect(llm, timeout)]
    runners = {"structured": _structured, "vision": _vision}
    for n in names[1:]:
        if steps[0]["ok"]:
            steps.append(await runners[n](llm, timeout))
        else:
            steps.append(_step(n, None, "skipped", t("probe.connect_failed_skip")))

    ok = all(s["ok"] for s in steps)
    first_bad = next((s for s in steps if s["ok"] is False), None)
    message = (t("probe.all_passed") if ok
               else t("probe.failed", label=first_bad['label'], message=first_bad['message']) if first_bad
               else t("probe.incomplete"))
    return {"ok": ok, "model": model, "steps": steps, "message": message}
