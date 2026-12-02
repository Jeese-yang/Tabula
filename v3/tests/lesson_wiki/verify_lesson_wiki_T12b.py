"""T12b 验收：mining train_codegen 决策点的供给（写代码被打回 → 事件 → 模式 → 写代码时注入）。离线。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T12b

  [1] 内评审 issue 分类：前缀 / 关键词 → 类别；预处理 vs 训练归属
  [2] 沙箱报错：取异常类型；沙箱卡死 / 环境故障不记
  [3] 包装层：累积进 lesson_code_errors，不改节点原返回值的其他键；异常不外抛
  [4] harvest：按 (skill, 类别, 异常) 聚合；预处理挂 ml_preprocessing；不含列名原文
  [5] 编译 + 检索：wiki 下 skill_select 同款查询（train_codegen + scope_skill）能查到；
      换一种模型（linear）查不到 rf 的训练经验，但预处理经验共用
  [6] classic 不受影响：codegen_fix 登记在 WIKI_ONLY_STAGES，classic 检索看不到
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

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


_PROFILE = dict(row_count=2800, column_count=3, columns=[
    dict(name="会员等级", dtype="object"), dict(name="客单价", dtype="float64"),
    dict(name="是否流失", dtype="int64")])


def _state(tid, kind="random_forest", **kw):
    st = dict(thread_id=tid, model_kind=kind, task_type="binary_cls", user_raw="预测流失",
            data_profile=_PROFILE,
            mining_insight=dict(n_samples=2800, n_features=12, task_type="binary_cls",
                    class_balance={"0": 0.7, "1": 0.3}))
    st.update(kw)
    return st


def _q(MA, skill, st):
    return MA.get_lessons_for_stage(skill, limit=3, profile=_PROFILE, intent="mining",
            user_intent="预测流失", decision_point="train_codegen",
            state=st, scope_skill=True)


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as Cm
    from v3.lesson_wiki import store as S
    from v3.lesson_wiki.harvest import mining as H
    from v3.tools.lesson_meta import WIKI_ONLY_STAGES, iter_lesson_records, write_lesson

    print("=" * 60)
    print("T12b：mining train_codegen 决策点供给")
    print("=" * 60)
    K = H.CODE_ERRORS_KEY

    print("\n[1] 内评审 issue 分类")
    cases = [
        ("[泄露] 数据泄露：验证/测试集参与了 scaler.fit", True, ("prep", "leakage")),
        ("[泄露] 数据泄露：验证/测试集参与了 scaler.fit", False, ("train", "leakage")),
        ("[编码] 存在类别特征 ['会员等级'] 但未检测到编码", True, ("prep", "encoding")),
        ("[模型] 估计器不是 RandomForestClassifier", True, ("train", "model_contract")),
        ("[预处理代码] 重新给配置头常量赋值：DATA_PATH（第 4 行）", True, ("prep", "header_reassign")),
        ("[训练代码] 语法错误 (行 3): invalid syntax", True, ("train", "syntax")),
        ("[训练代码] 安全检查失败: 禁止调用 os.system", True, ("train", "unsafe_call")),
        ("[训练代码] 列名不存在: 会员", True, ("train", "bad_column")),
        ("无代码可评审", False, ("train", "static_other")),
    ]
    bad = [(i, h, H.classify_issue(i, has_prep=h), want) for i, h, want in cases
            if H.classify_issue(i, has_prep=h) != want]
    check("★ 9 种 issue 归类正确（有预处理阶段时泄露 / 编码归预处理）", not bad, f"{bad}")

    print("\n[2] 沙箱报错")
    check("traceback 取最后一个异常类型",
            H.runtime_category("Traceback\nKeyError: 'x'\nValueError: could not convert") == ("runtime", "ValueError"))
    check("没有 metrics.json → no_metrics",
            H.runtime_category("训练结束但未找到 metrics.json，产物缺失")[0] == "no_metrics")
    check("★ 环境 / 传输故障不算代码问题",
            all(H.runtime_category(x) is None for x in
                ("沙箱 torch/sklearn 安装失败，无法训练", "训练环境准备失败: boom", "模型文件取回失败", "")))

    print("\n[3] 包装层")
    ir = H.wrap_inner_review(lambda s: dict(inner_review_passed=False, code_retry=1,
            inner_review_issues=["[泄露] x", "[泄露] y", "[模型] z"]))
    out = ir(_state("t1", preprocessing_code="prep"))
    errs = out.get(K) or []
    check("打回：同类去重后累积 2 条（leakage→prep、model_contract→train），原键保留",
            sorted((e["skill_role"], e["category"]) for e in errs) == [("prep", "leakage"), ("train", "model_contract")]
            and out["code_retry"] == 1 and out["inner_review_passed"] is False, f"{errs}")
    out2 = ir(_state("t1", preprocessing_code="prep", **{K: errs}))
    check("第二次打回追加（不覆盖）", len(out2[K]) == 4)
    ok = H.wrap_inner_review(lambda s: dict(inner_review_passed=True, inner_review_issues=[]))(_state("t1"))
    check("通过 → 不加键", K not in ok)
    st_dead = H.wrap_sandbox_train(lambda s: dict(train_error="模型文件取回失败", sandbox_dead=True))(_state("t1"))
    st_rt = H.wrap_sandbox_train(lambda s: dict(train_error="ValueError: bad", code_retry=2))(_state("t1"))
    check("★ 沙箱卡死不记；运行时报错记 runtime:ValueError",
            K not in st_dead and [(e["category"], e["exc"]) for e in st_rt[K]] == [("runtime", "ValueError")])
    weird = H.wrap_inner_review(lambda s: dict(inner_review_passed=False, inner_review_issues=5))(_state("t1"))
    check("坏输入不外抛（约定 3），原返回值照常", weird.get("inner_review_passed") is False)

    print("\n[4] harvest")
    st = _state("t2", train_metrics={"f1_macro": 0.8}, **{K: errs + [errs[0]] + st_rt[K]})
    evs = H.harvest_codegen_events(st, train_skill="rf_classification")
    by = {(e["skill"], e["action"]["category"]): e for e in evs}
    check("聚合成 3 条，全部 decision_point=train_codegen / anti_pattern / stage=codegen_fix",
            len(evs) == 3 and all(e["decision_point"] == "train_codegen" and e["kind"] == "anti_pattern"
                and e["stage"] == "codegen_fix" for e in evs), f"{list(by)}")
    check("预处理问题挂 ml_preprocessing，训练问题挂训练 skill 根名",
            ("ml_preprocessing", "codefix:leakage") in by and ("rf_classification", "codefix:model_contract") in by
            and ("rf_classification", "codefix:runtime:ValueError") in by, f"{list(by)}")
    lk = by.get(("ml_preprocessing", "codefix:leakage"), {}).get("action", {}).get("detail", {})
    check("次数与是否修好进 detail", lk.get("times") == 2 and lk.get("fixed") is True, f"{lk}")
    check("★ 正文不含列名 / issue 原文（只用模板句）",
            not any(c in e["lesson"] for e in evs for c in ("会员等级", "客单价", "是否流失", " x", " z")),
            f"{[e['lesson'] for e in evs]}")
    check("没有打回 → 不产出事件", H.harvest_codegen_events(_state("t3"), train_skill="rf_classification") == [])
    check("codegen_fix 登记在 WIKI_ONLY_STAGES", H.CODEGEN_STAGE in WIKI_ONLY_STAGES)

    print("\n[5] 编译 + 检索（skill_select 同款查询）")
    tmp = Path(tempfile.mkdtemp(prefix="lw_t12b_"))
    old = MA.LESSONS_DIR
    try:
        lessons = tmp / "memory" / "lessons"
        db = lessons.parent / S.DB_NAME
        MA.LESSONS_DIR = lessons
        for e in evs:
            write_lesson(lessons, "t12b", e)
        stat = Cm.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        with S.open_db(db) as conn:
            pats = S.list_patterns(conn)
        check("编出 3 个 train_codegen 模式", stat["compiled"] == 3 and len(pats) == 3
                and {p["decision_point"] for p in pats} == {"train_codegen"}, f"{stat}")

        os.environ["LESSON_ENGINE"] = "wiki"
        rf = _q(MA, "rf_classification", _state("t4"))
        prep = _q(MA, "ml_preprocessing", _state("t4"))
        lin = _q(MA, "linear_classification", _state("t5", kind="linear"))
        prep_lin = _q(MA, "ml_preprocessing", _state("t5", kind="linear"))
        check("★ wiki：rf_classification 查到 2 条训练经验（不再退回 classic）",
                len(rf) == 2 and all("训练代码" in x for x in rf), f"{rf}")
        check("★ wiki：ml_preprocessing 查到预处理经验",
                len(prep) == 1 and "预处理代码" in prep[0], f"{prep}")
        check("★ 换模型（linear）：查不到 rf 的训练经验",
                not any("训练代码" in x for x in lin), f"{lin}")
        check("★ 换模型：预处理经验共用", any("预处理代码" in x for x in prep_lin), f"{prep_lin}")

        print("\n[6] classic 不受影响")
        os.environ["LESSON_ENGINE"] = "classic"
        cl = MA.get_lessons_for_stage("rf_classification", limit=10, profile=_PROFILE, intent="mining",
                user_intent="预测流失", decision_point="train_codegen",
                state=_state("t4"), scope_skill=True)
        check("classic 检索看不到 codegen_fix 事件",
                not any("写训练代码" in x or "写预处理代码" in x for x in cl), f"{cl}")
    finally:
        os.environ["LESSON_ENGINE"] = "classic"
        MA.LESSONS_DIR = old
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {_passed} PASS / {_failed} FAIL")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
