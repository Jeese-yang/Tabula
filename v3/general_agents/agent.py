"""通用子智能体组装（任务书 3.1；10-16 改为"选定目录"模式）。async 工厂：MCP 的 get_tools 是 async。"""
from __future__ import annotations

from v3.infra.i18n import t as _t

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from deepagents import create_deep_agent
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver

from . import config, memory
from .backends import SKILLS_PREFIX, WorkDirMiddleware, build_backend, cleanup_backend
from .code_check import make_check_code_tool
from .documents import make_read_document_tool
from .web_search import enabled as search_enabled
from .web_search import make_web_search_tool
from .gates import (REVIEWER, ApprovalMiddleware, GateMiddleware, GateState, ReviewerGuard, _ws_file,
                    make_gate_tools)
from ..mcp_studio.risk import TRIABLE
from .mcp_tools import APPROVE_REJECT, McpToolset, load_mcp_toolset, skill_index
from .prompts import REVIEWER_PROMPT, build_prompt

# 确认规则（10-17 用户定）：文件工具（读、搜、新建、改）都不确认；执行命令每次确认（删除、移动只能走它）。
# MCP 的写类 / unknown 工具照注册表每次确认。


@dataclass
class GeneralAgentHandle:
    agent: object
    gate: GateState
    toolset: McpToolset
    backend: object
    workspace: Path                      # 工作目录（用户选的文件夹，或默认的任务目录）
    thread_id: str
    shell: str
    approvals: dict = field(default_factory=dict)
    llm: object = None                   # 任务结束后提取记忆要用
    user_dir: bool = False               # True = 用户选的本机文件夹
    builtin_tools: list[str] = field(default_factory=list)   # 后端自带的工具名（read_document / check_code / web_search）
    system_prompt: str = ""              # 实际用的 system prompt（T13 verify 比对用）
    lesson_injected: list = field(default_factory=list)      # T13：注入过的工具经验（任务后算 hit / relapse）

    def needs_approval(self, tool: str) -> bool:
        return tool in self.approvals

    def close(self) -> None:
        # MCP 工具大多每次调用自开会话；有状态的 server（浏览器）有长会话，在这里关（mcp_tools 模块说明）
        self.toolset.close()
        cleanup_backend(self.backend)


def subagent_specs(model, root: Path, read_tools: list | None = None, *, doc_tool=None,
                   extra: list | None = None) -> list[dict]:
    """子智能体只有 reviewer。

    - deepagents 会给子智能体默认挂 write_file / edit_file / execute（且没有 HITL）→ ReviewerGuard 拦；
    - 不覆盖 general-purpose 的话，deepagents 会自动加一个带全部 MCP 工具、却不经过闸和确认的子智能体
      → 用同名 spec 覆盖掉（graph.py:240），GateMiddleware 再拦一道（只放行 reviewer）。
    评审和主智能体共用同一个工作目录，内置文件工具就能看到产物；只读 MCP 用来看工作目录外的东西。
    ★ read_document 也要给评审：交付物常是 xlsx / docx，原件常是 pdf，read_file 读不了
      （10-18 发票任务：评审员什么都没看到，只能写"均未逐项核实"）。
    """
    reviewer = {"name": REVIEWER, "model": model,
                "tools": [*([doc_tool] if doc_tool else []), *(extra or []), *(read_tools or [])],
                "description": _t('general.agent.pre_delivery_review_inspect_the_deliverables_and_the_original_request'),
                "system_prompt": REVIEWER_PROMPT, "middleware": [ReviewerGuard(), WorkDirMiddleware(root)]}
    disabled = {"name": "general-purpose", "model": model, "tools": [],
                "description": _t('general.agent.disabled_do_not_call'),
                "system_prompt": _t('general.agent.you_are_disabled_reply_only_disabled'), "middleware": [ReviewerGuard()]}
    return [reviewer, disabled]


async def create_general_agent(*, thread_id: str, base_url: str = "", api_key: str = "", model: str = "",
                               shell_backend: str | None = None, work_dir: str | Path | None = None,
                               checkpointer=None, emit: Callable[[dict], None] | None = None,
                               entries: list[dict] | None = None, llm=None,
                               session_id: str = "", search_fn=None) -> GeneralAgentHandle:
    """llm：离线测试传假模型；不传就用 base_url/api_key/model 建 ChatOpenAI。
    work_dir：用户选的文件夹（调用方先过 backends.check_work_dir）；不给就用任务自己的目录。
    session_id：前端会话 id，同一会话的前几轮会作为上下文注入（memory.py）。"""
    out = emit or (lambda e: None)
    shell = shell_backend or config.shell_backend()
    root = Path(work_dir).resolve() if work_dir else config.workspace_dir(thread_id).resolve()

    toolset = await load_mcp_toolset(entries, cwd=root)
    for u in toolset.unavailable:
        out({"type": "mcp_unavailable", **u})

    approvals = dict(toolset.approvals)
    if shell != "off":
        approvals["execute"] = APPROVE_REJECT

    backend = build_backend(shell, root, thread_id=thread_id)
    gate = GateState()
    if llm is None:
        # ★ profile：deepagents 的任务内压缩（SummarizationMiddleware）按 max_input_tokens 的 85% 触发；
        #   ChatOpenAI 对 deepseek / qwen 这类模型名没有 profile → 退到"17 万 token 才压"，DeepSeek 64K 早就爆了。
        llm = ChatOpenAI(base_url=base_url or None, api_key=api_key, model=model, temperature=0,
                         timeout=120, max_retries=2, profile={"max_input_tokens": memory.model_context()})
    mem_note: str | None = None
    extra_tools = []
    if memory.enabled():
        mem_note = await memory.prompt_block(session_id=session_id, servers=toolset.servers, llm=llm)
        extra_tools.append(memory.make_remember_tool(thread_id))
    doc_tool = make_read_document_tool(root, _ws_file)
    check_tool = make_check_code_tool(root, _ws_file)
    # 没配 TAVILY_API_KEY 也挂：调用时回"去配置中心配"，不报错（web_search 模块说明）
    search_tool = make_web_search_tool(search_fn)
    builtin = [doc_tool, check_tool, search_tool]
    # T13：经验知识库的工具经验（classic / 空库 → ""，prompt 逐字节不变）
    from ..lesson_wiki.general import prompt_section
    wiki_note, wiki_injected = prompt_section(toolset.servers)
    prompt = build_prompt(shell=shell, root=root.as_posix(),
                          mcp_index=skill_index(toolset.servers, toolset.dirs, toolset.stateful),
                          memory=mem_note, search_on=bool(search_fn) or search_enabled())
    if wiki_note:
        prompt += "\n\n" + wiki_note
    agent = create_deep_agent(
        model=llm,
        tools=[*builtin, *toolset.tools, *make_gate_tools(gate, root, emit=out), *extra_tools],
        system_prompt=prompt,
        skills=[f"{SKILLS_PREFIX}mcp/", f"{SKILLS_PREFIX}general/"],
        subagents=subagent_specs(llm, root, [t for t in toolset.tools if toolset.risk.get(t.name) in TRIABLE],
                                 doc_tool=doc_tool, extra=[check_tool, search_tool]),
        backend=backend,
        # Gate 在外：所有调用（含被 WorkDir 拒掉的越界路径）都进账本
        # 确认不用 deepagents 自带的 interrupt_on：换成 ApprovalMiddleware（拒绝过的工具不再问）
        middleware=[GateMiddleware(gate, needs_approval=lambda n: n in approvals, emit=out), WorkDirMiddleware(root),
                    ApprovalMiddleware(approvals, gate, emit=out)],
        checkpointer=checkpointer or MemorySaver(),
    )
    return GeneralAgentHandle(agent=agent, gate=gate, toolset=toolset, backend=backend, workspace=root,
                              thread_id=thread_id, shell=shell, approvals=approvals, llm=llm,
                              user_dir=bool(work_dir), builtin_tools=[t.name for t in builtin],
                              system_prompt=prompt, lesson_injected=wiki_injected)
