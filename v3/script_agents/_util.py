"""脚本生成子系统内部工具。

与 ann_agents/_util.py、ann_predict/_util.py 同款 —— 三个子系统各存一份是刻意的：
这是 6 行无依赖的样板，共享它会让三个本该独立的子系统多一条 import 边，
而这条边换不来任何东西（不像 tools/code_sanitize.py 那样有"五轮 bug 的单一事实源"理由）。

另含 LLM 瞬时故障的判定与重试（`is_transient_api_error` / `call_llm_with_retry`）——
这个**必须**是单一事实源：plan / skill_gen / codegen 三个节点都要用同一套判定，
否则同一次上游抖动在三处表现不同（一处降级、一处重试、一处当代码错误），
排查时根本对不上。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import time

from loguru import logger

# LLM 调用的瞬时故障重试（照 infra/sandbox.create_sandbox 的先例：联网操作要能扛抖动）。
# ★ 2026-08-06 真机：上游 API（Cloudflare 代理）在几分钟内连续 502/503，
#   script_plan 降级规则模式、script_skill_gen 降级基座、script_codegen 四轮全空 ——
#   一次抖动把三个节点全打成降级/失败，最终无产出。当场退避重试能吸收掉大部分这类抖动。
LLM_MAX_RETRY = 3
LLM_RETRY_BASE_SLEEP = 2.0

# 判定"服务端/网络的瞬时故障"而非提示词问题的特征。
# ★ 2026-08-06 的原始取向是"只认明确信号、宁可漏判"，**2026-09-03 反转了**：
#   漏判的代价当时被估低了 —— 那时以为漏判只是"退回原降级路径"，
#   但 analysis codegen 接进来之后，漏判等于"把网络故障当 LLM 写错代码、
#   烧光该图的重试预算还改不对"（真机 8330fe33 就这么丢的 chart_06）。
#   现在的取向：**宁可误判**。误判的代价只是多退避重试一次。
#   仍然守住的边界：鉴权失败（401/403）、提示词过长（context length）这类
#   **重试一万次也不会好**的错误不在表里 —— 它们该如实报出来。
_TRANSIENT_MARKERS = (
    "502", "503", "504", "429", "500",
    "bad gateway", "service temporarily unavailable", "service unavailable",
    "gateway timeout", "timeout", "timed out",
    "connection reset", "connection aborted", "remotedisconnected",
    "temporarily unavailable", "overloaded", "rate limit",
    "internal server error",
    # ★ 2026-09-03 真机 8330fe33 补：analysis codegen 连撞三次都没被认出来 ——
    #   `peer closed connection without sending complete message body` 与
    #   `Connection error.`（openai SDK 包装 httpx 连接失败后的**通用措辞**）
    #   上面一条都不含，于是三次重试全按"代码质量问题"注入同样的 prompt 白烧。
    #   ⚠ `connection error` 这条**故意放最后且很宽** —— 它宽到可能误收，
    #     但误判的代价在这里是"退避重试一次"，而漏判的代价是
    #     "把网络故障当成 LLM 写错代码、烧掉全部重试预算还改不对"。
    #     这个不对称是本条判据的全部理由。
    "peer closed connection", "incomplete chunked read",
    "connection error", "connecterror", "remoteprotocolerror",
    "server disconnected", "apiconnectionerror",
    # ★ 2026-09-09 真机：screenshot_node 复用本函数判"沙箱截图故障"要不要重试，
    #   而这个词表原本是给**LLM 调用**攒的，没有 WebSocket 断连这类
    #   浏览器自动化特有的措辞。`keepalive ping timeout (close code 1011)`
    #   之前是走截图节点自己的本地重试判断认出来的（见
    #   analysis_gen_code_subagent.py 的截图重试注释），但这次真机撞到的是
    #   **另一种措辞**：`WebSocket connection closed unexpectedly`
    #   （Playwright 侧报的，跟 keepalive 那条是两种不同的话），一个词都不含
    #   → 判"非瞬时"、零重试、直接放弃，导致截图/图表结论/评审全部降级
    #   （评审自己说"无截图→纯文本评审，不应给满分"，扣分理由被这个漏判
    #   污染了，跟真正想测的"图表选型语义错误"混在一起，那次真机的低分
    #   说不清是选型问题还是截图故障拖累的）。
    #   同 B10/铁律11 的老问题：**又是同一类坑的另一种措辞**，只改这一条
    #   词表条目不够长久，但目前 is_transient_api_error 仍是唯一的判定
    #   出口，先按字符串兜底补上，类型判定见下面 _TRANSIENT_EXC_NAMES
    #   （Playwright 抽的是 `TargetClosedError`/`Error`，措辞层面难加类型）。
    "websocket connection closed", "websocket closed", "websocket connection",
)

# 按**异常类型**判的部分（优先于字符串）。
# ★ 字符串匹配是兜底不是主判据：措辞会随 SDK 版本变，类型不会。
#   放类名而不是 import 真类：httpx/openai 不一定装、也不该为判定引入硬依赖。
_TRANSIENT_EXC_NAMES = frozenset({
    "APIConnectionError", "APITimeoutError", "InternalServerError",
    "RateLimitError",                       # openai
    "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout",
    "PoolTimeout", "RemoteProtocolError", "ReadError",   # httpx
    "ConnectionResetError", "ConnectionAbortedError", "RemoteDisconnected",
    "IncompleteRead", "TimeoutError",       # stdlib
})


def is_transient_api_error(err: BaseException) -> bool:
    """是否是上游 API 的瞬时故障（值得重试；重试完还不行就该如实报错）。

    两级判定：**先按异常类型**（连 MRO 一起看，措辞会变、类型不会），
    再按字符串兜底。2026-09-03 之前只有字符串，于是 `Connection error.`
    这种毫无特征的措辞一路漏判。
    """
    for klass in type(err).__mro__:
        if klass.__name__ in _TRANSIENT_EXC_NAMES:
            return True
    text = f"{type(err).__name__}: {err}".lower()
    return any(m in text for m in _TRANSIENT_MARKERS)


def call_llm_with_retry(fn, *, stage: str, writer=None,
                        max_retry: int = LLM_MAX_RETRY):
    """跑 fn()，遇上游瞬时故障时指数退避重试。

    返回 (result, error)：成功则 error 为 None；失败则 result 为 None。
    **不抛异常** —— 各节点对失败的处理不同（codegen 要硬终止、plan/skill_gen 可降级），
    由调用方按自己的语义决定，这里只负责"把能救回来的抖动救回来"。

    ★ 为什么要当场重试而不是让它变成"下一轮"：下一轮会消耗 code_retry/review_retry
      预算、还可能触发 skill 重生成 —— 而问题既不在 skill 也不在代码里。
    """
    last_err: BaseException | None = None
    for attempt in range(1, max_retry + 1):
        try:
            return fn(), None
        except Exception as e:  # noqa: BLE001
            last_err = e
            if not is_transient_api_error(e) or attempt == max_retry:
                break
            sleep_s = LLM_RETRY_BASE_SLEEP * (2 ** (attempt - 1))
            logger.warning(f"{stage}: 上游瞬时故障（第 {attempt}/{max_retry - 1} 次重试）"
                           f"，{sleep_s:.0f}s 后重试: {e}")
            if writer is not None:
                writer({"type": "progress",
                        "message": _t('script.util.the_service_is_temporarily_unavailable_retrying_in_v_f', v1=sleep_s, v2=attempt, v3=max_retry - 1)})
            time.sleep(sleep_s)
    return None, last_err


def safe_stream_writer():
    """返回一个可安全调用的 stream writer。

    在 LangGraph 运行上下文内返回真实 writer；在其外（如单测直接调用节点）
    返回 no-op，避免 get_stream_writer() 抛 "Called get_config outside of a
    runnable context"。支持本子系统"独立可跑可测"的目标 —— verify_s1 直接调节点
    函数就靠这个。
    """
    try:
        from langgraph.config import get_stream_writer
        return get_stream_writer()
    except Exception:
        return lambda *a, **k: None
