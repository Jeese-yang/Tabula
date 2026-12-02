"""T14 离线行为验收：python -B -m v3.tests.i18n.verify_i18n_T14。

临时库、原文记录和假模型；不加载 dotenv，不访问生产经验或真实模型。
假模型只证明链路和确定性保护，不证明翻译语义质量。
"""
from __future__ import annotations

import concurrent.futures
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


def prepare():
    for key in list(os.environ):
        if any(s in key for s in ("API_KEY", "API_TOKEN")):
            os.environ.pop(key, None)
    os.environ.update(EMBEDDING_ENABLED="false", LESSON_LLM_ENABLED="false",
                      LESSON_DEDUP_ENABLED="false", PYTHONDONTWRITEBYTECODE="1",
                      SKILLS_DIR=str(Path(__file__).resolve().parents[2] / "skills"))


prepare()
from v3.lesson_wiki import output_language as O
from v3.lesson_wiki import retrieval as R, general as G, consult as C, http as H
from v3.agents import memory_agent as M
from v3.tools.lesson_meta import build_lesson_meta, write_lesson
from v3.lesson_wiki.compiler import compile_events
from v3.lesson_wiki import store as S

ZH = "不要重复读取文件"
EN = "Do not read the file repeatedly"
TARGET = os.environ.get("APP_LANG", "zh")
SOURCE, EXPECTED = (EN, ZH) if TARGET == "zh" else (ZH, EN)
REAL_WRITER_FACTORY = O.default_writer


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="verify_t14_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache.db"
        self.calls = []
        self.mapping = {ZH: EN, EN: ZH}
        self.patch(O, "_cache_path", lambda: self.cache)
        self.patch(O, "default_writer", lambda: self.writer)
        self.patch(M, "LESSONS_DIR", self.root / "lessons")
        self.patch(M, "ENTRIES_DIR", self.root / "entries")
        env = patch.dict(os.environ, LESSON_ENGINE="wiki")
        env.start()
        self.addCleanup(env.stop)
        self.patch(H, "_DB_PATH", self.root / "wiki.db")
        self.patch(H, "_LESSON_DIR", M.LESSONS_DIR)

    def patch(self, obj, name, value):
        p = patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def writer(self, items, target):
        self.calls.append((list(items), target))
        return [self.mapping.get(x, "") for x in items]

    def adapt(self, texts, **kw):
        return O.adapt_texts(texts, cache_path=self.cache, **kw)

    def hit(self, text=SOURCE, kind="pitfall", pid="pat_a"):
        return {"pattern": {"id": pid, "signature": "general|tool_use|srv:builtin|tool:read_file|err:other|act:_",
                            "kind": kind, "rule": text, "scope": "global", "examples": []},
                "via": "rank", "match": 1, "mismatch": 0}

    def test_both_directions_same_language_and_empty(self):
        self.assertEqual(self.adapt([SOURCE, EXPECTED, "", "123"]), [EXPECTED, EXPECTED, None, "123"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], [SOURCE])

    def test_cache_content_language_protocol_model(self):
        self.assertEqual(self.adapt([SOURCE]), [EXPECTED])
        self.assertEqual(self.adapt([SOURCE]), [EXPECTED])
        self.assertEqual(len(self.calls), 1)
        self.adapt([SOURCE], model_id="different-model")
        self.assertEqual(len(self.calls), 2)
        with patch.object(O, "VERSION", "next-protocol"):
            self.adapt([SOURCE])
        self.assertEqual(len(self.calls), 3)
        with patch.dict(os.environ, MODEL_NAME="changed-model"):
            self.adapt([SOURCE])
        self.assertEqual(len(self.calls), 4)
        with patch.dict(os.environ, BASE_URL="https://different.invalid"):
            self.adapt([SOURCE])
        self.assertEqual(len(self.calls), 5)
        other = "en" if TARGET == "zh" else "zh"
        with patch.dict(os.environ, APP_LANG=other):
            self.assertEqual(self.adapt([EXPECTED]), [SOURCE])
        self.assertEqual(len(self.calls), 6)
        with patch("v3.agents.prompts.load_prompt", return_value="changed prompt"):
            self.adapt([SOURCE])
        self.assertEqual(len(self.calls), 7)

    def test_content_change_does_not_reuse_cache(self):
        self.adapt([SOURCE])
        self.assertEqual(self.adapt([SOURCE + "!"]), [None])
        self.assertEqual(len(self.calls), 2)

    def test_concurrent_calls_single_batch(self):
        original = self.writer
        def slow(items, target):
            time.sleep(.04)
            return original(items, target)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.adapt([SOURCE], writer=slow), range(6)))
        self.assertEqual(results, [[EXPECTED]] * 6)
        self.assertEqual(len(self.calls), 1)

    def test_parameters_columns_code_and_numbers_roundtrip(self):
        suffix = ' `df["交易金额"]` 0.25 "D:/目录/a.xlsx" read_file 客户编号 {"nested": {"键": [1, "值"]}}'
        source = SOURCE + suffix
        expected = EXPECTED + suffix
        masked, literals = O.protect(source, ["客户编号"])
        translated, _ = O.protect(expected, ["客户编号"])
        self.mapping[masked] = translated
        self.assertEqual(self.adapt([source], protected={0: ["客户编号"]}), [expected])
        self.assertEqual(O._restore(masked, literals), source)
        with closing(sqlite3.connect(self.cache)) as db:
            cached = db.execute("SELECT text FROM translations").fetchone()[0]
        self.assertNotIn("交易金额", cached)
        self.assertNotIn("目录", cached)
        self.assertNotIn("客户编号", cached)

    def test_literals_adjacent_to_chinese_narrative(self):
        text = "用read_file读取，阈值10，设encoding=gbk，使用x_column取列"
        masked, literals = O.protect(text, ["read_file"])
        self.assertEqual(literals, ["read_file", "10", "encoding=gbk", "x_column"])
        self.assertEqual(masked, "用__LO_0__读取，阈值__LO_1__，设__LO_2__，使用__LO_3__取列")
        self.assertEqual(O._restore(masked, literals), text)

    def test_unquoted_paths_and_inline_code(self):
        text = SOURCE + " 目录/a.xlsx df['金额'] str(value)"
        masked, literals = O.protect(text)
        self.assertEqual(literals, ["目录/a.xlsx", "df['金额']", "str(value)"])
        translated = EXPECTED + " __LO_0__ __LO_1__ __LO_2__"
        self.mapping[masked] = translated
        self.assertEqual(self.adapt([text]), [EXPECTED + " 目录/a.xlsx df['金额'] str(value)"])

    def test_target_text_with_chinese_identifiers_is_not_mistranslated(self):
        text = EXPECTED + ' `交易金额` "目录/a.xlsx"'
        self.assertEqual(self.adapt([text]), [text])
        self.assertFalse(self.calls)

    def test_unquoted_historical_column_metadata(self):
        source = SOURCE + " 客户编号"
        masked, _ = O.protect(source, ["客户编号"])
        expected = EXPECTED + " 客户编号"
        target, _ = O.protect(expected, ["客户编号"])
        self.mapping[masked] = target
        h = self.hit(source)
        h["protected_terms"] = ["客户编号"]
        self.assertIn(expected, R.format_patterns([h], role="review")[0])

    def test_mixed_language_is_not_accepted_as_chinese(self):
        text = EN + "（来自其他数据集的经验，请自行判断是否适用）"
        self.assertEqual(O.language(text), "mixed")
        self.assertFalse(O.valid(text, text, "zh"))

    def test_failure_shapes_and_wrong_language_not_cached(self):
        for result in (None, [], [""], [None], {"items": [EXPECTED]}, [SOURCE], [EXPECTED, EXPECTED]):
            with self.subTest(result=result):
                self.assertEqual(self.adapt([SOURCE], writer=lambda *_: result), [None])
        with closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)
        self.assertEqual(self.adapt([SOURCE]), [EXPECTED])

    def test_missing_duplicate_unknown_token_and_new_literal_rejected(self):
        source = SOURCE + " 32"
        for result in (EXPECTED, EXPECTED + " __LO_0__ __LO_0__", EXPECTED + " __LO_99__",
                       EXPECTED + " 33", EXPECTED + ' __LO_0__ "new.xlsx"'):
            with self.subTest(result=result):
                self.assertEqual(self.adapt([source], writer=lambda *_: [result]), [None])

    def test_malformed_success_parameters_and_reserved_tokens(self):
        self.assertEqual(self.adapt([SOURCE + '；成功时的参数：{"a":', SOURCE + " __LO_0__"]), [None, None])
        self.assertFalse(self.calls)

    def test_no_credentials_and_cached_success(self):
        self.assertIsNone(REAL_WRITER_FACTORY())
        self.adapt([SOURCE])
        with patch.object(O, "default_writer", lambda: None):
            self.assertEqual(self.adapt([SOURCE]), [EXPECTED])
            self.assertEqual(self.adapt([SOURCE + "!"]), [None])

    def test_real_factory_uses_existing_config_and_bounded_sdk(self):
        from unittest.mock import MagicMock
        mock = MagicMock()
        with patch.dict(os.environ, API_KEY="fake-only", MODEL_NAME="fixture-model", BASE_URL="https://fixture.invalid"), \
             patch("langchain_openai.ChatOpenAI", mock):
            writer = REAL_WRITER_FACTORY()
            args = mock.call_args.kwargs
            self.assertEqual((args["model"], args["api_key"], args["base_url"]),
                             ("fixture-model", "fake-only", "https://fixture.invalid"))
            self.assertEqual((args["timeout"], args["max_retries"]), (15, 0))
            schema = mock.return_value.with_structured_output.call_args.args[0]
            llm = mock.return_value.with_structured_output.return_value
            llm.invoke.return_value = schema(items=[EXPECTED])
            self.assertEqual(writer([SOURCE], TARGET), [EXPECTED])
            messages = llm.invoke.call_args.args[0]
            self.assertEqual(json.loads(messages[1].content), {"target": TARGET, "items": [SOURCE]})
            self.assertIn("__LO_N__", messages[0].content)

    def test_exception_timeout_worker_bound_and_no_late_cache(self):
        def boom(*_):
            raise RuntimeError("private provider detail")
        self.assertEqual(self.adapt([SOURCE], writer=boom), [None])
        release = threading.Event()
        def stuck(*_):
            release.wait(1)
            return [EXPECTED]
        try:
            with patch.object(O, "TIMEOUT", .02):
                start = time.monotonic()
                self.assertEqual(self.adapt([SOURCE], writer=stuck), [None])
                self.assertLess(time.monotonic() - start, .5)
                self.assertEqual(self.adapt([SOURCE], writer=self.writer), [None])
                self.assertFalse(self.calls)
        finally:
            release.set()
            # 等工作槽释放，避免把此测试的后台超时状态传给后续用例。
            self.assertTrue(O._WORKER.acquire(timeout=2))
            O._WORKER.release()
        with closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)

    def test_bounded_batch_and_cache_capacity(self):
        def translate(items, _):
            self.calls.append(items)
            return [EXPECTED for x in items]
        with patch.object(O, "MAX_ITEMS", 2), patch.object(O, "MAX_CACHE", 2):
            self.assertEqual(self.adapt([SOURCE + x for x in ("!", "!!", "!!!")], writer=translate),
                             [EXPECTED, EXPECTED, None])
            self.adapt([SOURCE], writer=translate)
        with closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 2)
        self.assertEqual(len(self.calls), 2)

    def test_cache_corruption_and_io_failure_skip(self):
        self.adapt([SOURCE])
        with closing(sqlite3.connect(self.cache)) as db:
            db.execute("UPDATE translations SET text='__LO_999__'")
            db.commit()
        self.assertEqual(self.adapt([SOURCE]), [EXPECTED])
        self.assertEqual(len(self.calls), 2)
        bad = self.root / "not_a_directory"
        bad.write_text("x")
        self.assertEqual(O.adapt_texts([SOURCE], cache_path=bad / "cache.db"), [None])

    def test_wiki_roles_dedup_and_used_identity(self):
        hits = [self.hit(SOURCE, "practice", "p1"), self.hit("", pid="p2"),
                self.hit(SOURCE, "anti_pattern", "p3"), self.hit(SOURCE + "!", pid="p4")]
        self.patch(R, "search_patterns", lambda *a, **kw: hits)
        texts, used = R.wiki_lessons_with_hits("analysis", "codegen", state={}, limit=5)
        self.assertEqual([x["pattern"]["id"] for x in used], ["p3"])
        self.assertEqual(texts, [("避免：" if TARGET == "zh" else "Avoid: ") + EXPECTED])
        texts, used = R.wiki_lessons_with_hits("analysis", "review", state={}, limit=5)
        self.assertEqual((texts, used), ([], []))

    def test_consult_sse_and_feedback_count(self):
        hits = [self.hit(), self.hit(SOURCE + "!", pid="pat_b")]
        self.patch(R, "search_patterns", lambda *a, **kw: hits)
        events = []
        block, injected = C.consult("general", "tool_use", {}, node="test", writer=events.append)
        self.assertIn(EXPECTED, block)
        self.assertEqual([x["pattern_id"] for x in injected], ["pat_a"])
        self.assertEqual(events[0]["total"], 1)
        self.assertTrue(events[0]["injected"])
        expected_message = "已查阅经验知识库（tool_use）1 条" if TARGET == "zh" else "Consulted 1 experience wiki entries (tool_use)"
        self.assertEqual(events[0]["message"], expected_message)
        from v3.lesson_wiki.feedback import build_feedback_events
        fb = build_feedback_events({"thread_id": "test", "lesson_injected": injected}, "general", [])
        self.assertEqual({r["pattern_id"] for r in fb}, {"pat_a"})

    def test_consult_without_injection_never_translates(self):
        self.patch(R, "search_patterns", lambda *a, **kw: [self.hit()])
        events = []
        self.assertEqual(C.consult("general", "tool_use", {}, node="test", inject=False,
                                   writer=events.append), ("", []))
        self.assertFalse(self.calls)
        self.assertEqual(events[0]["total"], 1)
        self.assertFalse(events[0]["injected"])

    def test_plan_decoration_and_conflict(self):
        h = self.hit(EXPECTED, "practice")
        h["via"] = "conflict"
        h["pattern"].update(scope="local", effect={"metric": "f1_macro", "n": 4, "mean_delta": .125, "win_rate": .75})
        expected = ("可优先：" + EXPECTED + "（f1_macro 平均变化 +0.125，4 次中有效 75%）"
                    "（仅在相同结构的数据上出现过）（与上一条结论相反，两种情况都出现过）") if TARGET == "zh" else (
                    "Prefer: " + EXPECTED + " (f1_macro mean change +0.125; effective in 75% of 4 cases)"
                    " (Observed only on data with the same structure)"
                    " (Contradicts the preceding conclusion; both cases have occurred)")
        self.assertEqual(R.format_patterns([h, h], role="plan"), [expected])
        self.assertFalse(self.calls)

    def test_all_failed_no_injection_or_sse_count(self):
        self.patch(R, "search_patterns", lambda *a, **kw: [self.hit(SOURCE + "!")])
        events = []
        self.assertEqual(C.consult("general", "tool_use", {}, node="test", writer=events.append), ("", []))
        self.assertEqual(events[0]["total"], 0)
        self.assertFalse(events[0]["injected"])

    def test_general_select_success_before_translation_preserve_feedback(self):
        args = '{"路径": "目录/a.xlsx", "options": {"count": 12}}'
        source = ZH + G.FIXED_MARK + args
        expected = EN + "; Successful arguments: " + args
        masked, _ = O.protect(source)
        translated, _ = O.protect(expected)
        self.mapping[masked] = translated
        p = self.hit()["pattern"]
        p.update(rule=ZH, examples=[ZH, source])
        self.patch(G, "search_tool_patterns", lambda *a, **kw: [{"pattern": p}])
        block, injected = G.prompt_section([])
        self.assertIn(source if TARGET == "zh" else expected, block)
        self.assertEqual(len(self.calls), 0 if TARGET == "zh" else 1)
        self.assertEqual(injected[0]["pattern_id"], p["id"])
        fb = G.build_feedback({"thread_id": "task"}, injected,
                              [{"scene": {"server": "builtin", "tool": "read_file", "err": "other"}}])
        self.assertEqual([r["feedback_type"] for r in fb], ["relapse"])
        self.assertEqual(fb[0]["pattern_id"], p["id"])

    def test_general_english_history_to_chinese_and_failure(self):
        self.patch(G, "search_tool_patterns", lambda *a, **kw: [self.hit()])
        block, injected = G.prompt_section([])
        self.assertIn(EXPECTED, block)
        self.assertEqual(len(injected), 1)
        self.patch(G, "search_tool_patterns", lambda *a, **kw: [self.hit(SOURCE + "!")])
        self.assertEqual(G.prompt_section([]), ("", []))

    def seed_classic(self):
        M.LESSONS_DIR.mkdir()
        write_lesson(M.LESSONS_DIR, "sample", {"skill": "sample", "lesson": SOURCE,
            "intent": "analysis", "table_shape": {"columns": ["交易金额"]}})
        M.ENTRIES_DIR.mkdir()
        (M.ENTRIES_DIR / "entry.json").write_text(json.dumps({"outcomes": [{"stage": "sample"}],
            "lessons_learned": [SOURCE + "!"], "input_features": {"key_columns": ["交易金额"]}},
            ensure_ascii=False), encoding="utf-8")
        self.mapping[SOURCE + "!"] = EXPECTED + "!"

    def test_classic_lessons_and_entries_shared_batch(self):
        self.seed_classic()
        os.environ["LESSON_ENGINE"] = "classic"
        self.assertEqual(M.get_lessons_for_stage("sample"), [EXPECTED, EXPECTED + "!"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.calls[0][0]), 2)

    def test_classic_fixed_note_does_not_hide_foreign_body(self):
        self.seed_classic()
        result = M.get_lessons_for_stage("sample", limit=1, profile={
            "row_count": 9, "columns": [{"name": "其他列", "dtype": "float"}]})
        note = "（来自其他数据集的经验，请自行判断是否适用）" if TARGET == "zh" else " (Lesson from another dataset; assess applicability)"
        self.assertEqual(result, [EXPECTED + note])
        self.assertEqual(self.calls[0][0], [SOURCE])

    def test_entries_column_metadata_and_no_rewrite(self):
        self.seed_classic()
        file = M.ENTRIES_DIR / "entry.json"
        data = json.loads(file.read_text(encoding="utf-8"))
        data["lessons_learned"] = [SOURCE + " 交易金额"]
        file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = file.read_bytes()
        sm, _ = O.protect(SOURCE + " 交易金额", ["交易金额"])
        tm, _ = O.protect(EXPECTED + " 交易金额", ["交易金额"])
        self.mapping[sm] = tm
        self.assertEqual(M.get_lessons_for_stage("sample"), [EXPECTED, EXPECTED + " 交易金额"])
        self.assertEqual(file.read_bytes(), before)

    def test_wiki_empty_exception_and_conversion_failure_fallback(self):
        self.seed_classic()
        self.patch(R, "search_patterns", lambda *a, **kw: [])
        for mode in ("empty", "exception", "conversion"):
            def search(*a, **kw):
                if mode == "exception":
                    raise RuntimeError("unavailable")
                return [self.hit(SOURCE + "??")] if mode == "conversion" else []
            injected = []
            with patch.object(R, "search_patterns", search):
                self.assertEqual(M.get_lessons_for_stage("sample", intent="analysis", decision_point="planning",
                                                         injected_out=injected), [EXPECTED, EXPECTED + "!"])
            self.assertEqual(injected, [])

    def test_classic_cannot_bypass_conversion_failure(self):
        self.seed_classic()
        self.patch(R, "search_patterns", lambda *a, **kw: [self.hit()])
        self.patch(O, "default_writer", lambda: None)
        injected = []
        self.assertEqual(M.get_lessons_for_stage("sample", intent="analysis", decision_point="planning",
                                                 injected_out=injected), [])
        self.assertEqual(injected, [])

    def test_real_compiler_search_preserves_history_and_identifiers(self):
        db = self.root / "populated.db"
        source = SOURCE + " 交易金额"
        target = EXPECTED + " 交易金额"
        sm, _ = O.protect(source, ["交易金额"])
        tm, _ = O.protect(target, ["交易金额"])
        self.mapping[sm] = tm
        event = {"skill": "test", "lesson": source, "thread_id": "history",
                 **build_lesson_meta(intent="analysis", stage="review", decision_point="review", kind="pitfall",
                    profile={"columns": [{"name": "交易金额", "dtype": "float"}]},
                    scene={}, action={"category": "check"}, evidence={"source": "fixture"})}
        write_lesson(M.LESSONS_DIR, "fixture", event)
        from v3.tools.lesson_meta import iter_lesson_records
        compile_events(list(iter_lesson_records(M.LESSONS_DIR)), db_path=db)
        texts, used = R.wiki_lessons_with_hits("analysis", "review", state={}, limit=5, db_path=db)
        self.assertEqual(len(texts), 1)
        self.assertIn(target, texts[0])
        self.assertEqual(used[0]["protected_terms"], ["交易金额"])
        with S.open_db(db) as conn:
            self.assertEqual(S.get_pattern(conn, used[0]["pattern"]["id"])["rule"], source)

    def test_http_labels_errors_and_historical_body(self):
        node = H._aux_node("dp:analysis/review")
        self.assertEqual(node["id"], "dp:analysis/review")
        self.assertEqual(node["label"], "数据分析 · 评审诊断" if TARGET == "zh" else "Data analysis · Review and diagnose")
        self.assertEqual(H._dp_label("future"), "future")
        err = json.loads(H._forbidden().body)
        self.assertEqual(err["code"], "forbidden_origin")
        self.assertEqual(err["error"], "经验知识库接口只接受插件本机页面调用" if TARGET == "zh"
                         else "The experience wiki API only accepts requests from local add-in pages")
        self.patch(H, "_origin_ok", lambda _: True)
        self.assertEqual(json.loads(H.lessons_pattern(None, "missing").body)["error"],
                         "模式不存在" if TARGET == "zh" else "Pattern not found")
        self.assertEqual(H.lessons_graph(None)["empty_reason"], "no_db")
        p = self.hit()["pattern"]
        p.update(title=SOURCE, intent="general", decision_point="tool_use", status="active")
        self.assertEqual(H._pattern_node(p)["label"], SOURCE)

    def test_http_rebuild_busy_retains_localized_error(self):
        self.patch(H, "_origin_ok", lambda _: True)
        self.assertTrue(H._rebuild_lock.acquire(blocking=False))
        try:
            response = H.lessons_rebuild(None)
        finally:
            H._rebuild_lock.release()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.body)["error"],
                         "重建正在进行中" if TARGET == "zh" else "Rebuild is already running")

    def test_catalog_keys_and_placeholders(self):
        import string
        root = Path(__file__).resolve().parents[2] / "i18n"
        zh, en = [json.loads((root / f"{x}.json").read_text(encoding="utf-8")) for x in ("zh", "en")]
        keys = {k for k in zh if k.startswith("wiki.")}
        self.assertEqual(keys, {k for k in en if k.startswith("wiki.")})
        for k in keys:
            self.assertTrue(zh[k] and en[k])
            fields = lambda s: [(f, spec) for _, f, spec, _ in string.Formatter().parse(s) if f]
            self.assertEqual(sorted(fields(zh[k])), sorted(fields(en[k])), k)
            self.assertFalse(O._CJK.search(en[k]), k)


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.argv.remove("--child")
        # 网络若被误用，立即失败；不调用真实翻译供应商。
        with patch("socket.socket.connect", side_effect=AssertionError("offline test")):
            unittest.main(verbosity=2)
    else:
        codes = []
        for lang in ("zh", "en"):
            env = dict(os.environ, APP_LANG=lang, PYTHONUTF8="1")
            result = subprocess.run([sys.executable, "-B", "-m", "v3.tests.i18n.verify_i18n_T14", "--child"], env=env)
            codes.append(result.returncode)
            print(f"T14 {lang}: exit={result.returncode}", flush=True)
        raise SystemExit(int(any(codes)))
