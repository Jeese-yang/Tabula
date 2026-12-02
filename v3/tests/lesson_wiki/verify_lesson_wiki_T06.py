"""T06 验收：search_patterns + LESSON_ENGINE 开关。离线、不读写生产 memory/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T06

  [1] classic：8 处调用路径（按真实调用的参数形态）返回值与改动前逐字节一致
  [2] wiki + 空库 / 无 decision_point → 退回 classic，结果一致，日志有降级说明
  [3] wiki + 有库：结构更具体的排前；absorbed/retired 不返回；冲突对同时返回且不超半数
  [4] format_patterns 三种 role 措辞
  [5] 配置：默认 classic、非法值按 classic；verify_settings 另跑
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _candidate, _opt_event

os.environ["EMBEDDING_ENABLED"] = "false"
os.environ["LESSON_ENGINE"] = "classic"

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def _prof(rows=800, cols=("地区", "销售额", "是否退货")):
    return {"row_count": rows, "column_count": len(cols),
            "columns": [{"name": c, "dtype": "float64"} for c in cols]}


_STATE = {"task_type": "binary_cls", "model_kind": "ann", "diagnosis": "overfit",
          "user_raw": "预测退货",
          "optimize_metric": "f1_macro",
          "optimize_candidates": [_candidate(a) for a in ("add_regularization", "add_capacity",
                                                          "tune_lr", "more_epochs")],
          "mining_insight": {"n_samples": 800, "n_features": 12,
                             "class_balance": {"0": 0.8, "1": 0.2}},
          "data_profile": _prof()}


def _ev(tid, scene, cat, before, after, when, *, kind=None, lesson=None):
    event = _opt_event(tid, before, after, cat=cat, when=when, scene=scene)
    return {**event, "kind": kind or event["kind"], "lesson": lesson or event["lesson"]}


_SC_FULL = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
            "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}
_SC_PART = {**_SC_FULL, "f_bucket": ">50"}
_SC_OTHER = {**_SC_FULL, "n_bucket": ">10k", "f_bucket": "<10", "imbalance": "high"}


def _classic_fixture(d: Path) -> None:
    """三个子系统的旧形态教训（classic 读这些）。"""
    from v3.tools.lesson_meta import build_lesson_meta, write_lesson
    for intent, skill, lesson in [
        ("analysis", "viz_category", "当生成 bar 图表时，不要选择 x_column='订单编号'"),
        ("analysis", "viz_trend", "趋势图的时间列要先 to_datetime"),
        ("mining", "ann_classification", "[binary_cls] 样本~800 经 3 轮优化仍未达标"),
        ("mining", "rf_classification", "[binary_cls] 样本~800 用 n_estimators=200 达标"),
        ("script", "script_codegen", "业务逻辑必须放在 main() 内部"),
    ]:
        write_lesson(d, skill, {"skill": skill, "lesson": lesson, "thread_id": "fx",
                                **build_lesson_meta(intent=intent, profile=_prof(),
                                                    user_intent="预测退货", stage="x")})


def main() -> int:  # noqa: C901
    from loguru import logger
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import retrieval as R
    from v3.lesson_wiki import store as S

    print("=" * 60)
    print("T06：search_patterns + LESSON_ENGINE 开关")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t06_"))
    old_dir = MA.LESSONS_DIR
    msgs: list[str] = []
    sink = logger.add(lambda m: msgs.append(str(m)), level="INFO")
    try:
        lessons = tmp / "memory" / "lessons"
        _classic_fixture(lessons)
        MA.LESSONS_DIR = lessons

        # 8 处真实调用的参数形态（stage, kwargs）
        calls = [
            ("viz_category", dict(limit=5, profile=_prof(), intent="analysis", user_intent="预测退货")),
            ("viz_category_v2", dict(limit=5, profile=_prof(), intent="analysis", user_intent="")),
            ("viz_trend", dict(limit=3, profile=_prof(), intent="analysis", user_intent="预测退货")),
            ("viz_trend", dict(limit=3, profile=None, intent="analysis", user_intent="")),
            ("viz_category", dict(limit=3, profile=None, intent="analysis")),
            ("ann_classification", dict(limit=5, profile=None, intent="mining", user_intent="预测退货")),
            ("rf_classification", dict(limit=3, profile=_prof(), intent="mining")),
            ("script_codegen", dict(limit=10, profile=_prof(), intent="script", user_intent="预测退货")),
        ]

        # ====================================================
        print("\n[1] classic 逐字节一致")
        # 基准 = 改动前的实现：直接调检索层 + entries 补齐那段（这里 entries 目录不存在，
        # 所以原逻辑等价于 retrieve_lessons(..., lesson_dir=LESSONS_DIR)）
        from v3.tools.lesson_retrieval import retrieve_lessons
        base = [retrieve_lessons(s, limit=kw["limit"], profile=kw.get("profile"),
                                 intent=kw.get("intent"), user_intent=kw.get("user_intent", ""),
                                 lesson_dir=lessons)[:kw["limit"]] for s, kw in calls]
        old_entries = MA.ENTRIES_DIR
        MA.ENTRIES_DIR = tmp / "no_entries"
        now = [MA.get_lessons_for_stage(s, **kw) for s, kw in calls]
        check("★★ LESSON_ENGINE=classic：8 组调用与原逻辑逐字节一致", now == base, f"{now} vs {base}")
        check("防假绿：8 组里至少 6 组有结果", sum(1 for b in base if b) >= 6, f"{base}")
        # 改动前的实现 = git HEAD~ 的函数体；这里直接比对 classic 分支的硬编码期望
        check("classic 结果内容正确（抽查）",
              base[0][0].startswith("当生成 bar 图表时") and base[7] == ["业务逻辑必须放在 main() 内部"],
              f"{base[0]} / {base[7]}")
        os.environ["LESSON_ENGINE"] = "classic"
        check("显式 classic 同样一致", [MA.get_lessons_for_stage(s, **kw) for s, kw in calls] == base)
        os.environ["LESSON_ENGINE"] = "wikii"
        check("拼错的值按 classic", [MA.get_lessons_for_stage(s, **kw) for s, kw in calls] == base)
        db_prod = lessons.parent / S.DB_NAME
        check("classic 不建库", not db_prod.exists())

        # ====================================================
        print("\n[2] wiki 降级")
        os.environ["LESSON_ENGINE"] = "wiki"
        msgs.clear()
        w = [MA.get_lessons_for_stage(s, **kw) for s, kw in calls]
        check("★ wiki + 调用方未给 decision_point → 8 组全部退回 classic，结果一致", w == base)
        check("日志说明『未经 wiki』", any("未经 wiki" in m and "decision_point" in m for m in msgs))
        msgs.clear()
        w2 = MA.get_lessons_for_stage("ann_classification", limit=5, intent="mining",
                                      user_intent="预测退货",
                                      decision_point="optimize", state=_STATE)
        check("★ wiki + 空库（db 不存在）→ 退回 classic", w2 == base[5], f"{w2}")
        check("空库日志说明", any("模式库为空或无匹配" in m for m in msgs))
        check("读路径不建库", not db_prod.exists())

        # ====================================================
        print("\n[3] wiki 有库")
        evs = [
            _ev("a1", _SC_FULL, "hparam:add_regularization", 0.70, 0.76, "2026-11-01 10:00:00",
                lesson="过拟合时加正则（全匹配）"),
            _ev("a2", _SC_PART, "hparam:add_capacity", 0.70, 0.75, "2026-11-01 10:00:01",
                lesson="加容量（部分匹配）"),
            _ev("a3", _SC_OTHER, "hparam:tune_lr", 0.70, 0.79, "2026-11-01 10:00:02",
                lesson="调学习率（完全不同场景）"),
            # 与 a1 同签名、效果相反 → 冲突对
            _ev("a4", _SC_FULL, "hparam:add_regularization", 0.76, 0.70, "2026-11-01 10:00:03",
                lesson="过拟合时加正则反而变差"),
            _ev("a5", _SC_FULL, "hparam:more_epochs", 0.70, 0.74, "2026-11-01 10:00:04",
                lesson="加训练轮数（将被标 absorbed）"),
        ]
        C.compile_events(evs, db_path=db_prod)
        with S.open_db(db_prod, write=True) as conn:
            conn.execute("UPDATE patterns SET status='absorbed' WHERE signature LIKE '%more_epochs'")
        hits = R.search_patterns("mining", "optimize", state=_STATE, limit=4, db_path=db_prod)
        rules = [h["pattern"]["rule"] for h in hits]
        check("★ 结构更具体的排前（全匹配 > 部分 > 不同场景）",
              rules[0] == "过拟合时加正则（全匹配）"
              and rules.index("加容量（部分匹配）") < rules.index("调学习率（完全不同场景）"),
              f"{rules}")
        check("★ absorbed 不返回", "加训练轮数（将被标 absorbed）" not in rules)
        check("★ 冲突对同时返回，且紧跟在主条之后、标 via=conflict",
              len(rules) > 1 and rules[1] == "过拟合时加正则反而变差" and hits[1]["via"] == "conflict",
              f"{[(h['pattern']['rule'], h['via']) for h in hits]}")
        check("结果条数 ≤ limit", len(hits) <= 4)
        h1 = R.search_patterns("mining", "optimize", state=_STATE, limit=1, db_path=db_prod)
        check("limit=1 时冲突配额为 0（不超过 limit 的一半）",
              len(h1) == 1 and h1[0]["via"] == "rank")
        with S.open_db(db_prod, write=True) as conn:
            conn.execute("UPDATE patterns SET status='retired' WHERE rule LIKE '调学习率%'")
        rules2 = [h["pattern"]["rule"] for h in
                  R.search_patterns("mining", "optimize", state=_STATE, limit=5, db_path=db_prod)]
        check("retired 不返回", not any(r.startswith("调学习率") for r in rules2), f"{rules2}")
        check("其他决策点 / 无适配器的 intent → []",
              R.search_patterns("mining", "planning", state=_STATE, db_path=db_prod) == []
              and R.search_patterns("analysis", "planning", state=_STATE, db_path=db_prod) == [])
        # relapse 降权：给部分匹配那条加 relapse，应掉到"完全不同场景"之后
        # （不拿全匹配那条测：它降权后会被冲突对作为 via=conflict 重新带回，测不出排名）
        with S.open_db(db_prod, write=True) as conn:
            conn.execute("UPDATE patterns SET status='active' WHERE rule LIKE '调学习率%'")
            for p in S.list_patterns(conn):
                if p["rule"] == "加容量（部分匹配）":
                    st = {**p["stats"], "relapse_count": 3}
                    conn.execute("UPDATE patterns SET stats=? WHERE id=?", (S.dumps(st), p["id"]))
        rules3 = [h["pattern"]["rule"] for h in
                  R.search_patterns("mining", "optimize", state=_STATE, limit=5, db_path=db_prod)]
        check("relapse_count 高的降权（部分匹配 relapse=3 → 排到不同场景之后）",
              "加容量（部分匹配）" in rules3 and "调学习率（完全不同场景）" in rules3
              and rules3.index("加容量（部分匹配）") > rules3.index("调学习率（完全不同场景）"),
              f"{rules3}")
        msgs.clear()
        got = MA.get_lessons_for_stage("ann_classification", limit=10, intent="mining",
                                       decision_point="optimize", state=_STATE)
        check("★ get_lessons_for_stage wiki 分支命中模式库（不再是 classic 结果）",
              got and got != base[5] and any("加容量" in g for g in got), f"{got}")
        check("条数受 LESSON_PER_DECISION_LIMIT（默认 5）约束", len(got) <= 5)
        check("命中日志", any("教训检索（wiki）" in m and "命中" in m for m in msgs))
        os.environ["LESSON_PER_DECISION_LIMIT"] = "1"
        check("LESSON_PER_DECISION_LIMIT=1 → 1 条",
              len(MA.get_lessons_for_stage("x", limit=10, intent="mining",
                                           decision_point="optimize", state=_STATE)) == 1)
        os.environ.pop("LESSON_PER_DECISION_LIMIT", None)
        # 模式库损坏 → 异常降级
        bad_db = lessons.parent / S.DB_NAME
        bad_db.unlink()
        bad_db.write_text("not a sqlite file")
        msgs.clear()
        g_bad = MA.get_lessons_for_stage("ann_classification", limit=5, intent="mining",
                                         user_intent="预测退货",
                                         decision_point="optimize", state=_STATE)
        check("★ 模式库损坏 → WARNING 并退回 classic", g_bad == base[5]
              and any("wiki）失败，退回 classic" in m for m in msgs), f"{g_bad}")

        # ====================================================
        print("\n[4] format_patterns")
        pat = lambda kind, rule, eff=None, scope="global": {  # noqa: E731
            "pattern": {"kind": kind, "rule": rule, "scope": scope,
                        "effect": eff or {"n": 0, "mean_delta": None}}, "via": "rank"}
        hs = [pat("practice", "加正则", {"n": 4, "mean_delta": 0.05, "win_rate": 0.75,
                                       "metric": "f1_macro"}, scope="schema:abc"),
              pat("anti_pattern", "别加层"), pat("pitfall", "核查列复用")]
        plan = R.format_patterns(hs, role="plan")
        check("plan：带 effect 数字与 scope 提示",
              plan[0] == "可优先：加正则（f1_macro 平均变化 +0.050，4 次中有效 75%）（仅在相同结构的数据上出现过）",
              plan[0])
        check("codegen：只给规则", R.format_patterns(hs, role="codegen")
              == ["可优先：加正则", "避免：别加层", "注意：核查列复用"])
        check("★ review：只给 pitfall、带『仅作核查清单』前缀",
              R.format_patterns(hs, role="review") == [f"{R.REVIEW_PREFIX}核查列复用"])
        check("冲突条带说明",
              "相反" in R.format_patterns([{**hs[1], "via": "conflict"}], role="codegen")[0])
        try:
            R.format_patterns(hs, role="x")
            bad_role = False
        except ValueError:
            bad_role = True
        check("非法 role 抛 ValueError（调用方写错要立刻暴露）", bad_role)
        check("决策点 → 默认 role", (R.role_for("review"), R.role_for("train_codegen"),
                                   R.role_for("optimize")) == ("review", "codegen", "plan"))
        check("结构匹配：_ 段不算命中也不算冲突",
              R.structural_match("m|o|a|n:_|f:x|act:_", "m|o|a|n:y|f:x|act:z") == (2, 0))

        # ====================================================
        print("\n[5] 配置")
        os.environ.pop("LESSON_ENGINE", None)
        from v3.config import lesson_config
        check("默认 wiki / 5（2026-11-08 起默认开知识库；拼错的值仍按 classic，见 [4]）",
              (lesson_config.engine, lesson_config.per_decision_limit) == ("wiki", 5))
        os.environ["LESSON_ENGINE"] = "classic"
        from v3.infra import settings_schema as ss
        keys = {s.key: s for s in ss.SETTINGS}
        check("settings_schema 新组 lesson + 两个键",
              any(g["id"] == "lesson" and g["label"] == "经验知识库" for g in ss.GROUPS)
              and keys["LESSON_ENGINE"].group == "lesson" and keys["LESSON_ENGINE"].apply == "live"
              and keys["LESSON_ENGINE"].options == ["classic", "wiki"]
              and keys["LESSON_PER_DECISION_LIMIT"].default == 5)

    finally:
        logger.remove(sink)
        MA.LESSONS_DIR = old_dir
        if "old_entries" in locals():
            MA.ENTRIES_DIR = old_entries
        for k in ("LESSON_ENGINE", "LESSON_PER_DECISION_LIMIT"):
            os.environ.pop(k, None)
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
