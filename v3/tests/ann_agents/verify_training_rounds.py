"""Validate training-round records through the production sandbox node, offline."""

from contextlib import chdir
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd

from v3.ann_agents.agents import deliver_check, mining_memory, optimize_dispatch, sandbox_train
from v3.ann_agents.agents.mining_planning_agent import build_baseline_plan
from v3.ann_agents.agents.train_codegen import build_config_header
from v3.ann_agents.catboost_plan import TRAIN_CODE, baseline
from v3.ann_agents.ml_models import train_skill_for
from v3.ann_agents.prompts import load_prompt
from v3.ann_agents.sk_models import build_sklearn_plan
from v3.lesson_wiki.harvest.mining import harvest_optimize_events


REMOTE_ROOT = "/home/daytona/data"
INSIGHT = {
    "task_type": "regression", "target_column": "target",
    "numeric_features": ["feature"], "categorical_features": [],
}
PREPROCESSING = """
import numpy as np
from sklearn.model_selection import train_test_split

X = np.arange(40, dtype=np.float64).reshape(-1, 1)
y = 3 * X[:, 0] + 7
X_train, X_val, y_train, y_val = train_test_split(X, y, test_size=VAL_SPLIT, random_state=42)
"""
TRAIN_RIDGE = """
import json
from pathlib import Path

import joblib
from sklearn.linear_model import Ridge

output = Path(OUTPUT_DIR)
model = Ridge(alpha=ALPHA).fit(X_train, y_train)
joblib.dump(model, output / 'model.joblib')
np.savez(output / 'split_data.npz', X_train=X_train, X_val=X_val, y_train=y_train, y_val=y_val)
(output / 'metrics.json').write_text(json.dumps({'r2': model.score(X_val, y_val)}))
"""


class LocalSandbox:
    """Execute trusted test scripts with a private mapping of Daytona file paths."""

    def __init__(self, root):
        self.root = root
        self.preparation_fails = False

    def local_path(self, remote_path):
        return self.root / "remote" / Path(remote_path).relative_to(REMOTE_ROOT)

    def upload_file(self, local_path, remote_path):
        destination = self.local_path(remote_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_path, destination)

    def download_file(self, remote_path, *, timeout):
        path = self.local_path(remote_path)
        return path.read_bytes() if path.is_file() else None

    def run_code(self, code, *, timeout, truncate_stdout=True):
        if self.preparation_fails and "DEPS_OK" in code:
            return SimpleNamespace(stdout="", stderr="Sandbox unavailable", success=False)
        if "'pip','install'" in code:
            if "catboost==" not in code:
                raise AssertionError("Unexpected dependency installation")
            code = (
                "from pathlib import Path\n"
                "import catboost, sklearn\n"
                f"Path('{REMOTE_ROOT}/ming_cb').mkdir(parents=True, exist_ok=True)\n"
                "print('READY')\n"
            )
        result = subprocess.run(
            [sys.executable, "-c", code.replace(REMOTE_ROOT, "remote")],
            cwd=self.root, env={**os.environ, "MPLCONFIGDIR": str(self.root / "matplotlib")},
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
        return SimpleNamespace(stdout=result.stdout, stderr=result.stderr, success=result.returncode == 0)


class TrainingRounds(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(root))
        self.sandbox = LocalSandbox(root)
        self.enterContext(patch.object(sandbox_train, "get_stream_writer", return_value=lambda event: None))
        self.train = sandbox_train.create_sandbox_train_node(self.sandbox)
        self.state = {
            "thread_id": "local_training_rounds", "task_type": "regression", "model_kind": "linear",
            "mining_insight": INSIGHT, "training_plan": build_sklearn_plan("linear", INSIGHT),
            "preprocessing_code": PREPROCESSING, "training_code": TRAIN_RIDGE,
        }

    def run_round(self, expected_rounds, status="succeeded"):
        updates = self.train(self.state)
        self.state.update(updates)
        self.assertEqual(bool(updates.get("train_error")), status == "failed", updates.get("train_error"))
        rows = updates["training_rounds"]
        self.assertEqual([row["round"] for row in rows], expected_rounds)
        row = rows[-1]
        self.assertEqual(row["status"], status)
        self.assertEqual(row["training_plan"], self.state["training_plan"])
        if status == "succeeded":
            self.assertEqual(row["metric_name"], "r2")
            self.assertEqual(row["metric_value"], updates["train_metrics"]["r2"])
            self.assertTrue(row["validation_id"])
        else:
            self.assertIsNone(row["metric_value"])
            self.assertIsNone(row["delta"])
        return row

    def start_optimization(self, number, parent, action):
        reason = "Tune the model after validating the prior round"
        self.state.update(
            global_iteration=number,
            optimize_iteration=number,
            optimize_history=[*(self.state.get("optimize_history") or []),
                              {"iteration": number - 1, "parent_round": parent,
                               "actions": [action], "reason": reason}],
        )
        return reason

    def test_sklearn_records_baseline_optimization_and_retries(self):
        initial = self.run_round([0])
        self.assertIsNone(initial["parent_round"])
        self.assertIsNone(initial["delta"])

        reason = self.start_optimization(1, 0, "reduce_regularization")
        self.state["training_plan"] = {**self.state["training_plan"], "alpha": 0.1}
        optimized = self.run_round([0, 1])
        self.assertEqual(optimized["parent_round"], 0)
        self.assertEqual(optimized["actions"], ["reduce_regularization"])
        self.assertEqual(optimized["reason"], reason)
        self.assertEqual(optimized["validation_id"], initial["validation_id"])
        self.assertAlmostEqual(optimized["delta"], optimized["metric_value"] - initial["metric_value"])

        self.state["training_code"] = "raise RuntimeError('synthetic training failure')"
        failed = self.run_round([0, 1], "failed")
        self.assertEqual(failed["parent_round"], 0)
        self.assertIn("synthetic training failure", self.state["train_error"])

        self.state["training_code"] = TRAIN_RIDGE
        retried = self.run_round([0, 1])
        self.assertEqual(retried, optimized)
        self.assertEqual(self.state["training_rounds"][0], initial)

    def test_preparation_failure_does_not_create_a_round(self):
        self.sandbox.preparation_fails = True
        updates = self.train(self.state)
        self.assertTrue(updates.get("train_error"))
        self.assertFalse(updates.get("training_rounds"))

        self.sandbox.preparation_fails = False
        baseline_row = self.run_round([0])
        self.start_optimization(1, 0, "add_regularization")
        self.sandbox.preparation_fails = True
        updates = self.train(self.state)
        self.assertTrue(updates.get("train_error"))
        self.assertEqual(updates.get("training_rounds", self.state["training_rounds"]), [baseline_row])

    def test_comparability_depends_on_validation_inputs(self):
        initial = self.run_round([0])
        self.start_optimization(1, 0, "add_regularization")
        self.state["preprocessing_code"] = PREPROCESSING + "X_train = X_train * 2\n"
        same_validation = self.run_round([0, 1])
        self.assertEqual(same_validation["validation_id"], initial["validation_id"])
        self.assertIsNotNone(same_validation["delta"])

        self.start_optimization(2, 1, "add_regularization")
        self.state["preprocessing_code"] = PREPROCESSING + "y_val = y_val + 1\n"
        changed_target = self.run_round([0, 1, 2])
        self.assertNotEqual(changed_target["validation_id"], initial["validation_id"])
        self.assertIsNone(changed_target["delta"])

        self.start_optimization(3, 1, "add_regularization")
        self.state["preprocessing_code"] = PREPROCESSING + "X_val = X_val + 1\n"
        changed_feature = self.run_round([0, 1, 2, 3])
        self.assertNotEqual(changed_feature["validation_id"], initial["validation_id"])
        self.assertIsNone(changed_feature["delta"])

        self.start_optimization(4, 1, "add_regularization")
        self.state["preprocessing_code"] = PREPROCESSING.replace("random_state=42", "random_state=5")
        changed_split = self.run_round([0, 1, 2, 3, 4])
        self.assertEqual(changed_split["parent_round"], 1)
        self.assertNotEqual(changed_split["validation_id"], initial["validation_id"])
        self.assertIsNone(changed_split["delta"])

        self.start_optimization(5, 1, "add_regularization")
        self.state["preprocessing_code"] = PREPROCESSING
        original_split = self.run_round([0, 1, 2, 3, 4, 5])
        self.assertEqual(original_split["parent_round"], 1)
        self.assertEqual(original_split["validation_id"], same_validation["validation_id"])
        self.assertAlmostEqual(original_split["delta"], original_split["metric_value"] - same_validation["metric_value"])

    @unittest.skipUnless(find_spec("catboost"), "CatBoost is not installed in the test environment")
    def test_catboost_compares_committed_rounds(self):
        workbook = Path("input.xlsx")
        features = range(60)
        pd.DataFrame({"feature": features, "target": [3 * value + 7 for value in features]}).to_excel(
            workbook, index=False,
        )
        self.sandbox.upload_file(workbook, f"{REMOTE_ROOT}/input.xlsx")
        self.state.update(
            model_kind="catboost", preprocessing_code="", training_code=TRAIN_CODE,
            training_plan={**baseline(INSIGHT), "iterations": 12},
        )
        initial = self.run_round([0])
        self.start_optimization(1, 0, "add_regularization")
        self.state["training_plan"] = {**self.state["training_plan"], "l2_leaf_reg": 6}
        optimized = self.run_round([0, 1])
        self.assertEqual(optimized["validation_id"], initial["validation_id"])
        self.assertAlmostEqual(optimized["delta"], optimized["metric_value"] - initial["metric_value"])

    def test_feature_escalation_uses_the_recorded_best_parent(self):
        initial = self.run_round([0])
        base_plan = dict(initial["training_plan"])
        self.start_optimization(1, 0, "add_regularization")
        self.state["training_plan"] = {**base_plan, "alpha": 1000}
        worse = self.run_round([0, 1])
        self.assertLess(worse["metric_value"], initial["metric_value"])
        self.state.update(
            global_best={"round": 0, "metric": initial["metric_value"], "config": {"training_plan": base_plan}},
            best_metrics={"val_metric_final": initial["metric_value"]},
            optimize_directive={"recommended_actions": ["add_regularization"], "reason": "Controlled diagnosis"},
        )
        with patch("v3.lesson_wiki.consult.consult"), patch.dict(os.environ, {
            "OPTIMIZE_STALL_PATIENCE": "1", "MAX_OPTIMIZE_ITERATION": "3", "MAX_MINING_GLOBAL_ITERATION": "3",
            "MAX_FEATURE_ATTEMPTS": "2",
        }):
            self.state.update(optimize_dispatch.create_optimize_dispatch_node()(self.state))
        self.assertEqual(self.state["retrain_target"], "preprocessing_codegen")
        self.state.update(preprocessing_code=PREPROCESSING, training_code=TRAIN_RIDGE)
        retrained = self.run_round([0, 1, 2])
        self.assertEqual(retrained["parent_round"], 0)
        self.assertEqual(retrained["actions"], ["escalate→feature"])
        self.assertEqual(retrained["training_plan"], base_plan)
        self.assertAlmostEqual(retrained["delta"], retrained["metric_value"] - initial["metric_value"])

    def test_publish_middle_round_through_training_and_optimization(self):
        self.enterContext(patch.dict(os.environ, {
            "MAX_OPTIMIZE_ITERATION": "2", "MAX_MINING_GLOBAL_ITERATION": "2",
            "OPTIMIZE_STALL_PATIENCE": "2", "OPTIMIZE_MIN_DELTA": "0.001", "TEST_SPLIT": "0.15",
        }))
        self.enterContext(patch("v3.lesson_wiki.consult.consult"))
        self.enterContext(patch("v3.ann_agents.catboost_plan.rank_actions", side_effect=lambda state, actions: (actions, [])))
        self.enterContext(patch.multiple(mining_memory, ENTRIES_DIR=Path("entries"), LESSONS_DIR=Path("lessons")))
        self.enterContext(patch.object(mining_memory, "write_lesson", return_value=Path("lessons/lesson.jsonl")))
        self.enterContext(patch.object(mining_memory, "_write_optimize_events"))
        self.enterContext(patch.object(mining_memory, "_write_codegen_events"))
        checks = self.enterContext(patch.object(deliver_check, "run_delivery_checks", return_value={}))
        publish = self.enterContext(patch.object(mining_memory, "publish_round", wraps=mining_memory.publish_round))
        dispatch = optimize_dispatch.create_optimize_dispatch_node()
        deliver = mining_memory.create_mining_memory_node()
        base_state = self.state
        cases = (
            ("ann", ("add_capacity", "add_capacity"), "HIDDEN_LAYERS[0]", (16, 32, 64),
             "import torch\ntorch.save({'weight': torch.tensor([parameter])}, output / 'model.pth')"),
            ("linear", ("add_regularization", "add_regularization"), "ALPHA", (0.1, 1.0, 10.0),
             "import joblib\nfrom sklearn.linear_model import Ridge\n"
             "joblib.dump(Ridge(alpha=parameter).fit(X_train, y_train), output / 'model.joblib')"),
            ("random_forest", ("add_capacity", "add_capacity"), "N_ESTIMATORS", (2, 4, 8),
             "import joblib\nfrom sklearn.ensemble import RandomForestRegressor\n"
             "model = RandomForestRegressor(n_estimators=parameter, random_state=42).fit(X_train, y_train)\n"
             "joblib.dump(model, output / 'model.joblib')"),
            ("catboost", ("add_capacity", "add_regularization"), None, None, None),
        )
        plans = {
            "ann": {**build_baseline_plan(INSIGHT), "hidden_layers": [16]},
            "linear": {**build_sklearn_plan("linear", INSIGHT), "alpha": 0.1},
            "random_forest": {**build_sklearn_plan("random_forest", INSIGHT), "n_estimators": 2},
            "catboost": {**baseline(INSIGHT), "depth": 2, "l2_leaf_reg": 1, "iterations": 12, "test_split": 0.15},
        }
        for kind, actions, expression, values, save in cases:
            with self.subTest(model_kind=kind):
                if kind in ("ann", "catboost") and not find_spec("torch" if kind == "ann" else "catboost"):
                    self.skipTest(f"Local dependencies are missing for {kind}")
                self.state = {**base_state, "model_kind": kind, "training_plan": plans[kind],
                              "thread_id": f"chain-{kind}", "selected_skills": [train_skill_for(kind, "regression")]}
                if kind == "catboost":
                    workbook = Path("chain.xlsx")
                    features = range(60)
                    pd.DataFrame({"feature": features, "target": [3 * value + 7 for value in features]}).to_excel(
                        workbook, index=False,
                    )
                    self.sandbox.upload_file(workbook, f"{REMOTE_ROOT}/input.xlsx")
                    script = TRAIN_CODE
                    self.state["preprocessing_code"] = ""
                else:
                    controlled_scores = dict(zip(values, (0.60, 0.87, 0.66)))
                    script = ("import json\nfrom pathlib import Path\noutput = Path(OUTPUT_DIR)\n"
                              f"parameter = {expression}\n{save}\n"
                              f"score = {controlled_scores!r}[parameter]\n"
                              "metrics = {'r2': score, 'task_type': TASK_TYPE, 'val_metric_final': score}\n"
                              "(output / 'metrics.json').write_text(json.dumps(metrics))\n")
                public = Path("output") / self.state["thread_id"] / "model"
                assets, models, scores = [], [], []
                for number, action in enumerate((*actions, "accept")):
                    self.state["training_code"] = script
                    row = self.run_round(list(range(number + 1)))
                    if number:
                        self.assertEqual(row["parent_round"], number - 1)
                        self.assertEqual(row["actions"], [actions[number - 1]])
                    scores.append(row["metric_value"])
                    snapshot = self.state["model_artifacts"]
                    assets.append(snapshot)
                    models.append(Path(snapshot["model_path"]).read_bytes())
                    self.assertFalse(public.exists())
                    self.state.update(
                        outer_review={"passed": False, "primary_metric_name": "r2",
                                      "primary_metric_value": row["metric_value"], "threshold": 0.95},
                        optimize_directive={"recommended_actions": [action], "reason": "Controlled optimization"},
                    )
                    self.state.update(dispatch(self.state))
                    self.assertEqual(self.state["should_retrain"], number < 2)

                self.assertGreater(scores[1], max(scores[0], scores[2]))
                self.assertEqual(self.state["global_best"]["round"], 1)
                self.assertEqual(self.state["best_artifacts"], assets[1])
                self.assertEqual(len({Path(asset["model_path"]).parent for asset in assets}), 3)
                self.assertNotEqual(models[1], models[2])
                publish.reset_mock()
                first = deliver(self.state)
                self.assertEqual(Path(first["model_artifacts"]["model_path"]).parent, public)
                self.assertEqual(Path(first["model_artifacts"]["model_path"]).read_bytes(), models[1])
                self.assertEqual(first["training_trajectory"]["delivered_round"], 1)
                self.assertEqual(checks.call_args.args[2]["r2"], scores[1])
                if kind != "catboost":
                    publish.assert_called_once_with(assets[1], str(public))
                    self.assertIn(script.strip(), (public / "train_script_r1.py").read_text(encoding="utf-8"))

                model_path = Path(first["model_artifacts"]["model_path"])
                before = model_path.stat()
                replay = deliver(self.state)
                self.assertEqual(replay["model_artifacts"], first["model_artifacts"])
                self.assertEqual(replay["training_trajectory"], first["training_trajectory"])
                self.assertEqual(model_path.read_bytes(), models[1])
                self.assertEqual(model_path.stat().st_mtime_ns, before.st_mtime_ns)
                self.assertEqual([Path(asset["model_path"]).read_bytes() for asset in assets], models)

    @unittest.skipUnless(find_spec("torch"), "PyTorch is not installed in the test environment")
    def test_ann_without_preprocessing_keeps_validation_id_and_harvests_event(self):
        plan0 = {
            **build_baseline_plan(INSIGHT),
            "hidden_layers": [16],
            "learning_rate": 0.001,
            "lr_scheduler": "step",
            "lr_scheduler_params": {"step_size": 5, "gamma": 0.5},
        }
        header0 = build_config_header(plan0, INSIGHT, "/data/input.xlsx", "/data/model")
        self.assertIn("RANDOM_SEED = 0", header0)
        self.assertIn("LR_SCHEDULER = 'step'", header0)
        self.assertIn("LR_SCHEDULER_PARAMS = {'step_size': 5, 'gamma': 0.5}", header0)
        for lang in ("zh", "en"):
            with patch.dict(os.environ, {"APP_LANG": lang}):
                self.assertIn("random_state=RANDOM_SEED", load_prompt("train_codegen", "prepare"))

        ann_no_prep = """
import json
from pathlib import Path
import numpy as np
import torch
from sklearn.model_selection import train_test_split

X = np.arange(60, dtype=np.float32).reshape(-1, 1)
y = (3.0 * X[:, 0] + 7.0).astype(np.float32)
X_train, X_val, y_train, y_val = train_test_split(X, y, test_size=VAL_SPLIT, random_state=RANDOM_SEED)
output = Path(OUTPUT_DIR)
torch.save({"hidden": HIDDEN_LAYERS, "lr": LEARNING_RATE}, output / "model.pth")
np.savez(output / "split_data.npz", X_train=X_train, X_val=X_val, y_train=y_train, y_val=y_val)
score = 0.65 if HIDDEN_LAYERS == [16] else 0.78
(output / "metrics.json").write_text(json.dumps({"r2": score, "val_metric_final": score}))
"""
        self.state.update(
            thread_id="ann_no_prep_split_seed",
            model_kind="ann",
            preprocessing_code="",
            training_code=ann_no_prep,
            training_plan=plan0,
            selected_skills=[train_skill_for("ann", "regression")],
        )
        round0 = self.run_round([0])
        self.start_optimization(1, 0, "add_capacity")
        self.state["training_plan"] = {**plan0, "hidden_layers": [32]}
        round1 = self.run_round([0, 1])
        self.assertEqual(round1["validation_id"], round0["validation_id"])
        self.assertAlmostEqual(round1["delta"], 0.13)

        self.state["training_rounds"][1]["diagnosis"] = "underfit"
        events = harvest_optimize_events(self.state, skill="ann_regression", min_delta=0.01)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "practice")
        self.assertEqual(events[0]["evidence"]["validation_id"], round0["validation_id"])
        self.assertEqual(events[0]["evidence"]["parent_validation_id"], round0["validation_id"])


if __name__ == "__main__":
    unittest.main()
