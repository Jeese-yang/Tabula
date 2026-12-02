"""Check that the delivery node preserves the identity of the winning training round."""

from contextlib import chdir
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from v3.ann_agents.agents import deliver_check, mining_memory
from v3.ann_agents.agents.catboost_sandbox import ASSETS as CATBOOST_ASSETS
from v3.ann_agents.agents.optimize_dispatch import _backup_best_artifacts
from v3.ann_agents.ml_models import train_skill_for


class TrainingTrajectoryDeliveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(root))
        self.entries = root / "entries"
        self.enterContext(patch.multiple(
            mining_memory, ENTRIES_DIR=self.entries, LESSONS_DIR=root / "lessons",
        ))
        self.enterContext(patch.object(mining_memory, "write_lesson", return_value=root / "lesson.jsonl"))
        self.enterContext(patch.object(mining_memory, "_write_optimize_events"))
        self.enterContext(patch.object(mining_memory, "_write_codegen_events"))
        self.delivery_checks = self.enterContext(patch.object(deliver_check, "run_delivery_checks", return_value={}))
        self.deliver = mining_memory.create_mining_memory_node()

    def make_round(self, kind, number, metric, tag, task="binary_cls"):
        plan = {"model_kind": kind, "task_type": task}
        plan.update({
            "ann": {"hidden_layers": [16 * (number + 1)], "optimizer": "adam", "learning_rate": 0.001},
            "linear": {"alpha": float(number)} if task == "regression" else {"C": 1.0 / (number + 1)},
            "random_forest": {"n_estimators": 100 * (number + 1)},
            "catboost": {"depth": 3 + number, "iterations": 30},
        }[kind])
        metric_name = "r2" if task == "regression" else "f1_macro"
        skill = train_skill_for(kind, task)
        return {
            "round": number,
            "parent_round": number - 1 if number else None,
            "status": "succeeded",
            "metric_name": metric_name,
            "metric_value": metric,
            "training_plan": plan,
            "selected_skills": [f"{skill}_v{number + 1}"],
            "validation_id": f"{tag}-validation",
        }

    def make_state(self, kind, best, current, tag):
        task = current["training_plan"]["task_type"]
        thread_id = f"{tag}-{kind}"
        parent = Path("output") / thread_id
        parent.mkdir(parents=True)

        def round_data(record):
            number = record["round"]
            score = record["metric_value"]
            metric_name = record["metric_name"]
            metrics = {"task_type": task, "primary_metric_name": metric_name,
                       "val_metric_final": score, metric_name: score}
            verdict = {"passed": score >= 0.9, "primary_metric_name": metric_name,
                       "primary_metric_value": score, "threshold": 0.9}
            payload = f"round {number}".encode()
            if kind == "catboost":
                directory = parent / f"round-{number}"
                directory.mkdir()
                assets = {key: str(directory / filename) for filename, key in CATBOOST_ASSETS.items()}
                hashes = {}
                for filename, key in CATBOOST_ASSETS.items():
                    if key == "checksums_path":
                        continue
                    contents = json.dumps(metrics).encode() if key == "metrics_path" else payload
                    Path(assets[key]).write_bytes(contents)
                    hashes[filename] = hashlib.sha256(contents).hexdigest()
                Path(assets["checksums_path"]).write_text(json.dumps(hashes), encoding="utf-8")
            else:
                directory = parent / "model"
                directory.mkdir(exist_ok=True)
                suffix = "pth" if kind == "ann" else "joblib"
                model_path = directory / f"model.{suffix}"
                model_path.write_bytes(payload)
                metrics_path = directory / "metrics.json"
                metrics_path.write_text(json.dumps(metrics), encoding="utf-8")
                assets = {"model_path": str(model_path), "metrics_path": str(metrics_path)}
            return metrics, verdict, assets

        best_state = {}
        if best is not None:
            best_metrics, best_verdict, best_assets = round_data(best)
            if kind != "catboost":
                best_assets = _backup_best_artifacts(best_assets)
            best_state = {
                "best_metrics": best_metrics,
                "best_artifacts": best_assets,
                "global_best": {
                    "round": best["round"], "metric": best["metric_value"], "artifacts": best_assets,
                    "config": {"training_plan": best["training_plan"], "selected_skills": best["selected_skills"],
                               "preprocessing_code": f"# fixture for round {best['round']}"},
                    "verdict": best_verdict, "diagnostic_charts": [],
                },
            }
        metrics, verdict, assets = round_data(current)
        return {
            "thread_id": thread_id, "model_kind": kind, "task_type": task,
            "mining_insight": {"target_column": "target", "task_type": task},
            "training_plan": current["training_plan"], "selected_skills": current["selected_skills"],
            "preprocessing_code": f"# fixture for round {current['round']}",
            "optimize_iteration": current["round"], "global_iteration": current["round"],
            "train_metrics": metrics, "outer_review": verdict, "model_artifacts": assets,
            **best_state,
        }

    def assert_delivery(self, state, winner, expected_round):
        result = self.deliver(state)
        entry = result["memory_entry"]
        trajectory = result["training_trajectory"]
        self.assertEqual(entry["training_trajectory"], trajectory)
        self.assertEqual(trajectory["delivered_round"], expected_round)
        persisted, = self.entries.glob(f"*/ann_{state['thread_id'][:12]}.json")
        self.assertEqual(json.loads(persisted.read_text(encoding="utf-8"))["training_trajectory"], trajectory)
        if winner is None:
            self.assertFalse(result["model_artifacts"].get("model_path"))
            self.assertFalse(entry["passed"])
            self.assertFalse(entry["final_metrics"])
            return trajectory
        assets = result["model_artifacts"]
        self.assertEqual(Path(assets["model_path"]).read_bytes(), f"round {winner['round']}".encode())
        artifact_metrics = json.loads(Path(assets["metrics_path"]).read_text(encoding="utf-8"))
        self.assertEqual(entry["final_metrics"], artifact_metrics)
        expected_plan = winner["training_plan"]
        for name, value in expected_plan.items():
            if name not in {"model_kind", "task_type"}:
                self.assertEqual(entry["final_plan"][name], value)
        self.assertEqual(entry["final_metrics"]["val_metric_final"], winner["metric_value"])
        self.assertEqual(entry["passed"], winner["metric_value"] >= 0.9)
        checked_assets, checked_state, metrics, verdict, _ = self.delivery_checks.call_args.args
        self.assertEqual(checked_assets["model_path"], assets["model_path"])
        self.assertEqual(checked_state["training_plan"], expected_plan)
        self.assertEqual(checked_state["selected_skills"], winner["selected_skills"])
        self.assertEqual(checked_state["preprocessing_code"], f"# fixture for round {winner['round']}")
        self.assertEqual(metrics, artifact_metrics)
        self.assertEqual(verdict["primary_metric_value"], winner["metric_value"])
        return trajectory

    def test_middle_winner_and_direct_final_pass_for_all_families(self):
        for kind in ("ann", "linear", "random_forest", "catboost"):
            for tag, final_score, expected_round in (("regress", 0.63, 1), ("pass", 0.94, 2)):
                with self.subTest(kind=kind, tag=tag):
                    task = "regression" if kind == "linear" else "binary_cls"
                    rounds = [self.make_round(kind, index, score, tag, task)
                              for index, score in enumerate((0.58, 0.86, final_score))]
                    state = self.make_state(kind, rounds[1], rounds[2], tag)
                    state["training_rounds"] = rounds
                    trajectory = self.assert_delivery(state, rounds[expected_round], expected_round)
                    self.assertEqual([item["round"] for item in trajectory["rounds"]], [0, 1, 2])
                    delivered = trajectory["rounds"][expected_round]
                    self.assertEqual(delivered["status"], "succeeded")
                    self.assertEqual(delivered["metric_value"], rounds[expected_round]["metric_value"])

    def test_failed_latest_round_cannot_win_using_stale_metrics_or_verdict(self):
        best = self.make_round("ann", 0, 0.78, "failed")
        stale = self.make_round("ann", 1, 0.99, "failed")
        state = self.make_state("ann", best, stale, "failed")
        state.update(sandbox_dead=True, train_error="Training timed out", training_rounds=[
            best, {**stale, "status": "failed", "metric_value": None},
        ])
        trajectory = self.assert_delivery(state, best, 0)
        failed = trajectory["rounds"][-1]
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["metric_value"])

    def test_highest_score_can_belong_to_an_unfrozen_round(self):
        rounds = [self.make_round("ann", index, score, "unfrozen")
                  for index, score in enumerate((0.58, 0.86, 0.861, 0.63))]
        state = self.make_state("ann", rounds[1], rounds[3], "unfrozen")
        state["training_rounds"] = rounds
        trajectory = self.assert_delivery(state, rounds[1], 1)
        self.assertEqual(trajectory["highest_scoring_round"], 2)
        self.assertTrue(trajectory["selection_reason"])

    def test_all_failed_rounds_cannot_deliver_stale_current_state(self):
        stale = self.make_round("ann", 0, 0.99, "all-failed")
        state = self.make_state("ann", None, stale, "all-failed")
        state.update(train_error="Training timed out", training_rounds=[
            {**stale, "status": "failed", "metric_value": None},
        ])
        self.assert_delivery(state, None, None)

    def test_legacy_state_delivers_best_snapshot_without_inventing_history(self):
        best = self.make_round("linear", 1, 0.86, "legacy")
        current = self.make_round("linear", 2, 0.63, "legacy")
        state = self.make_state("linear", best, current, "legacy")
        trajectory = self.assert_delivery(state, best, None)
        self.assertEqual(trajectory["rounds"], [])


if __name__ == "__main__":
    unittest.main()
