"""Exercise A2 with execution records, the real Wiki database, and dispatch."""

from contextlib import chdir
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from v3.agents import memory_agent
from v3.lesson_wiki.compiler import compile_events, rebuild
from v3.lesson_wiki.harvest.mining import harvest_optimize_events
from v3.tools.lesson_meta import write_lesson
from v3.ann_agents.agents.mining_planning_agent import build_baseline_plan
from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node
from v3.ann_agents.catboost_plan import baseline
from v3.ann_agents.ml_models import train_skill_for
from v3.ann_agents.sk_models import build_sklearn_plan
from v3.ann_agents.trajectory import record_round


def completed_round(state, number, score, *, parent=None, actions=(), validation="validation",
                    error=None, metric=None):
    """Populate the state using the same execution recording entry as sandbox training."""
    metric = metric or ("r2" if state["task_type"] == "regression" else "f1_macro")
    state.update(optimize_iteration=number)
    if number:
        state["optimize_history"] = [{
            "iteration": number - 1, "parent_round": parent, "actions": list(actions),
            "diagnosis": "overfit", "reason": "Controlled diagnosis",
            "diagnosis_evidence": "Train score exceeds validation score",
        }]
    metrics = {"task_type": state["task_type"], metric: score,
               "primary_metric_name": metric, "val_metric_final": score}
    state["training_rounds"] = record_round(state, {"train_metrics": metrics, "train_error": error}, validation)
    state["train_metrics"] = metrics


def dispatch_state(kind):
    task = "binary_cls" if kind == "linear" else "regression"
    insight = {"task_type": task, "target_column": "target", "numeric_features": ["x", "z"],
               "categorical_features": [], "n_samples": 800, "n_features": 2,
               "n_classes": 2, "class_balance": {"0": .6, "1": .4}}
    plans = {"ann": lambda: build_baseline_plan(insight), "catboost": lambda: baseline(insight),
             "linear": lambda: build_sklearn_plan(kind, insight),
             "random_forest": lambda: build_sklearn_plan(kind, insight)}
    tuning = ("add_regularization", {"ann": "tune_lr", "catboost": "reduce_capacity",
                                     "linear": "balance_data", "random_forest": "reduce_capacity"}[kind])
    plan = plans[kind]()
    if kind == "linear":
        plan["class_weight"] = None
    state = {"model_kind": kind, "task_type": task, "thread_id": f"query-{kind}",
             "diagnosis": "overfit", "mining_insight": insight, "training_plan": plan,
             "data_profile": {"row_count": 800, "columns": [
                 {"name": name, "dtype": "float64"} for name in ("x", "z", "target")]},
             "selected_skills": [train_skill_for(kind, task)],
             "optimize_directive": {"recommended_actions": list(tuning)}}
    completed_round(state, 0, .625)
    return state, tuning


class RoundExperience(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.lessons = self.root / "lessons"
        self.enterContext(patch.object(memory_agent, "LESSONS_DIR", self.lessons))
        self.enterContext(patch.dict(os.environ, EMBEDDING_ENABLED="false", LESSON_ENGINE="wiki",
                                     OPTIMIZE_MIN_DELTA="0.005", MAX_OPTIMIZE_ITERATION="3",
                                     MAX_MINING_GLOBAL_ITERATION="3"))
        self.dispatch = create_optimize_dispatch_node()

    def diagnosis_only(self, state, actions=None):
        state = deepcopy(state)
        if actions is not None:
            state["optimize_directive"]["recommended_actions"] = list(actions)
        with patch.dict(os.environ, LESSON_ENGINE="classic"), patch.object(
                memory_agent, "LESSONS_DIR", self.root / "diagnosis-only" / "lessons"):
            return self.dispatch(state)

    def evidence(self, state, actions, score, name, **round_kwargs):
        source = deepcopy(state)
        source["thread_id"] = name
        source["training_plan"] = self.diagnosis_only(state, actions)["training_plan"]
        completed_round(source, 1, score, parent=0, actions=actions, **round_kwargs)
        return harvest_optimize_events(source, skill=source["selected_skills"][0])

    def install(self, events):
        for event in events:
            write_lesson(self.lessons, "fixture", event)
        rebuild(lesson_dir=self.lessons)

    def test_four_families_change_real_plan_with_positive_and_negative_evidence(self):
        for family in ("ann", "linear", "random_forest", "catboost"):
            with self.subTest(family=family):
                self.lessons = self.root / family / "lessons"
                with patch.object(memory_agent, "LESSONS_DIR", self.lessons):
                    state, (negative, positive) = dispatch_state(family)
                    baseline_plan = self.diagnosis_only(state)["training_plan"]
                    preferred_plan = self.diagnosis_only(state, [positive])["training_plan"]
                    self.assertNotEqual(preferred_plan, baseline_plan)
                    self.assertEqual(self.dispatch(deepcopy(state))["training_plan"], baseline_plan)
                    events = (self.evidence(state, [negative], .5, f"bad-{family}")
                              + self.evidence(state, [positive], .75, f"good-{family}"))
                    self.assertEqual([e["kind"] for e in events], ["anti_pattern", "practice"])
                    self.install(events)
                    selected = self.dispatch(deepcopy(state))
                    self.assertEqual(selected["training_plan"], preferred_plan)
                    history = selected["optimize_history"][-1]
                    self.assertEqual(history["actions"], [positive])
                    self.assertTrue(history["retrieved_lessons"])
                    self.assertTrue(history["applied_lessons"])

    def test_parent_score_and_strict_threshold(self):
        state, actions = dispatch_state("ann")
        preferred = [actions[0]]
        state["training_plan"] = self.diagnosis_only(state, preferred)["training_plan"]
        completed_round(state, 1, .50, parent=0, actions=preferred)
        base_plan = state["training_rounds"][0]["training_plan"]
        state["training_plan"] = {**base_plan, "learning_rate": .0001}
        for score, expected in ((.625, None), (.628, None), (.622, None),
                                (.630, None), (.620, None), (.631, "practice"), (.619, "anti_pattern")):
            with self.subTest(score=score):
                completed_round(state, 2, score, parent=0, actions=["tune_lr"])
                events = harvest_optimize_events(state, skill="ann_regression", min_delta=.005)
                last = [event for event in events if event["action"]["category"] == "hparam:tune_lr"]
                self.assertEqual([e["kind"] for e in last], [expected] if expected else [])
                if expected:
                    self.assertEqual(last[0]["outcome"]["before"], .625)

    def test_missing_or_incomparable_run_is_ineligible(self):
        state, actions = dispatch_state("ann")
        for kwargs in ({"validation": "other-split"}, {"validation": None},
                       {"error": "Training failed"}, {"metric": "mae"}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.evidence(state, actions[:1], .75, "invalid", **kwargs), [])
        planned = {**state, "optimize_history": [{"actions": list(actions), "val_metric": .8}]}
        self.assertEqual(harvest_optimize_events(planned, skill="ann_regression"), [])

    def test_combination_and_explicit_override_are_applied_together(self):
        state, (regularize, tune) = dispatch_state("ann")
        state["optimize_directive"]["new_hyperparams"] = {"learning_rate": .003}
        events = self.evidence(state, [regularize, tune], .75, "combination")
        self.assertEqual(len(events), 1)
        self.assertIn("learning_rate", events[0]["action"]["detail"]["parameter_changes"])
        self.install(events)
        alone = deepcopy(state)
        alone["optimize_directive"]["recommended_actions"] = [tune]
        self.assertFalse(self.dispatch(alone)["optimize_history"][-1]["retrieved_lessons"])
        state["optimize_directive"]["recommended_actions"].append("more_epochs")
        chosen = self.dispatch(state)
        self.assertEqual(chosen["optimize_history"][-1]["actions"], [regularize, tune])
        self.assertEqual(chosen["training_plan"]["learning_rate"], .003)
        self.assertEqual(chosen["training_plan"]["num_epochs"], state["training_plan"]["num_epochs"])
        # A harmful explicit override cannot survive removal of its action.
        self.install(self.evidence(state, [tune], .5, "harmful-rate"))
        chosen = self.dispatch(state)
        self.assertNotIn(tune, chosen["optimize_history"][-1]["actions"])
        self.assertEqual(chosen["training_plan"]["learning_rate"], state["training_plan"]["learning_rate"])

    def test_conflict_incompatible_starting_plan_and_legacy_stale_wiki(self):
        state, actions = dispatch_state("catboost")
        preferred = [actions[1]]
        positives = self.evidence(state, preferred, .75, "independent-positive")
        negatives = self.evidence(state, preferred, .5, "independent-negative")
        self.install(positives + negatives)
        baseline_plan = self.diagnosis_only(state)["training_plan"]
        self.assertEqual(self.dispatch(deepcopy(state))["training_plan"], baseline_plan)
        self.assertFalse(self.dispatch(deepcopy(state))["optimize_history"][-1].get("applied_lessons"))
        self.install(positives)  # replaying the same source task gives no extra vote
        self.assertEqual(self.dispatch(deepcopy(state))["training_plan"], baseline_plan)
        positive_second = self.evidence(state, preferred, .8, "another-positive")
        self.install(positive_second)
        reordered = self.dispatch(deepcopy(state))
        self.assertEqual(reordered["training_plan"], self.diagnosis_only(state, preferred)["training_plan"])
        other = deepcopy(state)
        other["training_plan"]["depth"] += 1
        self.assertEqual(self.dispatch(deepcopy(other))["training_plan"],
                         self.diagnosis_only(other)["training_plan"])
        # A pre-A2 event may label a tied result as a pitfall.
        legacy = deepcopy(positives[0])
        legacy["evidence"] = {"source": "optimize_history", "thread_id": "legacy"}
        legacy["outcome"].update(before=.625, after=.625, effective=False)
        legacy["kind"] = "anti_pattern"
        with patch.object(memory_agent, "LESSONS_DIR", self.root / "legacy" / "lessons"):
            from v3.lesson_wiki import store
            # Model a database compiled before round_event was stored. Its aggregate
            # is still discoverable in SQLite, even before anyone requests a rebuild.
            compile_events(negatives)
            with store.open_db(write=True) as conn:
                conn.execute("UPDATE instances SET payload='{}'")
                self.assertEqual(conn.execute("SELECT count(*) FROM patterns").fetchone()[0], 1)
            self.assertEqual(self.dispatch(deepcopy(state))["training_plan"], baseline_plan)
            self.assertFalse(self.dispatch(deepcopy(state))["optimize_history"][-1]["retrieved_lessons"])
            self.assertEqual(compile_events([legacy])["skipped_rounds"], 1)


if __name__ == "__main__":
    unittest.main()
