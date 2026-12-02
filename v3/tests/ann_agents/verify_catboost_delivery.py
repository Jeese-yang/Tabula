"""Verify CatBoost round selection, registration, raw replay and bilingual HTTP export."""
from contextlib import chdir
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from unittest.mock import Mock

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from v3.ann_agents.agents import mining_memory
from v3.ann_agents.agents.catboost_sandbox import ASSETS
from v3.ann_agents.agents.model_select import decide
from v3.ann_agents.catboost_plan import baseline, next_transform
from v3.ann_agents.catboost_training import train_round
from v3.ann_predict import registry
from v3.infra.i18n import t
from v3.main import app


class DeliveryTests(unittest.TestCase):
    def test_excel_to_http(self):
        rng = np.random.default_rng(7)
        amount = rng.uniform(10, 250, 180)
        data = pd.DataFrame({"销量": amount, "units": rng.integers(1, 5, 180),
                             "region": ["north", None, "南"] * 60})
        for task, lang, target in (("binary_cls", "zh", np.where(amount > 120, "YES", "否")),
                                   ("multi_cls", "en", np.select([amount < 80, amount < 145], ["低", "M"], default="H")),
                                   ("regression", "zh", 1000 + amount)):
            with self.subTest(task=task), TemporaryDirectory() as tmp, chdir(tmp), patch.dict(
                    os.environ, APP_LANG=lang, LESSON_ENGINE="classic",
                    EMBEDDING_ENABLED="false",
                    SKILLS_DIR=str(Path(__file__).resolve().parents[2] / "skills")), patch.multiple(
                    registry, MODELS_DIR=Path(tmp), REGISTRY_FILE=Path(tmp)/"registry.json"), patch.multiple(
                    mining_memory, LESSONS_DIR=Path(tmp)/"lessons", ENTRIES_DIR=Path(tmp)/"entries"):
                tid = task
                parent = Path("output") / tid
                dataset = Path(tmp) / "train.xlsx"
                data.assign(target=target).to_excel(dataset, index=False)
                insight = {"target_column": "target", "task_type": task, "numeric_features": ["销量", "units"],
                           "categorical_features": ["region"]}
                self.assertEqual(decide("使用CatBoost", 180, task)["model_kind"], "catboost")
                plan = next_transform(baseline(insight), insight, 0)
                if task == "regression":
                    plan = baseline(insight)
                winner = parent / "r2"
                metrics = train_round(dataset, winner, insight, plan)
                assets = {key: str(winner / name) for name, key in ASSETS.items()}
                verdict = {"passed": True, "primary_metric_name": metrics["primary_metric_name"],
                           "primary_metric_value": metrics["val_metric_final"], "threshold": 0.7}
                state = {"thread_id": tid, "task_type": task, "file_path": str(dataset), "model_kind": "catboost",
                         "mining_insight": insight, "training_plan": plan, "train_metrics": metrics,
                         "model_artifacts": assets, "outer_review": verdict}
                if task != "multi_cls":
                    state.update(best_metrics=metrics.copy(), best_artifacts=assets,
                                 global_best={"config": {"training_plan": plan}, "diagnostic_charts": ["loss_curve"],
                                              "verdict": verdict}, training_plan={**plan, "depth": 2},
                                 train_metrics={**metrics, "val_metric_final": metrics["val_metric_final"] - 0.1})
                if task == "regression":
                    from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node
                    dispatch = create_optimize_dispatch_node()
                    first = parent / "r1"
                    early_plan = {**plan, "iterations": 1}
                    early_metrics = train_round(dataset, first, insight, early_plan)
                    early = {**state, "training_plan": early_plan, "train_metrics": early_metrics,
                             "model_artifacts": {k: str(first / n) for n, k in ASSETS.items()},
                             "best_metrics": {}, "global_best": {}, "diagnosis": "underfit",
                             "optimize_directive": {"recommended_actions": ["add_capacity"]}}
                    first_result = dispatch(early)
                    second = {**early, **first_result, "training_plan": plan, "train_metrics": metrics,
                              "model_artifacts": assets, "outer_review": verdict}
                    result2 = dispatch(second)
                    self.assertGreater(metrics["val_metric_final"], early_metrics["val_metric_final"])
                    last = parent / "r3"
                    last_plan = next_transform({**plan, "iterations": 1}, insight, 0)
                    last_metrics = train_round(dataset, last, insight, last_plan)
                    self.assertLess(last_metrics["val_metric_final"], metrics["val_metric_final"])
                    state.update(result2, training_plan=last_plan, train_metrics=last_metrics,
                                 model_artifacts={k: str(last / n) for n, k in ASSETS.items()})
                    from v3.ann_agents.agents.catboost_sandbox import execute
                    from v3.ann_agents.catboost_plan import TRAIN_CODE
                    manager = Mock()
                    manager.run_code.return_value.stdout = "ROUND_DONE"
                    with patch("v3.ann_agents.agents.catboost_sandbox._fetch_file_b64", return_value=None):
                        failed = execute(manager, dict(state, training_code=TRAIN_CODE), lambda e: None)
                        self.assertTrue(failed["sandbox_dead"])
                    manager.run_code.side_effect = TimeoutError("sandbox unavailable")
                    failed = execute(manager, dict(state, training_code=TRAIN_CODE), lambda e: None)
                    self.assertTrue(failed["sandbox_dead"])
                    self.assertEqual(list((parent / "catboost_rounds").iterdir()), [])
                    state.update(failed)
                result = mining_memory.create_mining_memory_node()(state)
                checks = result["delivery_checks"]
                self.assertTrue(checks["smoke"]["passed"], checks)
                self.assertEqual(result["memory_entry"]["final_plan"], plan)
                model_id = checks["registered"]["model_id"]
                client = TestClient(app)
                self.assertIn(model_id, [m["model_id"] for m in client.get("/models").json()["models"]])
                if task == "binary_cls":
                    from v3.ann_agents.agents.deliver_check import _register
                    _register(state, str(parent / "model"), metrics, "unusable", checks["smoke"], {})
                    listed = client.get("/models").json()["models"]
                    self.assertEqual(listed[0]["usability"], "unusable")
                    auto = client.post("/predict", files={"file": ("train.xlsx", dataset.read_bytes())}).json()
                    self.assertTrue(auto.get("need_pick"), auto)
                with patch.dict(os.environ, APP_LANG="en" if lang == "zh" else "zh"):
                    query = data.head().copy()
                    query["region"] = "unseen"
                    query.to_excel("new.xlsx", index=False)
                    response = client.post("/predict", files={"file": ("new.xlsx", Path("new.xlsx").read_bytes())},
                                           data={"model_id": model_id}).json()
                    self.assertEqual(response.get("n_rows"), len(query), response)
                    exported = pd.read_excel(response["result_url"].lstrip("/"))
                    self.assertIn(t("predict.run_predict.prediction", v1="target"), exported)
                manifest = json.loads((parent / "model/training_manifest.json").read_bytes())
                self.assertEqual(manifest["plan"], plan)
                from v3.ann_agents.agents.catboost_delivery import verify
                changed = pd.read_excel(dataset)
                changed.loc[0, "units"] += 1
                changed.to_excel("changed.xlsx", index=False)
                with self.assertRaisesRegex(ValueError, "digest mismatch"):
                    verify(parent / "model", "changed.xlsx", metrics)


if __name__ == "__main__":
    unittest.main()
