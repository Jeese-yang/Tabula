"""A3 + A4 offline joint acceptance suite for trajectory snapshots, baseline warm-start,
dual-engine parity, Knowledge Graph detail rendering, and end-to-end Ming workflows.
"""
from __future__ import annotations

from contextlib import chdir
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from v3.agents import memory_agent
from v3.infra.i18n import reset_cache
from v3.lesson_wiki import compiler as C
from v3.lesson_wiki import dedup as D
from v3.lesson_wiki import http as H
from v3.lesson_wiki import refine as RF
from v3.lesson_wiki import retrieval as R
from v3.lesson_wiki import store as S
from v3.lesson_wiki.consult import consult
from v3.lesson_wiki.harvest.mining import harvest_optimize_events, harvest_trajectory_snapshot
from v3.tools.lesson_meta import iter_lesson_records, write_lesson
from v3.tools.lesson_retrieval import retrieve_lessons
from v3.ann_agents.agents import deliver_check, mining_memory, mining_planning_agent, optimize_dispatch
from v3.ann_agents.agents.mining_planning_agent import TrainingPlanModel, build_baseline_plan
from v3.ann_agents.agents.model_select import decide as select_model_kind
from v3.ann_agents.agents.skill_select import select_ml_skills
from v3.ann_agents.agents.train_codegen import SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR, config_header_for
from v3.ann_agents.catboost_plan import baseline as cb_baseline
from v3.ann_agents.ml_models import train_skill_for
from v3.ann_agents.sk_models import build_sklearn_plan
from v3.ann_agents.trajectory import record_round
from v3.ann_agents.trajectory_report import render_trajectory_markdown
from v3.ann_agents.trajectory_snapshot import lookup_baseline_snapshot
from v3.tests.ann_agents.verify_trajectory_report import _extract_table, _run_async

HAN = re.compile(r"[\u3400-\u9fff]")


def _profile(cols: list[tuple[str, str]], rows: int = 800) -> dict:
    return {
        "row_count": rows,
        "column_count": len(cols),
        "columns": [{"name": n, "dtype": dt} for n, dt in cols],
    }


def _insight(task: str, *, num=None, cat=None, target="target", rows=800) -> dict:
    num = list(num) if num is not None else ["x1", "x2"]
    cat = list(cat) if cat is not None else ["region", "tier"]
    return {
        "task_type": task,
        "target_column": target,
        "numeric_features": num,
        "categorical_features": cat,
        "feature_columns": num + cat,
        "n_samples": rows,
        "n_features": len(num) + len(cat),
        "n_classes": None if task == "regression" else (2 if task == "binary_cls" else 3),
        "class_balance": None if task == "regression" else {"0": 0.75, "1": 0.25},
        "is_imbalanced": False,
        "has_null_issue": False,
        "needs_preprocessing": bool(cat),
        "notes": "synthetic",
    }


def _family_plan(kind: str, task: str, *, non_default: bool = False) -> dict:
    ins = _insight(task)
    if kind == "ann":
        p = dict(build_baseline_plan(ins))
        if non_default:
            p.update({
                "hidden_layers": [192, 96],
                "activation": "tanh",
                "weight_init": "xavier",
                "optimizer": "sgd",
                "learning_rate": 0.004,
                "batch_size": 64,
                "num_epochs": 35,
                "use_dropout": True,
                "dropout_p": 0.35,
                "use_batchnorm": False,
                "weight_decay": 0.0005,
                "grad_clip": 1.5,
                "lr_scheduler": "step",
                "lr_scheduler_params": {"step_size": 8, "gamma": 0.5},
                "early_stop_patience": 14,
            })
            if task == "regression":
                p["loss_function"] = "smooth_l1"
            else:
                p["use_class_weight"] = True
        return p
    if kind == "linear":
        p = dict(build_sklearn_plan("linear", ins))
        if non_default:
            p["max_iter"] = 4000
            if task == "regression":
                p["alpha"] = 10.0
            else:
                p["C"] = 0.03
                p["class_weight"] = "balanced"
        return p
    if kind == "random_forest":
        p = dict(build_sklearn_plan("random_forest", ins))
        if non_default:
            p.update({"n_estimators": 400, "max_depth": 12, "min_samples_leaf": 5, "max_features": 0.6})
            if task != "regression":
                p["class_weight"] = "balanced"
        return p
    if kind == "catboost":
        p = dict(cb_baseline(ins))
        if non_default:
            p.update({"iterations": 320, "learning_rate": 0.05, "depth": 7, "l2_leaf_reg": 12})
            if task != "regression":
                p["class_weight"] = "sqrt_balanced"
            p["transform"] = {"operation": "ratio", "left": "x1", "right": "x2", "output": "__ming_ratio"}
        return p
    raise ValueError(kind)


def _write_fake_model(root: Path, thread_id: str, kind: str, tag: str, metrics: dict) -> dict:
    rdir = root / "output" / thread_id / "training_rounds" / tag
    rdir.mkdir(parents=True, exist_ok=True)
    if kind == "catboost":
        from v3.ann_agents.agents.catboost_sandbox import ASSETS as CB_ASSETS
        import hashlib
        hashes = {}
        assets = {}
        for fname, key in CB_ASSETS.items():
            p = rdir / fname
            assets[key] = str(p)
            if key == "checksums_path":
                continue
            raw = json.dumps(metrics).encode("utf-8") if key == "metrics_path" else f"{tag}-{fname}".encode("utf-8")
            p.write_bytes(raw)
            hashes[fname] = hashlib.sha256(raw).hexdigest()
        (rdir / "checksums.json").write_text(json.dumps(hashes), encoding="utf-8")
        return assets
    suffix = "pth" if kind == "ann" else "joblib"
    mpath = rdir / f"model.{suffix}"
    mpath.write_bytes(f"{tag}-weights".encode("utf-8"))
    jpath = rdir / "metrics.json"
    jpath.write_text(json.dumps(metrics), encoding="utf-8")
    return {"round_dir": str(rdir), "model_path": str(mpath), "metrics_path": str(jpath)}


class _StubLLM:
    def __init__(self, response=None, *, fail: bool = False):
        self.response = response
        self.fail = fail
        self.prompts: list[str] = []

    def with_structured_output(self, *args, **kwargs):
        return self

    def invoke(self, messages):
        self.prompts.append("\n".join(str(m.content) for m in messages))
        if self.fail:
            raise RuntimeError("synthetic planner LLM failure")
        return self.response


class TrajectorySnapshotBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.lessons = self.root / "memory" / "lessons"
        self.entries = self.root / "memory" / "entries"
        self.db = self.lessons.parent / S.DB_NAME
        self.enterContext(patch.object(memory_agent, "LESSONS_DIR", self.lessons))
        self.enterContext(patch.multiple(mining_memory, LESSONS_DIR=self.lessons, ENTRIES_DIR=self.entries))
        self.enterContext(patch.multiple(H, _LESSON_DIR=self.lessons, _DB_PATH=self.db))
        self.enterContext(patch.dict(os.environ, {
            "EMBEDDING_ENABLED": "false",
            "LESSON_ENGINE": "wiki",
            "OPTIMIZE_MIN_DELTA": "0.01",
            "MAX_OPTIMIZE_ITERATION": "3",
            "MAX_MINING_GLOBAL_ITERATION": "4",
            "APP_LANG": "zh",
        }))
        reset_cache()

    def _deliver_task(
        self,
        *,
        thread_id: str,
        kind: str,
        task: str,
        rounds_spec: list[dict],
        delivered_idx: int | None,
        profile: dict | None = None,
        insight: dict | None = None,
        user_raw: str = "预测客户是否退货",
        content_sha: str | None = None,
        smoke_passed: bool = True,
        leakage_warning: bool = False,
        verdict_passed: bool | None = None,
        baseline_source: dict | None = None,
        override_plan_at_delivered: dict | None = None,
    ) -> dict:
        ins = insight or _insight(task)
        prof = profile or _profile(
            [(c, "float64") for c in ins["numeric_features"]]
            + [(c, "object") for c in ins["categorical_features"]]
            + [(ins["target_column"], "float64" if task == "regression" else "int64")],
            rows=ins.get("n_samples", 800),
        )
        metric_name = "r2" if task == "regression" else "f1_macro"
        skill = train_skill_for(kind, task)
        state: dict = {
            "thread_id": thread_id,
            "model_kind": kind,
            "task_type": task,
            "user_raw": user_raw,
            "data_profile": prof,
            "mining_insight": ins,
            "selected_skills": [skill],
            "training_data_sha256": content_sha,
            "training_started_on": "2026-11-23",
            "diagnostic_charts": {"loss_curve": "stub"},
        }
        if baseline_source is not None:
            state["baseline_source"] = baseline_source

        round_assets: dict[int, dict] = {}
        round_metrics: dict[int, dict] = {}
        round_verdicts: dict[int, dict] = {}
        for spec in rounds_spec:
            num = spec["round"]
            plan = deepcopy(spec["plan"])
            state["training_plan"] = plan
            state["optimize_iteration"] = num
            state["global_iteration"] = num
            if num > 0:
                state["optimize_history"] = [*(state.get("optimize_history") or []), {
                    "iteration": num - 1,
                    "parent_round": spec.get("parent_round", num - 1),
                    "actions": list(spec.get("actions") or []),
                    "diagnosis": spec.get("diagnosis", "underfit"),
                    "diagnosis_evidence": spec.get("diagnosis_evidence", "curve evidence"),
                    "reason": spec.get("reason", f"reason for round {num}"),
                }]
            err = spec.get("error")
            score = spec.get("score")
            metrics = {} if err else {
                "task_type": task,
                metric_name: score,
                "primary_metric_name": metric_name,
                "val_metric_final": score,
                "n_classes": ins.get("n_classes"),
            }
            assets = {} if err else _write_fake_model(self.root, thread_id, kind, f"r{num}", metrics)
            val_id = spec.get("validation_id", f"val-{thread_id}")
            state["training_rounds"] = record_round(
                state,
                {"train_metrics": metrics, "train_error": err, "model_artifacts": assets},
                val_id,
            )
            round_assets[num] = assets
            round_metrics[num] = metrics
            passed = verdict_passed if verdict_passed is not None else (score is not None and score >= 0.8)
            verdict = {
                "passed": bool(passed),
                "primary_metric_name": metric_name,
                "primary_metric_value": float(score) if score is not None else 0.0,
                "threshold": 0.8,
                "diagnosis": "ok" if passed else spec.get("diagnosis", "underfit"),
                "diagnosis_evidence": spec.get("diagnosis_evidence", "evidence"),
                "reason": spec.get("verdict_reason", "verdict reason"),
            }
            if leakage_warning:
                verdict["leakage_warning"] = True
            round_verdicts[num] = verdict

        last_num = rounds_spec[-1]["round"]
        if override_plan_at_delivered is not None and delivered_idx is not None:
            for row in state["training_rounds"]:
                if row["round"] == delivered_idx:
                    row["training_plan"] = deepcopy(override_plan_at_delivered)

        if delivered_idx is None:
            state["train_metrics"] = round_metrics[last_num]
            state["model_artifacts"] = {}
            state["outer_review"] = round_verdicts[last_num]
        elif delivered_idx == last_num:
            state["train_metrics"] = round_metrics[last_num]
            state["model_artifacts"] = round_assets[last_num]
            state["outer_review"] = round_verdicts[last_num]
            state["training_plan"] = deepcopy(rounds_spec[-1]["plan"])
        else:
            win_spec = next(s for s in rounds_spec if s["round"] == delivered_idx)
            state["train_metrics"] = round_metrics[last_num]
            state["model_artifacts"] = round_assets[last_num]
            state["outer_review"] = round_verdicts[last_num]
            state["best_metrics"] = round_metrics[delivered_idx]
            state["best_artifacts"] = round_assets[delivered_idx]
            state["global_best"] = {
                "round": delivered_idx,
                "metric": win_spec["score"],
                "artifacts": round_assets[delivered_idx],
                "config": {
                    "training_plan": deepcopy(win_spec["plan"]),
                    "selected_skills": [skill],
                    "preprocessing_code": "",
                },
                "verdict": round_verdicts[delivered_idx],
                "diagnostic_charts": ["loss_curve"],
            }

        fake_checks = {"smoke": {"passed": smoke_passed, "reason": "ok" if smoke_passed else "failed"}}
        deliver = mining_memory.create_mining_memory_node()
        with patch.object(deliver_check, "run_delivery_checks", return_value=fake_checks):
            res = deliver(state)
        return res

    def _plan_with(self, state: dict, *, engine: str, llm_response=None, llm_fail: bool = False):
        stub = _StubLLM(response=llm_response, fail=llm_fail)
        with (
            patch.dict(os.environ, {"LESSON_ENGINE": engine}),
            patch.object(mining_planning_agent, "ChatOpenAI", return_value=stub),
            patch.object(mining_planning_agent, "get_stream_writer", return_value=lambda e: None),
        ):
            node = mining_planning_agent.create_mining_planning_node("http://offline", "fake")
            out = node(state)
        return out, stub


class A3SnapshotTests(TrajectorySnapshotBase):
    def test_admission_idempotency_purity_and_isolation(self):
        # 1. Baseline-only run with unexecuted suggestion must NOT write a snapshot,
        #    must NOT render a trajectory table, and MUST keep baseline_source if borrowed.
        borrowed = {
            "source_thread_id": "prior-task",
            "source_round": 1,
            "match_tier": "same_file",
            "adopted_fields": ["learning_rate"],
            "adopted_values": {"learning_rate": 0.004},
            "unadopted_fields": {},
        }
        base_res = self._deliver_task(
            thread_id="baseline-only-1",
            kind="ann",
            task="binary_cls",
            rounds_spec=[{"round": 0, "plan": _family_plan("ann", "binary_cls"), "score": 0.85}],
            delivered_idx=0,
            verdict_passed=True,
            baseline_source=borrowed,
        )
        snaps = [r for r in iter_lesson_records(self.lessons, intent="mining")
                 if r.get("stage") == "trajectory_snapshot"]
        self.assertEqual(snaps, [])
        self.assertEqual(base_res["training_trajectory"]["baseline_source"], borrowed)
        report_txt = Path(base_res["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
        self.assertEqual(_extract_table(report_txt), ([], []))
        self.assertIn("prior-task", report_txt)

        # 2. Run with round > 0 writes exactly 1 snapshot even when optimization regressed
        #    and baseline round 0 won; replay + rebuild keeps 1 event with deterministic UUID5 id.
        p0 = _family_plan("ann", "binary_cls")
        p1 = _family_plan("ann", "binary_cls", non_default=True)
        kwargs = dict(
            thread_id="opt-regress-1",
            kind="ann",
            task="binary_cls",
            rounds_spec=[
                {"round": 0, "plan": p0, "score": 0.72},
                {"round": 1, "plan": p1, "score": 0.65, "actions": ["add_capacity"], "diagnosis": "underfit"},
            ],
            delivered_idx=0,
            verdict_passed=False,
        )
        self._deliver_task(**kwargs)
        self._deliver_task(**kwargs)  # replay same task
        snaps = [r for r in iter_lesson_records(self.lessons, intent="mining")
                 if r.get("stage") == "trajectory_snapshot"]
        self.assertEqual(len(snaps), 1)
        snap = snaps[0]
        expected_id = uuid.uuid5(uuid.NAMESPACE_URL, "snapshot|opt-regress-1").hex
        self.assertEqual(snap["event_id"], expected_id)
        self.assertEqual(snap["count"], 1)
        self.assertEqual(snap["action"]["detail"]["delivered_round"], 0)
        self.assertEqual(snap["action"]["detail"]["training_plan"]["hidden_layers"], p0["hidden_layers"])

        # Pure structured JSON: no Markdown table, PNG/base64, preprocessing code, weights, raw rows.
        serialized = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("| --- |", serialized)
        self.assertNotIn("preprocessing_code", serialized)
        self.assertNotIn("model.pth", serialized)
        self.assertNotIn("data:image/png", serialized)

        # Compile & rebuild idempotency + no conflicts_with
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)
        with S.open_db(self.db) as conn:
            snap_pats = [p for p in S.list_patterns(conn, intent="mining", decision_point="planning")
                         if "act:snapshot:" in p["signature"]]
            self.assertEqual(len(snap_pats), 1)
            self.assertEqual(snap_pats[0]["stats"]["count"], 1)
            self.assertEqual(snap_pats[0]["stats"]["instances"], 1)
            conflicts = conn.execute(
                "SELECT * FROM edges WHERE type='conflicts_with' AND (src=? OR dst=?)",
                (snap_pats[0]["id"], snap_pats[0]["id"]),
            ).fetchall()
            self.assertEqual(conflicts, [])

        # Strict isolation: snapshots never appear in planning consult, optimize search, or classic RAG.
        query_state = {
            "thread_id": "other-task",
            "model_kind": "ann",
            "task_type": "binary_cls",
            "diagnosis": "underfit",
            "user_raw": "预测客户是否退货",
            "data_profile": _profile([("x1", "float64"), ("x2", "float64"),
                                      ("region", "object"), ("tier", "object"), ("target", "int64")]),
            "mining_insight": _insight("binary_cls"),
        }
        self.assertFalse(any("act:snapshot:" in h["pattern"]["signature"]
                             for h in R.search_patterns("mining", "planning", state=query_state, db_path=self.db)))
        block, injected = consult("mining", "planning", query_state, node="mining_planning")
        self.assertNotIn("轨迹快照", block)
        self.assertFalse(any("act:snapshot:" in item["signature"] for item in injected))
        self.assertEqual(R.search_patterns("mining", "optimize", state=query_state, db_path=self.db), [])
        self.assertFalse(any("轨迹快照" in txt for txt in retrieve_lessons(
            "ann_classification", intent="mining", profile=query_state["data_profile"],
            user_intent=query_state["user_raw"], lesson_dir=self.lessons)))
        self.assertFalse(any("轨迹快照" in txt for txt in memory_agent.get_lessons_for_stage(
            "ann_classification", intent="mining", profile=query_state["data_profile"],
            user_intent=query_state["user_raw"], decision_point="planning", state=query_state)))

    def test_five_ineligibility_conditions_stored_but_never_recommended(self):
        p0 = _family_plan("ann", "binary_cls")
        p1 = _family_plan("ann", "binary_cls", non_default=True)
        cases = [
            ("inelig-no-round", dict(delivered_idx=None, smoke_passed=False), "missing_delivered_round"),
            ("inelig-unverified", dict(delivered_idx=1, smoke_passed=False), "delivery_unverified"),
            ("inelig-incomplete", dict(delivered_idx=1, smoke_passed=True,
                                       override_plan_at_delivered={"task_type": "binary_cls"}), "incomplete_config"),
            ("inelig-unusable", dict(delivered_idx=1, smoke_passed=True, verdict_passed=False,
                                     score_override=(0.40, 0.45)), "unusable_delivery"),
            ("inelig-leakage", dict(delivered_idx=1, smoke_passed=True, verdict_passed=True,
                                    leakage_warning=True, score_override=(0.80, 0.995)), "leakage_warning"),
        ]
        for tid, opts, reason_code in cases:
            with self.subTest(case=tid):
                sub_lessons = self.root / tid / "lessons"
                sub_db = sub_lessons.parent / S.DB_NAME
                with (
                    patch.object(memory_agent, "LESSONS_DIR", sub_lessons),
                    patch.multiple(mining_memory, LESSONS_DIR=sub_lessons, ENTRIES_DIR=self.root / tid / "entries"),
                ):
                    s0, s1 = opts.pop("score_override", (0.65, 0.78))
                    self._deliver_task(
                        thread_id=tid,
                        kind="ann",
                        task="binary_cls",
                        rounds_spec=[
                            {"round": 0, "plan": p0, "score": s0},
                            {"round": 1, "plan": p1, "score": s1, "actions": ["add_capacity"]},
                        ],
                        **opts,
                    )
                    snaps = [r for r in iter_lesson_records(sub_lessons, intent="mining")
                             if r.get("stage") == "trajectory_snapshot"]
                    self.assertEqual(len(snaps), 1)
                    det = snaps[0]["action"]["detail"]
                    self.assertFalse(det["eligible"])
                    self.assertIn(reason_code, det["ineligible_reasons"])

                    C.rebuild(lesson_dir=sub_lessons, db_path=sub_db)
                    query = {
                        "thread_id": "task-b",
                        "model_kind": "ann",
                        "task_type": "binary_cls",
                        "user_raw": "预测客户是否退货",
                        "data_profile": _profile([("x1", "float64"), ("x2", "float64"),
                                                  ("region", "object"), ("tier", "object"), ("target", "int64")]),
                        "mining_insight": _insight("binary_cls"),
                    }
                    for engine in ("wiki", "classic"):
                        with patch.dict(os.environ, {"LESSON_ENGINE": engine}):
                            self.assertIsNone(lookup_baseline_snapshot(query, lesson_dir=sub_lessons, db_path=sub_db))

    def test_matching_tiers_recency_exclusions_and_dual_engine_parity(self):
        base_cols = [("x1", "float64"), ("x2", "float64"), ("region", "object"),
                     ("tier", "object"), ("target", "int64")]
        other_cols = [("col_a", "float64"), ("col_b", "float64"), ("grp", "object"),
                      ("seg", "object"), ("label", "int64")]
        prof_file = _profile(base_cols, rows=800)
        prof_schema = _profile(base_cols, rows=1200)  # same schema, different row count / sha
        prof_other = _profile(other_cols, rows=600)

        def seed_snapshot(tid, *, kind="random_forest", task="binary_cls", prof=prof_file,
                          sha=None, user_raw="预测客户是否退货", created_at="2026-11-23 10:00:00",
                          plan_over=None, score=0.76):
            p0 = _family_plan(kind, task)
            p1 = {**_family_plan(kind, task, non_default=True), **(plan_over or {})}
            ins = _insight(task, num=[c["name"] for c in prof["columns"][:-1] if c["dtype"] == "float64"],
                           cat=[c["name"] for c in prof["columns"][:-1] if c["dtype"] == "object"],
                           target=prof["columns"][-1]["name"], rows=prof["row_count"])
            self._deliver_task(
                thread_id=tid, kind=kind, task=task, profile=prof, insight=ins,
                user_raw=user_raw, content_sha=sha, delivered_idx=1, smoke_passed=True,
                rounds_spec=[
                    {"round": 0, "plan": p0, "score": 0.60},
                    {"round": 1, "plan": p1, "score": score, "actions": ["add_capacity"]},
                ],
            )
            # Patch created_at/last_seen in JSONL deterministically for recency testing
            for jl in (self.lessons / "mining").glob("*.jsonl"):
                lines = []
                for line in jl.read_text(encoding="utf-8").splitlines():
                    rec = json.loads(line)
                    if rec.get("stage") == "trajectory_snapshot" and rec.get("thread_id") == tid:
                        rec["created_at"] = created_at
                        rec["first_seen"] = created_at
                        rec["last_seen"] = created_at
                    lines.append(json.dumps(rec, ensure_ascii=False))
                jl.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Seed multiple tiers + incompatible family/task + older/newer within same tier
        seed_snapshot("rf-similar-high-metric", prof=prof_other, sha="sha-other",
                      user_raw="预测客户是否退货并分析", created_at="2026-11-23 10:30:00",
                      plan_over={"n_estimators": 500}, score=0.95)
        seed_snapshot("rf-schema-old", prof=prof_schema, sha="sha-schema-1",
                      created_at="2026-11-23 10:05:00", plan_over={"n_estimators": 300}, score=0.92)
        seed_snapshot("rf-schema-new", prof=prof_schema, sha="sha-schema-2",
                      created_at="2026-11-23 10:20:00", plan_over={"n_estimators": 350}, score=0.72)
        seed_snapshot("rf-same-file", prof=prof_file, sha="sha-exact",
                      created_at="2026-11-23 10:01:00", plan_over={"n_estimators": 420}, score=0.70)
        seed_snapshot("ann-wrong-family", kind="ann", prof=prof_file, sha="sha-exact",
                      created_at="2026-11-23 10:40:00", score=0.99)
        seed_snapshot("rf-wrong-task", kind="random_forest", task="regression", prof=prof_file,
                      sha="sha-exact", created_at="2026-11-23 10:45:00", score=0.99)
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)

        def check_dual(query_state, expected_tid, expected_tier, expected_est):
            outs = {}
            for engine in ("wiki", "classic"):
                out, _ = self._plan_with(deepcopy(query_state), engine=engine)
                outs[engine] = out
            for engine in ("wiki", "classic"):
                if expected_tid is None:
                    self.assertNotIn("baseline_source", outs[engine], engine)
                else:
                    src = outs[engine]["baseline_source"]
                    self.assertEqual(src["source_thread_id"], expected_tid, engine)
                    self.assertEqual(src["match_tier"], expected_tier, engine)
                    self.assertEqual(src["engine"], engine)
                    self.assertEqual(outs[engine]["training_plan"]["n_estimators"], expected_est, engine)
            self.assertEqual(outs["wiki"]["training_plan"], outs["classic"]["training_plan"])
            if expected_tid is not None:
                w_src = {k: v for k, v in outs["wiki"]["baseline_source"].items()
                         if k not in ("engine", "source_pattern_id")}
                c_src = {k: v for k, v in outs["classic"]["baseline_source"].items()
                         if k not in ("engine", "source_pattern_id")}
                self.assertEqual(w_src, c_src)

        # 1. same_file beats newer/higher-metric same_schema & similar_intent
        q_exact = {"thread_id": "new-1", "model_kind": "random_forest", "task_type": "binary_cls",
                   "user_raw": "预测客户是否退货", "data_profile": prof_file,
                   "mining_insight": _insight("binary_cls"), "training_data_sha256": "sha-exact"}
        check_dual(q_exact, "rf-same-file", "same_file", 420)

        # 2. Self-task exclusion: querying with thread_id == "rf-same-file" falls back to same_schema (most recent)
        q_self = {**q_exact, "thread_id": "rf-same-file"}
        check_dual(q_self, "rf-schema-new", "same_schema", 350)

        # 3. same_schema picks most recent ("rf-schema-new", 0.72), NOT higher metric ("rf-schema-old", 0.92)
        q_schema = {**q_exact, "thread_id": "new-2", "data_profile": prof_schema, "training_data_sha256": "sha-new"}
        check_dual(q_schema, "rf-schema-new", "same_schema", 350)

        # 4. similar_intent across different columns/schema picks "rf-similar-high-metric"
        prof_diff = _profile([("z1", "float64"), ("z2", "float64"), ("y", "int64")], rows=500)
        q_intent = {"thread_id": "new-3", "model_kind": "random_forest", "task_type": "binary_cls",
                    "user_raw": "帮我预测客户是否退货", "data_profile": prof_diff,
                    "mining_insight": _insight("binary_cls", num=["z1", "z2"], cat=[], target="y", rows=500),
                    "training_data_sha256": "sha-brand-new"}
        check_dual(q_intent, "rf-similar-high-metric", "similar_intent", 500)

        # 5. Unrelated file + schema + intent -> None (normal baseline)
        q_unrelated = {**q_intent, "thread_id": "new-4", "user_raw": "Completely unrelated weather forecast"}
        check_dual(q_unrelated, None, None, 200)

        # 6. Incompatible model_kind / task_type -> None
        q_bad_kind = {**q_exact, "thread_id": "new-5", "model_kind": "linear"}
        check_dual(q_bad_kind, None, None, None)
        q_bad_task = {**q_exact, "thread_id": "new-6", "task_type": "multi_cls",
                      "mining_insight": _insight("multi_cls")}
        check_dual(q_bad_task, None, None, None)

    def test_four_families_parameter_transfer_transform_validation_and_base_isolation(self):
        # Verify all 4 model families adopt non-default hyperparameters into real config headers,
        # keep model_kind and base skills identical with/without snapshot, and validate CatBoost transforms.
        for kind, task in (
            ("ann", "binary_cls"),
            ("linear", "binary_cls"),
            ("linear", "regression"),
            ("random_forest", "regression"),
            ("catboost", "binary_cls"),
        ):
            with self.subTest(kind=kind, task=task):
                sub_lessons = self.root / f"fam-{kind}-{task}" / "lessons"
                sub_db = sub_lessons.parent / S.DB_NAME
                with (
                    patch.object(memory_agent, "LESSONS_DIR", sub_lessons),
                    patch.multiple(mining_memory, LESSONS_DIR=sub_lessons, ENTRIES_DIR=self.root / f"fam-{kind}-{task}" / "entries"),
                ):
                    p0 = _family_plan(kind, task, non_default=False)
                    p1 = _family_plan(kind, task, non_default=True)
                    self._deliver_task(
                        thread_id=f"src-{kind}-{task}", kind=kind, task=task, delivered_idx=1,
                        smoke_passed=True, user_raw="预测用户复购行为",
                        rounds_spec=[
                            {"round": 0, "plan": p0, "score": 0.62},
                            {"round": 1, "plan": p1, "score": 0.78, "actions": ["add_capacity"]},
                        ],
                    )
                    C.rebuild(lesson_dir=sub_lessons, db_path=sub_db)

                    # Same-schema query: full parameter reuse
                    ins_same = _insight(task)
                    prof_same = _profile([("x1", "float64"), ("x2", "float64"), ("region", "object"),
                                          ("tier", "object"), ("target", "float64" if task == "regression" else "int64")])
                    q_same = {
                        "thread_id": f"dst-same-{kind}-{task}", "model_kind": kind, "task_type": task,
                        "user_raw": "预测用户复购行为", "data_profile": prof_same, "mining_insight": ins_same,
                    }
                    # Base isolation: model_select and skill_select identical regardless of snapshot
                    available = ["ann", "linear", "random_forest", "catboost"]
                    d_with = select_model_kind(f"用 {kind} 预测用户复购行为", 800, task, available)
                    s_with = select_ml_skills(ins_same, kind)
                    with patch.object(memory_agent, "LESSONS_DIR", self.root / "empty-lessons"):
                        d_without = select_model_kind(f"用 {kind} 预测用户复购行为", 800, task, available)
                        s_without = select_ml_skills(ins_same, kind)
                        base_out, _ = self._plan_with(deepcopy(q_same), engine="wiki", llm_fail=True)
                    self.assertEqual(d_with["model_kind"], d_without["model_kind"])
                    self.assertEqual(s_with, s_without)
                    self.assertNotIn("baseline_source", base_out)

                    out, _ = self._plan_with(deepcopy(q_same), engine="wiki", llm_fail=True)
                    plan = out["training_plan"]
                    self.assertIn("baseline_source", out)
                    self.assertNotIn("baseline_source", plan)
                    header = config_header_for({**q_same, "training_plan": plan}, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR)
                    if kind == "ann":
                        self.assertEqual(plan["hidden_layers"], [192, 96])
                        self.assertEqual(plan["weight_decay"], 0.0005)
                        self.assertEqual(plan["lr_scheduler"], "step")
                        self.assertIn("HIDDEN_LAYERS = [192, 96]", header)
                        self.assertIn("WEIGHT_DECAY = 0.0005", header)
                        self.assertIn("LR_SCHEDULER = 'step'", header)
                    elif kind == "linear":
                        self.assertEqual(out["baseline_source"]["unadopted_fields"], {})
                        if task == "regression":
                            self.assertEqual(plan["alpha"], 10.0)
                            self.assertIn("ALPHA = 10.0", header)
                        else:
                            self.assertEqual(plan["C"], 0.03)
                            self.assertIn("C = 0.03", header)
                    elif kind == "random_forest":
                        self.assertEqual(plan["n_estimators"], 400)
                        self.assertEqual(plan["max_depth"], 12)
                        self.assertIn("N_ESTIMATORS = 400", header)
                        self.assertIn("MAX_DEPTH = 12", header)
                    elif kind == "catboost":
                        self.assertEqual(plan["depth"], 7)
                        self.assertEqual(plan["l2_leaf_reg"], 12)
                        self.assertEqual(plan["transform"]["output"], "__ming_ratio")
                        self.assertIn("'depth': 7", header)
                        self.assertIn("'__ming_ratio'", header)

                        # Cross-column similar_intent: column-independent hyperparams adopted,
                        # missing-column transform skipped with unadopted reason.
                        ins_diff = _insight(task, num=["amount", "count"], cat=["city"], target="churn")
                        prof_diff = _profile([("amount", "float64"), ("count", "float64"),
                                              ("city", "object"), ("churn", "int64")], rows=650)
                        q_diff = {
                            "thread_id": "dst-diff-cb", "model_kind": "catboost", "task_type": task,
                            "user_raw": "帮我预测用户复购行为", "data_profile": prof_diff,
                            "mining_insight": ins_diff,
                        }
                        out_diff, _ = self._plan_with(q_diff, engine="wiki")
                        self.assertEqual(out_diff["training_plan"]["depth"], 7)
                        self.assertEqual(out_diff["training_plan"]["l2_leaf_reg"], 12)
                        self.assertNotIn("transform", out_diff["training_plan"])
                        self.assertEqual(out_diff["baseline_source"]["match_tier"], "similar_intent")
                        self.assertEqual(out_diff["baseline_source"]["unadopted_fields"].get("transform"),
                                         "missing_column")

                        # Wrong dtype for ratio transform (x1/x2 are categorical instead of numeric)
                        ins_bad_dtype = _insight(task, num=["amount"], cat=["x1", "x2"], target="churn")
                        prof_bad_dtype = _profile([("amount", "float64"), ("x1", "object"),
                                                   ("x2", "object"), ("churn", "int64")], rows=650)
                        out_dtype, _ = self._plan_with({**q_diff, "thread_id": "dst-bad-dtype",
                                                        "data_profile": prof_bad_dtype,
                                                        "mining_insight": ins_bad_dtype}, engine="wiki")
                        self.assertEqual(out_dtype["baseline_source"]["unadopted_fields"].get("transform"),
                                         "incompatible_column_type")

    def test_ann_planning_llm_success_override_and_non_schema_backfill(self):
        p0 = _family_plan("ann", "regression", non_default=False)
        p1 = _family_plan("ann", "regression", non_default=True)
        self._deliver_task(
            thread_id="ann-reg-src", kind="ann", task="regression", delivered_idx=1,
            smoke_passed=True, user_raw="预测季度销售额",
            rounds_spec=[
                {"round": 0, "plan": p0, "score": 0.55},
                {"round": 1, "plan": p1, "score": 0.81, "actions": ["add_capacity", "change_loss"]},
            ],
        )
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)

        ins = _insight("regression")
        prof = _profile([("x1", "float64"), ("x2", "float64"), ("region", "object"),
                         ("tier", "object"), ("target", "float64")])
        q = {"thread_id": "ann-reg-dst", "model_kind": "ann", "task_type": "regression",
             "user_raw": "预测季度销售额", "data_profile": prof, "mining_insight": ins}

        # LLM adopts hidden_layers/activation/lr but overrides batch_size=32 -> 64 becomes overridden_by_planner;
        # non-schema fields (weight_decay, grad_clip, lr_scheduler, loss_function=smooth_l1) MUST be backfilled!
        llm_resp = TrainingPlanModel(
            hidden_layers=[192, 96], activation="tanh", optimizer="sgd",
            learning_rate=0.004, batch_size=32, num_epochs=35,
            use_dropout=True, dropout_p=0.35, use_batchnorm=False,
            planner_reasoning="Adopted snapshot architecture with batch size 32.",
        )
        out_ok, stub = self._plan_with(deepcopy(q), engine="wiki", llm_response=llm_resp)
        self.assertTrue(stub.prompts and "ann-reg-src" in stub.prompts[0])
        plan_ok = out_ok["training_plan"]
        self.assertEqual(plan_ok["hidden_layers"], [192, 96])
        self.assertEqual(plan_ok["activation"], "tanh")
        self.assertEqual(plan_ok["weight_init"], "xavier")
        self.assertEqual(plan_ok["batch_size"], 32)
        self.assertEqual(plan_ok["weight_decay"], 0.0005)
        self.assertEqual(plan_ok["grad_clip"], 1.5)
        self.assertEqual(plan_ok["lr_scheduler"], "step")
        self.assertEqual(plan_ok["lr_scheduler_params"], {"step_size": 8, "gamma": 0.5})
        self.assertEqual(plan_ok["loss_function"], "smooth_l1")
        self.assertEqual(plan_ok["early_stop_patience"], 14)
        self.assertFalse(plan_ok["use_class_weight"])  # classification-only stays False on regression
        src = out_ok["baseline_source"]
        self.assertEqual(src["unadopted_fields"].get("batch_size"), "overridden_by_planner")
        for field in ("hidden_layers", "weight_decay", "grad_clip", "lr_scheduler", "loss_function"):
            self.assertIn(field, src["adopted_fields"])
        hdr = config_header_for({**q, "training_plan": plan_ok}, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR)
        self.assertIn("LOSS_FUNCTION = 'smooth_l1'", hdr)
        self.assertIn("GRAD_CLIP = 1.5", hdr)
        self.assertIn("LR_SCHEDULER = 'step'", hdr)

        # LLM failure fallback overlays ALL validated snapshot parameters onto build_baseline_plan
        out_fb, _ = self._plan_with(deepcopy(q), engine="wiki", llm_fail=True)
        plan_fb = out_fb["training_plan"]
        self.assertEqual(plan_fb["hidden_layers"], [192, 96])
        self.assertEqual(plan_fb["batch_size"], 64)
        self.assertEqual(plan_fb["weight_decay"], 0.0005)
        self.assertEqual(plan_fb["loss_function"], "smooth_l1")
        self.assertEqual(plan_fb["weight_init"], "xavier")

    def test_refine_dedup_skip_and_lessons_http_graph_detail_and_status(self):
        p0 = _family_plan("catboost", "binary_cls", non_default=False)
        p1 = _family_plan("catboost", "binary_cls", non_default=True)
        self._deliver_task(
            thread_id="http-snap-1", kind="catboost", task="binary_cls", delivered_idx=1,
            smoke_passed=True, user_raw="预测退货风险",
            rounds_spec=[
                {"round": 0, "plan": p0, "score": 0.60},
                {"round": 1, "plan": p1, "score": 0.74, "actions": ["add_capacity"],
                 "diagnosis": "underfit", "reason": "deepen tree | check gain\nsecond line"},
            ],
        )
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)

        with S.open_db(self.db) as conn:
            pats = S.list_patterns(conn)
            snap_pat = next(p for p in pats if "act:snapshot:" in p["signature"])
            non_snap = next(p for p in pats if "act:snapshot:" not in p["signature"])

        # Refine must skip snapshot with 0 LLM calls; dedup must ignore snapshot with 0 calls
        writer_calls = []
        self.assertEqual(RF.refine_one(snap_pat["id"], db_path=self.db,
                                       writer=lambda *a, **k: writer_calls.append(a)), "skipped_snapshot")
        self.assertEqual(writer_calls, [])

        class _BoomEmb:
            def embed_documents(self, texts):
                raise AssertionError(f"dedup should never embed snapshot: {texts}")

        dd = D.run_dedup([snap_pat["id"]], db_path=self.db, embedder=_BoomEmb(),
                         judge=lambda *a: (_ for _ in ()).throw(AssertionError("judge called")))
        self.assertEqual(dd["patterns"], 0)

        req = SimpleNamespace(headers={})
        # GET /lessons/graph: snapshot appears as normal node without Markdown table text
        graph = H.lessons_graph(req, intent="mining", decision_point="planning")
        node = next(n for n in graph["nodes"] if n["id"] == snap_pat["id"])
        self.assertEqual(node["type"], "pattern")
        self.assertNotIn("| --- |", json.dumps(node, ensure_ascii=False))

        # GET /lessons/pattern/{id}: bilingual trajectory_markdown equals shared formatter; non-snapshot returns None
        for lang, expected_header in (("zh", ["轮次", "指标", "动作", "判断原因"]),
                                      ("en", ["Round", "Metric", "Action", "Rationale"])):
            with self.subTest(lang=lang), patch.dict(os.environ, {"APP_LANG": lang}):
                reset_cache()
                detail = H.lessons_pattern(req, snap_pat["id"])
                self.assertIsNotNone(detail["trajectory"])
                self.assertEqual(detail["trajectory_markdown"],
                                 render_trajectory_markdown(detail["trajectory"], include_heading=False))
                hdr, rows = _extract_table(detail["trajectory_markdown"])
                self.assertEqual(hdr, expected_header)
                self.assertEqual(len(rows), 1)
                self.assertIn(r"deepen tree \| check gain second line", rows[0][3])
                if lang == "en":
                    self.assertIsNone(HAN.search(detail["trajectory_markdown"]), detail["trajectory_markdown"])

                other_detail = H.lessons_pattern(req, non_snap["id"])
                self.assertIsNone(other_detail["trajectory_markdown"])
                self.assertIsNone(other_detail["trajectory"])

        # Manual status retired hides snapshot from wiki retrieval (even after rebuild); active restores it
        query = {"thread_id": "task-after-status", "model_kind": "catboost", "task_type": "binary_cls",
                 "user_raw": "预测退货风险", "data_profile": _profile([("x1", "float64"), ("x2", "float64"),
                 ("region", "object"), ("tier", "object"), ("target", "int64")]),
                 "mining_insight": _insight("binary_cls")}
        self.assertIsNotNone(R.find_trajectory_snapshot(query, db_path=self.db, lesson_dir=self.lessons))
        H.lessons_set_status(req, snap_pat["id"], H.StatusBody(status="retired", note="testing"))
        self.assertIsNone(R.find_trajectory_snapshot(query, db_path=self.db, lesson_dir=self.lessons))
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)
        self.assertIsNone(R.find_trajectory_snapshot(query, db_path=self.db, lesson_dir=self.lessons))
        H.lessons_set_status(req, snap_pat["id"], H.StatusBody(status="active", note="restore"))
        self.assertIsNotNone(R.find_trajectory_snapshot(query, db_path=self.db, lesson_dir=self.lessons))


class A4JointAcceptanceTests(TrajectorySnapshotBase):
    def test_end_to_end_canonical_walkthrough_report_single_round_and_task_b(self):
        """Canonical walkthrough from 00_开发计划与验收.md:
        Baseline 0.60 -> R1 add_capacity (depth 5->6) 0.70 [delivered] -> R2 add_capacity
        (depth 6->7) 0.62 [negative -0.08] -> R3 add_regularization (l2 3->6 from R2) 0.68 [positive +0.06].
        """
        base_p = _family_plan("catboost", "binary_cls", non_default=False)
        p1 = {**base_p, "depth": 6}
        p2 = {**base_p, "depth": 7}
        p3 = {**p2, "l2_leaf_reg": 6}

        res_a = self._deliver_task(
            thread_id="task-a-canonical",
            kind="catboost",
            task="binary_cls",
            user_raw="预测订单是否退货",
            delivered_idx=1,
            smoke_passed=True,
            verdict_passed=False,
            rounds_spec=[
                {"round": 0, "plan": base_p, "score": 0.60},
                {"round": 1, "plan": p1, "score": 0.70, "parent_round": 0,
                 "actions": ["add_capacity"], "diagnosis": "underfit", "reason": "underfit on validation"},
                {"round": 2, "plan": p2, "score": 0.62, "parent_round": 1,
                 "actions": ["add_capacity"], "diagnosis": "underfit", "reason": "try deeper trees"},
                {"round": 3, "plan": p3, "score": 0.68, "parent_round": 2,
                 "actions": ["add_regularization"], "diagnosis": "overfit", "reason": "regularize deeper trees"},
            ],
        )

        # 1. Report checks (zh + en parity): 3 executed rows, badge on Round 1 only
        traj_a = res_a["training_trajectory"]
        self.assertEqual(traj_a["delivered_round"], 1)
        self.assertEqual(traj_a["highest_scoring_round"], 1)
        zh_report = Path(res_a["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
        zh_hdr, zh_rows = _extract_table(zh_report)
        self.assertEqual(zh_hdr, ["轮次", "指标", "动作", "判断原因"])
        self.assertEqual(len(zh_rows), 3)
        self.assertIn("交付最佳轮", zh_rows[0][0])
        self.assertEqual(zh_report.count("交付最佳轮"), 1)
        self.assertIn("0.7000", zh_rows[0][1])
        self.assertIn("0.6200", zh_rows[1][1])
        self.assertIn("0.6800", zh_rows[2][1])

        with patch.dict(os.environ, {"APP_LANG": "en"}):
            reset_cache()
            en_md = render_trajectory_markdown(traj_a, include_heading=True)
            en_hdr, en_rows = _extract_table(en_md)
            self.assertEqual(en_hdr, ["Round", "Metric", "Action", "Rationale"])
            self.assertEqual(len(en_rows), len(zh_rows))
            self.assertIn("Best delivered round", en_rows[0][0])
            self.assertIsNone(HAN.search(en_md), en_md)
        reset_cache()

        # 2. Single-round events: R1 practice (+0.10), R2 anti_pattern (-0.08, depth 6->7),
        #    R3 practice (+0.06 vs true parent R2 even though 0.68 < 0.70).
        all_recs = list(iter_lesson_records(self.lessons, intent="mining"))
        opt_recs = sorted(
            [r for r in all_recs if r.get("stage") == "optimize_round"],
            key=lambda r: r["evidence"]["round"],
        )
        self.assertEqual(len(opt_recs), 3)
        self.assertEqual([(r["evidence"]["round"], r["evidence"]["parent_round"], r["kind"],
                           round(r["outcome"]["after"] - r["outcome"]["before"], 2)) for r in opt_recs],
                         [(1, 0, "practice", 0.10), (2, 1, "anti_pattern", -0.08), (3, 2, "practice", 0.06)])
        self.assertEqual(opt_recs[1]["action"]["detail"]["parameter_changes"],
                         {"depth": {"before": 6, "after": 7}})

        # 3. Trajectory snapshot stores delivered Round 1 (depth=6, l2_leaf_reg=3), NOT Round 3
        snaps = [r for r in all_recs if r.get("stage") == "trajectory_snapshot"]
        self.assertEqual(len(snaps), 1)
        snap_det = snaps[0]["action"]["detail"]
        self.assertTrue(snap_det["eligible"])
        self.assertEqual(snap_det["delivered_round"], 1)
        self.assertEqual(snap_det["training_plan"]["depth"], 6)
        self.assertEqual(snap_det["training_plan"]["l2_leaf_reg"], 3)

        # 4. Compile Wiki -> Task B round-0 planning borrows Round 1 (depth=6) AND
        #    Task B optimization starting from depth=6 avoids harmful depth 6->7!
        C.rebuild(lesson_dir=self.lessons, db_path=self.db)
        ins_b = _insight("binary_cls")
        prof_b = _profile([("x1", "float64"), ("x2", "float64"), ("region", "object"),
                           ("tier", "object"), ("target", "int64")])
        task_b = {
            "thread_id": "task-b-follow",
            "model_kind": "catboost",
            "task_type": "binary_cls",
            "user_raw": "预测订单是否退货",
            "data_profile": prof_b,
            "mining_insight": ins_b,
            "selected_skills": [train_skill_for("catboost", "binary_cls")],
        }
        planned_b, _ = self._plan_with(deepcopy(task_b), engine="wiki")
        self.assertEqual(planned_b["training_plan"]["depth"], 6)
        self.assertEqual(planned_b["training_plan"]["l2_leaf_reg"], 3)
        self.assertEqual(planned_b["baseline_source"]["source_thread_id"], "task-a-canonical")
        self.assertEqual(planned_b["baseline_source"]["source_round"], 1)

        # Task B round 0 runs with depth=6, gets diagnosis underfit with [add_capacity, add_regularization]:
        # Round 2's anti_pattern (depth 6->7) must steer optimize_dispatch away from add_capacity!
        dispatch_state = {
            **task_b,
            "training_plan": planned_b["training_plan"],
            "baseline_source": planned_b["baseline_source"],
            "diagnosis": "underfit",
            "train_metrics": {"task_type": "binary_cls", "f1_macro": 0.69,
                              "primary_metric_name": "f1_macro", "val_metric_final": 0.69},
            "outer_review": {"passed": False, "primary_metric_name": "f1_macro",
                             "primary_metric_value": 0.69, "threshold": 0.80, "diagnosis": "underfit"},
            "optimize_directive": {"recommended_actions": ["add_capacity", "add_regularization"],
                                   "reason": "underfit"},
        }
        dispatched = optimize_dispatch.create_optimize_dispatch_node()(dispatch_state)
        self.assertEqual(dispatched["optimize_history"][-1]["actions"], ["add_regularization"])
        self.assertEqual(dispatched["training_plan"]["depth"], 6)
        self.assertEqual(dispatched["training_plan"]["l2_leaf_reg"], 6)
        self.assertTrue(dispatched["optimize_history"][-1]["applied_lessons"])

    def test_weak_delta_feature_escalation_failed_round_and_legacy_coexistence(self):
        # 1. Weak-delta control (0.600 -> 0.604 with OPTIMIZE_MIN_DELTA=0.01):
        #    Report has 1 row; single-round admits 0 events; snapshot IS written and reusable.
        p0 = _family_plan("random_forest", "binary_cls", non_default=False)
        p1 = {**p0, "n_estimators": 400}
        res_weak = self._deliver_task(
            thread_id="weak-delta-task", kind="random_forest", task="binary_cls",
            user_raw="预测会员续费", delivered_idx=0, smoke_passed=True, verdict_passed=False,
            rounds_spec=[
                {"round": 0, "plan": p0, "score": 0.600},
                {"round": 1, "plan": p1, "score": 0.604, "actions": ["add_capacity"], "reason": "small gain"},
            ],
        )
        weak_report = Path(res_weak["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
        _, weak_rows = _extract_table(weak_report)
        self.assertEqual(len(weak_rows), 1)
        weak_recs = [r for r in iter_lesson_records(self.lessons, intent="mining")
                     if r.get("thread_id") == "weak-delta-task"]
        self.assertEqual([r for r in weak_recs if r.get("stage") == "optimize_round"], [])
        weak_snaps = [r for r in weak_recs if r.get("stage") == "trajectory_snapshot"]
        self.assertEqual(len(weak_snaps), 1)
        self.assertTrue(weak_snaps[0]["action"]["detail"]["eligible"])

        # 2. Feature escalation from best round with changed validation_id + failed round:
        #    Failed round renders 失败/Failed with no score; changed validation_id has delta=None
        #    and produces NO single-round optimize event; unexecuted suggestion never enters table.
        p_lin0 = _family_plan("linear", "regression", non_default=False)
        p_lin1 = {**p_lin0, "alpha": 10.0}
        res_esc = self._deliver_task(
            thread_id="esc-fail-task", kind="linear", task="regression",
            user_raw="预测单价趋势", delivered_idx=0, smoke_passed=True, verdict_passed=False,
            rounds_spec=[
                {"round": 0, "plan": p_lin0, "score": 0.68, "validation_id": "split-v1"},
                {"round": 1, "plan": p_lin1, "score": None, "error": "RuntimeError: exploded",
                 "parent_round": 0, "actions": ["add_regularization"], "validation_id": "split-v1"},
                {"round": 2, "plan": p_lin0, "score": 0.79, "parent_round": 0,
                 "actions": ["escalate→feature"], "validation_id": "split-v2",
                 "reason": "feature transform changed validation matrix"},
            ],
        )
        traj_esc = res_esc["training_trajectory"]
        self.assertIsNone(traj_esc["rounds"][1]["metric_value"])
        self.assertEqual(traj_esc["rounds"][2]["parent_round"], 0)
        self.assertIsNone(traj_esc["rounds"][2]["delta"])
        esc_report = Path(res_esc["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
        _, esc_rows = _extract_table(esc_report)
        self.assertEqual(len(esc_rows), 2)
        self.assertEqual(esc_rows[0][1], "失败")
        self.assertIn("0.7900", esc_rows[1][1])
        esc_opts = [r for r in iter_lesson_records(self.lessons, intent="mining")
                    if r.get("thread_id") == "esc-fail-task" and r.get("stage") == "optimize_round"]
        self.assertEqual(esc_opts, [])
        # Failed round with stale score & stale delta must have both cleared in harvested snapshot
        stale_failed_state = {
            "thread_id": "stale-fail-snap",
            "model_kind": "linear",
            "task_type": "regression",
            "training_trajectory": {
                "thread_id": "stale-fail-snap",
                "model_kind": "linear",
                "task_type": "regression",
                "delivered_round": 0,
                "delivery_verified": True,
                "rounds": [
                    {"round": 0, "status": "succeeded", "metric_name": "r2", "metric_value": 0.70,
                     "training_plan": p_lin0},
                    {"round": 1, "status": "failed", "metric_name": "r2", "metric_value": 0.99,
                     "delta": 0.29, "actions": ["add_regularization"], "training_plan": p_lin1},
                ],
            },
        }
        stale_snap = harvest_trajectory_snapshot(stale_failed_state, skill="linear_regression", usability="marginal")
        self.assertIsNotNone(stale_snap)
        failed_compact = stale_snap["action"]["detail"]["rounds"][1]
        self.assertIsNone(failed_compact["metric_value"])
        self.assertIsNone(failed_compact["delta"])

        # 3. Legacy L1 coexistence: pre-A2 tied optimize_history + legacy train_verdict
        legacy_tie = {
            "skill": "rf_classification",
            "lesson": "[binary_cls] legacy tie",
            "thread_id": "legacy-old-1",
            "intent": "mining",
            "stage": "optimize_round",
            "decision_point": "optimize",
            "kind": "anti_pattern",
            "scene": {"task_type": "binary_cls", "model_kind": "random_forest", "diagnosis": "overfit"},
            "action": {"category": "hparam:add_regularization", "detail": {}},
            "outcome": {"metric": "f1_macro", "before": 0.6, "after": 0.6, "direction": "higher", "effective": False},
            "evidence": {"source": "optimize_history", "thread_id": "legacy-old-1"},
        }
        legacy_verdict = {
            "skill": "rf_classification",
            "lesson": "[binary_cls] 样本~800 特征~4 用 n_estimators=200 达标（f1_macro=0.85）",
            "thread_id": "legacy-old-2",
            "intent": "mining",
            "stage": "train_verdict",
            "error_digest": "",
        }
        write_lesson(self.lessons, "legacy", legacy_tie)
        write_lesson(self.lessons, "legacy", legacy_verdict)
        stat = C.rebuild(lesson_dir=self.lessons, db_path=self.db)
        self.assertGreaterEqual(stat["skipped_rounds"], 1)
        # Weak-delta snapshot still cleanly retrievable after rebuild alongside legacy records
        q_rf = {"thread_id": "rf-new-after-legacy", "model_kind": "random_forest", "task_type": "binary_cls",
                "user_raw": "预测会员续费", "data_profile": _profile([("x1", "float64"), ("x2", "float64"),
                ("region", "object"), ("tier", "object"), ("target", "int64")]),
                "mining_insight": _insight("binary_cls")}
        hit = lookup_baseline_snapshot(q_rf, lesson_dir=self.lessons, db_path=self.db)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["event"]["thread_id"], "weak-delta-task")

    def test_real_device_fixes_and_ui_observability(self):
        from v3.ann_agents.agents.model_select import decide
        from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node
        from v3.ann_agents.agents.mining_planning_agent import create_mining_planning_node
        from v3.ann_agents.trajectory_report import render_trajectory_markdown
        from v3.lesson_wiki import compiler as C, dedup as D, store as S
        from v3.infra.i18n import reset_cache

        # 1. model_select ASCII boundaries: Chinese-adjacent ANN/RF/MLP/linear + English neural network
        avail = ["ann", "random_forest", "linear", "catboost"]
        for text, expected_kind in (
            ("用ANN训练一个模型", "ann"),
            ("帮我训练一个ANN模型", "ann"),
            ("训练MLP", "ann"),
            ("train a neural network on this table", "ann"),
            ("用RF预测", "random_forest"),
            ("用linear分类", "linear"),
        ):
            out = decide(text, 500, "binary_cls", avail)
            self.assertEqual(out["model_kind"], expected_kind, text)
            self.assertTrue(out["named_by_user"], text)
        for text in ("performance 预测", "bridge 预测", "ann_22fee0e8"):
            out = decide(text, 500, "binary_cls", avail)
            self.assertFalse(out["named_by_user"], text)

        # 2. dedup.apply_judgments must NOT retire distinct mining/optimize transitions or structured vs legacy
        with S.open_db(self.db, write=True) as conn:
            now = "2026-11-23 17:00:00"
            sig_a = "mining|optimize|binary_cls|n:500-2k|f:<10|imb:_|diag:overfit|model:ann|metric:f1_macro|parameters:aaa|act:hparam:add_regularization+tune_lr"
            sig_b = "mining|optimize|binary_cls|n:500-2k|f:<10|imb:_|diag:overfit|model:ann|metric:f1_macro|parameters:bbb|act:hparam:add_regularization+reduce_capacity"
            sig_legacy = "mining|optimize|binary_cls|n:500-2k|f:<10|imb:_|diag:imbalance|act:hparam:balance_data"
            sig_cb = "mining|optimize|binary_cls|n:500-2k|f:<10|imb:_|diag:imbalance|model:catboost|target:t|metric:f1_macro|parameters:ccc|act:hparam:balance_data"
            for pid, sig, cnt in (
                ("pat_opt_a", sig_a, 1),
                ("pat_opt_b", sig_b, 2),
                ("pat_opt_legacy", sig_legacy, 5),
                ("pat_opt_cb", sig_cb, 1),
            ):
                conn.execute(
                    "INSERT INTO patterns(id, pattern_key, signature, intent, decision_point, kind, scope,"
                    " title, rule, why, instead, effect, examples, skills, stats, status, version, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, pid, sig, "mining", "optimize", "anti_pattern", "global",
                     pid, pid, "", "", "{}", "[]", "[]",
                     json.dumps({"instances": cnt}), "active", 1, now),
                )
            chash = D.config_hash()
            pats = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM patterns")}
            for a, b in (("pat_opt_a", "pat_opt_b"), ("pat_opt_cb", "pat_opt_legacy")):
                th = D._pair_text_hash(pats[a], pats[b])
                conn.execute(
                    "INSERT INTO judged_pairs(pair_key, a, b, decision, confidence, reason,"
                    " config_hash, text_hash, model, judged_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (D.pair_key(a, b), min(a, b), max(a, b), "merge", "high", "test", chash, th, "stub", now),
                )
            D.apply_judgments(conn, chash=chash)
            for pid in ("pat_opt_a", "pat_opt_b", "pat_opt_legacy", "pat_opt_cb"):
                self.assertEqual(S.get_pattern(conn, pid)["status"], "active", pid)
            sup = conn.execute("SELECT src, dst FROM edges WHERE type='supersedes'").fetchall()
            vo = conn.execute("SELECT src, dst FROM edges WHERE type='variant_of'").fetchall()
            self.assertEqual(sup, [])
            self.assertEqual(len(vo), 2)

        # 3. Non-ANN action labels avoid neural-net terms (Dropout/BatchNorm)
        rf_traj = {
            "model_kind": "random_forest",
            "delivered_round": 0,
            "selection_reason": "highest_validation_score",
            "rounds": [
                {"round": 0, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.4899},
                {"round": 1, "status": "succeeded", "metric_name": "f1_macro", "metric_value": 0.4899,
                 "actions": ["add_regularization", "reduce_capacity"], "reason": "imbalance"},
            ],
        }
        for lang in ("zh", "en"):
            with patch.dict(os.environ, {"APP_LANG": lang}, clear=False):
                reset_cache()
                md = render_trajectory_markdown(rf_traj, include_heading=False)
                self.assertNotIn("Dropout", md)
                self.assertNotIn("BatchNorm", md)
                if lang == "en":
                    self.assertIsNone(HAN.search(md))

        # 4. UI retrieval messages (trajectory snapshot miss/hit + single-round miss/consulted/applied)
        #    and itemized consolidation report + progress message in both zh and en
        p0 = {**_family_plan("random_forest", "binary_cls"), "n_estimators": 200, "min_samples_leaf": 1}
        p1 = {**p0, "min_samples_leaf": 3}
        p2 = {**p1, "n_estimators": 400}
        for lang in ("zh", "en"):
            with self.subTest(lang=lang), patch.dict(os.environ, {"APP_LANG": lang, "LESSON_ENGINE": "wiki"}, clear=False):
                reset_cache()
                # Snapshot miss under wiki emits specific trajectory_snapshot lessons_consulted
                plan_events = []
                plan_node = create_mining_planning_node("http://unused", "sk-unused", "stub")
                st_plan = {
                    "thread_id": f"ui-plan-{lang}",
                    "model_kind": "random_forest",
                    "task_type": "binary_cls",
                    "user_raw": "首次建模预测",
                    "data_profile": _profile([("u1", "float64"), ("u2", "float64"), ("y", "int64")]),
                    "mining_insight": _insight("binary_cls"),
                }
                with patch("v3.ann_agents.agents.mining_planning_agent.get_stream_writer", return_value=plan_events.append):
                    plan_node(st_plan)
                snap_ev = next((e for e in plan_events if e.get("decision_point") == "trajectory_snapshot"), None)
                self.assertIsNotNone(snap_ev)
                self.assertEqual(snap_ev["total"], 0)
                if lang == "zh":
                    self.assertIn("历史优化动作轨迹经验", snap_ev["message"])
                else:
                    self.assertIn("trajectory experience", snap_ev["message"].lower())
                    self.assertIsNone(HAN.search(snap_ev["message"]))

                # Single-round optimize miss emits specific message
                opt_events = []
                opt_node = create_optimize_dispatch_node()
                with patch("v3.ann_agents.agents.optimize_dispatch.safe_stream_writer", return_value=opt_events.append):
                    opt_node({
                        "thread_id": f"ui-opt-{lang}",
                        "model_kind": "random_forest",
                        "task_type": "binary_cls",
                        "training_plan": p0,
                        "train_metrics": {"f1_macro": 0.65, "val_metric_final": 0.65, "task_type": "binary_cls"},
                        "optimize_directive": {"recommended_actions": ["add_regularization"], "reason": "overfit"},
                        "diagnosis": "overfit",
                        "data_profile": _profile([("u1", "float64"), ("u2", "float64"), ("y", "int64")]),
                        "mining_insight": _insight("binary_cls"),
                    })
                opt_consult = next((e for e in opt_events if e.get("decision_point") == "optimize"), None)
                self.assertIsNotNone(opt_consult)
                if lang == "zh":
                    self.assertIn("单轮优化动作经验", opt_consult["message"])
                else:
                    self.assertIn("single-round optimization", opt_consult["message"].lower())
                    self.assertIsNone(HAN.search(opt_consult["message"]))

                # Consolidation summary in report.md + UI progress event
                mem_events = []
                with patch("v3.ann_agents.agents.mining_memory.safe_stream_writer", return_value=mem_events.append):
                    res = self._deliver_task(
                        thread_id=f"ui-cons-{lang}",
                        kind="random_forest",
                        task="binary_cls",
                        user_raw="test consolidation",
                        delivered_idx=2,
                        rounds_spec=[
                            {"round": 0, "plan": p0, "score": 0.60, "validation_id": "v-same"},
                            {"round": 1, "plan": p1, "score": 0.60, "parent_round": 0,
                             "actions": ["add_regularization"], "validation_id": "v-same"},
                            {"round": 2, "plan": p2, "score": 0.72, "parent_round": 1,
                             "actions": ["add_capacity"], "validation_id": "v-same"},
                            {"round": 3, "plan": p2, "score": 0.73, "parent_round": 2,
                             "actions": ["escalate→feature"], "validation_id": "v-fe"},
                        ],
                    )
                report_text = Path(res["model_artifacts"]["report_path"]).read_text(encoding="utf-8")
                progress_msgs = [e.get("message", "") for e in mem_events if e.get("type") == "progress"]
                mem_done = next(e for e in mem_events if e.get("type") == "memory_done")
                self.assertIn("consolidation", mem_done)
                self.assertEqual(len(mem_done["consolidation"]["optimize_rounds"]), 3)
                self.assertFalse(mem_done["consolidation"]["optimize_rounds"][0]["admitted"])
                self.assertEqual(mem_done["consolidation"]["optimize_rounds"][0]["reason"], "delta_below_threshold")
                self.assertTrue(mem_done["consolidation"]["optimize_rounds"][1]["admitted"])
                self.assertEqual(mem_done["consolidation"]["optimize_rounds"][2]["reason"], "feature_engineering")
                self.assertTrue(mem_done["consolidation"]["snapshot"]["eligible"])
                if lang == "zh":
                    self.assertIn("### 经验沉淀判定", report_text)
                    self.assertIn("第 1 轮：未沉淀", report_text)
                    self.assertIn("第 2 轮：已沉淀", report_text)
                    self.assertIn("第 3 轮：未沉淀", report_text)
                    self.assertTrue(any("经验沉淀完成" in m and "1/3" in m for m in progress_msgs), progress_msgs)
                else:
                    self.assertIn("### Experience consolidation", report_text)
                    self.assertIn("Round 1: Not consolidated", report_text)
                    self.assertIn("Round 2: Consolidated", report_text)
                    self.assertIn("Round 3: Not consolidated", report_text)
                    self.assertTrue(any("Experience consolidated:" in m and "1/3" in m for m in progress_msgs), progress_msgs)
                    traj_and_cons = report_text[
                        report_text.index("## Optimization trajectory"):report_text.index("## Training configuration")
                    ]
                    self.assertIsNone(HAN.search(traj_and_cons), traj_and_cons)
                    for m in progress_msgs:
                        self.assertIsNone(HAN.search(m), m)

                # Snapshot hit message after compilation
                C.rebuild(lesson_dir=self.lessons, db_path=self.db)
                hit_events = []
                st_hit = {
                    "thread_id": f"ui-plan-hit-{lang}",
                    "model_kind": "random_forest",
                    "task_type": "binary_cls",
                    "user_raw": "test consolidation",
                    "data_profile": _profile([("x1", "float64"), ("x2", "float64"),
                                              ("region", "object"), ("tier", "object"), ("target", "int64")]),
                    "mining_insight": _insight("binary_cls"),
                }
                with patch("v3.ann_agents.agents.mining_planning_agent.get_stream_writer", return_value=hit_events.append):
                    plan_node(st_hit)
                snap_hit_ev = next((e for e in hit_events if e.get("decision_point") == "trajectory_snapshot"), None)
                self.assertIsNotNone(snap_hit_ev)
                self.assertEqual(snap_hit_ev["total"], 1)
                self.assertTrue(snap_hit_ev["injected"])
                if lang == "en":
                    self.assertIsNone(HAN.search(snap_hit_ev["message"]))


if __name__ == "__main__":
    unittest.main()
