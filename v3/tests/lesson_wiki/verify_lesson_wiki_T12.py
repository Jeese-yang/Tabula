"""T12 验收（离线部分）：编译观测。对照实验本身是真机脚本 `_exp_lesson_engine.py`，不在这里跑。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.lesson_wiki.verify_lesson_wiki_T12

  [1] compile_events 返回 new / merged / edge_delta / ms，且每次编译一行 INFO
  [2] observe 累计：编译次数、事件数、新建 / 合并、冲突边增量
  [3] 文字层：注入的 writer / judge 每调一次计一次 LLM 调用和 token；失败也计（llm_failed）
  [4] 观测自身出错不影响编译返回值；增量编译与重建的模式库仍一致（观测不改数据）
  [5] classic 下检索返回值不受观测影响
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


_PROFILE = {"row_count": 800, "column_count": 3, "columns": [
    {"name": "地区", "dtype": "object"}, {"name": "销售额", "dtype": "float64"},
    {"name": "是否退货", "dtype": "int64"}]}
_SC = {"task_type": "binary_cls", "n_bucket": "500-2k", "f_bucket": "10-50",
       "imbalance": "mid", "model_kind": "ann", "diagnosis": "overfit"}


def _mev(tid, cat, before, after, when):
    from v3.tests.lesson_wiki.verify_lesson_wiki_T05 import _opt_event
    return _opt_event(tid, before, after, cat=cat, when=when)


class FakeEmb:
    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.05] for _ in texts]          # 全部同向 → 同桶两两成候选


def main() -> int:  # noqa: C901
    from loguru import logger
    from v3.agents import memory_agent as MA
    from v3.lesson_wiki import compiler as C
    from v3.lesson_wiki import observe as O
    from v3.lesson_wiki import refine as RF
    from v3.lesson_wiki import store as S
    from v3.tools.lesson_meta import iter_lesson_records, write_lesson

    print("=" * 60)
    print("T12：编译观测")
    print("=" * 60)
    tmp = Path(tempfile.mkdtemp(prefix="lw_t12_"))
    old_dir = MA.LESSONS_DIR
    logs: list[str] = []
    sink = logger.add(lambda m: logs.append(str(m)), level="INFO")
    try:
        lessons = tmp / "memory" / "lessons"
        db = lessons.parent / S.DB_NAME
        MA.LESSONS_DIR = lessons
        O.reset()

        # ====================================================
        print("\n[1] 单次编译读数")
        e1 = [_mev("a1", "hparam:add_regularization", 0.70, 0.76, "2026-11-01 10:00:00")]
        for e in e1:
            write_lesson(lessons, "t12", e)
        st1 = C.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        check("第一条 → new=1 merged=0，带 ms / edge_delta",
              st1["new"] == 1 and st1["merged"] == 0 and isinstance(st1["ms"], float)
              and set(st1["edge_delta"]) == {"variant_of", "conflicts_with", "supersedes"}, f"{st1}")
        line = [x for x in logs if "lesson_wiki.observe: 编译" in x]
        check("★ 每次编译一行 INFO（事件数 / 新建 / 合并 / 变体 / 冲突 / 耗时）",
              len(line) == 1 and all(k in line[0] for k in ("事件", "新建", "合并", "变体边", "冲突边", "耗时")),
              f"{line}")

        e2 = [_mev("a2", "hparam:add_regularization", 0.72, 0.78, "2026-11-01 10:00:01"),
              _mev("a3", "hparam:add_regularization", 0.75, 0.71, "2026-11-01 10:00:02")]
        for e in e2:
            write_lesson(lessons, "t12", e)
        st2 = C.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        check("第二批：同签名有效 → merged=1；同签名无效 → new=1 + 冲突边 +1；旧事件 unchanged",
              st2["merged"] == 1 and st2["new"] == 1 and st2["edge_delta"]["conflicts_with"] == 1
              and st2["unchanged"] == 1, f"{st2}")
        st3 = C.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        check("全部未变 → new=merged=0、边增量全 0",
              st3["new"] == 0 and st3["merged"] == 0 and not any(st3["edge_delta"].values()), f"{st3}")

        # ====================================================
        print("\n[2] 进程内累计")
        s = O.snapshot()
        check("累计：3 次编译、事件 1+3+3、新建 2、合并 1、冲突边 +1、LLM 0",
              s["compiles"] == 3 and s["events"] == 7 and s["new"] == 2 and s["merged"] == 1
              and s["conflicts_with"] == 1 and s["llm_calls"] == 0, f"{s}")
        check("format_summary 可读", "编译 3 次" in O.format_summary())

        # ====================================================
        print("\n[3] 文字层 LLM 计数")
        # 近似判定按 (intent, decision_point, kind) 分桶：再加一个同 kind 的 practice 才有候选对
        write_lesson(lessons, "t12", _mev("a4", "hparam:add_dropout", 0.70, 0.75, "2026-11-01 10:00:03"))
        C.compile_events(list(iter_lesson_records(lessons)), db_path=db)
        with S.open_db(db) as conn:
            ids = [p["id"] for p in S.list_patterns(conn)]
        n_writer = []

        def writer(messages):
            n_writer.append(1)
            return ({"title": "加正则化缓解过拟合", "rule": "验证集指标落后训练集时先加正则化。",
                     "why": "", "instead": ""},
                    {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}, "stub")

        def judge(messages):
            return {"judgments": []}, {"total_tokens": 7}, "stub"

        O.reset()
        out = RF.run_text_layer(ids, db_path=db, writer=writer, embedder=FakeEmb(), judge=judge)
        s = O.snapshot()
        check("★ 归纳调用数 = writer 实际被调次数，token 累加",
              s["llm_by_what"].get("abstract", 0) == len(n_writer) == len(ids)
              and s["tokens_total"] >= 120 * len(ids), f"{s} writer={len(n_writer)}")
        check("近似判定调用也计入（judge）", s["llm_by_what"].get("judge", 0) == s["dedup_llm_calls"] >= 1,
              f"{s} {out['dedup']}")
        check("文字层一轮 → text_layers=1，并打一行 INFO",
              s["text_layers"] == 1 and any("lesson_wiki.observe: 文字层" in x for x in logs))

        def bad_writer(messages):
            raise RuntimeError("upstream 502")
        O.reset()
        with S.open_db(db, write=True) as conn:              # 让它重新走一次归纳
            conn.execute("UPDATE patterns SET text_source='template'")
        RF.run_text_layer(ids[:1], db_path=db, writer=bad_writer, embedder=FakeEmb(), judge=judge)
        s = O.snapshot()
        check("调用抛异常 → 计 1 次、llm_failed=1、token 0",
              s["llm_by_what"].get("abstract") == 1 and s["llm_failed"] >= 1 and s["tokens_in"] == 0, f"{s}")

        # ====================================================
        print("\n[4] 观测失败不拖垮编译；观测不改数据")
        orig = O.record_compile
        O.record_compile = lambda stat: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            ok_raise = False
            try:
                C.compile_events([], db_path=db)
            except RuntimeError:
                ok_raise = True
        finally:
            O.record_compile = orig
        # record_compile 自己吞异常；这里模拟的是"整个函数被换成会抛的"，编译仍应抛出 —— 只验证真实实现吞得住
        bad = {"seen": "x", "edge_delta": None}
        try:
            O.record_compile(bad)
            swallowed = True
        except Exception:  # noqa: BLE001
            swallowed = False
        check("record_compile 对坏输入不抛（约定 3）", swallowed)
        check("（对照）观测函数本身被替换成抛异常时编译会暴露，说明调用点确实在走它", ok_raise)

        db2 = tmp / "rebuild.db"
        C.rebuild(lesson_dir=lessons, db_path=db2)
        # 文字层改过 db 的文字（LLM），重建库没有——这里只比确定性部分：模式 id 集合 + 边
        with S.open_db(db) as c1, S.open_db(db2) as c2:
            q = "SELECT src,dst,type FROM edges WHERE type IN ('applies_at','about_skill','conflicts_with') ORDER BY 1,2,3"
            same = ([tuple(r) for r in c1.execute(q)] == [tuple(r) for r in c2.execute(q)]
                    and sorted(r[0] for r in c1.execute("SELECT id FROM patterns"))
                    == sorted(r[0] for r in c2.execute("SELECT id FROM patterns")))
        check("增量编译与重建：模式集合 + 确定性边一致", same)

        # ====================================================
        print("\n[5] classic 检索不受影响")
        a = MA.get_lessons_for_stage("ann_classification", limit=20, profile=_PROFILE, intent="mining")
        O.reset()
        b = MA.get_lessons_for_stage("ann_classification", limit=20, profile=_PROFILE, intent="mining")
        check("classic 两次返回一致、检索不产生观测读数", a == b and O.snapshot()["compiles"] == 0)
    finally:
        logger.remove(sink)
        MA.LESSONS_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果: {_passed} PASS / {_failed} FAIL")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
