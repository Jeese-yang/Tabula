"""S1 acceptance checks: training report trajectory table, bilingual copy, and API parity."""
from __future__ import annotations

import asyncio
from contextlib import chdir
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from v3.ann_agents.agents import mining_memory
from v3.ann_agents.trajectory_report import actual_optimization_rounds, render_trajectory_markdown
from v3.infra.i18n import reset_cache

HAN = re.compile(r"[\u3400-\u9fff]")


def _split_gfm_row(line: str) -> list[str]:
    """Split one GFM table row into cells without splitting on escaped pipes."""
    stripped = line.strip()
    assert stripped.startswith("|") and stripped.endswith("|"), f"not a GFM row: {line!r}"
    inner = stripped[1:-1]
    parts = re.split(r"(?<!\\)\|", inner)
    return [cell.strip() for cell in parts]


def _extract_table(markdown: str) -> tuple[list[str], list[list[str]]]:
    """Return (header_cells, data_rows) from the first GFM table in markdown."""
    lines = markdown.splitlines()
    for idx, line in enumerate(lines):
        if line.strip().startswith("|") and idx + 1 < len(lines) and "---" in lines[idx + 1]:
            header = _split_gfm_row(line)
            rows = []
            cursor = idx + 2
            while cursor < len(lines) and lines[cursor].strip().startswith("|"):
                rows.append(_split_gfm_row(lines[cursor]))
                cursor += 1
            return header, rows
    return [], []


def _base_state(thread_id: str, trajectory: dict | None, *, optimize_iteration: int = 0) -> dict:
    state = {
        "thread_id": thread_id,
        "model_kind": "ann",
        "task_type": "binary_cls",
        "mining_insight": {"target_column": "target"},
        "training_plan": {
            "model_kind": "ann",
            "task_type": "binary_cls",
            "hidden_layers": [64, 32],
            "loss_function": "BCEWithLogitsLoss",
            "optimizer": "adam",
            "learning_rate": 0.001,
            "use_dropout": True,
            "dropout_p": 0.2,
            "use_batchnorm": True,
            "weight_decay": 0.0001,
        },
        "diagnostic_charts": {"loss_curve": "loss_curve.png"},
        "optimize_iteration": optimize_iteration,
    }
    if trajectory is not None:
        state["training_trajectory"] = trajectory
    return state


def _run_async(coro):
    """Run a coroutine directly when it does not suspend, avoiding unnecessary event-loop sockets."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    return asyncio.run(coro)


class TrajectoryReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import dotenv
        from v3 import log_config

        with (
            patch.object(dotenv, "load_dotenv", return_value=False),
            patch.object(log_config, "setup_logging", lambda: None),
        ):
            from v3 import main as v3_main
        cls._v3_main = v3_main
        cls._get_model_result = staticmethod(v3_main.get_model_result)
        has_route = any(
            getattr(route, "path", None) == "/mining/model/{thread_id}"
            and getattr(route, "endpoint", None) is v3_main.get_model_result
            for route in v3_main.app.routes
        )
        assert has_route, "GET /mining/model/{thread_id} is not bound to v3.main.get_model_result"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.root))

    def _write_and_fetch(self, lang: str, thread_id: str, state: dict, metrics: dict,
                         verdict: dict, *, max_opt_env: str | None = None) -> tuple[str, dict]:
        env = {"APP_LANG": lang}
        if max_opt_env is not None:
            env["MAX_OPTIMIZE_ITERATION"] = max_opt_env
        with patch.dict(os.environ, env, clear=False):
            reset_cache()
            local_dir = os.path.join("output", thread_id, "model")
            report_path = mining_memory._write_report(local_dir, state, metrics, verdict)
            file_text = Path(report_path).read_text(encoding="utf-8")
            api_payload = _run_async(self._get_model_result(thread_id))
            self.assertEqual(api_payload["report"], file_text)
            if lang == "en":
                self.assertIsNone(HAN.search(file_text), f"Chinese leaked in English report:\n{file_text}")
            return file_text, api_payload

    def test_case1_baseline_passes_with_unexecuted_suggestion(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6421},
                {"round": 1, "status": "planned", "actions": ["add_capacity"], "reason": "unexecuted suggestion"},
            ],
            "delivered_round": 0,
            "selection_reason": "highest_validation_score",
        }
        metrics = {"f1_macro": 0.6421, "val_metric_final": 0.6421}
        verdict = {"passed": True, "primary_metric_name": "f1_macro", "primary_metric_value": 0.6421,
                   "threshold": 0.6, "diagnosis": "ok", "diagnosis_evidence": "met threshold"}
        state = _base_state("s1-case1", trajectory, optimize_iteration=0)
        state["optimize_directive"] = {"recommended_actions": ["add_capacity"], "reason": "unused"}

        for lang, badge, rounds_marker in (
            ("zh", "交付最佳轮", "- 优化轮次：0（配置上限 3）"),
            ("en", "Best delivered round", "- Optimization rounds: 0 (configured limit: 3)"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case1-{lang}", state, metrics, verdict, max_opt_env="3")
                self.assertIn(rounds_marker, report)
                self.assertIn("f1_macro = 0.6421", report)
                self.assertEqual(report.count(badge), 1)
                header, rows = _extract_table(report)
                self.assertEqual(header, [])
                self.assertEqual(rows, [])
                self.assertNotIn("unexecuted suggestion", report)

    def test_case2_two_executed_rounds_under_limit_three_deliver_round_two(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6421},
                {"round": 1, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6720,
                 "actions": ["add_capacity"], "reason": "underfit on validation"},
                {"round": 2, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6894,
                 "actions": ["tune_lr"], "reason": "slow convergence"},
                {"round": 3, "status": "skipped", "actions": ["add_regularization"], "reason": "never ran"},
            ],
            "delivered_round": 2,
            "selection_reason": "highest_validation_score",
        }
        metrics = {"f1_macro": 0.6894, "val_metric_final": 0.6894}
        verdict = {"passed": True, "primary_metric_name": "f1_macro", "primary_metric_value": 0.6894,
                   "threshold": 0.68, "diagnosis": "ok", "diagnosis_evidence": "reached goal"}
        state = _base_state("s1-case2", trajectory, optimize_iteration=2)

        for lang, expected_header, badge, rounds_marker in (
            ("zh", ["轮次", "指标", "动作", "判断原因"], "交付最佳轮", "- 优化轮次：2（配置上限 3）"),
            ("en", ["Round", "Metric", "Action", "Rationale"], "Best delivered round",
             "- Optimization rounds: 2 (configured limit: 3)"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case2-{lang}", state, metrics, verdict, max_opt_env="3")
                self.assertIn(rounds_marker, report)
                header, rows = _extract_table(report)
                self.assertEqual(header, expected_header)
                self.assertEqual(len(rows), 2)
                self.assertLess(report.index("0.6421"), report.index(f"| {expected_header[0]}"))
                self.assertNotIn(badge, rows[0][0])
                self.assertIn(badge, rows[1][0])
                self.assertEqual(report.count(badge), 1)
                self.assertIn("0.6720", rows[0][1])
                self.assertIn("0.6894", rows[1][1])
                self.assertNotIn("never ran", report)

    def test_case3_failed_round_with_stale_score_and_code_retry_deliver_baseline(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.7200},
                # Upstream accidentally left a stale score on a failed round: must render Failed with no score.
                {"round": 1, "status": "failed", "metric_name": "f1_macro", "metric_value": 0.9912,
                 "actions": ["add_capacity"], "reason": "sandbox OOM", "error": "OOM"},
                # Duplicate round 2 represents same-round retry: only final succeeded attempt kept.
                {"round": 2, "status": "failed", "metric_name": "f1_macro", "metric_value": None,
                 "actions": ["tune_lr"], "reason": "syntax error first try"},
                {"round": 2, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6950,
                 "actions": ["tune_lr"], "reason": "lowered learning rate"},
            ],
            "delivered_round": 0,
            "selection_reason": "highest_validation_score",
        }
        metrics = {"f1_macro": 0.7200, "val_metric_final": 0.7200}
        verdict = {"passed": False, "primary_metric_name": "f1_macro", "primary_metric_value": 0.7200,
                   "threshold": 0.8, "diagnosis": "underfit", "diagnosis_evidence": "plateaued"}
        state = _base_state("s1-case3", trajectory, optimize_iteration=2)

        for lang, fail_word, badge, rounds_marker in (
            ("zh", "失败", "交付最佳轮", "- 优化轮次：2（配置上限 2）"),
            ("en", "Failed", "Best delivered round", "- Optimization rounds: 2 (configured limit: 2)"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case3-{lang}", state, metrics, verdict, max_opt_env="2")
                self.assertIn(rounds_marker, report)
                _, rows = _extract_table(report)
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0][1], fail_word)
                self.assertNotIn("0.9912", report)
                self.assertIn("0.6950", rows[1][1])
                self.assertNotIn("syntax error first try", report)
                self.assertEqual(report.count(badge), 1)
                self.assertLess(report.index(badge), report.index("| --- |"))

    def test_case4_limit_one_single_failed_round_still_renders_table(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "r2", "metric_value": 0.6100},
                {"round": 1, "status": "failed", "metric_name": "r2", "metric_value": None,
                 "actions": ["add_regularization"], "reason": "training timed out"},
            ],
            "delivered_round": 0,
            "selection_reason": "highest_validation_score",
        }
        metrics = {"r2": 0.6100, "val_metric_final": 0.6100}
        verdict = {"passed": False, "primary_metric_name": "r2", "primary_metric_value": 0.6100,
                   "threshold": 0.8, "diagnosis": "overfit", "diagnosis_evidence": "train/val gap"}
        state = _base_state("s1-case4", trajectory, optimize_iteration=1)
        state["task_type"] = "regression"

        for lang, fail_word, rounds_marker in (
            ("zh", "失败", "- 优化轮次：1（配置上限 1）"),
            ("en", "Failed", "- Optimization rounds: 1 (configured limit: 1)"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case4-{lang}", state, metrics, verdict, max_opt_env="1")
                self.assertIn(rounds_marker, report)
                _, rows = _extract_table(report)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][1], fail_word)
                self.assertIsNone(re.search(r"\d", rows[0][1]))

    def test_case5_pipe_in_action_and_newline_in_reason_bilingual(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6500},
                {"round": 1, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.7100,
                 "actions": ["lr=1e-3 | clip=1.0"], "reason": "line one\nline two\r\nline three"},
                {"round": 2, "status": "failed", "metric_name": "f1_macro", "metric_value": None,
                 "actions": ["moderate_class_weight", "escalate→feature"], "reason": "a | b\nnext"},
            ],
            "delivered_round": 1,
            "selection_reason": "highest_validation_score",
        }
        metrics = {"f1_macro": 0.7100, "val_metric_final": 0.7100}
        verdict = {"passed": False, "primary_metric_name": "f1_macro", "primary_metric_value": 0.7100,
                   "threshold": 0.8, "diagnosis": "imbalance", "diagnosis_evidence": "skewed"}
        state = _base_state("s1-case5", trajectory, optimize_iteration=2)

        for lang, expected_header, fail_word, badge in (
            ("zh", ["轮次", "指标", "动作", "判断原因"], "失败", "交付最佳轮"),
            ("en", ["Round", "Metric", "Action", "Rationale"], "Failed", "Best delivered round"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case5-{lang}", state, metrics, verdict, max_opt_env="3")
                header, rows = _extract_table(report)
                self.assertEqual(header, expected_header)
                self.assertEqual(len(rows), 2)
                for row in rows:
                    self.assertEqual(len(row), 4)
                self.assertIn(r"lr=1e-3 \| clip=1.0", rows[0][2])
                self.assertEqual(rows[0][3], "line one line two line three")
                self.assertIn(badge, rows[0][0])
                self.assertEqual(rows[1][1], fail_word)
                self.assertEqual(rows[1][3], r"a \| b next")
                self.assertEqual(report.count(badge), 1)

    def test_case6_legacy_state_without_trajectory_has_no_empty_table(self):
        metrics = {"f1_macro": 0.7500, "val_metric_final": 0.7500}
        verdict = {"passed": False, "primary_metric_name": "f1_macro", "primary_metric_value": 0.7500,
                   "threshold": 0.8, "diagnosis": "underfit", "diagnosis_evidence": "legacy"}
        state = _base_state("s1-case6", None, optimize_iteration=1)

        for lang, heading in (("zh", "## 优化动作轨迹"), ("en", "## Optimization trajectory")):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"case6-{lang}", state, metrics, verdict)
                self.assertNotIn(heading, report)
                self.assertIn("f1_macro: 0.7500", report)
                header, rows = _extract_table(report)
                self.assertEqual(header, [])
                self.assertEqual(rows, [])

    def test_unconfirmed_delivered_round_omits_badge_and_adds_note(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6200},
                {"round": 1, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6600,
                 "actions": ["tune_lr"], "reason": "adjust step size"},
            ],
            "delivered_round": None,
            "selection_reason": "unconfirmed",
        }
        metrics = {"f1_macro": 0.6600, "val_metric_final": 0.6600}
        verdict = {"passed": False, "primary_metric_name": "f1_macro", "primary_metric_value": 0.6600,
                   "threshold": 0.8, "diagnosis": "underfit", "diagnosis_evidence": "low f1"}
        state = _base_state("s1-unconfirmed", trajectory, optimize_iteration=1)

        for lang, badge, note_snippet in (
            ("zh", "交付最佳轮", "未能对应到具体训练轮次"),
            ("en", "Best delivered round", "could not be matched to a specific training round"),
        ):
            with self.subTest(lang=lang):
                report, _ = self._write_and_fetch(lang, f"unconfirmed-{lang}", state, metrics, verdict)
                self.assertNotIn(badge, report)
                self.assertIn(note_snippet, report)
                _, rows = _extract_table(report)
                self.assertEqual(len(rows), 1)

    def test_pure_formatter_reusable_without_heading_for_lesson_detail(self):
        trajectory = {
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.6000},
                {"round": 1, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.7100,
                 "actions": ["balance_data"], "reason": "imbalance"},
            ],
            "delivered_round": 1,
            "selection_reason": "highest_validation_score",
        }
        self.assertEqual(actual_optimization_rounds(trajectory), 1)
        self.assertIsNone(actual_optimization_rounds({"rounds": []}))
        for lang, heading in (("zh", "## 优化动作轨迹"), ("en", "## Optimization trajectory")):
            with patch.dict(os.environ, {"APP_LANG": lang}, clear=False):
                reset_cache()
                md = render_trajectory_markdown(trajectory, include_heading=False)
                self.assertNotIn(heading, md)
                header, rows = _extract_table(md)
                self.assertEqual(len(header), 4)
                self.assertEqual(len(rows), 1)
                if lang == "en":
                    self.assertIsNone(HAN.search(md))


if __name__ == "__main__":
    unittest.main()
