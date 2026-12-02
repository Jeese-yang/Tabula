"""Check optimization, lesson isolation, action feedback and incomplete snapshots."""
import os
import re
import shutil
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from v3.agents import memory_agent
from v3.lesson_wiki.compiler import compile_events
from v3.lesson_wiki.harvest.mining import harvest_optimize_events
from v3.tools.lesson_meta import write_lesson
from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node
from v3.ann_agents.catboost_plan import adjust, baseline, rank_actions
from v3.tests.ann_agents.verify_round_experience import completed_round


def state_for(target="sales"):
    insight = {"target_column": target, "task_type": "regression", "numeric_features": ["price", "units"],
               "categorical_features": [], "n_samples": 300, "n_features": 2}
    profile = {"row_count": 300, "columns": [{"name": n, "dtype": "float64"} for n in ("sales", "price", "units")]}
    return {"model_kind": "catboost", "task_type": "regression", "thread_id": "learning",
            "diagnosis": "overfit", "data_profile": profile, "mining_insight": insight,
            "training_plan": baseline(insight), "train_metrics": {"val_metric_final": .65, "primary_metric_name": "r2"},
            "optimize_directive": {"recommended_actions": ["add_regularization", "reduce_capacity"]}}


def agent_returning_skill_example(**kwargs):
    """Stand in for the language model only. The normal loader builds the system prompt."""
    from langchain_core.messages import AIMessageChunk
    code = re.search(r"```python\n(.*?)```", kwargs["system_prompt"], re.S).group(1)
    agent = Mock()
    agent.stream.return_value = [{"type": "messages", "data": (AIMessageChunk(content=code), {})}]
    return agent


class OptimizationTests(unittest.TestCase):
    def test_excel_code_events_match_sandbox_inputs(self):
        from v3.ann_agents.agents.catboost_sandbox import execute
        from v3.ann_agents.catboost_plan import TRAIN_CODE

        state = dict(state_for(), training_code=TRAIN_CODE)
        manager = Mock()
        manager.run_code.side_effect = [Mock(stdout="READY"), Mock(stdout="", stderr="fixture"),
                                        Mock(stdout="", stderr="fixture")]
        with TemporaryDirectory() as tmp, chdir(tmp):
            for first_round in (True, False):
                events = []
                execute(manager, state, events.append)
                tokens = [event for event in events if event["type"] == "code_token"]
                stages = [event["stage"] for event in tokens]
                self.assertEqual(stages, ["preprocessing", "training", "training"] if first_round else ["training"])
                self.assertEqual(stages, [event["stage"] for event in events if event["type"] == "code_done"])
                self.assertEqual(tokens[-1]["content"], manager.run_code.call_args.args[0])
                self.assertIn(repr(state["training_plan"]), tokens[-1]["content"])
                if first_round:
                    for token, upload in zip(tokens[:-1], manager.upload_file.call_args_list, strict=True):
                        self.assertIn(Path(upload.args[0]).read_text(encoding="utf-8"), token["content"])
                    state["model_artifacts"] = {"model_path": "previous/model.cbm"}
                    state["training_plan"]["depth"] += 1

    def test_tuning_reuses_training_code(self):
        from v3.agents import stage_agent
        from v3.ann_agents.agents import train_codegen
        from v3.ann_agents.agents.inner_review import create_inner_review_node

        state = state_for()
        with patch.object(stage_agent, "create_deep_agent", side_effect=agent_returning_skill_example) as create_agent, patch.object(
                train_codegen, "get_stream_writer", return_value=lambda e: None), patch.object(stage_agent, "ChatOpenAI"):
            node = train_codegen.create_train_codegen_node("", "fixture")
            state.update(node(state))
            self.assertEqual(state["training_code_skill"], "cb_regression")
            self.assertIn("CatBoostRegressor", state["training_code"])
            self.assertTrue(create_inner_review_node()(state)["inner_review_passed"])
            state["model_artifacts"] = {"model_path": "previous/model.cbm"}
            state["training_plan"]["depth"] += 1
            self.assertEqual(node(state), {"training_code_reused": True})
            create_agent.assert_called_once()
            state["train_error"] = "fixture: fitting failed"
            self.assertFalse(node(state)["training_code_reused"])
            self.assertEqual(create_agent.call_count, 2)
            from v3.agents import skill_loader
            with TemporaryDirectory() as tmp, patch.object(skill_loader, "GENERATED_DIR", Path(tmp)):
                variant = "cb_regression_v9876"
                source = skill_loader.get_skill_content("cb_regression")
                Path(tmp, f"{variant}.md").write_text(
                    source.replace("early_stopping_rounds=25", "early_stopping_rounds=17"), encoding="utf-8")
                state.update(selected_skills=[variant, "cb_optimization"], train_error=None)
                regenerated = node(state)
                self.assertEqual(regenerated["training_code_skill"], variant)
                self.assertIn("early_stopping_rounds=17", regenerated["training_code"])
                self.assertTrue(create_inner_review_node()({**state, **regenerated})["inner_review_passed"])

    def test_optimization_skill_reaches_diagnosis(self):
        from v3.agents.skill_loader import get_skill_content
        from v3.ann_agents.agents.outer_review import _catboost_diagnosis
        state = dict(state_for(), diagnostic_charts={"loss_curve": "fixture"})
        llm = Mock()
        llm.invoke.return_value = Mock(diagnosis="overfit", diagnosis_evidence="validation loss increased",
                                       recommended_actions=["balance_data", "reduce_capacity"])
        fallback = ("underfit", "rule evidence", ["add_capacity"])
        self.assertEqual(_catboost_diagnosis(llm, state, fallback),
                         ("overfit", "validation loss increased", ["reduce_capacity"]))
        system, user = llm.invoke.call_args.args[0]
        self.assertEqual(system.content, get_skill_content("cb_optimization"))
        self.assertIn("val_metric_final", user.content[0]["text"])
        llm.invoke.return_value.recommended_actions = ["balance_data"]
        self.assertEqual(_catboost_diagnosis(llm, state, fallback), fallback)

    def test_bilingual_skill_examples_reach_saved_models(self):
        from catboost import CatBoost
        import pandas as pd
        from v3.agents import skill_loader, stage_agent
        from v3.ann_agents.agents import train_codegen
        from v3.ann_agents.agents.catboost_delivery import verify
        from v3.ann_agents.agents.catboost_sandbox import execute
        from v3.ann_agents.agents.inner_review import create_inner_review_node
        from v3.ann_agents.agents.skill_rewrite import _lightweight_validate
        from v3.ann_agents.agents.skill_select import select_ml_skills
        from v3.tests.ann_agents.verify_training_rounds import LocalSandbox, REMOTE_ROOT

        roots = Path(__file__).resolve().parents[2] / "skills"
        with TemporaryDirectory() as tmp, chdir(tmp):
            work = Path(tmp)
            local = LocalSandbox(work)
            workbook = work / "input.xlsx"
            for lang, task in (("zh", "binary_cls"), ("en", "multi_cls"), ("en", "regression"),
                               ("zh", "regression")):
                with self.subTest(lang=lang, task=task):
                    base = roots / ("en" if lang == "en" else "")
                    skill_dir = work / f"{lang}_{task}" / "catboost"
                    shutil.copytree(base / "ml" / "catboost", skill_dir)
                    for file in skill_dir.glob("*.md"):
                        self.assertFalse(_lightweight_validate(file.read_text(encoding="utf-8")))
                    n = range(90)
                    targets = [i * 1.5 if task == "regression" else str(i % (2 if task == "binary_cls" else 3))
                               for i in n]
                    pd.DataFrame({"value": n, "region": ["A", None, "B"] * 30, "target": targets}).to_excel(
                        workbook, index=False)
                    local.upload_file(workbook, f"{REMOTE_ROOT}/input.xlsx")
                    insight = dict(task_type=task, target_column="target", numeric_features=["value"],
                                   categorical_features=["region"])
                    selected = select_ml_skills(insight, "catboost")
                    state = dict(model_kind="catboost", thread_id=task, selected_skills=selected,
                                 mining_insight=insight, training_plan={**baseline(insight), "iterations": 12})
                    # Alter only the temporary prompt, then read the value back from the CBM.
                    markdown = skill_dir / f"{selected[0]}.md"
                    original = markdown.read_text(encoding="utf-8")
                    strength = 3 if lang == "zh" else 7
                    markdown.write_text(original.replace("(**params)", f"(**params, random_strength={strength})"),
                                        encoding="utf-8")
                    with patch.dict(os.environ, APP_LANG=lang), patch.object(
                            skill_loader, "ML_DIR", skill_dir.parent), patch.object(
                            stage_agent, "create_deep_agent", side_effect=agent_returning_skill_example), patch.object(
                            stage_agent, "ChatOpenAI"), patch.object(train_codegen, "get_stream_writer",
                                                                    return_value=lambda event: None):
                        node = train_codegen.create_train_codegen_node("", "fixture")
                        state.update(node(state))
                        self.assertTrue(create_inner_review_node()(state)["inner_review_passed"])
                        result = execute(local, state, lambda event: None)
                        self.assertFalse(result.get("train_error"), result.get("train_error"))
                        path = Path(result["model_artifacts"]["model_path"])
                        self.assertEqual(CatBoost().load_model(str(path)).get_all_params()["random_strength"],
                                         strength)
                        smoke, _ = verify(path.parent, workbook, result["train_metrics"])
                        self.assertTrue(smoke["passed"])
                        markdown.rename(markdown.with_suffix(".missing"))
                        failed = node(state)
                        self.assertEqual(failed["training_code"], "")
                        self.assertIn(selected[0], str(failed["inner_review_issues"]))

    def test_action_effect_and_scope(self):
        state = state_for()
        completed_round(state, 0, .5)
        state["training_plan"], action = adjust(state["training_plan"], ["reduce_capacity"])
        completed_round(state, 1, .65, parent=0, actions=[action])
        events = harvest_optimize_events(state, skill="cb_regression")
        self.assertEqual(events[0]["outcome"]["before"], .5)
        self.assertEqual(events[0]["outcome"]["after"], .65)
        with TemporaryDirectory() as tmp, patch.object(memory_agent, "LESSONS_DIR", Path(tmp)/"lessons"), patch.dict(
                os.environ, EMBEDDING_ENABLED="false"):
            write_lesson(memory_agent.LESSONS_DIR, "cb", events[0])
            compile_events(events)
            for engine in ("classic", "wiki"):
                with self.subTest(engine=engine), patch.dict(os.environ, LESSON_ENGINE=engine):
                    query = state_for()
                    query["thread_id"] = "new-task"
                    query["data_profile"]["row_count"] += 17
                    updated = create_optimize_dispatch_node()(query)
                    self.assertEqual(updated["training_plan"]["depth"], 4)
                    trajectory = updated["optimize_history"][-1]
                    self.assertTrue(trajectory["applied_lessons"])
                    actions = ["add_regularization", "reduce_capacity"]
                    self.assertEqual(rank_actions(state_for("profit"), actions), (actions, []))
                    completed_round(query, 0, .65)
                    completed_round(query, 1, .8, parent=0, actions=["reduce_capacity"],
                                    error="transfer interrupted")
                    failed = dict(query, optimize_history=[trajectory], train_error="transfer interrupted")
                    self.assertEqual(harvest_optimize_events(failed, skill="cb_regression"), [])

    def test_weight_feedback_precedes_capacity_on_excess_false_positives(self):
        state = state_for()
        state.update(task_type="binary_cls", optimize_directive={"recommended_actions": ["balance_data"]})
        state["training_plan"].update(task_type="binary_cls", primary_metric="f1_macro")
        state["train_metrics"] = {"primary_metric_name": "f1_macro", "val_metric_final": .491,
                                  "confusion_matrix": [[82, 0], [3, 0]]}
        with patch("v3.ann_agents.catboost_plan.rank_actions", side_effect=lambda s, a: (a, [])):
            dispatch = create_optimize_dispatch_node()
            state.update(dispatch(state))
            self.assertEqual(state["training_plan"]["class_weight"], "balanced")
            state["optimize_directive"] = {"recommended_actions": ["add_capacity"]}
            state["train_metrics"] = dict(state["train_metrics"], val_metric_final=.444,
                                          confusion_matrix=[[58, 24], [2, 1]])
            result = dispatch(state)
            self.assertEqual(result["training_plan"]["class_weight"], "sqrt_balanced")
            self.assertEqual(result["optimize_history"][-1]["hp_changes"], {"class_weight": "sqrt_balanced"})
            state["train_metrics"]["val_metric_final"] = .60
            self.assertEqual(dispatch(state)["training_plan"]["depth"], 6)

    def test_boundary_escalates_from_best(self):
        state = state_for()
        state["training_plan"].update(depth=2, l2_leaf_reg=48)
        state.update(global_best={"config": {"training_plan": dict(state["training_plan"], depth=6)}, "metric": .7},
                     best_metrics={"val_metric_final": .7})
        with patch("v3.ann_agents.catboost_plan.rank_actions", side_effect=lambda s, a: (a, [])):
            updates = create_optimize_dispatch_node()(state)
        self.assertTrue(updates["in_feature_stage"])
        self.assertEqual(updates["training_plan"]["depth"], 6)
        self.assertEqual(updates["training_plan"]["transform"]["left"], "price")


if __name__ == "__main__":
    unittest.main()
