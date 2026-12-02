"""T08 验收：LLM 文字层（归纳 / 改写 / 校验回退 / 版本 / 回滚）。LLM 全部打桩，离线，不碰生产 memory/。

运行：PYTHONUTF8=1 EMBEDDING_ENABLED=false .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T08

  [1] 桩正常 → 新建归纳：文字更新、text_source=llm、version+1、pattern_versions 记原因 / 模型
  [2] 桩返回 None / 过短 / 含列名 / 含数字 / 含用户原话 / 抛异常 → 各自回退，旧文字不变，记重试次数
  [3] 纯重复实例合并 → 不调用桩；新动作细节 / 方向翻转 → 调 rewrite
  [4] rollback 后文字恢复；重建后 LLM 文字保留、不再调 LLM
  [5] 重试上限 3 次；classic / 无 API_KEY 不起后台线程；清洗脚手架文字
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

os.environ["EMBEDDING_ENABLED"] = "false"
os.environ["LESSON_ENGINE"] = "classic"
os.environ.pop("API_KEY", None)        # ★ 防真调：本脚本任何路径都不许打到真实模型

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


_PROFILE = {"row_count": 800, "column_count": 3, "columns": [
    {"name": "地区", "dtype": "object"}, {"name": "销售额", "dtype": "float64"},
    {"name": "是否退货", "dtype": "int64"}]}
_SCENE = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
          "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}
_RAW = "帮我预测一下哪些订单会退货"


def _event(tid, *, kind="anti_pattern", cat="hparam:add_capacity", detail=None, before=0.7, after=0.65,
           when="2026-11-01 09:00:00", lesson=None):
    from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _opt_event
    event = _opt_event(tid, before, after, cat=cat, when=when)
    event["user_intent"] = _RAW
    event["action"]["detail"]["description"] = detail or {"hidden": "wide"}
    if lesson:
        event["lesson"] = lesson
    return event


_GOOD = {"title": "过拟合时别再加容量",
         "rule": "样本较少的二分类在诊断为过拟合时，继续加宽隐藏层会让验证指标变差。",
         "why": "训练集指标已经很高，加容量只会放大训练与验证的差距。",
         "instead": "改为加正则或提前停止。"}


class Stub:
    """桩 writer：按队列依次返回；记录调用次数与收到的 messages。"""
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, messages):
        self.calls.append(messages)
        r = self.results.pop(0) if self.results else _GOOD
        if isinstance(r, Exception):
            raise r
        return r, {"input_tokens": 100, "output_tokens": 30, "total_tokens": 130}, "stub-model"


def main() -> int:  # noqa: C901
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import llm as L
    from v3.lesson_wiki import refine as R
    from v3.lesson_wiki import store as S
    from v3.tools.lesson_meta import write_lesson

    print("=" * 60)
    print("T08：LLM 文字层")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t08_"))
    old_dir = MA.LESSONS_DIR
    try:
        lessons = tmp / "memory" / "lessons"
        MA.LESSONS_DIR = lessons
        db = lessons.parent / S.DB_NAME

        def get(pid):
            with S.open_db(db) as conn:
                return S.get_pattern(conn, pid)

        def versions(pid):
            with S.open_db(db) as conn:
                return [dict(r) for r in conn.execute(
                    "SELECT version, change FROM pattern_versions WHERE pattern_id=? ORDER BY version", (pid,))]

        # ====================================================
        print("\n[1] 新建归纳")
        write_lesson(lessons, "a", _event("t1"))
        st = C.compile_events(list(__import__("v3.tools.lesson_meta", fromlist=["x"]).iter_lesson_records(lessons)),
                              db_path=db)
        pid = st["touched_ids"][0]
        p0 = get(pid)
        check("compile_events 返回 touched_ids", st["touched_ids"] == [pid])
        check("编译后仍是模板文字（编译本身不调 LLM）", p0["text_source"] == "template" and p0["rule"])
        stub = Stub(_GOOD)
        r = R.refine_one(pid, db_path=db, writer=stub)
        p1 = get(pid)
        check("★ 桩正常 → updated，文字换成 LLM 输出", r == "updated" and p1["title"] == _GOOD["title"]
              and p1["rule"] == _GOOD["rule"] and p1["instead"] == _GOOD["instead"], f"{r} {p1['title']}")
        check("★ version+1、text_source=llm", p1["version"] == p0["version"] + 1 and p1["text_source"] == "llm")
        vs = versions(pid)
        check("pattern_versions 记了旧文字、原因与模型名",
              vs and '"model": "stub-model"' in vs[-1]["change"] and "新建归纳" in vs[-1]["change"], f"{vs}")
        msg = stub.calls[0][1].content
        check("prompt 带场景描述（词不是档位），不带列名 / 用户原话 / 指标数值",
              "过拟合" in msg and "二分类" in msg and "地区" not in msg and _RAW not in msg
              and "0.65" not in msg.split("实例")[0], msg[:300])
        check("effect 等确定性字段不受 LLM 影响", p1["effect"] == p0["effect"] and p1["stats"] == p0["stats"])

        # ====================================================
        print("\n[2] 校验不过 → 回退")
        write_lesson(lessons, "b", _event("t2"))
        st2 = C.compile_events([r for r in __import__("v3.tools.lesson_meta", fromlist=["x"])
                               .iter_lesson_records(lessons) if r["thread_id"] == "t2"], db_path=db)
        pid2 = None
        # 新建一个独立模式（不同动作）用于回退测试
        write_lesson(lessons, "c", _event("t3", cat="hparam:tune_lr", detail={"lr": "降"}))
        from v3.tools.lesson_meta import iter_lesson_records
        st3 = C.compile_events([r for r in iter_lesson_records(lessons) if r["thread_id"] == "t3"], db_path=db)
        pid2 = st3["touched_ids"][0]
        base = get(pid2)
        cases = [
            ("None", None),
            ("缺 rule", {"title": "标题", "rule": "", "why": "", "instead": ""}),
            ("含列名", {**_GOOD, "rule": "当地区这一列取值很多时，别再调学习率，验证指标会变差。"}),
            ("含数字", {**_GOOD, "rule": "样本较少的二分类，学习率降到很低时验证指标会掉三成，约 30%。"}),
            ("含用户原话", {**_GOOD, "why": "因为用户想预测一下哪些订单会退货。"}),
            ("调用抛异常", RuntimeError("网络断了")),
        ]
        def clear_attempts():
            with S.open_db(db, write=True) as conn:
                conn.execute("DELETE FROM llm_attempts")
        for name, res in cases:
            clear_attempts()
            R_ = R.refine_one(pid2, db_path=db, writer=Stub(res))
            cur = get(pid2)
            check(f"★ {name} → fallback，文字与版本不变",
                  R_ == "fallback" and (cur["title"], cur["rule"], cur["version"], cur["text_source"])
                  == (base["title"], base["rule"], base["version"], "template"), f"{R_} {cur['rule']}")
        clear_attempts()
        for _ in range(3):
            R.refine_one(pid2, db_path=db, writer=Stub(None))
        with S.open_db(db) as conn:
            att = conn.execute("SELECT attempts FROM llm_attempts WHERE pattern_id=?", (pid2,)).fetchone()
        check("失败记重试次数（连续 3 次 → 3）", att and att[0] == 3, f"{att and att[0]}")
        s = Stub(_GOOD)
        check("★ 同一依据失败满 3 次 → skipped_retries，不再调桩",
              R.refine_one(pid2, db_path=db, writer=s) == "skipped_retries" and not s.calls)
        ok, why = L.validate_text({**_GOOD, "title": "短", "rule": "很短", "why": "", "instead": ""},
                                  old=p1, forbidden_columns=[], user_raws=[], mode="rewrite")
        check("改写过短（<70%）判不过", not ok and ("过短" in why), why)
        ok, why = L.validate_text({**_GOOD, "instead": ""},
                                  old=p1, forbidden_columns=[], user_raws=[], mode="rewrite")
        check("改写 ≥70% 判过", ok, why)

        # ====================================================
        print("\n[3] 合并：纯重复不调用；新信息才 rewrite")
        write_lesson(lessons, "d", _event("t4", before=0.71, after=0.66, when="2026-11-01 10:00:00"))
        st4 = C.compile_events([r for r in iter_lesson_records(lessons) if r["thread_id"] == "t4"], db_path=db)
        check("同签名新实例并入同一模式", st4["touched_ids"] == [pid] and get(pid)["stats"]["instances"] == 3,
              f"{st4} {get(pid)['stats']}")
        v_before = get(pid)["version"]
        s = Stub(_GOOD)
        r = R.refine_one(pid, db_path=db, writer=s)
        check("★ 纯重复（动作细节 / 诊断 / 方向都见过）→ skipped_repeat，不调桩",
              r == "skipped_repeat" and not s.calls and get(pid)["title"] == _GOOD["title"], r)
        check("编译照常更新确定性字段（version 随编译 +1，文字不动）",
              v_before > p1["version"] and get(pid)["rule"] == _GOOD["rule"])
        write_lesson(lessons, "e", _event("t5", detail={"hidden": "加深"}, when="2026-11-01 11:00:00",
                                          lesson="过拟合时再加一层也变差"))
        C.compile_events([r for r in iter_lesson_records(lessons) if r["thread_id"] == "t5"], db_path=db)
        longer = {**_GOOD, "rule": _GOOD["rule"] + "加深网络同样会让验证指标变差。"}
        s = Stub(longer)
        v0 = get(pid)["version"]
        r = R.refine_one(pid, db_path=db, writer=s)
        check("★ 新动作细节 → 调 rewrite、更新文字", r == "updated" and len(s.calls) == 1
              and get(pid)["rule"] == longer["rule"] and get(pid)["version"] == v0 + 1, r)
        m = s.calls[0][1].content
        check("rewrite prompt 带现有规则 + 只带新增实例", "现有经验" in m and _GOOD["rule"] in m
              and "再加一层" in m and "加宽" not in m.split("新增实例")[1], m[-300:])
        check("版本原因写明新信息", "新动作细节" in versions(pid)[-1]["change"])
        # 方向翻转：给 pid2 先成功归纳一次（清掉失败计数用新依据），再灌入"有效"的同动作实例
        b_old = R.info_basis([{"detail": "x"}], {"win_rate": 0.0})
        b_new = R.info_basis([{"detail": "x"}], {"win_rate": 1.0})
        check("effect 方向翻转判为新信息", any("翻转" in w for w in R.new_information(b_old, b_new)))
        check("完全相同的依据判为纯重复", R.new_information(b_old, b_old) == [])

        # ====================================================
        print("\n[4] 回滚 / 重建")
        target_v = versions(pid)[-1]["version"]          # rewrite 之前那一版
        ok = R.rollback(pid, target_v, db_path=db)
        cur = get(pid)
        check("★ rollback 后文字恢复到该版本", ok and cur["rule"] == _GOOD["rule"]
              and cur["version"] == v0 + 2, f"{cur['rule']} v{cur['version']}")
        check("回滚本身记一个版本", "回滚" in versions(pid)[-1]["change"])
        check("回滚不存在的版本 → False", R.rollback(pid, 999, db_path=db) is False)
        ok = R.rollback(pid, 1, db_path=db)
        check("可以回滚到模板版本（text_source 也回到 template）",
              ok and get(pid)["text_source"] == "template" and get(pid)["rule"] == p0["rule"])
        with S.open_db(db) as conn:
            llm_v = [r["version"] for r in conn.execute(
                "SELECT version, snapshot FROM pattern_versions WHERE pattern_id=? ORDER BY version", (pid,))
                if __import__("json").loads(r["snapshot"]).get("rule") == _GOOD["rule"]
                and __import__("json").loads(r["snapshot"]).get("text_source") == "llm"]
        R.rollback(pid, llm_v[-1], db_path=db)                       # 回到首次 LLM 文字
        llm_rule = get(pid)["rule"]
        check("再次回滚回 LLM 文字", get(pid)["text_source"] == "llm" and llm_rule == _GOOD["rule"])
        s = Stub()
        st_rb = C.rebuild(lesson_dir=lessons, db_path=db)
        check("★ 重建后 LLM 文字保留（不重新调 LLM）",
              get(pid)["rule"] == llm_rule and get(pid)["text_source"] == "llm"
              and st_rb.get("llm_text_restored") == 1 and not s.calls, f"{st_rb.get('llm_text_restored')}")
        check("重建清掉重试计数（llm_attempts 是辅助表）",
              R.refine_one(pid2, db_path=db, writer=Stub(_GOOD | {"title": "调学习率无效"})) == "updated")

        # ====================================================
        print("\n[5] 开关 / 清洗")
        from v3.lesson_wiki import feedback as FB
        write_lesson(lessons, "f", _event("t6", detail={"hidden": "再加宽"}, when="2026-11-01 12:00:00"))
        stc = FB.after_task({"thread_id": "t6", "data_profile": _PROFILE}, intent="mining")
        check("classic：after_task 不起 refine 线程", stc["refine_thread"] is None)
        os.environ["LESSON_ENGINE"] = "wiki"
        write_lesson(lessons, "g", _event("t7", detail={"hidden": "又加宽"}, when="2026-11-01 13:00:00"))
        stw = FB.after_task({"thread_id": "t7", "data_profile": _PROFILE}, intent="mining")
        check("wiki 但没配 API_KEY：不起线程（零 LLM 调用）", stw["refine_thread"] is None)
        orig_dw = L.default_writer
        os.environ["API_KEY"] = "fake-for-test"
        bg = Stub({**_GOOD, "rule": _GOOD["rule"] + "再加宽也一样。"})
        L.default_writer = lambda: bg
        try:
            write_lesson(lessons, "h", _event("t8", detail={"hidden": "第三次加宽"}, when="2026-11-01 14:00:00"))
            sth = FB.after_task({"thread_id": "t8", "data_profile": _PROFILE}, intent="mining")
            th = sth["refine_thread"]
            check("wiki + API_KEY：after_task 立即返回、后台线程跑 refine", th is not None)
            if th:
                th.join(10)
            check("后台线程用 writer 更新了文字", len(bg.calls) == 1 and "再加宽也一样" in get(pid)["rule"],
                  f"{len(bg.calls)}")
        finally:
            L.default_writer = orig_dw
            os.environ.pop("API_KEY", None)
            os.environ["LESSON_ENGINE"] = "classic"
        clean = L.sanitize_text({"title": "**过拟合别加容量**（来源：现有内容）",
                                 "rule": "规则：过拟合时别加容量（新增实例）", "why": None, "instead": ""})
        check("清洗脚手架文字 / 粗体 / 字段名前缀",
              clean["title"] == "过拟合别加容量" and clean["rule"] == "过拟合时别加容量", f"{clean}")
        parsed = L.PatternTextModel.model_validate({"title": "t", "rule": ["a", "b"], "why": None})
        check("schema 兜 None / list", parsed.why == "" and parsed.rule == "a；b")
        check("describe_scene 只出词、跳过 `_`",
              L.describe_scene("mining|optimize|binary_cls|n:500-2k|f:_|imb:mid|diag:overfit|act:hparam:x")
              == "优化调参，二分类，样本较少，类别中度不均衡，诊断为过拟合")
        check("classic 下 default_writer 无 API_KEY → None", L.default_writer() is None)
    finally:
        MA.LESSONS_DIR = old_dir
        os.environ["LESSON_ENGINE"] = "classic"
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
