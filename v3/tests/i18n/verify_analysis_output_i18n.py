"""Offline review/evidence language regression; no main startup or model requests."""
from __future__ import annotations
import ast
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import string
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__" and "--child" not in sys.argv:
    for lang in ("zh", "en"):
        env = dict(os.environ, APP_LANG=lang, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        for key in list(env):
            if "API_KEY" in key or "API_TOKEN" in key:
                env.pop(key)
        result = subprocess.run([sys.executable, "-B", "-m", "v3.tests.i18n.verify_analysis_output_i18n", "--child"], env=env)
        if result.returncode:
            raise SystemExit(result.returncode)
        print(f"analysis output {lang}: exit=0", flush=True)
    raise SystemExit(0)

from v3.infra import visual_reviewer as V
from v3.analysis_agents.agents import insight_agent as I
from v3.infra.i18n import t
from v3.tools import chart_evidence as E

LANG = os.environ.get("APP_LANG", "zh")
HAN = re.compile(r"[\u3400-\u9fff]")


def evidence_fixture():
    return [dict(chart_id="chart_01", chart_type="bar", skill_hint="viz_category", success=True,
                 columns=["销售额", "Area"], parse_ok=True, unknown_values=["bogus"]),
            dict(chart_id="chart_02", chart_type="line", skill_hint="viz_trend", success=False,
                 unrealizable=True, columns=[], parse_ok=False, reason="source missing")]


def metrics_fixture():
    return dict(column_usage={"销售额": 2, "Area": 1},
                duplicate_pairs=[dict(columns=["销售额"], chart_ids=["chart_01", "chart_03"])],
                chart_type_dist={"bar": 1, "line": 1}, distinct_chart_types=2,
                column_coverage={"used": 2, "total": 3, "ratio": 2/3},
                unused_columns=["未使用列"], parse_failed=["chart_02"])


class Checks(unittest.TestCase):
    def run_insight(self, notes, *, data_type="Mixed", analyses=("Trend analysis", "Anomaly detection")):
        profile = dict(file_name="销售记录.xlsx", row_count=500, column_count=15, columns=[
            dict(name="销售额", dtype="float64", null_rate=0.08, unique_count=450),
            dict(name="Area", dtype="object", null_rate=0, unique_count=4, categories=["华东"]),
            dict(name="Order Date", dtype="datetime64[ns]", null_rate=0, unique_count=250),
        ], sample_rows=[{"City": "厦门"}])
        llm = Mock()
        llm.with_structured_output.return_value = llm
        llm.invoke.return_value = I.InsightReportModel(
            data_type=data_type, key_dimensions=["Area"], key_metrics=["销售额"], time_column="Order Date",
            has_null_issue=True, has_outlier_hint=True, has_anomaly=True,
            recommended_analyses=analyses, requires_custom_layout=True, analysis_notes=notes,
        )
        events = []
        with (patch.object(I, "ChatOpenAI", return_value=llm),
              patch.object(I, "get_stream_writer", return_value=events.append),
              patch("v3.infra.streaming.asyncio.sleep")):
            node = I.create_insight_node("http://fixture", "offline", "fixture")
            report = asyncio.run(node({"data_profile": profile}))["insight_report"]
        llm.invoke.assert_called_once()
        return report, events, llm.invoke.call_args.args[0]

    def test_insight_checks_model_prose_before_streaming_and_saving_it(self):
        notes = "数据集是500行×15列的销售订单数据。销售额缺失8%，需核查利润异常。"
        report, events, messages = self.run_insight(notes, data_type="混合型（多指标）",
                                                   analyses=("Trend analysis", "异常检测"))
        self.localized(messages[0].content)
        if LANG == "en":
            self.assertIn("Write `analysis_notes` entirely in English", messages[0].content)
            self.assertIn("500 rows and 15 columns", report["analysis_notes"])
            self.assertFalse(HAN.search(report["analysis_notes"]))
            self.assertEqual(report["data_type"], "Mixed")
            self.assertEqual(report["recommended_analyses"], ["Trend analysis"])
        else:
            self.assertEqual(report["analysis_notes"], notes)
            self.assertEqual(report["data_type"], "混合型（多指标）")
            self.assertEqual(report["recommended_analyses"], ["Trend analysis", "异常检测"])
        self.assertEqual(report["key_metrics"], ["销售额"])
        self.assertTrue(report["has_anomaly"])
        self.assertTrue(report["requires_custom_layout"])
        thought = "".join(e["content"] for e in events if e["type"] == "think" and e["stage"] == "insight")
        self.assertEqual(thought, report["analysis_notes"])
        self.assertEqual(events[-2], {"type": "think_done", "stage": "insight"})
        self.assertEqual(events[-1], {"type": "insight_done", "data_type": report["data_type"],
                                      "recommended_analyses": report["recommended_analyses"]})

    def test_insight_keeps_english_prose_with_exact_source_values(self):
        notes = "In 销售记录.xlsx, 销售额 is missing in some rows for 华东, including the sample from 厦门."
        report, events, messages = self.run_insight(notes)
        self.assertEqual(report["analysis_notes"], notes)
        self.assertEqual("".join(e["content"] for e in events if e["type"] == "think"), notes)
        for literal in ("销售记录.xlsx", "销售额", "华东", "厦门"):
            self.assertIn(literal, messages[1].content)

    def test_import_order_does_not_create_business_layer_cycle(self):
        result = subprocess.run([sys.executable, "-B", "-c",
                                 "from v3.analysis_agents.prompts import load_prompt; from v3.infra import visual_reviewer"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_chinese_prompt_and_evidence_snapshots(self):
        if LANG != "zh":
            return
        fixtures = [
            (V.load_prompt("visual_review", "system").rstrip("\n"), "4211f1abbe907510ef355eae034bd5ecc1f937c767a6125a25d5eb7da4be71da"),
            (V.load_prompt("visual_review", "user").rstrip("\n"), "e5b3ed92b4ebf44e574b63ff05fe3c6dbf012129b97ecd2a3e91036a2f41664b"),
            (E.format_evidence_for_review(evidence_fixture(), metrics_fixture()), "0aad07ebccb2a319e74d2a66c231c3bde0d23343889052521809a44d86a6c02c"),
            (E.format_evidence_for_review([], {}), "65f355faf8344ee01b9a76586aa40e6811814124712edf28f77e0b16650e23fc"),
            (E.format_insights_for_prompt({}), "2a8fb207fcf5e6df38d422b9a694404c6d718801d599a616a148893844f806c7"),
            (E.format_insights_for_prompt({"viz_chart_01": "Revenue is rising"}, ["chart_01", "chart_02"]), "7f1b5922c1589b652678636cae254c141f48a9208784c38a885c840973ed8385"),
            (E.format_used_columns_for_codegen(evidence_fixture()), "dcb99a8c460bb9bbeb3238d095cbe76f1acbbdbed9f311a1db7ca03b9f264987"),
        ]
        for text, expected in fixtures:
            self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), expected)

    def test_dotenv_loaded_after_infra_import_controls_actual_request(self):
        with tempfile.TemporaryDirectory(prefix="visual_language_") as folder:
            env_file = Path(folder) / ".env"
            env_file.write_text(f"APP_LANG={LANG}\n", encoding="utf-8")
            env = dict(os.environ, V3_ENV_FILE=str(env_file))
            env.pop("APP_LANG", None)
            script = '''from v3.infra.env_file import env_path
from dotenv import load_dotenv
load_dotenv(env_path())
from v3.infra.visual_reviewer import review_screenshot
from types import SimpleNamespace
class Model:
    def invoke(self, messages):
        print(messages[0].content)
        return SimpleNamespace(content='{"passed": true, "chart_count": 2, "score": 9}')
review_screenshot(Model(), 'offline', 'viz_chart_01', '', '', 2)
'''
            result = subprocess.run([sys.executable, "-B", "-c", script], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.localized(result.stdout)

    def localized(self, value):
        if LANG == "en":
            self.assertFalse(HAN.search(value), value)
        else:
            self.assertTrue(HAN.search(value), value)

    def review(self, content=None, error=None):
        llm = Mock()
        if error:
            llm.invoke.side_effect = error
        else:
            llm.invoke.return_value = SimpleNamespace(content=content, response_metadata={})
        result = V.review_screenshot(llm, "offline-image", "viz_chart_01", "df['销售额']", "列名: 销售额", 2)
        return result, llm

    def test_prompts_and_actual_payload_preserve_identifiers(self):
        result, llm = self.review(json.dumps(dict(passed=True, score=9, chart_count=2,
                                                issues=[], chart_types=["bar"], fix_instructions="")))
        messages = llm.invoke.call_args.args[0]
        self.localized(messages[0].content)
        text = messages[1].content[0]["text"]
        self.assertIn("df['销售额']", text)
        self.assertIn("viz_chart_01", text)
        self.assertEqual(messages[1].content[1]["image_url"]["url"], "data:image/png;base64,offline-image")
        if LANG == "en":
            self.assertIn("Write chart_types, issues, suggestions, and fix_instructions in English", messages[0].content)
        self.assertEqual(result["review_status"], "completed")
        self.assertEqual(result["score"], 9)

    def test_empty_invalid_and_provider_failure_are_unavailable(self):
        for content, error in [("", None), ("invalid json", None), (None, RuntimeError("provider detail"))]:
            with self.subTest(content=content):
                result, _ = self.review(content, error)
                self.assertEqual(result["review_status"], "unavailable")
                self.assertIs(result["passed"], True)  # Preserve workflow continuation.
                self.assertEqual(result["score"], 0)
                self.localized(result["issues"][0])
        result, _ = self.review(error=RuntimeError("provider detail"))
        self.assertIn("provider detail", result["issues"][0])

    def test_chart_count_guard_and_fences(self):
        result, _ = self.review('```json\n{"passed":true,"score":9,"chart_count":1}\n```')
        self.assertFalse(result["passed"])
        self.assertEqual(result["score"], 1)
        self.assertEqual(result["review_status"], "completed")

    def test_static_precheck_is_localized_and_count_unchanged(self):
        result = V.static_chart_precheck({"viz_a": "st.plotly_chart(fig)", "viz_b": "pass"}, 2)
        self.assertEqual((result["passed"], result["chart_count"], result["score"]), (False, 1, 1))
        for text in [*result["issues"], *result["suggestions"], result["fix_instructions"]]:
            self.localized(text)
        self.assertIn("viz_b", result["fix_instructions"])
        self.assertIsNone(V.static_chart_precheck({"viz_a": "st.plotly_chart(fig)"}, 1))

    def test_actual_visual_node_emits_unavailable_without_success_message(self):
        tree = ast.parse((ROOT / "analysis_agents/graph/analysis_gen_code_subagent.py").read_text("utf-8"))
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "visual_review_node")
        events = []
        llm = Mock()
        llm.invoke.return_value = SimpleNamespace(content="", response_metadata={})
        ns = dict(t=t, get_stream_writer=lambda: events.append, _expected_chart_count=lambda s: 1,
                  static_chart_precheck=V.static_chart_precheck, review_screenshot=V.review_screenshot,
                  visual_reviewer_llm=llm, logger=Mock(), retry_config=SimpleNamespace(max_visual_retry=3),
                  __package__="v3.analysis_agents.graph")
        exec(compile(ast.Module(body=[node], type_ignores=[]), "visual_review_node", "exec"), ns)
        state = dict(current_stage="viz_chart_01", screenshots={"viz_chart_01": "offline"},
                     streamlit_code={"viz_chart_01": "st.plotly_chart(fig)"}, data_profile={}, file_path="")
        result = ns["visual_review_node"](state)
        self.assertTrue(result["visual_review_passed"])
        review = next(e for e in events if e["type"] == "visual_review")
        self.assertEqual(review["result"]["review_status"], "unavailable")
        progress = [e["message"] for e in events if e["type"] == "progress"]
        expected = t('analysis.analysis_gen_code.visual_review_could_not_run_skipping_review', v1=review["result"]["issues"][0])
        self.assertIn(expected, progress)
        self.assertNotIn(t('analysis.analysis_gen_code.visual_review_passed_score', v1=0), progress)

    def test_evidence_preserves_data_and_semantics(self):
        text = E.format_evidence_for_review(evidence_fixture(), metrics_fixture())
        for literal in ("销售额", "未使用列", "chart_01", "chart_02", "bogus", "source missing", "2/3", "67%"):
            self.assertIn(literal, text)
        self.localized(text.replace("销售额", "sales").replace("未使用列", "unused"))
        self.localized(E.format_evidence_for_review([], {}))
        self.localized(E.format_insights_for_prompt({}))
        if LANG == "en":
            self.assertIn("do not deduct points", text)
            self.assertIn("Do not infer chart contents from code logic", E.format_insights_for_prompt({}))

    def test_insights_aliases_and_used_column_summary(self):
        text = E.format_insights_for_prompt({"viz_chart_01": "Revenue is rising"}, ["chart_01", "chart_02"])
        self.assertIn("Revenue is rising", text)
        self.assertIn("chart_02", text)
        self.localized(text)
        summary = E.format_used_columns_for_codegen(evidence_fixture())
        self.assertIn("销售额", summary)
        self.localized(summary.replace("销售额", "sales"))
        self.assertEqual(E.format_used_columns_for_codegen([]), "")

    def test_catalog_parity_and_placeholders(self):
        cats = {lang: json.loads((ROOT / f"i18n/{lang}.json").read_text("utf-8")) for lang in ("zh", "en")}
        self.assertEqual(cats['zh'].keys(), cats['en'].keys())
        def fields(s):
            return [(f, spec, conv) for _, f, spec, conv in string.Formatter().parse(s) if f is not None]
        for k in cats['zh']:
            if k.startswith(("visual_review.", "chart_evidence.")) or k == "analysis.insight.notes_language_fallback":
                self.assertEqual(fields(cats['zh'][k]), fields(cats['en'][k]), k)
                self.assertFalse(HAN.search(cats['en'][k]), k)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
