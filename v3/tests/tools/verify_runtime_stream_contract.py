"""Real LangGraph stream regression, no main startup, credentials or production data.

Execute the actual /route function extracted from main.py to avoid its startup
side effects. Nodes are deterministic; stream formats/checkpoints are real.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import traceback
from typing import TypedDict
import unittest
import uuid
from unittest.mock import Mock

from fastapi import File, Form, UploadFile
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt
from sse_starlette.sse import EventSourceResponse
from v3.infra.i18n import t

V3 = Path(__file__).resolve().parents[2]


class State(TypedDict, total=False):
    thread_id: str
    answer: str


def child_graph(pauses=False):
    def work(state):
        if pauses:
            answer = interrupt({"question": "Continue?"})
        else:
            answer = "yes"
        get_stream_writer()({"type": "progress", "message": "Child reached", "answer": answer})
        return {"answer": answer}
    g = StateGraph(State)
    g.add_node("work", work)
    g.add_edge(START, "work")
    g.add_edge("work", END)
    return g.compile(checkpointer=MemorySaver())


def endpoint_namespace(agent, child):
    tree = ast.parse((V3 / "main.py").read_text(encoding="utf-8"))
    selected = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name in {"_chunk_to_sse", "route_request"}]
    for n in selected:
        n.decorator_list = []
    ns = dict(__name__="v3.main", __package__="v3", json=json, os=os, uuid=uuid,
              traceback=traceback, File=File, Form=Form, UploadFile=UploadFile,
              HumanMessage=HumanMessage, EventSourceResponse=EventSourceResponse,
              main_agent=agent, _main_agent_build_error="", _THREAD_INTENT={},
              _ROUTE_SSE_EVENTS={"interrupt", "route_decision", "progress", "error", "think"},
              missing_model_keys=lambda: [], _resumable_agent=lambda intent: agent if intent == "__route__" else child,
              logger=Mock(), _t=t)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(V3 / "main.py"), "exec"), ns)
    return ns


async def events(ns, **kwargs):
    response = await ns["route_request"](message="Analyze", file=None, target_column="", thread_id="", resume_value="", **kwargs)
    return [(e["event"], json.loads(e["data"])) async for e in response.body_iterator]


class RuntimeContract(unittest.IsolatedAsyncioTestCase):
    async def test_installed_protocol_reproduces_original_failure(self):
        g = child_graph()
        old = [c async for c in g.astream({}, {"configurable": {"thread_id": "old"}}, stream_mode=["custom", "updates"], version="v3")]
        self.assertIsInstance(old[0], tuple)
        with self.assertRaisesRegex(TypeError, "tuple indices"):
            old[0]["type"]
        new = [c async for c in g.astream({}, {"configurable": {"thread_id": "new"}}, stream_mode=["custom", "updates"], version="v2")]
        self.assertTrue(all(isinstance(c, dict) and "data" in c and "type" in c for c in new))

    async def test_real_supervisor_route_and_child_resume(self):
        from v3.graph.supervisor import create_supervisor_agent
        child = child_graph(pauses=True)
        def router(*args, **kwargs):
            return dict(intent="analysis", cleaned_query="Analyze", target_column="", confidence=1,
                        needs_clarify=False, clarify_question="", reasoning="")
        parent = create_supervisor_agent(router, child, None)
        ns = endpoint_namespace(parent, child)
        # Route without an upload normally asks for a file; pass an in-memory
        # profile through a parent wrapper without invoking file upload/storage.
        class WithFile:
            def astream(self, state, **kw):
                return parent.astream({**state, "has_file": True, "file_path": "offline.xlsx", "file_name": "offline.xlsx"}, **kw)
        ns["main_agent"] = WithFile()
        first = await events(ns)
        self.assertFalse([x for x in first if x[0] == "error"], first)
        self.assertTrue(any(e == "route_decision" for e, _ in first))
        tid = first[0][1]["thread_id"]
        self.assertEqual(ns["_THREAD_INTENT"][tid], "analysis")
        response = await ns["route_request"](message="", file=None, target_column="", thread_id=tid, resume_value='"approved"')
        resumed = [(e["event"], json.loads(e["data"])) async for e in response.body_iterator]
        self.assertFalse([x for x in resumed if x[0] == "error"], resumed)
        self.assertTrue(any(d.get("answer") == "approved" for _, d in resumed))
        self.assertNotIn(tid, ns["_THREAD_INTENT"])

    async def test_route_exception_has_traceback_in_log(self):
        class Broken:
            async def astream(self, *args, **kwargs):
                raise RuntimeError("offline failure")
                yield
        ns = endpoint_namespace(Broken(), None)
        result = await events(ns)
        self.assertTrue(any(e == "error" and d["error"] == "offline failure" for e, d in result))
        args = ns["logger"].error.call_args.args
        self.assertIn("Traceback", args[-1])
        self.assertIn("offline failure", args[-1])

    async def test_all_four_supervisor_subagents_forward_events(self):
        from v3.graph.supervisor import create_supervisor_agent
        for intent in ("analysis", "mining", "predict", "script"):
            with self.subTest(intent=intent):
                child = child_graph()
                def router(*args, **kwargs):
                    return dict(intent=intent, cleaned_query="offline task", target_column="target", confidence=1,
                                needs_clarify=False, clarify_question="", reasoning="")
                parent = create_supervisor_agent(router, child, child, predict_agent=child, script_agent=child)
                ns = endpoint_namespace(parent, child)
                class WithFile:
                    def astream(self, state, **kw):
                        return parent.astream({**state, "has_file": True, "file_path": "offline.xlsx", "file_name": "offline.xlsx"}, **kw)
                ns["main_agent"] = WithFile()
                result = await events(ns)
                self.assertFalse([d for e, d in result if e == "error"], result)
                self.assertTrue(any(d.get("message") == "Child reached" for _, d in result), result)

    async def test_resume_exception_logged(self):
        class Broken:
            async def astream(self, *args, **kwargs):
                raise RuntimeError("offline resume failure")
                yield
        ns = endpoint_namespace(None, Broken())
        ns["main_agent"] = object()
        ns["_THREAD_INTENT"]["offline"] = "analysis"
        response = await ns["route_request"](message="", file=None, target_column="", thread_id="offline", resume_value='"yes"')
        result = [(e["event"], json.loads(e["data"])) async for e in response.body_iterator]
        self.assertTrue(any(d.get("error") == "offline resume failure" for _, d in result))
        self.assertTrue(any("Traceback" in str(c.args[-1]) for c in ns["logger"].error.call_args_list))

    def test_active_astream_versions_supported(self):
        count = 0
        for p in V3.rglob("*.py"):
            if set(p.relative_to(V3).parts) & {"docs_开发日志", "11月新的开发日志", "tools", "__pycache__"}:
                continue
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in {"stream", "astream"}:
                    for k in n.keywords:
                        if k.arg == "version" and isinstance(k.value, ast.Constant):
                            self.assertIn(k.value.value, {"v1", "v2"}, str(p))
                            count += 1
        self.assertGreaterEqual(count, 9)

    async def test_message_stream_uses_data_envelope(self):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel
        model = FakeListChatModel(responses=["offline code"])
        async def generate(state):
            await model.ainvoke("Generate")
            return {"answer": "done"}
        g = StateGraph(State)
        g.add_node("generate", generate)
        g.add_edge(START, "generate")
        g.add_edge("generate", END)
        chunks = [c async for c in g.compile().astream({}, stream_mode=["messages"], version="v2")]
        self.assertTrue(chunks)
        self.assertEqual("".join(c["data"][0].content for c in chunks), "offline code")

    def test_training_codegen_collects_real_sync_message_stream(self):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel
        from langgraph.graph import MessagesState
        from v3.ann_agents.agents.train_codegen import _stream_agent_code
        model = FakeListChatModel(responses=["print(42)"])
        g = StateGraph(MessagesState)
        g.add_node("generate", lambda state: {"messages": [model.invoke(state["messages"])]})
        g.add_edge(START, "generate")
        g.add_edge("generate", END)
        emitted = []
        code = _stream_agent_code(g.compile(), "Generate", "train", emitted.append)
        self.assertIn("print(42)", code)

    def test_route_heartbeat_language(self):
        from unittest.mock import patch
        ns = endpoint_namespace(None, None)
        for lang, expected in (("zh", "完成"), ("en", "Completed")):
            with patch.dict(os.environ, APP_LANG=lang):
                _, data = ns["_chunk_to_sse"]({"type": "updates", "data": {"route": {}}})
                self.assertEqual(data["status"], expected)

    def test_general_english_delivery_and_reviewer_contract(self):
        from unittest.mock import patch
        from v3.general_agents.prompts import load_prompt
        with patch.dict(os.environ, APP_LANG="en"):
            prompt = load_prompt("assistant")
            reviewer = load_prompt("assistant", "reviewer")
        self.assertIn("submit_deliverable.summary", prompt)
        self.assertIn("worksheet names", prompt)
        self.assertIn("Preserve source values", prompt)
        self.assertIn("Write review concerns in English", reviewer)


if __name__ == "__main__":
    unittest.main(verbosity=2)
