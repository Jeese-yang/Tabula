"""A4 joint acceptance through real FastAPI /route, /mining/model/{thread_id}, and /lessons/* endpoints.

Uses isolated temporary storage, a synthetic Excel workbook, real CatBoost CPU fitting via a
local sandbox adapter, and offline deterministic LLM/router stubs (zero external API calls).
"""
from __future__ import annotations

from contextlib import chdir
import gc
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from v3.agents import memory_agent, stage_agent
from v3.ann_predict import registry
from v3.graph.supervisor import create_supervisor_agent
from v3.infra.i18n import reset_cache
from v3.lesson_wiki import http as H
from v3.lesson_wiki import store as S
from v3.ann_agents.agents import mining_insight_agent, mining_memory, mining_planning_agent
from v3.ann_agents.graph import trainer_graph
from v3.ann_agents.trajectory_report import render_trajectory_markdown
from v3.tests.ann_agents.verify_catboost_optimization import agent_returning_skill_example
from v3.tests.ann_agents.verify_training_rounds import LocalSandbox
from v3.tests.ann_agents.verify_trajectory_report import _extract_table

HAN = re.compile(r"[\u3400-\u9fff]")


class RouteLocalSandbox(LocalSandbox):
    def __init__(self, root: Path):
        super().__init__(root)
        self.sandboxes: list[str] = []

    def create_sandbox(self, thread_id: str, with_ml: bool = True) -> str:
        sid = f"local-{thread_id[:8]}"
        self.sandboxes.append(sid)
        return sid

    def cleanup(self) -> None:
        return None


def _make_workbook_bytes(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    n = 180
    units = rng.integers(1, 20, n).astype(float)
    price = rng.uniform(20.0, 30.0, n)
    region = rng.choice(["north", "south", "east"], n)
    bonus = np.where(region == "north", 30.0, np.where(region == "south", -15.0, 5.0))
    sales = units * price + bonus + rng.normal(0.0, 25.0, n)
    buf = BytesIO()
    pd.DataFrame({"units": units, "price": price, "region": region, "sales": sales}).to_excel(buf, index=False)
    return buf.getvalue()


def _parse_sse(text: str) -> list[dict]:
    events: list[dict] = []
    cur = "message"
    for line in text.splitlines():
        if line.startswith("event:"):
            cur = line[6:].strip()
        elif line.startswith("data:"):
            try:
                payload = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append({"_event": cur, **payload})
    return events


@unittest.skipUnless(find_spec("catboost"), "CatBoost is not installed in the test environment")
class A4RouteAcceptanceTests(unittest.TestCase):
    def test_route_task_a_to_task_b_report_and_lessons_endpoints_bilingual(self):
        import dotenv
        from v3 import log_config

        with (
            patch.object(dotenv, "load_dotenv", return_value=False),
            patch.object(log_config, "setup_logging", lambda: None),
        ):
            from v3 import main as v3_main

        skills_dir = str(Path(__file__).resolve().parents[2] / "skills")
        for lang, expected_header, badge in (
            ("zh", ["轮次", "指标", "动作", "判断原因"], "交付最佳轮"),
            ("en", ["Round", "Metric", "Action", "Rationale"], "Best delivered round"),
        ):
            with self.subTest(lang=lang), TemporaryDirectory() as tmp, chdir(tmp):
                root = Path(tmp).resolve()
                lessons = root / "memory" / "lessons"
                entries = root / "memory" / "entries"
                db = lessons.parent / S.DB_NAME
                sandbox = RouteLocalSandbox(root)

                def fake_router(msg, has_file=False, profile=None):
                    return {
                        "intent": "mining",
                        "cleaned_query": msg,
                        "target_column": "sales",
                        "confidence": 0.99,
                        "needs_clarify": False,
                        "clarify_question": "",
                        "reasoning": "User requested CatBoost regression modeling.",
                    }

                class _InsightFallbackLLM:
                    def __init__(self, *a, **k):
                        pass

                    def with_structured_output(self, *a, **k):
                        return self

                    def invoke(self, *a, **k):
                        raise RuntimeError("use deterministic rule-based insight")

                env_base = {
                    "APP_LANG": lang,
                    "LESSON_ENGINE": "wiki",
                    "EMBEDDING_ENABLED": "false",
                    "SKILLS_DIR": skills_dir,
                    "OPTIMIZE_MIN_DELTA": "0.001",
                    "MAX_OPTIMIZE_ITERATION": "2",
                    "MAX_MINING_GLOBAL_ITERATION": "3",
                    "OPTIMIZE_STALL_PATIENCE": "2",
                    "MINING_PASS_THRESHOLD": "0.9999",
                    "API_KEY": "",  # ensure refine background thread does not call external LLM
                }
                with (
                    patch.dict(os.environ, env_base, clear=False),
                    patch.object(memory_agent, "LESSONS_DIR", lessons),
                    patch.multiple(mining_memory, LESSONS_DIR=lessons, ENTRIES_DIR=entries),
                    patch.multiple(H, _LESSON_DIR=lessons, _DB_PATH=db),
                    patch.multiple(registry, MODELS_DIR=root / "models", REGISTRY_FILE=root / "registry.json"),
                    patch.object(trainer_graph, "DaytonaSandboxManager", return_value=sandbox),
                    patch.object(mining_insight_agent, "ChatOpenAI", _InsightFallbackLLM),
                    patch.object(stage_agent, "create_deep_agent", side_effect=agent_returning_skill_example),
                    patch.object(stage_agent, "ChatOpenAI"),
                    patch.object(v3_main, "missing_model_keys", return_value=[]),
                ):
                    reset_cache()
                    ann_graph = trainer_graph.create_ann_trainer_agent("http://offline", "fake", "fake")
                    supervisor = create_supervisor_agent(
                        router=fake_router,
                        analysis_agent=None,
                        ann_trainer_agent=ann_graph,
                    )
                    with patch.object(v3_main, "main_agent", supervisor), patch.object(
                        v3_main, "ann_trainer_agent", ann_graph
                    ):
                        from sse_starlette.sse import AppStatus
                        AppStatus.should_exit_event = None
                        client = TestClient(v3_main.app)
                        try:
                            # ---- Task A: executes baseline + 2 optimization rounds -> writes snapshot ----
                            msg_a = (
                                "请训练 CatBoost 回归模型预测 sales"
                                if lang == "zh"
                                else "Train a CatBoost regression model to predict sales"
                            )
                            wb_a = _make_workbook_bytes(seed=42)
                            resp_a = client.post(
                                "/route",
                                data={"message": msg_a, "target_column": "sales"},
                                files={"file": ("sales.xlsx", wb_a)},
                            )
                            self.assertEqual(resp_a.status_code, 200, resp_a.text[:500])
                            events_a = _parse_sse(resp_a.text)
                            tid_a = next(e["thread_id"] for e in events_a if e.get("thread_id"))

                            # Check GET /mining/model/{thread_id_a} matches report.md & renders 4-column table
                            model_a = client.get(f"/mining/model/{tid_a}")
                            self.assertEqual(model_a.status_code, 200, model_a.text)
                            payload_a = model_a.json()
                            report_a = payload_a["report"]
                            file_report_a = (root / "output" / tid_a / "model" / "report.md").read_text(encoding="utf-8")
                            self.assertEqual(report_a, file_report_a)
                            hdr_a, rows_a = _extract_table(report_a)
                            self.assertEqual(hdr_a, expected_header)
                            self.assertEqual(len(rows_a), 2, report_a)
                            self.assertEqual(report_a.count(badge), 1, report_a)
                            if lang == "en":
                                self.assertIsNone(HAN.search(report_a), report_a)

                            manifest_a = json.loads(
                                (root / "output" / tid_a / "model" / "training_manifest.json").read_text(encoding="utf-8")
                            )

                            # Check GET /lessons/graph & GET /lessons/pattern/{id}
                            graph_resp = client.get("/lessons/graph", params={"intent": "mining"})
                            self.assertEqual(graph_resp.status_code, 200)
                            graph_data = graph_resp.json()
                            snap_node = next(
                                (n for n in graph_data["nodes"]
                                 if n.get("type") == "pattern" and "snapshot:catboost" in n.get("label", "")),
                                None,
                            )
                            self.assertIsNotNone(snap_node, graph_data["nodes"])
                            self.assertNotIn("| --- |", json.dumps(graph_data["nodes"], ensure_ascii=False))

                            detail_resp = client.get(f"/lessons/pattern/{snap_node['id']}")
                            self.assertEqual(detail_resp.status_code, 200)
                            detail_data = detail_resp.json()
                            self.assertIsNotNone(detail_data["trajectory"])
                            self.assertEqual(
                                detail_data["trajectory_markdown"],
                                render_trajectory_markdown(detail_data["trajectory"], include_heading=False),
                            )
                            self.assertIn(detail_data["trajectory_markdown"], report_a)
                            det_hdr, det_rows = _extract_table(detail_data["trajectory_markdown"])
                            self.assertEqual(det_hdr, expected_header)
                            self.assertEqual(len(det_rows), 2)
                            if lang == "en":
                                self.assertIsNone(HAN.search(detail_data["trajectory_markdown"]),
                                                  detail_data["trajectory_markdown"])

                            # Non-snapshot pattern returns trajectory_markdown=None
                            other_node = next(
                                (n for n in graph_data["nodes"]
                                 if n.get("type") == "pattern" and n["id"] != snap_node["id"]),
                                None,
                            )
                            self.assertIsNotNone(other_node, graph_data["nodes"])
                            other_detail = client.get(f"/lessons/pattern/{other_node['id']}").json()
                            self.assertIsNone(other_detail.get("trajectory_markdown"))
                            self.assertIsNone(other_detail.get("trajectory"))

                            # ---- Task B: passes on baseline round 0, borrows Task A's delivered plan ----
                            AppStatus.should_exit_event = None
                            with patch.dict(os.environ, {"MINING_PASS_THRESHOLD": "0.10"}):
                                wb_b = _make_workbook_bytes(seed=99)
                                resp_b = client.post(
                                    "/route",
                                    data={"message": msg_a, "target_column": "sales"},
                                    files={"file": ("sales_next.xlsx", wb_b)},
                                )
                            self.assertEqual(resp_b.status_code, 200, resp_b.text[:500])
                            events_b = _parse_sse(resp_b.text)
                            tid_b = next(e["thread_id"] for e in events_b if e.get("thread_id"))
                            self.assertNotEqual(tid_b, tid_a)

                            model_b = client.get(f"/mining/model/{tid_b}")
                            self.assertEqual(model_b.status_code, 200)
                            report_b = model_b.json()["report"]
                            # Baseline passed -> NO trajectory table, but baseline_source IS shown
                            self.assertEqual(_extract_table(report_b), ([], []))
                            self.assertIn(tid_a, report_b)
                            if lang == "en":
                                self.assertIsNone(HAN.search(report_b), report_b)

                            # Actual executed round-0 manifest proves Task A's winning parameters took effect!
                            manifest_b = json.loads(
                                (root / "output" / tid_b / "model" / "training_manifest.json").read_text(encoding="utf-8")
                            )
                            for key in ("iterations", "learning_rate", "depth", "l2_leaf_reg"):
                                self.assertEqual(manifest_b["plan"][key], manifest_a["plan"][key], key)
                            self.assertNotIn("baseline_source", manifest_b["plan"])

                            # Persisted Task B entry records baseline_source traceability
                            entry_b_files = list(entries.glob(f"*/ann_{tid_b}.json"))
                            self.assertEqual(len(entry_b_files), 1)
                            entry_b = json.loads(entry_b_files[0].read_text(encoding="utf-8"))
                            bs_b = entry_b["training_trajectory"]["baseline_source"]
                            self.assertEqual(bs_b["source_thread_id"], tid_a)
                            self.assertEqual(bs_b["match_tier"], "same_schema")
                            self.assertTrue(bs_b["adopted_fields"])

                            # Task B executed 0 optimization rounds -> still only 1 trajectory snapshot in L1
                            from v3.tools.lesson_meta import iter_lesson_records
                            snaps = [r for r in iter_lesson_records(lessons, intent="mining")
                                     if r.get("stage") == "trajectory_snapshot"]
                            self.assertEqual(len(snaps), 1)
                            self.assertEqual(snaps[0]["thread_id"], tid_a)
                        finally:
                            client.close()
                            gc.collect()


if __name__ == "__main__":
    unittest.main()
