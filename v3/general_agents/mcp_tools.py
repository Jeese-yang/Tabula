"""注册表 → adapters 连接配置 → LangChain tools + 高风险确认映射（任务书 3.1）。

- 只取 enabled 的条目；每次 create_general_agent 读一次。
- 风险以注册表为准，不以运行时 annotations 为准；注册表里没有的工具按 unknown（要确认）。
- 每个 server 单独 get_tools：一个连不上不影响其他，记一条 mcp_unavailable。
- adapters 不给 session 时**每次工具调用新开一个会话**（tools.py 的 call_tool），
  所以没有长连接要关、也不会留孤儿 stdio 进程；代价是每次调用多一次冷启动。
- 例外：有状态的 server（浏览器类，is_stateful）一次任务共用一个长会话（McpSessions），
  第一次调用时才连，任务结束 handle.close() 关掉；进程的 cwd = 工作目录（截图等产物落在用户文件夹里）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import asyncio
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.sessions import create_session
from loguru import logger

from ..mcp_studio.places import expand_args, expanded_dirs
from ..mcp_studio.probe import connect_timeout, preflight
from ..mcp_studio.registry import load_registry, skill_path
from ..mcp_studio.risk import NEEDS_APPROVAL

APPROVE_REJECT = {"allowed_decisions": ["approve", "reject"]}

# 有状态的 server：一次任务里要连着用同一个会话（10-19 Playwright 真机：每次调用新开会话 →
# navigate 之后 snapshot 看到的是 about:blank）。按包名认；注册表里 stateful: true 也算。
STATEFUL_PACKAGES = ("@playwright/mcp", "@executeautomation/playwright-mcp-server", "@browsermcp/mcp",
                     "chrome-devtools-mcp", "@modelcontextprotocol/server-puppeteer")


def is_stateful(entry: dict) -> bool:
    if entry.get("stateful") is True:
        return True
    args = " ".join(str(a) for a in entry.get("args") or [])
    return any(p in args for p in STATEFUL_PACKAGES)


class McpSessions:
    """一次任务内的长会话（只给有状态的 server 用）。用到时才连，任务结束 close() 统一关。

    ★ 为什么不在 create_general_agent 里直接 `async with` 开着：HTTP 下任务会停在等确认，
      跨好几个请求（/general → /route resume），async with 的作用域撑不过去；
      而且 anyio 的 cancel scope 必须在同一个 task 里进出 → 每个会话放在自己的后台 task 里，
      用 Event 通知它退出，谁都不跨 task 去 __aexit__。
    """

    def __init__(self, cwd: Path | None = None):
        self.cwd = cwd
        self._sessions: dict[str, Any] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None   # 会话所在的循环（第一次 get 时记下）
        self._scratch_existed = cwd is not None and (Path(cwd) / ".playwright-mcp").exists()

    async def get(self, name: str, conn: dict):
        self._loop = asyncio.get_running_loop()
        async with self._lock:
            if name in self._sessions:
                return self._sessions[name]
            ready: asyncio.Future = asyncio.get_running_loop().create_future()

            async def hold():
                try:
                    async with create_session(conn) as s:
                        await s.initialize()
                        ready.set_result(s)
                        await self._stop.wait()
                except BaseException as e:  # noqa: BLE001 —— 起不来的异常类型很杂（ExceptionGroup 等）
                    if not ready.done():
                        ready.set_exception(e)
                    elif not isinstance(e, asyncio.CancelledError):
                        logger.warning(f"general: MCP {name} 长会话异常退出：{type(e).__name__}: {e}")
                finally:
                    self._sessions.pop(name, None)

            self._tasks[name] = asyncio.create_task(hold(), name=f"mcp-session-{name}")
            s = await asyncio.wait_for(ready, connect_timeout())
            self._sessions[name] = s
            return s

    async def aclose(self) -> None:
        """可以重复调；每次都等到所有会话真正退出（进程关掉）才返回。"""
        self._stop.set()
        tasks = [t for t in self._tasks.values() if not t.done()]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=10)
            for t in pending:          # 进程卡住不退：硬取消，stdio_client 会 kill 子进程
                t.cancel()
        self._clean_scratch()

    def _clean_scratch(self) -> None:
        """Playwright 把自动命名的产物（每次打开页面的快照 .yml、没给文件名的截图）写到 cwd/.playwright-mcp/
        （10-19 真机：任务结束后留在用户文件夹里，还是个隐藏目录，用户看不到）。
        这些都是中间产物；明确起了名字的截图 Playwright 会存到工作目录根下，不在这里 → 整个目录删掉。
        任务前就有这个目录的不动。"""
        if self.cwd is None or self._scratch_existed:
            return
        d = Path(self.cwd) / ".playwright-mcp"
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)

    def close(self) -> None:
        """同步入口（handle.close 是同步的），哪个线程调都行：关闭任务排回会话所在的事件循环。

        ★ 设置页改配置 → drop_all → _close 可能跑在 FastAPI 的线程池里（同步路由），那里没有事件循环；
          会话的 task / Event 属于 uvicorn 的主循环，不能在别的循环里碰。
        """
        loop = self._loop
        if loop is None or loop.is_closed() or not any(not t.done() for t in self._tasks.values()):
            return

        def start():
            self._closing = loop.create_task(self.aclose())   # 留引用，免得关闭任务被 GC 掉

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            start()
        else:
            loop.call_soon_threadsafe(start)


@dataclass
class McpToolset:
    tools: list[BaseTool] = field(default_factory=list)
    risk: dict[str, str] = field(default_factory=dict)          # 前缀名 → risk
    approvals: dict[str, dict] = field(default_factory=dict)    # 给 interrupt_on
    servers: list[str] = field(default_factory=list)            # 加载成功的 server
    unavailable: list[dict] = field(default_factory=list)       # [{name, error}]
    dirs: dict[str, list[str]] = field(default_factory=dict)    # server → 这台机器上展开出的目录参数
    sessions: McpSessions | None = None                         # 有状态 server 的长会话（没有就是 None）
    stateful: set[str] = field(default_factory=set)             # 走长会话的 server 名

    def close(self) -> None:
        if self.sessions is not None:
            self.sessions.close()


def connection_for(entry: dict) -> dict:
    """注册表条目 → adapters 连接配置。凭证现从环境取（只在 .env 里）。"""
    if entry.get("transport", "stdio") == "stdio":
        conn = {"transport": "stdio", "command": entry["command"], "args": expand_args(entry.get("args") or [])}
        keys = entry.get("env_keys") or []
        if keys:
            # 传了 env 就不再继承父进程环境（mcp stdio_client 行为），PATH 等要补上
            from mcp.client.stdio import get_default_environment
            conn["env"] = {**get_default_environment(), **{k: os.environ.get(k, "") for k in keys}}
        return conn
    headers = {h: os.environ.get(k, "") for h, k in (entry.get("headers") or {}).items()}
    return {"transport": "sse" if entry["transport"] == "sse" else "streamable_http",
            "url": entry["url"], "headers": headers}


def registry_risk(entries: list[dict]) -> dict[str, str]:
    return {f"{e['name']}_{t['name']}": t.get("risk", "unknown")
            for e in entries for t in e.get("tools") or []}


def _bind_session(t: BaseTool, name: str, conn: dict, pool: McpSessions) -> BaseTool:
    """把 adapters 转好的工具改成走长会话：参数 schema、描述、返回格式都不变，只换执行。"""
    raw = t.name.removeprefix(f"{name}_")

    async def call(**kwargs):
        from langchain_mcp_adapters.tools import _convert_call_tool_result
        s = await pool.get(name, conn)
        res = await s.call_tool(raw, kwargs)
        return _convert_call_tool_result(res)

    return StructuredTool(name=t.name, description=t.description, args_schema=t.args_schema,
                          coroutine=call, response_format=t.response_format, metadata=t.metadata)


async def load_mcp_toolset(entries: list[dict] | None = None, *, cwd: Path | None = None) -> McpToolset:
    """cwd：有状态 server 的进程工作目录（= 任务的工作目录）。"""
    if entries is None:
        entries = load_registry()
    enabled = [e for e in entries if e.get("enabled")]
    out = McpToolset()
    out.risk = registry_risk(enabled)

    def conn_of(e: dict) -> dict:
        conn = connection_for(e)
        if is_stateful(e) and cwd is not None and conn.get("transport") == "stdio":
            conn["cwd"] = str(cwd)
        return conn

    async def one(e: dict) -> tuple[dict, list[BaseTool] | None, str]:
        why = preflight(e)
        if why:
            return e, None, why
        client = MultiServerMCPClient({e["name"]: conn_of(e)}, tool_name_prefix=True)
        try:
            tools = await asyncio.wait_for(client.get_tools(server_name=e["name"]), connect_timeout())
            return e, tools, ""
        except asyncio.TimeoutError:
            return e, None, _t('general.mcp_tools.connection_exceeded_v_g_s', v1=connect_timeout())
        except Exception as ex:  # noqa: BLE001
            return e, None, f"{type(ex).__name__}: {ex}"[:300]

    for e, tools, err in await asyncio.gather(*(one(e) for e in enabled)):
        if tools is None:
            logger.warning(f"general: MCP {e['name']} 不可用，跳过：{err}")
            out.unavailable.append({"name": e["name"], "error": err})
            continue
        out.servers.append(e["name"])
        d = expanded_dirs(e.get("args") or [])
        if d:
            out.dirs[e["name"]] = d
        if is_stateful(e):
            out.stateful.add(e["name"])
            if out.sessions is None:
                out.sessions = McpSessions(cwd)
            conn = conn_of(e)
            tools = [_bind_session(t, e["name"], conn, out.sessions) for t in tools]
        for t in tools:
            # 坑 2：isError → ToolException，不兜住整个 agent 崩
            t.handle_tool_error = True
            r = out.risk.get(t.name)
            if r is None:
                r = out.risk[t.name] = "unknown"   # server 升级后新增、注册表里没有
                logger.warning(f"general: {t.name} 不在注册表里，按 unknown 处理（每次要确认）")
            if r in NEEDS_APPROVAL:
                out.approvals[t.name] = APPROVE_REJECT
            out.tools.append(t)
    return out


STATEFUL_NOTE = (_t('general.mcp_tools.this_is_a_browser_server_the_same_browser_is_retained'))


def skill_index(servers: list[str], dirs: dict[str, list[str]] | None = None,
                stateful: set[str] | None = None) -> str:
    """给 system prompt 的一行行指引：每个可用 server 的 SKILL.md 虚拟路径。

    dirs：启动参数里的占位符在这台机器上展开出的目录。SKILL.md 是验证时那台机器写的，
    里面的路径只是示例；**以这里为准**（10-15 真机：skill 里写着"只能访问 output/mcp_fs"，模型就拒绝写桌面）。
    """
    lines = []
    for n in servers:
        if skill_path(n).is_file():
            lines.append(_t('general.mcp_tools.v_skills_mcp_mcp_v_skill_md_tool_name_prefix', v1=n, v2=n, v3=n))
            if (dirs or {}).get(n):
                lines.append(_t('general.mcp_tools.locally_accessible_directories_authoritative_paths_in_skill_md_are_examples', v1=_t('analysis.text.list_separator').join(dirs[n])))
            if n in (stateful or set()):
                lines.append(STATEFUL_NOTE)
    return "\n".join(lines) or _t('general.mcp_tools.no_mcp_servers_currently_available')
