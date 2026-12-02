"""离线自测用的假 MCP server（stdio）。按命令行第一个参数切换形态：

  normal     带 annotations 的读工具 / 无 annotations 的 get_* / 写工具 / 总报错的读工具 / 有参读工具
  allfail    只有一个总报错的读工具
  writeonly  只有写工具
  empty      空返回的读工具
  v3         normal 去掉 list_notes、加 search_notes（测 diff）
  stateful   状态存在进程里（像浏览器），测通用助手的长会话

跑法：python v3/mcp_studio/_fake_server.py normal
（用文件路径跑而不是 -m：stdio 子进程的 cwd 不一定是仓库根）
"""
from __future__ import annotations

import sys

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

MODE = sys.argv[1] if len(sys.argv) > 1 else "normal"
RO = ToolAnnotations(readOnlyHint=True)
mcp = FastMCP("fake")
NOTES = {"a": "第一条笔记", "b": "第二条笔记"}

if MODE in ("normal", "v3"):
    @mcp.tool(annotations=RO)
    def server_info() -> str:
        """返回 server 信息和可用的笔记 ID。"""
        return "fake server v1; note ids: " + ", ".join(NOTES)

    @mcp.tool()
    def get_note(note_id: str) -> str:
        """按 ID 读一条笔记（没有 annotations，按名字判为只读）。"""
        if note_id not in NOTES:
            raise ValueError(f"note {note_id} not found")
        return NOTES[note_id]

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
    def delete_note(note_id: str) -> str:
        """删除笔记。"""
        raise RuntimeError("注册时绝不应该试调写类工具")

    @mcp.tool()
    def frobnicate(x: int) -> str:
        """名字看不出读写。"""
        raise RuntimeError("unknown 工具不应被试调")

    @mcp.tool(annotations=RO)
    def broken_status() -> str:
        """总是报错的只读工具。"""
        raise RuntimeError("backend down")

if MODE == "normal":
    @mcp.tool(annotations=RO)
    def list_notes() -> str:
        """列出全部笔记 ID。"""
        return "\n".join(NOTES)

if MODE == "v3":
    @mcp.tool(annotations=RO)
    def search_notes(keyword: str) -> str:
        """按关键字搜笔记。"""
        return "\n".join(k for k, v in NOTES.items() if keyword in v) or "无"

if MODE == "allfail":
    @mcp.tool(annotations=RO)
    def broken_status() -> str:  # noqa: F811
        """总是报错。"""
        raise RuntimeError("backend down")

if MODE == "writeonly":
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def push_all() -> str:
        """推送。"""
        raise RuntimeError("不应被试调")

if MODE == "empty":
    @mcp.tool(annotations=RO)
    def ping() -> str:
        """返回空串。"""
        return ""

if MODE == "stateful":
    # 像浏览器：状态存在进程里。每次调用新开进程的话 where_am_i 永远是 about:blank
    import os as _os
    STATE = {"url": "about:blank"}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def browser_navigate(url: str) -> str:
        """打开网页。"""
        STATE["url"] = url
        return f"opened {url}"

    @mcp.tool(annotations=RO)
    def where_am_i() -> str:
        """当前页面 + 进程号 + 工作目录。"""
        return f"url={STATE['url']} pid={_os.getpid()} cwd={_os.getcwd()}"


if __name__ == "__main__":
    mcp.run("stdio")
