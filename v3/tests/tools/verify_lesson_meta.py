"""教训元数据验证 —— 三处写侧字段一致 + 读侧向后兼容，不调 LLM 不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.tools.verify_lesson_meta

【为什么这套断言必须存在】
A3 的改动是"给教训记录加元数据"，最容易犯的错是**改了写侧忘了读侧兼容** ——
memory/lessons/ 里已经躺着旧格式记录（只有 skill/lesson/thread_id/task/created_at），
读侧一旦要求新字段就会崩，表现成"历史教训突然全没了"。而这个故障没有任何报错：
get_lessons_for_stage 里有 try/except 兜底，坏记录被静默跳过，
看起来只是"教训池空了"。所以必须有正面断言守着（§6）。

★ 断言落在【真实生效的对象】上（这个项目栽过四次）：
  字段一致性查 META_FIELDS 集合与真实落盘的 json，不搜源码字符串；
  读侧兼容真的造两个 json 文件让 get_lessons_for_stage 去读，不 mock。
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import tempfile
from pathlib import Path

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


# 旧格式记录的字段（A3 之前就在的）。读侧必须永远认这套。
_LEGACY_FIELDS = {"skill", "lesson", "thread_id", "task", "created_at"}


def main() -> int:  # noqa: C901
    global _passed, _failed
    print("=" * 60)
    print("教训元数据验证：写侧一致 + 读侧向后兼容")
    print("=" * 60)

    from v3.tools.lesson_meta import (
        META_FIELDS,
        build_lesson_meta,
        dedupe_key,
        fingerprint_profile,
        schema_fingerprint,
        table_shape_of,
    )

    # ============================================================
    print("\n[1] 元数据字段 schema（B 的向量元数据就是这套，定了别改名）")
    meta = build_lesson_meta(
        intent="script",
        profile={"row_count": 100, "column_count": 3, "columns": [
            {"name": "地区", "dtype": "object"},
            {"name": "金额", "dtype": "float64"},
            {"name": "订单编号", "dtype": "object"}]},
        user_intent="按地区拆表",
        stage="sandbox_verify",
        error_digest="空表那遍以退出码 0 结束",
    )
    check("★ build_lesson_meta 产出 META_FIELDS 全部字段",
          set(META_FIELDS) <= set(meta), f"缺 {set(META_FIELDS) - set(meta)}")
    check("带 created_at（记录时间）", "created_at" in meta)
    # ★ 不能挪用 skill —— 那是读侧匹配键
    check("★ 元数据里【没有】skill 字段（skill 是读侧匹配键，不能被覆盖）",
          "skill" not in META_FIELDS and "skill" not in meta)
    check("★ 元数据里没有 lesson（正文由调用方给，元数据不碰）",
          "lesson" not in meta)

    # ============================================================
    print("\n[2] 表结构指纹（用户强调的『相同文件』靠它）")
    p1 = {"row_count": 100, "column_count": 2, "columns": [
        {"name": "地区", "dtype": "object"}, {"name": "金额", "dtype": "float64"}]}
    p2 = {"row_count": 100, "column_count": 2, "columns": [   # 列顺序颠倒
        {"name": "金额", "dtype": "float64"}, {"name": "地区", "dtype": "object"}]}
    p3 = {"row_count": 100, "column_count": 2, "columns": [   # 列名不同
        {"name": "省份", "dtype": "object"}, {"name": "金额", "dtype": "float64"}]}
    check("★ 列顺序不同、结构相同 → 同一指纹（下个月导出的表列序可能变）",
          fingerprint_profile(p1) == fingerprint_profile(p2))
    check("列名不同 → 不同指纹", fingerprint_profile(p1) != fingerprint_profile(p3))
    check("★ 空画像返回空串，不伪造一个『空表哈希』"
          "（否则没画像的记录全挤在同一指纹下互相污染）",
          fingerprint_profile(None) == "" and fingerprint_profile({}) == "")

    # ---- 2b：两个指纹的分工（2026-09-13）----
    #   这一组是整次改动的支点：教训归类要"同表跨时间累积"，
    #   skill_scope 要"几份互不相同的数据"，两个需求对"多了几行"的答案相反。
    p_more_rows = {**p1, "row_count": 9999}
    check("★★ 行数不同 → schema 指纹【相同】（同一份表下个月多几行，教训要能累积）",
          schema_fingerprint(p1) == schema_fingerprint(p_more_rows),
          f"{schema_fingerprint(p1)} vs {schema_fingerprint(p_more_rows)}")
    check("★★ 行数不同 → 老指纹【不同】（skill_scope 数『几份读数』，那里这是对的）",
          fingerprint_profile(p1) != fingerprint_profile(p_more_rows))
    check("schema 指纹：列名不同 → 不同",
          schema_fingerprint(p1) != schema_fingerprint(p3))
    check("schema 指纹：列顺序不同 → 相同",
          schema_fingerprint(p1) == schema_fingerprint(p2))
    check("★ schema 指纹空画像返回空串（同上，不伪造空表哈希）",
          schema_fingerprint(None) == "" and schema_fingerprint({}) == ""
          and schema_fingerprint({"row_count": 5}) == "")
    # ⚠ 两者不能相等：相等意味着有人把实现合并了，
    #   而合并的后果是形态性判定被放水（把某用户的业务语境固化成全体用户规则）。
    check("★★ 两个指纹对同一画像给出【不同】值（合并成一个就是给 scope 放水）",
          fingerprint_profile(p1) != schema_fingerprint(p1))

    # ---- 2c：判重键必须按 intent 分支（初稿的单一键在这里翻车）----
    #   script/mining 的记录没有 chart_type/x_column/y_column，
    #   单一键会让"同 stage 的每条新教训"都被判成重复、正文丢掉。
    _a1 = {"intent": "analysis", "skill": "viz_correlation", "stage": "chart_unrealizable",
           "chart_type": "scatter", "x_column": "月收入", "y_column": "信用评分",
           "lesson": "文案 A"}
    _a2 = {**_a1, "lesson": "文案 B 换个措辞"}          # 同结构不同措辞 → 应判重
    _a3 = {**_a1, "x_column": "年龄"}                    # 换了列 → 不同的坑
    check("★ analysis：同 skill/图型/列 → 同一判重键（换措辞不该绕过判重）",
          dedupe_key(_a1) == dedupe_key(_a2))
    check("analysis：换了 x_column → 不同判重键", dedupe_key(_a1) != dedupe_key(_a3))
    _s1 = {"intent": "script", "skill": "script_codegen", "stage": "static_review",
           "lesson": "argparse 缺 --input"}
    _s2 = {**_s1, "lesson": "沙箱空表那遍退出码 0"}      # ★ 另一条教训，绝不能判重
    _s3 = {**_s1, "lesson": "argparse  缺 --input\n"}    # 只差空白 → 应判重
    check("★★ script：同 stage 的【两条不同教训】判重键不同（单一键会把正文吞掉）",
          dedupe_key(_s1) != dedupe_key(_s2),
          f"{dedupe_key(_s1)} vs {dedupe_key(_s2)}")
    check("script：只差空白的同一条 → 同一判重键（规范化生效）",
          dedupe_key(_s1) == dedupe_key(_s3))
    _m1 = {**_s1, "intent": "mining", "skill": "ann_classification",
           "stage": "train_verdict", "lesson": "特征里混了 ID 列"}
    _m2 = {**_m1, "lesson": "目标列没标准化导致 r2 为负"}
    check("★★ mining：同 stage（train_verdict）的两条不同教训判重键不同",
          dedupe_key(_m1) != dedupe_key(_m2))
    check("★ 不同 intent 之间判重键不串（前缀区分两种键构成）",
          dedupe_key(_a1) != dedupe_key(_s1))

    shape = table_shape_of(p1)
    check("table_shape 有 rows/cols/columns",
          {"rows", "cols", "columns"} <= set(shape), str(shape))
    check("table_shape.columns 是真实列名", shape["columns"] == ["地区", "金额"])
    check("空画像的 table_shape 是空 dict", table_shape_of(None) == {})

    # 宽表截断（防单条记录膨胀到几百列）
    wide = {"row_count": 5, "column_count": 200,
            "columns": [{"name": f"c{i}", "dtype": "int64"} for i in range(200)]}
    ws = table_shape_of(wide)
    check("★ 宽表列名被截断（单条记录会被整条读进 prompt，不能膨胀）",
          len(ws["columns"]) <= 40 and ws.get("columns_truncated") is True,
          f"{len(ws['columns'])} 列")

    # 长文本截断
    long_meta = build_lesson_meta(intent="script", user_intent="意" * 999,
                                  error_digest="错" * 999)
    check("user_intent 超长被截断", len(long_meta["user_intent"]) <= 300)
    check("★ error_digest 超长被截断（不能塞整段 traceback 挤掉教训正文）",
          len(long_meta["error_digest"]) <= 300)

    # ============================================================
    print("\n[3] 三处写侧都用了同一个构造器（单一事实源）")
    from v3.ann_agents.agents import mining_memory as mm
    from v3.analysis_agents.graph import analysis_gen_code_subagent as ag
    from v3.script_agents.agents import script_memory as sm

    for label, mod in (("script_memory", sm), ("mining_memory", mm),
                       ("analysis_gen_code_subagent", ag)):
        check(f"{label} 调用 build_lesson_meta（不各写一份）",
              "build_lesson_meta" in inspect.getsource(mod))

    # intent 三个子系统各不相同（跨子系统检索要能区分来源）
    src_map = {
        "script": inspect.getsource(sm),
        "mining": inspect.getsource(mm),
        "analysis": inspect.getsource(ag),
    }
    for want, src in src_map.items():
        check(f"{want} 侧传 intent={want!r}", f'intent="{want}"' in src)

    # ============================================================
    print("\n[4] script 侧：stage 与 error_digest 的推导")
    check("静态检查被拦 → stage=static_review",
          sm._failure_stage({"static_result": {"issues": [{"kind": "argparse"}]}})
          == "static_review")
    check("沙箱某遍没过 → stage=sandbox_verify",
          sm._failure_stage({"verify_result": {"cases": [
              {"case": "empty", "passed": False}]}}) == "sandbox_verify")
    check("评审打回 → stage=script_review",
          sm._failure_stage({"script_review": {"passed": False}}) == "script_review")
    check("★ 全成功 → stage 空串（成功流程本来也不产出教训）",
          sm._failure_stage({"verify_result": {"cases": [
              {"case": "real", "passed": True}]},
              "script_review": {"passed": True}}) == "")
    check("★ stage 与 LESSON_STAGE 是两回事（后者是读侧匹配键，不能混）",
          sm.LESSON_STAGE == "script_codegen"
          and sm._failure_stage({"script_review": {"passed": False}}) != sm.LESSON_STAGE)

    digest = sm._error_digest({
        "static_result": {"issues": [{"kind": "argparse", "message": "缺位置参数"}]},
        "verify_result": {"cases": [
            {"case": "empty", "passed": False, "verdict_reason": "仍以退出码 0 结束"}]},
    })
    check("error_digest 含静态与沙箱两侧信息", "argparse" in digest and "empty" in digest,
          digest)
    check("error_digest 有长度上限（最多 3 段）", digest.count("|") <= 2, digest)
    check("无失败信号 → error_digest 空串", sm._error_digest({}) == "")

    # ============================================================
    print("\n[5] 落盘真跑：analysis 侧 unrealizable 教训带元数据")
    from v3.agents import memory_agent as ma
    from v3.agents.memory_agent import get_lessons_for_stage

    _orig = (ma.MEMORY_DIR, ma.ENTRIES_DIR)
    tmp = tempfile.mkdtemp(prefix="lesson_meta_")
    cwd = os.getcwd()
    try:
        os.chdir(tmp)
        ma.MEMORY_DIR, ma.ENTRIES_DIR = Path("memory"), Path("memory/entries")

        ag._record_unrealizable_lesson(
            {"chart_type": "pie", "x_column": "日期", "y_column": "额",
             "skill_hint": "viz_pie", "chart_id": "c1"},
            "饼图不能用时间列做分类",
            {"row_count": 50, "column_count": 2, "columns": [
                {"name": "日期", "dtype": "datetime64[ns]"},
                {"name": "额", "dtype": "float64"}]},
        )
        # ★ 落盘形态是 lessons/<intent>/<schema_fp>.jsonl（2026-09-13 改）。
        #   原断言写死了平铺 `lessons/*.json` 且"恰好 1 个文件" —— 改结构后它会红，
        #   那是好事（说明断言真的在盯落盘形态，不是盯函数返回值）。
        #   ⚠ 这里刻意**按新形态断言路径本身**：只断言"读得出来"会让
        #     "又落回平铺"这种回退悄悄通过（读侧两种格式都兼容）。
        jsonls = sorted(Path("memory/lessons").glob("*/*.jsonl"))
        flat = sorted(Path("memory/lessons").glob("*.json"))
        check("★ unrealizable 教训落到 <intent>/<schema_fp>.jsonl（不再平铺 .json）",
              len(jsonls) == 1 and not flat,
              f"jsonl={[str(p) for p in jsonls]} 平铺={[p.name for p in flat]}")
        if jsonls:
            check("★ 目录名就是 intent（读侧靠它做路径层过滤）",
                  jsonls[0].parent.name == "analysis", jsonls[0].parent.name)
            lines = [l for l in jsonls[0].read_text(encoding="utf-8").splitlines()
                     if l.strip()]
            check("一条教训一行（JSONL）", len(lines) == 1, f"{len(lines)} 行")
            rec = json.loads(lines[0])
            check("★ 文件名就是记录里的 schema_fingerprint（分桶键与元数据同源）",
                  jsonls[0].stem == rec.get("schema_fingerprint"),
                  f"文件={jsonls[0].stem} 字段={rec.get('schema_fingerprint')}")
            check("★ 判重字段齐全（dedupe_key/count/first_seen/last_seen）",
                  {"dedupe_key", "count", "first_seen", "last_seen"} <= set(rec),
                  f"缺 {sorted({'dedupe_key','count','first_seen','last_seen'} - set(rec))}")
            check("★ 落盘记录含全部元数据字段（查真实 json，不搜源码）",
                  set(META_FIELDS) <= set(rec),
                  f"缺 {sorted(set(META_FIELDS) - set(rec))}")
            check("file_fingerprint 非空（传了画像就该算出来）",
                  bool(rec.get("file_fingerprint")))
            # ★★ 两个指纹必须**都在且不相等**：相等说明有人把它们合成了一个，
            #    那会让 skill_scope 的形态性判定被放水（同表多几行算一份新证据）。
            check("★★ 两个指纹并存且不相等（合并成一个 = 给形态性判定放水）",
                  bool(rec.get("schema_fingerprint"))
                  and rec.get("file_fingerprint") != rec.get("schema_fingerprint"),
                  f"file={rec.get('file_fingerprint')} schema={rec.get('schema_fingerprint')}")
            check("table_shape 记下了真实列名",
                  rec.get("table_shape", {}).get("columns") == ["日期", "额"])
            check("stage=chart_unrealizable", rec.get("stage") == "chart_unrealizable")
            check("intent=analysis", rec.get("intent") == "analysis")
            # ★ 已知缺口：CodeGenState 里没有 user_intent，留空而不是拿别的顶替
            check("★ analysis 侧 user_intent 留空（已知缺口，不拿 chart_type 顶替）",
                  rec.get("user_intent") == "")
            check("原有字段没被元数据挤掉（lesson/skill/reason 仍在）",
                  bool(rec.get("lesson")) and "skill" in rec and "reason" in rec)

        # ============================================================
        print("\n[6] ★★ 读侧向后兼容（A3 最容易犯的错就在这）")
        shutil.rmtree("memory/lessons", ignore_errors=True)
        d = Path("memory/lessons")
        d.mkdir(parents=True)

        # 旧格式：一个新字段都没有
        (d / "old_20260101_aaa_0.json").write_text(json.dumps({
            "skill": "script_codegen",
            "lesson": "旧格式教训：缺列检查要在 ffill 之前做",
            "thread_id": "t1", "task": "拆表", "created_at": "2026-01-01 00:00:00",
        }, ensure_ascii=False), encoding="utf-8")
        # 新格式：带全部元数据
        (d / "new_20260805_bbb_0.json").write_text(json.dumps({
            "skill": "script_codegen",
            "lesson": "新格式教训：聚合前要先 to_numeric",
            "thread_id": "t2", "task": "汇总",
            **build_lesson_meta(
                intent="script",
                profile={"row_count": 1, "column_count": 1,
                         "columns": [{"name": "a", "dtype": "int64"}]},
                user_intent="按地区汇总", stage="sandbox_verify",
                error_digest="聚合列是文本"),
        }, ensure_ascii=False), encoding="utf-8")
        # 坏记录：连 lesson 键都没有（KeyError 分支）
        (d / "bad_20260101_ccc_0.json").write_text(
            '{"skill":"script_codegen"}', encoding="utf-8")

        got = get_lessons_for_stage("script_codegen", limit=10)
        check("★★ 旧格式记录照样读得出来（缺新字段不能崩，也不能被跳过）",
              any("旧格式" in g for g in got), str(got))
        check("新格式记录读得出来", any("新格式" in g for g in got), str(got))
        check("坏记录被跳过而不是整个读取崩掉", len(got) == 2, str(got))

        # 反向：确认读侧匹配键仍是 skill，没被换成 stage。
        # ★ 教训正文里【不能出现】"script_codegen" 这个词：get_lessons_for_stage 的
        #   匹配条件是 `record["skill"] == stage or stage in record["lesson"]`，
        #   第二个分支是个既有的子串兜底。第一版夹具写成"这条不该被 script_codegen 读到"，
        #   于是被子串分支捞了出来 —— 夹具自己触发了要排除的路径，测的不是想测的东西。
        #   （又一次"断言要落在真实生效的对象上"，这次栽在夹具文本里。）
        (d / "wrongkey_0.json").write_text(json.dumps({
            "skill": "别的名字", "stage": "script_codegen",
            "lesson": "这条挂在别的 skill 名下，不该被读到", "thread_id": "t3",
        }, ensure_ascii=False), encoding="utf-8")
        got2 = get_lessons_for_stage("script_codegen", limit=10)
        check("★ 读侧匹配键仍是 skill（stage 只是元数据，不参与匹配）",
              not any("不该被读到" in g for g in got2), str(got2))

        # ============================================================
        # [7] ★★ 跨数据集串味（这次改动的正题，端到端跑真实写侧）
        #   此前 get_lessons_for_stage 只按 skill 名匹配、不看指纹：
        #   "不要用 月收入/信用评分 画散点"这种只对某份客户数据成立的教训，
        #   会被注入到"分析销售数据"的 prompt 里，让模型回避两个**不存在的列**。
        #   ⚠ 失效方式是静默的：不报错，只表现为模型莫名避开某些选择。
        print("\n[7] ★★ 跨数据集串味（同表优先 + 异表标注）")
        shutil.rmtree("memory/lessons", ignore_errors=True)
        _cust = {"row_count": 500, "column_count": 2, "columns": [
            {"name": "月收入", "dtype": "object"},
            {"name": "信用评分", "dtype": "object"}]}
        _sales = {"row_count": 300, "column_count": 2, "columns": [
            {"name": "销售额", "dtype": "float64"},
            {"name": "地区", "dtype": "object"}]}
        ag._record_unrealizable_lesson(
            {"chart_id": "k1", "chart_type": "scatter", "x_column": "月收入",
             "y_column": "信用评分", "skill_hint": "viz_correlation"},
            "dtype=object 不是数值", _cust, "看客户信用")
        ag._record_unrealizable_lesson(
            {"chart_id": "k2", "chart_type": "scatter", "x_column": "地区",
             "y_column": "销售额", "skill_hint": "viz_correlation"},
            "地区是维度不是度量", _sales, "看销售")

        _got = get_lessons_for_stage("viz_correlation", limit=5,
                                     profile=_sales, intent="analysis")
        check("★★ 分析销售数据时，本表的教训排在第一条（同表优先）",
              bool(_got) and "地区" in _got[0], str(_got[:1]))
        _other = [g for g in _got if "月收入" in g]
        check("★★ 别份数据的教训带『来自其他数据集』标注（让 LLM 自行取舍）",
              bool(_other) and "其他数据集" in _other[0], str(_other))
        check("★ 本表那条【不】带标注（标注只加给异表，否则等于全都不可信）",
              "其他数据集" not in _got[0], _got[0][:60])
        # ⚠ 不能直接过滤掉异表教训：形态性规则恰恰是跨数据成立的那类
        #   （skill_scope 判 morphological 的正是它），丢掉等于把真证据扔了。
        check("★★ 异表教训仍然读得到，不是被过滤掉（过滤会丢掉形态性规则）",
              bool(_other), "异表教训一条都没读到 = 过滤过头了")
        # 不传 profile → 回到老行为（不排序不标注），保证 8 处调用方渐进迁移期间不炸
        _plain = get_lessons_for_stage("viz_correlation", limit=5)
        check("★ 不传 profile 时行为不变（渐进迁移：调用方一行不改也能跑）",
              len(_plain) == 2 and not any("其他数据集" in g for g in _plain),
              str(_plain))
        # intent 过滤：mining 桶里没有 viz_correlation 的教训
        _wrong_bucket = get_lessons_for_stage("viz_correlation", limit=5,
                                              profile=_sales, intent="mining")
        check("★ intent 过滤在路径层生效（问 mining 桶读不到 analysis 的教训）",
              not _wrong_bucket, str(_wrong_bucket))

        # ---- 粘连行（2026-09-17 真机 mining jsonl）----
        # 两段 JSON 中间没有换行，json.loads 报 Extra data。旧读侧整行跳过
        # → 那个指纹桶读到 0 条，写进去的教训静默消失。
        from v3.tools.lesson_meta import (_parse_jsonl_line, iter_lesson_records,
                                          write_lesson)
        glued = '{"skill":"ann_classification","lesson":"第一段","intent":"mining"}' \
                '{"skill":"ann_classification","lesson":"第二段","intent":"mining"}'
        parsed = _parse_jsonl_line(glued)
        check("★★ 粘连 JSONL 行能拆成两条（真机 mining 桶曾因此读到 0）",
              len(parsed) == 2
              and parsed[0]["lesson"] == "第一段"
              and parsed[1]["lesson"] == "第二段",
              str(parsed))
        # 正文里的 }{ 字面量不能当切分点
        nested = '{"skill":"x","lesson":"出现 }{ 字面量","intent":"mining"}'
        check("粘连拆分不误切正文里的 }{ 字面量",
              len(_parse_jsonl_line(nested)) == 1
              and "}{" in _parse_jsonl_line(nested)[0]["lesson"],
              str(_parse_jsonl_line(nested)))
        # 端到端：脏文件放进目录，iter 仍能读出两条
        dirty = Path("memory/lessons/mining")
        dirty.mkdir(parents=True, exist_ok=True)
        (dirty / "deadbeefdead.jsonl").write_text(glued + "\n", encoding="utf-8")
        got = [r for r in iter_lesson_records(Path("memory/lessons"), intent="mining")
               if r.get("lesson") in ("第一段", "第二段")]
        check("★★ 脏 jsonl 经 iter_lesson_records 仍读出两条（不是 0）",
              {r["lesson"] for r in got} == {"第一段", "第二段"},
              str([r.get("lesson") for r in got]))
        # 追加写：文件末尾没有换行时，新行不得再粘上去
        no_nl = Path("memory/lessons/mining/cafebabecafe.jsonl")
        no_nl.write_bytes(
            '{"skill":"ann_classification","lesson":"old","intent":"mining"}'
            .encode("utf-8"))
        write_lesson("memory/lessons", "glue", {
            "skill": "ann_classification", "lesson": "新来的一条",
            "intent": "mining", "schema_fingerprint": "cafebabecafe",
            "stage": "train_verdict",
        })
        raw = no_nl.read_text(encoding="utf-8")
        check("★★ 追加前补换行：末尾无 \\n 的旧文件不会再粘成一行",
              raw.count("\n") >= 2 and "}{" not in raw.replace("\n", " "),
              repr(raw[:120]))
    finally:
        os.chdir(cwd)
        ma.MEMORY_DIR, ma.ENTRIES_DIR = _orig
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    print("=" * 60)
    print(f"结果: {_passed} PASS / {_failed} FAIL")
    print("=" * 60)
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
