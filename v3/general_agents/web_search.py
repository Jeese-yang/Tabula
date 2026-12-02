"""web_search：通用助手的联网搜索（10-20）。Tavily + 配置中心「云服务」里的 TAVILY_API_KEY。只读、不用确认。

没配 key 时（10-20 用户定）：**工具照样挂**，调用时回一句"没配置 + 去哪配 + 官网"，不算报错 ——
  - 用户明确要搜（"帮我搜一下…"）：模型就把这句转告用户，正常收尾，不硬报错；
  - 模型自己规划时想查资料：拿到这句就知道这条路不通，换别的办法继续（用已有知识、浏览器打开已知网址）。
不挂工具的话，用户说"搜一下"时模型会去乱试浏览器、或者干脆编答案。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import os

from langchain_core.tools import tool
from loguru import logger

MAX_RESULTS = 5
SNIPPET = 600
TAVILY_SITE = "https://tavily.com"
# 不以 Error 开头：gates.result_ok 不会把它记成失败调用，总结里也不会出现报错口吻
NOT_CONFIGURED = (
    _t('general.web_search.web_search_is_not_enabled_enter_a_key_under_settings', v1=TAVILY_SITE)
)


def enabled() -> bool:
    return bool(os.getenv("TAVILY_API_KEY", "").strip())


def format_results(results: list[dict]) -> str:
    lines = []
    for i, r in enumerate(results, 1):
        content = " ".join(str(r.get("content") or "").split())[:SNIPPET]
        lines.append(_t('general.web_search.v_v_v_link_v', v1=i, v2=r.get('title', ''), v3=content, v4=r.get('url', '')))
    return "\n\n".join(lines)


def make_web_search_tool(search_fn=None):
    """search_fn：离线测试传假的（query, max_results) -> list[dict]；不传就用 Tavily。
    每次调用现查 key：配置中心刚填上的，下一个任务就能用（新任务才重建工具）。"""

    def _tavily(query: str, n: int) -> list[dict]:
        from langchain_tavily import TavilySearch
        res = TavilySearch(max_results=n, tavily_api_key=os.getenv("TAVILY_API_KEY", "")).invoke({"query": query})
        if isinstance(res, dict):
            if res.get("error"):
                raise RuntimeError(str(res["error"]))
            return res.get("results") or []
        return res or []

    do = search_fn or _tavily

    @tool(description=_t('general.web_search.search_the_web_for_real_time_external_information_news_documentation'))
    async def web_search(query: str, max_results: int = MAX_RESULTS) -> str:
        """联网搜索实时 / 外部信息（新闻、文档、价格、版本号…），返回标题、摘要和链接。只读，不用用户确认。
        需要看某个网页的完整内容时，再用浏览器工具打开链接。回答里引用到的结果要附上链接。"""
        q = (query or "").strip()
        if not q:
            return _t('general.web_search.error_query_is_empty')
        if search_fn is None and not enabled():
            return NOT_CONFIGURED
        n = max(1, min(int(max_results or MAX_RESULTS), 10))
        try:
            import asyncio
            results = await asyncio.to_thread(do, q, n)
        except Exception as e:  # noqa: BLE001 —— 网络 / key 失效：如实报，不打崩
            logger.warning(f"general: web_search 失败：{type(e).__name__}: {e}")
            return _t('general.web_search.error_search_failed_v_v', v1=type(e).__name__, v2=str(e)[:200])
        if not results:
            return _t('general.web_search.no_results_found_try_different_keywords_or_tell_the_user')
        return _t('general.web_search.search_v_v_results', v1=q, v2=len(results)) + format_results(results)

    return web_search
