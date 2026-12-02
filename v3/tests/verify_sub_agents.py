"""阶段 0 验证脚本 — 不碰主图，独立验证 8 个子智能体。

分三层，从零风险到需要外部依赖：
  L1 导入层   ：8 个 sub_agents 能否 import、各子图工厂能否 compile
  L2 纯函数层 ：complexity_router / default_layout_builder / 各 validate（用 mock profile）
  L3 LLM 层   ：with_structured_output 在自定义 base_url + gpt-4.1 下能否工作（最大未知数）

用法（在项目根目录 D:/agent_project/analysis_agent 下）：
  python -m v3.tests.verify_sub_agents          # 只跑 L1 + L2（无需网络）
  python -m v3.tests.verify_sub_agents --llm    # 加跑 L3（需要 .env 里的 LLM 配置）
"""
from __future__ import annotations

import ast
import os
import re
import sys
import traceback

# 让无 emoji 终端也能跑
PASS = "[PASS]"
FAIL = "[FAIL]"
SKIP = "[SKIP]"

_results: list[tuple[str, str, str]] = []  # (layer, name, status)


def _record(layer: str, name: str, ok: bool, detail: str = ""):
    status = PASS if ok else FAIL
    _results.append((layer, name, status))
    line = f"  {status} {name}"
    if detail:
        line += f"  — {detail}"
    print(line)


def _skip(layer: str, name: str, reason: str):
    _results.append((layer, name, SKIP))
    print(f"  {SKIP} {name}  — {reason}")


def _source_with_i18n_text(source: str) -> str:
    """源码文案断言同时检查调用点引用的语言资源（不执行源码表达式）。"""
    from v3.infra.i18n import t
    keys = re.findall(r'''\bt\(\s*["']([^"']+)["']''', source)
    return source + "\n" + "\n".join(t(key) for key in keys)


def _clean_lesson_lines(match) -> int:
    """从生产 `memory/lessons/**/*.jsonl` 里删掉满足 match(record) 的**行**。返回删除行数。

    ★★ 为什么需要这个（2026-09-13）：落盘改成 `<intent>/<schema_fp>.jsonl` 之后，
      各处清理用的 `glob("test_9x_*.json")` **一条都删不掉** —— 文件名现在是指纹，
      跟测试用例名再无关系。后果是测试造的假教训**静默留在生产目录**，
      被真机当历史教训注入 prompt（迁移时实测捞出两条：交易证件号码 / 身份证号）。
      这正是本次改动要治的串味，讽刺的是差点由测试自己制造。

    ⚠ 只删行、不删整文件：同一个 .jsonl 里可能还有真机攒的教训，
      整文件删就把真资产一起清了（教训是攒出来的、不可重建）。
    """
    import json as _j
    from v3.agents.memory_agent import LESSONS_DIR
    if not LESSONS_DIR.exists():
        return 0
    removed = 0
    for f in list(LESSONS_DIR.rglob("*.jsonl")):
        keep, drop = [], 0
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = _j.loads(line)
            except _j.JSONDecodeError:
                keep.append(line)
                continue
            if match(rec):
                drop += 1
            else:
                keep.append(line)
        if not drop:
            continue
        removed += drop
        if keep:
            f.write_text("\n".join(keep) + "\n", encoding="utf-8")
        else:
            f.unlink()
    return removed


# ============================================================
# Mock 数据画像（模拟 data_profiler.profile_excel 的输出）
# ============================================================

def _mock_profile() -> dict:
    """构造一个有时间列 + 多数值列 + 分类列的混合型画像，覆盖大多数分支。"""
    return {
        "file_name": "mock_sales.xlsx",
        "sheet_names": ["Sheet1"],
        "active_sheet": "Sheet1",
        "row_count": 1000,
        "column_count": 6,
        "columns": [
            {"name": "订单日期", "dtype": "datetime64[ns]", "null_count": 0,
             "null_rate": 0.0, "unique_count": 365, "sample_values": ["2025-01-01"],
             "min": "2025-01-01", "max": "2025-12-31"},
            {"name": "地区", "dtype": "object", "null_count": 0, "null_rate": 0.0,
             "unique_count": 5, "sample_values": ["华东", "华北"],
             "categories": ["华东", "华北", "华南", "西部", "东北"]},
            {"name": "产品类别", "dtype": "object", "null_count": 20, "null_rate": 0.02,
             "unique_count": 8, "sample_values": ["电子", "服装"],
             "categories": ["电子", "服装", "食品", "家居", "图书", "玩具", "运动", "美妆"]},
            {"name": "销售额", "dtype": "float64", "null_count": 50, "null_rate": 0.05,
             "unique_count": 950, "sample_values": ["1234.5"],
             "min": 10.0, "max": 99999.0, "mean": 5000.0, "std": 3000.0},
            {"name": "数量", "dtype": "int64", "null_count": 0, "null_rate": 0.0,
             "unique_count": 100, "sample_values": ["5"],
             "min": 1.0, "max": 500.0, "mean": 50.0, "std": 30.0},
            {"name": "利润", "dtype": "float64", "null_count": 0, "null_rate": 0.0,
             "unique_count": 900, "sample_values": ["234.5"],
             "min": -500.0, "max": 30000.0, "mean": 1500.0, "std": 1000.0},
        ],
        "sample_rows": [
            {"订单日期": "2025-01-01", "地区": "华东", "产品类别": "电子",
             "销售额": 1234.5, "数量": 5, "利润": 234.5},
        ],
    }


def _mock_insight() -> dict:
    return {
        "data_type": "时序数据",
        "key_dimensions": ["地区", "产品类别"],
        "key_metrics": ["销售额", "数量", "利润"],
        "time_column": "订单日期",
        "has_null_issue": False,
        "has_outlier_hint": True,
        "has_anomaly": False,
        "recommended_analyses": ["趋势分析", "分类对比", "相关性分析"],
        "requires_custom_layout": True,
        "analysis_notes": "mock 洞察",
    }


# ============================================================
# L1：导入 + 编译
# ============================================================

# 2026-09-27：分析专属节点迁到 v3/analysis_agents/agents/，共享件留在 v3/agents/。
# 测试里的 `sa.xxx` 两边都要取，这里把两个包合成一个命名空间。
_SHARED_AGENT_MODULES = {"models", "memory_agent", "skill_gen_agent"}


def _agents_ns():
    import types
    import v3.agents as _shared
    import v3.analysis_agents.agents as _analysis
    ns = types.SimpleNamespace()
    for _pkg in (_shared, _analysis):
        for _k in _pkg.__all__:
            setattr(ns, _k, getattr(_pkg, _k))
    return ns


def layer1_imports():
    print("\n=== L1 导入 + 编译 ===")

    # 1. 包导入
    try:
        sa = _agents_ns()
        _record("L1", "import sub_agents 包", True)
    except Exception as e:
        _record("L1", "import sub_agents 包", False, repr(e))
        traceback.print_exc()
        return  # 包都导不进，后面没意义

    # 2. 各模块逐个导入
    modules = [
        "models", "insight_agent", "complexity_router", "ui_design_agent",
        "skill_select", "multimodal_review", "data_cleaning_agent",
        "memory_agent", "skill_gen_agent",
    ]
    for m in modules:
        try:
            __import__(f"v3.agents.{m}" if m in _SHARED_AGENT_MODULES
                       else f"v3.analysis_agents.agents.{m}")
            _record("L1", f"import {m}", True)
        except Exception as e:
            _record("L1", f"import {m}", False, repr(e))

    # 3. 子图工厂能否 compile（不调用 LLM，仅构建图）
    fake = dict(base_url="http://x", api_key="x", model="gpt-4.1")
    compile_targets = [
        ("ui_design 子图",
         lambda: sa.create_ui_design_subgraph(**fake)),
        ("data_cleaning 子图",
         lambda: sa.create_data_cleaning_subgraph(**fake)),
        ("skill_gen 子图",
         lambda: sa.create_skill_gen_subgraph(**fake)),
    ]
    for name, fn in compile_targets:
        try:
            fn()
            _record("L1", f"compile {name}", True)
        except Exception as e:
            _record("L1", f"compile {name}", False, repr(e))

    # 4. 节点工厂能否构建（insight / multimodal / memory / planning / review_expert）
    node_targets = [
        ("insight_node 工厂", lambda: sa.create_insight_node(**fake)),
        ("multimodal_review 工厂（无视觉模型→noop）",
         lambda: sa.create_multimodal_review_node("", "", "")),
        ("memory_node 工厂", lambda: sa.create_memory_node(**fake)),
        ("planning_node 工厂", lambda: sa.create_planning_node(**fake)),
        ("supervisor_dispatch 工厂", lambda: sa.create_supervisor_dispatch(**fake)),
        ("review_expert_node 工厂", lambda: sa.create_review_expert_node(**fake)),
    ]
    for name, fn in node_targets:
        try:
            fn()
            _record("L1", f"build {name}", True)
        except Exception as e:
            _record("L1", f"build {name}", False, repr(e))

    # 5. 编排层：ChartSpec 循环子图 + 主图能否 compile（阶段 1-3 产物）
    try:
        from v3.infra.sandbox import DaytonaSandboxManager
        from v3.analysis_agents.graph.analysis_gen_code_subagent import create_analysis_subgraph
        mgr = DaytonaSandboxManager(api_key="")
        create_analysis_subgraph(sandbox_mgr=mgr, **fake)
        _record("L1", "compile analysis_subgraph（ChartSpec 循环）", True)
    except Exception as e:
        _record("L1", "compile analysis_subgraph（ChartSpec 循环）", False, repr(e))

    try:
        from v3.analysis_agents.graph.analysis_subagent import create_analysis_agent
        create_analysis_agent(base_url="http://x", api_key="x", model="gpt-4.1", daytona_api_key="")
        _record("L1", "compile analysis_subagent 数据分析图", True)
    except Exception as e:
        _record("L1", "compile supervisor 主图", False, repr(e))

    # 6. 建沙箱链路的超时保护（★ 2026-08-06 真机：analysis 停在"开始数据感知..."
    #    就再无下一行 —— wait_for_sandbox_start() 与两个初始化 run_code() 都是
    #    裸 SDK 调用、无超时，网络卡住时无限等，表现为"卡死且不报错"。
    #    run_code() 方法本身早有线程+超时保护，唯独建沙箱这段漏了。）
    try:
        import inspect
        import time as _t

        from v3.infra.sandbox import DaytonaSandboxManager, _call_with_timeout

        # 卡死必须抛 TimeoutError，而不是一直等
        _t0 = _t.time()
        _timed_out = False
        try:
            _call_with_timeout(lambda: _t.sleep(30), 0.3, "等待沙箱启动")
        except TimeoutError:
            _timed_out = True
        _elapsed = _t.time() - _t0
        _record("L1", "★ 卡死的调用会超时抛错（不再无限等）",
                _timed_out and _elapsed < 5, f"耗时 {_elapsed:.1f}s")

        # 正常返回 / 内部异常原样透出（超时机制不能吞掉真实错误）
        _record("L1", "超时包装不影响正常返回",
                _call_with_timeout(lambda: "OK", 5, "x") == "OK")
        try:
            _call_with_timeout(
                lambda: (_ for _ in ()).throw(RuntimeError("boom")), 5, "x")
            _record("L1", "内部异常原样透出", False, "异常被吞了")
        except RuntimeError:
            _record("L1", "★ 内部异常原样透出（不被超时机制吞掉）", True)

        # 建沙箱链路那四步都必须包上，且不能残留裸调用
        _src = inspect.getsource(DaytonaSandboxManager.create_sandbox)
        for _what in ("创建沙箱", "等待沙箱启动", "安装中文字体", "初始化 matplotlib"):
            _record("L1", f"★ 建沙箱链路「{_what}」有超时保护",
                    f'"{_what}"' in _src)
        _record("L1", "★ 无残留的裸 wait_for_sandbox_start() 调用",
                "self._sandbox.wait_for_sandbox_start()" not in _src)
        # 超时后要走既有重试（不是直接抛给用户）
        _record("L1", "超时被 except 捕获 → 走 create_sandbox 既有重试",
                "except (Exception, TimeoutError)" in _src)
    except Exception as e:
        _record("L1", "建沙箱超时保护", False, repr(e))


# ============================================================
# L2：纯函数（无需 LLM）
# ============================================================

def layer2_pure():
    print("\n=== L2 纯函数 ===")
    sa = _agents_ns()
    from v3.analysis_agents.agents.ui_design_agent import (
        _validate_layout_plan, LayoutPlanModel,
    )

    profile = _mock_profile()
    insight = _mock_insight()

    # complexity_router
    try:
        verdict = sa.complexity_router(profile, insight)
        ok = verdict in ("complex", "simple")
        _record("L2", "complexity_router", ok, f"→ {verdict}")
    except Exception as e:
        _record("L2", "complexity_router", False, repr(e))

    # default_layout_builder
    layout = None
    try:
        layout = sa.default_layout_builder(insight, profile)
        charts = layout.get("charts", [])
        ok = len(charts) >= 1
        # 校验列名都真实存在
        valid_cols = {c["name"] for c in profile["columns"]}
        bad = [c["chart_id"] for c in charts
               if c["x_column"] not in valid_cols or
               (c["y_column"] and c["y_column"] not in valid_cols)]
        ok = ok and not bad and layout.get("richer_required") == 0
        _record("L2", "default_layout_builder", ok,
                f"{len(charts)} 图，非法列={bad}，richer_required={layout.get('richer_required')}")
    except Exception as e:
        _record("L2", "default_layout_builder", False, repr(e))

    # skill_select_node（用 default 生成的 layout）
    try:
        state = {"layout_plan": layout, "insight_report": insight,
                 "data_profile": profile}
        out = sa.skill_select_node(state)
        plan = out.get("analysis_plan", [])
        ok = len(plan) >= 1 and "data_loading" in plan
        _record("L2", "skill_select_node", ok, f"plan={plan}")
    except Exception as e:
        _record("L2", "skill_select_node", False, repr(e))

    # _validate_layout_plan：构造一个含非法列的方案，应报错
    try:
        bad_plan = LayoutPlanModel(
            page_title="t", layout_type="single_col",
            charts=[{
                "chart_id": "c1", "chart_type": "bar_chart", "title": "x",
                "x_column": "不存在的列", "y_column": "销售额",
                "color_column": None, "position": "full_width",
                "skill_hint": "viz_category",
            }],
            design_rationale="r",
        )
        errors = _validate_layout_plan(bad_plan, profile, sa_available_skills())
        ok = len(errors) > 0  # 应当检出非法列
        _record("L2", "_validate_layout_plan 检出非法列", ok,
                f"{len(errors)} 个错误")
    except Exception as e:
        _record("L2", "_validate_layout_plan 检出非法列", False, repr(e))

    # _validate_layout_plan：新图表类型 + 满足 MIN_CHARTS（4张）应通过
    try:
        good_plan = LayoutPlanModel(
            page_title="t", layout_type="two_col",
            charts=[
                {"chart_id": "c1", "chart_type": "grouped_bar", "title": "分类交叉",
                 "x_column": "地区", "y_column": "销售额",
                 "color_column": "产品类别", "position": "full_width",
                 "skill_hint": "viz_grouped_bar"},
                {"chart_id": "c2", "chart_type": "line_chart", "title": "趋势",
                 "x_column": "订单日期", "y_column": "销售额",
                 "color_column": None, "position": "full_width",
                 "skill_hint": "viz_trend"},
                {"chart_id": "c3", "chart_type": "boxplot", "title": "分布",
                 "x_column": "地区", "y_column": "利润",
                 "color_column": None, "position": "full_width",
                 "skill_hint": "viz_boxplot"},
                {"chart_id": "c4", "chart_type": "pie_chart", "title": "占比",
                 "x_column": "产品类别", "y_column": "数量",
                 "color_column": None, "position": "top_right",
                 "skill_hint": "viz_distribution"},
            ],
            design_rationale="r",
        )
        errors = _validate_layout_plan(good_plan, profile, sa_available_skills())
        ok = len(errors) == 0  # 新图表类型 + 合法列 + 满足最少4张 → 应通过
        _record("L2", "_validate_layout_plan 新图表类型通过", ok,
                f"{len(errors)} 个错误")
    except Exception as e:
        _record("L2", "_validate_layout_plan 新图表类型通过", False, repr(e))

    # _validate_layout_plan：图表数不足 MIN_CHARTS 应被打回
    try:
        few_plan = LayoutPlanModel(
            page_title="t", layout_type="single_col",
            charts=[
                {"chart_id": "c1", "chart_type": "bar_chart", "title": "对比",
                 "x_column": "地区", "y_column": "销售额",
                 "color_column": None, "position": "full_width",
                 "skill_hint": "viz_category"},
            ],
            design_rationale="r",
        )
        errors = _validate_layout_plan(few_plan, profile, sa_available_skills())
        ok = any("图表数量不足" in e for e in errors)  # 1张 < 4张 → 应报错
        _record("L2", "_validate_layout_plan 图表数不足检出", ok,
                f"{len(errors)} 个错误")
    except Exception as e:
        _record("L2", "_validate_layout_plan 图表数不足检出", False, repr(e))

    # get_available_skills：应包含 4 个新增 viz skill（共 12 个）
    try:
        from v3.agents.skill_loader import get_available_skills
        skills = get_available_skills()
        new_skills = {"viz_grouped_bar", "viz_boxplot", "viz_treemap", "viz_sankey"}
        ok = len(skills) >= 12 and new_skills.issubset(set(skills))
        _record("L2", "get_available_skills 含新技能", ok, f"count={len(skills)}")
    except Exception as e:
        _record("L2", "get_available_skills 含新技能", False, repr(e))

    # memory 检索接口（空库应返回空列表，不报错）
    try:
        mems = sa.query_memories(limit=3)
        lessons = sa.get_lessons_for_stage("viz_category", limit=5)
        ok = isinstance(mems, list) and isinstance(lessons, list)
        _record("L2", "memory query/lessons（空库）", ok,
                f"mems={len(mems)}, lessons={len(lessons)}")
    except Exception as e:
        _record("L2", "memory query/lessons（空库）", False, repr(e))

    # data_cleaning fallback plan（纯规则，无 LLM）
    try:
        from v3.analysis_agents.agents.data_cleaning_agent import _fallback_plan
        fb = _fallback_plan(profile, insight)
        ok = "steps" in fb and len(fb["steps"]) >= 1
        _record("L2", "data_cleaning _fallback_plan", ok,
                f"{len(fb['steps'])} 步")
    except Exception as e:
        _record("L2", "data_cleaning _fallback_plan", False, repr(e))

    # planning build_execution_plan（确定性兜底 + stages 组装）
    try:
        from v3.analysis_agents.agents.planning_agent import build_execution_plan, _sanitize_stages
        p = build_execution_plan(profile, insight)  # complex + 有异常提示
        ok = (p["stages"][-1] == "report" and "analysis" in p["stages"]
              and p["complexity"] in ("complex", "simple"))
        _record("L2", "planning build_execution_plan", ok,
                f"complexity={p['complexity']}, stages={p['stages']}")
    except Exception as e:
        _record("L2", "planning build_execution_plan", False, repr(e))

    # planning _sanitize_stages（过滤非法枚举 + 补齐必需阶段）
    try:
        from v3.analysis_agents.agents.planning_agent import _sanitize_stages
        s = _sanitize_stages(["foo", "viz_category", "analysis"], "complex", True)
        ok = s == ["data_cleaning", "ui_design", "analysis", "report"]
        _record("L2", "planning _sanitize_stages", ok, f"→ {s}")
    except Exception as e:
        _record("L2", "planning _sanitize_stages", False, repr(e))

    # supervisor_dispatch（全局迭代超限 → accept；非法 target → skill）
    try:
        disp = sa.create_supervisor_dispatch()
        over = disp({"supervisor_directive": {"target": "ui_design"}, "global_iteration": 99})
        bad = disp({"supervisor_directive": {"target": "xxx"}, "global_iteration": 0})
        ok = over == "accept" and bad == "skill"
        _record("L2", "supervisor_dispatch 兜底", ok, f"超限→{over}, 非法→{bad}")
    except Exception as e:
        _record("L2", "supervisor_dispatch 兜底", False, repr(e))

    # analysis_subgraph work_list（前置技能 + ChartSpec 展开 + 同种图多张）
    try:
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _work_list, _chart_unrealizable_reason
        layout = {"charts": [
            {"chart_id": "chart_01", "chart_type": "bar_chart", "title": "A",
             "x_column": "地区", "y_column": "销售额", "color_column": None, "skill_hint": "viz_category"},
            {"chart_id": "chart_02", "chart_type": "bar_chart", "title": "B",
             "x_column": "地区", "y_column": "数量", "color_column": None, "skill_hint": "viz_category"},
        ]}
        items = _work_list({"layout_plan": layout, "data_profile": profile})
        keys = [it["key"] for it in items]
        # 同种图（都 viz_category）但 key 不同 → 破除"同种图只一张"
        ok = ("viz_chart_01" in keys and "viz_chart_02" in keys
              and items[0]["key"] == "data_loading")
        _record("L2", "analysis _work_list（ChartSpec 展开）", ok, f"keys={keys}")
    except Exception as e:
        _record("L2", "analysis _work_list（ChartSpec 展开）", False, repr(e))

    # analysis 逃生口（不可实现的 ChartSpec）
    try:
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _chart_unrealizable_reason
        bad_chart = {"chart_id": "c9", "x_column": "不存在的列", "y_column": "销售额", "color_column": None}
        reason = _chart_unrealizable_reason(bad_chart, profile)
        good_chart = {"chart_id": "c1", "x_column": "地区", "y_column": "销售额", "color_column": None}
        ok = bool(reason) and not _chart_unrealizable_reason(good_chart, profile)
        _record("L2", "analysis 逃生口（不可实现检测）", ok, f"检出: {reason[:40]}")
    except Exception as e:
        _record("L2", "analysis 逃生口（不可实现检测）", False, repr(e))

    # 教训沉淀 + 读回（unrealizable → memory/lessons/ → get_lessons_for_stage）
    try:
        import shutil
        from pathlib import Path
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _record_unrealizable_lesson
        from v3.agents.memory_agent import get_lessons_for_stage

        # 用临时目录避免污染真实 memory
        test_lessons_dir = Path("memory/lessons/_test_verify")
        test_lessons_dir.mkdir(parents=True, exist_ok=True)

        # 模拟写一条教训
        test_chart = {
            "chart_id": "test_99", "chart_type": "scatter",
            "x_column": "交易证件号码", "y_column": "交易金额",
            "skill_hint": "viz_correlation",
        }
        _record_unrealizable_lesson(test_chart, "dtype=object 不是数值类型")

        # 读回：get_lessons_for_stage 应能找到这条
        lessons = get_lessons_for_stage("viz_correlation", limit=10)
        found = any("交易证件号码" in l for l in lessons)
        _record("L2", "教训沉淀+读回（unrealizable lesson）", found,
                f"lessons={len(lessons)}, 含证件号={found}")

        # 清理测试文件（只删测试写的那条）
        # ★ 落盘改 <intent>/<schema_fp>.jsonl 后，按 chart_id 匹配文件名
        #   **一条都删不掉**（文件名现在是指纹）—— 测试数据会静默留在生产
        #   memory/lessons/ 里，被真机当历史教训注入 prompt。
        #   9-13 迁移时实测捞出两条这样的残留（"交易证件号码"/"身份证号"）。
        #   ⇒ 改成按行内容删，整文件删不行（会连带删掉真机攒的教训）。
        _clean_lesson_lines(lambda r: r.get("x_column") == "交易证件号码")
        if test_lessons_dir.exists():
            shutil.rmtree(test_lessons_dir, ignore_errors=True)
    except Exception as e:
        _record("L2", "教训沉淀+读回（unrealizable lesson）", False, repr(e))

    # ---- ㉔ ★★ user_intent 透传进图表子图（B2，2026-09-02）----
    #   这一维此前**恒为空串**，而它不是"漏写"：CodeGenState 里根本没这个字段。
    #   后果：教训按"相同意图"检索时永远对不上号 —— 攒了也用不上。
    #   ⚠ 改 State 必须同步声明，否则就是 LangGraph 丢字段第**五**次
    #     （_plan / chart_metrics / chart_insights / _raw_model 之后）。
    try:
        from v3.analysis_agents.state import CodeGenState
        ok = "user_intent" in CodeGenState.__annotations__
        _record("L2", "CodeGenState 声明了 user_intent（LangGraph 丢字段第五次防线）",
                ok, f"字段数={len(CodeGenState.__annotations__)}")
    except Exception as e:
        _record("L2", "CodeGenState 声明了 user_intent（LangGraph 丢字段第五次防线）",
                False, repr(e))

    # ㉔b analysis_node 真的传了，**且不带 `or "默认值"` 兜底**。
    #   兜底字符串是本项目最隐蔽的失效方式：它把"上游没传"伪装成"用户就这么说的"
    #   —— review_expert / ui_design 四个 prompt 一直落到 `or "通用数据分析"`，
    #   日志里看不出任何异常（真机 eff14e19 的教训）。
    try:
        import inspect
        import re as _re
        import v3.analysis_agents.graph.analysis_subagent as _AS
        _src = inspect.getsource(_AS)
        _m = _re.search(r"subgraph_input = CodeGenState\((.*?)\n        \)", _src, _re.S)
        _seg = _m.group(1) if _m else ""
        # ★ 2026-09-15：源头改成 state["user_raw"]（用户原话），
        #   CodeGenState 的字段名仍叫 user_intent（它对应教训记录里那个元数据字段，
        #   定义一直是"用户原话"）。所以这里要求的是"取 user_raw 喂进去"。
        _passed_in = 'user_intent=state.get("user_raw"' in _seg.replace(" ", "")
        # 兜底串检测：只禁**非空**兜底（`or "通用数据分析"` 这种编一句用户没说的话）。
        # ⚠ `or ""` 是把 None 归一成空串，**不是**兜底 —— 空串会让第③级判不出
        #   （落 other），那正是"拿不到就别猜"的正确行为。
        #   原判据用 `or\s+["\']` 一律禁，会把 `or ""` 也判成违规 ——
        #   那是判据自己过宽（2026-09-15 改 user_raw 时当场撞上）。
        _has_fallback = _re.search(r'user_intent=.*?\bor\s+["\'][^"\']+["\']',
                                   _seg) is not None
        ok = _passed_in and not _has_fallback
        _record("L2", "analysis_node 透传用户原话进子图（取 user_raw，且无非空兜底）", ok,
                f"传了={_passed_in} 有非空兜底={_has_fallback}")
    except Exception as e:
        _record("L2", "analysis_node 透传用户原话进子图（取 user_raw，且无非空兜底）",
                False, repr(e))

    # ㉔c ★ 端到端：真的落到教训文件里（从**真实产物**读回，不查代码字符串）。
    #   铁律 2：判据类代码单测必然自洽，只有从真实产物算起才抓到口径错误。
    try:
        import json as _json
        from pathlib import Path
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _record_unrealizable_lesson
        from v3.agents.memory_agent import LESSONS_DIR

        _intent = "看一下各地区退货率和利润的关系"
        _record_unrealizable_lesson(
            {"chart_id": "test_97", "chart_type": "scatter",
             "x_column": "客户身份证号", "y_column": "金额", "skill_hint": "viz_correlation"},
            "标识符列不能做散点图 X 轴",
            {"columns": [{"name": "金额", "dtype": "int64"}], "row_count": 10},
            _intent,
        )
        # ★ 落盘改 `<intent>/<schema_fp>.jsonl` 后不能再按 chart_id 找文件
        #   （文件名现在是指纹）。改成按 user_intent 定位那一行 ——
        #   本来要断言的就是它，用它当定位键不引入第二套判据。
        _hits = [(f, _json.loads(l))
                 for f in sorted(LESSONS_DIR.rglob("*.jsonl"))
                 for l in f.read_text(encoding="utf-8").splitlines()
                 if l.strip() and _json.loads(l).get("user_intent") == _intent]
        _rec = _hits[-1][1] if _hits else {}
        ok = (_rec.get("user_intent") == _intent
              and bool(_rec.get("file_fingerprint"))
              and bool(_rec.get("schema_fingerprint")))
        _record("L2", "教训文件里 user_intent 非空（端到端，读真实产物）", ok,
                f"user_intent={_rec.get('user_intent', '')[:20]!r} "
                f"fp={str(_rec.get('file_fingerprint', ''))[:8]} "
                f"schema={str(_rec.get('schema_fingerprint', ''))[:8]}")
        # 清理：只删本用例写进去的那些行（整文件删会连带删掉真机攒的教训）
        _clean_lesson_lines(lambda r: r.get("user_intent") == _intent)
    except Exception as e:
        _record("L2", "教训文件里 user_intent 非空（端到端，读真实产物）", False, repr(e))

    # ㉔d unrealizable 分支把 state 里的 user_intent 传下去（调用点在生产路径上）。
    #   函数签名有参数 ≠ 调用方真的传了 —— 同 active 字段"写了没人读"的坑。
    try:
        import inspect
        import re as _re
        import v3.analysis_agents.graph.analysis_gen_code_subagent as _GC
        _src = inspect.getsource(_GC)
        _code_only = "\n".join(ln for ln in _src.splitlines()
                               if not ln.strip().startswith("#"))
        ok = _re.search(r"_record_unrealizable_lesson\(chart, reason, data_schema,\s*"
                        r'state\.get\("user_intent"', _code_only) is not None
        _record("L2", "unrealizable 调用点真的传 state 的 user_intent", ok, "")
    except Exception as e:
        _record("L2", "unrealizable 调用点真的传 state 的 user_intent", False, repr(e))

    # P0-2：_plan 必须在 SkillGenState schema 里（2026-08-18）
    # LangGraph 静默丢弃 schema 外的 key —— 漏声明的表现不是报错，而是 gen_node
    # 拿到的 plan 恒为 None、每次都走硬编码占位降级，SkillPlanModel 规划全作废。
    try:
        from v3.agents.skill_gen_agent import SkillGenState
        ann = SkillGenState.__annotations__
        _record("L2", "P0-2 SkillGenState 声明了 _plan", "_plan" in ann,
                f"字段数={len(ann)}")
    except Exception as e:
        _record("L2", "P0-2 SkillGenState 声明了 _plan", False, repr(e))

    # P0-4：教训检索必须剥 _vN（2026-08-18）
    # 升级产出变体名（viz_category_v2），教训却挂根 skill（viz_category）。
    # 不剥就永远对不上 —— 恰恰是升级过的 skill 最需要教训，却唯一查不到。
    # 这个失效是静默的（只表现为"教训池突然空了"），故必须有负向用例守。
    try:
        import json
        from pathlib import Path
        from v3.agents.memory_agent import get_lessons_for_stage, _strip_version_suffix

        # 剥离规则本身（含"中间的 _v2 不能剥"这个边界）
        rules_ok = all(_strip_version_suffix(a) == b for a, b in (
            ("viz_category_v2", "viz_category"), ("viz_category", "viz_category"),
            ("ann_classification_v7", "ann_classification"), ("viz_category_v10", "viz_category"),
            ("viz_v2_category", "viz_v2_category"), ("", ""),
        ))
        _record("L2", "P0-4 _strip_version_suffix 剥离规则", rules_ok)

        # 真 json 落盘 → 变体名读回根 skill 的教训（不 mock）
        _ld = Path("memory/lessons"); _ld.mkdir(parents=True, exist_ok=True)
        _probe = _ld / "test_97_vn_probe.json"
        _probe.write_text(json.dumps({
            "skill": "viz_category", "lesson": "test_97 根skill教训探针",
            "thread_id": "t", "created_at": "2026-08-18 00:00:00"}, ensure_ascii=False),
            encoding="utf-8")
        try:
            _L = "test_97 根skill教训探针"
            by_variant = _L in get_lessons_for_stage("viz_category_v2", limit=10)
            by_root = _L in get_lessons_for_stage("viz_category", limit=10)
            _record("L2", "P0-4 变体名(_v2)读回根 skill 教训", by_variant and by_root,
                    f"变体={by_variant}, 根名={by_root}")
        finally:
            _probe.unlink(missing_ok=True)
    except Exception as e:
        _record("L2", "P0-4 教训检索剥 _vN", False, repr(e))

    # 第2步：图表证据解析器 + 确定性指标（2026-08-19）
    # 用**真实产物**当输入（不手写假样例）：手抄件与真产物有差异时，
    # 测试全绿而线上照样错（ann_predict 的 _e2e_selftest 抓 ACTIVATION bug 的教训）。
    try:
        import re as _re
        from pathlib import Path as _Path
        from v3.tools.chart_evidence import (parse_chart_comment, build_chart_evidence,
                                             compute_chart_metrics,
                                             format_evidence_for_review,
                                             format_used_columns_for_codegen)

        _P = {"columns": [{"name": n} for n in
                          ["地区", "销售渠道", "会员等级", "主力品类", "客单价",
                           "满意度评分", "注册日期", "月均访问次数", "用户编号", "年龄"]]}

        # 形态 A（k=v）：含 `层级=[...]` 多列、`用户编号(计数)` 尾注、参数不当列
        _rA = parse_chart_comment(
            "# 选定列: 层级=[地区, 销售渠道], 数值列=用户编号(计数), 图表类型=treemap", _P)
        _okA = (_rA["parse_ok"] and _rA["form"] == "A"
                and _rA["columns"] == ["地区", "销售渠道", "用户编号"]
                and _rA["params"].get("图表类型") == "treemap")
        _record("L2", "第2步 选定列注释解析（形态A：多列/尾注/参数）", _okA,
                f"cols={_rA['columns']}, params={_rA['params']}")

        # 形态 B（自由中文）：只能靠真实列名查表
        _rB = parse_chart_comment("# 选定方案: 散点图（年龄 vs 月均访问次数，按会员等级着色）", _P)
        _record("L2", "第2步 选定列注释解析（形态B：自由中文查表）",
                _rB["parse_ok"] and set(_rB["columns"]) == {"年龄", "月均访问次数", "会员等级"},
                f"cols={_rB['columns']}")

        # ★ 负向：解析不出/幻觉列时绝不瞎猜 —— 错误证据比缺失证据更坏
        #   （错误证据会让评审做出错误分派，整轮重做白费）
        _rN = parse_chart_comment("fig = px.bar(df, x='地区')", _P)
        _rH = parse_chart_comment("# 选定列: 分类列=虚构的列, 数值列=客单价", _P)
        _record("L2", "第2步 解析失败/幻觉列不瞎猜",
                (not _rN["parse_ok"] and _rN["columns"] == []
                 and _rH["columns"] == ["客单价"] and "虚构的列" in _rH["unknown_values"]),
                f"无注释={_rN['columns']}, 幻觉={_rH['unknown_values']}")

        # 真实产物回归：**不写死某次 thread_id** —— output/ 会被清理，
        # 写死路径的断言迟早变成永久 SKIP（本条 2026-08-19 就这么失效过一次：
        # 断言指向已删的 e09a282d，跑出来是 SKIP，等于没测）。
        # 改成扫最新一份带「选定列」注释的 app.py，并从**它自己的数据文件**取真实列名。
        _apps = sorted(_Path("output").glob("*/dashboard/app.py"),
                       key=lambda p: p.stat().st_mtime, reverse=True) \
            if _Path("output").exists() else []
        _picked = None
        for _a in _apps:
            _txt = _a.read_text(encoding="utf-8", errors="ignore")
            if "选定列" in _txt or "选定方案" in _txt:
                _xl = sorted(_a.parent.glob("*.xlsx"))
                if _xl:
                    _picked = (_a, _txt, _xl[0])
                    break
        if _picked:
            _a, _txt, _xl = _picked
            try:
                import pandas as _pd
                _df = _pd.read_excel(_xl, engine="openpyxl")
                _RP = {"columns": [{"name": c, "dtype": str(_df[c].dtype)} for c in _df.columns]}
                _lines = _re.findall(r"#\s*选定(?:列|方案)\s*[:：][^\n]*", _txt)
                _cr = [{"chart_id": f"viz_chart_{i:02d}", "chart_type": "?", "skill_hint": "?",
                        "success": True, "unrealizable": False, "reason": "", "code": ln}
                       for i, ln in enumerate(_lines, 1)]
                _ev = build_chart_evidence(_cr, _RP)
                _m = compute_chart_metrics(_ev, _RP)
                _parsed = _m["total"] - len(_m["parse_failed"])
                # 判据：真实产物里**大部分**注释能解析（允许个别形态B只写方案名、
                # 如真机 681458b1 的 `# 选定方案: 散点图` 没带任何列名 → 按设计判证据缺失）。
                # 同时列复用矩阵必须非空 —— 若全空说明解析器整体失灵。
                _record("L2", "第2步 真实产物解析（自动取最新一份，不写死路径）",
                        _m["total"] > 0 and _parsed >= max(1, _m["total"] - 1)
                        and bool(_m["column_usage"]),
                        f"{_a.parent.parent.name[:8]}: 解析 {_parsed}/{_m['total']}, "
                        f"复用={ {k: v for k, v in _m['column_usage'].items() if v > 1} }, "
                        f"覆盖={_m['column_coverage']['used']}/{_m['column_coverage']['total']}")
            except Exception as _e2:
                _record("L2", "第2步 真实产物解析", False, repr(_e2))
        else:
            _skip("L2", "第2步 真实产物解析", "output/ 下暂无带注释的 app.py")

        # 证据文本：缺失必须明说，不能写成"（无）"被评审读成"确认没问题"
        _evF = build_chart_evidence(
            [{"chart_id": "c1", "chart_type": "bar", "skill_hint": "viz_category",
              "success": True, "code": "fig=px.bar(df)"}], _P)
        _txt = format_evidence_for_review(_evF, compute_chart_metrics(_evF, _P))
        _record("L2", "第2步 证据缺失明说（不写'（无）'、提醒勿扣分）",
                "证据缺失" in _txt and "不要因此扣分" in _txt and "（无）" not in _txt)

        # 2.4：喂回 codegen 的"已生成 viz 段摘要"（8 个基座一直在等这个字符串）
        _s0 = format_used_columns_for_codegen(build_chart_evidence([], _P))
        _s2 = format_used_columns_for_codegen(build_chart_evidence(
            [{"chart_id": "viz_chart_01", "chart_type": "line", "skill_hint": "viz_trend",
              "success": True, "code": "# 选定列: 时间列=注册日期, 数值列=客单价"}], _P))
        _record("L2", "第2步 codegen 已用列摘要（首图为空/后续含关键词）",
                _s0 == "" and "已生成 viz 段摘要" in _s2 and "注册日期" in _s2)
    except Exception as e:
        _record("L2", "第2步 图表证据解析器", False, repr(e))

    # 第2步：评审证据注入 + prompt 两处铁律（2026-08-19）
    try:
        import v3.analysis_agents.agents.review_expert as _RE
        from v3.analysis_agents.state import SupervisorState as _SS
        _record("L2", "第2步 chart_metrics 已声明在 SupervisorState",
                "chart_metrics" in _SS.__annotations__)
        _record("L2", "第2步 评审模板含 chart_evidence 占位",
                "{chart_evidence}" in _RE._USER_TEMPLATE)
        _record("L2", "第2步 评审 prompt 含'证据不足≠有问题'铁律",
                "证据不足 ≠ 有问题" in _RE._SYSTEM_PROMPT)
        _record("L2", "第2步 评审 prompt 含 target 分层指引（勿默认选 skill）",
                "不要因为 skill 最轻就默认选它" in _RE._SYSTEM_PROMPT)
    except Exception as e:
        _record("L2", "第2步 评审证据注入", False, repr(e))

    # 视觉评审：空响应不能误报"JSON 解析失败"（2026-08-20 真机）
    # 真机现象是"viz_chart_06 视觉审查：通过（评分 0/10）+ 评审过程出错: JSON 解析失败"。
    # 实测根因**不是模型坏、也不是格式问题**：qwen3.6-flash 是推理模型，
    #   我们自己封的 max_tokens 把思考预算吃光（reasoning_tokens 吃满、text_tokens=1、
    #   content=''）→ json.loads('') 抛 "Expecting value: line 1 column 1"。
    # 2026-09-26：不再自己封这个数（4000 上又截过一次），输出上限交给服务商默认值。
    #   所以这里断言的是"请求里不带 max_tokens"，而不是"默认等于某个数"。
    try:
        import json as _js
        import v3.infra.visual_reviewer as _VR

        _llm_probe = _VR.create_visual_reviewer("http://x", "k", "qwen3.6-flash")
        _record("L2", "视觉评审不设 max_tokens（上限交给模型服务商）",
                _llm_probe.max_tokens is None, str(_llm_probe.max_tokens))

        class _VResp:
            def __init__(self, c, md): self.content = c; self.response_metadata = md

        class _VLLM:
            def __init__(self, r): self.r = r
            def invoke(self, m): return self.r

        _empty = _VResp("", {"finish_reason": "length", "token_usage": {
            "completion_tokens": 1001,
            "completion_tokens_details": {"reasoning_tokens": 1000, "text_tokens": 1}}})
        _r_empty = _VR.review_screenshot(llm=_VLLM(_empty), screenshot_b64="AA",
                                        stage="viz_chart_06", current_code="c",
                                        data_summary="d", expected_chart_count=6)
        _record("L2", "视觉评审空响应报'空内容'而非'JSON 解析失败'",
                "空内容" in str(_r_empty["issues"])
                and "max_tokens" not in str(_r_empty["issues"])
                and _r_empty["passed"] is True,
                str(_r_empty["issues"])[:70])

        _ok = _VResp('```json\n{"passed":true,"score":8,"chart_count":6,'
                     '"chart_types":["柱状图"],"issues":[],"suggestions":[],'
                     '"fix_instructions":""}\n```', {"finish_reason": "stop"})
        _r_ok = _VR.review_screenshot(llm=_VLLM(_ok), screenshot_b64="AA", stage="s",
                                     current_code="c", data_summary="d",
                                     expected_chart_count=6)
        _low = _VResp('{"passed":true,"score":9,"chart_count":3,"chart_types":[],'
                      '"issues":[],"suggestions":[],"fix_instructions":""}',
                      {"finish_reason": "stop"})
        _r_low = _VR.review_screenshot(llm=_VLLM(_low), screenshot_b64="AA", stage="s",
                                      current_code="c", data_summary="d",
                                      expected_chart_count=6)
        _record("L2", "视觉评审正常响应可解析 + 图数不足仍被硬约束打回",
                _r_ok["score"] == 8 and _r_ok["passed"] is True
                and _r_low["passed"] is False and _r_low["score"] <= 1,
                f"正常={_r_ok['score']}, 图数不足={_r_low['score']}")

        class _VBoom:
            def invoke(self, m): raise _js.JSONDecodeError("x", "", 0)

        _r_boom = _VR.review_screenshot(llm=_VBoom(), screenshot_b64="AA", stage="s",
                                       current_code="c", data_summary="d",
                                       expected_chart_count=6)
        _record("L2", "视觉评审 invoke 抛错时不二次崩溃（response 可能为 None）",
                _r_boom["passed"] is True and "JSON 解析失败" in str(_r_boom["issues"]))
    except Exception as e:
        _record("L2", "视觉评审 max_tokens / 空响应处理", False, repr(e))

    # 截图瞬时失败要重试；无截图时评审必须被告知"两项无法验证、不给满分"（2026-08-20）
    # 真机 fbd5d23d：截图因 `keepalive ping timeout (close code 1011)` 一次失败即放弃，
    # 评审于是走纯文本路径、**在没看到图的情况下给了 score=9 一次通过** ——
    # 而"设计契合 15%""图文一致 20%"必须看图才能判。分数好看、依据残缺，
    # 比判错更隐蔽（判错至少会触发重做）。
    try:
        import time as _t
        from v3.script_agents._util import is_transient_api_error as _tr
        import v3.analysis_agents.graph.analysis_gen_code_subagent as _M

        _record("L2", "截图重试：keepalive timeout 判为瞬时、语法错误不判",
                _tr(Exception("Failed to run code: keepalive ping timeout (close code 1011)"))
                and not _tr(SyntaxError("invalid syntax")))

        class _ShotMgr:
            def __init__(self, fail_times, exc):
                self.n = 0; self.fail = fail_times; self.exc = exc
            def write_streamlit_app(self, *a, **k): pass
            def start_streamlit(self, *a, **k): pass
            # ★ 2026-09-08 修："截图老是失败"那个 bug 之后，screenshot_node
            #   改调 ensure_streamlit_started() 而不是自己维护标记，这里的
            #   假管理器要跟上，否则会在这条断言里 AttributeError（跑不到
            #   真正要验的重试逻辑就先炸了）。
            def ensure_streamlit_started(self, *a, **k): pass
            def take_streamlit_screenshot(self, stage, expected_charts=0):
                self.n += 1
                if self.n <= self.fail:
                    raise self.exc
                return b"PNG", ""

        _KA = Exception("Failed to run code: keepalive ping timeout (close code 1011)")
        _orig_sleep, _orig_writer = _t.sleep, _M.get_stream_writer
        _slept = []
        try:
            _t.sleep = lambda s: _slept.append(s)   # 免真实等待
            _M.get_stream_writer = lambda: (lambda e: None)

            def _run_shot(fail_times, exc):
                _slept.clear()
                _mgr = _ShotMgr(fail_times, exc)
                _sub = _M.create_analysis_subgraph("http://x", "k", "m", _mgr)
                _nd = _sub.nodes["screenshot"]
                _f = getattr(_nd, "bound", None) or getattr(_nd, "runnable", None) or _nd
                _f = getattr(_f, "func", None) or getattr(_f, "_func", None) or _f
                _o = _f({"current_stage": "full", "streamlit_code": {"viz_c1": "c"},
                         "analysis_plan": [], "screenshots": {},
                         "layout_plan": {"charts": [{"chart_id": "c1"}]}})
                return _o, _mgr.n

            _o1, _c1 = _run_shot(1, _KA)
            _record("L2", "截图重试：抖动一次后重试成功（截图救回）",
                    _o1.get("screenshots", {}).get("full") == "UE5H" and _c1 == 2
                    and len(_slept) >= 1, f"调用{_c1}次, sleep={_slept}")
            _o2, _c2 = _run_shot(9, _KA)
            _record("L2", "截图重试：超上限封顶 3 次并降级不崩",
                    _c2 == 3 and _o2.get("visual_review_passed") is True, f"调用{_c2}次")
            _o3, _c3 = _run_shot(9, ValueError("chart column missing"))
            _record("L2", "截图重试：非瞬时错误不重试（不白等）", _c3 == 1, f"调用{_c3}次")
        finally:
            _t.sleep = _orig_sleep
            _M.get_stream_writer = _orig_writer

        # 无截图 → 评审 prompt 必须带告知（证据不足也不能默认算通过）
        import v3.analysis_agents.agents.review_expert as _RE2
        _cap2 = {}

        class _RS:
            def invoke(self, msgs):
                _c = msgs[-1].content
                _cap2["user"] = _c if isinstance(_c, str) else " ".join(
                    p.get("text", "") for p in _c if isinstance(p, dict))
                _cap2["withimg"] = not isinstance(_c, str)
                return _RE2.ReviewVerdictModel(passed=True, score=9, strengths=["a"],
                                               issues=[], target="accept",
                                               reason="r", suggestion="s")

        class _RL:
            def __init__(self, *a, **k): pass
            def with_structured_output(self, *a, **k): return _RS()

        _o_chat, _o_w, _o_think = _RE2.ChatOpenAI, _RE2.get_stream_writer, _RE2.stream_think
        try:
            import asyncio as _aio
            _RE2.ChatOpenAI = _RL
            _RE2.get_stream_writer = lambda: (lambda e: None)
            async def _nt2(*a, **k): return None
            _RE2.stream_think = _nt2
            _nd2 = _RE2.create_review_expert_node(base_url="http://x", api_key="k", model="m",
                                                  vision_base_url="http://v",
                                                  vision_api_key="k", vision_model="vm")
            _B = {"user_intent": "x", "layout_plan": {"charts": []}, "report": "r",
                  "chart_results": [{"chart_id": "c1", "chart_type": "bar",
                                     "skill_hint": "viz_category", "success": True,
                                     "unrealizable": False, "reason": "",
                                     "code": "# 选定列: 分类列=地区, 数值列=利润"}],
                  "data_profile": {"columns": [{"name": "地区"}, {"name": "利润"}]},
                  "review_retry": 0, "global_iteration": 0}
            _aio.run(_nd2({**_B}))
            _u_no, _img_no = _cap2["user"], _cap2["withimg"]
            _aio.run(_nd2({**_B, "screenshots": {"full": "aGVsbG8="}}))
            _u_yes, _img_yes = _cap2["user"], _cap2["withimg"]
            _record("L2", "无截图 → 评审被告知设计契合/图文一致无法验证且不给满分",
                    ("未能取得仪表盘截图" in _u_no and "无从判断" in _u_no
                     and "不应给出 9-10 的满分" in _u_no and _img_no is False))
            _record("L2", "有截图 → 走带图评审且不加该告知",
                    _img_yes is True and "未能取得仪表盘截图" not in _u_yes)
        finally:
            _RE2.ChatOpenAI, _RE2.get_stream_writer, _RE2.stream_think = _o_chat, _o_w, _o_think
    except Exception as e:
        _record("L2", "截图重试 + 无截图告知", False, repr(e))

    # ★★ 元测试：现有 8 个 viz 基座必须能通过 skill_gen 自己的校验（2026-08-20）
    # 这是本轮最贵的一条教训。真机 8067dba3：评审判 target=skill → 升级路径终于走通
    # （viz_trend → viz_trend_v2、教训 3 条注入成功）→ 但 LLM 生成的 .md 被校验器
    # 连续三轮打回、最终放弃，_registry.json 里 viz 变体仍是 0。
    # 排查发现**校验器连它要保护的基座都判不过**：8 个基座 8/8 全败、且同样 4 个错误。
    # 三个 bug 全与 LLM 写得好不好无关：
    #   ① re.search 只取第一个 ```python 块，而基座首块是 43 字符的注释模板
    #      → plotly/字体/print 三项必然误报（一个 bug 派生三个假错误）
    #   ② 要求 "## 输出要求"，8 个基座一个都没有这节（它们用 "## 上下文感知"）
    #   ③ 要求占位符 {{CATEGORY_COL}}，而基座与 _UPGRADE_SYSTEM_PROMPT 都用真实列名
    # ★ 这条断言的意义：任何"凭想象加的校验规则"都会立刻在这里失败，
    #   而不是等到真机跑掉一轮才发现 —— 判据必须来自"基座自己能通过"。
    try:
        from pathlib import Path as _P2
        from v3.agents.skill_gen_agent import _validate_skill_md as _vsm
        _skill_dir = _P2(__file__).resolve().parents[1] / "skills"
        _bases = sorted(_skill_dir.glob("viz_*.md"))
        _fails = {p.stem: _vsm(p.read_text(encoding="utf-8"), p.stem) for p in _bases}
        _bad = {k: v for k, v in _fails.items() if v}
        _record("L2", f"★ 元测试：{len(_bases)} 个 viz 基座全部通过 skill_gen 校验",
                bool(_bases) and not _bad,
                "全部通过" if not _bad else f"未通过={_bad}")
        # 同时锁住那三个具体 bug 不复发（用最小样例，而非依赖基座内容）
        # ★ 这几个最小样例必须是**真能跑起来**的（2026-08-30 起）：
        #   校验器第 8 项新增了 dry_run（真实渲染一次），而原样例里 `fig`
        #   从未定义 —— 它当初只为测"章节匹配 / 代码块合并"而拼，从没打算能跑。
        #   dry_run 如实报出 `NameError: name 'fig' is not defined`，
        #   于是这三条元测试全被判失败。**是样例不完整，不是校验器错**：
        #   这正好证明 dry_run 抓得到 ast.parse 放过的错误。
        #   ⇒ 补成可运行的最小图（数据由 skill_dry_run 按引用列现造）。
        _multi = ("# 标题\n## 描述\nd\n## 参考案例\n"
                  "```python\n# 选定列: 分类列=<列名>\n```\n"
                  "```python\nimport plotly.express as px\n"
                  "fig = px.bar(df, x='银行', y='交易金额')\n"
                  "fig.update_layout(font=dict(family='SimHei'))\n"
                  "st.plotly_chart(fig)\nprint('ok')\n```\n"
                  "## 约束条件\nc\n")
        _record("L2", "元测试：校验器合并所有代码块（不只看第一块）",
                _vsm(_multi, "viz_x") == [], f"errs={_vsm(_multi, 'viz_x')}")
        _suffixed = _multi.replace("## 参考案例", "## 参考案例（桑基图）")
        _record("L2", "元测试：'## 参考案例' 允许带后缀（前缀匹配）",
                _vsm(_suffixed, "viz_x") == [], f"errs={_vsm(_suffixed, 'viz_x')}")
        _record("L2", "元测试：真实中文列名不再被判'硬编码'",
                _vsm(_multi.replace("st.plotly_chart(fig)",
                                    "x=df['交易金额']\nst.plotly_chart(fig)"), "viz_x") == [])
        # 负向：真正缺东西时仍要报错（不能因为放宽而变成永远通过）
        _record("L2", "元测试：缺 plotly_chart / 缺章节 仍能检出",
                len(_vsm("# t\n## 描述\nd\n## 参考案例\n```python\nprint(1)\n```\n## 约束条件\nc\n",
                         "viz_x")) >= 2)

        # ★ prompt 与校验器必须同源（2026-08-24）：真机产出的 viz_trend_v2 里出现了
        #   `## 输出要求` —— 因为 _UPGRADE_SYSTEM_PROMPT 当时仍写着旧的章节清单，
        #   而校验器已移除该要求。结果是"不报错但结构逐代分叉"（变体丢掉
        #   `## 上下文感知`、多出基座没有的章节），这类漂移没有任何机制会报警。
        #   同类教训已在 _validate_skill_md 的注释里写过：改判据必须三处同步。
        import v3.agents.skill_gen_agent as _SG
        # 注意判据写法：不能只查 "## 输出要求" 是否出现 —— 新措辞里它作为**反例**
        # 被提及（"不要新增 ## 输出要求 这类原文没有的章节"），字面检查必然命中。
        # 要查的是"有没有把它当成必需章节列出来"，即那份旧的章节清单是否还在。
        _up = _SG._UPGRADE_SYSTEM_PROMPT
        _record("L2", "prompt 与校验器同源：upgrade prompt 不再把已废弃章节列为必需",
                "## 约束条件 / ## 输出要求" not in _up
                and "完整保留原 Skill 的章节结构" in _up
                and "不要新增" in _up)
        # 验证产物不能留在生产池。
        # ⚠ 2026-08-28 更新：此处原注释写"get_available_skills 不看 active 字段，
        #   所以置 active=false 无效、必须删条目" —— 那是当时的实情（该字段写了
        #   但全项目没人读）。现已接上读取，下架变体可以置 active=false，
        #   不必删条目（删条目会连 upgraded_from 血缘一起丢，第 5 步要用它统计
        #   "同一变更在几个 fingerprint 上通过过"）。
        from v3.agents.skill_loader import get_available_skills as _gas
        _avail = _gas()
        _record("L2", "验证/临时产物未混入可用 skill 列表",
                not [s for s in _avail if s.endswith("_verify") or "verifyup" in s],
                f"viz 类={[s for s in _avail if s.startswith('viz_')]}")
    except Exception as e:
        _record("L2", "★ 元测试：viz 基座通过 skill_gen 校验", False, repr(e))

    # 评审驱动重排版：评审意见 + 读数 + 上一版布局必须传到 ui_design（2026-08-20）
    # 真机 4c57b7f5 暴露的空转：评审判 target=ui_design 并写了具体意见，但
    # ui_design_node 只传 insight/列清单/skill/意图 → 意见被整句丢弃 →
    # 子图从同一份输入盲重生成 → 销售额复用 4→5 张、覆盖率 47% 未动。
    # ★ 用真实调用验证，不比对源码文本（后者在转义/空格变动时会假通过或假失败）。
    try:
        import v3.analysis_agents.agents.ui_design_agent as _UI
        from v3.analysis_agents.agents.ui_design_agent import UIDesignState as _UIS

        _record("L2", "评审驱动 ui_design：State 声明了三个新输入",
                all(k in _UIS.__annotations__
                    for k in ("review_suggestion", "chart_metrics", "previous_plan")))
        _record("L2", "评审驱动 ui_design：独立的第三条 prompt（与 FIX 分开）",
                hasattr(_UI, "_REVIEW_PROMPT_TEMPLATE")
                and "判定不合格" in _UI._REVIEW_PROMPT_TEMPLATE
                and "尚未被使用的列" in _UI._REVIEW_PROMPT_TEMPLATE)

        # 读数渲染：有读数讲事实、无读数明说（不能写"（无）"被读成"上一版没问题"）
        _ms = _UI._format_metrics_for_ui({
            "column_usage": {"销售额": 5, "产品类别": 4, "地区": 1},
            "unused_columns": ["成本", "数量"],
            "chart_type_dist": {"bar_chart": 4}, "distinct_chart_types": 1,
            "column_coverage": {"used": 7, "total": 15, "ratio": 0.467}})
        _record("L2", "评审驱动 ui_design：读数渲染含复用/未用列/覆盖率",
                "销售额（5 张）" in _ms and "成本" in _ms and "7/15" in _ms,
                _ms.splitlines()[0][:50] if _ms else "")
        _record("L2", "评审驱动 ui_design：无读数时明说（不写'（无）'）",
                "无上一版读数" in _UI._format_metrics_for_ui({}))

        # 主图接线：真实调用 ui_design 节点，检查传给子图的 payload
        import v3.analysis_agents.graph.analysis_subagent as _AS
        _cap = {}

        class _FakeSub:
            def invoke(self, payload):
                _cap["payload"] = payload
                return {"layout_plan": {"page_title": "新", "layout_type": "tabs",
                                        "charts": [], "top_section": [],
                                        "main_sections": [], "sidebar_filters": [],
                                        "design_rationale": "d"}}

        _orig_factory = _AS.create_ui_design_subgraph
        _orig_writer = _AS.get_stream_writer
        try:
            _AS.create_ui_design_subgraph = lambda *a, **k: _FakeSub()
            _AS.get_stream_writer = lambda: (lambda e: None)
            _g = _AS.create_analysis_agent(base_url="http://x", api_key="k", model="m")
            _n = _g.nodes["ui_design"]
            _fn = getattr(_n, "bound", None) or getattr(_n, "runnable", None) or _n
            _fn = getattr(_fn, "func", None) or getattr(_fn, "_func", None) or _fn
            _BASE = {"insight_report": {}, "data_profile": {"columns": []}, "user_intent": "x"}
            _PREV = {"page_title": "旧版", "layout_type": "grid", "charts": [],
                     "top_section": [], "main_sections": [], "sidebar_filters": [],
                     "design_rationale": "d"}
            # 评审驱动：suggestion 与 reason 都要带上（评审可能只写 reason）
            _fn({**_BASE, "layout_plan": _PREV,
                 "chart_metrics": {"column_usage": {"销售额": 5}},
                 "supervisor_directive": {"target": "ui_design", "reason": "选型不匹配",
                                          "suggestion": "换成利润率维度"}})
            _p = _cap["payload"]
            _ok_drive = ("换成利润率维度" in _p["review_suggestion"]
                         and "选型不匹配" in _p["review_suggestion"]
                         and _p["chart_metrics"].get("column_usage", {}).get("销售额") == 5
                         and (_p["previous_plan"] or {}).get("page_title") == "旧版")
            _record("L2", "评审驱动 ui_design：主图把意见+读数+上一版都传进子图", _ok_drive)
            # 回归：首次进入 / 分派给别的 target 时都不注入（不改变原行为）
            _fn({**_BASE})
            _p2 = _cap["payload"]
            _fn({**_BASE, "layout_plan": _PREV, "chart_metrics": {"column_usage": {"a": 2}},
                 "supervisor_directive": {"target": "skill", "reason": "r", "suggestion": "s"}})
            _p3 = _cap["payload"]
            _record("L2", "评审驱动 ui_design：首次进入/target≠ui_design 时不注入",
                    _p2["review_suggestion"] == "" and _p2["previous_plan"] is None
                    and _p3["review_suggestion"] == "" and _p3["chart_metrics"] == {})
        finally:
            _AS.create_ui_design_subgraph = _orig_factory
            _AS.get_stream_writer = _orig_writer
    except Exception as e:
        _record("L2", "评审驱动 ui_design 接线", False, repr(e))

    # ReviewVerdictModel 的 str→list 兜底（2026-08-19 真机 681458b1 踩出来的）
    # deepseek-v4-flash 把 strengths/issues 返回成编号字符串 → pydantic 拒收 →
    # with_structured_output 抛异常 → 走降级分支 target=accept →
    # **评分/分派/skill 升级一次都没执行**，整条评审回路等于没跑。
    # 用真机日志里的原始 payload 当输入（不手写理想样例）。
    try:
        from v3.analysis_agents.agents.review_expert import ReviewVerdictModel as _RVM
        _m = _RVM(passed=False, score=7,
                  strengths="\n1. 图表生成完整，6/6 张全部成功\n2. 覆盖业务概览需求。\n",
                  issues="\n1. 销售额被 4 张图重复使用\n2. 列覆盖率偏低。\n",
                  target="ui_design", reason="r", suggestion="s")
        _record("L2", "评审模型 str→list 兜底（真机 payload 不再作废整轮）",
                _m.strengths == ["图表生成完整，6/6 张全部成功", "覆盖业务概览需求。"]
                and len(_m.issues) == 2,
                f"strengths={_m.strengths}")
        # 回归：正常 list 不受影响；边界值不炸
        _m2 = _RVM(passed=True, score=9, strengths=["A", "B"], issues=[],
                   target="accept", reason="r", suggestion="s")
        _m3 = _RVM(passed=True, score=8, strengths=None, issues=["A", None, "", "B", 3],
                   target="accept", reason="r", suggestion="s")
        _m4 = _RVM(passed=False, score=6, strengths="- A\n* B\n3、C", issues="X；Y;Z",
                   target="skill", reason="r", suggestion="s")
        _record("L2", "评审模型兜底不影响正常 list / 边界值不炸",
                _m2.strengths == ["A", "B"] and _m2.issues == []
                and _m3.strengths == [] and _m3.issues == ["A", "B", "3"]
                and _m4.strengths == ["A", "B", "C"] and _m4.issues == ["X", "Y", "Z"],
                f"符号编号={_m4.strengths}, 分号切={_m4.issues}")
    except Exception as e:
        _record("L2", "评审模型 str→list 兜底", False, repr(e))

    # 固定步骤：skill_select 查阅历史教训（_consult_lessons）
    try:
        from pathlib import Path
        from v3.analysis_agents.graph.analysis_gen_code_subagent import _record_unrealizable_lesson
        from v3.analysis_agents.agents.skill_select import _consult_lessons

        # 写一条 viz_correlation 教训
        _record_unrealizable_lesson(
            {"chart_id": "test_98", "chart_type": "scatter",
             "x_column": "身份证号", "y_column": "金额", "skill_hint": "viz_correlation"},
            "dtype=object 非数值",
        )

        events = []
        layout = {"charts": [
            {"chart_id": "c1", "skill_hint": "viz_correlation", "chart_type": "scatter"},
            {"chart_id": "c2", "skill_hint": "viz_category", "chart_type": "bar_chart"},
        ]}
        result = _consult_lessons(layout, writer=lambda e: events.append(e))

        # 应查到 viz_correlation 的教训，且发出 lessons_consulted 事件
        ok = ("viz_correlation" in result
              and any(e.get("type") == "lessons_consulted" for e in events))
        _record("L2", "skill_select 固定步骤查阅教训", ok,
                f"命中 skill={list(result.keys())}, 事件={len(events)}")

        # ★ 按行内容删，不按文件名（文件名现在是指纹）—— 见 _clean_lesson_lines
        _clean_lesson_lines(lambda r: r.get("x_column") == "身份证号")
    except Exception as e:
        _record("L2", "skill_select 固定步骤查阅教训", False, repr(e))

    # 外层评审分数门槛可配置（REVIEW_PASS_SCORE，默认 9）
    try:
        import os
        from v3.config import retry_config
        old = os.environ.get("REVIEW_PASS_SCORE")

        os.environ["REVIEW_PASS_SCORE"] = "9"
        default_ok = retry_config.review_pass_score == 9
        # 模拟门槛判定：8 分 < 9 → 不通过；9 分 → 通过
        gate = retry_config.review_pass_score
        below = (8 >= gate) is False
        atbar = (9 >= gate) is True

        os.environ["REVIEW_PASS_SCORE"] = "7"
        override_ok = retry_config.review_pass_score == 7

        os.environ["REVIEW_PASS_SCORE"] = "8.5"
        decimal_gate = retry_config.review_pass_score
        decimal_ok = (abs(decimal_gate - 8.5) < 1e-9
                      and (8.0 >= decimal_gate) is False
                      and (8.5 >= decimal_gate) is True)

        # 还原
        if old is None:
            os.environ.pop("REVIEW_PASS_SCORE", None)
        else:
            os.environ["REVIEW_PASS_SCORE"] = old

        ok = default_ok and below and atbar and override_ok and decimal_ok
        _record("L2", "外层评审分数门槛可配置", ok,
                f"默认9={default_ok}, 8分不过={below}, 9分过={atbar}, 覆盖7={override_ok}, 小数8.5={decimal_ok}")
    except Exception as e:
        _record("L2", "外层评审分数门槛可配置", False, repr(e))


def layer2_chart_insights():
    """读图得结论（chart_insights）—— 第 4 步。

    这一组断言的重点**不是"功能跑没跑"，而是"它不可能搞坏 app.py"**：
    结论是 LLM 产出的文字，注入的是可执行的 Python，两者之间那层转换
    （_insight_line 的 repr）是全部安全性的依据，必须钉死。
    """
    print("\n=== L2 读图结论注入（chart_insights）===")

    from v3.infra.local_dashboard import (_assemble_sections, _build_app_code,
                                          _insight_line, _lookup_insight)

    # 真实片段形状：末行是基准缩进的顶层语句（18/18 个真实产物都是这样）
    frag = ("# 选定列: 时间列=订单日期, 数值列=销售额\n"
            "st.subheader(\"销售趋势\")\n"
            "fig = px.line(df, x='订单日期', y='销售额')\n"
            "st.plotly_chart(fig, use_container_width=True)\n"
            "print(\"viz_trend: 已生成\")")
    code = {"viz_chart_01": frag, "viz_chart_02": frag}

    # ① state schema 必须声明 chart_insights（LangGraph 静默丢弃 schema 外 key）
    try:
        from v3.analysis_agents.state import SupervisorState
        ok = "chart_insights" in SupervisorState.__annotations__
        _record("L2", "SupervisorState 声明了 chart_insights", ok,
                "未声明则节点返回值被静默丢弃（本项目已踩四次）" if not ok else "")
    except Exception as e:
        _record("L2", "SupervisorState 声明了 chart_insights", False, repr(e))

    # ② 恶意文本（引号/换行/反斜杠/df['x']）注入后语法仍然正确
    try:
        evil = ("销售额3月见顶后回落，\"环比\"降12%\n"
                "注意：\\异常值 已裁剪 → 见 df['利润'] 与 df[\"销售额\"]")
        body = _assemble_sections(code, None, {"viz_chart_01": evil})
        ast.parse(body)
        # 文本要真的进去了，且是 st.caption 形态
        ok = "st.caption(" in body
        _record("L2", "恶意结论文本注入后 app.py 语法正确", ok,
                "repr 转义生效；LLM 只出文字、不出代码")
    except SyntaxError as e:
        _record("L2", "恶意结论文本注入后 app.py 语法正确", False, f"SyntaxError: {e}")
    except Exception as e:
        _record("L2", "恶意结论文本注入后 app.py 语法正确", False, repr(e))

    # ③ 注入位置正确：在该图 plotly_chart 之后、且在同一 with 块内（缩进 4）
    try:
        body = _assemble_sections(code, None, {"viz_chart_01": "结论A"})
        lines = body.splitlines()
        cap_idx = next(i for i, l in enumerate(lines) if "st.caption(" in l)
        chart_idx = max(i for i, l in enumerate(lines[:cap_idx]) if "plotly_chart" in l)
        indent_ok = lines[cap_idx].startswith("    ") and not lines[cap_idx].startswith("     ")
        ok = cap_idx > chart_idx and indent_ok
        _record("L2", "结论插在该图之后且缩进在 with 块内", ok,
                f"caption行={cap_idx}, 图行={chart_idx}, 缩进4={indent_ok}")
    except Exception as e:
        _record("L2", "结论插在该图之后且缩进在 with 块内", False, repr(e))

    # ④ 对不上号的 chart_id 一律丢弃（不猜不修，绝不挂到别的图下面）
    try:
        body = _assemble_sections(code, None, {"viz_chart_99": "幻觉图的结论"})
        ok = "幻觉图的结论" not in body and "st.caption(" not in body
        _record("L2", "未知 chart_id 的结论被丢弃", ok,
                "LLM 编出 viz_chart_99 也不会画到别的图下面")
    except Exception as e:
        _record("L2", "未知 chart_id 的结论被丢弃", False, repr(e))

    # ⑤ 幂等：结论存 state、组装时注入 → 重复组装不会叠加
    #    （若写回 streamlit_code[stage]，每次 deploy 都会多一句）
    try:
        ins = {"viz_chart_01": "结论A"}
        b1 = _assemble_sections(code, None, ins)
        b2 = _assemble_sections(code, None, ins)
        ok = b1 == b2 and b1.count("st.caption(") == 1
        _record("L2", "重复组装不叠加结论（幂等）", ok,
                f"caption 次数={b1.count('st.caption(')}")
    except Exception as e:
        _record("L2", "重复组装不叠加结论（幂等）", False, repr(e))

    # ⑥ 空结论/空白串不产出 caption（宁可没说明，也不要空气泡）
    try:
        body = _assemble_sections(code, None, {"viz_chart_01": "   ", "viz_chart_02": ""})
        ok = "st.caption(" not in body
        _record("L2", "空白结论不产出 caption", ok)
    except Exception as e:
        _record("L2", "空白结论不产出 caption", False, repr(e))

    # ⑦ chart_insights=None 时产物与改动前逐字节一致（零回归保证）
    try:
        ok = _assemble_sections(code, None, None) == _assemble_sections(code, None)
        _record("L2", "无结论时组装结果与改动前一致", ok)
    except Exception as e:
        _record("L2", "无结论时组装结果与改动前一致", False, repr(e))

    # ⑧ 安全网：注入若真把语法搞坏，整批丢弃并退回无结论版本（不能白屏）
    #    用 monkeypatch 让 _insight_line 故意产出坏代码，验证兜底真的会兜。
    try:
        import v3.infra.local_dashboard as _ld
        _orig = _ld._insight_line
        _ld._insight_line = lambda t: "st.caption('unclosed"   # 故意坏
        try:
            app = _build_app_code(code, "d:/x.xlsx", None, {"viz_chart_01": "x"})
            ast.parse(app)                       # 必须仍可解析
            ok = "unclosed" not in app           # 且坏结论已被丢弃
        finally:
            _ld._insight_line = _orig
        _record("L2", "注入坏语法时整批丢弃、app.py 仍可解析", ok,
                "呈现层增强不该有能力搞坏交付物本体")
    except Exception as e:
        _record("L2", "注入坏语法时整批丢弃、app.py 仍可解析", False, repr(e))

    # ⑧b 10-16：标题 emoji 组装时剥掉（真机 🥧 不在任何 skill 里，是模型自己加的）；
    #     只动标题行 —— 列名 / 数据值里的符号不能碰，箭头保留
    try:
        emo = {"dashboard_layout": 'st.title("📊 看板")\nst.sidebar.subheader("📈 关键指标")\nx = df["🔥热度"]',
               "viz_chart_01": 'st.subheader("🥧 渠道占比")\nst.subheader("🔗️季度→月份")\nprint("ok")'}
        body = _assemble_sections(emo, None)
        ok = ('st.title("看板")' in body and 'st.sidebar.subheader("关键指标")' in body
              and 'st.subheader("渠道占比")' in body and 'st.subheader("季度→月份")' in body
              and 'df["🔥热度"]' in body)
        _record("L2", "标题行 emoji 被剥、列名与箭头不动", ok, body if not ok else "")
        app = _build_app_code(emo, "d:/x.xlsx", None)
        ast.parse(app)
        _record("L2", "app.py 带侧边栏 KPI 防截断样式且可解析", "stMetricValue" in app)
    except Exception as e:
        _record("L2", "标题 emoji / KPI 样式", False, repr(e))

    # ⑨ 报告 prompt 必须有 chart_insights 占位符，且与调用处 format 参数对齐
    #    （少一个 key → KeyError；多一个 → 静默丢内容。两者都要挡）
    try:
        from v3.analysis_agents.prompts import REPORT_PROMPT_TEMPLATE
        import string
        fields = {f for _, f, _, _ in string.Formatter().parse(REPORT_PROMPT_TEMPLATE) if f}
        ok = fields == {"data_profile", "execution_history", "chart_insights", "dashboard_url"}
        _record("L2", "报告 prompt 占位符与调用处对齐", ok, f"占位符={sorted(fields)}")
    except Exception as e:
        _record("L2", "报告 prompt 占位符与调用处对齐", False, repr(e))

    # ⑩ 评审 prompt 同理（漏了会在真机 format 时抛 KeyError，整轮评审降级作废）
    try:
        from v3.analysis_agents.agents.review_expert import _USER_TEMPLATE
        import string
        fields = {f for _, f, _, _ in string.Formatter().parse(_USER_TEMPLATE) if f}
        ok = "chart_insights" in fields and "chart_evidence" in fields
        _record("L2", "评审 prompt 含 chart_insights 占位符", ok, f"占位符={sorted(fields)}")
    except Exception as e:
        _record("L2", "评审 prompt 含 chart_insights 占位符", False, repr(e))

    # ⑪ 拿不到结论时必须明说"未能读图"，不能是"（无）"/空串
    #    ★ 这是本项目已定的原则：证据缺失要如实标注，否则下游读成"确认没问题"，
    #      报告就会退回"从代码逻辑反推趋势"那个状态（正是本功能要治的病）。
    try:
        from v3.tools.chart_evidence import format_insights_for_prompt
        empty = format_insights_for_prompt({}, ["viz_chart_01"])
        partial = format_insights_for_prompt({"viz_chart_01": "结论A"},
                                             ["viz_chart_01", "viz_chart_02"])
        ok = ("未能读图" in empty and "（无）" not in empty
              and "结论A" in partial and "未能读出结论" in partial)
        _record("L2", "无结论渲染成'未能读图'、部分缺失逐图标注", ok,
                f"空={empty[:20]!r}")
    except Exception as e:
        _record("L2", "无结论渲染成'未能读图'、部分缺失逐图标注", False, repr(e))

    # ⑫ 节点在无视觉模型时交空 dict（不伪造占位文字）
    try:
        from v3.analysis_agents.agents.chart_insights import create_chart_insights_node
        node = create_chart_insights_node("", "", "")
        out = node({"chart_results": [{"chart_id": "viz_chart_01"}]})
        ok = out == {"chart_insights": {}}
        _record("L2", "无视觉模型时 chart_insights 交空不伪造", ok, f"out={out}")
    except Exception as e:
        _record("L2", "无视觉模型时 chart_insights 交空不伪造", False, repr(e))

    # ⑬ 有视觉模型但无截图 → 同样交空（不能凭报告文字编结论）
    #    对照真机 fbd5d23d：截图失败那轮，评审在没看图时给了 9 分。
    try:
        from v3.analysis_agents.agents.chart_insights import create_chart_insights_node
        node = create_chart_insights_node("http://x", "k", "m")
        out = node({"chart_results": [{"chart_id": "viz_chart_01"}], "screenshots": {}})
        ok = out == {"chart_insights": {}}
        _record("L2", "无截图时不编造结论", ok, f"out={out}")
    except Exception as e:
        _record("L2", "无截图时不编造结论", False, repr(e))

    # ⑭ _align_to_charts：保留合法、丢弃未知、去重、忽略空文本
    try:
        from v3.analysis_agents.agents.chart_insights import _align_to_charts

        class _I:
            def __init__(self, c, t):
                self.chart_id, self.conclusion = c, t

        got = _align_to_charts(
            [_I("viz_chart_01", "第一条"), _I("viz_chart_01", "重复条"),
             _I("viz_chart_99", "幻觉"), _I("viz_chart_02", "  ")],
            ["viz_chart_01", "viz_chart_02"])
        ok = got == {"viz_chart_01": "第一条"}
        _record("L2", "结论对齐：去重/丢未知/忽略空", ok, f"got={got}")
    except Exception as e:
        _record("L2", "结论对齐：去重/丢未知/忽略空", False, repr(e))

    # ⑮★ 键名双口径：同一张图在系统里有两个名字，必须都认。
    #    这是 2026-08-27 真机 ef1acb68 的 bug（结论产出 6/6，页面 caption=0）：
    #      · streamlit_code 的 key = viz_chart_01（存片段时加了 viz_ 前缀）
    #      · chart_results 的 chart_id = chart_01（不带前缀）
    #    节点的 valid_ids 取自 chart_results → 产出 {chart_01:...}，
    #    注入端拿 viz_chart_01 查表 → 六条全被当"未知 id"丢掉，且**全程无告警**。
    #    ★ 上一版这组断言测不出来，是因为夹具两边都用了 viz_chart_01（自洽夹具）——
    #      同一个教训（判据必须来自真实生效的对象）在夹具上又犯了一次。
    #      所以这里改用**真实两种口径交叉**：段名带前缀、结论 key 不带。
    try:
        real_ins = {"chart_01": "结论A", "chart_02": "结论B"}   # chart_results 口径
        body = _assemble_sections(code, None, real_ins)          # code 的 key 带 viz_ 前缀
        ast.parse(body)
        ok = body.count("st.caption(") == 2 and "结论A" in body
        _record("L2", "键名双口径：chart_01 结论能挂到 viz_chart_01 段", ok,
                f"caption={body.count('st.caption(')}（真机此处为 0）")
    except Exception as e:
        _record("L2", "键名双口径：chart_01 结论能挂到 viz_chart_01 段", False, repr(e))

    # ⑯ 反向口径（结论带 viz_ 前缀、段名不带）在 _lookup_insight 这一层验。
    #    ★ 不能拿 _assemble_sections 验：_ordered_stages 只收 viz_ 开头的段名
    #      （见其注释），裸 chart_01 的段**在系统里不可能存在**，整段会先被丢掉。
    #      第一版断言就是这么写的 → 假失败。又一次"判据要来自真实生效的对象"：
    #      这个方向是防上游改名的冗余，只在查表层有意义。
    try:
        ok = (_lookup_insight({"viz_chart_01": "结论X"}, "chart_01") == "结论X"
              and _lookup_insight({"chart_01": "结论Y"}, "viz_chart_01") == "结论Y"
              and _lookup_insight({"other": "z"}, "viz_chart_01") == "")
        _record("L2", "查表层双向兼容 viz_ 前缀且未知键返回空", ok)
    except Exception as e:
        _record("L2", "查表层双向兼容 viz_ 前缀且未知键返回空", False, repr(e))

    # ⑰ 报告/评审侧的渲染同样要双口径 —— 否则会把"有结论"渲染成"未能读出结论"，
    #    反过来让报告以为没读到图、不敢引用真实存在的结论。
    try:
        from v3.tools.chart_evidence import format_insights_for_prompt
        txt = format_insights_for_prompt({"chart_01": "结论A"}, ["viz_chart_01"])
        ok = "结论A" in txt and "未能读出结论" not in txt
        _record("L2", "报告侧渲染兼容两种 chart_id 口径", ok, txt[:40])
    except Exception as e:
        _record("L2", "报告侧渲染兼容两种 chart_id 口径", False, repr(e))

    # ⑱ 节点侧对齐也要认两种写法（prompt 给裸 id，但模型可能回带前缀的）
    try:
        from v3.analysis_agents.agents.chart_insights import _align_to_charts

        class _I:
            def __init__(self, c, t):
                self.chart_id, self.conclusion = c, t

        got = _align_to_charts([_I("viz_chart_01", "带前缀"), _I("chart_02", "裸")],
                               ["chart_01", "chart_02"])
        ok = got == {"chart_01": "带前缀", "chart_02": "裸"}
        _record("L2", "结论对齐兼容带/不带 viz_ 前缀", ok, f"got={got}")
    except Exception as e:
        _record("L2", "结论对齐兼容带/不带 viz_ 前缀", False, repr(e))

    # ⑲★ 静默失效防线：给了结论却一条都没挂上，必须留下 ERROR。
    #    真机那轮"产出 6/6"与"app.py 写入"紧挨着、中间一片安静，
    #    这个 bug 才能悄悄跑五轮 —— "全丢"和"本来没有"在日志里长得一样是根本原因。
    try:
        import io
        from loguru import logger as _lg
        buf = io.StringIO()
        sink = _lg.add(buf, level="WARNING", format="{level}|{message}")
        try:
            _assemble_sections(code, None, {"totally_wrong": "x"})
        finally:
            _lg.remove(sink)
        out = buf.getvalue()
        ok = "ERROR" in out and "一条都没挂上" in out
        _record("L2", "结论全部对不上时留下 ERROR（防静默失效）", ok, out[:60])
    except Exception as e:
        _record("L2", "结论全部对不上时留下 ERROR（防静默失效）", False, repr(e))

    # ⑳ 用**真机产物**做端到端回归：从 ef1acb68 的 app.py 反推片段，
    #    按真机当时的结论口径注入，断言 caption 数 == 图数。
    #    （这一条是"判据来自真实生效对象"的落实：夹具骗得过自己，真产物骗不过。）
    try:
        import glob
        import re as _re
        import textwrap as _tw
        hits = sorted(glob.glob("output/*/dashboard/app.py"), key=os.path.getmtime,
                      reverse=True)
        if not hits:
            _skip("L2", "真机产物注入回归", "output/ 下没有 app.py")
        else:
            src = open(hits[0], encoding="utf-8").read()
            ps = _re.split(r'# ----- (viz_\w+) -----', src)
            real_code = {}
            for i in range(1, len(ps), 2):
                # ★★ 2026-09-12 修：切段正则原本是 `^with _viz_cols|^_viz_cols`
                #   （行首锚定）。**tabs 布局下这两行是缩进 4 空格的**
                #   （`    with _viz_cols[0]:` 嵌在 `with _viz_tabs[0]:` 里），
                #   于是切不掉 → 下一张图的 `with` 行残留在本片段尾部 →
                #   dedent 后缩进不一致 → `ast.parse` 抛 IndentationError。
                #   症状具有误导性：报错落在这条断言的 except 上，显示成
                #   "caption 数 == 图数" 失败，让人以为是注入逻辑坏了，
                #   而实际上 caption 是 6/6 正确的（单独数过）。
                #   ⇒ 允许行首有空白（`^\s*`）。这是判据自己"凭想象写"的又一例：
                #     两栏布局的产物行首无缩进，写的时候只对着那种产物验过。
                #   ⚠ 还要切 `with _viz_tabs[N]:` —— 每个 tab 的**最后一张图**
                #     后面跟的是下一个 tab 的 with 行，不是 _viz_cols。
                #     只补 _viz_cols 的缩进会把报错从 `_viz_cols[1]` 挪到
                #     `_viz_tabs[1]`（改完第一版实测如此），治了一半。
                b = _re.split(r'^\s*with _viz_(?:cols|tabs)|^\s*_viz_(?:cols|tabs)',
                              ps[i+1], flags=_re.M)[0]
                frag = _tw.dedent(b).strip("\n")
                # ★ 剥掉已注入的 st.caption 行：真实的 streamlit_code 片段里**没有**
                #   caption（它是组装时才注入的），而这里是从**成品 app.py** 反推片段，
                #   自 2026-08-27 起最新产物已带 caption，不剥就会 6+6=12、假失败。
                #   剥掉才等价于流水线里真正被存起来的那个片段。
                frag = "\n".join(ln for ln in frag.splitlines()
                                 if "st.caption(" not in ln).strip("\n")
                real_code[ps[i]] = frag
            if not real_code:
                _skip("L2", "真机产物注入回归", "最新 app.py 无 viz 段")
            else:
                # 真机 chart_results 口径 = 段名去掉 viz_ 前缀
                ins = {s[4:]: f"{s} 的结论" for s in real_code}
                body = _assemble_sections(real_code, None, ins)
                ast.parse(body)
                ok = body.count("st.caption(") == len(real_code)
                _record("L2", "真机产物注入回归（caption 数 == 图数）", ok,
                        f"{body.count('st.caption(')}/{len(real_code)} @ "
                        f"{os.path.basename(os.path.dirname(os.path.dirname(hits[0])))[:8]}")
    except Exception as e:
        _record("L2", "真机产物注入回归（caption 数 == 图数）", False, repr(e))

    # ㉑ 结论落盘 chart_insights.json（为第 5 步提供可比较读数）
    try:
        import inspect
        from v3.analysis_agents.graph import analysis_subagent as _as
        src = inspect.getsource(_as)
        ok = "chart_insights.json" in src
        _record("L2", "结论落盘 output/<thread>/chart_insights.json", ok)
    except Exception as e:
        _record("L2", "结论落盘 output/<thread>/chart_insights.json", False, repr(e))

    # ㉒ multimodal_review 不设 max_tokens（2026-09-26：输出上限交给服务商默认值，
    #    自己封的数字会把推理模型的思考和正文一起截掉）
    try:
        import inspect
        from v3.analysis_agents.agents import multimodal_review as _mr
        src = inspect.getsource(_mr.create_multimodal_review_node)
        ok = "max_tokens=" not in src and "VISION_MAX_TOKENS" not in src
        _record("L2", "multimodal_review 不设 max_tokens", ok)
    except Exception as e:
        _record("L2", "multimodal_review 不设 max_tokens", False, repr(e))

    # ㉓★ missing=[] 时不做破坏性回退（2026-08-27 真机 75878d5f）：
    #    score 未达门槛但一张图都没缺时，旧逻辑会因 _calc_retry_stages 的兜底
    #    （failed_skills 为空 → 重做所有 viz 段）把 streamlit_code 的 viz 段整体清空，
    #    白烧一整轮六张图。这里直接调节点验证返回值里**没有**那几个破坏性字段。
    try:
        from v3.analysis_agents.agents.multimodal_review import _calc_retry_stages

        # 先钉住兜底本身的行为（它对"有缺图但对不上 skill"仍应全量重做）
        plan = ["viz_trend", "viz_category"]
        layout = {"charts": [{"chart_id": "chart_01", "chart_type": "line_chart",
                              "skill_hint": "viz_trend"}]}
        fs_unknown, _ = _calc_retry_stages(["chart_99"], layout, plan)
        fallback_ok = fs_unknown == plan          # 缺图但对不上 → 兜底全量（保留）

        # 关键：missing=[] 的场景不应走到 _calc_retry_stages
        import inspect
        from v3.analysis_agents.agents import multimodal_review as _mr
        node_src = inspect.getsource(_mr.create_multimodal_review_node)
        guard_ok = "if not missing:" in node_src
        # 且守卫必须出现在计算回退阶段之前
        order_ok = (node_src.index("if not missing:")
                    < node_src.index("_calc_retry_stages(missing"))
        ok = fallback_ok and guard_ok and order_ok
        _record("L2", "missing=[] 时不清空 viz 段（不做无目标回退）", ok,
                f"兜底保留={fallback_ok}, 守卫={guard_ok}, 顺序={order_ok}")
    except Exception as e:
        _record("L2", "missing=[] 时不清空 viz 段（不做无目标回退）", False, repr(e))

    # ㉓′★ passed 必须由三条硬标准**推导**，不取 LLM 自报、不看 overall_score
    #     （2026-09-01，修文档第八节待办：passed 与 score 是两套判据）。
    #     真机 75878d5f 出现过 `passed=False + missing=[] + score=5` 的自相矛盾结果 ——
    #     LLM 拿"美观度"给 overall_score 自由心证，再让 passed 跟着分数走。
    #     这一组断言的重点：**分数不再能改变结论**，且分歧被记录下来。
    try:
        from v3.analysis_agents.agents.multimodal_review import (ChartComparisonModel,
                                                 ComparisonResultModel,
                                                 derive_verdict)

        _layout = {"charts": [
            {"chart_id": "chart_01", "chart_type": "line_chart", "skill_hint": "viz_trend"},
            {"chart_id": "chart_02", "chart_type": "bar_chart", "skill_hint": "viz_category"},
        ]}

        def _cmp(cid, found=True, tm=True):
            return ChartComparisonModel(chart_id=cid, expected_type="x", found=found,
                                        type_match=tm, position_match=True, issues=[])

        def _res(**kw):
            base = dict(passed=True, overall_score=10, has_garbled_text=False,
                        chart_comparisons=[_cmp("chart_01"), _cmp("chart_02")],
                        missing_charts=[], extra_charts=[], fix_instructions="")
            base.update(kw)
            return ComparisonResultModel(**base)

        # (a) 真机原样：LLM 自报 passed=False + score=5，但逐图全 found/type_match
        #     → 推导必须判**通过**（这正是原先自相矛盾的那一轮）
        va = derive_verdict(_res(passed=False, overall_score=5), _layout)
        a_ok = va["passed"] is True and va["missing_charts"] == []

        # (b) 反向：LLM 自报 passed=True + score=10，但有一张图 found=False
        #     → 推导必须判**不通过**（不能被高分和自报放行）
        vb = derive_verdict(
            _res(passed=True, overall_score=10,
                 chart_comparisons=[_cmp("chart_01", found=False), _cmp("chart_02")]),
            _layout)
        b_ok = (vb["passed"] is False and vb["missing_charts"] == ["chart_01"]
                and vb["retry_targets"] == ["chart_01"])

        # (c) 分数完全不参与：同一组逐图字段，score 从 1 到 10 结论必须一致
        scores = {derive_verdict(_res(passed=True, overall_score=s), _layout)["passed"]
                  for s in (1, 3, 5, 8, 10)}
        c_ok = scores == {True}

        # (d) 类型不符也要重做（原先只看 missing_charts，type_match=False 会被漏掉）
        vd = derive_verdict(
            _res(chart_comparisons=[_cmp("chart_01", tm=False), _cmp("chart_02")]),
            _layout)
        d_ok = (vd["passed"] is False and vd["type_mismatch"] == ["chart_01"]
                and vd["retry_targets"] == ["chart_01"])

        # (e) 乱码是第三条硬标准，且**没有可定位的重做目标**
        ve = derive_verdict(_res(has_garbled_text=True), _layout)
        e_ok = (ve["passed"] is False and ve["retry_targets"] == []
                and any("乱码" in r for r in ve["verdict_reasons"]))

        # (f)★ 幻觉 chart_id 必须被丢掉。这是 _calc_retry_stages 兜底的入口毒药：
        #     "LLM 编了个 chart_99" 和 "真缺一张图但对不上 skill_hint" 在兜底里
        #     长得一样，都会触发**重做全部 viz 段**。
        vf = derive_verdict(_res(missing_charts=["chart_99", "chart_01"]), _layout)
        f_ok = vf["missing_charts"] == ["chart_01"] and "chart_99" not in vf["retry_targets"]

        # (g)★ 漏报 ≠ 缺图（同 review_evidence_gap：证据不足≠有问题）。
        #     LLM 只对 chart_01 给了结论，chart_02 没提 → chart_02 不能算缺失。
        vg = derive_verdict(_res(chart_comparisons=[_cmp("chart_01")]), _layout)
        g_ok = (vg["passed"] is True and vg["missing_charts"] == []
                and vg["evidence_incomplete"] is True)

        # (h) 缺口不掩盖已明确报出的问题：chart_01 明确 found=False、chart_02 漏报
        vh = derive_verdict(_res(chart_comparisons=[_cmp("chart_01", found=False)]), _layout)
        h_ok = (vh["passed"] is False and vh["retry_targets"] == ["chart_01"]
                and vh["evidence_incomplete"] is True)

        ok = all([a_ok, b_ok, c_ok, d_ok, e_ok, f_ok, g_ok, h_ok])
        _record("L2", "multimodal_review: passed 由硬标准推导、score 不参与判定", ok,
                f"a={a_ok} b={b_ok} score无关={c_ok} 类型={d_ok} "
                f"乱码={e_ok} 幻觉id={f_ok} 漏报={g_ok} 缺口不掩盖={h_ok}")
    except Exception as e:
        _record("L2", "multimodal_review: passed 由硬标准推导、score 不参与判定",
                False, repr(e))

    # ㉓⁗ ★★ 期望清单剔掉"合理不画"的图（真机 88c41b06，2026-09-14）。
    #     chart_03 的 y_column 是 object 类型 → 逃生口判 unrealizable → 截图里
    #     本来就没有它，而本节点仍拿全部 6 张去核对 →
    #     "截图中缺失图表: ['chart_03']" → passed=False → 白烧一轮重做。
    #     ⇒ 系统正确地拒绝画一张画不了的图，却因此被自己的评审扣分。
    #     ★ 判据与 chart_insights 一致（success 且非 unrealizable）；
    #       那边早就跳过这类图了，本节点漏了 —— 同 skill_upgrade 排除
    #       unrealizable 是同一类问题的第三处（铁律 16：同一坏模式不止一处）。
    try:
        import inspect
        import v3.analysis_agents.agents.multimodal_review as _MR
        _src = inspect.getsource(_MR.create_multimodal_review_node)
        # 判据三要素：读 chart_results、按 success+非 unrealizable 收窄、留日志
        uses_results = 'state.get("chart_results")' in _src
        same_criterion = ('c.get("success")' in _src
                          and 'not c.get("unrealizable")' in _src)
        # ⚠ 空 chart_results 不能收窄（那意味着"还没开始画"，收窄会清空期望清单
        #   → 无图可核 → 评审形同虚设）
        guards_empty = "if _chart_results:" in _src
        logs_it = "期望清单剔掉未画出的图" in _src
        ok = uses_results and same_criterion and guards_empty and logs_it
        _record("L2", "★★multimodal 期望清单剔掉 unrealizable 图（不为合理不画扣分）",
                ok, f"读chart_results={uses_results} 判据一致={same_criterion} "
                    f"空列表守卫={guards_empty} 留痕={logs_it}")
    except Exception as e:
        _record("L2", "★★multimodal 期望清单剔掉 unrealizable 图（不为合理不画扣分）",
                False, repr(e))

    # ㉓⁗b ★ 行为验证：unrealizable 的那张不在期望清单里，且**其余图仍被核对**
    #      （收窄过头 = 无图可核，评审形同虚设，比不收窄更糟）。
    try:
        from v3.analysis_agents.agents.multimodal_review import derive_verdict
        _full = {"charts": [
            {"chart_id": "chart_01", "chart_type": "line_chart", "skill_hint": "viz_trend"},
            {"chart_id": "chart_03", "chart_type": "scatter", "skill_hint": "viz_correlation"},
        ]}
        _results = [{"chart_id": "chart_01", "success": True},
                    {"chart_id": "chart_03", "success": False, "unrealizable": True}]
        _drawn = {c["chart_id"] for c in _results
                  if c.get("success") and not c.get("unrealizable")}
        _narrowed = {**_full, "charts": [c for c in _full["charts"]
                                        if c["chart_id"] in _drawn]}
        # LLM 只报了 chart_01 找到了（chart_03 它压根看不到，也不该问它）
        _r = ComparisonResultModel(
            passed=True, overall_score=9, has_garbled_text=False,
            chart_comparisons=[_cmp("chart_01")],
            missing_charts=[], extra_charts=[], fix_instructions="")
        _v_narrow = derive_verdict(_r, _narrowed)
        _v_full = derive_verdict(_r, _full)
        # 收窄后：只核 chart_01 → 通过；不收窄：chart_03 漏报…
        ok = (_v_narrow["passed"] is True
              and [c["chart_id"] for c in _narrowed["charts"]] == ["chart_01"]
              and "chart_03" not in _v_narrow["missing_charts"])
        _record("L2", "★★收窄后仍核对已画出的图（不是把期望清单清空了）", ok,
                f"收窄后期望={[c['chart_id'] for c in _narrowed['charts']]} "
                f"passed={_v_narrow['passed']} missing={_v_narrow['missing_charts']}")
    except Exception as e:
        _record("L2", "★★收窄后仍核对已画出的图（不是把期望清单清空了）",
                False, repr(e))

    # ㉓‴ design_review 事件仍在 /route 白名单里，且新增 reasons 字段能透传。
    #     不在白名单会被 _chunk_to_sse **静默降级成 progress**，前端收不到原名 ——
    #     这次给事件加了字段（reasons），顺手把这条契约钉住。
    try:
        from v3.main import _ROUTE_SSE_EVENTS, _chunk_to_sse
        in_wl = "design_review" in _ROUTE_SSE_EVENTS
        ev, data = _chunk_to_sse({"type": "custom", "data": {
            "type": "design_review", "passed": False,
            "missing_charts": ["chart_01"], "score": 5,
            "reasons": ["截图中缺失图表: ['chart_01']"]}})
        ok = in_wl and ev == "design_review" and data.get("reasons")
        _record("L2", "design_review 事件在 SSE 白名单且 reasons 字段透传", ok,
                f"白名单={in_wl}, event={ev}")
    except Exception as e:
        _record("L2", "design_review 事件在 SSE 白名单且 reasons 字段透传", False, repr(e))

    # ㉓″ 节点里必须真的用推导值，而不是留着 result.passed
    try:
        import inspect
        from v3.analysis_agents.agents import multimodal_review as _mr
        node_src = inspect.getsource(_mr.create_multimodal_review_node)
        # 取 ComparisonResult(...) 构造那一段，确认 passed 来自推导
        seg = node_src[node_src.index("comparison = ComparisonResult("):]
        seg = seg[:seg.index("except Exception")]
        uses_derived = 'passed=v["passed"]' in seg
        keeps_llm = "llm_passed=result.passed" in seg      # 自报值只留档
        # ★ 必须带词边界：`llm_passed=result.passed`（故意留档的那行）里
        #   **含有** `passed=result.passed` 这个子串，裸子串匹配会把留档行
        #   误判成裸取自报值。第一版就这么写、被自己这条断言打回 ——
        #   又一次"拿子串当判据"（同 ⑪ 用单关键词匹配散文那次）。
        no_raw = re.search(r"(?<![\w.])passed=result\.passed", seg) is None
        logs_gap = 'v["passed"] != result.passed' in node_src   # 分歧要有日志
        ok = uses_derived and keeps_llm and no_raw and logs_gap
        _record("L2", "multimodal_review 节点采用推导结论（非 LLM 自报 passed）", ok,
                f"用推导={uses_derived} 留档={keeps_llm} 无裸取={no_raw} 记分歧={logs_gap}")
    except Exception as e:
        _record("L2", "multimodal_review 节点采用推导结论（非 LLM 自报 passed）",
                False, repr(e))

    # ㉔ 节点必须在 deploy_dashboard 之前（否则结论赶不上这一版 app.py）
    try:
        from v3.analysis_agents.graph.analysis_subagent import create_analysis_agent
        g = create_analysis_agent("http://x", "k", "m").get_graph()
        edges = {(e.source, e.target) for e in g.edges}
        ok = ("analysis", "chart_insights") in edges and \
             ("chart_insights", "deploy_dashboard") in edges
        _record("L2", "chart_insights 挂在 analysis→deploy_dashboard 之间", ok)
    except Exception as e:
        _record("L2", "chart_insights 挂在 analysis→deploy_dashboard 之间", False, repr(e))


def layer2_viz_column_guard():
    """标识符列的可视化适用性（tools/viz_column_guard.py）—— 第 5 步止血①。

    ★ 这一组的重点是**不误杀**，不是"能拦住"。
      能拦住很容易（一律排除标识符列就行），可那样会把低基数的 `产品代码`
      这类合法分类轴也堵死；而 min_charts=4 是硬门槛，冤枉一个维度就少一张图、
      逼一轮重排版。所以主判据是"真机产物里 17 张真实生成过的图必须全放行"，
      拿真实 xlsx 算 profile、拿真实 app.py 的 `# 选定列:` 契约反推图型 ——
      这正是校验器那三个 bug 教的：**判据必须来自真实生效的对象**
      （那三个 bug 全是"凭想象加规则"，加完 8 个基座自己都过不了）。
    """
    print("\n=== L2 标识符列可视化适用性（viz_column_guard）===")

    # ① 与 script 侧同源，不另写一套识别判据
    try:
        import inspect
        from v3.tools import viz_column_guard as g
        src = inspect.getsource(g)
        ok = "from ..script_agents.id_columns import looks_like_id_column" in src
        _record("L2", "识别器复用 script 侧 id_columns（不另写判据）", ok)
    except Exception as e:
        _record("L2", "识别器复用 script 侧 id_columns（不另写判据）", False, repr(e))

    # ② 分角色判定：同一列在不同位置结论不同（这是本模块存在的理由）
    try:
        from v3.tools.viz_column_guard import axis_problem
        low = {"name": "产品代码", "dtype": "object", "unique_count": 8,
               "sample_values": ["A01", "B02"]}
        high = {"name": "订单编号", "dtype": "object", "unique_count": 1000,
                "sample_values": ["0012345"]}
        ok = (bool(axis_problem(low, "raw_value"))          # 低基数也不能当原始值轴
              and not axis_problem(low, "category")        # 低基数当分类轴合法
              and bool(axis_problem(high, "category")))    # 高基数当分类轴不行
        _record("L2", "分角色判定（低基数标识符可当分类轴）", ok)
    except Exception as e:
        _record("L2", "分角色判定（低基数标识符可当分类轴）", False, repr(e))

    # ③ ★ 真机回归：真实产物里的 17 张图一张都不能被误杀
    #    列组合取自 output/*/dashboard/app.py 的 `# 选定列:` 契约行（真实生成过的图），
    #    profile 由真实 xlsx 现算（不是夹具）—— 自洽夹具测不出真实口径差异，
    #    这条教训在第 4 步的 chart_id 双命名上已经栽过一次。
    try:
        import glob
        import os
        import re

        from v3.infra.data_profiler import profile_excel
        from v3.tools.viz_column_guard import chart_axis_problem

        real_charts = {
            "75878d5f": [("line_chart", "注册日期", "用户编号"),
                         ("bar_chart", "地区", "客单价"),
                         ("boxplot", "销售渠道", "客单价"),
                         ("scatter", "月均访问次数", "客单价"),
                         ("grouped_bar", "主力品类", "客单价"),
                         ("treemap", "地区", "客单价")],
            "ef1acb68": [("line_chart", "注册日期", "年消费金额"),
                         ("bar_chart", "地区", "年消费金额"),
                         ("boxplot", "会员等级", "满意度评分"),
                         ("grouped_bar", "销售渠道", "年消费金额"),
                         ("treemap", "主力品类", "年消费金额")],
            "fbd5d23d": [("line_chart", "订单日期", "销售额"),
                         ("boxplot", "产品类别", "利润"),
                         ("scatter", "销售额", "利润"),
                         ("treemap", "地区", "销售额"),
                         ("grouped_bar", "地区", "销售额"),
                         ("sankey", "销售渠道", "销售额")],
        }
        xlsx = {os.path.basename(os.path.dirname(os.path.dirname(p)))[:8]: p
                for p in glob.glob("output/*/dashboard/*.xlsx")}

        # ★★ 2026-08-31：上面那份手抄的 real_charts 只列了三个**旧** thread，
        #   它们的 output/ 早被清掉 → 整条断言静默 SKIP，
        #   "零误杀"这个最重要的回归**悄悄停跑了**（不是 FAIL，是根本没跑）。
        #   同 ui_design 那次"两条互斥日志都不出现"：停跑比失败更难发现。
        #   ⇒ 改成从**现存**产物的 app.py 现场反推图型与列，产物换了也照跑。
        #   手抄清单保留：它记着 count 聚合等历史纠正案例，仍然有对照价值。
        for _p in glob.glob("output/*/dashboard/app.py"):
            _tid = os.path.basename(os.path.dirname(os.path.dirname(_p)))[:8]
            if _tid in real_charts or _tid not in xlsx:
                continue
            try:
                from v3.tools.chart_evidence import parse_chart_comment
                _src = open(_p, encoding="utf-8").read()
                _prof_live = profile_excel(xlsx[_tid])
                _cols_live = {c["name"] for c in _prof_live.get("columns", [])}
                _found = []
                # ★ 逐条契约行解析，不做"按段切开"：第一版用
                #   `re.split(r"\n(?=#\s*={3,}|#\s*选定)")` 切段，实测只切出 1 段
                #   （真实 app.py 的段落分隔与那个模式不符）→ 7 条契约行只反推出
                #   1 张图，断言看着 PASS 其实几乎没覆盖。
                #   契约行本身就是每张图的锚，直接逐行喂给生产解析器最稳。
                for _line in re.findall(r"#\s*选定(?:列|方案)\s*[:：][^\n]*", _src):
                    _parsed = parse_chart_comment(_line, _prof_live)
                    _used = [c for c in (_parsed.get("columns") or [])
                             if c in _cols_live]
                    if len(_used) >= 2:
                        # chart_type 从契约行推不出来时按 bar_chart 保守处理：
                        # 它不是"原始值轴"图型，误杀风险最低（宁可漏判不误判）。
                        _found.append((_parsed.get("chart_type") or "bar_chart",
                                       _used[0], _used[1]))
                if _found:
                    real_charts[_tid] = _found
            except Exception:  # noqa: BLE001
                continue

        available = [t for t in real_charts if t in xlsx]
        if not available:
            _skip("L2", "真机回归：真实图零误杀", "output/ 下无真机产物")
        else:
            killed = []
            total = 0
            for tid in available:
                prof = profile_excel(xlsx[tid])
                for ct, x, y in real_charts[tid]:
                    total += 1
                    r = chart_axis_problem(
                        {"chart_type": ct, "x_column": x, "y_column": y}, prof)
                    if r:
                        killed.append(f"{tid}/{ct}:{x},{y}")
            _record("L2", "真机回归：真实图零误杀", not killed,
                    f"{total} 张真实图，误杀 {len(killed)}"
                    + (f" → {killed[:3]}" if killed else ""))
    except Exception as e:
        _record("L2", "真机回归：真实图零误杀", False, repr(e))

    # ④ ★ count 聚合不能被误杀（第一版判据就是在这里被真机产物纠正的）
    #    真机 75878d5f 第一张图：`数值列=用户编号(按注册日期计数)` —— 标识符在 y 轴，
    #    但聚合是 count，完全合法。ChartSpec 没有聚合方式字段，规划层分不出
    #    sum 和 count，所以柱/折线的 y 轴一律放行。
    try:
        from v3.tools.viz_column_guard import chart_axis_problem
        prof = {"columns": [
            {"name": "用户编号", "dtype": "object", "unique_count": 30,
             "sample_values": ["0012345"]},
            {"name": "注册日期", "dtype": "datetime64[ns]", "unique_count": 30,
             "sample_values": ["2025-01-01"]},
        ]}
        ok = not chart_axis_problem(
            {"chart_type": "line_chart", "x_column": "注册日期",
             "y_column": "用户编号"}, prof)
        _record("L2", "count 聚合不误杀（标识符在柱/折线 y 轴放行）", ok)
    except Exception as e:
        _record("L2", "count 聚合不误杀（标识符在柱/折线 y 轴放行）", False, repr(e))

    # ⑤ 负向：纯数字标识符（dtype=int64）必须被拦 —— 既有 dtype 检查拦不住这半
    try:
        from v3.tools.viz_column_guard import chart_axis_problem
        prof = {"columns": [
            {"name": "CustNo", "dtype": "int64", "unique_count": 500,
             "sample_values": ["110101199003078888"]},
            {"name": "销售额", "dtype": "float64", "unique_count": 400,
             "sample_values": ["1234.5"]},
        ]}
        scatter_bad = chart_axis_problem(
            {"chart_type": "scatter", "x_column": "CustNo",
             "y_column": "销售额"}, prof)
        bar_bad = chart_axis_problem(
            {"chart_type": "bar_chart", "x_column": "CustNo",
             "y_column": "销售额"}, prof)
        ok = bool(scatter_bad) and bool(bar_bad)
        _record("L2", "纯数字标识符（int64）被拦（dtype 检查拦不住）", ok,
                f"scatter={bool(scatter_bad)}, bar高基数={bool(bar_bad)}")
    except Exception as e:
        _record("L2", "纯数字标识符（int64）被拦（dtype 检查拦不住）", False, repr(e))

    # ⑥ 列不存在时不抢既有检查的活（避免一个问题报两条不同的错）
    try:
        from v3.tools.viz_column_guard import chart_axis_problem
        prof = {"columns": [{"name": "销售额", "dtype": "float64",
                             "unique_count": 400, "sample_values": ["1.5"]}]}
        ok = not chart_axis_problem(
            {"chart_type": "bar_chart", "x_column": "不存在列",
             "y_column": "销售额"}, prof)
        _record("L2", "列不存在时交给既有存在性检查", ok)
    except Exception as e:
        _record("L2", "列不存在时交给既有存在性检查", False, repr(e))

    # ⑦ 两个执行点同源：逃生口与规划层校验都调 chart_axis_problem
    #    （不同源就会出现"这边放行那边拦"，LLM 无论怎么选都错 —— 校验器旧 bug 的形态）
    try:
        import inspect
        from v3.analysis_agents.agents import ui_design_agent
        from v3.analysis_agents.graph import analysis_gen_code_subagent as gcs
        ok = ("chart_axis_problem" in inspect.getsource(gcs._chart_unrealizable_reason)
              and "_chart_axis_problem" in inspect.getsource(
                  ui_design_agent._validate_layout_plan))
        _record("L2", "逃生口与规划层校验同源（都调 chart_axis_problem）", ok)
    except Exception as e:
        _record("L2", "逃生口与规划层校验同源（都调 chart_axis_problem）", False, repr(e))

    # ⑧ prompt 标注与判据同源：不能出现判据放行、prompt 却写成禁令的措辞
    #    （"prompt 与判据必须同源"—— 8.23开发流程.txt 第六节风险提示第二条）
    try:
        from v3.tools.viz_column_guard import format_identifier_hint
        prof = {"columns": [
            {"name": "订单编号", "dtype": "object", "unique_count": 500,
             "sample_values": ["0012345"]}]}
        hint = format_identifier_hint(prof)
        # 判据允许"y 轴 count"，所以 prompt 不能笼统写"不要放在 y_column"
        ok = ("订单编号" in hint and "计数" in hint
              and "不要**放在 y_column" not in hint)
        _record("L2", "prompt 标注与判据同源（y轴 count 不写成禁令）", ok)
    except Exception as e:
        _record("L2", "prompt 标注与判据同源（y轴 count 不写成禁令）", False, repr(e))

    # ⑨ 无标识符列的数据集不加噪声（干净数据不该出现空标注段）
    try:
        from v3.tools.viz_column_guard import format_identifier_hint
        prof = {"columns": [
            {"name": "销售额", "dtype": "float64", "unique_count": 400,
             "sample_values": ["1234.5"]},
            {"name": "地区", "dtype": "object", "unique_count": 5,
             "sample_values": ["华东"]}]}
        _record("L2", "无标识符列时不加 prompt 噪声",
                format_identifier_hint(prof) == "")
    except Exception as e:
        _record("L2", "无标识符列时不加 prompt 噪声", False, repr(e))

    # ⑩ 三条 user prompt 都覆盖：标注接在 columns_summary 里而非某一条 prompt
    #    （漏掉评审驱动那条是"重排版反而变差"的老来源）
    try:
        from v3.analysis_agents.agents.ui_design_agent import _format_columns_summary
        prof = {"columns": [
            {"name": "订单编号", "dtype": "object", "null_rate": 0.0,
             "unique_count": 500, "sample_values": ["0012345"]}]}
        ok = "标识符" in _format_columns_summary(prof)
        _record("L2", "标注进 columns_summary（三条 prompt 全覆盖）", ok)
    except Exception as e:
        _record("L2", "标注进 columns_summary（三条 prompt 全覆盖）", False, repr(e))

    # ⑪ 8 个 viz 基座都要有标识符列的用法说明（原先只有 viz_correlation 一份散文）
    #    钉住覆盖率：下次新增基座漏写这节会立刻失败，而不是等真机画出怪图。
    #    ⚠ 第一版只匹配"标识符"一个词，把 viz_correlation 判成缺失 —— 它早就写了
    #      这件事，只是措辞是"身份证号…不是数值列"。**用单个关键词当判据就是
    #      "凭想象定规则"**（校验器那三个 bug 的同一形态，这次栽在自己的断言上）。
    #      改成匹配一组同义措辞；同时统一了 8 个基座的术语（都用"标识符"），
    #      因为规划层 prompt 的标注也叫"标识符列"，两处不同名 LLM 看到的是两个概念。
    try:
        import glob
        import os
        _SYNONYMS = ("标识符", "身份证", "编号", "证号")
        files = glob.glob("v3/skills/viz_*.md")
        missing = [os.path.basename(f) for f in files
                   if not any(w in open(f, encoding="utf-8").read()
                              for w in _SYNONYMS)]
        _record("L2", "全部 viz 基座都写了标识符列用法", not missing,
                f"{len(files) - len(missing)}/{len(files)}"
                + (f"，缺: {missing}" if missing else ""))
    except Exception as e:
        _record("L2", "全部 viz 基座都写了标识符列用法", False, repr(e))

    # ⑫ ★ 分层标签（kind / depth_role）元测试 —— 9.23 文档第二、七节
    #    这三条钉的是「声明了字段就必须真的通电」：项目里 active / layout_type=tabs /
    #    ACTIVATION 都是写了没人读的先例，标签不能再走一遍那条路。
    try:
        import v3.agents.viz_bases as VB
        bases = VB.load_viz_bases()
        # ① 每个基座的 kind / depth_role 都在枚举内，且 overlay 不带 depth_role
        bad_tag = [f"{b.name}(kind={b.kind},role={b.depth_role})" for b in bases
                   if b.kind not in VB.VIZ_KINDS
                   or (b.depth_role and b.depth_role not in VB.DEPTH_ROLES)
                   or (b.kind == "overlay" and b.depth_role)]
        _record("L2", "基座 kind/depth_role 均合法且 overlay 不带 depth_role",
                not bad_tag, f"违规: {bad_tag}" if bad_tag else f"{len(bases)} 个基座")
    except Exception as e:
        _record("L2", "基座 kind/depth_role 均合法且 overlay 不带 depth_role",
                False, repr(e))

    try:
        # ② richer 图型必须**真的有 skill 文件**在磁盘上。
        #    资格函数只许从这里取图型；放进一个没有 md 的图型，会让 ui_design
        #    选中后 skill_select 映射为 None，在一次真实分析里绕去现场生成 skill。
        import v3.agents.viz_bases as VB
        from pathlib import Path
        richer = VB.richer_chart_types()
        by_name = {b.name: b for b in VB.load_viz_bases()}
        broken = [f"{ct}->{nm}" for ct, nm in richer.items()
                  if nm not in by_name
                  or not (Path("v3/skills") / by_name[nm].file).is_file()]
        _record("L2", "richer 图型都有真实 skill 文件（不许放空头图型）",
                not broken and len(richer) > 0,
                f"坏项: {broken}" if broken else f"richer={sorted(richer)}")
    except Exception as e:
        _record("L2", "richer 图型都有真实 skill 文件（不许放空头图型）",
                False, repr(e))

    try:
        # ③ is_richer 只有一处判据：三个消费方（资格函数 / ui 配额 / 外评审禁令）
        #    必须都调它，不许各写一遍 `kind == "overlay" or depth_role`。
        import v3.agents.viz_bases as VB
        from pathlib import Path
        src = Path("v3/agents/viz_bases.py").read_text(encoding="utf-8")
        combo = [b for b in VB.load_viz_bases() if b.name == "viz_combo"]
        radar = [b for b in VB.load_viz_bases() if b.name == "viz_radar"]
        plain = [b for b in VB.load_viz_bases() if b.name == "viz_category"]
        ok = ("def is_richer" in src
              and bool(combo) and combo[0].is_richer          # overlay → True
              and bool(radar) and radar[0].is_richer          # 加深单一 → True
              and bool(plain) and not plain[0].is_richer)     # 普通单一 → False
        _record("L2", "is_richer 单一判据：overlay 与加深单一为真、普通单一为假", ok)
    except Exception as e:
        _record("L2", "is_richer 单一判据：overlay 与加深单一为真、普通单一为假",
                False, repr(e))

    # ⑫b 资格纯函数 + 外评审禁令。9.23 第三节/第六节，2026-09-25 收口：
    #     帕累托不单列；不看量级差；禁令是改写 target，不是写进 prompt 就算数。
    try:
        from v3.analysis_agents.agents.viz_eligibility import (
            apply_depth_ban, assess_richer, column_roles, quota,
        )

        def _col(name, dtype, nuniq, **extra):
            d = {"name": name, "dtype": dtype, "unique_count": nuniq}
            d.update(extra)
            return d

        def _prof(cols):
            return {"columns": cols}

        bare = _prof([
            _col("备注", "object", 40),
            _col("只一个数", "float64", 10),
        ])
        a0 = assess_richer(bare)
        ok_empty = a0["eligible"] == [] and all(s["reason"] for s in a0["skipped"])

        # 时间列 + 两个数值：柱线够格。雷达要 3 个数值，这里不够。
        timed = _prof([
            _col("交易时间", "datetime64[ns]", 30),
            _col("交易金额", "float64", 30),
            _col("交易余额", "float64", 30),
            _col("调单银行", "object", 80),
        ])
        a1 = assess_richer(timed)
        ok_combo = (
            "bar_line_combo" in a1["eligible"]
            and "bar_dot" not in a1["eligible"]
            and "radar_chart" not in a1["eligible"]
            and "bullet_chart" not in a1["eligible"]
        )

        # 低基数分类 + 两个数值，没有时间：柱线和子弹都够，横轴用分类。
        cat2 = _prof([
            _col("销售区域", "object", 5),
            _col("销售额", "float64", 40),
            _col("销售目标", "float64", 3),
        ])
        a2 = assess_richer(cat2)
        ok_axis = (
            "bar_line_combo" in a2["eligible"]
            and "bar_dot" in a2["eligible"]
            and "bullet_chart" in a2["eligible"]
        )

        # 三个数值：雷达够格。量级差不参与（一个很小、两个很大，仍然够格）。
        radar_ok = _prof([
            _col("销售额", "float64", 40),
            _col("成本", "float64", 40),
            _col("毛利率", "float64", 40),
            _col("销售区域", "object", 5),
        ])
        a3 = assess_richer(radar_ok)
        ok_radar = "radar_chart" in a3["eligible"] and "waterfall" in a3["eligible"]

        # 分类取值太多：瀑布/子弹/柱线的分类横轴都不够；雷达仍够。
        wide = _prof([
            _col("客户", "object", 40),
            _col("销售额", "float64", 40),
            _col("成本", "float64", 40),
            _col("毛利率", "float64", 40),
        ])
        a4 = assess_richer(wide)
        ok_wide = (
            "radar_chart" in a4["eligible"]
            and "waterfall" not in a4["eligible"]
            and "bar_line_combo" not in a4["eligible"]
        )

        # 列名像时间、但是数值：不当时间列（毫秒戳 / 编号）。
        roles = column_roles(_prof([
            _col("交易时间", "int64", 50),
            _col("下单日期", "object", 20),
        ]))
        ok_time = roles["time"] == ["下单日期"] and "交易时间" not in roles["time"]

        # 帕累托没有自己的 chart_type。
        ok_no_pareto = all("pareto" not in ct for ct in a3["eligible"])

        req, cap = quota(4, richer_min=1, richer_max=2)
        req0, cap0 = quota(0, richer_min=1, richer_max=2)
        req_hi, cap_hi = quota(1, richer_min=3, richer_max=2)  # MAX<MIN 时 cap 跟着 required
        ok_quota = (
            (req, cap) == (1, 2)
            and (req0, cap0) == (0, 0)
            and (req_hi, cap_hi) == (1, 1)
        )

        # 资格为空：深度抱怨改成 accept。列复用的抱怨照样打回。
        t1, r1 = apply_depth_ban(
            target="ui_design", reason="图型过于单一，深度不够",
            suggestion="", issues=[], richer_required=0, n_used=0,
        )
        t2, _r2 = apply_depth_ban(
            target="ui_design", reason="销售额被 5 张图复用",
            suggestion="换成还没用的列", issues=[], richer_required=0, n_used=0,
        )
        # 配额已满：不得再要求叠一种。
        t3, _r3 = apply_depth_ban(
            target="ui_design", reason="全是单一图，请再加一张复合图",
            suggestion="", issues=[], richer_required=1, n_used=1,
        )
        # 够格但一张 richer 都没用：允许打回。
        t4, r4 = apply_depth_ban(
            target="ui_design", reason="深度不够，全是柱状图",
            suggestion="", issues=[], richer_required=1, n_used=0,
        )
        # 打的不是 ui：不动。
        t5, r5 = apply_depth_ban(
            target="skill", reason="深度不够",
            suggestion="", issues=[], richer_required=0, n_used=0,
        )
        ok_ban = (
            t1 == "accept" and "结构条" in r1
            and t2 == "ui_design"
            and t3 == "accept"
            and t4 == "ui_design" and r4 == "深度不够，全是柱状图"
            and t5 == "skill" and r5 == "深度不够"
        )

        ok = all([ok_empty, ok_combo, ok_axis, ok_radar, ok_wide,
                  ok_time, ok_no_pareto, ok_quota, ok_ban])
        _record(
            "L2",
            "资格函数：柱线/柱点/子弹/雷达/瀑布按列形状，帕累托不单列，禁令改写 target",
            ok,
            f"empty={ok_empty} combo={ok_combo} axis={ok_axis} radar={ok_radar} "
            f"wide={ok_wide} time={ok_time} pareto={ok_no_pareto} "
            f"quota={ok_quota} ban={ok_ban}",
        )
    except Exception as e:
        _record(
            "L2",
            "资格函数：柱线/柱点/子弹/雷达/瀑布按列形状，帕累托不单列，禁令改写 target",
            False, repr(e),
        )

    # ⑫c 面积图退出 simple。断言打在生产清单上：上面那条用的是临时 yaml，
    #     里面本来就没有 viz_area，写在那里永远绿。
    try:
        import v3.agents.viz_bases as VB
        area = [b for b in VB.load_viz_bases() if b.name == "viz_area"]
        trend = [b for b in VB.load_viz_bases() if b.name == "viz_trend"]
        ok = (bool(area) and area[0].simple_when == "never"
              and bool(trend) and trend[0].simple_when == "time_metric")
        _record("L2", "时间保底只留折线：viz_area.simple.when=never，viz_trend 仍是 time_metric",
                ok, f"area={area[0].simple_when if area else '缺'} "
                    f"trend={trend[0].simple_when if trend else '缺'}")
    except Exception as e:
        _record("L2", "时间保底只留折线：viz_area.simple.when=never，viz_trend 仍是 time_metric",
                False, repr(e))

    # ⑫d 目录过滤：不够格的 richer 不出现在给模型的清单里。
    #     不过滤时（工坊）仍要能看见 viz_combo。
    try:
        from v3.agents.viz_bases import format_chart_catalog
        full = format_chart_catalog()
        filtered = format_chart_catalog(["radar_chart"])
        ok = ("viz_combo" in full and "viz_radar" in full
              and "viz_combo" not in filtered and "viz_radar" in filtered
              and "viz_category" in filtered)
        _record("L2", "图型目录按 eligible 隐藏不够格的 richer，普通单一仍在",
                ok, f"过滤后含combo={'viz_combo' in filtered} 含radar={'viz_radar' in filtered}")
    except Exception as e:
        _record("L2", "图型目录按 eligible 隐藏不够格的 richer，普通单一仍在",
                False, repr(e))

    # ⑬ ★ viz 变体存活通路（第 5 步止血②）—— 见 _valid_skill_hints 的注释
    #    原先 skill_upgrade 生成的 viz_trend_v2 过不了 ui_design 校验（白名单是
    #    9 个内置名的硬编码集合），于是变体活不过一轮重排版，第 5 步要求的
    #    "N 个 fingerprint 都通过才合并"那个计数永远攒不满。
    try:
        from v3.analysis_agents.agents.ui_design_agent import _valid_skill_hints
        base = ["viz_category", "viz_trend", "viz_boxplot", "data_loading"]
        v = _valid_skill_hints(base + ["viz_trend_v2", "ann_classification_v9"])
        ok = ("viz_trend_v2" in v                       # 变体放行
              and "ann_classification_v9" not in v      # 别的子系统的变体挡住
              and "data_loading" not in v               # 前置阶段不能当 chart hint
              and "viz_category" in v)
        _record("L2", "viz 变体过 skill_hint 校验（ann 变体/前置阶段仍挡）", ok,
                f"合法={sorted(v)}")
    except Exception as e:
        _record("L2", "viz 变体过 skill_hint 校验（ann 变体/前置阶段仍挡）", False, repr(e))

    # ⑭ 未注册的变体仍要拦住（否则 LLM 可以凭空编个 _v9 版本号）
    try:
        from v3.analysis_agents.agents.ui_design_agent import _valid_skill_hints
        v = _valid_skill_hints(["viz_category", "viz_trend"])
        _record("L2", "未注册的变体名仍判不合法", "viz_trend_v2" not in v)
    except Exception as e:
        _record("L2", "未注册的变体名仍判不合法", False, repr(e))

    # ⑮ 主图必须**现查** available_skills，不能用 import 时的快照
    #    （同一进程内 skill_upgrade 新注册的变体，快照里看不到 → 静默退回基座）
    #    ⚠ 判据要**剔掉注释行**：第一版写成 `"AVAILABLE_SKILLS" not in src`，
    #      结果被解释这次改动的注释本身判成失败（注释里必然提到旧名字）。
    #      "断言只匹配源码文本"是本项目的既有坑，这次栽在注释上。
    try:
        import inspect
        from v3.analysis_agents.graph import analysis_subagent as sub
        code_lines = [ln for ln in inspect.getsource(sub).splitlines()
                      if not ln.lstrip().startswith("#")]
        src = "\n".join(code_lines)
        ok = ('"available_skills": get_available_skills()' in src
              and "AVAILABLE_SKILLS" not in src)
        _record("L2", "主图传 get_available_skills() 而非模块快照", ok)
    except Exception as e:
        _record("L2", "主图传 get_available_skills() 而非模块快照", False, repr(e))

    # ⑯ prompt 清单与校验判据同源：ann_* 不该出现在"可用 Skill 列表"里
    #    （LLM 挑了必被打回，白烧一次重试 —— "prompt 与判据必须同源"）
    try:
        import inspect
        from v3.analysis_agents.agents import ui_design_agent as uda
        src = inspect.getsource(uda.create_ui_design_subgraph) \
            if hasattr(uda, "create_ui_design_subgraph") else inspect.getsource(uda)
        ok = "skills = sorted(_valid_skill_hints(" in src
        _record("L2", "喂 prompt 的清单复用校验判据（过滤 ann 变体）", ok)
    except Exception as e:
        _record("L2", "喂 prompt 的清单复用校验判据（过滤 ann 变体）", False, repr(e))

    # ⑱ 样式常量：8 个基座内联的色板必须与 config 的规范来源一致（第 5 步止血③）
    #    ★ 消的是"漏一处无人报错"，不是"改配色只动一个文件" ——
    #      后者消不掉：skill 代码在生成的 app.py 内跑，import 不到 v3.config。
    #      改配色仍要动 8 个文件，但现在漏一个会立刻失败而不是等真机看出花色。
    #      （在此之前 config.py 的三个色板常量在 Python 侧**零引用**，
    #       自称"规范来源"却没人读，规范与副本各活各的。）
    try:
        import glob
        import os
        from v3.config import SKILL_COLORS_LINE
        # viz_trend 只用主色 #0F4D92 不定义 _COLORS，属正常（单线趋势图）
        offenders = []
        for f in sorted(glob.glob("v3/skills/viz_*.md")):
            text = open(f, encoding="utf-8").read()
            if "_COLORS = [" not in text:
                continue
            for ln in text.splitlines():
                if ln.strip().startswith("_COLORS = [") and ln.strip() != SKILL_COLORS_LINE:
                    offenders.append(f"{os.path.basename(f)}:{ln.strip()[:40]}")
        _record("L2", "8 基座内联色板与 config 规范一致", not offenders,
                f"偏离 {len(offenders)}" + (f" → {offenders[:2]}" if offenders else ""))
    except Exception as e:
        _record("L2", "8 基座内联色板与 config 规范一致", False, repr(e))

    # ⑲ 图表高度在合理区间（**不**要求统一：桑基/树图本就需要更高）
    #    只防 200/900 这种破坏两列版式的值 —— 过高会把 full_page 截图撑出视口
    try:
        import glob
        import os
        import re
        from v3.config import SKILL_CHART_HEIGHT_RANGE
        lo, hi = SKILL_CHART_HEIGHT_RANGE
        bad = []
        for f in sorted(glob.glob("v3/skills/viz_*.md")):
            for h in re.findall(r"height=(\d+)", open(f, encoding="utf-8").read()):
                if not (lo <= int(h) <= hi):
                    bad.append(f"{os.path.basename(f)}:{h}")
        _record("L2", f"图表高度在 [{lo},{hi}] 区间", not bad,
                f"越界 {len(bad)}" + (f" → {bad[:3]}" if bad else ""))
    except Exception as e:
        _record("L2", "图表高度在合理区间", False, repr(e))

    # ⑳ ★★ ui_design 校验层真的会执行（真机 d80cc55b 暴露，静默失效第六例）
    #    根因：design_gen_node 返回 _raw_model，但 UIDesignState 没声明它 →
    #    LangGraph 丢弃 → design_validate_node 永远走"方案为空"提前 return
    #    （唯一不打日志的分支）→ **_validate_layout_plan 从未被调用过**。
    #    真机症状是"校验失败"和"校验通过"两条日志**一条都没有**，只有
    #    "生成布局 图表数=6"→"重试超限，接受当前方案"循环 ——
    #    ★ "两条互斥的日志都没出现"比任何一条报错都更能说明分支走飞了。
    #    ⚠ 这条断言必须**真的驱动子图**（桩掉 LLM）而不是查 State 声明：
    #      查声明只能证明字段在 schema 里，证明不了校验器被调用 ——
    #      而"判据必须来自真实生效的对象"正是本项目最贵的那条教训。
    try:
        import v3.analysis_agents.agents.ui_design_agent as _UI
        from v3.analysis_agents.agents.ui_design_agent import ChartSpecModel as _CSM
        from v3.analysis_agents.agents.ui_design_agent import LayoutPlanModel as _LPM

        _prof = {"columns": [
            {"name": "订单编号", "dtype": "object", "null_rate": 0.0,
             "unique_count": 500, "sample_values": ["0012345"]},
            {"name": "销售额", "dtype": "float64", "null_rate": 0.0,
             "unique_count": 400, "sample_values": ["1234.5"]},
            {"name": "地区", "dtype": "object", "null_rate": 0.0,
             "unique_count": 5, "sample_values": ["华东"]}]}
        _hits = {"n": 0}
        _orig_v = _UI._validate_layout_plan

        def _spy(plan, prof, avail, richer=None):
            _hits["n"] += 1
            return _orig_v(plan, prof, avail, richer=richer)

        class _FakeLLM:
            def invoke(self, msgs):
                # 故意违规：散点图 x 轴用高基数标识符列 + 只给 2 张图
                return _LPM(
                    page_title="P", layout_type="two_col", top_section=[],
                    main_sections=[], sidebar_filters=[], design_rationale="r",
                    charts=[
                        _CSM(chart_id="chart_01", chart_type="scatter", title="T",
                             x_column="订单编号", y_column="销售额",
                             color_column=None, position="",
                             skill_hint="viz_correlation"),
                        _CSM(chart_id="chart_02", chart_type="bar_chart", title="T2",
                             x_column="地区", y_column="销售额",
                             color_column=None, position="",
                             skill_hint="viz_category")])

        _orig_llm = _UI.ChatOpenAI
        try:
            _UI._validate_layout_plan = _spy
            _UI.ChatOpenAI = lambda **kw: type("X", (), {
                "with_structured_output": lambda self, *a, **k: _FakeLLM()})()
            _sg = _UI.create_ui_design_subgraph("http://x", "k", "m")
            _out = _sg.invoke({
                "insight_report": {}, "data_profile": _prof, "user_intent": "",
                "available_skills": ["viz_correlation", "viz_category"],
                "layout_plan": None, "validate_errors": [], "retry_count": 0,
                "review_suggestion": "", "chart_metrics": {}, "previous_plan": None})
        finally:
            _UI._validate_layout_plan = _orig_v
            _UI.ChatOpenAI = _orig_llm

        _errs = " ".join(_out.get("validate_errors") or [])
        ok = (_hits["n"] > 0                    # 校验器真的被调用（修复前是 0）
              and "标识符" in _errs             # 本轮新判据生效
              and "图表数量不足" in _errs        # 既有校验也一起复活了
              and "布局方案为空" not in _errs)   # 不再走那条提前 return
        _record("L2", "ui_design 校验层真的执行（_raw_model 不被丢弃）", ok,
                f"校验器调用 {_hits['n']} 次（修复前 0）")
    except Exception as e:
        _record("L2", "ui_design 校验层真的执行（_raw_model 不被丢弃）", False, repr(e))

    # ㉑ registry 的 active 字段真的生效（第 5 步止血④）
    #    在此之前 skill_gen 写 "active": True 但**全项目没一处读它** ——
    #    写了却没人读的字段比没有更糟：它让人以为有个能用的开关
    #    （2026-08-24 清理 viz_trend_v2 时把这个现象当成了既定行为）。
    #    现在下架变体可以置 active=false，不必删条目 —— 删条目会连
    #    upgraded_from 血缘一起丢，而第 5 步要靠血缘统计跨 fingerprint 通过次数。
    try:
        import json
        import v3.agents.skill_loader as _SL
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            reg = Path(td) / "_registry.json"
            reg.write_text(json.dumps({"version": 1, "skills": {
                "viz_trend_v2": {"path": "x.md", "active": True},
                "viz_trend_v3": {"path": "y.md", "active": False},
                "viz_trend_v4": {"path": "z.md"},  # 缺省应视为 active
            }}, ensure_ascii=False), encoding="utf-8")
            _orig = _SL.REGISTRY_FILE
            try:
                _SL.REGISTRY_FILE = reg
                got = _SL.get_available_skills()
            finally:
                _SL.REGISTRY_FILE = _orig
        ok = ("viz_trend_v2" in got and "viz_trend_v3" not in got
              and "viz_trend_v4" in got)
        _record("L2", "registry active=false 真的下架（缺省仍视为启用）", ok,
                f"v3在={'viz_trend_v2' in got}, v3挡={'viz_trend_v3' not in got}, "
                f"缺省v4在={'viz_trend_v4' in got}")
    except Exception as e:
        _record("L2", "registry active=false 真的下架（缺省仍视为启用）", False, repr(e))

    # ㉒ ★ 元测试：基座改完必须还能过自己的校验器
    #    校验器那三个 bug（8/8 全败、viz 变体长期为 0）就是漏了这一步 ——
    #    改 skill 正文和改校验规则都可能让基座自己不合规，两边都得测
    try:
        import glob
        import os
        from v3.agents.skill_gen_agent import _validate_skill_md
        failed = []
        for f in sorted(glob.glob("v3/skills/viz_*.md")):
            name = os.path.basename(f)[:-3]
            errs = _validate_skill_md(open(f, encoding="utf-8").read(), name)
            if errs:
                failed.append(f"{name}:{errs[0][:30]}")
        _record("L2", "改完基座仍自过校验器（元测试）", not failed,
                f"8 基座，失败 {len(failed)}" + (f" → {failed[:2]}" if failed else ""))
    except Exception as e:
        _record("L2", "改完基座仍自过校验器（元测试）", False, repr(e))


def sa_available_skills():
    from v3.agents.skill_loader import AVAILABLE_SKILLS
    return AVAILABLE_SKILLS


# ============================================================
# L3：LLM（with_structured_output 是最大未知数）
# ============================================================

def layer3_llm():
    print("\n=== L3 LLM（with_structured_output）===")
    base_url = os.getenv("BASE_URL")
    api_key = os.getenv("API_KEY")
    model = os.getenv("MODEL_NAME", "gpt-4.1")

    if not (base_url and api_key):
        _skip("L3", "LLM 全部", "未配置 BASE_URL / API_KEY")
        return

    sa = _agents_ns()
    profile = _mock_profile()

    # insight_node：最关键的结构化输出验证
    try:
        node = sa.create_insight_node(base_url, api_key, model)
        # insight_node 内部用 get_stream_writer，需要在图上下文里跑；
        # 这里直接捕获异常，能跑通则结构化输出可用，writer 报错也算"LLM 可达"
        out = node({"data_profile": profile})
        rep = out.get("insight_report", {})
        ok = bool(rep.get("data_type"))
        _record("L3", "insight_node 结构化输出", ok,
                f"data_type={rep.get('data_type')}")
    except Exception as e:
        msg = repr(e)
        # 区分"writer 上下文缺失"和"真正的 LLM/结构化失败"
        if "stream_writer" in msg or "get_stream_writer" in msg or "config" in msg.lower():
            _skip("L3", "insight_node 结构化输出",
                  f"需图上下文（writer），LLM 层另测：{msg[:80]}")
        else:
            _record("L3", "insight_node 结构化输出", False, msg[:160])

    # 直接测一个裸的 with_structured_output（绕开 writer），这是最干净的验证
    try:
        from langchain_openai import ChatOpenAI
        from pydantic import BaseModel, Field

        class Ping(BaseModel):
            data_type: str = Field(description="数据类型一词")
            n: int = Field(description="列数")

        llm = ChatOpenAI(base_url=base_url, api_key=api_key,
                         model=model, temperature=0).with_structured_output(Ping)
        from langchain_core.messages import HumanMessage
        r = llm.invoke([HumanMessage(content="这是销售数据，6列。返回 data_type 和 n。")])
        ok = hasattr(r, "data_type")
        _record("L3", "裸 with_structured_output", ok,
                f"→ data_type={getattr(r, 'data_type', '?')}, n={getattr(r, 'n', '?')}")
    except Exception as e:
        _record("L3", "裸 with_structured_output", False, repr(e)[:200])


# ============================================================
# 入口
# ============================================================

def layer2_skill_dry_run():
    """5b①：skill 参考案例的真实渲染（此前校验器只到 ast.parse）。

    ★ 这一层慢（每个基座起一次 AppTest，8 个约 10-20 秒），但不能不跑：
      它是唯一能证明"生成的 skill 真的跑得起来"的关卡。
    """
    print("\n=== L2 skill_dry_run（5b①：参考案例真实渲染） ===")
    import glob
    import os
    import re

    from v3.tools.skill_dry_run import (dry_run_skill_code,
                                        extract_referenced_columns)

    def _code_of(path: str) -> str:
        c = open(path, encoding="utf-8").read()
        return "\n".join(re.findall(r"```python\n(.*?)```", c, re.DOTALL))

    # ① ★ 列名提取不能把色值/枚举值当列名（第一版就是这么错的）
    #    实测后果：`_COLORS = ["#0F4D92", ...]` 被当成列名列表 → 合成数据只有
    #    6 个十六进制列 → viz_correlation 的 px.scatter(x='交易金额') 报
    #    "not the name of a column"，成了**假失败**。
    try:
        code = _code_of("v3/skills/viz_correlation.md")
        cols = extract_referenced_columns(code)
        ok = (cols and not any(c.startswith("#") for c in cols)
              and "交易金额" in cols)
        _record("L2", "列名提取排除色值/枚举值（不把 _COLORS 当列名）", ok,
                f"提取到 {cols[:6]}")
    except Exception as e:
        _record("L2", "列名提取排除色值/枚举值（不把 _COLORS 当列名）", False, repr(e))

    # ② ★ px 的 kwarg 形式列引用要提取（viz_correlation 整段不用 df['列名']）
    try:
        cols = extract_referenced_columns(
            "fig = px.scatter(df, x='交易金额', y='交易余额', color='收付标志')")
        ok = {"交易金额", "交易余额", "收付标志"} <= set(cols)
        _record("L2", "提取 px 的 x=/y=/color= 列引用（不只 df['列名']）", ok,
                f"{cols}")
    except Exception as e:
        _record("L2", "提取 px 的 x=/y=/color= 列引用（不只 df['列名']）", False, repr(e))

    # ③ ★★ 8 个 viz 基座必须全部通过 dry_run（元测试）
    #    连自己的基座都跑不过的判据是判据错了，不是基座错了 ——
    #    第七节已因"校验器判不过 8 个基座"导致 viz 变体长期是 0，不能重演。
    try:
        bad = []
        for f in sorted(glob.glob("v3/skills/viz_*.md")):
            name = os.path.basename(f)[:-3]
            ok_one, err = dry_run_skill_code(_code_of(f), name)
            if not ok_one:
                bad.append(f"{name}: {err[:60]}")
        ok = not bad
        _record("L2", "8 个 viz 基座全部通过 dry_run（元测试）", ok,
                f"失败 {bad}" if bad else "8/8")
    except Exception as e:
        _record("L2", "8 个 viz 基座全部通过 dry_run（元测试）", False, repr(e))

    # ④ ★ 负向：ast.parse 过得了但跑不起来的代码必须被抓住
    #    只会说"通过"的检查等于没有这一层。
    try:
        import ast
        cases = {
            # ★ 幻觉列名只在图画在**派生 DataFrame** 上时才抓得到（见下面 ④b）。
            #   这里用 groupby 之后再画 —— 也正是 8 个基座的普遍写法。
            "幻觉列名（画在派生 df 上）":
                """# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
stats_df = df.groupby('调单银行')['交易金额'].sum().reset_index()
fig = px.bar(stats_df, x='调单银行', y='不存在的列XYZ', title='t')
fig.update_layout(font=dict(family="SimHei"), height=480)
st.plotly_chart(fig, use_container_width=True)
print("ok")
""",
            "未定义变量": """# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
fig = px.bar(never_defined_df, x='调单银行', y='交易金额', title='t')
fig.update_layout(font=dict(family="SimHei"), height=480)
st.plotly_chart(fig, use_container_width=True)
print("ok")
""",
            "参数类型错": """# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
fig = px.bar(df, x='调单银行', y='交易金额', title='t')
fig.update_layout(font="SimHei", height="很高")
st.plotly_chart(fig, use_container_width=True)
print("ok")
""",
        }
        missed, parse_ok = [], True
        for name, code in cases.items():
            try:
                ast.parse(code)
            except SyntaxError:
                parse_ok = False        # 断言前提：这些必须是语法合法的
            ok_one, _err = dry_run_skill_code(code, "bad")
            if ok_one:
                missed.append(name)
        ok = parse_ok and not missed
        _record("L2", "dry_run 抓住 ast.parse 放过的运行期错误", ok,
                f"漏 {missed}" if missed else f"{len(cases)}/{len(cases)} 全抓到")
    except Exception as e:
        _record("L2", "dry_run 抓住 ast.parse 放过的运行期错误", False, repr(e))

    # ④b ★★ 已知能力边界，写成断言钉住（不是缺陷，是这个检查的原理决定的）：
    #    合成数据是**从代码自己引用的列**造出来的，所以"幻觉列名"也会被造进数据 ——
    #    直接 px.bar(df, y='不存在的列') **抓不到**。
    #    只有画在派生 DataFrame（groupby/agg 之后）上时才暴露，因为派生表只有聚合列。
    #    ⚠ 我第一版断言宣称了"能抓幻觉列名"这个不存在的能力，被 verify 打回。
    #      把边界写成断言，避免后人以为有这层保护而放松别处。
    #    真正兜住幻觉列名的关卡在别处且更硬：
    #      analysis_gen_code_subagent._chart_unrealizable_reason 拿 data_profile
    #      的真实列名校验 ChartSpec（编造的列压根进不了图）。
    try:
        direct = """# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
fig = px.bar(df, x='调单银行', y='不存在的列XYZ', title='t')
fig.update_layout(font=dict(family="SimHei"), height=480)
st.plotly_chart(fig, use_container_width=True)
print("ok")
"""
        passed_through, _ = dry_run_skill_code(direct, "direct")
        ok = passed_through is True     # 如实：这种写法确实抓不到
        _record("L2", "已知边界：直接画 df 的幻觉列名抓不到（合成数据会造出该列）",
                ok, "如实记录能力边界，另有 _chart_unrealizable_reason 兜底")
    except Exception as e:
        _record("L2", "已知边界：直接画 df 的幻觉列名抓不到（合成数据会造出该列）",
                False, repr(e))

    # ⑤ 正向：好代码不能被打回（打回正确的 skill = 变体永远生不出来）
    try:
        good = """# 选定列: 分类列=调单银行, 数值列=交易金额, 策略=首选
stats_df = df.groupby('调单银行')['交易金额'].sum().reset_index()
fig = px.bar(stats_df, x='调单银行', y='交易金额', title='t')
fig.update_layout(font=dict(family="SimHei, sans-serif"), height=480)
st.plotly_chart(fig, use_container_width=True)
print("ok")
"""
        ok, err = dry_run_skill_code(good, "good")
        _record("L2", "好代码不被 dry_run 误判（不误伤正确 skill）", ok, err[:90])
    except Exception as e:
        _record("L2", "好代码不被 dry_run 误判（不误伤正确 skill）", False, repr(e))

    # ⑥ ★ 环境性失败按通过处理（"我们跑不了" ≠ "skill 有问题"）
    try:
        import v3.tools.skill_dry_run as SD
        _orig = SD.build_synthetic_xlsx
        try:
            def _boom(*a, **k):
                raise RuntimeError("模拟造数据失败")
            SD.build_synthetic_xlsx = _boom
            ok_one, err = SD.dry_run_skill_code(
                "# 选定列: 分类列=调单银行, 数值列=交易金额\nprint(df['调单银行'])", "x")
        finally:
            SD.build_synthetic_xlsx = _orig
        _record("L2", "dry_run 自身故障按通过处理（证据不足≠有问题）", ok_one is True,
                f"返回 {ok_one}")
    except Exception as e:
        _record("L2", "dry_run 自身故障按通过处理（证据不足≠有问题）", False, repr(e))

    # ⑦ ★★ dry_run 真的挂在 _validate_skill_md 上（不是"写了没人调"）
    #    且只在前面几项都过了才跑（语法都错的没必要花几秒渲染）
    try:
        import inspect

        import v3.agents.skill_gen_agent as SG
        src = inspect.getsource(SG._validate_skill_md)
        code_only = "\n".join(ln for ln in src.splitlines()
                              if not ln.strip().startswith("#"))
        ok = ("dry_run_skill_code" in code_only
              and "if not errors:" in code_only)
        _record("L2", "dry_run 挂在 _validate_skill_md 且仅在无其它错误时跑", ok, "")
    except Exception as e:
        _record("L2", "dry_run 挂在 _validate_skill_md 且仅在无其它错误时跑", False, repr(e))

    # ⑧ 非 viz skill 不会走到 dry_run（它们本就缺 st.plotly_chart，止于第 5 项）
    #    ★ 这条防的是"给 9 个非 viz skill 平白加一层它们过不了的检查"。
    try:
        import v3.tools.skill_dry_run as SD
        import v3.agents.skill_gen_agent as SG
        hits: list[str] = []
        _orig = SD.dry_run_skill_code
        try:
            SD.dry_run_skill_code = lambda code, name="s", timeout=30.0: (
                hits.append(name), (True, ""))[1]
            for f in sorted(glob.glob("v3/skills/*.md")):
                SG._validate_skill_md(open(f, encoding="utf-8").read(),
                                      os.path.basename(f)[:-3])
        finally:
            SD.dry_run_skill_code = _orig
        # ★ 数量不写死：基座会热插拔（2026-09-24 从 8 涨到 14，写死的 8 会误报）。
        #   判据是「走到的恰好是磁盘上全部 viz_*.md，且没有非 viz 混进来」。
        viz_on_disk = {os.path.basename(f)[:-3]
                       for f in glob.glob("v3/skills/viz_*.md")}
        ok = (all(h.startswith("viz_") for h in hits)
              and set(hits) == viz_on_disk and len(hits) == len(viz_on_disk))
        _record("L2", "只有 viz skill 走 dry_run（非 viz 止于前面几项）", ok,
                f"走到的: {sorted(hits)} 磁盘上: {len(viz_on_disk)}")
    except Exception as e:
        _record("L2", "只有 viz skill 走 dry_run（非 viz 止于前面几项）", False, repr(e))


def layer2_skill_trials():
    """第 5a 步：Skill 试用记账 + 合并资格（判据全是算术，可完全离线验证）。

    ★ 全程用**临时账本文件**，绝不碰 skills/_trials.json —— verify 写生产账本
      会让门槛 2 的计数被测试数据污染，而那个计数决定要不要改写共享基座。
      （先例教训：verify_skill_upgrade 会真实写 generated/ 与 registry，
       文档第五节专门记了"跑完记得清理"。这里从设计上避免。）
    """
    print("\n=== L2 skill_trials（第 5a 步：合并门槛的账） ===")
    import json
    import tempfile
    from pathlib import Path

    import v3.tools.skill_trials as ST

    def _digest(unreal=0, dup=0, reuse=0, ok=6, cov=0.5, types=6):
        return {"unrealizable_count": unreal, "duplicate_pairs": dup,
                "max_column_reuse": reuse, "ok_charts": ok,
                "coverage_ratio": cov, "distinct_chart_types": types}

    # ---- ① metrics_digest 只取标量，且真的从 compute_chart_metrics 产出里取 ----
    #   ★ 判据必须来自真实生效的对象：不手搓假 metrics，而是让
    #     compute_chart_metrics 真算一遍，避免字段名对不上却测过了。
    try:
        from v3.tools.chart_evidence import compute_chart_metrics
        _ev = [
            {"chart_id": "chart_01", "chart_type": "line", "skill_hint": "viz_trend",
             "columns": ["订单日期", "销售额"], "success": True},
            {"chart_id": "chart_02", "chart_type": "bar", "skill_hint": "viz_category",
             "columns": ["订单日期", "销售额"], "success": True},   # 同组列 → 重复视角
            {"chart_id": "chart_03", "chart_type": "box", "skill_hint": "viz_boxplot",
             "columns": ["利润"], "success": False, "unrealizable": True,
             "reason": "标识符列"},
        ]
        _prof = {"columns": [{"name": n} for n in ["订单日期", "销售额", "利润", "地区"]]}
        _m = compute_chart_metrics(_ev, _prof)
        d = ST.metrics_digest(_m)
        ok = (d["unrealizable_count"] == 1 and d["duplicate_pairs"] == 1
              and d["max_column_reuse"] == 2      # 订单日期/销售额 各被 2 张图用
              and d["ok_charts"] == 2
              and all(isinstance(v, (int, float)) for v in d.values()))
        _record("L2", "metrics_digest 从真实 compute_chart_metrics 产出取标量", ok,
                f"digest={d}")
    except Exception as e:
        _record("L2", "metrics_digest 从真实 compute_chart_metrics 产出取标量", False, repr(e))

    # ---- ①b ★★ 修掉一张坏图不能被判成"读数变差"（端到端暴露的真实缺陷）----
    #   第一版 digest 取的是**全部**证据条目的覆盖率/多样性，于是变体修掉一张
    #   unrealizable 图后，那张图贡献的列和图型随之消失 → 覆盖率降、图型少
    #   → 判"变差" → **系统性惩罚修好了问题的变体**，与门槛目的正好相反。
    #   ⚠ 这个坑单测抓不到：手搓的 digest 自洽，第一版 16 条断言全绿。
    #     必须让 compute_chart_metrics 真算，且两轮只差"那张坏图在不在"。
    try:
        from v3.tools.chart_evidence import compute_chart_metrics as _ccm
        _p = {"columns": [{"name": n} for n in ["A", "B", "C", "D"]]}
        # ★ 两轮必须只差"那张坏图在不在"这一个变量。
        #   parse_ok=True 是必需的：否则坏图同时也贡献一个**证据缺口**，
        #   修掉它等于同时动了两个变量 → 被 ①d 的缺口守卫判"不可比"
        #   （第一版就是这么写的，加守卫后立刻暴露）。
        _good = [{"chart_id": "c1", "chart_type": "bar", "columns": ["A", "B"],
                  "success": True, "parse_ok": True},
                 {"chart_id": "c2", "chart_type": "line", "columns": ["C", "D"],
                  "success": True, "parse_ok": True}]
        _with_bad = _good + [{"chart_id": "c9", "chart_type": "box",
                              "columns": ["C"], "success": False,
                              "parse_ok": True,
                              "unrealizable": True, "reason": "标识符列"}]
        d_before = ST.metrics_digest(_ccm(_with_bad, _p))   # 基座：有 1 张坏图
        d_after = ST.metrics_digest(_ccm(_good, _p))        # 变体：修掉了
        not_worse, better, det = ST.compare_digests(d_before, d_after)
        ok = (not_worse and better
              and d_after["unrealizable_count"] == 0
              and d_before["unrealizable_count"] == 1)
        _record("L2", "修掉不可实现的图 → 判为改善（不因失败图消失而判变差）", ok,
                f"{', '.join(det) if det else '无变化'}")
    except Exception as e:
        _record("L2", "修掉不可实现的图 → 判为改善（不因失败图消失而判变差）", False, repr(e))

    # ---- ①c digest 用 ok_* 口径，且没动原字段语义（评审仍看全量）----
    try:
        from v3.tools.chart_evidence import compute_chart_metrics as _ccm
        _p = {"columns": [{"name": n} for n in ["A", "B", "C", "D"]]}
        _ev2 = [{"chart_id": "c1", "chart_type": "bar", "columns": ["A", "B"],
                 "success": True},
                {"chart_id": "c9", "chart_type": "box", "columns": ["C"],
                 "success": False, "unrealizable": True}]
        _m2 = _ccm(_ev2, _p)
        # 全量口径含失败图（评审用），ok_* 口径不含（跨轮比较用）
        ok = (_m2["column_coverage"]["ratio"] > _m2["ok_column_coverage"]["ratio"]
              and _m2["distinct_chart_types"] > _m2["ok_distinct_chart_types"]
              and ST.metrics_digest(_m2)["coverage_ratio"]
              == _m2["ok_column_coverage"]["ratio"])
        _record("L2", "digest 取 ok_* 口径；全量口径保持原语义供评审", ok,
                f"全量={_m2['column_coverage']['ratio']} "
                f"ok={_m2['ok_column_coverage']['ratio']}")
    except Exception as e:
        _record("L2", "digest 取 ok_* 口径；全量口径保持原语义供评审", False, repr(e))

    # ---- ①d ★★ 证据缺口不同时拒绝比较（2026-08-31 真机 eff14e19 量化）----
    #   真机 app.py 里 `# 选定方案: 散点图` 只有图型没有列名 → 那张图的列
    #   解析不出来 → coverage_ratio 从 0.733 掉到 0.6（**差 13 个百分点**）。
    #   而覆盖率是合并门槛的判据之一，于是"我们没解析出来"会被读成
    #   "覆盖率真的低"；两轮缺口大小不同更会造出**虚假的变好**
    #   （基座缺 1 张、变体缺 0 张 → 覆盖率自然"变好"，但那只是解析成功率的差别）。
    #   拿这种差值改写共享基座不可接受 ⇒ 缺口不同则整轮不作为合并证据。
    try:
        _b = {"unrealizable_count": 1, "duplicate_pairs": 0, "max_column_reuse": 2,
              "ok_charts": 6, "coverage_ratio": 0.60, "distinct_chart_types": 6,
              "parse_failed_count": 1}
        _v_gap = dict(_b, parse_failed_count=0, coverage_ratio=0.733,
                      unrealizable_count=0)          # 看着"变好"，其实缺口不同
        _v_same = dict(_b, unrealizable_count=0)      # 缺口相同的真实改善
        nw1, b1, det1 = ST.compare_digests(_b, _v_gap)
        nw2, b2, _ = ST.compare_digests(_b, _v_same)
        ok = ((not nw1) and (not b1)                  # 缺口不同 → 不合格也不算改善
              and "证据缺口不同" in " ".join(det1)
              and nw2 and b2)                         # 缺口相同 → 正常判定
        _record("L2", "证据缺口数不同则拒绝比较（不把解析失败读成覆盖率低）", ok,
                det1[0][:70] if det1 else "")
    except Exception as e:
        _record("L2", "证据缺口数不同则拒绝比较（不把解析失败读成覆盖率低）", False, repr(e))

    # ---- ①e digest 带上 parse_failed_count，且取自真实 metrics ----
    try:
        from v3.tools.chart_evidence import build_chart_evidence
        from v3.tools.chart_evidence import compute_chart_metrics as _ccm2
        # 一条完整契约行 + 一条只有图型没列名的（真机 chart_05 的形态）
        _cr = [{"chart_id": "c1", "chart_type": "bar", "skill_hint": "viz_x",
                "success": True, "unrealizable": False, "reason": "",
                "code": "# 选定列: 分类列=地区, 数值列=销售额, 策略=首选"},
               {"chart_id": "c5", "chart_type": "scatter", "skill_hint": "viz_x",
                "success": True, "unrealizable": False, "reason": "",
                "code": "# 选定方案: 散点图"}]
        _pf = {"columns": [{"name": n} for n in ["地区", "销售额", "利润"]]}
        _mm = _ccm2(build_chart_evidence(_cr, _pf), _pf)
        _dg = ST.metrics_digest(_mm)
        ok = (_dg["parse_failed_count"] == len(_mm.get("parse_failed") or [])
              and _dg["parse_failed_count"] >= 1
              and "parse_failed_count" in ST._METRIC_DIRECTION)
        _record("L2", "digest 带证据缺口计数且与 parse_failed 一致", ok,
                f"缺口={_dg['parse_failed_count']}, parse_failed={_mm.get('parse_failed')}")
    except Exception as e:
        _record("L2", "digest 带证据缺口计数且与 parse_failed 一致", False, repr(e))

    # ---- ② 方向表覆盖 digest 的所有键（漏一个 = 那项永远读不出变化）----
    try:
        keys = set(ST.metrics_digest({}).keys())
        ok = keys == set(ST._METRIC_DIRECTION.keys())
        _record("L2", "每个 digest 字段都声明了方向（越大/越小越好）", ok,
                f"digest={sorted(keys)} 方向表={sorted(ST._METRIC_DIRECTION)}")
    except Exception as e:
        _record("L2", "每个 digest 字段都声明了方向（越大/越小越好）", False, repr(e))

    # ---- ③ compare_digests：不变差 + 至少一项变好，两者分开 ----
    try:
        base = _digest(unreal=2, dup=1, reuse=4, ok=4, cov=0.40, types=4)
        better = _digest(unreal=0, dup=1, reuse=4, ok=4, cov=0.40, types=4)   # 只变好
        same = dict(base)                                                     # 完全一样
        mixed = _digest(unreal=0, dup=3, reuse=4, ok=4, cov=0.40, types=4)    # 一好一坏
        worse = _digest(unreal=3, dup=1, reuse=4, ok=4, cov=0.40, types=4)

        nw1, b1, _ = ST.compare_digests(base, better)
        nw2, b2, _ = ST.compare_digests(base, same)
        nw3, b3, _ = ST.compare_digests(base, mixed)
        nw4, b4, _ = ST.compare_digests(base, worse)
        ok = ((nw1 and b1)            # 变好 → 不变差且更好
              and (nw2 and not b2)     # 没变化 → 不变差但也不更好（★ 不该合并）
              and (not nw3)            # 一好一坏 → 判变差（基座是共享的，宁可不合并）
              and (not nw4 and not b4))
        _record("L2", "compare_digests 区分'不变差'与'至少一项变好'", ok,
                f"变好={nw1},{b1} 无变化={nw2},{b2} 混合={nw3} 变差={nw4}")
    except Exception as e:
        _record("L2", "compare_digests 区分'不变差'与'至少一项变好'", False, repr(e))

    # ---- ④~⑧ 合并资格：全程用临时账本 ----
    _tmpdir = tempfile.mkdtemp(prefix="trials_verify_")
    _orig_file = ST.TRIALS_FILE
    try:
        ST.TRIALS_FILE = Path(_tmpdir) / "_trials.json"

        def _reset():
            if ST.TRIALS_FILE.exists():
                ST.TRIALS_FILE.unlink()

        # ④ 只有 1 个 fingerprint 合格 → N=2 时不够格（单次成功不动基座）
        try:
            _reset()
            ST.record_trial("viz_trend", fingerprint="fpA", thread_id="t1",
                            metrics=None, passed=True)
            ST.record_trial("viz_trend_v2", fingerprint="fpA", thread_id="t2",
                            metrics=None, passed=True)
            # 手工改 digest 让变体更好（record_trial 只吃 metrics，这里直接写账）
            _data = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            _data["trials"]["viz_trend"][0]["digest"] = _digest(unreal=2)
            _data["trials"]["viz_trend_v2"][0]["digest"] = _digest(unreal=0)
            ST.TRIALS_FILE.write_text(json.dumps(_data, ensure_ascii=False),
                                      encoding="utf-8")
            v = ST.merge_eligibility("viz_trend_v2", min_fingerprints=2)
            ok = (not v["eligible"] and len(v["qualified"]) == 1)
            _record("L2", "单个 fingerprint 通过 ≠ 够格合并（门槛 2）", ok,
                    v["reason"][:90])
        except Exception as e:
            _record("L2", "单个 fingerprint 通过 ≠ 够格合并（门槛 2）", False, repr(e))

        # ⑤ 两个不同 fingerprint 都变好 → 够格
        try:
            ST.record_trial("viz_trend", fingerprint="fpB", thread_id="t3",
                            metrics=None, passed=True)
            ST.record_trial("viz_trend_v2", fingerprint="fpB", thread_id="t4",
                            metrics=None, passed=True)
            _data = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            _data["trials"]["viz_trend"][1]["digest"] = _digest(reuse=5)
            _data["trials"]["viz_trend_v2"][1]["digest"] = _digest(reuse=3)
            ST.TRIALS_FILE.write_text(json.dumps(_data, ensure_ascii=False),
                                      encoding="utf-8")
            v = ST.merge_eligibility("viz_trend_v2", min_fingerprints=2)
            ok = v["eligible"] and len(v["qualified"]) == 2
            _record("L2", "两个不同 fingerprint 都改善 → 够格合并", ok,
                    v["reason"][:90])
        except Exception as e:
            _record("L2", "两个不同 fingerprint 都改善 → 够格合并", False, repr(e))

        # ⑥ ★ 任一份数据上变差 → 立即否决（即便别处够数）
        try:
            ST.record_trial("viz_trend", fingerprint="fpC", thread_id="t5",
                            metrics=None, passed=True)
            ST.record_trial("viz_trend_v2", fingerprint="fpC", thread_id="t6",
                            metrics=None, passed=True)
            _data = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            _data["trials"]["viz_trend"][2]["digest"] = _digest(cov=0.60)
            _data["trials"]["viz_trend_v2"][2]["digest"] = _digest(cov=0.30)  # 覆盖率跌
            ST.TRIALS_FILE.write_text(json.dumps(_data, ensure_ascii=False),
                                      encoding="utf-8")
            v = ST.merge_eligibility("viz_trend_v2", min_fingerprints=2)
            ok = (not v["eligible"] and "fpC" in v["regressed"])
            _record("L2", "任一份数据上读数变差 → 否决合并（基座是共享的）", ok,
                    v["reason"][:90])
        except Exception as e:
            _record("L2", "任一份数据上读数变差 → 否决合并（基座是共享的）", False, repr(e))

        # ⑦ 缺基座基线 → 既不计入合格也不否决（不能把"无从比较"当通过）
        try:
            _reset()
            ST.record_trial("viz_trend_v2", fingerprint="fpX", thread_id="t7",
                            metrics=None, passed=True)
            ST.record_trial("viz_trend_v2", fingerprint="fpY", thread_id="t8",
                            metrics=None, passed=True)
            v = ST.merge_eligibility("viz_trend_v2", min_fingerprints=2)
            ok = (not v["eligible"] and len(v["no_baseline"]) == 2
                  and not v["qualified"] and not v["regressed"])
            _record("L2", "缺基座基线不算合格也不算变差（无从比较≠通过）", ok,
                    v["reason"][:90])
        except Exception as e:
            _record("L2", "缺基座基线不算合格也不算变差（无从比较≠通过）", False, repr(e))

        # ⑧ 未通过终审的轮次不参与计数
        try:
            _reset()
            for fp in ("fp1", "fp2"):
                ST.record_trial("viz_trend", fingerprint=fp, thread_id="b",
                                metrics=None, passed=True)
                ST.record_trial("viz_trend_v2", fingerprint=fp, thread_id="v",
                                metrics=None, passed=False)   # ← 没过终审
            _data = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            for i in (0, 1):
                _data["trials"]["viz_trend"][i]["digest"] = _digest(unreal=2)
                _data["trials"]["viz_trend_v2"][i]["digest"] = _digest(unreal=0)
            ST.TRIALS_FILE.write_text(json.dumps(_data, ensure_ascii=False),
                                      encoding="utf-8")
            v = ST.merge_eligibility("viz_trend_v2", min_fingerprints=2)
            ok = not v["eligible"] and not v["qualified"]
            _record("L2", "没通过终审的轮次不计入合并证据", ok, v["reason"][:90])
        except Exception as e:
            _record("L2", "没通过终审的轮次不计入合并证据", False, repr(e))

        # ⑨ ★ _prune 按 fingerprint 去重保留，不能把不同数据挤掉
        #    （挤掉的后果是"越跑越不够格" —— 记账反而破坏它要支撑的判据）
        try:
            _reset()
            n = ST._MAX_TRIALS_PER_SKILL
            for i in range(n + 10):
                ST.record_trial("viz_trend", fingerprint=f"fp{i % (n + 5)}",
                                thread_id=f"t{i}", metrics=None, passed=True)
            recs = ST.get_trials("viz_trend")
            fps = {r["fingerprint"] for r in recs}
            ok = len(recs) <= n and len(fps) == len(recs)   # 去重后无重复 fingerprint
            _record("L2", "_prune 按 fingerprint 保留（不挤掉不同数据）", ok,
                    f"{len(recs)} 条 / {len(fps)} 个 fingerprint，上限 {n}")
        except Exception as e:
            _record("L2", "_prune 按 fingerprint 保留（不挤掉不同数据）", False, repr(e))

        # ⑩ 没有 fingerprint 的记录不落账（否则制造"有账"的假象）
        try:
            _reset()
            r1 = ST.record_trial("viz_trend", fingerprint="", thread_id="t",
                                 metrics=None, passed=True)
            ok = (r1 is False and not ST.get_trials("viz_trend"))
            _record("L2", "无 fingerprint 的记录不落账", ok, f"返回 {r1}")
        except Exception as e:
            _record("L2", "无 fingerprint 的记录不落账", False, repr(e))

        # ⑪ 坏账本文件不影响主流程（记账是旁路）
        try:
            ST.TRIALS_FILE.write_text("{ 这不是 json", encoding="utf-8")
            ok = (ST.get_trials("viz_trend") == []
                  and ST.merge_eligibility("viz_trend_v2")["eligible"] is False)
            _record("L2", "账本损坏时降级为空账、不抛异常", ok, "")
        except Exception as e:
            _record("L2", "账本损坏时降级为空账、不抛异常", False, repr(e))

        # ⑫ 基座名本身不当变体判（剥不出 _vN → 明确拒绝）
        try:
            v = ST.merge_eligibility("viz_trend")
            ok = (not v["eligible"] and "不是变体" in v["reason"])
            _record("L2", "基座名不被当作变体参与合并判定", ok, v["reason"][:70])
        except Exception as e:
            _record("L2", "基座名不被当作变体参与合并判定", False, repr(e))
    finally:
        ST.TRIALS_FILE = _orig_file
        import shutil
        shutil.rmtree(_tmpdir, ignore_errors=True)

    # ---- ⑬ ★★ 生产账本没被 verify 污染 —— 查**真实文件**，不查变量 ----
    #   ⚠ 第一版这条断言写成 `ST.TRIALS_FILE == _orig_file`（只查变量恢复没恢复），
    #     结果**假通过**：真实污染来自别处 —— verify 的其它层会直接驱动
    #     review_expert_node 来测评审逻辑，新接的记账把 4 条 thread_id='' 的
    #     测试数据写进了生产账本 v3/skills/_trials.json。
    #     变量恢复了 ≠ 文件没被写。这是本项目第 N 次"判据凭想象"，
    #     判据必须落在真实产物上（同 review_evidence_gap / 第七节⑪⑮）。
    #   现在的防线在写入口：record_trial 拒绝空 thread_id（真实链路一定非空）。
    try:
        ok_path = ST.TRIALS_FILE == _orig_file
        prod = _orig_file
        dirty: list[str] = []
        if prod.exists():
            try:
                _d = json.loads(prod.read_text(encoding="utf-8"))
                for _name, _recs in (_d.get("trials") or {}).items():
                    for _r in _recs:
                        if not _r.get("thread_id"):
                            dirty.append(_name)
            except (json.JSONDecodeError, IOError):
                pass
        ok = ok_path and not dirty
        _record("L2", "verify 跑完不污染生产账本（查真实文件，非变量）", ok,
                f"路径已恢复={ok_path}，生产账本脏记录={sorted(set(dirty)) or '无'}")
    except Exception as e:
        _record("L2", "verify 跑完不污染生产账本（查真实文件，非变量）", False, repr(e))

    # ---- ⑬b 空 thread_id 被写入口拒绝（防线本身要被验证）----
    try:
        _tmp2 = tempfile.mkdtemp(prefix="trials_tid_")
        _save = ST.TRIALS_FILE
        try:
            ST.TRIALS_FILE = Path(_tmp2) / "_trials.json"
            r_empty = ST.record_trial("viz_trend", fingerprint="fpZ",
                                      thread_id="", metrics=None, passed=True)
            r_real = ST.record_trial("viz_trend", fingerprint="fpZ",
                                     thread_id="real-thread", metrics=None, passed=True)
            recs = ST.get_trials("viz_trend")
            ok = (r_empty is False and r_real is True and len(recs) == 1)
        finally:
            ST.TRIALS_FILE = _save
            import shutil as _sh
            _sh.rmtree(_tmp2, ignore_errors=True)
        _record("L2", "空 thread_id 被写入口拒绝（挡住 verify 驱动的假记账）", ok,
                f"空={r_empty} 真实={r_real}")
    except Exception as e:
        _record("L2", "空 thread_id 被写入口拒绝（挡住 verify 驱动的假记账）", False, repr(e))

    # ---- ⑭ N 走 .env（用户要按配置管理），且默认值不为 1 ----
    try:
        import os

        from v3.config import retry_config as _rc
        _old = os.environ.get("MERGE_MIN_FINGERPRINTS")
        try:
            os.environ["MERGE_MIN_FINGERPRINTS"] = "3"
            live = _rc.merge_min_fingerprints
        finally:
            if _old is None:
                os.environ.pop("MERGE_MIN_FINGERPRINTS", None)
            else:
                os.environ["MERGE_MIN_FINGERPRINTS"] = _old
        default = _rc.merge_min_fingerprints
        env_txt = Path(".env").read_text(encoding="utf-8") if Path(".env").exists() else ""
        ok = (live == 3 and default >= 2 and "MERGE_MIN_FINGERPRINTS" in env_txt)
        _record("L2", "N 从 .env 读取且默认 ≥2（N=1 等于取消门槛）", ok,
                f"env覆盖={live} 默认={default} .env已写={('MERGE_MIN_FINGERPRINTS' in env_txt)}")
    except Exception as e:
        _record("L2", "N 从 .env 读取且默认 ≥2（N=1 等于取消门槛）", False, repr(e))

    # ---- ⑮ ★ 记账真的被 review_expert 调用（不是"写了没人读"）----
    #   本项目刚踩过 active 字段"写了全项目没一处读"的坑（第七节④），
    #   所以这里必须验证**调用点真的在生产路径上**，而不只是函数存在。
    try:
        import inspect

        import v3.analysis_agents.agents.review_expert as RE
        src = inspect.getsource(RE)
        # 去掉注释行，避免匹配到解释性文字（第七节⑮踩过：注释里的名字被当成命中）
        code_only = "\n".join(ln for ln in src.splitlines()
                              if not ln.strip().startswith("#"))
        ok = ("_record_skill_trials(state, chart_results" in code_only
              and "record_trial" in inspect.getsource(RE._record_skill_trials))
        _record("L2", "记账在 review_expert 生产路径上被调用", ok, "")
    except Exception as e:
        _record("L2", "记账在 review_expert 生产路径上被调用", False, repr(e))

    # ---- ⑮b ★★ 四个分派分支都必须设 user_intent（2026-08-31 真机 eff14e19）----
    #   analysis 是四个分支里**唯一漏设**的（mining/predict/script 都设了），
    #   而 cleaned 就在同一函数里算好了、只是没往下传。
    #   后果远超"账本 user_intent 为空"：`review_expert`（2 处）与
    #   `ui_design`（2 处）的 prompt 都读它，全部一直落到 `or "通用数据分析"`
    #   兜底 —— **用户原话从来没进过 analysis 链路的任何 prompt**，
    #   "按用户意图评审/排版"在 analysis 分支上从未真正发生过。
    #   ⚠ 兜底字符串让这个漏洞完全无声：读到空不报错，日志里只显示
    #     "通用数据分析"，像是用户真这么说的。
    #     ⇒ 教训：`or "默认值"` 兜底会把"上游没传"伪装成"用户就这么说的"。
    try:
        import inspect
        import re as _re

        import v3.graph.supervisor as _S
        _src = inspect.getsource(_S)
        _missing = []
        for _node in ("analysis_node", "mining_node", "predict_node", "script_node"):
            _m = _re.search(rf"async def {_node}.*?(?=\n    # -|\n    async def )",
                            _src, _re.S)
            if _m and '"user_intent":' not in _m.group(0):
                _missing.append(_node)
        ok = not _missing
        _record("L2", "四个分派分支都设 user_intent（不靠下游兜底字符串）", ok,
                f"漏设: {_missing}" if _missing else "analysis/mining/predict/script 全设")
    except Exception as e:
        _record("L2", "四个分派分支都设 user_intent（不靠下游兜底字符串）", False, repr(e))

    # ---- ⑯ 只记 viz_ skill，且基座与变体都记 ----
    try:
        import inspect

        import v3.analysis_agents.agents.review_expert as RE
        src = inspect.getsource(RE._record_skill_trials)
        ok = ('startswith("viz_")' in src and "skill_hint" in src)
        _record("L2", "记账只收 viz_ skill 且取自 chart_results.skill_hint", ok, "")
    except Exception as e:
        _record("L2", "记账只收 viz_ skill 且取自 chart_results.skill_hint", False, repr(e))


def layer2_skill_merge():
    """5b②③：合并回基座（三道闸 + 快照回滚）与 scope 判定。

    ★ 全程用**临时 SKILLS_DIR**，绝不碰 v3/skills/ —— 这一层写的是共享基座，
      verify 误写一次就污染所有后续会话的出图质量。
    """
    print("\n=== L2 skill_merge（5b②③：合并回基座 / scope） ===")
    import json
    import shutil
    import tempfile
    from pathlib import Path

    import v3.tools.skill_merge as SM
    import v3.tools.skill_trials as ST

    _DRIFTED = ("v3/skills/generated/_verify_artifacts/2026-08-21_verifyup/"
                "viz_trend_v2.md")

    # ---- ① 结构漂移检查拿**真实历史变体**验（不手搓样例）----
    #   真机 viz_trend_v2 把 `## 重要说明` 写成了 `## 输出要求`（文档第七节记的漂移）。
    #   整文件替换会让基座**逐代丢章节**，而这类漂移没有任何机制会报警。
    try:
        base_md = Path("v3/skills/viz_trend.md").read_text(encoding="utf-8")
        drift_md = Path(_DRIFTED).read_text(encoding="utf-8")
        ok_struct, missing = SM.check_structure(base_md, drift_md)
        ok = (not ok_struct) and ("重要说明" in missing)
        _record("L2", "结构漂移检查拿真实历史变体验出丢章节", ok,
                f"丢掉 {missing}")
    except Exception as e:
        _record("L2", "结构漂移检查拿真实历史变体验出丢章节", False, repr(e))

    # ---- ② 章节名剥括号后缀（与 _validate_skill_md 的前缀匹配同源）----
    #   基座里 `## 参考案例` 有 6 种带括号变体，按全名比会误报漂移。
    try:
        a = SM._sections_of("## 参考案例\n## 约束条件")
        b = SM._sections_of("## 参考案例（桑基图）\n## 约束条件")
        ok = a == b == ["参考案例", "约束条件"]
        _record("L2", "章节名剥括号后缀（'## 参考案例（桑基图）' 不算漂移）", ok,
                f"{a} vs {b}")
    except Exception as e:
        _record("L2", "章节名剥括号后缀（'## 参考案例（桑基图）' 不算漂移）", False, repr(e))

    # ---- ③~⑦ 三道闸端到端（临时目录）----
    tmp = Path(tempfile.mkdtemp(prefix="merge_verify_"))
    _orig_dir, _orig_trials = SM.SKILLS_DIR, ST.TRIALS_FILE
    try:
        (tmp / "generated").mkdir()
        SM.SKILLS_DIR = tmp
        ST.TRIALS_FILE = tmp / "_trials.json"
        base_src = Path("v3/skills/viz_trend.md").read_text(encoding="utf-8")
        (tmp / "viz_trend.md").write_text(base_src, encoding="utf-8")
        drifted = Path(_DRIFTED).read_text(encoding="utf-8")

        def _seed(fps):
            if ST.TRIALS_FILE.exists():
                ST.TRIALS_FILE.unlink()
            for fp in fps:
                ST.record_trial("viz_trend", fingerprint=fp, thread_id="b",
                                metrics=None, passed=True)
                ST.record_trial("viz_trend_v2", fingerprint=fp, thread_id="v",
                                metrics=None, passed=True)
            d = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            for i in range(len(fps)):
                d["trials"]["viz_trend"][i]["digest"] = {
                    "unrealizable_count": 1, "duplicate_pairs": 0,
                    "max_column_reuse": 2, "ok_charts": 6, "coverage_ratio": 0.6,
                    "distinct_chart_types": 6, "parse_failed_count": 0}
                d["trials"]["viz_trend_v2"][i]["digest"] = {
                    "unrealizable_count": 0, "duplicate_pairs": 0,
                    "max_column_reuse": 2, "ok_charts": 6, "coverage_ratio": 0.6,
                    "distinct_chart_types": 6, "parse_failed_count": 0}
            ST.TRIALS_FILE.write_text(json.dumps(d, ensure_ascii=False),
                                      encoding="utf-8")

        def _untouched():
            return (tmp / "viz_trend.md").read_text(encoding="utf-8") == base_src

        # ③ 闸①不够格 → 拒绝，且**不留任何痕迹**（半成品状态比不合并更糟）
        _seed(("fpA",))
        (tmp / "generated" / "viz_trend_v2.md").write_text(drifted, encoding="utf-8")
        r1 = SM.merge_variant("viz_trend_v2")
        ok = (not r1["merged"] and "不够格" in r1["reason"]
              and _untouched() and not SM.snapshot_path("viz_trend").exists())
        _record("L2", "闸①不够格→拒绝合并且不建快照不动基座", ok, r1["reason"][:70])

        # ④ 闸②结构漂移 → 拒绝（用真实历史变体）
        _seed(("fpA", "fpB"))
        r2 = SM.merge_variant("viz_trend_v2")
        ok = (not r2["merged"] and "结构漂移" in r2["reason"]
              and _untouched() and not SM.snapshot_path("viz_trend").exists())
        _record("L2", "闸②结构漂移→拒绝合并（真实变体丢章节）", ok, r2["reason"][:70])

        # ⑤ 闸③跑不起来 → 拒绝
        bad = base_src.replace("```python\n",
                               "```python\nfig = undefined_thing.plot()\n", 1)
        (tmp / "generated" / "viz_trend_v2.md").write_text(bad, encoding="utf-8")
        r3 = SM.merge_variant("viz_trend_v2")
        ok = (not r3["merged"] and "无法真实渲染" in r3["reason"] and _untouched())
        _record("L2", "闸③合并后跑不起来→拒绝写基座", ok, r3["reason"][:70])

        # ⑥ 三闸全过 → 落盘 + 快照 + 来源标记，且**合并后基座仍自过校验器**
        good = base_src.replace(
            "## 约束条件", "## 长尾处理\n利润可能为负，不能取对数。\n\n## 约束条件")
        (tmp / "generated" / "viz_trend_v2.md").write_text(good, encoding="utf-8")
        r4 = SM.merge_variant("viz_trend_v2")
        merged_txt = (tmp / "viz_trend.md").read_text(encoding="utf-8")
        from v3.agents.skill_gen_agent import _validate_skill_md as _vsm2
        ok = (r4["merged"]
              and "## 长尾处理" in merged_txt                 # 新知识进来了
              and "merged-from: viz_trend_v2" in merged_txt   # 来源可追溯
              and SM.snapshot_path("viz_trend").exists()
              and SM.snapshot_path("viz_trend").read_text(encoding="utf-8") == base_src
              and not _vsm2(merged_txt, "viz_trend"))         # ★ 合并后仍自过校验
        _record("L2", "三闸全过→落盘+快照+来源标记，且合并后基座仍自过校验器", ok,
                r4["reason"][:70])

        # ⑦ 回滚还原
        rb = SM.rollback("viz_trend")
        ok = rb["ok"] and _untouched()
        _record("L2", "快照可回滚（合并出问题的逃生口）", ok, rb["reason"][:60])

        # ⑧ dry=True 只检查不落盘
        SM.snapshot_path("viz_trend").unlink(missing_ok=True)
        r5 = SM.merge_variant("viz_trend_v2", dry=True)
        ok = (not r5["merged"] and "未落盘" in r5["reason"] and _untouched()
              and not SM.snapshot_path("viz_trend").exists())
        _record("L2", "dry=True 跑完三道闸但不落盘", ok, r5["reason"][:60])
    except Exception as e:
        _record("L2", "合并三道闸端到端", False, repr(e))
    finally:
        SM.SKILLS_DIR, ST.TRIALS_FILE = _orig_dir, _orig_trials
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ⑨ 生产 skills 目录没被 verify 动过（查真实文件，非变量）----
    #   ⚠ 教训来自 5a：那条"不污染账本"的断言第一版只查变量恢复没恢复而**假通过**。
    try:
        prod_base = Path("v3/skills/viz_trend.md")
        stray = sorted(Path("v3/skills").glob(f"*{SM.SNAPSHOT_SUFFIX}"))
        ok = (SM.SKILLS_DIR == _orig_dir and not stray
              and "merged-from:" not in prod_base.read_text(encoding="utf-8"))
        _record("L2", "verify 不污染生产 skills（无残留快照/无合并标记）", ok,
                f"残留快照={[p.name for p in stray] or '无'}")
    except Exception as e:
        _record("L2", "verify 不污染生产 skills（无残留快照/无合并标记）", False, repr(e))

    # ---- ⑩~⑫ scope 判定（5b③）----
    #   ★ 拦住"业务语义性"规则是这一层的全部价值：形态性规则进基座只是让判据更全，
    #     业务语义性进基座是把一个用户的语境固化成全体用户的规则，
    #     而且**没有任何人会收到通知** —— 下个用户只会发现某列莫名不出图。
    import v3.tools.skill_scope as SC
    _tmp2 = Path(tempfile.mkdtemp(prefix="scope_verify_"))
    # ★ 必须存下原函数并在 finally 里还原：这个 monkeypatch 此前**泄漏到了后续断言**，
    #   下面 ⑬ 要比对"写入侧与读取侧是同一个目录"，读到打桩过的临时路径就会假失败。
    #   （同类教训：verify 的打桩不还原 = 后续层测的是打桩后的世界。）
    _orig_lessons_dir = SC._lessons_dir
    try:
        (_tmp2 / "lessons").mkdir()
        SC._lessons_dir = lambda: _tmp2 / "lessons"   # noqa: E731

        def _lesson(fp: str, col: str, skill: str = "viz_boxplot", i: int = 0):
            (_tmp2 / "lessons" / f"l_{fp}_{col}_{i}.json").write_text(
                json.dumps({"skill": skill, "x_column": col, "y_column": "销售额",
                            "file_fingerprint": fp, "lesson": "x"},
                           ensure_ascii=False), encoding="utf-8")

        # ⑩ 跨 2 份数据 → 形态性，可进基座
        _lesson("fp1", "身份证号"); _lesson("fp2", "身份证号", i=1)
        v = SC.classify_scope("viz_boxplot/身份证号", min_fingerprints=2)
        ok = (v["scope"] == "morphological" and v["can_enter_base"]
              and v["distinct_fingerprints"] == 2)
        _record("L2", "跨多份数据出现→判形态性（可进基座）", ok, v["reason"][:70])

        # ⑪ ★ 同一份数据内反复 5 次 → 仍是场景性，**不可**进基座
        #    重复次数说明这份数据里规则很稳，**不说明它跨数据成立**；
        #    把次数当证据会让"反复分析同一份表"变成污染基座的加速器。
        for i in range(5):
            _lesson("fpSAME", "客户编号", skill="viz_category", i=i)
        v3_ = SC.classify_scope("viz_category/客户编号", min_fingerprints=2)
        ok = (v3_["scope"] == "contextual" and not v3_["can_enter_base"]
              and v3_["occurrences"] == 5 and v3_["distinct_fingerprints"] == 1)
        _record("L2", "同一份数据内反复≠形态性（不可进基座）", ok,
                f"{v3_['occurrences']} 次 / {v3_['distinct_fingerprints']} 份数据")

        # ⑫ 无证据 → 按场景性处理（不可进基座）
        v3 = SC.classify_scope("viz_x/从未出现过的列", min_fingerprints=2)
        ok = (v3["scope"] == "unknown" and not v3["can_enter_base"])
        _record("L2", "无证据时按场景性处理（不进基座）", ok, v3["reason"][:60])
    except Exception as e:
        _record("L2", "scope 判定", False, repr(e))
    finally:
        SC._lessons_dir = _orig_lessons_dir
        shutil.rmtree(_tmp2, ignore_errors=True)

    # ---- ⑬~⑮ B1：写入侧与读取侧同源 + 真实写入能被 scope 判出来 ----
    #   背景（9.1 文档 B1）：`memory/lessons/` 是空目录，`classify_scope` 恒返回
    #   unknown → can_enter_base=False → 5b③ 这一层等于常量 False。
    #   根因查清了**不是接线坏**（10 个日志里 `不可实现` 零命中，逃生口从未触发），
    #   是"没数据"。但两侧路径此前一个是 codegen 里的字面量 Path("memory/lessons")、
    #   一个是模块常量 —— 恰好一致所以没暴露，改 cwd/打包路径就会
    #   "写到一处、读另一处，两边都不报错"。
    try:
        import inspect
        import v3.analysis_agents.graph.analysis_gen_code_subagent as _GC
        import v3.agents.memory_agent as _MA
        _fn_src = inspect.getsource(_GC._record_unrealizable_lesson)
        _code_only = "\n".join(ln for ln in _fn_src.splitlines()
                               if not ln.strip().startswith("#"))
        # 写入侧不能再出现字面量路径，必须走共享常量
        _no_literal = 'Path("memory/lessons")' not in _code_only
        _uses_const = "LESSONS_DIR" in _code_only
        # 读取侧（scope 判定）也必须是同一个常量对象
        _same = SC._lessons_dir() == _MA.LESSONS_DIR
        ok = _no_literal and _uses_const and _same
        _record("L2", "教训写入/读取共用 LESSONS_DIR（不各写一次相对路径）", ok,
                f"无字面量={_no_literal} 用常量={_uses_const} 两侧同一={_same}")
    except Exception as e:
        _record("L2", "教训写入/读取共用 LESSONS_DIR（不各写一次相对路径）",
                False, repr(e))

    # ⑭ ★★ 端到端：真实的 unrealizable 写入 → scope 判出形态性。
    #   此前 5b③ 只用**手搓的** lesson json 验过（上面 ⑩~⑫），
    #   而"真实写入的记录字段布局能不能被 collect_rule_evidence 读懂"从未验证 ——
    #   这正是铁律 1（判据必须来自真实生效的对象）要防的：
    #   两边都自洽、拼起来对不上号，且两边都不报错。
    try:
        import shutil as _sh
        import v3.analysis_agents.graph.analysis_gen_code_subagent as _GC
        import v3.agents.memory_agent as _MA
        _tmp3 = Path(tempfile.mkdtemp(prefix="lesson_e2e_"))
        _orig_lessons = _MA.LESSONS_DIR
        try:
            _MA.LESSONS_DIR = _tmp3 / "lessons"
            _chart = {"chart_id": "e2e_1", "chart_type": "scatter",
                      "x_column": "客户身份证号", "y_column": "销售额",
                      "skill_hint": "viz_correlation"}
            # 两份**结构不同**的表 → 两个不同 fingerprint（形态性的判据是跨数据成立）
            for i, cols in enumerate((
                [{"name": "客户身份证号", "dtype": "int64"},
                 {"name": "销售额", "dtype": "float64"}],
                [{"name": "客户身份证号", "dtype": "int64"},
                 {"name": "销售额", "dtype": "float64"},
                 {"name": "地区", "dtype": "object"}],
            )):
                _GC._record_unrealizable_lesson(
                    _chart, "标识符列不能做散点图 X 轴",
                    {"columns": cols, "row_count": 100 + i},
                    "分析销售数据")
            v4 = SC.classify_scope("viz_correlation/客户身份证号", min_fingerprints=2)
            ok = (v4["scope"] == "morphological" and v4["can_enter_base"]
                  and v4["distinct_fingerprints"] == 2)
            _record("L2", "真实 unrealizable 写入→scope 判出形态性（端到端，B1）", ok,
                    f"{v4['scope']} / {v4['distinct_fingerprints']} 份数据")
        finally:
            _MA.LESSONS_DIR = _orig_lessons
            _sh.rmtree(_tmp3, ignore_errors=True)
    except Exception as e:
        _record("L2", "真实 unrealizable 写入→scope 判出形态性（端到端，B1）",
                False, repr(e))

    # ⑭b ★★ 同一秒内写两条不会互相覆盖（上面 ⑭ 第一次跑就是被这个咬失败的）。
    #   原文件名是秒级 `{chart_id}_%Y%m%d_%H%M%S.json`，同一张图在同一秒写两条
    #   **后者静默覆盖前者**。逃生口在任何 LLM 调用之前就返回，所以同一秒两条
    #   是常态不是极端情况。丢一条正好丢的是 scope 判定要数的"一份跨数据证据"。
    #   ⇒ 这条断言的价值：单测里连续调用天然撞在一起，**不刻意构造就复现**。
    #   ⚠ 第一版修法（文件名加 `%f` 微秒）**仍然失败**：Windows 的
    #     `datetime.now()` 实测约 1ms 粒度，写文件比它快 —— **时间戳不是身份**。
    #     现在改成探测占用再让位，由文件系统保证唯一，不依赖时钟精度。
    try:
        import json as _json
        import shutil as _sh
        import v3.analysis_agents.graph.analysis_gen_code_subagent as _GC
        import v3.agents.memory_agent as _MA
        _tmp4 = Path(tempfile.mkdtemp(prefix="lesson_dup_"))
        _orig4 = _MA.LESSONS_DIR
        try:
            _MA.LESSONS_DIR = _tmp4 / "lessons"
            _c = {"chart_id": "dup_1", "chart_type": "scatter", "x_column": "x",
                  "y_column": "y", "skill_hint": "viz_correlation"}
            # ★ 三次的画像**列结构相同、只有行数不同** → schema 指纹相同 →
            #   落同一个 .jsonl；而三次都是同一个坑（同 skill/图型/列）→ 判重命中。
            #   ⇒ 新形态下的正确期望是 **1 行 count=3**，不是 3 条记录。
            #   ⚠ 这正是本次改动想要的：同一份表跨时间累积到一处，
            #     而"少了一条"的老病由 append + count 两侧共同排除。
            for i in range(3):
                _GC._record_unrealizable_lesson(
                    _c, "r", {"columns": [{"name": "a", "dtype": "int64"}],
                              "row_count": 10 + i}, "意图")
            _files = sorted((_tmp4 / "lessons").rglob("*.jsonl"))
            _lines = [_json.loads(l) for f in _files
                      for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
            ok = (len(_files) == 1 and len(_lines) == 1
                  and _lines[0].get("count") == 3)
            _record("L2", "同一秒内多条教训不丢（同坑→1行 count=3，同表归一桶）", ok,
                    f"{len(_files)} 个文件 {len(_lines)} 行 "
                    f"count={_lines[0].get('count') if _lines else '-'}")
        finally:
            _MA.LESSONS_DIR = _orig4
            _sh.rmtree(_tmp4, ignore_errors=True)
    except Exception as e:
        _record("L2", "同一秒内多条教训不丢（同坑→1行 count=3，同表归一桶）",
                False, repr(e))

    # ⑮ 生产 memory/lessons 没被本层污染（查真实目录，不查变量）。
    #   ⚠ 5a 的"不污染账本"断言第一版只查变量恢复没恢复而**假通过** —— 同一个坑。
    #   ★ 落盘改 JSONL 后，"污染"的形态从"多出一个 e2e_1_*.json 文件"变成
    #     "某个 .jsonl 里多出一行 x_column=客户身份证号"。只查文件名会**假通过**
    #     （文件名现在是指纹，跟测试用例名无关了）—— 必须查行内容。
    try:
        import json as _json
        import v3.agents.memory_agent as _MA
        _stray = []
        if _MA.LESSONS_DIR.exists():
            _stray = [str(f) for f in _MA.LESSONS_DIR.rglob("*.jsonl")
                      for l in f.read_text(encoding="utf-8").splitlines()
                      if l.strip() and (_json.loads(l).get("x_column")
                                        == "客户身份证号")]
            _stray += [p.name for p in _MA.LESSONS_DIR.glob("e2e_1_*.json")]
        ok = not _stray
        _record("L2", "verify 不污染生产 memory/lessons", ok,
                f"残留={_stray or '无'}")
    except Exception as e:
        _record("L2", "verify 不污染生产 memory/lessons", False, repr(e))


def layer2_skill_gen_fix_loop():
    """skill_gen 的修复回路：**别把待修产物截断**（2026-09-04 真机 707734f5）。

    ★★ 这一层要防的是"回路自己制造失败"。真机三轮各报**不同**的错：
         ① dry_run 失败（7053 字符首稿）
         ② 缺 `## 约束条件` + 缺 st.plotly_chart（3793 字符）
         ③ 缺 st.plotly_chart + 缺中文字体（4336 字符）→ 放弃
       看着像"LLM 能力不行"，实则是 `state["skill_draft"][:3000]` ——
       喂进修复的原文被砍到前 3000 字，后半段（约束条件整节、字体配置、
       st.plotly_chart）根本没进 LLM 视野。"输出完整内容"对它而言
       就是**照它看到的那部分补全** ⇒ 第二稿真的缺了章节。
       ⇒ 这是"变体永远生不出来"的当前真凶：整个自演化回路
         （5a 记账 → 5b 合并）到今天为止**一个真机产出的 viz 变体都没有**。

    ⚠ 判据分界：修复模式的原文是**待修产物**，不是参考资料。
      截断参考资料只是少点上下文；截断待修产物等于篡改输入。
      超长就该如实放弃（`_fix_abandoned`），不能悄悄砍一刀。
    """
    print("\n=== L2 skill_gen 修复回路（不截断待修产物） ===")

    # ① ★ 静态：修复分支里 `original_content=` 的实参不能带切片。
    #    防的是"下次有人为了省 token 又加回来"，而那个改动
    #    **不会让任何用例变红**（后果要跑真机三轮才看得出来）。
    #    ⚠ 第一版只查 `state["skill_draft"][:N]` 这一种写法 —— 我把待修原文
    #      提成局部变量 `_orig` 之后，`_orig[:3000]` 就绕过去了（实测：
    #      把代码改回截断版，这条**照样 PASS**，只有 ⑤ 那条端到端变红）。
    #      ⇒ 判据要盯**"喂给 prompt 的那个实参"**，而不是某一种取值写法。
    #      这就是"判据凭想象写"的老毛病 —— 断言必须对着"改回旧行为"验一遍。
    try:
        import ast as _ast
        from pathlib import Path
        _src = Path("v3/agents/skill_gen_agent.py").read_text(encoding="utf-8")
        _tree = _ast.parse(_src)
        _bad = []
        for _n in _ast.walk(_tree):
            if not isinstance(_n, _ast.Call):
                continue
            for _kw in _n.keywords:
                if _kw.arg != "original_content":
                    continue
                # ★★ 2026-09-10 收紧：**任何**切片都算违规，不再按变量名区分。
                #   原判据只禁修复分支（`_orig` / `state["skill_draft"]`），
                #   放行 upgrade 分支的 `original_content[:3000]`，理由写的是
                #   "upgrade 喂的是参考资料"—— 那个理由不成立：
                #   `_UPGRADE_SYSTEM_PROMPT` 要求"完整保留原章节""输出完整 .md"，
                #   所以那份原文是**要被整体改写并原样输出的产物**，不是资料。
                #   实测 viz_sankey(3972字) 在 3000 处会丢 `## 约束条件`
                #   —— REQUIRED_SECTIONS 之一 ⇒ 首稿必然缺章节 ⇒ 直落 B11 那个
                #   "修复回路自造失败"的坑（三轮报不同的错、字符数在掉）。
                #   ⇒ 两个分支同一条判据：喂给 prompt 的待改产物一律不许截断，
                #     超长就 `_fix_abandoned` 如实放弃（铁律 13 + 16）。
                if (isinstance(_kw.value, _ast.Subscript)
                        and isinstance(_kw.value.slice, _ast.Slice)):
                    _bad.append(f"line {_kw.value.lineno}: original_content 实参被切片")
        ok = not _bad
        _record("L2", "★两个分支都不截断待改原文（修复+upgrade，截断=篡改输入）", ok,
                f"发现: {_bad}" if _bad else "original_content 实参无切片")
    except Exception as e:
        _record("L2", "★两个分支都不截断待改原文（修复+upgrade，截断=篡改输入）",
                False, repr(e))

    # ①b ★ upgrade 分支超长时走"如实放弃"（与修复分支同一处置）。
    #    只删切片不够 —— 不加上限的话超长原文会整份喂给 LLM，
    #    换成另一种失败方式（上下文溢出 / 天价调用）。
    #    判据盯**真实基座**：现有 8 个 viz 基座必须都在上限之内，
    #    否则这条上限本身就是个会误伤正常路径的假判据（铁律 1）。
    try:
        from pathlib import Path
        import v3.agents.skill_gen_agent as _SG
        _oversized = [p.name for p in Path("v3/skills").glob("viz_*.md")
                      if len(p.read_text(encoding="utf-8")) > _SG._MAX_FIX_INPUT]
        _src = Path("v3/agents/skill_gen_agent.py").read_text(encoding="utf-8")
        # upgrade 分支（从 trigger_source == "upgrade" 到 elif 修复模式）内要有
        # 上限判定 + _fix_abandoned
        _up = _src[_src.index('if state.get("trigger_source") == "upgrade"'):]
        _up = _up[:_up.index("        # 修复模式 vs 首次生成")]
        ok = ("_MAX_FIX_INPUT" in _up and "_fix_abandoned" in _up
              and not _oversized)
        _record("L2", "upgrade 分支超长如实放弃，且 8 个真实基座都未被误伤", ok,
                f"超限基座={_oversized}" if _oversized
                else ("upgrade 分支有上限+放弃标记" if ok else "upgrade 分支缺上限或放弃标记"))
    except Exception as e:
        _record("L2", "upgrade 分支超长如实放弃，且 8 个真实基座都未被误伤",
                False, repr(e))

    # ② 超长草稿走"如实放弃"，不走截断
    try:
        from pathlib import Path
        _src = Path("v3/agents/skill_gen_agent.py").read_text(encoding="utf-8")
        ok = ("_MAX_FIX_INPUT" in _src and "_fix_abandoned" in _src
              # ★ 必须在 State schema 里声明，否则路由永远读不到（LangGraph 老坑）
              and re.search(r"^\s+_fix_abandoned:\s*bool", _src, re.MULTILINE))
        _record("L2", "超长草稿如实放弃修复且 _fix_abandoned 已声明进 State", bool(ok),
                "有上限常量 + 标记 + schema 声明" if ok else "缺其中之一")
    except Exception as e:
        _record("L2", "超长草稿如实放弃修复且 _fix_abandoned 已声明进 State",
                False, repr(e))

    # ③ 放弃修复后路由不再回 gen（否则拿同一份草稿重验、报同样的错、白烧两轮）
    try:
        from pathlib import Path
        _src = Path("v3/agents/skill_gen_agent.py").read_text(encoding="utf-8")
        _fn = _src[_src.index("def validate_router("):]
        _fn = _fn[:_fn.index("\n    # ---- 构建子图")]
        _i_ab = _fn.find("_fix_abandoned")
        _i_retry = _fn.find('retry_count"')
        ok = 0 <= _i_ab < _i_retry and "give_up" in _fn
        _record("L2", "_fix_abandoned 的判定排在 retry 计数之前", ok,
                f"abandoned@{_i_ab} retry@{_i_retry}")
    except Exception as e:
        _record("L2", "_fix_abandoned 的判定排在 retry 计数之前", False, repr(e))

    # ④ ★ 放弃时的日志要写出**末轮错误** —— 三轮报不同的错时，
    #    只说"重试超限"会让人以为是同一个问题改不好（真机就误判了一次）
    try:
        from pathlib import Path
        _src = Path("v3/agents/skill_gen_agent.py").read_text(encoding="utf-8")
        _fn = _src[_src.index("def validate_router("):]
        _fn = _fn[:_fn.index("\n    # ---- 构建子图")]
        ok = "重试超限" in _fn and "errors[:3]" in _fn
        _record("L2", "放弃生成时日志带末轮错误（区分'错误在换'与'改不对'）", ok,
                "已带 errors" if ok else "只写了'重试超限'")
    except Exception as e:
        _record("L2", "放弃生成时日志带末轮错误（区分'错误在换'与'改不对'）",
                False, repr(e))

    # ⑤ ★★ 端到端：真机那份 7053 字符首稿的**结构**（长文 + 章节在后半段），
    #    截断喂修复必然丢章节。这条不打 LLM，只验"喂进去的原文完不完整"。
    #    ⇒ 这才是判据的正脸：bug 在**输入**上，不在 LLM 上。
    try:
        import v3.agents.skill_gen_agent as SG
        _seen: dict = {}

        class _FakeLLM:
            def __init__(self, *a, **k):
                pass

            def invoke(self, messages):
                _seen["system"] = messages[0].content
                _seen["human"] = messages[-1].content

                class _R:
                    content = ("# t\n## 描述\nd\n## 参考案例\n"
                               "```python\nprint(1)\n```\n## 约束条件\nc\n")
                return _R()

            def with_structured_output(self, *a, **k):
                return self

        # 造一份"章节在 3000 字之后"的草稿 —— 与真机首稿（7053 字符）同形
        _draft = ("# viz_correlation_v2\n## 描述\n" + ("说明文字。" * 700)
                  + "\n## 参考案例\n```python\nimport plotly.express as px\n"
                    "fig = px.scatter(df, x='交易金额', y='交易余额')\n"
                    "fig.update_layout(font=dict(family='SimHei'))\n"
                    "st.plotly_chart(fig, use_container_width=True)\n"
                    "print('ok')\n```\n## 约束条件\n必须两列数值。\n")
        assert len(_draft) > 3000 and _draft.index("## 约束条件") > 3000

        # gen_llm 是闭包里 new 出来的 ChatOpenAI，所以打桩打**类**；
        # writer 也要打，节点内部用 get_stream_writer（图外调用会抛）。
        _o_chat, _o_w = SG.ChatOpenAI, SG.get_stream_writer
        try:
            SG.ChatOpenAI = _FakeLLM
            SG.get_stream_writer = lambda: (lambda e: None)
            _sub = SG.create_skill_gen_subgraph("http://stub", "stub-key")
            _gen = _sub.nodes["gen"].bound.func      # 闭包本体
            _gen({"skill_name": "viz_correlation_v2", "skill_draft": _draft,
                  "validation_errors": ["参考案例无法真实渲染（dry_run）: x"],
                  "trigger_source": "upgrade"})
        finally:
            SG.ChatOpenAI, SG.get_stream_writer = _o_chat, _o_w

        _h = _seen.get("human", "")
        _has = {"约束条件": "## 约束条件" in _h,
                "plotly": "st.plotly_chart" in _h,
                "字体": "SimHei" in _h}
        ok = all(_has.values())
        _record("L2", "★★修复 prompt 里含草稿的后半段（约束条件/plotly/字体）", ok,
                f"prompt {len(_h)} 字符 {_has}")
    except Exception as e:
        _record("L2", "★★修复 prompt 里含草稿的后半段（约束条件/plotly/字体）",
                False, repr(e))

    # ⑥ 修复 prompt 必须**逐条列出**校验器的硬性要求。
    #    原 prompt 只说"修复报告的错误 / 保持结构不变"，而 LLM **看不到校验器** ——
    #    它不知道"必须有 st.plotly_chart / SimHei / print("，只能靠猜。
    #    ⇒ 通用教训：拿判据打回 LLM 时，判据本身要进 prompt。
    #      否则每轮都在赌它猜中我们没说的规则。
    try:
        import v3.agents.skill_gen_agent as SG
        _p = SG._FIX_SYSTEM_PROMPT
        _miss = [k for k in ("st.plotly_chart", "SimHei", "print(",
                             "## 约束条件", "## 描述", "## 参考案例")
                 if k not in _p]
        ok = not _miss
        _record("L2", "修复 prompt 写明校验器的硬性要求（别让 LLM 猜判据）", ok,
                f"缺 {_miss}" if _miss else "六项齐全")
    except Exception as e:
        _record("L2", "修复 prompt 写明校验器的硬性要求（别让 LLM 猜判据）",
                False, repr(e))

    # ⑦ ★ dry_run 的"空选择"假失败：真机首稿唯一的失败原因。
    #    `交易余额` 当时不在 _NUM_KWS 里 → 猜成分类 → select_dtypes 只剩 1 列 →
    #    `index 0 is out of bounds` → 判 skill 有问题 → 打回（纯假失败）。
    try:
        from v3.tools.skill_dry_run import (_looks_like_fixture_mismatch,
                                           _guess_kind)
        _err = "index 0 is out of bounds for axis 0 with size 0"
        _code = "num_df = df.select_dtypes(include=[np.number])\nc = num_df.columns[0]"
        _fixture_short = _looks_like_fixture_mismatch(
            _err, {"交易金额": "number", "交易余额": "category"}, _code)
        # 反面：数值列够了还报空选择 → 是 skill 自己没做空判断，不能放过
        _real_bug = _looks_like_fixture_mismatch(
            _err, {"a": "number", "b": "number", "c": "number"}, _code)
        ok = _fixture_short and not _real_bug and _guess_kind("交易余额") == "number"
        _record("L2", "★空选择报错按'合成数据够不够'分真假（不只看报错长相）", ok,
                f"数值列不足→放过={_fixture_short} 数值列够→仍判错={_real_bug} "
                f"余额猜类型={_guess_kind('交易余额')}")
        # 2026-09-22 真机：生成稿引用「手续费」，词表没有「费」→ object + nlargest
        # 被当成 skill 错误整份打回。类型猜错必须按假失败放行。
        _fee_kind = _guess_kind("手续费")
        _nlargest_err = "Column '手续费' has dtype object, cannot use method 'nlargest' with this dtype"
        _nlargest_mismatch = _looks_like_fixture_mismatch(
            _nlargest_err, {"手续费": "category", "交易金额": "number"},
            "df.nlargest(10, '手续费')")
        _record("L2", "★「费」猜成数值；nlargest+object 按合成数据假失败放行",
                _fee_kind == "number" and _nlargest_mismatch,
                f"手续费={_fee_kind} nlargest放过={_nlargest_mismatch}")
        from v3.tools.skill_dry_run import build_synthetic_xlsx
        import tempfile, os
        _td = tempfile.mkdtemp(prefix="dryrun_sign_")
        try:
            kinds = build_synthetic_xlsx(
                ["交易金额", "交易余额", "利润"], os.path.join(_td, "t.xlsx"))
            import pandas as pd
            df = pd.read_excel(os.path.join(_td, "t.xlsx"))
            amt_ok = (df["交易金额"] >= 0).all() and (df["交易余额"] >= 0).all()
            profit_has_neg = (df["利润"] < 0).any()
            size_err = (
                "Invalid element(s) received for the 'size' property of scatter.marker\n"
                "The 'size' property is a number and may be specified as:\n"
                "  - An int or float in the interval [0, inf]"
            )
            size_mismatch = _looks_like_fixture_mismatch(
                size_err, kinds, "px.scatter(df, x='交易金额', y='交易余额', size='交易金额')")
            _record("L2", "★金额/余额非负；利润可负；size 负数报错按夹具假失败放行",
                    amt_ok and profit_has_neg and size_mismatch,
                    f"金额min={df['交易金额'].min()} 利润min={df['利润'].min()} "
                    f"size放过={size_mismatch}")
        finally:
            import shutil
            shutil.rmtree(_td, ignore_errors=True)
    except Exception as e:
        _record("L2", "★空选择报错按'合成数据够不够'分真假（不只看报错长相）",
                False, repr(e))

    # ⑧ 元测试：8 个基座在**新词表**下仍全部自过校验器。
    #    ⚠ 改 _NUM_KWS 是改造数据的判据，可能连带影响别的基座 ——
    #      "修好一个、弄坏一个"在这里发生过（8-20 那次占位符判据）。
    try:
        import glob
        import os
        from v3.agents.skill_gen_agent import _validate_skill_md
        _bad = []
        for _f in sorted(glob.glob("v3/skills/viz_*.md")):
            _errs = _validate_skill_md(
                open(_f, encoding="utf-8").read(), os.path.basename(_f)[:-3])
            if _errs:
                _bad.append(f"{os.path.basename(_f)}: {_errs[:1]}")
        ok = not _bad
        _record("L2", "★元测试：扩 _NUM_KWS 后 8 个基座仍全部自过校验器", ok,
                f"失败 {_bad}" if _bad else "8/8")
    except Exception as e:
        _record("L2", "★元测试：扩 _NUM_KWS 后 8 个基座仍全部自过校验器",
                False, repr(e))


def layer2_lesson_filename_unique():
    """B9：全仓"时间戳当唯一文件名"排查（2026-09-04）。

    ★ 为什么要单独一层：⑭b 只证明了 **analysis 那一处**修好了，
      而 B1 那次照出的是一个**类**的问题 —— 另外两处写侧当时都还带着同样的病：
        · script_memory  `script_{%Y%m%d_%H%M%S}_{tid8}_{i}.json`
        · mining_memory  `ann_{tid12}_{%H%M%S}.json`（连日期都没带）
      修好一处、另两处继续静默丢数据，症状与修之前**完全一样**（少了一条，
      不报错），只是换了个子系统 —— 这正是"修措辞不修类"的老毛病（同 B10）。
    ⇒ 现在三处统一走 `lesson_meta.write_lesson`，判据只在一个地方。
    """
    print("\n=== L2 教训文件名唯一性（B9，三处写侧统一） ===")

    # ① 公共函数本身：同一"秒"内连写 N 条，N 条内容全在（不互相覆盖）。
    #    ★ 2026-09-13 落盘改成 `<intent>/<schema_fp>.jsonl` 追加写之后，
    #      "不覆盖"的载体从"文件名唯一"变成"append 追加行" —— 断言跟着改形态，
    #      但**问的是同一件事**：写进去的 N 条内容一条都不能少。
    #      ⚠ 这里刻意让 5 条互不相同（lesson 正文不同 → 判重键不同）：
    #        全一样的话会被判重合并成 1 行 count=5，那测的是判重、不是覆盖。
    try:
        import json
        import shutil as _sh
        import tempfile
        from pathlib import Path

        from v3.tools.lesson_meta import write_lesson
        _tmp = Path(tempfile.mkdtemp(prefix="lesson_uniq_"))
        try:
            for i in range(5):
                write_lesson(_tmp, "p", {"intent": "script", "skill": "s",
                                         "stage": "st", "lesson": f"教训 {i}",
                                         "i": i})
            _lines = [json.loads(l)
                      for f in sorted(_tmp.rglob("*.jsonl"))
                      for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
            _vals = sorted(r["i"] for r in _lines)
            ok = len(_lines) == 5 and _vals == [0, 1, 2, 3, 4]
            _record("L2", "write_lesson 连写 5 条不覆盖（内容也都在）", ok,
                    f"落盘 {len(_lines)} 行 值={_vals}")
        finally:
            _sh.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _record("L2", "write_lesson 连写 5 条不覆盖（内容也都在）", False, repr(e))

    # ①c ★ 判重：同一个坑连写 3 次 → 1 行 count=3（不是 3 行）。
    #     与 ① 是一对：① 管"不同的教训不能互相覆盖"，
    #     这条管"相同的教训不该各占一行"（否则注入时白占 limit 额度）。
    try:
        import json
        import shutil as _sh
        import tempfile
        from pathlib import Path

        from v3.tools.lesson_meta import write_lesson
        _tmp = Path(tempfile.mkdtemp(prefix="lesson_dedupe_"))
        try:
            _same = {"intent": "analysis", "skill": "viz_correlation",
                     "stage": "chart_unrealizable", "chart_type": "scatter",
                     "x_column": "月收入", "y_column": "信用评分",
                     "lesson": "不要用 月收入 画散点"}
            for _ in range(3):
                write_lesson(_tmp, "p", dict(_same))
            _lines = [json.loads(l)
                      for f in sorted(_tmp.rglob("*.jsonl"))
                      for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
            ok = (len(_lines) == 1 and _lines[0].get("count") == 3
                  and _lines[0].get("first_seen") and _lines[0].get("last_seen"))
            _record("L2", "★同一个坑连写 3 次 → 1 行 count=3（判重生效）", ok,
                    f"{len(_lines)} 行 count={_lines[0].get('count') if _lines else '-'}")
        finally:
            _sh.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _record("L2", "★同一个坑连写 3 次 → 1 行 count=3（判重生效）", False, repr(e))

    # ①b 时钟完全冻住也不能丢内容 —— ⑭b 靠"真的写得快"复现，那是运气；
    #     这条把 datetime.now 打成常量，**逼出**纯靠时间戳必然失败的局面。
    #     ★ 这才是判据的正脸：不丢内容必须由落盘机制保证，不依赖时钟精度。
    #     ★ 改 JSONL 追加之后这条**结构性地成立**（append 不可能覆盖），
    #       但断言要留着：它守的是"下一个人别又改回按时间戳拼文件名"。
    try:
        import json
        import shutil as _sh
        import tempfile
        from pathlib import Path

        import v3.tools.lesson_meta as _LM
        _tmp = Path(tempfile.mkdtemp(prefix="lesson_frozen_"))
        _orig_dt = _LM.datetime
        try:
            class _FrozenDT:
                @staticmethod
                def now():
                    return _orig_dt(2026, 9, 4, 12, 0, 0, 500000)
            _LM.datetime = _FrozenDT
            for i in range(4):
                _LM.write_lesson(_tmp, "frozen", {"intent": "script", "skill": "s",
                                                  "stage": "st",
                                                  "lesson": f"教训 {i}", "i": i})
            _lines = [json.loads(l)
                      for f in sorted(_tmp.rglob("*.jsonl"))
                      for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
            ok = len(_lines) == 4 and sorted(r["i"] for r in _lines) == [0, 1, 2, 3]
            _record("L2", "★时钟冻住（now 恒定）时仍不丢内容 —— 不靠时钟", ok,
                    f"写 4 条落盘 {len(_lines)} 行")
        finally:
            _LM.datetime = _orig_dt          # ⚠ 铁律 8：打桩必须还原
            _sh.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _record("L2", "★时钟冻住（now 恒定）时仍不丢内容 —— 不靠时钟",
                False, repr(e))

    # ② 目录不存在时 write_lesson 自己建（三处调用方原本各自 makedirs，
    #    统一后若忘了建目录会变成"教训一条都没写、只有一行 warning"）
    try:
        import shutil as _sh
        import tempfile
        from pathlib import Path

        from v3.tools.lesson_meta import write_lesson
        _tmp = Path(tempfile.mkdtemp(prefix="lesson_mkdir_"))
        try:
            _deep = _tmp / "a" / "b" / "lessons"
            _p = write_lesson(_deep, "x", {"intent": "script", "skill": "s",
                                           "lesson": "教训", "k": 1})
            # ★ 现在多一级 <intent>/ 子目录，所以 parent 是 _deep/"script"
            #   而不是 _deep 本身。整条链（含 intent 桶）都要自建，
            #   缺任一级的表现都是"教训一条没写、只有一行 warning"。
            ok = _p.exists() and _p.parent == _deep / "script"
            _record("L2", "write_lesson 自建缺失目录（含 <intent>/ 那一级）", ok,
                    f"→ {_p.parent.name}/{_p.name}")
        finally:
            _sh.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _record("L2", "write_lesson 自建缺失目录", False, repr(e))

    # ③ ★ 静态：三处写侧都不再自己拼时间戳文件名。
    #    没有这条，下一个人加第四处写侧时会照旧 `strftime` 拼一个，
    #    而那**不会有任何测试变红** —— 覆盖是静默的。
    try:
        import ast as _ast
        from pathlib import Path
        _targets = {
            "v3/analysis_agents/graph/analysis_gen_code_subagent.py": "analysis",
            "v3/script_agents/agents/script_memory.py": "script",
            "v3/ann_agents/agents/mining_memory.py": "mining",
        }
        _bad: list[str] = []
        _uses: list[str] = []
        for _f, _who in _targets.items():
            _src = Path(_f).read_text(encoding="utf-8")
            # 只看代码，注释里提历史文件名是**刻意保留**的（讲清为什么改）
            _tree = _ast.parse(_src)
            _has_write = any(
                isinstance(n, _ast.Call) and getattr(n.func, "id", "") == "write_lesson"
                for n in _ast.walk(_tree))
            _stamp_fmts = [
                n.args[0].value for n in _ast.walk(_tree)
                if isinstance(n, _ast.Call)
                and getattr(n.func, "attr", "") == "strftime"
                and n.args and isinstance(n.args[0], _ast.Constant)
                and isinstance(n.args[0].value, str)
            ]
            # `%Y-%m-%d %H:%M:%S` 这类是**字段值**（created_at/at），不是文件名；
            # 带下划线拼接或纯 %H%M%S 的才是历史上用来当身份的那种
            _idlike = [f for f in _stamp_fmts
                       if ("_" in f and ":" not in f) or f == "%H%M%S"]
            if not _has_write:
                _bad.append(f"{_who}:没走 write_lesson")
            if _idlike:
                _bad.append(f"{_who}:仍在拼时间戳文件名 {_idlike}")
            _uses.append(_who)
        ok = not _bad
        _record("L2", "★三处教训写侧统一走 write_lesson、不自拼时间戳文件名", ok,
                "; ".join(_bad) if _bad else f"已统一: {_uses}")
    except Exception as e:
        _record("L2", "★三处教训写侧统一走 write_lesson、不自拼时间戳文件名",
                False, repr(e))

    # ④ 读侧仍读得出来：换了文件名格式，get_lessons_for_stage 的匹配键是
    #    record["skill"] 而非文件名 —— 这条钉住"改名没打断读回路"。
    try:
        import shutil as _sh
        import tempfile
        from pathlib import Path

        import v3.agents.memory_agent as _MA
        from v3.tools.lesson_meta import write_lesson
        _tmp = Path(tempfile.mkdtemp(prefix="lesson_read_"))
        _orig = _MA.LESSONS_DIR
        try:
            _MA.LESSONS_DIR = _tmp / "lessons"
            for i in range(3):
                write_lesson(_MA.LESSONS_DIR, "whatever",
                             {"skill": "stage_x", "lesson": f"L{i}"})
            _got = _MA.get_lessons_for_stage("stage_x")
            ok = len(_got) == 3
            _record("L2", "文件名换格式后读侧照样读全（匹配键是 skill 不是文件名）",
                    ok, f"读回 {len(_got)} 条")
        finally:
            _MA.LESSONS_DIR = _orig
            _sh.rmtree(_tmp, ignore_errors=True)
    except Exception as e:
        _record("L2", "文件名换格式后读侧照样读全（匹配键是 skill 不是文件名）",
                False, repr(e))


def layer2_llm_numeric_coerce():
    """结构化输出的数值字段兜底（tools/llm_coerce.py）—— 2026-09-01 真机 22ea00cd。

    ★ 这一组的重点是**把它当一类 bug 而不是一处 bug**。
      真机上 deepseek 给 `ReviewVerdictModel.score` 返回 8.5 → pydantic 拒收 →
      with_structured_output **整个抛异常** → 评审降级 target=accept →
      评分/分派/skill 升级一次都没执行，连第 5 步的试用记账都断了。
      而这已经是同一个坑的第二种形态（第一种是 8-19 的 strengths/issues
      str→list）—— 上次只补了那两个字段，没把"凡暴露给 LLM 的字段
      都要按邻近类型兜"当成通则。
      ⇒ 所以主判据是**遍历所有结构化输出模型的数值字段**，
        逐个喂 float/字符串/None，断言一个都不抛异常。
        新加模型时漏了兜底，这条会立刻失败 —— 同"8 个基座必须自过校验器"
        那个元测试的形态。
    """
    print("\n=== L2 结构化输出数值字段兜底（llm_coerce）===")

    # ① 取整方向：必须 floor，不能四舍五入
    try:
        from v3.tools.llm_coerce import coerce_float, coerce_int, coerce_int_list
        # ★ 8.5→8 而非 9：门槛是"≥9 才通过"，四舍五入会把"有瑕疵"抬成
        #   "近乎完美"、直接翻转结论。取整方向必须朝更保守那侧。
        ok = (coerce_int(8.5) == 8 and coerce_int(8.9) == 8
              and coerce_int(9.0) == 9 and coerce_int(-8.5) == -9)
        _record("L2", "coerce_int 向下取整（8.5→8，不四舍五入成 9）", ok,
                f"8.5→{coerce_int(8.5)}, 8.9→{coerce_int(8.9)}")
    except Exception as e:
        _record("L2", "coerce_int 向下取整（8.5→8，不四舍五入成 9）", False, repr(e))

    # ② 各种脏输入
    try:
        from v3.tools.llm_coerce import coerce_float, coerce_int, coerce_int_list
        cases = [
            (coerce_int("8"), 8), (coerce_int("8分"), 8), (coerce_int(" 9 "), 9),
            (coerce_int(True), 1), (coerce_int(None, default=0), 0),
            (coerce_int("没有数字", default=0), 0),
            (coerce_float(8), 8.0), (coerce_float("0.85"), 0.85),
            (coerce_float(None, default=0.0), 0.0),
            (coerce_int_list([128.0, 256]), [128, 256]),
            (coerce_int_list("128, 256, 128"), [128, 256, 128]),
            (coerce_int_list(None), []),
        ]
        bad = [(got, want) for got, want in cases if got != want]
        _record("L2", "coerce_* 覆盖 float/字符串/带单位/None/bool", not bad, str(bad[:3]))
    except Exception as e:
        _record("L2", "coerce_* 覆盖 float/字符串/带单位/None/bool", False, repr(e))

    # ③★ 百分号必须折算：类型对了但值错 100 倍，比抛异常更危险
    try:
        from v3.tools.llm_coerce import coerce_float
        # confidence 描述是"0~1"，模型给 "85%" 时裸取数字得 85.0 ——
        # 阈值 0.6 会让任何判断都"高置信"通过，且**不会报错**。
        ok = (coerce_float("85%") == 0.85 and coerce_float("0.85") == 0.85
              and coerce_float("85") == 85.0)
        _record("L2", "coerce_float 折算百分号（85%→0.85，不是 85.0）", ok,
                f"85%→{coerce_float('85%')}, 85→{coerce_float('85')}")
    except Exception as e:
        _record("L2", "coerce_float 折算百分号（85%→0.85，不是 85.0）", False, repr(e))

    # ④ 真机原样复现：score=8.5 必须能构造出模型且保留小数、门槛判定正确
    try:
        from v3.analysis_agents.agents.review_expert import ReviewVerdictModel
        m = ReviewVerdictModel(passed=True, score=8.5, strengths=[], issues=[],
                               target="accept", reason="r", suggestion="s")
        # 保留 8.5：门槛 9 → 不通过，门槛 8.5 → 通过
        ok = m.score == 8.5 and (m.score >= 9) is False and (m.score >= 8.5) is True
        _record("L2", "★真机复现 score=8.5 不再让评审整轮作废", ok, f"score={m.score}")
    except Exception as e:
        _record("L2", "★真机复现 score=8.5 不再让评审整轮作废", False, repr(e))

    # ⑤★★ 元测试：遍历**所有**结构化输出模型的数值字段，逐个喂脏值。
    #     这条是治根的 —— 新加模型/新加字段漏了兜底会立刻失败。
    try:
        from pydantic import BaseModel

        from v3.analysis_agents.agents.multimodal_review import ComparisonResultModel
        from v3.analysis_agents.agents.review_expert import ReviewVerdictModel
        from v3.agents.router_agent import RouteDecision
        from v3.ann_agents.agents.mining_insight_agent import MiningInsightModel
        from v3.ann_agents.agents.mining_planning_agent import TrainingPlanModel

        MODELS = [ReviewVerdictModel, ComparisonResultModel, RouteDecision,
                  MiningInsightModel, TrainingPlanModel]

        def _minimal(model: type[BaseModel]) -> dict:
            """按注解造一份最小入参。数值字段先给合法值，随后逐个替换成脏值。

            ⚠ 这个造参器**做不到对每个模型都合法**（比如
              `chart_comparisons: list[ChartComparisonModel]` 需要嵌套模型实例）。
              所以下面必须按 pydantic 的 `loc` **精确判定是不是被测字段报的错** ——
              第一版没这么做，于是嵌套字段的非法值让**每一组都抛 ValidationError**，
              而错误被记到了当时正在替换的那个数值字段名下 → 一条假失败，
              且真漏兜底时也分不清原因。又一次"判据凭想象"。
            """
            out = {}
            for name, f in model.model_fields.items():
                ann = str(f.annotation)
                if "list" in ann:
                    out[name] = [1] if "int" in ann else []
                elif "bool" in ann:
                    out[name] = True
                elif "int" in ann or "float" in ann:
                    out[name] = 1
                else:
                    out[name] = "x"
            return out

        DIRTY = [8.5, "8", None, "8分"]
        checked, failures, fixture_gaps = 0, [], set()
        for model in MODELS:
            for name, f in model.model_fields.items():
                ann = str(f.annotation)
                is_num = (("int" in ann or "float" in ann) and "list" not in ann
                          and "bool" not in ann)
                is_numlist = "list" in ann and "int" in ann
                if not (is_num or is_numlist):
                    continue
                dirties = DIRTY + (["128, 256"] if is_numlist else [])
                for dirty in dirties:
                    kw = _minimal(model)
                    kw[name] = ([dirty] if (is_numlist and not isinstance(dirty, str))
                                else dirty)
                    checked += 1
                    try:
                        model(**kw)
                    except Exception as e:  # noqa: BLE001
                        locs = {err.get("loc", (None,))[0]
                                for err in getattr(e, "errors", lambda: [])()}
                        if name in locs:
                            # 被测字段自己报的错 → 真的漏了兜底
                            failures.append(f"{model.__name__}.{name}={dirty!r}")
                        else:
                            # 别的字段报错 = 我的造参器不够用，记下来但不算失败
                            fixture_gaps.add(f"{model.__name__}:{sorted(locs)}")
        ok = not failures and checked > 0
        _record("L2", "★元测试：全部结构化模型的数值字段都不会因脏值抛异常", ok,
                f"检查 {checked} 组"
                + (f"，漏兜底 {failures[:3]}" if failures else "")
                + (f"（造参器覆盖不到: {sorted(fixture_gaps)[:2]}）"
                   if fixture_gaps else ""))
    except Exception as e:
        _record("L2", "★元测试：全部结构化模型的数值字段都不会因脏值抛异常",
                False, repr(e))

    # ⑥ 兜底不该把**真错误**也吞掉：认不出的类型仍应交给 pydantic
    try:
        from v3.tools.llm_coerce import coerce_int
        # dict 不是"邻近类型"，不该被硬掰成数字（那会掩盖真实的 schema 问题）
        ok = coerce_int({"a": 1}) == {"a": 1}
        _record("L2", "认不出的类型原样透传（不掩盖真实 schema 错误）", ok)
    except Exception as e:
        _record("L2", "认不出的类型原样透传（不掩盖真实 schema 错误）", False, repr(e))

    # ⑦ n_classes 的 default 必须是 None 而非 0（回归任务 None 是合法值）
    try:
        from v3.ann_agents.agents.mining_insight_agent import MiningInsightModel
        kw = dict(can_model=True, task_type="regression", target_column="y",
                  numeric_features=["a"], categorical_features=[], n_classes=None,
                  is_imbalanced=False, has_null_issue=False,
                  needs_preprocessing=False, block_reason="", notes="")
        m = MiningInsightModel(**kw)
        # 0 类会让分类分支拿到荒谬的输出维度，必须保持 None
        ok = m.n_classes is None
        _record("L2", "n_classes 脏值兜底保持 None（0 类会毁掉输出层维度）", ok,
                f"n_classes={m.n_classes}")
    except Exception as e:
        _record("L2", "n_classes 脏值兜底保持 None（0 类会毁掉输出层维度）", False, repr(e))


def layer2_give_up_accounting():
    """放弃的图必须进 chart_results（2026-09-03 真机 8330fe33 照出来的分母 bug）。

    真机上 chart_06 连撞三次上游断连后被放弃，日志打出 `成功图表 5/5` ——
    **分母也少了一个**。"6 张丢了 1 张"和"本来就规划了 5 张"在日志里
    长得一模一样（`ok/len(chart_results)` 是个自洽的谎），这是铁律 3 的形态。

    ★ 连带损失比日志难看严重得多：`compute_chart_metrics` 的覆盖率/图型分布
      按 chart_results 算 → 少一条等于那张图从没被规划过 → **读数偏乐观** →
      第 5 步的合并门槛比的正是这些读数 ⇒ **"丢图"会被读成"这轮没问题"**。
    """
    print("\n=== L2 放弃图表的记账（分母 bug） ===")
    import v3.analysis_agents.graph.analysis_gen_code_subagent as GC

    _orig_writer = GC.get_stream_writer
    try:
        GC.get_stream_writer = lambda: (lambda e: None)

        class _FakeSB:
            def run_code(self, c):
                raise AssertionError("本层不该执行沙箱代码")

        sub = GC.create_analysis_subgraph(_FakeSB(), "http://x", "k", "m")

        # ① 图表项放弃 → 追加一条 success=False / unrealizable=False 的记录
        try:
            node = sub.nodes["give_up"]
            layout = {"charts": [
                {"chart_id": "chart_01", "chart_type": "line_chart", "title": "t1",
                 "skill_hint": "viz_trend"},
                {"chart_id": "chart_02", "chart_type": "bar_chart", "title": "t2",
                 "skill_hint": "viz_category"}]}
            st = {"layout_plan": layout, "data_profile": {},
                  # _work_list 前置 4 项（loading/cleaning/stats/frame），
                  # 所以第 2 张图的 current_chart_index 是 6 —— 这里取真实工作序列
                  "current_chart_index": 0, "chart_results": [
                      {"chart_id": "chart_01", "success": True, "unrealizable": False}],
                  "check_errors": ["Connection error."]}
            items = GC._work_list(st)
            _i = next(i for i, it in enumerate(items)
                      if it["kind"] == "chart" and it["chart"]["chart_id"] == "chart_02")
            st["current_chart_index"] = _i + 1
            out = node.invoke(st)
            cr = out.get("chart_results", [])
            _bad = [c for c in cr if c["chart_id"] == "chart_02"]
            ok = (len(cr) == 2 and len(_bad) == 1
                  and _bad[0]["success"] is False
                  # ★ unrealizable 必须是 False：那个字段的含义是"合理地决定不画"，
                  #   跟"想画但没画成"是两件事，混成一个标志评审就分不清
                  and _bad[0]["unrealizable"] is False
                  and "Connection error" in _bad[0]["reason"]
                  and out.get("check_errors") == [])
            _ok_n = len([c for c in cr if c.get("success")])
            _record("L2", "★放弃的图进 chart_results（分母不再少一个）", ok,
                    f"日志将打 成功图表 {_ok_n}/{len(cr)}（修好前是 1/1）")
        except Exception as e:
            _record("L2", "★放弃的图进 chart_results（分母不再少一个）", False, repr(e))

        # ② 前置技能（非 chart）放弃 → **不进** chart_results
        #    那是"每张图的结果"，不是"每个阶段的结果"；混进去会让分母凭空变大。
        try:
            node = sub.nodes["give_up"]
            st = {"layout_plan": {"charts": []}, "data_profile": {},
                  "current_chart_index": 1, "chart_results": [],
                  "check_errors": ["语法错误"], "current_stage": "data_loading"}
            out = node.invoke(st)
            ok = "chart_results" not in out and out.get("check_errors") == []
            _record("L2", "前置技能放弃不进 chart_results（分母不凭空变大）", ok,
                    f"返回键={sorted(out)}")
        except Exception as e:
            _record("L2", "前置技能放弃不进 chart_results（分母不凭空变大）", False, repr(e))

        # ③ 三条 give_up 边的接法：syntax_check / collect_exec 走新节点，
        #    visual_review **不走** —— 那是"修不动了但图在"，chart_results 里
        #    已有 success=True 的记录，再追加一条会**重复计数**。
        try:
            import inspect
            import re as _re
            src = inspect.getsource(GC)
            code = "\n".join(ln for ln in src.splitlines()
                             if not ln.strip().startswith("#"))

            def _targets(node_name):
                m = _re.search(rf'add_conditional_edges\("{node_name}".*?\}}\)', code, _re.S)
                return m.group(0) if m else ""
            _syn = '"give_up": "give_up"' in _targets("syntax_check")
            _col = '"give_up": "give_up"' in _targets("collect_exec")
            _vis = '"give_up": "chart_router"' in _targets("visual_review")
            ok = _syn and _col and _vis
            _record("L2", "give_up 边接法（视觉评审那条不接，避免重复计数）", ok,
                    f"syntax={_syn} collect={_col} visual回router={_vis}")
        except Exception as e:
            _record("L2", "give_up 边接法（视觉评审那条不接，避免重复计数）", False, repr(e))
    finally:
        GC.get_stream_writer = _orig_writer

    # ④ chart_insights_done 事件（B2.5）：节点发了 + 白名单登记了
    try:
        import inspect
        import v3.analysis_agents.agents.chart_insights as CI
        import v3.main as _M
        src = inspect.getsource(CI)
        _emits = '"type": "chart_insights_done"' in src
        _listed = "chart_insights_done" in _M._ROUTE_SSE_EVENTS
        # 载荷不带结论正文：正文已在 app.py 与报告里，再走事件是同一份内容传两次。
        # ⚠ 判据不能写成 `"insights" not in 载荷` —— `count: len(insights)` 里
        #   合法地含这个词，那样查的是**词出现没有**而不是**正文传没传**
        #   （又一次"判据凭想象"，第一版就栽在这）。
        #   真判据：没有任何键把 insights 这个 dict **整体**塞进去。
        _m = re.search(r'\{"type": "chart_insights_done".*?\}\)', src, re.S)
        _payload = _m.group(0) if _m else ""
        _no_text = re.search(r':\s*insights\b', _payload) is None
        ok = _emits and _listed and _no_text
        _record("L2", "chart_insights_done 事件已发+已登记白名单（且不带结论正文）", ok,
                f"发={_emits} 白名单={_listed} 无正文={_no_text}")
    except Exception as e:
        _record("L2", "chart_insights_done 事件已发+已登记白名单（且不带结论正文）",
                False, repr(e))


def layer2_realmachine_0904():
    """2026-09-04 真机 707734f5 照出的三条（第一次跑到 P0 验收点的那轮）。

    那轮本身是**验收通过**（零 ERROR、六项信号全亮），这三条是顺带照出来的：
      ① chart_insights 去解读一张 unrealizable 的图 → 得到废话结论 + 读数虚高
      ② with_structured_output **返回 None**（不抛异常）→ 静默降级放行两轮
      ③ 截图三次全失败时，用户看不出是沙箱网络问题
    """
    print("\n=== L2 真机 707734f5 三条（0904） ===")
    import inspect
    import re as _re

    # ---- ① chart_insights 只解读真的画出来的图 ----
    #   ⚠ 那句 `部分读图结论没挂上 ... key=['chart_06']` 长得像 8-27 修过的
    #     键名对不上，**根因完全不同**（上游给了不该给的图）。
    #     同一条日志对应两种根因 ⇒ 判据要从"名单怎么来的"查，不能只看日志没了。
    try:
        import v3.analysis_agents.agents.chart_insights as CI
        src = inspect.getsource(CI.create_chart_insights_node)
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.strip().startswith("#"))
        # valid_ids 必须由过滤后的 drawn 推出，且过滤条件含 success 与 unrealizable
        _m = _re.search(r"drawn = \[(.*?)\]", code, _re.S)
        _filter = _m.group(1) if _m else ""
        ok = ('c.get("success")' in _filter
              and 'not c.get("unrealizable")' in _filter
              and 'valid_ids = [c["chart_id"] for c in drawn]' in code
              # prompt 里列给模型的清单也要是 drawn，否则等于邀请它编
              and "_charts_brief(drawn)" in code
              # 证据读数仍看全量（unrealizable_count 就该数进去）
              and "build_chart_evidence(chart_results" in code)
        _record("L2", "★chart_insights 只解读画出来的图（不问 unrealizable 的）", ok,
                f"过滤条件={_filter.strip()[:60]!r}")
    except Exception as e:
        _record("L2", "★chart_insights 只解读画出来的图（不问 unrealizable 的）",
                False, repr(e))

    # ①b 端到端：喂一份含 unrealizable 的 chart_results，名单里不该有它。
    #     ★ 直接驱动节点到"取名单"那一步：无截图会提前 return，
    #       正好让我们免去 LLM 调用又能验到过滤逻辑之后的分支。
    try:
        import v3.analysis_agents.agents.chart_insights as CI
        node = CI.create_chart_insights_node("http://x", "k", "m")
        _logged = []
        import loguru
        _sink = loguru.logger.add(lambda m: _logged.append(m), level="INFO")
        try:
            out = node({"chart_results": [
                {"chart_id": "chart_01", "success": True, "unrealizable": False},
                {"chart_id": "chart_06", "success": False, "unrealizable": True},
                {"chart_id": "chart_07", "success": False, "unrealizable": False},
            ], "screenshots": {}})     # 无截图 → 走"不编造"分支
        finally:
            loguru.logger.remove(_sink)
        _txt = "".join(str(m) for m in _logged)
        # chart_06/07 被跳过且**说明了原因**（否则下游看到少两条会以为丢图）
        ok = (out == {"chart_insights": {}}
              and "跳过未画出的图" in _txt
              and "chart_06" in _txt and "chart_07" in _txt)
        _record("L2", "unrealizable/失败的图被跳过且日志说清原因", ok,
                f"无截图返回={out}")
    except Exception as e:
        _record("L2", "unrealizable/失败的图被跳过且日志说清原因", False, repr(e))

    # ---- ② with_structured_output 返回 None 要显式判 ----
    #   llm_coerce 同类坑的**第三形态**：① 字段类型不对 ② 数值不合 schema
    #   ③ 整个结果为 None。前两种在字段级兜，这种必须在**结果级**判。
    try:
        import v3.analysis_agents.agents.multimodal_review as MR
        src = inspect.getsource(MR.create_multimodal_review_node)
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.strip().startswith("#"))
        _checks_none = _re.search(r"if result is None:\s*\n\s*raise", code) is not None
        # 判定必须在**用 result 之前**（放在 derive_verdict 之后等于没判）
        _i_none = code.find("if result is None")
        _i_use = code.find("derive_verdict(result")
        _before = 0 <= _i_none < _i_use
        # 降级日志要说"没被核对"，不能只说"LLM 挂了"（8-20 就是靠"通过"字样瞒过去的）
        _honest = "本轮未做图表核对" in inspect.getsource(MR)
        ok = _checks_none and _before and _honest
        _record("L2", "★结构化输出返回 None 显式判（不再静默降级放行）", ok,
                f"判了={_checks_none} 在使用前={_before} 降级日志诚实={_honest}")
    except Exception as e:
        _record("L2", "★结构化输出返回 None 显式判（不再静默降级放行）", False, repr(e))

    # ②b ★★ 2026-09-06 全仓稽核补的两处：这两处**不是**静默放行，
    #     是 `result.<字段>` 写在了 try 块**外面**，None 会在那里炸出
    #     AttributeError、没有 except 兜得住 —— 直接崩掉整个节点。
    #     比 B-新4 那次还糟：那次至少交付了一个（虽然没被核对过的）结果，
    #     这里是 review_expert（决定派 skill 还是 ui_design 的评审节点）和
    #     chart_insights 直接挂掉。判据同上：None 检查必须在 try 块内、
    #     在首次访问 result 的字段之前。
    for _mod_name, _fn_name, _first_use in (
        ("v3.analysis_agents.agents.review_expert", "create_review_expert_node", "result.score"),
        ("v3.analysis_agents.agents.chart_insights", "create_chart_insights_node", "result.insights"),
    ):
        try:
            import importlib
            _mod = importlib.import_module(_mod_name)
            _src = inspect.getsource(getattr(_mod, _fn_name))
            _code = "\n".join(ln for ln in _src.splitlines()
                              if not ln.strip().startswith("#"))
            _checks_none = _re.search(r"if result is None:\s*\n\s*raise", _code) is not None
            _i_none = _code.find("if result is None")
            _i_use = _code.find(_first_use)
            _before = 0 <= _i_none < _i_use
            # None 检查必须在 try 块**里**：判据是它出现在"该 try 对应的第一个
            # except"**之前** —— 不能拿"它与后面的 result.score 之间有没有
            # except"来判，那必然为真（except 块在源码顺序上天然夹在两者之间，
            # 不管 None 检查在不在 try 内）。第一版就是栽在这个上面。
            _i_except = _code.find("\n        except ", _i_none if _i_none >= 0 else 0)
            _still_in_try = _checks_none and 0 <= _i_none < _i_except
            ok = _checks_none and _before and _still_in_try
            _record("L2", f"★{_mod_name.split('.')[-1]} 的 None 检查在 try 块内、用之前",
                    ok, f"判了={_checks_none} 在使用前={_before} 仍在try内={_still_in_try}")
        except Exception as e:
            _record("L2", f"★{_mod_name.split('.')[-1]} 的 None 检查在 try 块内、用之前",
                    False, repr(e))

    # ②b 真的把 None 变成"降级"而不是崩：mock 一个返回 None 的 llm 走一遍。
    try:
        import v3.analysis_agents.agents.multimodal_review as MR
        _orig = MR.ChatOpenAI
        _logged = []
        import loguru
        try:
            class _NoneLLM:
                def with_structured_output(self, *a, **k):
                    return self

                def invoke(self, *a, **k):
                    return None                    # ★ 真机形态：不抛，返回 None
            MR.ChatOpenAI = lambda *a, **k: _NoneLLM()
            node = MR.create_multimodal_review_node("http://x", "k", "m")
            MR.get_stream_writer = lambda: (lambda e: None)
            _sink = loguru.logger.add(lambda m: _logged.append(m), level="WARNING")
            try:
                # ChartSpec 要给全键：_format_charts_for_prompt 直接索引
                # x_column/y_column（缺键会 KeyError，那是 fixture 的问题不是被测行为）
                out = node({"screenshots": {"viz": "Zm9v"},
                            "layout_plan": {"charts": [
                                {"chart_id": "c1", "chart_type": "bar_chart",
                                 "title": "t", "x_column": "城市",
                                 "y_column": "金额", "position": 1}]},
                            "chart_results": [{"chart_id": "c1", "success": True}]})
            finally:
                loguru.logger.remove(_sink)
            _txt = "".join(str(m) for m in _logged)
            # 降级放行（不崩），且日志点明是 None 而非泛泛的"调用失败"
            ok = (out.get("visual_review_passed") is True
                  and "返回 None" in _txt and "未做图表核对" in _txt)
            _record("L2", "结果为 None 时降级不崩，且日志点明是 None", ok,
                    f"passed={out.get('visual_review_passed')}")
        finally:
            MR.ChatOpenAI = _orig
    except Exception as e:
        _record("L2", "结果为 None 时降级不崩，且日志点明是 None", False, repr(e))

    # ---- ③ 截图失败的播报说清"外部故障 + 后果" ----
    #   用户看到"截图失败"会去查自己的数据；而真相是沙箱 WebSocket 断了。
    #   更重要的是后果：没截图 → 评审在看不到图的情况下下结论（8-20 拿过 9 分）。
    try:
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        src = inspect.getsource(GC)
        _m = _re.search(r"except Exception as e:\s*\n(?:.*\n)*?"
                        r".*is_transient_api_error\(e\)(?:.*\n)*?"
                        r'.*return \{"visual_review_passed": True\}', src)
        _seg = _source_with_i18n_text(_m.group(0)) if _m else ""
        _says_external = "沙箱网络问题，非数据问题" in _seg
        _says_impact = "本轮图表说明与图文核对将缺失" in _seg
        _distinguishes = "沙箱连接中断" in _seg      # 瞬时 vs 非瞬时说法不同
        ok = _says_external and _says_impact and _distinguishes
        _record("L2", "截图失败播报说清外部故障+后果（用户不会去查自己数据）", ok,
                f"外部={_says_external} 后果={_says_impact} 区分瞬时={_distinguishes}")
    except Exception as e:
        _record("L2", "截图失败播报说清外部故障+后果（用户不会去查自己数据）",
                False, repr(e))


def layer2_transient_split():
    """B10：外部依赖故障不能借用"代码质量"重试回路（真机 8330fe33 → 9-04 修）。

    ★ 这是**第二次**栽在同一件事上：8-24 修过一处（上游 API 挂被当语法错误），
      但只改了那处判据、**没做成通用分流**，于是 9-03 在 analysis codegen 复发。
      ⇒ 判据要能覆盖"新出现的措辞"，否则每换一种错误文本就复发一次。
    """
    print("\n=== L2 外部故障分流（B10） ===")
    import inspect
    import re as _re

    from v3.script_agents._util import is_transient_api_error

    # ---- ① 真机的两种措辞必须被认出来（原判据一条都不含！）----
    try:
        _cases = {
            # 9-03 真机原文
            "peer closed connection without sending complete message body "
            "(incomplete chunked read)": True,
            "Connection error.": True,          # openai SDK 包装后的通用措辞
            # 8-06 真机（原有覆盖，防回归）
            "502 Bad Gateway": True,
            "Rate limit reached": True,
            "keepalive ping timeout (close code 1011)": True,
            # ★ 2026-09-09 真机（客户风险分级那份数据）：screenshot_node
            #   复用本函数判"沙箱截图故障"要不要重试，但这个词表原本是
            #   给 LLM 调用攒的，没有 WebSocket 断连的措辞。这次撞到的是
            #   跟 keepalive 那条**不同**的措辞（Playwright 侧报的），
            #   一个词都不含 → 零重试直接放弃，把"选型语义错误"的评审
            #   结果跟"截图故障降级"的结果混在一起，污染了那次测试。
            "Failed to run code: WebSocket connection closed unexpectedly": True,
            # ★ 反例：这些是**真正的代码/配置问题**，误判会掩盖真实原因
            "NameError: name 'df' is not defined": False,
            "KeyError: '销售额'": False,
            "invalid_api_key: Incorrect API key provided": False,
        }
        _wrong = [t for t, want in _cases.items()
                  if is_transient_api_error(RuntimeError(t)) is not want]
        _record("L2", "★瞬时故障判据覆盖真机措辞且不误收代码错误", not _wrong,
                f"判错={_wrong}")
    except Exception as e:
        _record("L2", "★瞬时故障判据覆盖真机措辞且不误收代码错误", False, repr(e))

    # ---- ② 按**异常类型**判（措辞会随 SDK 版本变，类型不会）----
    try:
        class APIConnectionError(Exception):
            pass

        class _Sub(APIConnectionError):        # MRO 上层命中也要算
            pass
        ok = (is_transient_api_error(APIConnectionError("完全没有特征的文本"))
              and is_transient_api_error(_Sub("x"))
              and not is_transient_api_error(ValueError("x")))
        _record("L2", "按异常类型判（含 MRO），不只靠字符串", ok)
    except Exception as e:
        _record("L2", "按异常类型判（含 MRO），不只靠字符串", False, repr(e))

    # ---- ③ analysis codegen 走独立的网络重试预算 ----
    #   ⚠ 复用 retry_count 等于"一次上游抖动烧光这张图的修错机会"——
    #     真机就是这么丢的 chart_06。
    try:
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        src = inspect.getsource(GC)
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.strip().startswith("#"))
        _uses_helper = "is_transient_api_error(e)" in code
        _own_budget = '"_net_retry"' in code and "_net_retry" in code
        # 路由必须在 _skip_current / 空错误判定**之前**查 net_retry：
        # 网络故障返回空代码+空 errors，落到后面会被当"没错误"一路放过 → 无声丢图。
        # ⚠ 必须在 **check_result_router 函数内**比位置：第一版拿全模块 find()
        #   比，而 `_skip_current` 在 codegen_node 里出现得更早（第 295 行左右），
        #   于是永远判 False —— 比的是两个不同函数里的位置，等于没比。
        _rm = _re.search(r"def check_result_router.*?(?=\n    def )", code, _re.S)
        _rsrc = _rm.group(0) if _rm else ""
        _i_net = _rsrc.find('_retry_codegen')
        _i_skip = _rsrc.find('_skip_current')
        _order = 0 <= _i_net < _i_skip
        # 边要接回 codegen 而不是 error_handler
        _edge = '"net_retry": "codegen"' in code
        ok = _uses_helper and _own_budget and _order and _edge
        _record("L2", "★codegen 网络故障走独立预算+回 codegen（不烧 retry_count）", ok,
                f"判定={_uses_helper} 独立预算={_own_budget} "
                f"路由在前={_order} 边={_edge}")
    except Exception as e:
        _record("L2", "★codegen 网络故障走独立预算+回 codegen（不烧 retry_count）",
                False, repr(e))

    # ---- ④ ★★ `_retry_codegen` 每条出口都清（不清就是死循环）----
    #   症状不是"卡住"而是"跑到 LangGraph 递归上限报错"，而那个报错
    #   **完全指不到这里** —— 所以必须静态保证每个 return 都带上它。
    try:
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        _fn = inspect.getsource(GC.__dict__.get("create_analysis_subgraph"))
        _m = _re.search(r"def codegen_node.*?(?=\n    def )", _fn, _re.S)
        _seg = _m.group(0) if _m else ""
        # ⚠ 不能用 `return \{[^}]*\}` 切 return 语句：f-string 与嵌套 list 里都有 `}`，
        #   正则会在第一个 `}` 处**截断**，于是每条 return 都看不到末尾的标志位
        #   → 全判成"漏清"（第一版就是这样假失败的）。
        #   改用 ast：语法树天然知道一条 return 到哪结束，不猜括号。
        import ast
        import textwrap
        _tree = ast.parse(textwrap.dedent(_seg))
        _fn_node = next(n for n in ast.walk(_tree)
                        if isinstance(n, ast.FunctionDef) and n.name == "codegen_node")
        _returns, _bad = [], []
        for n in ast.walk(_fn_node):
            if not isinstance(n, ast.Return) or not isinstance(n.value, ast.Dict):
                continue
            _keys = {k.value for k in n.value.keys
                     if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            _returns.append(_keys)
            if "_retry_codegen" not in _keys:
                _bad.append(sorted(_keys)[:4])
        ok = bool(_returns) and not _bad
        _record("L2", "★★codegen 每条 return 都清 _retry_codegen（防死循环）", ok,
                f"出口 {len(_returns)} 条，漏清={_bad or '无'}")
    except Exception as e:
        _record("L2", "★★codegen 每条 return 都清 _retry_codegen（防死循环）",
                False, repr(e))

    # ---- ⑤ State 里声明了这两个字段（LangGraph 丢字段第六次的防线）----
    try:
        from v3.analysis_agents.state import CodeGenState
        _ann = CodeGenState.__annotations__
        ok = "_net_retry" in _ann and "_retry_codegen" in _ann
        _record("L2", "CodeGenState 声明 _net_retry/_retry_codegen", ok,
                f"字段数={len(_ann)}")
    except Exception as e:
        _record("L2", "CodeGenState 声明 _net_retry/_retry_codegen", False, repr(e))

    # ---- ⑥ 端到端：mock 一个必然连接失败的 agent，验"重试→用尽→如实报错" ----
    #   ★ 关键是**错误文本要说"上游"**：说"代码生成失败"用户会去查自己的数据。
    try:
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        _orig_agent, _orig_writer = GC.create_stage_agent, GC.get_stream_writer
        _msgs = []
        try:
            GC.get_stream_writer = lambda: (lambda e: _msgs.append(e))

            class _DeadAgent:
                # ⚠ 节点用的是 `.stream()` 不是 `.invoke()` —— 只 mock invoke 会得到
                #   `'X' object has no attribute 'stream'`，那是个 **AttributeError**、
                #   判据正确地不认它是瞬时故障，于是断言失败。
                #   （mock 要照被测代码真正调用的接口来，不是照想象。）
                def stream(self, *a, **k):
                    raise RuntimeError("Connection error.")

                def invoke(self, *a, **k):
                    raise RuntimeError("Connection error.")
            GC.create_stage_agent = lambda **k: _DeadAgent()

            class _FakeSB:
                pass
            sub = GC.create_analysis_subgraph(_FakeSB(), "http://x", "k", "m")
            node = sub.nodes["codegen"]
            _base = {"layout_plan": {"charts": [
                        {"chart_id": "c1", "chart_type": "bar_chart", "title": "t",
                         "x_column": "城市", "y_column": "金额", "skill_hint": "viz_category"}]},
                     "data_profile": {"columns": [
                         {"name": "城市", "dtype": "object"},
                         {"name": "金额", "dtype": "float64"}], "row_count": 10},
                     "current_chart_index": 1, "analysis_plan": [], "chart_results": []}

            # 前两次：重试（空 errors + 置位 + 计数递增）
            _r1 = node.invoke({**_base, "_net_retry": 0})
            _r2 = node.invoke({**_base, "_net_retry": 1})
            # 第三次（已达上限）：如实报错
            _r3 = node.invoke({**_base, "_net_retry": 2})
            _retried = (_r1.get("_retry_codegen") is True and _r1["_net_retry"] == 1
                        and _r1["check_errors"] == []
                        and _r2["_net_retry"] == 2)
            _gave_up = (_r3.get("_retry_codegen") is False
                        and _r3["check_errors"]
                        and "上游" in _r3["check_errors"][0])
            _honest = any("非数据问题" in str(m.get("message", "")) for m in _msgs)
            ok = _retried and _gave_up and _honest
            _record("L2", "网络故障端到端：重试2次→如实报错，且措辞点明非数据问题", ok,
                    f"重试={_retried} 用尽={_gave_up} 措辞诚实={_honest}")
        finally:
            GC.create_stage_agent, GC.get_stream_writer = _orig_agent, _orig_writer
    except Exception as e:
        _record("L2", "网络故障端到端：重试2次→如实报错，且措辞点明非数据问题",
                False, repr(e))


def layer2_streamlit_state_sandbox_scoped():
    """B13：Streamlit 启动状态跟进程绑定、不跟沙箱绑定 → 截图稳定复现连接被拒
    （用户真机反馈"截图老是失败"，2026-09-08 查到根因）。

    ★★ 这条比 B12 更隐蔽：B12 是"异常内容丢了"，这条是"该做的事根本没做
      但没有任何异常"——`_streamlit_started` 原来是
      `create_analysis_subgraph` 闭包里的字典，那个工厂函数只在**进程
      启动时**调一次。Streamlit 服务却是**跟沙箱绑定**的：每一轮新任务都
      建全新沙箱。⇒ 第一轮请求把闭包标记设成 True 后，**从第二轮开始
      永远不会再启动 Streamlit**，截图对着没人监听的端口连接，
      `net::ERR_CONNECTION_REFUSED`——不是网络抖动，是逻辑必然出错，
      只要进程不重启就每次都错（用户口中的"老是失败"）。

    ★ 教训与 B12 相同的那句话又验证了一次：**判据关键词表补不到"该做的事
      根本没做"这种情况**——`is_transient_api_error` 再怎么加关键词也没用，
      因为这不是"故障"，是"从设计上就没触发启动"。
    """
    print("\n=== L2 Streamlit 启动状态跟沙箱同生命周期（B13） ===")
    import inspect

    # ① ★ 静态：状态必须落在 DaytonaSandboxManager 实例上（跟 create_sandbox
    #    同生命周期），不能再是 analysis_gen_code_subagent 里的闭包变量。
    try:
        import v3.infra.sandbox as SB
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        init_src = inspect.getsource(SB.DaytonaSandboxManager.__init__)
        create_src = inspect.getsource(SB.DaytonaSandboxManager.create_sandbox)
        sub_src = inspect.getsource(GC.create_analysis_subgraph)
        # ★ 只看非注释行——旧写法的字面量还留在注释里说明历史，
        #   直接子串匹配会把"提到过"误判成"仍然存在"
        _sub_code = "\n".join(ln for ln in sub_src.splitlines()
                              if not ln.strip().startswith("#"))
        _has_init = "self._streamlit_started" in init_src
        _resets_on_create = "self._streamlit_started = False" in create_src
        _no_closure = "_streamlit_started = {" not in _sub_code
        ok = _has_init and _resets_on_create and _no_closure
        _record("L2", "★状态落在 sandbox_mgr 实例、随 create_sandbox 重置", ok,
                f"实例属性={_has_init} 建沙箱时重置={_resets_on_create} "
                f"闭包变量已删除={_no_closure}")
    except Exception as e:
        _record("L2", "★状态落在 sandbox_mgr 实例、随 create_sandbox 重置",
                False, repr(e))

    # ② ★★ 端到端复现：两个"沙箱"分别 ensure_streamlit_started，
    #    第二个沙箱必须真正重新启动，不能因为第一个沙箱启动过就跳过。
    #    这条断言如果放在"改回闭包变量"的旧代码上跑，会稳定失败
    #    （第二次调用会被误判成"已启动"）。
    try:
        import v3.infra.sandbox as SB

        class _FakeSandboxObj:
            def __init__(self, sid):
                self.id = sid
            code_interpreter = None

        mgr = SB.DaytonaSandboxManager.__new__(SB.DaytonaSandboxManager)
        mgr._streamlit_started = False
        _started_calls = []
        mgr.start_streamlit = lambda: (_started_calls.append(1),
                                       setattr(mgr, "_streamlit_started", True))
        _orig_sleep = SB.time.sleep
        SB.time.sleep = lambda s: None
        try:
            # 沙箱 A：第一次截图前，应该启动一次
            mgr.ensure_streamlit_started()
            # 模拟 create_sandbox 建了沙箱 B（新沙箱，必须重置标记）
            mgr._streamlit_started = False
            # 沙箱 B：又是"第一次"，必须再启动一次，不能因为闭包记得
            # "反正启动过"就跳过
            mgr.ensure_streamlit_started()
        finally:
            SB.time.sleep = _orig_sleep
        ok = len(_started_calls) == 2
        _record("L2", "★★新沙箱后 ensure_streamlit_started 必须真正重新启动", ok,
                f"start_streamlit 被调用 {len(_started_calls)} 次（应为 2）")
    except Exception as e:
        _record("L2", "★★新沙箱后 ensure_streamlit_started 必须真正重新启动",
                False, repr(e))

    # ③ 同一沙箱内重复截图不应该重复启动（否则每张图都重启一次 Streamlit，
    #    白白浪费时间还可能把上一次还没读完的进程杀掉）
    try:
        import v3.infra.sandbox as SB
        mgr = SB.DaytonaSandboxManager.__new__(SB.DaytonaSandboxManager)
        mgr._streamlit_started = False
        _started_calls = []
        mgr.start_streamlit = lambda: (_started_calls.append(1),
                                       setattr(mgr, "_streamlit_started", True))
        _orig_sleep = SB.time.sleep
        SB.time.sleep = lambda s: None
        try:
            mgr.ensure_streamlit_started()
            mgr.ensure_streamlit_started()
            mgr.ensure_streamlit_started()
        finally:
            SB.time.sleep = _orig_sleep
        ok = len(_started_calls) == 1
        _record("L2", "同一沙箱内重复调用只启动一次（不浪费/不杀已有进程）", ok,
                f"start_streamlit 被调用 {len(_started_calls)} 次（应为 1）")
    except Exception as e:
        _record("L2", "同一沙箱内重复调用只启动一次（不浪费/不杀已有进程）",
                False, repr(e))


def layer2_dashboard_tabs_layout():
    """B14 续：Tabs 布局**已整体移除**（2026-09-14，真机 32519bc8）。

    ★★ 历史（9-09）：`ui_design_agent` 在图表 >4 张时规划 `layout_type=tabs`，
      而渲染层从来没实现过，硬编码两列网格。评审读截图发现"没有 Tabs 分层"
      连续三轮判 target=ui_design —— 那是真实缺陷。于是 9-09 把 Tabs 实现了。

    ★★ 而 9-14 真机推翻了那个方向：Tabs 实现之后，6 张图被切成
      `图表 1-4` / `图表 5-6`，用户打开落在第一个 Tab **只看到 4 张**，
      误以为"MIN_CHARTS=6 没生效"。6 张正是 MIN_CHARTS 默认值，即最常见情形。
      更严重的是它制造了**评审对象 ≠ 交付对象**：Streamlit 的 tab 面板
      全在 DOM 里（CSS 隐藏），截图把视口撑到全高再 full_page，
      于是截图里 6 张全在、多模态评审据此给了 9 分，而用户只能看到 4 张。
      ⇒ 决定：删掉 Tabs，一律两列网格。

    ★ 关键做法是**规划侧和渲染侧一起删**（prompt + LayoutPlanModel 描述 +
      default_layout_builder 的判据 + 渲染分支），不是只在渲染层忽略它。
      只在渲染层忽略就又回到 9-09 那个"规划了但没人实现"的病 ——
      评审会因为"没有 Tabs 分层"扣分，而那个扣分是**对的**。
      ⇒ 通用教训（正反两面同一条）：规划字段要么在渲染层真的用一遍，
        要么从规划侧一起删干净；留一个渲染层不认的枚举值必然反复扣分，
        且没人看得出扣分原因。

    ⚠ 本层现在守的是"Tabs 真的不会再出现"，而不是"Tabs 正确实现"。
      判据也一起反转（原来断言"必须有 st.tabs"，现在断言"必须没有"）。
    """
    print("\n=== L2 仪表盘一律两列网格（Tabs 已移除，B14 续） ===")

    # ① 默认行为不变：layout_type 不传或传 "two_col" 时，两列网格逐字符不变
    #    （防这次改动悄悄改坏了老代码路径——新参数必须是纯粹的加法）
    try:
        from v3.infra.local_dashboard import _assemble_sections
        parts = {"viz_chart_01": 'st.plotly_chart(fig1)\nprint("c1")',
                 "viz_chart_02": 'st.plotly_chart(fig2)\nprint("c2")'}
        old_default = _assemble_sections(parts, ["viz_chart_01", "viz_chart_02"], None)
        explicit_two_col = _assemble_sections(parts, ["viz_chart_01", "viz_chart_02"],
                                              None, layout_type="two_col")
        ok = old_default == explicit_two_col and "st.tabs(" not in old_default
        _record("L2", "默认布局不变（旧调用点不传 layout_type 时行为逐字符一致）",
                ok, f"一致={old_default == explicit_two_col}")
    except Exception as e:
        _record("L2", "默认布局不变（旧调用点不传 layout_type 时行为逐字符一致）",
                False, repr(e))

    # ② ★★ 即使有人硬传 layout_type="tabs"，也**绝不能**生成 st.tabs：
    #    6 张图全部要落在同一页的两列网格里，一次滚动就能看完。
    #    ⚠ 这条与 9-09 那版断言是**反的**（那时要求"必须有 st.tabs"）。
    #      反转判据本身就是这次改动的内容，不是这里写错了。
    try:
        from v3.infra.local_dashboard import _assemble_sections
        parts = {f"viz_chart_{i:02d}": f'st.plotly_chart(fig{i})\nprint("c{i}")'
                for i in range(1, 7)}
        code = _assemble_sections(parts, list(parts.keys()), None, layout_type="tabs")
        no_tabs = "st.tabs(" not in code and "_viz_tabs" not in code
        all_charts = all(f'"c{i}"' in code for i in range(1, 7))
        is_grid = "两列网格布局" in code and code.count("_viz_cols = st.columns(") == 3
        ok = no_tabs and all_charts and is_grid
        _record("L2", "★★硬传 tabs 也不生成 st.tabs（6张图全在一页两列网格）", ok,
                f"无tabs={no_tabs} 图表齐全={all_charts} 3行网格={is_grid}")
    except Exception as e:
        _record("L2", "★★硬传 tabs 也不生成 st.tabs（6张图全在一页两列网格）",
                False, repr(e))

    # ②b ★ 渲染函数本体已删除（不是"留着不调用"）。
    #    留一个没人调的 Tabs 渲染分支，下一个人会以为 Tabs 是支持的、
    #    改回去就再踩一遍"截图 6 张 / 用户 4 张"。
    try:
        import v3.infra.local_dashboard as LD
        gone = (not hasattr(LD, "_render_viz_tabs")
                and not hasattr(LD, "_TAB_CHUNK_SIZE"))
        _record("L2", "★_render_viz_tabs / _TAB_CHUNK_SIZE 已删除（不留死分支）",
                gone, f"_render_viz_tabs={hasattr(LD, '_render_viz_tabs')} "
                      f"_TAB_CHUNK_SIZE={hasattr(LD, '_TAB_CHUNK_SIZE')}")
    except Exception as e:
        _record("L2", "★_render_viz_tabs / _TAB_CHUNK_SIZE 已删除（不留死分支）",
                False, repr(e))

    # ②c ★★ 规划侧也不能再产出 tabs —— 只在渲染层忽略就是 B14 那个病
    #    （"规划了但没人实现"，评审会因为"没有 Tabs 分层"扣分，且那个扣分是对的）。
    #    三处判据都要检：LLM 路径的 prompt、Pydantic 字段描述、simple 路径的算式。
    try:
        import inspect
        import v3.analysis_agents.agents.ui_design_agent as UD
        import v3.analysis_agents.agents.skill_select as SS
        _prompt_ok = ("tabs" not in UD._SYSTEM_PROMPT_TEMPLATE
                      or "禁止输出 tabs" in UD._SYSTEM_PROMPT_TEMPLATE)
        _field_desc = UD.LayoutPlanModel.model_fields["layout_type"].description or ""
        _field_ok = "不要输出 tabs" in _field_desc
        # simple 路径（default_layout_builder）的算式里不能再有 "tabs" 字面量
        _dlb_src = inspect.getsource(SS.default_layout_builder)
        _code_only = "\n".join(l for l in _dlb_src.splitlines()
                               if not l.strip().startswith("#"))
        _dlb_ok = '"tabs"' not in _code_only and "'tabs'" not in _code_only
        ok = _prompt_ok and _field_ok and _dlb_ok
        _record("L2", "★★规划侧三处都不再产出 tabs（prompt/字段描述/simple算式）", ok,
                f"prompt={_prompt_ok} 字段描述={_field_ok} default_builder={_dlb_ok}")
    except Exception as e:
        _record("L2", "★★规划侧三处都不再产出 tabs（prompt/字段描述/simple算式）",
                False, repr(e))

    # ②d ★ 确定性兜底：prompt 说了不代表模型照做，漏过来的 tabs 必须在
    #     进 state 之前被收敛掉。否则 layout_plan 里存着 "tabs"，
    #     多模态评审会拿它当设计意图去核对截图，判"没实现规划"——
    #     系统是对的、字段是错的，而这种扣分查不出原因。
    try:
        from v3.analysis_agents.agents.ui_design_agent import _normalize_layout_type as _NL
        cases_ok = (_NL("tabs", 6) == "two_col" and _NL("tabs", 2) == "single_col"
                    and _NL("two_col", 6) == "two_col"
                    and _NL("single_col", 1) == "single_col"
                    and _NL("mixed", 5) == "mixed"
                    and _NL("", 5) == "two_col" and _NL(None, 1) == "single_col")
        _record("L2", "★layout_type=tabs 在进 state 前被收敛（确定性兜底，不靠 prompt）",
                cases_ok, f"tabs+6图→{_NL('tabs', 6)}, tabs+2图→{_NL('tabs', 2)}")
    except Exception as e:
        _record("L2", "★layout_type=tabs 在进 state 前被收敛（确定性兜底，不靠 prompt）",
                False, repr(e))

    # ③ 端到端：真实 AppTest 无头渲染不报错（奇数张图，验证最后一行
    #    st.columns(1) 也能正常工作）。★ 传 tabs 走的也是网格，一起验。
    try:
        import tempfile
        import pandas as pd
        from v3.infra.local_dashboard import dry_run_app_code
        parts = {f"viz_chart_{i:02d}": (
                    f'fig = px.bar(df, x="cat", y="val", title="c{i}")\n'
                    f'st.plotly_chart(fig, use_container_width=True)\n'
                    f'print("viz_chart_{i:02d} done")')
                for i in range(1, 6)}  # 5 张，奇数 → 最后一行只有 1 张
        with tempfile.TemporaryDirectory() as td:
            xlsx = f"{td}/t.xlsx"
            pd.DataFrame({"cat": ["a", "b"] * 5, "val": range(10)}).to_excel(xlsx, index=False)
            ok, err, failing = dry_run_app_code(
                parts, xlsx, list(parts.keys()), timeout=20.0, layout_type="tabs")
        _record("L2", "★★端到端：5张图（奇数）两列网格真实渲染不报错", ok,
                f"err={err[:150]!r}" if not ok else "通过")
    except Exception as e:
        _record("L2", "★★端到端：5张图（奇数）两列网格真实渲染不报错",
                False, repr(e))

    # ④ 结论（chart_insights）仍能正确挂载到对应图表下方（含硬传 tabs 的情形）
    try:
        from v3.infra.local_dashboard import _build_app_code
        parts = {f"viz_chart_{i:02d}": f'st.plotly_chart(fig{i})\nprint("c{i}")'
                for i in range(1, 6)}
        insights = {f"chart_{i:02d}": f"图{i}结论" for i in range(1, 6)}
        code = _build_app_code(parts, "dummy.xlsx", list(parts.keys()), insights,
                               layout_type="tabs")
        ok = all(f"图{i}结论" in code for i in range(1, 6))
        _record("L2", "chart_insights 仍正确挂载到每张图下方（tabs 降级后也在）", ok,
                f"缺失: {[i for i in range(1,6) if f'图{i}结论' not in code]}")
    except Exception as e:
        _record("L2", "chart_insights 仍正确挂载到每张图下方（tabs 降级后也在）",
                False, repr(e))

    # ⑤ ★ 调用链没有断点：deploy_dashboard_node / dry_run 的两个真实调用点
    #    都要把 layout_plan.layout_type 传下去，不能只改了底层函数、
    #    忘了改调用它的地方（同 B12 教训："同一个坏模式不止一处"的反面——
    #    这次是"同一个好东西，接口链路上有没有每一环都接住"）。
    try:
        import inspect
        import v3.analysis_agents.graph.analysis_subagent as AS
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        deploy_src = inspect.getsource(AS.create_analysis_agent)
        dryrun_src = inspect.getsource(GC.create_analysis_subgraph)
        _deploy_passes = ("layout_type=" in deploy_src
                          and 'get("layout_type"' in deploy_src)
        _dryrun_passes = ("layout_type=" in dryrun_src
                         and 'get("layout_type"' in dryrun_src)
        ok = _deploy_passes and _dryrun_passes
        _record("L2", "调用链两处（deploy_dashboard_node / dry_run）都传了 layout_type",
                ok, f"deploy传了={_deploy_passes} dry_run传了={_dryrun_passes}")
    except Exception as e:
        _record("L2", "调用链两处（deploy_dashboard_node / dry_run）都传了 layout_type",
                False, repr(e))


def layer2_screenshot_run_code_unified():
    """B12：截图调用点绕开了统一封装的 run_code（真机 f9fafffe，2026-09-08 修）。

    ★ 现象：`take_screenshot` 里直接调裸 SDK 的
      `self.sandbox.code_interpreter.run_code(...)`，绕开了本类自己的
      `run_code()`（那个方法专门做了①60秒超时保护②把新版 Daytona SDK 的
      `result.error` 并进 stderr，见该方法 265 行注释）。
      后果：Playwright 脚本内部真崩了，但 stdout/stderr 两个都空，
      异常内容全部丢失——外层看到的只有"截图失败，无输出。stderr:"，
      连排查线索都没留下。而这句空话不含 `is_transient_api_error` 认得的
      任何关键词，于是被判"非瞬时"、一次重试都没走，直接放弃——
      真机 f9fafffe 那轮"6/6 图成功但截图/结论/评审全部落空"就是这么来的。

    ★ 这不是"判据又漏了一个关键词"（同类问题已经改过一次判据，见 B10/9-03），
      而是**调用点绕过了统一封装**，判据再怎么补都补不到看不见的地方去。
      不用照旧套路"往关键词表里加一条"，得先确认失败信息本身有没有被
      正确留下来。
    """
    print("\n=== L2 截图调用点统一走 run_code（B12） ===")
    import inspect

    # ① ★ 静态：take_screenshot 内部不能再直接调
    #    `self.sandbox.code_interpreter.run_code`，必须调 `self.run_code`。
    try:
        import v3.infra.sandbox as SB
        src = inspect.getsource(SB.DaytonaSandboxManager.take_screenshot)
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.strip().startswith("#"))
        _bad = "self.sandbox.code_interpreter.run_code(screenshot_code)" in code
        _good = "self.run_code(screenshot_code" in code
        ok = _good and not _bad
        _record("L2", "★take_screenshot 走统一封装 run_code（超时+error字段合并）",
                ok, f"走裸SDK={_bad} 走统一封装={_good}")
    except Exception as e:
        _record("L2", "★take_screenshot 走统一封装 run_code（超时+error字段合并）",
                False, repr(e))

    # ①b ★★ 铁律16：同一坏模式不止一处，扫**整个类**而不是只盯
    #    take_screenshot 这一个方法。允许裸调的只有三处：
    #    `run_code()` 自己的实现（它就是封装本体）、
    #    `create_sandbox` 里两处已经被 `_call_with_timeout` 包过的调用
    #    （建沙箱阶段沙箱对象还没就绪，走不了实例方法）。
    #    其余任何方法都不该再直接摸 `code_interpreter.run_code`。
    try:
        import v3.infra.sandbox as SB
        cls_src = inspect.getsource(SB.DaytonaSandboxManager)
        _lines = cls_src.splitlines()
        # run_code 自己的实现体是唯一允许裸调用的方法（它就是封装本体），
        # 先定位它的方法体范围（从 def 到下一个同缩进级 def 之前）好整体排除。
        _run_code_def_idx = next(
            i for i, ln in enumerate(_lines) if "def run_code(" in ln)
        # ★ 不能拿"下一个 def"当方法体结束——run_code 内部还定义了闲包函数
        #   `def _run():`，缩进比方法体深，同样以 "def " 开头，会把方法体
        #   提前截断（第一版就是栽在这里：150 行那个内部闲包调用被误判成
        #   "已经出了 run_code，是别的方法在裸调"）。按**缩进级别**判：
        #   方法体的下一个同级或更浅缩进的 `def ` 才是真正的方法边界。
        _def_indent = len(_lines[_run_code_def_idx]) - len(_lines[_run_code_def_idx].lstrip())
        _run_code_body_end = next(
            (i for i in range(_run_code_def_idx + 1, len(_lines))
             if _lines[i].strip().startswith("def ")
             and (len(_lines[i]) - len(_lines[i].lstrip())) <= _def_indent),
            len(_lines))
        _bad_lines = []
        for i, ln in enumerate(_lines):
            if "code_interpreter.run_code(" not in ln or ln.strip().startswith("#"):
                continue
            if _run_code_def_idx < i <= _run_code_body_end:
                continue  # run_code 自己的实现体，允许
            # ★ `_call_with_timeout(` 可能在**前一行**（多行 lambda 调用），
            #   同行检查会漏判——往上看 3 行找这个词，不能只查当前行。
            _preceding = "\n".join(_lines[max(0, i - 3):i + 1])
            if "_call_with_timeout(" in _preceding:
                continue  # 建沙箱阶段沙箱对象还没就绪、已被超时包装，允许
            _bad_lines.append(i + 1)
        ok = not _bad_lines
        _record("L2", "★★整个 DaytonaSandboxManager 类无遗留裸 SDK 调用（铁律16）",
                ok, f"仍裸调的行: {_bad_lines}" if _bad_lines else "全部已统一")
    except Exception as e:
        _record("L2", "★★整个 DaytonaSandboxManager 类无遗留裸 SDK 调用（铁律16）",
                False, repr(e))

    # ② 端到端：run_code 的 error 字段合并逻辑对截图这条路径同样生效 ——
    #    伪造一个"新版 SDK 把异常放 error 字段、stdout/stderr 都空"的场景，
    #    验证 take_screenshot 现在能把异常内容带出来，而不是只剩一句空话。
    try:
        import v3.infra.sandbox as SB

        class _FakeErr:
            name = "PlaywrightTimeoutError"
            value = "Timeout 30000ms exceeded waiting for page.goto"
            traceback = ""

        class _FakeResult:
            stdout = ""
            stderr = ""
            error = _FakeErr()

        class _FakeInterpreter:
            def run_code(self, code):
                return _FakeResult()

        class _FakeSandboxObj:
            code_interpreter = _FakeInterpreter()

        mgr = SB.DaytonaSandboxManager.__new__(SB.DaytonaSandboxManager)
        mgr._sandbox = _FakeSandboxObj()
        raised = None
        try:
            mgr.take_screenshot("http://x", "/tmp/x.png")
        except Exception as e:
            raised = e
        _msg = str(raised) if raised else ""
        # 走统一封装后，error 字段的内容应该出现在异常信息里；
        # 走裸 SDK（旧行为）则完全看不到 PlaywrightTimeoutError 这几个字。
        ok = raised is not None and "PlaywrightTimeoutError" in _msg
        _record("L2", "★★新版SDK的error字段内容不再丢失（截图失败不再是空话）",
                ok, f"异常信息={_msg[:150]!r}")
    except Exception as e:
        _record("L2", "★★新版SDK的error字段内容不再丢失（截图失败不再是空话）",
                False, repr(e))


def layer2_screenshot_visibility():
    """★★ 评审对象 ≠ 交付对象（2026-09-14，真机 32519bc8）。

    ★★ 现象：截图里 6 张图全在、多模态评审打 9 分，而用户打开只看到 4 张。
      根因是 Streamlit 的 `st.tabs` 把非当前面板留在 DOM 里、只用 CSS 隐藏，
      而截图那段"撑高视口 + full_page"会把隐藏面板一起截进来。
      ⇒ 整条评审回路在评一个**交付不出去的版本**：分数与用户所见脱钩。

    ★ 为什么删掉 tabs 还不够（这一层存在的理由）：
      tabs 只是这个失效**类**的一个实例。`st.expander`、`st.popover`、
      任何 CSS 隐藏容器都会复现同一件事。按控件名列黑名单必然漏下一种藏法，
      所以判据是**通用的可见性探测**（offsetParent + 尺寸 + display/visibility/
      opacity 逐级向上查），不问"页面上有没有 tabs"。

    ⚠ 判据的两个数必须都要：只数"可见几张"不够 —— 得跟 DOM 里的总数比，
      才能区分"图被藏了"和"图压根没生成"（后者是另一个 bug，修法完全不同）。
    """
    print("\n=== L2 截图可见性 = 用户所见（评审对象≠交付对象） ===")

    # ① 探测 JS 必须真的注入进截图代码，且是**合法 JS**。
    #    ⚠ 这条不是形式主义：JS 写错会掉进 `except` 分支被 print 成一行 WARN，
    #      于是 vis={} → total=0 → 守门恒不触发。整个修复静默失效，且没人会发现。
    try:
        import inspect
        import re as _re
        import v3.infra.sandbox as SB
        _src = inspect.getsource(SB.DaytonaSandboxManager.take_screenshot)
        has_probe = "js-plotly-plot" in _src and "charts_visible" in _src
        # 关键谓词都在（缺任一种就漏掉一类藏法）
        preds = all(k in _src for k in ("offsetParent", "getBoundingClientRect",
                                        "display", "visibility", "opacity"))
        _record("L2", "★可见性探测已注入截图代码，且覆盖四类隐藏判据",
                has_probe and preds,
                f"探测={has_probe} 判据齐全={preds}")
    except Exception as e:
        _record("L2", "★可见性探测已注入截图代码，且覆盖四类隐藏判据", False, repr(e))

    # ② 统计走独立属性、不混进 page_error。
    #    page_error 的语义是"页面 Streamlit 异常"，上层拿它当代码报错去重试；
    #    把"图被藏了"混进去 = 拿布局问题去重试代码，修错方向。
    try:
        import inspect
        import v3.infra.sandbox as SB
        _src = inspect.getsource(SB.DaytonaSandboxManager.take_screenshot)
        ok = ("last_shot_stats" in _src
              and "charts_total" in _src and "charts_visible" in _src)
        _record("L2", "★统计走 last_shot_stats（不混进 page_error 被当成代码报错）",
                ok, "")
    except Exception as e:
        _record("L2", "★统计走 last_shot_stats（不混进 page_error 被当成代码报错）",
                False, repr(e))

    # ③ ★★ visibility_mismatch 必须在 CodeGenState 里声明。
    #    LangGraph **静默丢弃** schema 外的 key（_plan / chart_metrics /
    #    chart_insights / _raw_model / user_intent 已栽过五次）。
    #    漏声明的表现不是报错，而是"这个守门恒不生效"——跟没修一样。
    try:
        from v3.analysis_agents.state import CodeGenState
        ok = "visibility_mismatch" in CodeGenState.__annotations__
        _record("L2", "★★visibility_mismatch 已在 CodeGenState 声明（LangGraph 丢字段第6次防线）",
                ok, "")
    except Exception as e:
        _record("L2", "★★visibility_mismatch 已在 CodeGenState 声明（LangGraph 丢字段第6次防线）",
                False, repr(e))

    # ④ ★★ 不一致时 visual_review_node 必须判**不通过**，而且要在多模态之前拦。
    #    一旦让 LLM 看了那张含隐藏面板的截图，它数到的就是"图全都在"→ 高分，
    #    那个分数与用户所见脱钩，正是要修的病。
    try:
        import inspect
        import v3.analysis_agents.graph.analysis_gen_code_subagent as GC
        _src = inspect.getsource(GC.create_analysis_subgraph)
        # ⚠ 必须锚**具体代码行**，不能锚 "visibility_mismatch" 这个词：
        #   它在守门上方的注释里也出现，find 会命中注释 →
        #   把守门挪到多模态之后这条断言照样 PASS（第一版就是这么假通过的）。
        #   也别先剥注释再 find：剥注释会连带打断多行字符串，两个锚点都变 -1，
        #   于是断言恒红（第二版栽在这）。直接在原文里锚唯一的那行赋值即是。
        _vm_at = _src.find('_vm = state.get("visibility_mismatch")')
        _llm_at = _src.find("result = review_screenshot(")
        ok = 0 < _vm_at < _llm_at
        _record("L2", "★★可见性不一致在多模态评审【之前】就判负（不让LLM看隐藏面板）",
                ok, f"守门位置={_vm_at} 多模态调用={_llm_at}")
    except Exception as e:
        _record("L2", "★★可见性不一致在多模态评审【之前】就判负（不让LLM看隐藏面板）",
                False, repr(e))

    # ⑤ ★ 判据行为：四个场景（含 tabs 之外的藏法）都要判对。
    #    用 DOM 桩跑同一套谓词 —— 沙箱里才有 playwright，本机跑不了真浏览器，
    #    但谓词逻辑本身是可确定性验证的，不能因为"跑不了真浏览器"就不验。
    #    ⚠ 桩里的谓词是从 sandbox.py 抄的；改那边要同步改这里（②已守住关键词在不在）。
    try:
        def _probe(all_ids, styles, parents, rects, offset_parents):
            def gcs(el):
                return styles.get(el, {"display": "block", "visibility": "visible",
                                       "opacity": "1", "position": "static"})
            vis = []
            for el in all_ids:
                if not offset_parents.get(el) and gcs(el)["position"] != "fixed":
                    continue
                r = rects[el]
                if r[0] < 2 or r[1] < 2:
                    continue
                n, hidden = el, False
                while n and n != "body":
                    s = gcs(n)
                    if (s["display"] == "none" or s["visibility"] == "hidden"
                            or float(s.get("opacity", "1")) < 0.05):
                        hidden = True
                        break
                    n = parents.get(n)
                if not hidden:
                    vis.append(el)
            return len(all_ids), len(vis)

        ids = [f"c{i}" for i in range(1, 7)]
        R = (400, 300)
        rects = {c: R for c in ids}
        op = {c: True for c in ids}
        # A) tabs：后 2 张在 display:none 面板里
        a = _probe(ids, {"tab1": {"display": "none", "visibility": "visible",
                                  "opacity": "1", "position": "static"}},
                   {**{c: "tab0" for c in ids[:4]}, **{c: "tab1" for c in ids[4:]},
                    "tab0": "body", "tab1": "body"}, rects, op)
        # B) 两列网格：全可见
        grid = {**{c: "g" for c in ids}, "g": "body"}
        b = _probe(ids, {}, grid, rects, op)
        # C) expander 折叠（visibility:hidden）—— tabs 之外的藏法也要抓到
        c = _probe(ids, {"ex": {"display": "block", "visibility": "hidden",
                                "opacity": "1", "position": "static"}},
                   {**{x: "g" for x in ids[:4]}, **{x: "ex" for x in ids[4:]},
                    "g": "body", "ex": "body"}, rects, op)
        # D) 有 1 张零尺寸（还没渲染完）→ 不算可见
        d = _probe(ids, {}, grid, {**rects, "c6": (0, 0)}, op)
        ok = a == (6, 4) and b == (6, 6) and c == (6, 4) and d == (6, 5)
        _record("L2", "★★判据四场景判对（tabs隐藏/全可见/expander折叠/零尺寸）", ok,
                f"tabs={a} 网格={b} expander={c} 零尺寸={d}")
    except Exception as e:
        _record("L2", "★★判据四场景判对（tabs隐藏/全可见/expander折叠/零尺寸）",
                False, repr(e))


def layer2_lesson_retrieval():
    """★★ 教训检索层（9.13 计划第二步，2026-09-14）。

    这一层要钉住的是**"判据只有一份"**。改动前读侧有两份各自自洽的判据：
      · `memory_agent.get_lessons_for_stage`  按 skill + schema 指纹
      · `skill_scope.collect_rule_evidence`   按列名 + file 指纹，自己遍历目录
    两份各自都对，一起改就漂移 —— 9.13 第六节第 5 条那个"证据恒空、全程不报错"
    的 bug 就是这么复发的（B1 已经修过一次）。

    ★ 断言的落点刻意不是"函数存在"，而是：
      ① 两个老入口的**实现真的搬走了**（源码里不再有自己的遍历/排序）
      ② `_strip_version_suffix` 在**检索层内部**，不在薄壳里
         —— 留在薄壳里，将来的向量实现会绕过它，而绕过去是静默的
      ③ 分级真的分得出来（端到端造四种数据，不是查函数签名）
      ④ "不知道"不等于"已知是别份数据"（这是我实做时自己踩的：
         不传 profile 时给所有教训扣了"来自其他数据集"的标注）
    """
    print("\n=== L2 教训检索层（判据收口 + 三级降级） ===")

    import inspect
    import json as _json
    import shutil as _sh
    import tempfile
    from pathlib import Path

    # ---- ① 两个老入口变薄壳：实现搬走，不是复制一份 ----
    #   ⚠ 这条防的是"新模块建好了、老函数照旧自己干"——那样就是**三份**判据，
    #     比改之前更糟，且两份都跑得通、测试全绿。
    try:
        import v3.agents.memory_agent as _MA
        import v3.tools.skill_scope as _SC
        _g = inspect.getsource(_MA.get_lessons_for_stage)
        _c = inspect.getsource(_SC.collect_rule_evidence)

        # 薄壳必须调检索层
        _g_calls = "retrieve_lessons" in _g
        _c_calls = "lesson_retrieval" in _c
        # 薄壳里**不能**再有自己的遍历/分级：这几个是搬走前的特征代码
        _g_clean = ("iter_lesson_records" not in _g
                    and "schema_fingerprint" not in _g
                    and "same_table" not in _g)
        _c_clean = ("iter_lesson_records" not in _c
                    and "partition" not in _c)
        ok = _g_calls and _c_calls and _g_clean and _c_clean
        _record("L2", "★★两个读侧入口都变薄壳（实现搬走，不是又多一份判据）", ok,
                f"get_lessons调检索层={_g_calls} scope调检索层={_c_calls} "
                f"get_lessons无残留={_g_clean} scope无残留={_c_clean}")
    except Exception as e:
        _record("L2", "★★两个读侧入口都变薄壳（实现搬走，不是又多一份判据）",
                False, repr(e))

    # ---- ② _strip_version_suffix 在检索层内部（9.13 第六节第 3 条）----
    #   变体名 viz_category_v2 要还原成根名才查得到教训（教训挂根 skill）。
    #   ★ 必须在检索层**里面**：放在薄壳里，向量那条路会绕过它，
    #     而绕过去的表现是"升级过的 skill 教训池突然空了"——静默。
    try:
        import v3.tools.lesson_retrieval as LR
        # 检索层自己有这个函数，且 search_lessons 真的调了它
        _has = callable(getattr(LR, "strip_version_suffix", None))
        _used = "strip_version_suffix" in inspect.getsource(LR.search_lessons)
        # 老名字仍在（外部有引用），但必须是**转发**而不是第二份正则
        _shell = inspect.getsource(_MA._strip_version_suffix)
        _fwd = "strip_version_suffix" in _shell and "re.match" not in _shell
        # 行为：变体名与根名查到同一条
        _rules = all(LR.strip_version_suffix(a) == b for a, b in (
            ("viz_category_v2", "viz_category"), ("viz_trend", "viz_trend"),
            ("ann_classification_v7", "ann_classification"), ("", "")))
        ok = _has and _used and _fwd and _rules
        _record("L2", "★剥版本号在检索层内部（薄壳只转发，不留第二份正则）", ok,
                f"检索层有={_has} search调用={_used} 薄壳是转发={_fwd} 规则={_rules}")
    except Exception as e:
        _record("L2", "★剥版本号在检索层内部（薄壳只转发，不留第二份正则）",
                False, repr(e))

    # ---- ③ 三级降级端到端：造四份真实记录，看分级与排序 ----
    #   ★ 不查签名、不 mock：走 write_lesson 真写盘，再让 search_lessons 真读。
    #     "两边都自洽、拼起来对不上号"是本项目最常见的失效形态（铁律 1）。
    _tmp = Path(tempfile.mkdtemp(prefix="lesson_retr_"))
    try:
        from v3.tools.lesson_meta import build_lesson_meta, write_lesson
        import v3.tools.lesson_retrieval as LR
        _d = _tmp / "lessons"

        def _put(cols: list[tuple[str, str]], text: str, uintent: str):
            prof = {"row_count": 100, "column_count": len(cols),
                    "columns": [{"name": n, "dtype": t} for n, t in cols]}
            write_lesson(_d, "p", {
                "skill": "viz_correlation", "lesson": text,
                **build_lesson_meta(intent="analysis", profile=prof,
                                    user_intent=uintent, stage="s"),
            })

        # 本表（4 列）
        _self_cols = [("订单日期", "datetime64[ns]"), ("销售额", "float64"),
                      ("地区", "object"), ("客户ID", "int64")]
        _put(_self_cols, "本表：地区是维度不是度量", "看各地区销售趋势")
        # 结构相似（共 3 列 / 5 列并集 → Jaccard 0.6 ≥ 0.5，共同列 3 ≥ 2）
        _put([("订单日期", "datetime64[ns]"), ("销售额", "float64"),
              ("地区", "object"), ("渠道", "object")],
             "相似表：日期列要先 to_datetime", "看各渠道销售趋势")
        # 完全不同的表，但用户诉求措辞接近
        _put([("月收入", "object"), ("信用评分", "object")],
             "同诉求：object 列不能做散点", "看各地区销售趋势对比")
        # 完全不沾
        _put([("零件号", "object"), ("库存", "int64")],
             "无关：库存快照没有时间维度", "查一下仓库还剩多少货")

        _prof = {"row_count": 100, "column_count": 4,
                 "columns": [{"name": n, "dtype": t} for n, t in _self_cols]}
        hits = LR.search_lessons("viz_correlation", limit=10, profile=_prof,
                                 intent="analysis",
                                 user_intent="看各地区销售趋势",
                                 lesson_dir=_d)
        tiers = {h["record"]["lesson"][:2]: h["tier"] for h in hits}
        order = [h["tier"] for h in hits]
        ok = (len(hits) == 4
              and tiers.get("本表") == "exact"
              and tiers.get("相似") == "similar_table"
              and tiers.get("同诉") == "similar_intent"
              and tiers.get("无关") == "other"
              and order == ["exact", "similar_table", "similar_intent", "other"])
        _record("L2", "★★三级降级端到端判对且顺序正确（真写盘再真检索）", ok,
                f"分级={tiers} 顺序={order}")

        # ③b ★★ 四级**都返回**，不做过滤。
        #   "别份数据上的教训"不等于错的教训 —— 形态性规则（skill_scope 判
        #   morphological 的那类）本来就跨数据成立，过滤掉等于把真证据扔了。
        #   ⚠ 这条与上面那条不能合并：上面只看"分级对不对"，
        #     一个"把 other 级悄悄丢掉"的实现在上面照样能过。
        _texts = LR.retrieve_lessons("viz_correlation", limit=10, profile=_prof,
                                     intent="analysis",
                                     user_intent="看各地区销售趋势",
                                     lesson_dir=_d)
        _kept = len(_texts) == 4
        _self_no_note = bool(_texts) and "其他数据集" not in _texts[0]
        _others_noted = all("其他数据集" in t for t in _texts[1:])
        ok = _kept and _self_no_note and _others_noted
        _record("L2", "★★非精确级全部保留、只加标注（过滤会丢掉形态性规则）", ok,
                f"保留={len(_texts)}/4 本表无标注={_self_no_note} "
                f"异表全标注={_others_noted}")

        # ③c ★★ "不知道" ≠ "已知是别份数据"（我实做时自己踩的那个）。
        #   不传 profile/user_intent 时**没有依据**断定教训来自别份数据；
        #   扣上"来自其他数据集"是向 LLM 陈述未经证实的事，
        #   且会让所有教训都带不可信标记 = 等于全都不可信。
        #   （同类判据错误 2026-09-12 记过一次：兜底分支不能对"合法未知"
        #   和"非法输入"同样反应。）
        _blind = LR.retrieve_lessons("viz_correlation", limit=10,
                                     intent="analysis", lesson_dir=_d)
        _blind_tiers = {h["tier"] for h in LR.search_lessons(
            "viz_correlation", limit=10, intent="analysis", lesson_dir=_d)}
        ok = (len(_blind) == 4
              and not any("其他数据集" in t for t in _blind)
              and _blind_tiers == {"unknown"})
        _record("L2", "★★无线索时判 unknown 且不加标注（不把『不知道』说成『已知不同』）",
                ok, f"条数={len(_blind)} 级别={_blind_tiers} "
                    f"带标注={[t[-12:] for t in _blind if '其他数据集' in t]}")

        # ③d 相似表门槛不能松到"随便两张表都算相似"。
        #   ⚠ 只有一个共同列（如都有 id）时必须落到 other —— 松了这一级
        #     就等于没分级，异表教训会挤到本表教训前面（那正是串味）。
        _put([("客户ID", "int64"), ("投诉内容", "object"), ("处理人", "object")],
             "只共 1 列：投诉文本不能做数值统计", "看客户投诉")
        _h2 = {h["record"]["lesson"][:4]: h["tier"] for h in LR.search_lessons(
            "viz_correlation", limit=10, profile=_prof, intent="analysis",
            lesson_dir=_d)}
        ok = _h2.get("只共 1") == "other"
        _record("L2", "★相似表门槛：只共 1 列不算相似（松了等于没分级）", ok,
                f"判为={_h2.get('只共 1')}")
    except Exception as e:
        _record("L2", "★★三级降级端到端判对且顺序正确（真写盘再真检索）",
                False, repr(e))
    finally:
        _sh.rmtree(_tmp, ignore_errors=True)

    # ---- ④ scope 判定搬进检索层后仍用**老指纹**数份数 ----
    #   ★ 换成 schema 指纹会把"同表多几行"也算一份新证据 = 给形态性判定放水，
    #     而放水的代价是把某用户的业务语境固化成全体用户的规则。
    #     这条断言的价值：搬家时最容易顺手"统一成新指纹"，而那会静默变松。
    #   ⚠ 判据必须落在**代码**上而不是源码文本：本函数的 docstring 里就写着
    #     "不是 schema_fingerprint"（解释为什么不能用），裸 `in _src` 会被这句话
    #     判成"误用了新指纹"。第一版就是这么假失败的 —— 同样的错在 9-14 的
    #     可见性断言上已经犯过两次（锚点落在注释/多行字符串里）。
    #     ⇒ 用 ast 去掉 docstring 再 unparse，注释与文档串都不在里面。
    try:
        import ast as _ast
        import textwrap as _tw
        import v3.tools.lesson_retrieval as LR
        _fn = _ast.parse(_tw.dedent(inspect.getsource(LR.collect_rule_evidence))).body[0]
        if (_fn.body and isinstance(_fn.body[0], _ast.Expr)
                and isinstance(_fn.body[0].value, _ast.Constant)
                and isinstance(_fn.body[0].value.value, str)):
            _fn.body = _fn.body[1:]          # 砍掉 docstring
        _code = _ast.unparse(_fn)
        _old = "file_fingerprint" in _code
        _new = "schema_fingerprint" in _code
        ok = _old and not _new
        _record("L2", "★scope 证据仍数 file_fingerprint（换 schema 指纹=放水）", ok,
                f"用老指纹={_old} 误用新指纹={_new}")
    except Exception as e:
        _record("L2", "★scope 证据仍数 file_fingerprint（换 schema 指纹=放水）",
                False, repr(e))

    # ---- ④b 目录来源仍由 skill_scope 显式传下去（打桩点不能失效）----
    #   verify 的 ⑩~⑫ 打的桩是 `skill_scope._lessons_dir`。薄壳若不把目录传下去，
    #   检索层就会去读**生产目录** —— 表现是"打了桩但测的是真实世界"，
    #   一种典型的假绿（本项目已栽过：打桩泄漏到后续断言）。
    try:
        import v3.tools.skill_scope as _SC
        _c = inspect.getsource(_SC.collect_rule_evidence)
        ok = "_lessons_dir()" in _c and "lesson_dir=" in _c
        _record("L2", "★薄壳把目录显式传给检索层（否则打桩失效、测的是生产目录）",
                ok, f"传目录={ok}")
    except Exception as e:
        _record("L2", "★薄壳把目录显式传给检索层（否则打桩失效、测的是生产目录）",
                False, repr(e))

    # ---- ⑤ ★★ user_intent 真的被喂进来了（第③级的输入）----
    #   ⚠ 这条是这一层最要紧的：第③级实现得再对，没人喂用户原话就是
    #     "写了没人走"——本项目已栽 6 次（active / _raw_model / layout_type=tabs / ...）。
    #     判据必须落在**生产调用方的源码**上，不是检索层自己。
    try:
        _sites = []
        for mod, fn in (
            ("v3.analysis_agents.graph.analysis_gen_code_subagent", None),
            ("v3.analysis_agents.graph.analysis_subagent", None),
            ("v3.analysis_agents.agents.skill_select", None),
            ("v3.agents.skill_gen_agent", None),
            ("v3.ann_agents.agents.skill_select", None),
            ("v3.ann_agents.agents.skill_rewrite", None),
            ("v3.script_agents.agents.script_skill_gen", None),
        ):
            import importlib
            _m = importlib.import_module(mod)
            _s = inspect.getsource(_m)
            # 该模块里出现 get_lessons_for_stage/_load_lessons 调用的地方，
            # 附近必须带 user_intent=
            if "user_intent=" not in _s:
                _sites.append(mod.rsplit(".", 1)[-1])
        ok = not _sites
        _record("L2", "★★7 处教训读侧调用方都喂了 user_intent（否则第③级恒空）",
                ok, "缺: " + ", ".join(_sites) if _sites else "7/7 已喂")
    except Exception as e:
        _record("L2", "★★7 处教训读侧调用方都喂了 user_intent（否则第③级恒空）",
                False, repr(e))

    # ---- ⑤a2 ★★ 喂进教训层的必须是**原话**（user_raw），不是 route 重写句 ----
    #   ⚠ 上面那条只检查"带了 user_intent= 这个关键字"，**分辨不出喂的是哪个值** ——
    #     2026-09-15 真机两轮就栽在这里：7 处全都"喂了"，但喂的全是
    #     `state["user_intent"]`（route 层 cleaned_query，LLM 重写句），
    #     于是第③级 similar_intent 一次都没触发过，日志只显示 other，不报错。
    #   实测代价（千问 flash）：同一诉求 原话 0.657 / 重写句 0.420（阈值 0.45），
    #     而**两份完全不同的表**的重写句彼此 0.616 —— 信噪是反的，调阈值救不回来。
    #   ★ `lesson_meta.py` 的字段注释一直写着"用户原话，不是 LLM 转写过的"，
    #     所以这是**读了但读的是错的那个**，不是"写了没人读"。
    #   ⚠⚠ 判据必须**数个数**，不能只问"模块里出现过 user_raw 吗" ——
    #     第一版就是那么写的，把 skill_select 的一处退回重写句之后**照样绿**
    #     （那个模块有两处，另一处顶住了断言）。铁律 15 当场逮到。
    #     每个模块要求的处数写死在下面这张表里。
    _EXPECT = {
        "v3.analysis_agents.agents.skill_select": 2,            # _consult_lessons + skill_gen_graph.invoke
        "v3.analysis_agents.graph.analysis_subagent": 3,        # CodeGenState + upgrade查询 + 子图invoke
        "v3.ann_agents.agents.skill_select": 1,
        "v3.ann_agents.agents.skill_rewrite": 1,
        "v3.ann_agents.agents.mining_memory": 1,
        "v3.script_agents.agents.script_skill_gen": 1,
        "v3.script_agents.agents.script_memory": 1,
    }
    try:
        _bad = []
        for mod, want in _EXPECT.items():
            _flat = inspect.getsource(
                importlib.import_module(mod)).replace(" ", "").replace("\n", "")
            short = mod.rsplit(".", 1)[-1]
            # 又接回重写句了（只看**关键字实参**形式，那是喂检索层/写侧的调用形状）。
            # ⚠ 刻意**不**禁 `"user_intent": state.get("user_intent"` 这种字典形式：
            #   analysis_subagent 里有一处正是它 —— 喂 `ui_design_subgraph` 的，
            #   而 ui_design 是 **prompt 消费方，本来就该拿重写后的干净句**。
            #   第一版把字典形式一起禁了，当场把这处合法代码判成违规
            #   （判据自己过宽，同 ㉔b 那条 `or ""` 的毛病）。
            #   ⇒ 字典形式里真正该管的是"喂 skill_gen 子图那一处"，
            #     它由下面的处数（want）来保证，不靠这条黑名单。
            if 'user_intent=state.get("user_intent"' in _flat:
                _bad.append(short + "(接回了重写句)")
            got = _flat.count('state.get("user_raw"')
            if got < want:
                _bad.append(f"{short}(取user_raw {got}/{want}处)")
        ok = not _bad
        _record("L2", "★★喂教训层的每一处都取用户原话 user_raw（按处数核）",
                ok, "问题: " + ", ".join(_bad) if _bad else
                f"{sum(_EXPECT.values())} 处全对")
    except Exception as e:
        _record("L2", "★★喂教训层的每一处都取用户原话 user_raw（按处数核）",
                False, repr(e))

    # ---- ⑤a3 supervisor 三个产教训的分支都传了 user_raw，且**不拿 cleaned 顶替** ----
    #   ⚠ 传了 cleaned 等于什么都没改（值仍是重写句）；
    #     兜底也不能填"通用数据分析"之类 —— 那是拿用户没说过的话去算语义相似度，
    #     会让所有任务互相"相似"，比查不到更糟。
    try:
        _flat = inspect.getsource(
            importlib.import_module("v3.graph.supervisor")).replace(" ", "")
        n_raw = _flat.count('"user_raw":state.get("user_message"')
        no_cleaned = '"user_raw":cleaned' not in _flat
        # 三个子系统的 state 都声明了 user_raw（LangGraph 静默丢 schema 外 key）
        _declared = []
        for mod, cls in (("v3.analysis_agents.state", "SupervisorState"),
                         ("v3.ann_agents.state", "MiningState"),
                         ("v3.script_agents.state", "ScriptState")):
            _c = getattr(importlib.import_module(mod), cls)
            _declared.append("user_raw" in _c.__annotations__)
        ok = n_raw >= 3 and no_cleaned and all(_declared)
        _record("L2", "★supervisor 三分支传 user_raw(取 user_message) + 三个 state 都声明",
                ok, f"传了{n_raw}处 未用cleaned={no_cleaned} 声明={_declared}")
    except Exception as e:
        _record("L2", "★supervisor 三分支传 user_raw(取 user_message) + 三个 state 都声明",
                False, repr(e))

    # ---- ⑤a4 三个子系统查阅完都发 lessons_consulted，0 条也发人话 ----
    #   2026-09-18：analysis 一直有事件但前端没画；mining 只打日志；
    #   script 把条数夹在 skill_generated.lessons_used 里且 N=0 不渲染。
    #   用户真机因此以为 ANN/脚本「没有查历史教训」。
    try:
        _ok_sites = []
        _bad = []
        for mod, extra in (
            ("v3.analysis_agents.agents.skill_select", '"lessons_consulted"'),
            ("v3.ann_agents.agents.skill_select", '"lessons_consulted"'),
            ("v3.script_agents.agents.script_skill_gen", '"lessons_consulted"'),
        ):
            _s = inspect.getsource(importlib.import_module(mod))
            short = mod.rsplit(".", 1)[-1]
            if extra not in _s:
                _bad.append(short + "(没发事件)")
                continue
            if "目前暂时没有可借鉴的历史经验" not in _source_with_i18n_text(_s):
                _bad.append(short + "(0条文案不对)")
                continue
            _ok_sites.append(short)
        # SSE 白名单：mining/script 不登记会被降成无名 progress
        import v3.main as _mainmod
        if "lessons_consulted" not in _mainmod._MINING_SSE_EVENTS:
            _bad.append("mining白名单")
        if "lessons_consulted" not in _mainmod._SCRIPT_SSE_EVENTS:
            _bad.append("script白名单")
        ok = not _bad
        _record("L2", "★★三子系统查阅完都发 lessons_consulted（0 条也说『暂时没有』）",
                ok, "问题: " + ", ".join(_bad) if _bad else f"{len(_ok_sites)}/3 + 白名单")
    except Exception as e:
        _record("L2", "★★三子系统查阅完都发 lessons_consulted（0 条也说『暂时没有』）",
                False, repr(e))

    # ⑤b ★★ SkillGenState 声明了 user_intent。
    #   LangGraph **静默丢弃** schema 外的 key —— 父图 invoke 时传了、
    #   状态里没声明，等于没传，而且不报错（本项目第 7 例）。
    #   ⚠ 判据要两头都验：声明了没人传 = 恒空；传了没声明 = 也恒空。
    try:
        import v3.agents.skill_gen_agent as _SG
        _declared = "user_intent" in getattr(_SG.SkillGenState, "__annotations__", {})
        _consumed = "user_intent" in inspect.getsource(_SG.create_skill_gen_subgraph)
        _passed_by = []
        for mod in ("v3.analysis_agents.graph.analysis_subagent", "v3.analysis_agents.agents.skill_select"):
            import importlib
            # ★ 2026-09-15：父图传的值从 state["user_intent"]（route 重写句）
            #   换成 state["user_raw"]（用户原话）。SkillGenState 的字段名不变
            #   —— 它的唯一消费方是 memory_query_node 的第③级，要的就是原话。
            _s = inspect.getsource(importlib.import_module(mod)).replace(" ", "")
            if '"user_intent":state.get("user_raw"' in _s:
                _passed_by.append(mod.rsplit(".", 1)[-1])
        ok = _declared and _consumed and len(_passed_by) == 2
        _record("L2", "★★SkillGenState 声明 user_intent 且两个父图都真的传了",
                ok, f"已声明={_declared} 子图读={_consumed} 父图传={_passed_by}")
    except Exception as e:
        _record("L2", "★★SkillGenState 声明 user_intent 且两个父图都真的传了",
                False, repr(e))


def layer2_lesson_vectorstore():
    """★★ 教训向量索引（9.13 计划第三步，2026-09-14）。

    这一层最容易得的病是**"看起来接上了，其实从来没生效"** ——
    向量检索"查不到东西"与"库是空的""没启用"三种情形的外部表现一模一样。
    所以断言的落点不是"函数存在"，而是四件可观测的事：

      ① **不可用时行为与启用前逐字节一致**（不是"大致一样"）。
         用同一份数据跑两遍：关开关 / 开开关但让 embedding 抛异常，
         结果必须与规则版完全相同。
      ② **只提级不降级**：规则判 ①②③ 的记录，向量给什么分都不许改级。
         这条防的是"配了 embedding 之后某些教训反而读不到"。
      ③ **距离要转成相似度**。Chroma 在 cosine 空间返回的是距离（1-相似度），
         当成分数用会让门槛方向反过来 —— 挑出最不相关的几条，且不报错。
      ④ **id 与写侧判重同源**：同一条教训 count 加一不许产生第二个向量。

    ★ 全程用假 embedding（确定性向量），不打真 API：判据要能在断网机器上跑。
      真模型只在 `--llm` 那层碰一次（阈值是实测定的，记在 config 里）。
    """
    print("\n=== L2 教训向量索引（第③级增强：只提级、失败即降级） ===")

    import importlib
    import inspect
    import json as _json
    import shutil as _sh
    import tempfile
    from pathlib import Path

    import v3.agents.memory_agent as _MA
    import v3.tools.lesson_retrieval as _LR
    import v3.tools.lesson_vectorstore as _LV

    def _write(d: Path, intent: str, fp: str, recs: list[dict]):
        p = d / intent
        p.mkdir(parents=True, exist_ok=True)
        with open(p / f"{fp}.jsonl", "a", encoding="utf-8") as f:
            for r in recs:
                f.write(_json.dumps(r, ensure_ascii=False) + "\n")

    # 三条教训：都不是"本表"、列名也不沾 → 规则一律判 other。
    # 其中 A 的用户原话与查询同类、C 完全无关 —— 向量该只把 A 提级。
    _RECS = [
        {"skill": "viz_trend", "lesson": "教训A：不要用员工编号做X轴",
         "intent": "analysis", "schema_fingerprint": "fpA",
         "table_shape": {"columns": ["部门", "金额"]},
         "user_intent": "分析一下各部门的销售额情况", "stage": "chart_unrealizable",
         "dedupe_key": "a|viz_trend|bar|员工编号||chart_unrealizable", "count": 1},
        {"skill": "viz_trend", "lesson": "教训B：不要用订单号做X轴",
         "intent": "analysis", "schema_fingerprint": "fpB",
         "table_shape": {"columns": ["城市", "人数"]},
         "user_intent": "看看近几个月卖得怎么样", "stage": "chart_unrealizable",
         "dedupe_key": "a|viz_trend|line|订单号||chart_unrealizable", "count": 1},
        {"skill": "viz_trend", "lesson": "教训C：标签泄露要剔除",
         "intent": "analysis", "schema_fingerprint": "fpC",
         "table_shape": {"columns": ["温度", "湿度"]},
         "user_intent": "今天天气怎么样", "stage": "chart_unrealizable",
         "dedupe_key": "a|viz_trend|scatter|温度||chart_unrealizable", "count": 1},
    ]
    # 查询侧的画像：与三条记录的指纹/列名都不沾，逼规则落到 other。
    _PROFILE = {"row_count": 10, "column_count": 2,
                "columns": [{"name": "毫不相干列一", "dtype": "int64"},
                            {"name": "毫不相干列二", "dtype": "object"}]}
    _QUERY = "帮我看下每个部门的营收对比"

    def _fake_promote(scores: dict[str, float]):
        """造一个 promote_by_intent 替身，按 lesson 正文关键字给分。"""
        def _f(records, user_intent, *, lesson_dir, intent=None):
            out = {}
            for r in records:
                for kw, sc in scores.items():
                    if kw in str(r.get("lesson") or ""):
                        out[_LV.record_uid(r)] = sc
            return out
        return _f

    def _tiers(tmp: Path, **kw):
        # ★ 取 [:3] = "教训A"。别拿 [:4]，那会带上全角冒号，
        #   与下面的字面量对不上 —— 判据自己写错的话，测的是拼写不是行为。
        hits = _LR.search_lessons("viz_trend", limit=10, lesson_dir=tmp, **kw)
        return [(h["record"]["lesson"][:3], h["tier"], round(h["score"], 3))
                for h in hits]

    tmp = Path(tempfile.mkdtemp(prefix="lessonvec_"))
    _orig_promote = _LV.promote_by_intent
    try:
        _write(tmp, "analysis", "fpA", [_RECS[0]])
        _write(tmp, "analysis", "fpB", [_RECS[1]])
        _write(tmp, "analysis", "fpC", [_RECS[2]])

        # ---- 基线：向量不可用（关开关）时的规则结果 ----
        _LV._reset_for_test()
        os.environ["EMBEDDING_ENABLED"] = "false"
        base = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        # 三条都该是 other（指纹不同、列名不沾；用户原话的二元组交集也够不上 0.3）
        ok = len(base) == 3 and {t for _, t, _ in base} == {"other"}
        _record("L2", "基线：向量关闭时三条教训规则判 other（提级前的对照）",
                ok, str(base))

        # ---- ① 关开关 = 与规则版逐字节一致 + 降级原因说得清且只喊一次 ----
        _LV._reset_for_test()
        os.environ["EMBEDDING_ENABLED"] = "false"
        got = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        why = _LV.disabled_reason()
        # ★ "用户主动关闭"必须与"配错了"在措辞上分得开 —— 两者日志长一样的话，
        #   "我明明开了却没生效"就无从排查（同 unknown≠other 那条原则）。
        ok = got == base and why is not None and "false" in why and "非故障" in why
        _record("L2", "★EMBEDDING_ENABLED=false → 结果与规则版逐字节一致，"
                      "且降级原因写明'非故障'",
                ok, f"一致={got == base} 原因={why}")

        # ---- ①b 探测失败（模型名/端点错）也必须逐字节一致，且是 error 级 ----
        _LV._reset_for_test()
        os.environ["EMBEDDING_ENABLED"] = "true"
        os.environ["EMBEDDING_MODEL_NAME"] = "根本不存在的模型名"
        os.environ["EMBEDDING_BASE_URL"] = "http://127.0.0.1:1/v1"
        os.environ["EMBEDDING_API_KEY"] = "sk-invalid"
        got = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        why = _LV.disabled_reason()
        ok = got == base and why is not None and "根本不存在的模型名" in why
        _record("L2", "★探测失败（端点不通）→ 结果与规则版一致，且原因里带出模型名",
                ok, f"一致={got == base} 原因={str(why)[:80]}")

        # ---- ② 向量只提级：other → similar_intent，且只抬该抬的那条 ----
        _LV._reset_for_test()
        _LV.promote_by_intent = _fake_promote({"教训A": 0.72})
        got = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        d = dict((k, (t, s)) for k, t, s in got)
        ok = (d.get("教训A") == ("similar_intent", 0.72)
              and d.get("教训B", (None,))[0] == "other"
              and d.get("教训C", (None,))[0] == "other"
              # 提级后必须排到前面（级别优先）
              and got[0][0] == "教训A")
        _record("L2", "★★向量提级：只有语义相近那条 other→similar_intent 并排到最前",
                ok, str(got))

        # ---- ②b 提级后标注变了（下游 prompt 靠它识别来源）----
        _LV._reset_for_test()
        _LV.promote_by_intent = _fake_promote({"教训A": 0.72})
        hits = _LR.search_lessons("viz_trend", limit=10, lesson_dir=tmp,
                                  profile=_PROFILE, intent="analysis",
                                  user_intent=_QUERY)
        hA = next(h for h in hits if "教训A" in str(h["record"]["lesson"]))
        ok = "用户诉求相近" in hA["note"]
        _record("L2", "提级后标注改成'用户诉求相近'（不是笼统的'其他数据集'）",
                ok, hA["note"])

        # ---- ②c ★★ 不许降级：规则判 exact 的，向量给 0 分也不动 ----
        #   这条防的是"配了 embedding 之后本表教训反而排后面"——
        #   开一个可选增强不该让任何一条教训比原先更难被读到。
        _LV._reset_for_test()
        # ★★ 给 exact 那条一个**低分**（0.10，远低于阈值），给 A 一个高分。
        #   ⚠ 第一版这里只给 A 打分 → `tier == "other"` 那道守卫**根本没被走到**，
        #     把守卫删掉断言照样绿（铁律 15 当场逮到）。要证明"不降级"，
        #     必须让向量对一条**已经是 exact 的记录**表态，而且表态得很难看。
        _LV.promote_by_intent = _fake_promote({"教训A": 0.99, "教训B": 0.10})
        # 让查询侧的指纹正好等于 B 的指纹 → B 应为 exact
        import v3.tools.lesson_meta as _LM
        _real_sfp = _LR.schema_fingerprint
        try:
            _LR.schema_fingerprint = lambda p: "fpB"      # noqa: E731
            got = _tiers(tmp, profile=_PROFILE, intent="analysis",
                         user_intent=_QUERY)
        finally:
            _LR.schema_fingerprint = _real_sfp
        d = dict((k, (t, s)) for k, t, s in got)
        ok = (d.get("教训B") == ("exact", 1.0)   # 级别与分数都没被 0.10 改掉
              and got[0][0] == "教训B"           # exact 仍排第一，没被 0.99 挤下去
              and d.get("教训A", (None,))[0] == "similar_intent")
        _record("L2", "★★只提级不降级：exact 不被向量改级/改分，也不被高分挤下去",
                ok, str(got))

        # ---- ②c2 规则已判 similar_intent 的，向量低分也不许把它拉下来 ----
        #   ⚠ 与上一条不是重复：那条守的是 exact（①级），这条守的是 ③ 级自己 ——
        #     向量恰恰是③的实现，"自己人"更容易被允许改自己，所以要单独钉。
        _LV._reset_for_test()
        _LV.promote_by_intent = _fake_promote({"教训A": 0.10})
        # 用与 A 的原话高度重叠的查询，让规则二元组自己就判到 ③
        got = _tiers(tmp, profile=_PROFILE, intent="analysis",
                     user_intent="分析一下各部门的销售额情况吗")
        d = dict((k, (t, s)) for k, t, s in got)
        ok = d.get("教训A", (None,))[0] == "similar_intent" and got[0][0] == "教训A"
        _record("L2", "★规则已判 similar_intent 的，向量给低分也不降级",
                ok, str(got))

        # ---- ②d 向量返回空（未达阈值）→ 与基线一致 ----
        _LV._reset_for_test()
        _LV.promote_by_intent = _fake_promote({})
        got = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        _record("L2", "向量一条都不达阈值 → 结果回到基线（不是报错、不是丢结果）",
                got == base, str(got))

        # ---- ②e promote 抛异常 → 也回到基线，且留下一行 warning ----
        _LV._reset_for_test()

        def _boom(*a, **k):
            raise RuntimeError("模拟向量库炸了")
        _LV.promote_by_intent = _boom
        got = _tiers(tmp, profile=_PROFILE, intent="analysis", user_intent=_QUERY)
        _record("L2", "★向量层抛异常 → 检索仍返回规则结果（不把主流程拖死）",
                got == base, str(got))

        # ---- ②f 没传 user_intent → 根本不该调向量（省一次网络往返）----
        _LV._reset_for_test()
        _called = []

        def _spy(records, user_intent, *, lesson_dir, intent=None):
            _called.append(user_intent)
            return {}
        _LV.promote_by_intent = _spy
        _tiers(tmp, profile=_PROFILE, intent="analysis")   # 不传 user_intent
        ok = not _called
        _record("L2", "没有用户原话时不调向量（没有可比的东西，别白花一次调用）",
                ok, f"调用次数={len(_called)}")

    finally:
        _LV.promote_by_intent = _orig_promote
        _LV._reset_for_test()
        for k in ("EMBEDDING_MODEL_NAME", "EMBEDDING_BASE_URL",
                  "EMBEDDING_API_KEY"):
            os.environ.pop(k, None)
        # ★ EMBEDDING_ENABLED 要**还原成 false**，不是 pop 掉。
        #   pop 等于把 main() 开头那道"离线层强制关向量"的闸拆了 ——
        #   后面的套件又会去真调 API，而那不会有任何报错。
        #   （下面 ②g 那条断言就是这么逮到本清理块的。）
        os.environ["EMBEDDING_ENABLED"] = "false"
        _sh.rmtree(tmp, ignore_errors=True)

    # ---- ②g ★★ 本套件（离线层）不许真的调 embedding API ----
    #   ⚠ 这条是实做时发现的真问题，不是洁癖：本文件从不 load_dotenv，但
    #     `layer2_chart_insights` 传递性 import 了 `v3.main`，那个模块**在模块级**
    #     load_dotenv() → .env 的真凭证进了本进程。第三步把向量接进
    #     `search_lessons` 之后，L2 立刻开始真调阿里云并在 %TEMP% 落 Chroma 库。
    #     花钱是小事，要紧的是**结果因环境而变**：断网机器上这些断言走另一条路径
    #     （同 verify_s4 依赖生产注册表状态那个毛病）。
    #   ⇒ `main()` 开头强制 EMBEDDING_ENABLED=false；这条断言守着那道闸还在。
    try:
        _mainsrc = inspect.getsource(importlib.import_module(
            "v3.tests.verify_sub_agents").main)
        _gate = 'EMBEDDING_ENABLED' in _mainsrc and '"false"' in _mainsrc
        # 且真的生效：此刻（main 已跑过）环境里就该是 false
        _now_off = os.environ.get("EMBEDDING_ENABLED") == "false"
        ok = _gate and _now_off
        _record("L2", "★★离线层强制关向量（v3.main 的模块级 load_dotenv 会漏真凭证进来）",
                ok, f"闸在={_gate} 当前值={os.environ.get('EMBEDDING_ENABLED')}")
    except Exception as e:
        _record("L2", "★★离线层强制关向量（v3.main 的模块级 load_dotenv 会漏真凭证进来）",
                False, repr(e))

    # ---- ③ 距离必须转成相似度（cosine 空间 Chroma 返回的是 1-相似度）----
    #   ⚠ 判据落在**代码**上而不是源码文本上：裸 `in 源码` 会被注释里的
    #     "1.0 - distance" 说明命中（9-14 已因此假失败过一次）。
    try:
        import ast as _ast
        _src = inspect.getsource(_LV.promote_by_intent)
        # 砍掉 docstring 再看代码里有没有 1.0 - distance 这个减法
        _fn = _ast.parse(_src).body[0]
        if (_fn.body and isinstance(_fn.body[0], _ast.Expr)
                and isinstance(_fn.body[0].value, _ast.Constant)):
            _fn.body.pop(0)
        _code = _ast.unparse(_fn)
        ok = ("1.0 - float(distance)" in _code or "1 - float(distance)" in _code)
        # 且必须真的按余弦空间建集合，否则这个换算是错的
        _store_src = inspect.getsource(_LV._get_store)
        ok = ok and "cosine" in _store_src
        _record("L2", "★距离→相似度换算存在且集合按 cosine 建（否则门槛方向会反过来）",
                ok, f"换算={ok}")
    except Exception as e:
        _record("L2", "★距离→相似度换算存在且集合按 cosine 建（否则门槛方向会反过来）",
                False, repr(e))

    # ---- ④ ★★ id 与写侧判重同源：count 加一不产生第二个向量 ----
    #   ⚠ 这条防的是"同一个坑踩 5 次 → 库里 5 份一样的向量"，
    #     那会让 top-k 名额被同一条教训占满（表现是"别的教训突然查不到"）。
    try:
        r1 = dict(_RECS[0])
        r2 = dict(_RECS[0]); r2["count"] = 5
        r2["last_seen"] = "2026-09-14 23:59:59"
        same = _LV.record_uid(r1) == _LV.record_uid(r2)
        # 换个判重键 → 必须是不同的 id
        r3 = dict(_RECS[0]); r3["dedupe_key"] = "a|viz_trend|bar|别的列||x"
        diff = _LV.record_uid(r1) != _LV.record_uid(r3)
        # 没有 dedupe_key 的老记录也算得出来（现算，与写侧同一个函数）
        r4 = {k: v for k, v in _RECS[0].items() if k != "dedupe_key"}
        computed = bool(_LV.record_uid(r4))
        ok = same and diff and computed
        _record("L2", "★★向量 id 取自写侧判重身份：count 变化不产生第二个向量",
                ok, f"count变化同id={same} 换键不同id={diff} 老记录可算={computed}")
    except Exception as e:
        _record("L2", "★★向量 id 取自写侧判重身份：count 变化不产生第二个向量",
                False, repr(e))

    # ---- ⑤ embed 的是 user_intent，不是 lesson 正文 ----
    #   ★ 这是与 9.13 原计划的偏差，实测定的（同义诉求 0.735 → 拼上正文掉到 0.314）。
    #     判据钉住它，否则"改回去 embed 正文"会让第③级悄悄失去分辨力。
    try:
        _src = inspect.getsource(_LV._doc_text)
        ok = "user_intent" in _src and "lesson" not in _src.split('"""')[-1]
        # 没有用户原话的记录不该进索引
        ok = ok and _LV._doc_text({"lesson": "有正文但没原话"}) == ""
        ok = ok and _LV._doc_text({"user_intent": "有原话"}) == "有原话"
        _record("L2", "★进索引的文本是 user_intent（不是 lesson 正文；无原话不入库）",
                ok, f"判据={ok}")
    except Exception as e:
        _record("L2", "★进索引的文本是 user_intent（不是 lesson 正文；无原话不入库）",
                False, repr(e))

    # ---- ⑥ WAL：Chroma 底下也是 SQLite，换库不等于并发自动解决 ----
    try:
        import sqlite3 as _sq
        tmp2 = Path(tempfile.mkdtemp(prefix="lessonvecwal_"))
        try:
            _LV._prepare_sqlite(tmp2)
            con = _sq.connect(str(tmp2 / "chroma.sqlite3"))
            mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            con.close()
            ok = str(mode).lower() == "wal"
            _record("L2", "★向量库预置 WAL（Chroma 本地模式底下是 SQLite，默认 delete）",
                    ok, f"journal_mode={mode}")
        finally:
            _sh.rmtree(tmp2, ignore_errors=True)
    except Exception as e:
        _record("L2", "★向量库预置 WAL（Chroma 本地模式底下是 SQLite，默认 delete）",
                False, repr(e))

    # ---- ⑥b ★ 查询向量缓存：同一句原话在本进程内只 embed 一次 ----
    #   ⚠ 这条守的是真浪费：一轮任务 `_consult_lessons` 要查 5 个 skill，
    #     而用户原话只有一句 —— 改缓存前实测 embed_query 5 次（4 次重复）。
    #   ★ 判据是**数调用次数**（打桩计数），不是看代码里有没有 dict。
    try:
        _calls = []

        class _CountEmb:
            def embed_query(self, t):
                _calls.append(t)
                return [1.0, 0.0]

            def embed_documents(self, ts):
                return [[1.0, 0.0] for _ in ts]

        _LV._reset_for_test()
        _LV._embeddings_cache.append(_CountEmb())
        v1 = _LV._embed_query_cached("同一句用户原话")
        v3 = _LV._embed_query_cached("同一句用户原话")
        v3 = _LV._embed_query_cached("换一句别的原话")
        ok = (len(_calls) == 2                      # 只为两种不同文本各调一次
              and v1 == v3 and v1 is not None and v3 is not None)
        _record("L2", "★查询向量缓存：同一句原话只 embed 一次（一轮任务 5→1）",
                ok, f"调用{len(_calls)}次(应2) 同句复用={v1 == v3}")
    except Exception as e:
        _record("L2", "★查询向量缓存：同一句原话只 embed 一次（一轮任务 5→1）",
                False, repr(e))
    finally:
        _LV._reset_for_test()

    # ---- ⑥c ★★ 不同教训目录不共用向量库（_vec_dir 必须带上目录名）----
    #   ⚠ 2026-09-16 逮到的真 bug：原实现 `父目录/lessons_vec` 丢掉了目录自己的名字，
    #     于是 %TEMP% 下任意两个教训目录**共用同一个向量库** ——
    #     新建的空目录 count 却是 33（别人灌的），而检索"看起来还是对的"
    #     （id 对不上的被 wanted 过滤掉，只是白查）。极其隐蔽。
    try:
        d1 = _LV._vec_dir(Path("/tmp/aaa"))
        d2 = _LV._vec_dir(Path("/tmp/bbb"))
        prod = _LV._vec_dir(Path("memory/lessons"))
        ok = (d1 != d2                                  # 不同目录不撞车
              and prod.name == "lessons_vec"            # 生产路径不变（不迁移）
              and prod.parent.name == "memory")
        _record("L2", "★★不同教训目录各自独立的向量库（生产路径仍是 memory/lessons_vec）",
                ok, f"撞车={d1 == d2} 生产={prod}")
    except Exception as e:
        _record("L2", "★★不同教训目录各自独立的向量库（生产路径仍是 memory/lessons_vec）",
                False, repr(e))

    # ---- ⑦ 向量目录在 lessons/ 的**外面** ----
    #   ⚠ 放里面会让 iter_lesson_records 的全目录遍历撞上二进制索引文件，
    #     迟早出现"把索引当教训读"。
    try:
        d = _LV._vec_dir(Path("memory/lessons"))
        ok = d.name == "lessons_vec" and "lessons_vec" not in str(
            Path("memory/lessons") / d.name if d.parent.name == "lessons" else "")
        ok = ok and d.parent.name == "memory"
        _record("L2", "向量库落在 memory/lessons_vec/（不在 lessons/ 内部）",
                ok, str(d))
    except Exception as e:
        _record("L2", "向量库落在 memory/lessons_vec/（不在 lessons/ 内部）",
                False, repr(e))

    # ---- ⑧ 配置：默认关 + 凭证回落 VISION_* ----
    #   ★ 默认必须是**关**：教训的用户原话出网这种事不该靠"忘了配"来决定。
    try:
        from v3.config import embedding_config as _EC
        for k in ("EMBEDDING_ENABLED", "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY"):
            os.environ.pop(k, None)
        os.environ["VISION_BASE_URL"] = "https://vision.example/v1"
        os.environ["VISION_API_KEY"] = "sk-vision-xxx"
        default_off = _EC.enabled is False
        fell_back = (_EC.base_url == "https://vision.example/v1"
                     and _EC.api_key == "sk-vision-xxx")
        os.environ["EMBEDDING_BASE_URL"] = "https://own.example/v1"
        own_wins = _EC.base_url == "https://own.example/v1"
        # 阈值可配且默认 0.45（实测定的那条线）
        os.environ.pop("EMBEDDING_MIN_SCORE", None)
        thr = abs(_EC.min_score - 0.45) < 1e-9
        ok = default_off and fell_back and own_wins and thr
        _record("L2", "★配置：默认关闭 + 凭证留空回落 VISION_* + 自己配的优先",
                ok, f"默认关={default_off} 回落={fell_back} 自配优先={own_wins} 阈值={thr}")
    except Exception as e:
        _record("L2", "★配置：默认关闭 + 凭证留空回落 VISION_* + 自己配的优先",
                False, repr(e))
    finally:
        for k in ("EMBEDDING_BASE_URL", "VISION_BASE_URL", "VISION_API_KEY"):
            os.environ.pop(k, None)

    # ---- ⑨ 写侧一行没动：JSONL 仍是唯一事实源 ----
    #   ⚠ 判据落在"写侧不认识向量层"上：一旦 write_lesson 里出现向量调用，
    #     教训落盘就依赖了一个可能挂掉的网络请求，而写侧失败 = 教训永久丢失。
    try:
        import v3.tools.lesson_meta as _LM2
        _w = inspect.getsource(_LM2.write_lesson)
        ok = ("vector" not in _w.lower() and "chroma" not in _w.lower()
              and "embed" not in _w.lower())
        # 且向量层自己提供 --reindex 从 JSONL 重建
        ok = ok and callable(getattr(_LV, "reindex", None))
        _record("L2", "★★写侧不碰向量（JSONL 是唯一事实源）+ 提供 reindex 重建路径",
                ok, f"写侧干净={ok}")
    except Exception as e:
        _record("L2", "★★写侧不碰向量（JSONL 是唯一事实源）+ 提供 reindex 重建路径",
                False, repr(e))

    # ---- ⑩ 启动探测真的挂在 main 上（否则"配错了"仍是静默的）----
    #   ⚠ 第一版判据是 `"lesson_vectorstore" in 源码 and "probe" in 源码`，
    #     把 probe 的 import 换成 lambda 桩之后**照样绿**（铁律 15 当场逮到）：
    #     那两个字符串在注释里、在钩子函数名 `_probe_lesson_vectorstore` 里都有。
    #     这是"判据落在源码文本上而不是代码上"的第 4 次 —— 改成**真的把钩子跑一遍**，
    #     用打桩的 probe 观察它有没有被调到。
    try:
        _main = importlib.import_module("v3.main")
        _hook = next((f for n, f in vars(_main).items()
                      if n.startswith("_probe_lesson") and callable(f)), None)
        _seen = []
        import v3.tools.lesson_vectorstore as _Lv3
        _rp = _Lv3.probe
        _oldenv = os.environ.get("EMBEDDING_ENABLED")
        try:
            _Lv3.probe = lambda: (_seen.append(1), (True, "桩"))[1]
            os.environ["EMBEDDING_ENABLED"] = "true"
            import asyncio as _aio
            if _hook is not None:
                _r = _hook()
                if _aio.iscoroutine(_r):
                    _aio.run(_r)
        finally:
            _Lv3.probe = _rp
            if _oldenv is None:
                os.environ.pop("EMBEDDING_ENABLED", None)
            else:
                os.environ["EMBEDDING_ENABLED"] = _oldenv
        ok = _hook is not None and len(_seen) == 1
        _record("L2", "★启动钩子真的调了 probe（跑一遍观察，不是在源码里找字符串）",
                ok, f"钩子={_hook is not None} probe被调={len(_seen)}次")
    except Exception as e:
        _record("L2", "★启动钩子真的调了 probe（跑一遍观察，不是在源码里找字符串）",
                False, repr(e))


def layer2_skill_archive():
    """B3：停用变体条目的归档（不删血缘）。

    ★ 归档的判据比"归档什么"更重要 —— 三类**刻意不归档**：
      active=true（还在用）/ 已合并回基座（血缘正在解释基座当前内容）/
      够格待合并（那是待办不是垃圾）。
    """
    print("\n=== L2 skill_archive（B3：变体归档） ===")
    import json
    import shutil
    import tempfile
    from pathlib import Path

    import v3.tools.skill_archive as SA
    import v3.tools.skill_trials as ST

    tmp = Path(tempfile.mkdtemp(prefix="archive_verify_"))
    _o = (SA.SKILLS_DIR, SA.REGISTRY_FILE, SA.ARCHIVE_FILE, ST.TRIALS_FILE)
    try:
        SA.SKILLS_DIR = tmp
        SA.REGISTRY_FILE = tmp / "_registry.json"
        SA.ARCHIVE_FILE = tmp / "_registry_archive.json"
        ST.TRIALS_FILE = tmp / "_trials.json"

        # 基座里带 merged-from 标记 → 那个变体的血缘正在解释基座内容
        (tmp / "viz_trend.md").write_text(
            "## 约束条件\nx\n<!-- merged-from: viz_trend_v9 at 2026-09-01 -->\n",
            encoding="utf-8")
        SA.REGISTRY_FILE.write_text(json.dumps({"version": 1, "skills": {
            "viz_a_v2": {"active": False, "upgraded_from": "viz_a",
                         "deactivated_reason": "旧变体"},
            "viz_b_v2": {"active": True, "upgraded_from": "viz_b"},
            "viz_trend_v9": {"active": False, "upgraded_from": "viz_trend"},
        }}, ensure_ascii=False), encoding="utf-8")

        # ① 只归档 active=false 且未合并的
        try:
            names = [c["name"] for c in SA.stale_entries()]
            ok = names == ["viz_a_v2"]
            _record("L2", "只归档停用条目（active=true 与已合并的都保留）", ok,
                    f"可归档={names}")
        except Exception as e:
            _record("L2", "只归档停用条目（active=true 与已合并的都保留）", False, repr(e))

        # ② ★ 够格待合并的不归档（那是待办不是垃圾）
        try:
            for fp in ("fpA", "fpB"):
                ST.record_trial("viz_a", fingerprint=fp, thread_id="b",
                                metrics=None, passed=True)
                ST.record_trial("viz_a_v2", fingerprint=fp, thread_id="v",
                                metrics=None, passed=True)
            d = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            for k, u in (("viz_a", 1), ("viz_a_v2", 0)):
                for r in d["trials"][k]:
                    r["digest"] = {"unrealizable_count": u, "duplicate_pairs": 0,
                                   "max_column_reuse": 2, "ok_charts": 6,
                                   "coverage_ratio": 0.6, "distinct_chart_types": 6,
                                   "parse_failed_count": 0}
            ST.TRIALS_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            names = [c["name"] for c in SA.stale_entries()]
            ok = names == []          # viz_a_v2 现在够格合并了 → 不该被归档
            _record("L2", "★够格待合并的变体不归档（待办不是垃圾）", ok,
                    f"可归档={names}")
            ST.TRIALS_FILE.unlink()
        except Exception as e:
            _record("L2", "★够格待合并的变体不归档（待办不是垃圾）", False, repr(e))

        # ③ dry 模式不落盘
        try:
            r = SA.archive(dry=True)
            ok = (r["dry"] and r["archived"] == ["viz_a_v2"]
                  and not SA.ARCHIVE_FILE.exists())
            _record("L2", "dry 模式只报告不落盘", ok, f"{r['archived']}")
        except Exception as e:
            _record("L2", "dry 模式只报告不落盘", False, repr(e))

        # ④ 归档：条目移走、血缘字段原样保留、.md 不动
        try:
            _md_before = sorted(p.name for p in tmp.glob("*.md"))
            r = SA.archive()
            reg = json.loads(SA.REGISTRY_FILE.read_text(encoding="utf-8"))
            arc = json.loads(SA.ARCHIVE_FILE.read_text(encoding="utf-8"))
            e = arc["skills"]["viz_a_v2"]
            ok = ("viz_a_v2" not in reg["skills"]
                  and e.get("upgraded_from") == "viz_a"        # ★ 血缘没丢
                  and e.get("deactivated_reason") == "旧变体"   # 其余字段原样
                  and e.get("archived_at")
                  and sorted(p.name for p in tmp.glob("*.md")) == _md_before)
            _record("L2", "归档移走条目但保留血缘字段，且不动 .md", ok,
                    f"归档={r['archived']}")
        except Exception as e:
            _record("L2", "归档移走条目但保留血缘字段，且不动 .md", False, repr(e))

        # ⑤ restore 能移回（判断失误的逃生口）
        try:
            r = SA.restore(["viz_a_v2"])
            reg = json.loads(SA.REGISTRY_FILE.read_text(encoding="utf-8"))
            arc = json.loads(SA.ARCHIVE_FILE.read_text(encoding="utf-8"))
            ok = (r["restored"] == ["viz_a_v2"]
                  and "viz_a_v2" in reg["skills"]
                  and "viz_a_v2" not in arc["skills"]
                  and "archived_at" not in reg["skills"]["viz_a_v2"])
            _record("L2", "归档可 restore 还原", ok, f"{r}")
        except Exception as e:
            _record("L2", "归档可 restore 还原", False, repr(e))

        # ⑥ ★ 坏注册表拒绝归档（"容错成空"会把整张表冲掉）
        try:
            SA.REGISTRY_FILE.write_text("{ 坏 json", encoding="utf-8")
            _raised = False
            try:
                SA.stale_entries()
            except RuntimeError:
                _raised = True
            _record("L2", "★坏注册表拒绝归档（容错成空会冲掉整张表）", _raised)
        except Exception as e:
            _record("L2", "★坏注册表拒绝归档（容错成空会冲掉整张表）", False, repr(e))
    finally:
        SA.SKILLS_DIR, SA.REGISTRY_FILE, SA.ARCHIVE_FILE, ST.TRIALS_FILE = _o
        shutil.rmtree(tmp, ignore_errors=True)

    # ⑦ 生产注册表没被本层动过。
    #   ⚠ 判据不能是"条目数 > 0"（第一版这么写的）：2026-09-03 真的把 11 条全归档了，
    #     registry 合法地变成 0 条，于是这条**假失败**。
    #     "条目数"根本不是"verify 有没有动它"—— 又一次拿相邻的量顶替真判据。
    #   真判据：① 模块常量已还原到生产路径 ② 生产文件可解析且结构完好
    #   （归档是**人工 CLI** 干的、本层只操作临时目录，所以只需证明没被本层写坏）。
    try:
        from pathlib import Path
        _prod = Path("v3/skills/_registry.json")
        _restored = SA.REGISTRY_FILE == _o[1]          # 常量已还原
        _data = json.loads(_prod.read_text(encoding="utf-8"))
        _intact = isinstance(_data.get("skills"), dict) and "version" in _data
        ok = _restored and _intact
        _record("L2", "verify 未动生产 _registry.json（常量已还原+文件结构完好）", ok,
                f"常量还原={_restored} 结构完好={_intact} 条目数={len(_data['skills'])}")
    except Exception as e:
        _record("L2", "verify 未动生产 _registry.json（常量已还原+文件结构完好）",
                False, repr(e))


def layer2_skill_evolve():
    """B0：自演化回路的**出口** —— 图内自动合并 + 对用户可见（2026-09-02）。

    ★ 这一层要防的是"能力做完了但用户感知不到" —— 第 5 步的价值主张是
      "系统会随使用变好"，而此前记账/合并资格/三道闸**全部只写日志**，
      前端一个事件都收不到。用户感知不到的改进等于没有改进。

    ★ 自动化带来的新风险：`merge_skills.py` 那个人工 CLI 事实上兼任了一道闸
      （有人在看）。搬进图里之后那道闸没了，所以下面几条保险本身要被验证：
        ① 每轮最多合并 1 个   ② 挑选确定性（可复现）
        ③ 开关能真的关掉      ④ 三道闸没被绕过
        ⑤ 播报的是**账本里的真实记录**，不是"我打算记什么"
    """
    print("\n=== L2 skill_evolve（B0：图内自动合并 + 用户可见） ===")
    import json
    import os
    import shutil
    import tempfile
    from pathlib import Path

    import v3.tools.skill_evolve as SE
    import v3.tools.skill_merge as SM
    import v3.tools.skill_trials as ST

    # ---- ① 开关：SKILL_AUTO_MERGE=false 一律不动基座 ----
    #   ⚠ `_getbool` 不能写成 `bool(os.getenv(...))` —— 那样 "false" 是 True，
    #     "配了关闭却打开了"不会报错、只会悄悄写基座。
    try:
        from v3.config import _getbool, retry_config
        _old = os.environ.get("SKILL_AUTO_MERGE")
        os.environ["SKILL_AUTO_MERGE"] = "false"
        _off = retry_config.skill_auto_merge
        os.environ["SKILL_AUTO_MERGE"] = "true"
        _on = retry_config.skill_auto_merge
        # ★ 默认必须是 False（2026-09-04 产品决定：不改基座）。
        #   当前"合并"= 拿变体**整文件覆写** <base>.md，闸②存在的唯一理由就是
        #   "整文件替换会让基座逐代丢章节" ⇒ 基座不可写，这条路就没前提。
        #   ⚠ 这条断言防的是"默认值被人顺手改回 true" —— 那会在**没人察觉的情况下**
        #     恢复写基座，而基座是共享资产、下一个用户只会发现出图变了。
        os.environ.pop("SKILL_AUTO_MERGE", None)
        _default = retry_config.skill_auto_merge
        if _old is None:
            os.environ.pop("SKILL_AUTO_MERGE", None)
        else:
            os.environ["SKILL_AUTO_MERGE"] = _old
        ok = (_off is False and _on is True and _default is False
              and _getbool("X_NOPE", True) is True          # 未配 → 默认
              and _getbool("X_NOPE", False) is False)
        _record("L2", "★SKILL_AUTO_MERGE 默认 False（不改基座）且 'false' 真是 False",
                ok, f"未配→{_default} false→{_off} true→{_on}")
    except Exception as e:
        _record("L2", "★SKILL_AUTO_MERGE 默认 False（不改基座）且 'false' 真是 False",
                False, repr(e))

    try:
        r = SE.auto_merge_once(enabled=False)
        ok = (not r["attempted"] and not r["merged"] and "false" in r["reason"])
        _record("L2", "开关关闭时不尝试合并（真机出问题的止血阀）", ok, r["reason"][:60])
    except Exception as e:
        _record("L2", "开关关闭时不尝试合并（真机出问题的止血阀）", False, repr(e))

    # ---- ②~⑤ 端到端：临时 SKILLS_DIR + 临时账本，绝不碰生产基座 ----
    tmp = Path(tempfile.mkdtemp(prefix="evolve_verify_"))
    _o_dir, _o_trials = SM.SKILLS_DIR, ST.TRIALS_FILE
    try:
        (tmp / "generated").mkdir()
        SM.SKILLS_DIR = tmp
        ST.TRIALS_FILE = tmp / "_trials.json"

        # 两个基座 + 各一个变体：造出"同时有两个候选够格"的局面，
        # 这是验证"每轮最多合一个"的**唯一**办法（只有一个候选时该约束是空的）。
        _bases = ("viz_trend", "viz_category")
        _srcs = {}
        for b in _bases:
            _srcs[b] = Path(f"v3/skills/{b}.md").read_text(encoding="utf-8")
            (tmp / f"{b}.md").write_text(_srcs[b], encoding="utf-8")
            good = _srcs[b].replace(
                "## 约束条件", "## 长尾处理\n利润可能为负，不能取对数。\n\n## 约束条件")
            (tmp / "generated" / f"{b}_v2.md").write_text(good, encoding="utf-8")

        def _seed(fps=("fpA", "fpB")):
            if ST.TRIALS_FILE.exists():
                ST.TRIALS_FILE.unlink()
            for b in _bases:
                for fp in fps:
                    ST.record_trial(b, fingerprint=fp, thread_id="t_base",
                                    metrics=None, passed=True)
                    ST.record_trial(f"{b}_v2", fingerprint=fp, thread_id="t_var",
                                    metrics=None, passed=True)
            d = json.loads(ST.TRIALS_FILE.read_text(encoding="utf-8"))
            for b in _bases:
                for i in range(len(fps)):
                    d["trials"][b][i]["digest"] = {
                        "unrealizable_count": 1, "duplicate_pairs": 0,
                        "max_column_reuse": 2, "ok_charts": 6, "coverage_ratio": 0.6,
                        "distinct_chart_types": 6, "parse_failed_count": 0}
                    d["trials"][f"{b}_v2"][i]["digest"] = {
                        "unrealizable_count": 0, "duplicate_pairs": 0,
                        "max_column_reuse": 2, "ok_charts": 6, "coverage_ratio": 0.6,
                        "distinct_chart_types": 6, "parse_failed_count": 0}
            ST.TRIALS_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

        # ② ★★ 每轮最多合并 1 个（两个候选都够格时，只有一个基座被改写）
        _seed()
        _before = {b: (tmp / f"{b}.md").read_text(encoding="utf-8") for b in _bases}
        r = SE.auto_merge_once(enabled=True)
        _changed = [b for b in _bases
                    if (tmp / f"{b}.md").read_text(encoding="utf-8") != _before[b]]
        ok = (r["merged"] and len(_changed) == 1 and r["candidates"] == 2
              and r["base"] == _changed[0])
        _record("L2", "★★两个候选都够格时每轮只合并 1 个（判据缺陷不批量扩散）", ok,
                f"改写 {_changed}，候选 {r['candidates']}")

        # ③ 挑选确定性：同一份账连挑两次必须是同一个（出问题要能复现）
        _seed()
        _p1 = SE.pick_candidate()
        _p2 = SE.pick_candidate()
        ok = (_p1 is not None and _p2 is not None
              and _p1["variant"] == _p2["variant"])
        _record("L2", "候选挑选是确定性的（同一份账两次挑出同一个）", ok,
                f"{(_p1 or {}).get('variant')} == {(_p2 or {}).get('variant')}")

        # ④ 三道闸没被绕过：结构漂移的变体即使够格也合不进去，且**不留痕迹**
        _DRIFTED = ("v3/skills/generated/_verify_artifacts/2026-08-21_verifyup/"
                    "viz_trend_v2.md")
        _seed()
        for b in _bases:
            (tmp / f"{b}.md").write_text(_srcs[b], encoding="utf-8")
            SM.snapshot_path(b).unlink(missing_ok=True)
        # 两个变体都换成丢章节的版本 → 无论挑中谁都该被闸②拦下
        _drift = Path(_DRIFTED).read_text(encoding="utf-8")
        for b in _bases:
            (tmp / "generated" / f"{b}_v2.md").write_text(_drift, encoding="utf-8")
        r = SE.auto_merge_once(enabled=True)
        _untouched = all((tmp / f"{b}.md").read_text(encoding="utf-8") == _srcs[b]
                         for b in _bases)
        _no_snap = not any(SM.snapshot_path(b).exists() for b in _bases)
        ok = (r["attempted"] and not r["merged"] and _untouched and _no_snap)
        _record("L2", "自动化没绕过三道闸（结构漂移仍被拦，且不留快照）", ok,
                r["reason"][:70])

        # ⑤ 空账 → 不尝试、不报错（正常情况，不该是 WARNING 也不该播报）
        if ST.TRIALS_FILE.exists():
            ST.TRIALS_FILE.unlink()
        r = SE.auto_merge_once(enabled=True)
        ok = (not r["attempted"] and not r["merged"] and r["candidates"] == 0)
        _record("L2", "空账本时不尝试合并（无候选是正常情况）", ok, r["reason"][:50])

        # ⑥ trials_of_thread 读的是**账本里的真实记录**，不是"打算记什么"。
        #    写入口有防线（空 thread_id 一律拒收），被拒时播报"已记录"就是撒谎。
        _seed()
        _hit = ST.trials_of_thread("t_var")
        _miss = ST.trials_of_thread("从未存在的thread")
        _empty = ST.trials_of_thread("")
        ok = (_hit == sorted(f"{b}_v2" for b in _bases)
              and _miss == [] and _empty == [])
        _record("L2", "本轮记账播报读真实账本（拒收的记录不会被播报成已记录）", ok,
                f"命中={_hit}")
    except Exception as e:
        _record("L2", "自动合并端到端", False, repr(e))
    finally:
        SM.SKILLS_DIR, ST.TRIALS_FILE = _o_dir, _o_trials
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ⑦ 生产基座没被本层动过（查真实文件，非变量）----
    try:
        _stray = sorted(Path("v3/skills").glob(f"*{SM.SNAPSHOT_SUFFIX}"))
        _marks = [b for b in ("viz_trend", "viz_category")
                  if "merged-from:" in Path(f"v3/skills/{b}.md").read_text(encoding="utf-8")]
        ok = (SM.SKILLS_DIR == _o_dir and not _stray and not _marks)
        _record("L2", "verify 不污染生产基座（无残留快照/无合并标记）", ok,
                f"快照={[p.name for p in _stray] or '无'} 标记={_marks or '无'}")
    except Exception as e:
        _record("L2", "verify 不污染生产基座（无残留快照/无合并标记）", False, repr(e))

    # ---- ⑧ 节点接在图里，且在**评审回路之外**（memory → skill_evolve → retrieve_assets）----
    #   ★ 位置是判据不是布局偏好：插在回路里的话"这轮合并了基座"会影响同一轮的读数，
    #     变成自己证明自己。
    try:
        import inspect
        import re as _re
        import v3.analysis_agents.graph.analysis_subagent as _AS
        _src = inspect.getsource(_AS)
        _code = "\n".join(ln for ln in _src.splitlines()
                          if not ln.strip().startswith("#"))
        _registered = 'g.add_node("skill_evolve"' in _code
        _after_memory = 'g.add_edge("memory", "skill_evolve")' in _code
        _before_assets = 'g.add_edge("skill_evolve", "retrieve_assets")' in _code
        # 回边的目标里不能出现 skill_evolve（那就进了评审回路）
        _m = _re.search(r'add_conditional_edges\("review_expert".*?\}\)', _code, _re.S)
        _not_in_loop = "skill_evolve" not in (_m.group(0) if _m else "")
        ok = _registered and _after_memory and _before_assets and _not_in_loop
        _record("L2", "skill_evolve 接在 memory→retrieve_assets 之间且在评审回路外", ok,
                f"注册={_registered} 位置={_after_memory and _before_assets} "
                f"回路外={_not_in_loop}")
    except Exception as e:
        _record("L2", "skill_evolve 接在 memory→retrieve_assets 之间且在评审回路外",
                False, repr(e))

    # ---- ⑨ 两个事件都在 SSE 白名单里 ----
    #   ⚠ 不在白名单会被 `_chunk_to_sse` **静默降级成 progress**，前端收不到原名。
    #     script 侧踩过这个坑。
    try:
        import v3.main as _M
        _need = {"skill_trial_recorded", "skill_merged"}
        _missing = _need - _M._ROUTE_SSE_EVENTS
        ok = not _missing
        _record("L2", "skill_trial_recorded/skill_merged 已进 SSE 白名单", ok,
                f"缺失={_missing or '无'}")
    except Exception as e:
        _record("L2", "skill_trial_recorded/skill_merged 已进 SSE 白名单", False, repr(e))

    # ---- ⑩ 节点真的发这两个事件，且**不把闸门细节告诉用户** ----
    #   分界线是"用户能不能据此做点什么"（9.1 文档 B0）：合并成功他会有
    #   "系统在为我变好"的感知；`coverage_ratio 0.733→0.6`、快照文件名、
    #   "只在 1 份数据上通过"这类只会让他困惑，还会误以为出了问题。
    try:
        import inspect
        import re as _re
        import v3.analysis_agents.graph.analysis_subagent as _AS
        _src = inspect.getsource(_AS)
        _m = _re.search(r"async def skill_evolve_node.*?\n        return \{\}", _src, _re.S)
        _seg = _m.group(0) if _m else ""
        _emits = ('"type": "skill_trial_recorded"' in _seg
                  and '"type": "skill_merged"' in _seg)
        _thinks = 'stage="skill_evolve"' in _seg
        # 去掉注释后再查噪音词：注释里解释"不该说 coverage_ratio"不算违规
        _code = "\n".join(ln for ln in _seg.splitlines()
                          if not ln.strip().startswith("#"))
        _noise = [w for w in ("coverage_ratio", "snapshot", "不够格", "duplicate_pairs")
                  if w in _code]
        ok = _emits and _thinks and not _noise
        _record("L2", "节点发两个事件+think 播报，且不外泄闸门细节/读数", ok,
                f"事件={_emits} think={_thinks} 噪音={_noise or '无'}")
    except Exception as e:
        _record("L2", "节点发两个事件+think 播报，且不外泄闸门细节/读数", False, repr(e))

    # ---- ⑪ 节点是 async（stream_think 内部 await，同步节点里调用会静默不吐字）----
    try:
        import inspect
        import v3.analysis_agents.graph.analysis_subagent as _AS
        _src = inspect.getsource(_AS)
        ok = "async def skill_evolve_node" in _src
        _record("L2", "skill_evolve_node 是 async（stream_think 要求）", ok)
    except Exception as e:
        _record("L2", "skill_evolve_node 是 async（stream_think 要求）", False, repr(e))


def layer2_review_choice():
    """外评审二选一中断（review_choice，2026-09-10）。

    ★★ 最关键的一条是"**其余三个 target 不中断**"：这次改动引入的最坏失效不是
      "中断弹不出来"（那会立刻被发现），而是"analysis/planning/accept 也被拦下来
      问用户"—— 用户在一个本该自动重做的环节被弹框，而且原有的三条真机验证过的
      路径全部行为变了。所以断言要两头都测：该弹的弹、不该弹的**一定不弹**。

    ⚠ 按铁律 15，每条断言都对着"改回旧行为"跑过一遍（把中断插回
      review_expert / 允许 LLM 改 target / bool 标记等），见各条注释。
    """
    print("\n=== L2 外评审二选一中断（review_choice） ===")

    from langgraph.graph import StateGraph, START, END
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.types import Command
    from v3.analysis_agents.state import SupervisorState
    import v3.analysis_agents.agents.review_choice as RC

    def _mk_review(target: str, passed: bool = False, retry: int = 1):
        def _n(state):
            return {"visual_review_passed": passed, "review_retry": retry,
                    "review_comparison": {"score": 7, "pass_score": 9,
                                          "issues": ["chart_03 与 chart_01 视角重复"],
                                          "target": target, "suggestion": "换个视角"},
                    "supervisor_directive": {"target": target, "reason": "多张图列组合重复",
                                             "suggestion": "换个视角"}}
        return _n

    def _run(target, passed=False, resume=None, retry=1):
        """跑一遍 review_expert(桩) → review_choice，返回 (是否中断, payload, 终态)。"""
        g = StateGraph(SupervisorState)
        g.add_node("rev", _mk_review(target, passed, retry))
        g.add_node("rc", RC.create_review_choice_node())
        g.add_edge(START, "rev"); g.add_edge("rev", "rc"); g.add_edge("rc", END)
        app = g.compile(checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": f"vrc_{target}_{passed}_{id(resume)}"}}
        hit, payload = False, {}
        for ch in app.stream({"thread_id": "t"}, config=cfg, stream_mode=["updates"]):
            d = ch[1] if isinstance(ch, tuple) else ch.get("data")
            if isinstance(d, dict) and "__interrupt__" in d:
                hit = True
                payload = d["__interrupt__"][0].value
        if hit and resume is not None:
            for _ in app.stream(Command(resume=resume), config=cfg, stream_mode=["updates"]):
                pass
        return hit, payload, app.get_state(cfg).values

    # ---- ① ★★ 只有 {skill, ui_design} 中断，其余三个一律不中断 ----
    #    ⚠ 第一版把期望值写成 `_t in RC.CHOICE_TARGETS` —— **假绿**：
    #      CHOICE_TARGETS 一改，判据的两边同时变，这条永远不可能红
    #      （实测把它扩成全 5 个，五个 target 全都中断了，它照样 PASS）。
    #      这就是铁律 15 说的"断言只是在描述你刚写的代码"。
    #    ⇒ 期望值**写死**成三个不该中断的 target。它们各有真机证据
    #      （analysis/ui_design 跑过、accept 见过强制），行为变了必须有人拍板，
    #      不能因为改了一个常量就悄悄跟着变。
    _MUST_NOT_INTERRUPT = ("analysis", "planning", "accept")
    _MUST_INTERRUPT = ("skill", "ui_design")
    try:
        _rows = []
        for _t in _MUST_INTERRUPT:
            _hit, _, _ = _run(_t)
            _rows.append((_t, _hit, True))
        for _t in _MUST_NOT_INTERRUPT:
            _hit, _, _ = _run(_t)
            _rows.append((_t, _hit, False))
        ok = all(hit == exp for _, hit, exp in _rows)
        _record("L2", "★★只有 skill/ui_design 中断，analysis/planning/accept 不中断", ok,
                "; ".join(f"{t}={'中断' if h else '直通'}" for t, h, _ in _rows))
    except Exception as e:
        _record("L2", "★★只有 skill/ui_design 中断，analysis/planning/accept 不中断",
                False, repr(e))

    # ---- ② 评审通过时不中断（即便 target 恰好是 skill）----
    #    review_expert 通过路径也会经过本节点（图上是一条主干），
    #    漏这道判断的症状是"终审通过了还问用户要不要重做"。
    try:
        _hit, _, _ = _run("skill", passed=True)
        _record("L2", "评审通过时不中断（哪怕 target=skill）", not _hit,
                f"中断={_hit}")
    except Exception as e:
        _record("L2", "评审通过时不中断（哪怕 target=skill）", False, repr(e))

    # ---- ③ 推荐项排第一 + 第二项 reason 留空（刻意，防编造假理由）----
    try:
        _hit, _p, _ = _run("ui_design")
        opts = _p.get("options", [])
        ok = (_p.get("kind") == "review_choice" and len(opts) == 2
              and opts[0]["value"] == "ui_design" and opts[0]["recommended"] is True
              and opts[1]["value"] == "skill" and opts[1]["recommended"] is False
              and opts[1]["reason"] == ""          # ★ 留空是判据，不是漏填
              and opts[0]["reason"])               # 推荐项必须有理由（复用评审已算出的）
        _record("L2", "★推荐项排第一、第二项 reason 留空（不编造假理由）", ok,
                f"opts={[(o['value'], o['recommended'], bool(o['reason'])) for o in opts]}")
    except Exception as e:
        _record("L2", "★推荐项排第一、第二项 reason 留空（不编造假理由）", False, repr(e))

    # ---- ④ 中断 payload 带判定依据（分数/门槛/问题）——否则用户无从判断选哪个 ----
    try:
        _hit, _p, _ = _run("skill")
        ok = (_p.get("score") == 7 and _p.get("pass_score") == 9
              and _p.get("issues") and "question" in _p)
        _record("L2", "中断带判定依据（score/pass_score/issues/question）", bool(ok),
                f"score={_p.get('score')}/{_p.get('pass_score')} issues={len(_p.get('issues') or [])}")
    except Exception as e:
        _record("L2", "中断带判定依据（score/pass_score/issues/question）", False, repr(e))

    # ---- ⑤ resume 六种形态：确认/改选/带意见/跑偏值/裸串/空值 ----
    #    容错口径与 confirm_requirement 一致：认不出一律当 confirm，不报错不重问。
    #    ★ 裸字符串当 feedback 而非 target：用户手打的话不可能等于内部枚举名。
    try:
        cases = [
            ({"action": "confirm"},                                  "skill", ""),
            ({"action": "pick", "target": "ui_design"},              "ui_design", ""),
            ({"action": "pick", "target": "ui_design", "feedback": "去重"}, "ui_design", "去重"),
            ({"action": "pick", "target": "胡说八道"},                "skill", ""),
            ("把重复的图去掉",                                        "skill", "把重复的图去掉"),
            ("",                                                     "skill", ""),
            (None,                                                   "skill", ""),
            ({},                                                     "skill", ""),
            ("ui_design",                                            "ui_design", ""),
        ]
        bad = []
        for ans, exp_t, exp_f in cases:
            got_t, got_f = RC.resolve_choice(ans, "skill")
            if (got_t, got_f) != (exp_t, exp_f):
                bad.append(f"{ans!r}→({got_t},{got_f}) 期望({exp_t},{exp_f})")
        _record("L2", "★resume 九种形态解析正确（跑偏/空值归 confirm，裸串归 feedback）",
                not bad, f"不符: {bad}" if bad else f"{len(cases)} 种全对")
    except Exception as e:
        _record("L2", "★resume 九种形态解析正确（跑偏/空值归 confirm，裸串归 feedback）",
                False, repr(e))

    # ---- ⑤b ★ 前端"预填回显"不被当成用户意见（2026-09-12）----
    #    中断 payload 带了 reason/issues，前端很可能把推荐理由预填进意见框
    #    （"摊出来让他改"是很自然的 UI 做法）。用户一个字没动就换方向提交
    #    ⇒ 前端把那段理由当 feedback 回传，后端只看"非空"分不出来源。
    #    ⚠ 只掐"整段完全相同"，引用+补充必须留住 —— 误判等于丢用户输入，
    #      比多调一次 LLM 严重得多。
    try:
        _REASON = "多张图用了相同的列组合，视角重复"
        _ISSUE = "chart_03 与 chart_01 视角重复"
        _shown = [_REASON, "", "这份交付我判定还没达到门槛，建议【重新设计整个仪表盘排版】。",
                  _ISSUE]
        _cs = [
            # (答复, 期望 feedback)
            ({"action": "pick", "target": "skill", "feedback": _REASON}, ""),
            ({"action": "pick", "target": "skill", "feedback": f"  {_REASON}\n "}, ""),
            ({"action": "pick", "target": "skill", "feedback": _ISSUE}, ""),
            # ★ 引用原话再补一句 = 真意见，必须留住
            ({"action": "pick", "target": "skill",
              "feedback": f"{_REASON}，那就把第一张改成折线"},
             f"{_REASON}，那就把第一张改成折线"),
            ({"action": "pick", "target": "skill", "feedback": "第一张图看不出趋势"},
             "第一张图看不出趋势"),
            (_REASON, ""),                       # 裸串回显
        ]
        _bad2 = []
        for _ans, _exp in _cs:
            _, _got = RC.resolve_choice(_ans, "ui_design", _shown)
            if _got != _exp:
                _bad2.append(f"{str(_ans)[:40]}→{_got[:30]!r} 期望{_exp[:30]!r}")
        # 不传 shown 时（其它调用方）不能误伤
        _, _nf = RC.resolve_choice(
            {"action": "pick", "target": "skill", "feedback": _REASON}, "ui_design")
        ok = not _bad2 and _nf == _REASON
        _record("L2", "★前端预填回显不算用户意见，但'引用+补充'要留住", ok,
                f"不符: {_bad2}" if _bad2 else f"{len(_cs)} 种全对，无 shown 不误伤")
    except Exception as e:
        _record("L2", "★前端预填回显不算用户意见，但'引用+补充'要留住", False, repr(e))

    # ---- ⑥ ★ resume 后 target 与 feedback 真的写回 state（不只是解析对）----
    #    ⑤ 测的是纯函数，这条测"写没写进 state" —— B14 教训：一条断言测不出全部维度。
    try:
        _hit, _, _final = _run("ui_design",
                               resume={"action": "pick", "target": "skill",
                                       "feedback": "chart_02 改折线"})
        _d = _final.get("supervisor_directive") or {}
        ok = (_d.get("target") == "skill"
              and _final.get("review_choice_feedback") == "chart_02 改折线"
              # 原 reason/suggestion 不能被中断丢掉（refine 还要用它们当"原建议"）
              and _d.get("reason") == "多张图列组合重复")
        _record("L2", "★resume 后 target/feedback 写回 state 且未丢原 directive 字段", ok,
                f"target={_d.get('target')} fb={_final.get('review_choice_feedback')!r} "
                f"reason保留={bool(_d.get('reason'))}")
    except Exception as e:
        _record("L2", "★resume 后 target/feedback 写回 state 且未丢原 directive 字段",
                False, repr(e))

    # ---- ⑦ ★★ 两个新字段声明进 SupervisorState（LangGraph 丢字段第七次的防线）----
    #    漏声明的症状不是报错，而是 refine 永远读到空 feedback —— 用户写的意见
    #    被静默吞掉。这是本项目已踩六次的同一个坑。
    try:
        from pathlib import Path
        _src = Path("v3/analysis_agents/state.py").read_text(encoding="utf-8")
        ok = (re.search(r"^\s+review_choice_feedback:\s*str", _src, re.M)
              and re.search(r"^\s+review_choice_round:\s*int", _src, re.M))
        _record("L2", "★★review_choice_feedback/round 已声明进 SupervisorState", bool(ok),
                "两个字段都在 schema 里" if ok else "缺声明 → feedback 会被静默丢弃")
    except Exception as e:
        _record("L2", "★★review_choice_feedback/round 已声明进 SupervisorState",
                False, repr(e))

    # ---- ⑧ ★★ 防重复中断按**轮次**判，不用 bool ----
    #    改回旧行为验证：换成 `if state.get("review_choice_made")` → 这条红。
    #    用 bool 的后果是 MAX_REVIEW_RETRY=2 时**第二轮不再问用户**，
    #    悄悄退回"LLM 单方面决定"——正是本次改动要消除的行为。
    try:
        from pathlib import Path
        _src = Path("v3/analysis_agents/agents/review_choice.py").read_text(encoding="utf-8")
        _has_round = 'state.get("review_choice_round"' in _src
        # ★ 只看**代码**，不看注释：`review_choice_made` 这个名字在注释里出现是
        #   有意的（记着"为什么不用 bool"这条判据），拿裸字符串搜整个文件会把
        #   注释误判成残留代码 —— 判据自己踩了"凭字面出现下结论"的老毛病。
        _code_only = "\n".join(
            l for l in _src.splitlines() if not l.lstrip().startswith("#"))
        _no_bool = "review_choice_made" not in _code_only
        # 同一轮不重复问
        _hit1, _, _f1 = _run("skill", resume={"action": "confirm"}, retry=1)
        _same_round = _f1.get("review_choice_round") == 1
        ok = _has_round and _no_bool and _same_round
        _record("L2", "★★防重复中断按 review_retry 轮次判（非 bool，否则第二轮不再问）", ok,
                f"按轮次={_has_round} 无bool残留={_no_bool} 记录轮次={_f1.get('review_choice_round')}")
    except Exception as e:
        _record("L2", "★★防重复中断按 review_retry 轮次判（非 bool，否则第二轮不再问）",
                False, repr(e))

    # ---- ⑨ ★★ 中断节点里不许有 LLM / think / 记账（resume 会从函数头重跑）----
    #    这是拆节点的**全部理由**。改回旧行为验证：把 interrupt 挪进
    #    review_expert_node → 那里的评审 LLM/记账/think 就都在 interrupt 之前，
    #    这条判据（中断节点体内无这些调用）随之失去意义，所以还要配 ⑩ 一起看。
    try:
        import ast as _ast
        from pathlib import Path
        _src = Path("v3/analysis_agents/agents/review_choice.py").read_text(encoding="utf-8")
        _tree = _ast.parse(_src)
        _fn = None
        for _n in _ast.walk(_tree):
            if isinstance(_n, _ast.FunctionDef) and _n.name == "review_choice_node":
                _fn = _n
        _body = _ast.get_source_segment(_src, _fn) or ""
        _bad = [k for k in ("ainvoke", "invoke", "stream_think", "record_trial")
                if k in _body]
        # 且必须是**同步**函数（async 节点里调 interrupt 项目零先例，绕开这个未知）
        _is_sync = not isinstance(_fn, _ast.AsyncFunctionDef)
        ok = not _bad and _is_sync
        _record("L2", "★★中断节点无 LLM/think/记账 且是同步函数（resume 从头重跑）", ok,
                f"发现={_bad} 同步={_is_sync}")
    except Exception as e:
        _record("L2", "★★中断节点无 LLM/think/记账 且是同步函数（resume 从头重跑）",
                False, repr(e))

    # ---- ⑩ ★★ review_expert 里没有 interrupt（它有评审 LLM/记账/think 三个副作用）----
    #    改回旧行为验证：把 interrupt 插进 review_expert_node → 这条立刻红。
    try:
        from pathlib import Path
        _src = Path("v3/analysis_agents/agents/review_expert.py").read_text(encoding="utf-8")
        ok = "interrupt" not in _src
        _record("L2", "★★review_expert 内无 interrupt（副作用会被 resume 重放）", ok,
                "评审节点保持无中断" if ok else "review_expert 里出现了 interrupt")
    except Exception as e:
        _record("L2", "★★review_expert 内无 interrupt（副作用会被 resume 重放）",
                False, repr(e))

    # ---- ⑩a ★ 打分 prompt 不得要求"有任何瑕疵都压到 8 以下"（分数饱和）----
    #    饱和的后果：改进前后都是 8 分，"这轮比上轮好吗"读不出来
    #    （skill_trials 因此刻意不敢用分数做合并判据）；且逼模型在"我觉得没问题"
    #    与"必须选重做方向"之间硬选 → 实测选 accept 表达抗议，
    #    造出"建议重做：放弃修复"的自相矛盾（2026-09-12 真机 00:38）。
    #    ★ 判据盯"有没有分辨力要求"，不是盯某句话的措辞 —— 措辞会变，要求不该变。
    try:
        from pathlib import Path
        from v3.analysis_agents.agents.review_expert import _SYSTEM_PROMPT
        _p = _SYSTEM_PROMPT
        _no_saturate = "任何瑕疵" not in _p or "都应扣到" not in _p
        # 必须给出可区分的分档（否则模型只能凭感觉压分）
        _has_bands = _p.count("\n  10 ") + _p.count("\n  9 ") >= 1 and "分档" in _p
        # 门槛值不能写死在 prompt 里：它由配置决定，写死会与实际门槛漂移
        _no_hardcoded_gate = "默认门槛 9" not in _p
        ok = _no_saturate and _has_bands and _no_hardcoded_gate
        _record("L2", "★打分 prompt 有分辨力（不饱和）且不写死门槛值", ok,
                f"无饱和要求={_no_saturate} 有分档={_has_bands} 未写死门槛={_no_hardcoded_gate}")
    except Exception as e:
        _record("L2", "★打分 prompt 有分辨力（不饱和）且不写死门槛值", False, repr(e))

    # ---- ⑩b ★ 不合格播报不泄漏内部枚举，且不用 error 发（2026-09-12 真机）----
    #    原文案 "建议重做: accept" 有两处不对：枚举名是内部术语；且 accept 语义是
    #    "放弃修复"，"建议重做: accept" 字面自相矛盾。用 error 发也不对 ——
    #    判不合格是正常流程一步，前端会渲染成红色报错（同 unrealizable 那个老问题）。
    try:
        from pathlib import Path
        import v3.analysis_agents.agents.review_expert as _RE
        _src = Path("v3/analysis_agents/agents/review_expert.py").read_text(encoding="utf-8")
        _i = _src.index("# 不合格 → 产出 directive")
        _blk = _src[_i:_i + 1600]
        _no_raw_enum = "重做: {target}" not in _blk and "重做: {" not in _blk
        _mapped = "_TARGET_LABEL" in _blk
        _not_error = '"type": "error"' not in _blk
        # 五个枚举都有人话映射（漏一个就会把枚举名摊出去）
        _all_mapped = all(t in _RE._TARGET_LABEL
                          for t in ("skill", "ui_design", "analysis", "planning", "accept"))
        ok = _no_raw_enum and _mapped and _not_error and _all_mapped
        _record("L2", "★不合格播报走 progress 且 target 映射成人话（不泄漏枚举）", ok,
                f"无裸枚举={_no_raw_enum} 有映射={_mapped} 非error={_not_error} "
                f"五项齐全={_all_mapped}")
    except Exception as e:
        _record("L2", "★不合格播报走 progress 且 target 映射成人话（不泄漏枚举）",
                False, repr(e))

    # ---- ⑪ ★★ refine 的 schema 里**没有** target 字段（LLM 不许改用户拍板的方向）----
    #    否则会出现"用户点了 skill，后端再想一遍改成了 accept"——中断白弹。
    try:
        _fields = set(RC.RefinedSuggestionModel.model_fields.keys())
        ok = "target" not in _fields and "suggestion" in _fields
        _record("L2", "★★refine 的结构化 schema 无 target 字段（方向由用户锁定）", ok,
                f"fields={sorted(_fields)}")
    except Exception as e:
        _record("L2", "★★refine 的结构化 schema 无 target 字段（方向由用户锁定）",
                False, repr(e))

    # ---- ⑫ refine 端到端：target 锁定 / 无意见不调 LLM / 非二选一不动 / None 降级 ----
    try:
        import asyncio as _aio
        _calls = []

        class _FakeLLM:
            def with_structured_output(self, *a, **k):
                return self

            async def ainvoke(self, messages):
                _calls.append(messages)
                return RC.RefinedSuggestionModel(
                    suggestion="chart_02 改成按月份折线", reasoning="按你说的改")

        class _NoneLLM(_FakeLLM):
            async def ainvoke(self, messages):
                _calls.append(messages)
                return None      # 铁律 9：安静返回 None，不抛异常

        def _build(llm):
            _orig = RC.ChatOpenAI
            RC.ChatOpenAI = lambda **k: llm
            try:
                return RC.create_refine_directive_node("u", "k", "m")
            finally:
                RC.ChatOpenAI = _orig      # 铁律 8：打桩必须还原

        _base = {"visual_review_passed": False, "chart_results": [], "data_profile": {},
                 "user_intent": "分析销售",
                 "review_comparison": {"score": 7, "pass_score": 9, "issues": ["图重复"],
                                       "target": "ui_design", "suggestion": "原建议"}}

        async def _t():
            n = _build(_FakeLLM())
            # (a) 有意见 → 调 LLM，target 仍是用户选的 skill
            o1 = await n({**_base, "review_choice_feedback": "chart_02 别用饼图",
                          "supervisor_directive": {"target": "skill", "suggestion": "原建议"}})
            a = (o1["supervisor_directive"]["target"] == "skill"
                 and o1["supervisor_directive"]["suggestion"] == "chart_02 改成按月份折线"
                 and len(_calls) == 1
                 # 用户原话必须真的进 prompt（不是"调了 LLM"就算）
                 and "chart_02 别用饼图" in _calls[-1][1].content
                 # 用户改了选择时要如实告知 LLM"你原本推荐的是另一个"
                 and "采纳" in _calls[-1][1].content)
            # (b) **认同方向**且无意见 → 不调 LLM、不改任何字段（最常见，保持省）
            #     ★ target 必须与 review_comparison.target 一致才算"认同"，
            #       所以这里用 ui_design（_base 里推荐的就是它）。
            _calls.clear()
            o2 = await n({**_base, "review_choice_feedback": "",
                          "supervisor_directive": {"target": "ui_design",
                                                   "suggestion": "原建议"}})
            b = o2 == {} and not _calls
            # (c) 非二选一 target → 完全不动（三条老路径行为不变的第二道保险）
            _calls.clear()
            o3 = await n({**_base, "review_choice_feedback": "有意见也不该动",
                          "supervisor_directive": {"target": "analysis", "suggestion": "x"}})
            c = o3 == {} and not _calls
            # (d) LLM 返 None → 降级，但用户原话保住 + 明说"未经消化"（铁律 9+10）
            _calls.clear()
            n4 = _build(_NoneLLM())
            o4 = await n4({**_base, "review_choice_feedback": "chart_02 别用饼图",
                           "supervisor_directive": {"target": "skill", "suggestion": "原建议"}})
            _s = o4["supervisor_directive"]["suggestion"]
            d = ("chart_02 别用饼图" in _s and "未经" in _s
                 and o4["supervisor_directive"]["target"] == "skill")

            # (e) ★★ **改了方向但没写意见** → 必须调 LLM（2026-09-11 真机 4c949ec2）。
            #     原逻辑只看 `not feedback` 就跳过，隐含假设"没写意见=认同方向"。
            #     真机症状：评审推荐 ui_design、reason 讲的是"布局没按 Tabs 编排"，
            #     用户改选 skill 后这句话被原样喂给 viz_trend 的升级 ——
            #     单张折线图的模板管不了整盘布局，生成的 v4 与基座几乎无差别。
            #     ⇒ 方向变了，"针对 A 的意见"必须先翻译成"针对 B 的改法"。
            _calls.clear()
            o5 = await n({**_base, "review_choice_feedback": "",
                          "supervisor_directive": {"target": "skill",
                                                   "suggestion": "布局改成 Tabs、KPI 移位"}})
            _p5 = _calls[-1][1].content if _calls else ""
            e_ = (len(_calls) == 1
                  and o5.get("supervisor_directive", {}).get("target") == "skill"
                  # 换向这件事要如实进 prompt，否则 LLM 不知道原建议是给别人写的
                  and "采纳" in _p5
                  # 空意见要如实说"没写"，不能留空串让 LLM 去猜用户想说什么
                  and "没有写补充意见" in _p5)
            # (f) 改了方向 + LLM 挂 → 降级也必须标注"方向已变"，否则执行环节
            #     照着不相干的建议改（真机的原始症状，降级路径不能重演它）
            _calls.clear()
            n6 = _build(_NoneLLM())
            o6 = await n6({**_base, "review_choice_feedback": "",
                           "supervisor_directive": {"target": "skill",
                                                    "suggestion": "布局改成 Tabs"}})
            _s6 = o6["supervisor_directive"]["suggestion"]
            f_ = "用户改选了" in _s6 and "布局改成 Tabs" in _s6
            return a, b, c, d, e_, f_

        _a, _b, _c, _d, _e, _f = _aio.run(_t())
        _record("L2", "★★refine: 锁target/认同+无意见省调用/★改方向必重想/非二选一不动/降级留痕",
                all((_a, _b, _c, _d, _e, _f)),
                f"锁定={_a} 省调用={_b} 不动={_c} 降级={_d} 改方向必调={_e} 换向留痕={_f}")
    except Exception as e:
        _record("L2", "★★refine: 锁target/认同+无意见省调用/★改方向必重想/非二选一不动/降级留痕",
                False, repr(e))

    # ---- ⑬ 图结构：review_expert → review_choice → refine_directive → 分派 ----
    #    ★ 分派的条件边必须挂在 refine_directive 上，不能还挂在 review_expert 上
    #      —— 挂错的症状是"中断弹了、用户选了，但分派用的还是 LLM 原来那个 target"，
    #      即中断完全无效且毫无报错（本项目最典型的静默失效形态）。
    try:
        from pathlib import Path
        _src = Path("v3/analysis_agents/graph/analysis_subagent.py").read_text(encoding="utf-8")
        ok = ('g.add_edge("review_expert", "review_choice")' in _src
              and 'g.add_edge("review_choice", "refine_directive")' in _src
              and 'g.add_conditional_edges("refine_directive", dispatch_router' in _src
              and 'g.add_conditional_edges("review_expert", dispatch_router' not in _src)
        _record("L2", "★★分派条件边挂在 refine_directive（不是 review_expert）", ok,
                "主干 review_expert→review_choice→refine→dispatch" if ok
                else "边接错：中断会失效且不报错")
    except Exception as e:
        _record("L2", "★★分派条件边挂在 refine_directive（不是 review_expert）",
                False, repr(e))

    # ---- ⑭ review_refined 事件在 SSE 白名单里（漏登记会被静默降级成 progress）----
    try:
        from pathlib import Path
        _src = Path("v3/main.py").read_text(encoding="utf-8")
        ok = '"review_refined"' in _src
        _record("L2", "review_refined 已登记 SSE 白名单（否则静默降级 progress）", ok,
                "已登记" if ok else "缺登记")
    except Exception as e:
        _record("L2", "review_refined 已登记 SSE 白名单（否则静默降级 progress）",
                False, repr(e))

    # ---- ⑮ ★ skill_upgrade 不拿 unrealizable 的图当升级目标 ----
    #    `success=False` 涵盖两种语义：合理不画（unrealizable=True，错在选列）
    #    vs 想画没画成（模板问题）。只有后者该升级 skill。
    #    9-04 真机 chart_06 就是前者，害得 viz_correlation 被白改一轮。
    try:
        from pathlib import Path
        _src = Path("v3/analysis_agents/graph/analysis_subagent.py").read_text(encoding="utf-8")
        _i = _src.index("def skill_upgrade_node")
        _body = _src[_i:_src.index("# ==================== 条件路由", _i)]
        _blk = _body[_body.index("failed_skills = ["):]
        _blk = _blk[:_blk.index("]")]
        ok = 'not c.get("unrealizable")' in _blk
        _record("L2", "★skill_upgrade 排除 unrealizable 图（合理不画≠模板有问题）", ok,
                "已排除" if ok else "会去改一个没毛病的 skill")
    except Exception as e:
        _record("L2", "★skill_upgrade 排除 unrealizable 图（合理不画≠模板有问题）",
                False, repr(e))

    # ---- ⑰ ★★ dry_run 判负的两处真机缺陷（4603f38f，9-14）----
    #    ① `_locate_failing_stages` 的兜底拿 analysis_plan（skill 名）去过
    #       streamlit_code（chart_id 为 key）→ **恒返回空列表**，
    #       "保守起见返回所有段"从来没生效过（日志实录 "定位到段: []"）。
    #       ⚠ 同一个坑 `_ordered_stages` 早就修好并写了注释，本函数漏修 ——
    #         铁律 16：同一个坏模式不止一处。
    #    ② `numpy string dtypes` 这类**环境/依赖层**错误被当成代码问题，
    #       连烧两次视觉重试配额后"放弃修复"，而同一份 app.py 部署后
    #       在 AppTest 下 0 异常 —— 那两轮重试纯浪费，且掩盖了真实原因。
    try:
        from v3.infra.local_dashboard import (_locate_failing_stages,
                                              is_env_level_error)
        _sc = {"viz_chart_01": "st.plotly_chart(f)",
               "viz_chart_02": "st.plotly_chart(g)",
               "dashboard_layout": "x"}
        # 错误文本不含任何列名 → 兜底必须给出全部 viz 段（旧实现给 []）
        _got = _locate_failing_stages("totally unrelated failure", _sc,
                                      ["viz_trend", "viz_category"])
        ok_fallback = _got == ["viz_chart_01", "viz_chart_02"]
        _record("L2", "★★dry_run 定位兜底不再恒空（skill名/chart_id 键错配）",
                ok_fallback, f"定位={_got}（旧实现=[]）")
    except Exception as e:
        _record("L2", "★★dry_run 定位兜底不再恒空（skill名/chart_id 键错配）",
                False, repr(e))

    try:
        from v3.infra.local_dashboard import is_env_level_error
        _env = ["numpy string dtypes are not allowed, use 'str' or 'object' instead",
                "No module named 'plotly'", "cannot import name X from Y"]
        # ⚠ 反例同样重要：把真代码 bug 判成环境问题 = 把缺陷直接交付出去，
        #   比多重试一轮严重得多。
        _code_bugs = ["KeyError: '月收入'",
                      "ValueError: could not convert string to float",
                      "TypeError: unsupported operand type(s)"]
        ok = (all(is_env_level_error(m) for m in _env)
              and not any(is_env_level_error(m) for m in _code_bugs))
        _record("L2", "★★环境层错误判得出、真代码bug不误判（宁漏判不错判）", ok,
                f"环境={[is_env_level_error(m) for m in _env]} "
                f"代码bug={[is_env_level_error(m) for m in _code_bugs]}")
    except Exception as e:
        _record("L2", "★★环境层错误判得出、真代码bug不误判（宁漏判不错判）",
                False, repr(e))

    # ⑰c ★ 环境层错误必须**跳过预检**而不是判负，且要 logger.error 留痕
    #     （静默放行会让"依赖版本坏了"变成查不出来的问题）。
    try:
        import inspect
        from v3.infra.local_dashboard import dry_run_app_code
        _src = inspect.getsource(dry_run_app_code)
        ok = ("is_env_level_error(error_msg)" in _src
              and "logger.error" in _src
              and _src.index("is_env_level_error(error_msg)")
                  < _src.index("_locate_failing_stages(error_msg"))
        _record("L2", "★环境层错误跳过预检（不烧重试配额）且 logger.error 留痕", ok, "")
    except Exception as e:
        _record("L2", "★环境层错误跳过预检（不烧重试配额）且 logger.error 留痕",
                False, repr(e))

    # ---- ⑯ ★★ 连续两轮中断：第二次选择之后不能静默卡死（真机 4603f38f，9-14）----
    #    链路：第一轮判 target=skill → 中断 → 用户选 skill → skill 升级成功 →
    #    重跑分析 → 第二轮又判 target=skill → 又要中断。
    #    ⚠ 而 `_chunk_to_sse` 原先把冒泡上来的裸 interrupt **一律**打
    #      `intent="__route__"`。resume 续程驱动的是**子图**，于是登记被从
    #      "analysis" 改写成 "__route__" → 第二次 resume 去驱动【已跑到 END 的父图】
    #      → astream 零事件、不抛异常 → 前端选完之后什么都没发生、
    #      后端日志一行都没有。**静默**是这个 bug 的全部危害。
    #    ⇒ 与 343 行注释里那个 mining bug 是同一失效：那次只修了 resume 侧
    #      "要重新登记"，没修产 intent 的那一侧，于是登记的是错值。
    try:
        import inspect
        import v3.main as _MAIN
        _sig = inspect.signature(_MAIN._chunk_to_sse)
        has_param = "default_intent" in _sig.parameters
        # 首程仍须默认 "__route__"（父图的路由歧义中断确实属于父图）
        default_ok = _sig.parameters["default_intent"].default == "__route__" if has_param else False
        _record("L2", "★★_chunk_to_sse 接 default_intent（不再硬写 __route__）",
                has_param and default_ok,
                f"有参数={has_param} 默认值正确={default_ok}")
    except Exception as e:
        _record("L2", "★★_chunk_to_sse 接 default_intent（不再硬写 __route__）",
                False, repr(e))

    # ⑯b resume 分支必须把当前 intent 传进去（有参数 ≠ 调用方真的传了 ——
    #     同 active 字段"写了没人读"的坑，本项目栽过多次）。
    try:
        from pathlib import Path
        _src = Path("v3/main.py").read_text(encoding="utf-8")
        _i = _src.index("async def resume_generator")
        _j = _src.index("# ---------- 首程 ----------")
        _resume_blk = _src[_i:_j]
        passes_intent = "_chunk_to_sse(chunk, default_intent=intent)" in _resume_blk
        _record("L2", "★★resume 分支真的传了 default_intent=intent（不是只加了参数）",
                passes_intent, "已传" if passes_intent else "调用点没传 → bug 原样存在")
    except Exception as e:
        _record("L2", "★★resume 分支真的传了 default_intent=intent（不是只加了参数）",
                False, repr(e))

    # ⑯c ★ 零事件哨兵：驱动一个已结束的图不抛异常、不产 chunk，
    #     必须显式报错。否则下次再有类似成因，依然是"什么都没发生"。
    try:
        from pathlib import Path
        _src = Path("v3/main.py").read_text(encoding="utf-8")
        _i = _src.index("async def resume_generator")
        _j = _src.index("# ---------- 首程 ----------")
        _blk = _src[_i:_j]
        ok = ("_n_chunks" in _blk and "if _n_chunks == 0:" in _blk
              and '"event": "error"' in _blk)
        _record("L2", "★零事件哨兵：续程一个 chunk 都没产时显式报错（不再静默）",
                ok, "已加" if ok else "静默卡死无从排查")
    except Exception as e:
        _record("L2", "★零事件哨兵：续程一个 chunk 都没产时显式报错（不再静默）",
                False, repr(e))

    # ⑯d ★★ 行为验证：模拟"子图冒泡的裸 interrupt"，intent 必须是子图的，
    #     不能是 "__route__"。这条才是真正盯住那个 bug 的（前三条盯的是接线）。
    try:
        import v3.main as _MAIN

        class _Intr:
            def __init__(self, v): self.value = v

        # payload 里没有 intent（review_choice 的 payload 就没有）
        _chunk = {"type": "updates",
                  "data": {"__interrupt__": (_Intr({"kind": "review_choice",
                                                    "question": "q"}),)}}
        _ev1, _d1 = _MAIN._chunk_to_sse(_chunk, default_intent="analysis")
        _ev2, _d2 = _MAIN._chunk_to_sse(_chunk)          # 首程默认
        ok = (_ev1 == "interrupt" and _d1.get("intent") == "analysis"
              and _ev2 == "interrupt" and _d2.get("intent") == "__route__"
              and _d1.get("kind") == "review_choice")
        _record("L2", "★★子图冒泡的中断带子图 intent（续程=analysis / 首程=__route__）",
                ok, f"续程intent={_d1.get('intent')!r} 首程intent={_d2.get('intent')!r}")
    except Exception as e:
        _record("L2", "★★子图冒泡的中断带子图 intent（续程=analysis / 首程=__route__）",
                False, repr(e))


def layer2_viz_hotplug():
    """第 1 刀硬信号：规划白名单读 _viz_bases.yaml，不改 .py 即生效。

    见 v3/docs_开发日志/viz基座热插拔开工须知.md §三。
    ★ 未登记的 chart_type 不得走 skill_gen 顶替用户基座。
    """
    print("\n=== L2 viz 基座热插拔（第 1 刀） ===")
    import inspect
    import shutil
    import tempfile
    from pathlib import Path

    import v3.agents.skill_loader as SL
    import v3.analysis_agents.agents.skill_select as SS
    import v3.analysis_agents.agents.ui_design_agent as UD
    import v3.agents.viz_bases as VB
    from v3.analysis_agents.agents.ui_design_agent import LayoutPlanModel, _validate_layout_plan

    prod_yaml = Path("v3/skills/_viz_bases.yaml")
    try:
        ok = prod_yaml.is_file() and "viz_trend" in prod_yaml.read_text(encoding="utf-8")
        _record("L2", "生产清单 _viz_bases.yaml 存在且含现有 8 基座", ok)
    except Exception as e:
        _record("L2", "生产清单 _viz_bases.yaml 存在且含现有 8 基座", False, repr(e))

    try:
        names = VB.viz_base_names()
        types = VB.valid_chart_types()
        mapping = VB.build_chart_to_skill()
        # ★ 2026-09-24：waterfall 已解禁为用户基座（viz_waterfall），
        #   保留位只剩 custom_chart。这条断言守的是「现有基座映射不变 +
        #   保留图型不进规划白名单」，载体跟着换，规则不变。
        ok = (set(names) >= {"viz_category", "viz_trend", "viz_distribution",
                             "viz_correlation", "viz_grouped_bar", "viz_boxplot",
                             "viz_treemap", "viz_sankey"}
              and {"bar_chart", "line_chart"} <= types
              and "demo_chart" not in types
              and mapping.get("bar_chart") == "viz_category"
              and mapping.get("line_chart") == "viz_trend"
              and mapping.get("custom_chart") is None
              and "custom_chart" in mapping
              and "demo_chart" not in mapping
              and "custom_chart" not in types
              # waterfall 现在是正常基座：有 skill、进白名单
              and mapping.get("waterfall") == "viz_waterfall"
              and "waterfall" in types)
        _record("L2", "现有基座映射不变，custom_chart 不进规划白名单", ok,
                f"bases={len(names)} types={len(types)}")
    except Exception as e:
        _record("L2", "现有基座映射不变，custom_chart 不进规划白名单", False, repr(e))

    try:
        src = Path("v3/analysis_agents/agents/ui_design_agent.py").read_text(encoding="utf-8")
        # 设计原则 / Field 描述不得再手写一份 8 基座枚举
        from v3.analysis_agents.agents import ui_design_agent as _UI
        prompts = "\n".join((_UI._SYSTEM_PROMPT_TEMPLATE, _UI._USER_PROMPT_TEMPLATE,
                             _UI._FIX_PROMPT_TEMPLATE, _UI._REVIEW_PROMPT_TEMPLATE))
        ok = ("{viz_design_hints}" in _UI._SYSTEM_PROMPT_TEMPLATE
              and "{chart_catalog}" in _UI._USER_PROMPT_TEMPLATE
              and "skill_hint = viz_trend" not in src + prompts
              and "viz_category | viz_trend" not in src + prompts
              and "bar_chart | grouped_bar" not in src + prompts)
        _record("L2", "ui_design prompt 用清单拼枚举（禁止手写 8 基座）", ok)
    except Exception as e:
        _record("L2", "ui_design prompt 用清单拼枚举（禁止手写 8 基座）", False, repr(e))

    _eight = [
        ("viz_category", ["bar_chart"], "分类对比"),
        ("viz_trend", ["line_chart"], "趋势折线"),
        ("viz_distribution", ["pie_chart"], "占比"),
        ("viz_correlation", ["heatmap", "scatter"], "相关"),
        ("viz_grouped_bar", ["grouped_bar", "stacked_bar"], "分组柱"),
        ("viz_boxplot", ["boxplot", "violin"], "箱线"),
        ("viz_treemap", ["treemap", "sunburst"], "树图"),
        ("viz_sankey", ["sankey", "funnel"], "桑基"),
    ]

    def _dump(path: Path, extra: list[tuple] | None = None) -> None:
        lines = ["# test viz bases"]
        for name, cts, when in _eight + (extra or []):
            ct = ", ".join(cts)
            lines.append(f"- name: {name}")
            lines.append(f"  file: {name}.md")
            lines.append(f"  chart_types: [{ct}]")
            lines.append(f"  when_to_use: {when}")
            lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")

    def _demo_plan():
        return LayoutPlanModel(
            page_title="t", layout_type="two_col",
            charts=[
                {"chart_id": "c1", "chart_type": "grouped_bar", "title": "交叉",
                 "x_column": "地区", "y_column": "销售额",
                 "color_column": "产品类别", "position": "full_width",
                 "skill_hint": "viz_grouped_bar"},
                {"chart_id": "c2", "chart_type": "line_chart", "title": "趋势",
                 "x_column": "订单日期", "y_column": "销售额",
                 "color_column": None, "position": "full_width",
                 "skill_hint": "viz_trend"},
                {"chart_id": "c3", "chart_type": "boxplot", "title": "分布",
                 "x_column": "地区", "y_column": "利润",
                 "color_column": None, "position": "full_width",
                 "skill_hint": "viz_boxplot"},
                {"chart_id": "c4", "chart_type": "demo_chart", "title": "演示",
                 "x_column": "地区", "y_column": "数量",
                 "color_column": None, "position": "top_right",
                 "skill_hint": "viz_demo"},
            ],
            design_rationale="r",
        )

    profile = _mock_profile()
    orig_path_fn = VB.viz_bases_path
    td = tempfile.mkdtemp(prefix="viz_hotplug_")
    try:
        ypath = Path(td) / "_viz_bases.yaml"
        (Path(td) / "viz_demo.md").write_text(
            "# viz_demo\n\nst.plotly_chart(fig)\n", encoding="utf-8")

        VB.viz_bases_path = lambda: ypath
        VB._reset_for_test()
        _dump(ypath, extra=[("viz_demo", ["demo_chart"], "演示图")])

        skills = SL.get_available_skills()
        hints = UD._valid_skill_hints(skills)
        types = UD._valid_chart_types()
        ok_add = ("viz_demo" in skills
                  and "viz_demo" in hints
                  and "demo_chart" in types)
        errs = _validate_layout_plan(_demo_plan(), profile, skills)
        # 只核 demo 被当成合法图型/skill。MIN_CHARTS 走 .env（本机可能是 4 或 6），
        # 绑「错误列表为空」会把环境门槛当成热插拔失败。
        demo_rejected = any("viz_demo" in e or "demo_chart" in e for e in errs)
        _record("L2", "清单加 viz_demo 且不改 .py → 可选 + 校验认 demo_chart",
                ok_add and not demo_rejected,
                f"in_skills={ok_add} demo被拒={demo_rejected} errs={errs[:2]}")

        # 同文件删掉该项，靠 mtime/size 失效缓存，不调 _reset_for_test
        _dump(ypath, extra=None)
        # Windows 上同秒重写偶发 mtime 不变；强制拨一下，测的是读侧认 stat 而不是「一定能分辨同秒写」
        import os
        os.utime(ypath, None)
        skills2 = SL.get_available_skills()
        hints2 = UD._valid_skill_hints(skills2)
        types2 = UD._valid_chart_types()
        errs2 = _validate_layout_plan(_demo_plan(), profile, skills2)
        ok_drop = ("viz_demo" not in skills2
                   and "viz_demo" not in hints2
                   and "demo_chart" not in types2
                   and any("viz_demo" in e for e in errs2)
                   and any("demo_chart" in e for e in errs2))
        _record("L2", "清单删 viz_demo 立刻不认（进程内重读，不必重启）", ok_drop,
                f"skills有demo={'viz_demo' in skills2} err条数={len(errs2)}")
    except Exception as e:
        _record("L2", "清单加 viz_demo 且不改 .py → 可选 + 校验认 demo_chart",
                False, repr(e))
        _record("L2", "清单删 viz_demo 立刻不认（进程内重读，不必重启）",
                False, repr(e))
    finally:
        VB.viz_bases_path = orig_path_fn
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)

    # 未登记 chart_type 不得走 skill_gen；waterfall 才走
    try:
        import v3.agents.skill_gen_agent as SG
        hits: list[str] = []

        class _FakeGraph:
            def invoke(self, payload):
                hits.append((payload or {}).get("chart_spec", {}).get("chart_type", "?"))
                return {}

        _orig_gen = SG.create_skill_gen_subgraph
        SG.create_skill_gen_subgraph = lambda *a, **k: _FakeGraph()
        try:
            node = SS.create_skill_select_node("http://x", "k", "m")
            base = {
                "insight_report": _mock_insight(),
                "data_profile": _mock_profile(),
                "thread_id": "hotplug-test",
            }
            node({**base, "layout_plan": {"charts": [{
                "chart_id": "c1", "chart_type": "not_a_real_chart",
                "title": "t", "x_column": "地区", "y_column": "销售额",
                "skill_hint": "",
            }]}})
            unreg_hits = list(hits)
            hits.clear()
            # ★ 2026-09-24：waterfall 已有基座，不再走 skill_gen。
            #   保留位只剩 custom_chart，它才是「仍走 skill_gen」那一路。
            node({**base, "layout_plan": {"charts": [{
                "chart_id": "c1", "chart_type": "custom_chart",
                "title": "t", "x_column": "地区", "y_column": "销售额",
                "skill_hint": "",
            }]}})
            gen_hits = list(hits)
        finally:
            SG.create_skill_gen_subgraph = _orig_gen

        src = inspect.getsource(SS.create_skill_select_node)
        ok_src = ("unregistered" in src
                  and "不触发 skill_gen" in src
                  and "resolve_chart_skill" in src)
        ok = (unreg_hits == [] and gen_hits == ["custom_chart"] and ok_src)
        _record("L2", "未登记 chart_type 不走 skill_gen（custom_chart 仍走）", ok,
                f"unreg={unreg_hits} custom_chart={gen_hits} src={ok_src}")
    except Exception as e:
        _record("L2", "未登记 chart_type 不走 skill_gen（custom_chart 仍走）",
                False, repr(e))

    try:
        kind_u, _ = SS.resolve_chart_skill("not_a_real_chart")
        # ★ 2026-09-24：skill_gen 那一分现在由 custom_chart 代表（waterfall 已有基座）
        kind_g, skill_g = SS.resolve_chart_skill("custom_chart")
        kind_b, skill_b = SS.resolve_chart_skill("bar_chart")
        kind_w, skill_w = SS.resolve_chart_skill("waterfall")
        ok = (kind_u == "unregistered"
              and kind_g == "skill_gen" and skill_g is None
              and kind_b == "mapped" and skill_b == "viz_category"
              and kind_w == "mapped" and skill_w == "viz_waterfall")
        _record("L2", "resolve_chart_skill 三分：mapped / skill_gen / unregistered", ok,
                f"{kind_u}/{kind_g}/{kind_b}/{kind_w}")
    except Exception as e:
        _record("L2", "resolve_chart_skill 三分：mapped / skill_gen / unregistered",
                False, repr(e))

    # ★ simple 路径也曾写死 8 个基座（第 1 刀漏了 default_layout_builder）。
    #   新图只在 ui_design 被选到、无 LLM 的保底布局永远看不见 = 接收端没打通。
    orig_path_fn = VB.viz_bases_path
    td = tempfile.mkdtemp(prefix="viz_simple_")
    try:
        ypath = Path(td) / "_viz_bases.yaml"
        lines = ["# simple-path hotplug"]
        for name, cts, when in _eight:
            extra = ""
            if name == "viz_trend":
                extra = "\n  simple:\n    when: time_metric\n    title: 趋势走势"
            elif name == "viz_category":
                extra = "\n  simple:\n    when: cat_metric\n    title: 分类对比"
            elif name == "viz_distribution":
                extra = "\n  simple:\n    when: cat_metric\n    title: 分布占比"
            elif name == "viz_correlation":
                extra = "\n  simple:\n    when: two_numeric\n    title: 维度关联"
            elif name == "viz_grouped_bar":
                extra = "\n  simple:\n    when: two_cat_metric\n    title: 交叉"
            elif name == "viz_boxplot":
                extra = "\n  simple:\n    when: pad\n    title: 分布"
            lines.append(f"- name: {name}\n  file: {name}.md\n  chart_types: [{', '.join(cts)}]{extra}\n")
        lines.append(
            "- name: viz_demo\n  file: viz_demo.md\n  chart_types: [demo_chart]\n"
            "  simple:\n    when: cat_metric\n    title: 演示对比\n"
        )
        ypath.write_text("\n".join(lines), encoding="utf-8")
        VB.viz_bases_path = lambda: ypath
        VB._reset_for_test()
        layout = SS.default_layout_builder(_mock_insight(), _mock_profile())
        hints = [c["skill_hint"] for c in layout.get("charts", [])]
        ok_in = "viz_demo" in hints
        # 从清单拿掉 demo 再跑，simple 立刻不再出这张图
        ypath.write_text("\n".join(lines[:-1]), encoding="utf-8")
        import os as _os
        _os.utime(ypath, None)
        layout2 = SS.default_layout_builder(_mock_insight(), _mock_profile())
        hints2 = [c["skill_hint"] for c in layout2.get("charts", [])]
        ok_out = "viz_demo" not in hints2
        # 现有 8 基座的 simple 行为：treemap/sankey 仍是 never，不应出现
        ok_core = ("viz_trend" in hints2 and "viz_category" in hints2
                   and "viz_treemap" not in hints2 and "viz_sankey" not in hints2)
        _record("L2", "simple 路径读清单：加 viz_demo 出图、删立刻不出、treemap 仍 never",
                ok_in and ok_out and ok_core,
                f"有demo={ok_in} 删后={ok_out} 核心={ok_core} hints={hints}")
    except Exception as e:
        _record("L2", "simple 路径读清单：加 viz_demo 出图、删立刻不出、treemap 仍 never",
                False, repr(e))
    finally:
        VB.viz_bases_path = orig_path_fn
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def layer2_viz_command():
    """接收端写路径：apply_viz_command 改磁盘，overwrite 写侧双把关。

    见 viz基座热插拔开工须知.md §三 / §五。不调 LLM，不碰生产 skills/。


    """
    print("\n=== L2 viz 接收端写路径 apply_viz_command ===")
    import json
    import shutil
    import tempfile
    from pathlib import Path

    import v3.analysis_agents.agents.skill_select as SS
    import v3.agents.viz_bases as VB

    seed = """\
- name: viz_trend
  file: viz_trend.md
  chart_types: [line_chart]
  when_to_use: 趋势折线
  simple:
    when: time_metric
    title: 趋势走势
- name: viz_distribution
  file: viz_distribution.md
  chart_types: [pie_chart]
  when_to_use: 占比
  simple:
    when: cat_metric
    title: 分布占比
    position: top_right
- name: viz_category
  file: viz_category.md
  chart_types: [bar_chart]
"""
    orig_path_fn = VB.viz_bases_path
    td = tempfile.mkdtemp(prefix="viz_cmd_")
    try:
        root = Path(td)
        ypath = root / "_viz_bases.yaml"
        ypath.write_text(seed, encoding="utf-8")
        (root / "viz_trend.md").write_text("# viz_trend\nold trend\n", encoding="utf-8")
        (root / "viz_distribution.md").write_text("# viz_distribution\nold pie\n", encoding="utf-8")
        (root / "viz_category.md").write_text("# viz_category\nold bar\n", encoding="utf-8")
        VB.viz_bases_path = lambda: ypath
        VB._reset_for_test()

        def _yaml_text() -> str:
            return ypath.read_text(encoding="utf-8")

        def _names() -> list[str]:
            VB._reset_for_test()
            return VB.viz_base_names()

        # 非法 action / 名字：磁盘不动
        before = _yaml_text()
        r = VB.apply_viz_command({"action": "reject", "name": "viz_demo", "file": "x"})
        ok = (not r["ok"] and r["error"] == "invalid_action" and _yaml_text() == before)
        _record("L2", "reject 停在插入端：写路径拒且 yaml 不动", ok, r.get("error", ""))

        r = VB.apply_viz_command({"action": "insert", "name": "viz_trend_v2",
                                  "chart_types": ["demo_chart"], "file": "# x\n"})
        _record("L2", "变体名 _vN 拒绝，不发明槽名",
                not r["ok"] and r["error"] == "invalid_name" and "viz_trend_v2" not in _names(),
                r.get("reason", ""))

        r = VB.apply_viz_command({"action": "insert", "name": "饼图",
                                  "chart_types": ["demo_chart"], "file": "# x\n"})
        _record("L2", "非 viz_* 名称拒绝，接收端不起名",
                not r["ok"] and r["error"] == "invalid_name" and _yaml_text() == before)

        # ★ 2026-09-24：waterfall 已解禁。保留位只剩 custom_chart / kpi_cards，
        #   这条断言守「保留图型不得写入用户基座清单」，两个都验一遍。
        for _reserved in ("custom_chart", "kpi_cards"):
            r = VB.apply_viz_command({"action": "insert", "name": "viz_demo",
                                      "chart_types": [_reserved], "file": "# x\n"})
            _record("L2", f"{_reserved} 不得写入用户基座清单",
                    not r["ok"] and r["error"] == "reserved_chart_type",
                    r.get("error", ""))

        r = VB.apply_viz_command({"action": "insert", "name": "viz_pie2",
                                  "chart_types": ["pie_chart"], "file": "# pie2\n"})
        _record("L2", "insert 占用已有 pie_chart 槽 → 拒",
                not r["ok"] and r["error"] == "type_occupied" and "viz_pie2" not in _names())

        # 真正新图型 insert
        r = VB.apply_viz_command({
            "action": "insert",
            "name": "viz_demo",
            "chart_types": ["demo_chart"],
            "when_to_use": "演示图",
            "simple": {"when": "cat_metric", "title": "演示对比"},
            "file": "# viz_demo\nst.plotly_chart(fig)\n",
            "reason": "新图型",
        })
        names = _names()
        mapping = VB.build_chart_to_skill()
        demo_md = (root / "viz_demo.md").read_text(encoding="utf-8")
        ok_ins = (r["ok"] and "viz_demo" in names
                  and mapping.get("demo_chart") == "viz_demo"
                  and "st.plotly_chart" in demo_md
                  and mapping.get("line_chart") == "viz_trend")
        _record("L2", "insert 新图型 → yaml+md 落盘，旧映射不变", ok_ins,
                f"ok={r['ok']} names={names} err={r.get('error')}")

        # 同名再 insert 应拒
        r = VB.apply_viz_command({
            "action": "insert", "name": "viz_demo",
            "chart_types": ["demo_chart"], "file": "# overwritten?\n",
        })
        still = (root / "viz_demo.md").read_text(encoding="utf-8")
        _record("L2", "槽已在清单时 insert 拒，不覆盖正文",
                not r["ok"] and r["error"] == "slot_exists" and "overwritten?" not in still)

        # 反例：来稿槽名 viz_trend、类型却是饼图
        trend_before = (root / "viz_trend.md").read_text(encoding="utf-8")
        yaml_before = _yaml_text()
        r = VB.apply_viz_command({
            "action": "overwrite",
            "name": "viz_trend",
            "chart_types": ["pie_chart"],
            "file": "# 其实是饼图\n",
        })
        trend_after = (root / "viz_trend.md").read_text(encoding="utf-8")
        ok_gate = (not r["ok"]
                   and r["error"] == "overwrite_type_mismatch"
                   and trend_after == trend_before
                   and _yaml_text() == yaml_before)
        _record("L2", "overwrite 双把关：viz_trend + pie_chart 拒，磁盘不动",
                ok_gate, r.get("reason", ""))

        # 同类覆盖占比槽
        r = VB.apply_viz_command({
            "action": "overwrite",
            "name": "viz_distribution",
            "chart_types": ["pie_chart"],
            "file": "# viz_distribution\nnew pie\n",
            "reason": "人选新版",
        })
        pie = (root / "viz_distribution.md").read_text(encoding="utf-8")
        dist = VB._base_by_name("viz_distribution")
        ok_ow = (r["ok"] and "new pie" in pie
                 and dist is not None and dist.chart_types == ("pie_chart",)
                 and dist.simple_when == "cat_metric")
        _record("L2", "overwrite viz_distribution + pie 同类双过，simple 保留",
                ok_ow, r.get("reason", ""))

        # simple.when 非法 → never，不扩展枚举
        r = VB.apply_viz_command({
            "action": "overwrite",
            "name": "viz_distribution",
            "simple": {"when": "brand_new_trigger", "title": "x"},
            "file": "# viz_distribution\nnew pie\n",
        })
        dist = VB._base_by_name("viz_distribution")
        _record("L2", "未知 simple.when 落 never，不扩展枚举",
                r["ok"] and dist is not None and dist.simple_when == "never")

        # 有血缘不得 unlink
        (root / "_registry.json").write_text(json.dumps({
            "version": 1,
            "skills": {
                "viz_trend_v7": {"active": True, "upgraded_from": "viz_trend"},
            },
        }, ensure_ascii=False), encoding="utf-8")
        r = VB.apply_viz_command({"action": "delete", "name": "viz_trend"})
        _record("L2", "delete 有 upgraded_from 指向 → 拒 unlink",
                not r["ok"] and r["error"] == "has_lineage"
                and (root / "viz_trend.md").is_file()
                and "viz_trend" in _names(),
                r.get("reason", ""))

        # 无血缘可删；变体文件（generated）不在这次命令范围内
        r = VB.apply_viz_command({"action": "delete", "name": "viz_demo"})
        mapping2 = VB.build_chart_to_skill()
        _record("L2", "delete 无血缘 → yaml 去槽、md unlink、规划不认",
                r["ok"] and "viz_demo" not in _names()
                and not (root / "viz_demo.md").is_file()
                and "demo_chart" not in mapping2)

        # 读路径立刻认 overwrite 后的清单（simple 仍走 yaml）
        VB._reset_for_test()
        # 上面把 distribution 的 simple 写成了 never，补回去再验读侧
        VB.apply_viz_command({
            "action": "overwrite",
            "name": "viz_distribution",
            "chart_types": ["pie_chart"],
            "simple": {"when": "cat_metric", "title": "分布占比", "position": "top_right"},
            "file": "# viz_distribution\nnew pie\n",
        })
        kind, skill = SS.resolve_chart_skill("pie_chart")
        _record("L2", "写完后 resolve_chart_skill 立刻认覆盖后的槽",
                kind == "mapped" and skill == "viz_distribution")
    except Exception as e:
        _record("L2", "apply_viz_command 写路径套件", False, repr(e))
    finally:
        VB.viz_bases_path = orig_path_fn
        VB._reset_for_test()
        shutil.rmtree(td, ignore_errors=True)


def layer2_viz_insert():
    """插入端：内容闸 → 双把关决策 → interrupt。见须知 §四 / §八。"""
    from v3.tests.studios.verify_viz_studio import run as _run_insert, _FAIL as _ins_fail, _PASS as _ins_pass
    _run_insert()
    # verify 自己已经打印过；这里只记进总账，避免套件名淹没在重复行里
    n_fail = len(_ins_fail)
    _record("L2", f"viz_studio 插入离线套件 {len(_ins_pass)}/{len(_ins_pass)+n_fail}",
            n_fail == 0,
            ("失败: " + "; ".join(_ins_fail)) if n_fail else "")


def main():
    run_llm = "--llm" in sys.argv

    # ★★ 2026-09-14：L2 全层强制关闭教训向量检索。**这不是洁癖，是修一个真问题。**
    #   本文件从不 load_dotenv，但 `layer2_chart_insights` 会传递性 import `v3.main`，
    #   而那个模块**在模块级** load_dotenv() —— 于是 .env 里的真凭证被灌进本进程。
    #   第三步把向量接进 `search_lessons` 之后，这个泄漏立刻变成：
    #     L2 的离线套件开始**真的调阿里云 embedding**，并在 %TEMP% 里落下 Chroma 库。
    #   后果不只是花钱：断网机器上这些断言会换一条路径跑，而"结果因环境而变"
    #   的测试等于没有测试（同 verify_s4 依赖生产注册表状态那个毛病）。
    #   ⚠ 必须**在任何 layer 之前**设：load_dotenv 默认不覆盖已存在的环境变量，
    #     所以先设就压得住后面的模块级 load_dotenv。
    #   本层要测向量的那个套件自己会显式开关（layer2_lesson_vectorstore），不受影响。
    os.environ.setdefault("EMBEDDING_ENABLED", "false")
    if os.environ.get("EMBEDDING_ENABLED") != "false":
        os.environ["EMBEDDING_ENABLED"] = "false"

    print("=" * 60)
    print("阶段 0 验证：sub_agents 独立验证（不碰主图）")
    print("=" * 60)

    layer1_imports()
    layer2_pure()
    layer2_chart_insights()
    layer2_viz_column_guard()
    layer2_skill_trials()
    layer2_skill_dry_run()
    layer2_skill_merge()
    layer2_give_up_accounting()
    layer2_realmachine_0904()
    layer2_transient_split()
    layer2_streamlit_state_sandbox_scoped()
    layer2_dashboard_tabs_layout()
    layer2_screenshot_run_code_unified()
    layer2_screenshot_visibility()
    layer2_skill_archive()
    layer2_skill_evolve()
    layer2_skill_gen_fix_loop()
    layer2_lesson_filename_unique()
    layer2_lesson_retrieval()
    layer2_lesson_vectorstore()
    layer2_llm_numeric_coerce()
    layer2_review_choice()
    layer2_viz_hotplug()
    layer2_viz_command()
    layer2_viz_insert()
    if run_llm:
        from dotenv import load_dotenv
        load_dotenv()
        layer3_llm()
    else:
        print("\n=== L3 LLM ===")
        print("  (跳过，加 --llm 启用)")

    # 汇总
    print("\n" + "=" * 60)
    n_pass = sum(1 for _, _, s in _results if s == PASS)
    n_fail = sum(1 for _, _, s in _results if s == FAIL)
    n_skip = sum(1 for _, _, s in _results if s == SKIP)
    print(f"汇总：{PASS} {n_pass}   {FAIL} {n_fail}   {SKIP} {n_skip}")
    if n_fail:
        print("\n失败项：")
        for layer, name, s in _results:
            if s == FAIL:
                print(f"  - [{layer}] {name}")
    print("=" * 60)
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()
