"""S2 验证 —— 主循环（图结构 + 路由分流 + 节点桩测），不调 LLM、不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.script_agents.verify_s2

重点在【路由分流】：那几个 router 决定"重试 / 升级 skill / 硬终止 / 降级交付"，
判错的后果分两头都很重 ——
  放行危险脚本 = 安全事故；该降级时却终止 = 用户白等一场、空手而归。
所以这里穷举组合，而不是只走 happy path。

配套自测（各自独立跑）：
  verify_s1              static_review 五类检查 + 绕过用例（97/0）
  _skill_selftest        基座 skill 真跑 + 净化不改坏代码（35/0）
  _verify_selftest       三遍验证 harness + 判定逻辑（38/0）
"""
from __future__ import annotations

import os

from v3.script_agents.config import script_config
from v3.script_agents.graph.script_graph import (
    after_confirm_router,
    after_review_router,
    after_static_router,
    after_verify_router,
    count_global,
    global_exhausted,
    should_upgrade_skill,
)
from v3.script_agents.state import ScriptState

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


MAX_CODE = script_config.max_code_retry        # 3
MAX_REVIEW = script_config.max_review_retry    # 2
MAX_GLOBAL = script_config.max_global_iteration  # 3


# ============================================================
print("=" * 60)
print("[1] 图结构（编译 + 节点/边齐全）")
print("=" * 60)

from v3.script_agents.graph.script_graph import create_script_agent

agent = create_script_agent("http://x", "k", "dk")
graph = agent.get_graph()
nodes = {n for n in graph.nodes if n not in ("__start__", "__end__")}

EXPECTED_NODES = {
    "data_profiling", "pick_sheet", "script_intake", "confirm_spec", "script_plan",
    "script_skill_gen", "tick", "script_codegen", "static_review",
    "sandbox_verify", "script_review", "deliver", "script_memory",
    "block", "finalize",
}
check("图可编译", agent is not None)
check("节点齐全", nodes == EXPECTED_NODES,
      f"多={nodes - EXPECTED_NODES} 缺={EXPECTED_NODES - nodes}")
check("有 checkpointer（interrupt/resume 的前提）",
      agent.checkpointer is not None)

edges = {(e.source, e.target) for e in graph.edges}
# 关键连边：流程主干 + 三处回边 + 两个终局
for src, dst, why in [
    ("__start__", "data_profiling", "入口"),
    ("data_profiling", "pick_sheet", "★ 画像后先定处理哪张 sheet（多 sheet 时中断）"),
    ("pick_sheet", "script_intake", "★ 按选定 sheet 的列名结构化需求"),
    ("script_intake", "confirm_spec", "结构化后确认"),
    ("confirm_spec", "script_intake", "★ revise 回边（修正后重新理解）"),
    ("confirm_spec", "script_plan", "确认后规划"),
    ("script_plan", "script_skill_gen", "规划后生成专属 skill"),
    ("script_skill_gen", "tick", "skill 后进计数"),
    ("tick", "script_codegen", "计数后生成代码"),
    ("script_codegen", "static_review", "代码先过静态检查"),
    ("script_codegen", "block", "★ 生成服务故障→终止（非代码问题，2026-08-06 真机）"),
    ("static_review", "sandbox_verify", "静态过→沙箱三遍"),
    ("static_review", "tick", "★ 静态不过回 codegen"),
    ("static_review", "script_skill_gen", "★ 超限升级 skill"),
    ("static_review", "block", "★ 危险调用硬终止"),
    ("sandbox_verify", "script_review", "验证过→评审"),
    ("sandbox_verify", "tick", "★ 验证不过回 codegen"),
    ("sandbox_verify", "script_skill_gen", "★ 超限升级 skill"),
    ("sandbox_verify", "block", "★ 沙箱环境故障→终止（非脚本问题）"),
    ("script_review", "deliver", "评审过→交付"),
    ("script_review", "tick", "★ 评审打回回 codegen"),
    ("script_review", "script_skill_gen", "★ 超限升级 skill"),
    ("script_review", "block", "★ 脚本不可用→终止"),
    ("deliver", "script_memory", "交付后沉淀"),
    ("deliver", "block", "★ 宿主机上结果表落盘/打开失败→终止（不能报成功）"),
    ("block", "script_memory", "★ 终止也要沉淀教训（失败更值得记）"),
    ("script_memory", "finalize", "沉淀后清理沙箱"),
    ("finalize", "__end__", "出口"),
]:
    check(f"边 {src} → {dst}（{why}）", (src, dst) in edges)


# ============================================================
print()
print("=" * 60)
print("[2] 需求确认路由（interrupt 的两种答复）")
print("=" * 60)

check("确认 → 进规划", after_confirm_router({"spec_confirmed": True}) == "proceed")
check("要修正 → 回 intake", after_confirm_router({"spec_confirmed": False}) == "revise")
check("字段缺失（首次经过）→ 回 intake", after_confirm_router({}) == "revise")


# ============================================================
print()
print("=" * 60)
print("[3] skill 升级判据（README §六：超限 + 未升级过，且只升一次）")
print("=" * 60)

check("code_retry 未超限 → 不升级",
      not should_upgrade_skill({"code_retry": MAX_CODE - 1}))
check(f"code_retry 达上限({MAX_CODE}) → 升级",
      should_upgrade_skill({"code_retry": MAX_CODE}))
check(f"review_retry 达上限({MAX_REVIEW}) → 升级",
      should_upgrade_skill({"review_retry": MAX_REVIEW}))
check("★ 已升级过 → 不再升级（防无限升级：改 skill→还错→再改 skill）",
      not should_upgrade_skill({"code_retry": 99, "review_retry": 99,
                                "skill_revised": True}))
check("两个计数器都没到 → 不升级",
      not should_upgrade_skill({"code_retry": 1, "review_retry": 1}))
check("空 state → 不升级", not should_upgrade_skill({}))

check(f"global_iteration 达上限({MAX_GLOBAL}) → 耗尽",
      global_exhausted({"global_iteration": MAX_GLOBAL}))
check("global_iteration 未达上限 → 未耗尽",
      not global_exhausted({"global_iteration": MAX_GLOBAL - 1}))
check("tick 节点递增计数", count_global({"global_iteration": 2}) == {"global_iteration": 3})
check("tick 从空 state 起算", count_global({}) == {"global_iteration": 1})


# ============================================================
print()
print("=" * 60)
print("[4] 静态检查路由（★ 安全闸：危险调用与'没写好'必须分开）")
print("=" * 60)

DANGER = {"has_dangerous": True, "issues": [{"kind": "dangerous"}]}
NOT_DANGER = {"has_dangerous": False, "issues": [{"kind": "argparse"}]}

# ---- codegen 后的服务故障分流（2026-08-06 真机）----
# 上游 API 连续 502/503 时 codegen 一行代码都没生成，而"空代码"进 static_review
# 会被判成 syntax 错误 → 流程去修一个不存在的代码问题（retry → 重生成 skill →
# 全局迭代耗尽），白烧四轮、最终无产出，报给用户的原因还是错的。
from v3.script_agents.graph.script_graph import after_codegen_router  # noqa: E402

check("★★ codegen 服务故障 → 终止（不进静态检查，别把服务问题当代码问题修）",
      after_codegen_router({"blocked": True, "script_code": ""}) == "block")
check("codegen 正常 → 进静态检查",
      after_codegen_router({"script_code": "import argparse"}) == "static")
check("codegen 未标记 blocked（字段缺失）→ 按正常走",
      after_codegen_router({}) == "static")

from v3.script_agents._util import (  # noqa: E402
    LLM_MAX_RETRY, call_llm_with_retry, is_transient_api_error,
)

# ★ 判定要落在【真机实际收到的错误文本】上，不是想象的格式
for msg, want, why in [
    ("Error code: 502 - {'title': 'Error 502: Bad gateway'}", True,
     "真机实收：Cloudflare 502"),
    ("Error code: 503 - {'message': 'Service temporarily unavailable'}", True,
     "真机实收：503"),
    ("Error code: 429 - rate limit exceeded", True, "限流"),
    ("Connection aborted, RemoteDisconnected", True, "瞬时断连"),
    ("timed out while waiting for handshake response", True, "握手超时"),
    ("Error code: 401 - invalid api key", False, "★ 鉴权失败：重试没用"),
    ("context_length_exceeded: too many tokens", False, "★ 提示词过长：重试没用"),
]:
    check(f"{'瞬时' if want else '非瞬时'}：{why}",
          is_transient_api_error(Exception(msg)) is want, msg[:60])

# 重试语义：瞬时故障要真的重试，非瞬时故障一次就放弃（别白烧）
import v3.script_agents._util as _u  # noqa: E402

_orig_sleep = _u.LLM_RETRY_BASE_SLEEP
_u.LLM_RETRY_BASE_SLEEP = 0.001   # 自测不真等
try:
    _n = {"c": 0}

    def _flaky():
        _n["c"] += 1
        if _n["c"] < 3:
            raise Exception("Error code: 503 - Service temporarily unavailable")
        return "OK"

    _r, _e = call_llm_with_retry(_flaky, stage="t")
    check("★ 瞬时故障：退避重试后成功（抖动被吸收，不消耗 code_retry 预算）",
          _r == "OK" and _e is None and _n["c"] == 3, f"调用 {_n['c']} 次")

    _n2 = {"c": 0}

    def _auth():
        _n2["c"] += 1
        raise Exception("Error code: 401 - invalid api key")

    _r2, _e2 = call_llm_with_retry(_auth, stage="t")
    check("★ 非瞬时故障：只调一次就放弃（重试没用，别白烧）",
          _r2 is None and _e2 is not None and _n2["c"] == 1, f"调用 {_n2['c']} 次")

    _n3 = {"c": 0}

    def _always():
        _n3["c"] += 1
        raise Exception("502 Bad gateway")

    _r3, _e3 = call_llm_with_retry(_always, stage="t")
    check(f"持续故障：用尽 {LLM_MAX_RETRY} 次后返回错误（不无限重试）",
          _r3 is None and _e3 is not None and _n3["c"] == LLM_MAX_RETRY,
          f"调用 {_n3['c']} 次")
    check("★ call_llm_with_retry 不抛异常（失败语义由各节点自己定）",
          True)
finally:
    _u.LLM_RETRY_BASE_SLEEP = _orig_sleep

# ★ 三个 LLM 节点必须用同一套判定：否则同一次抖动在三处表现不同
#   （一处降级、一处重试、一处当代码错误），排查时对不上。
import inspect as _insp  # noqa: E402

for _label, _mod in (
    ("script_codegen", "v3.script_agents.agents.script_codegen"),
    ("script_plan", "v3.script_agents.agents.script_plan"),
    ("script_skill_gen", "v3.script_agents.agents.script_skill_gen"),
):
    _m = __import__(_mod, fromlist=["x"])
    check(f"★ {_label} 用共用的 call_llm_with_retry（单一事实源）",
          "call_llm_with_retry" in _insp.getsource(_m))

check("通过 → 沙箱验证",
      after_static_router({"static_passed": True}) == "verify")

check("危险调用 + 首次 → 先回 codegen 重写（给一次机会）",
      after_static_router({"static_passed": False, "static_result": DANGER}) == "retry")
check("★ 危险调用 + 已升级过 skill → 硬终止（绝不交付）",
      after_static_router({"static_passed": False, "static_result": DANGER,
                           "skill_revised": True}) == "block")
check("★ 危险调用 + 全局耗尽 → 硬终止",
      after_static_router({"static_passed": False, "static_result": DANGER,
                           "global_iteration": MAX_GLOBAL}) == "block")

check("非危险问题 + 超限 → 升级 skill",
      after_static_router({"static_passed": False, "static_result": NOT_DANGER,
                           "code_retry": MAX_CODE}) == "skill_gen")
check("非危险问题 + 全局耗尽 + 已升级 → 转验证兜底（不好用≠不安全）",
      after_static_router({"static_passed": False, "static_result": NOT_DANGER,
                           "skill_revised": True,
                           "global_iteration": MAX_GLOBAL}) == "verify")
check("非危险问题 + 未超限 → 回 codegen",
      after_static_router({"static_passed": False, "static_result": NOT_DANGER,
                           "code_retry": 1}) == "retry")

# ★★ 最关键的一条：危险调用绝不能通过任何路径走到交付
print()
print("  ── 穷举：危险调用在任何状态组合下都不能被放行 ──")
leaks = []
for skill_revised in (False, True):
    for gi in range(0, MAX_GLOBAL + 2):
        for cr in range(0, MAX_CODE + 2):
            for rr in range(0, MAX_REVIEW + 2):
                st = {"static_passed": False, "static_result": DANGER,
                      "skill_revised": skill_revised, "global_iteration": gi,
                      "code_retry": cr, "review_retry": rr}
                dest = after_static_router(st)
                # 允许 retry / skill_gen / block；绝不允许 verify（那是通往交付的路）
                if dest == "verify":
                    leaks.append(st)
check("★ 危险调用永不路由到 verify（通往交付的唯一入口）",
      not leaks, f"{len(leaks)} 种组合泄漏，例：{leaks[:2]}")


# ============================================================
print()
print("=" * 60)
print("[5] 沙箱验证路由")
print("=" * 60)

check("三遍全过 → 评审", after_verify_router({"verify_passed": True}) == "review")
check("未过 + 未超限 → 回 codegen",
      after_verify_router({"verify_passed": False, "code_retry": 1}) == "retry")
check("未过 + 超限 → 升级 skill",
      after_verify_router({"verify_passed": False, "code_retry": MAX_CODE}) == "skill_gen")
# ★ 2026-09-28 改判：原为"转评审兜底"。那条路让 real 都没跑通的脚本进了评审，
#   评审一放行就交付了一个没有结果表的产物 —— 正是"流程成功了但没有 Excel"。
check("★ 未过 + 已升级 + 全局耗尽 → 终止（没有合格结果表就不交付）",
      after_verify_router({"verify_passed": False, "skill_revised": True,
                           "global_iteration": MAX_GLOBAL}) == "block")
check("★ 穷举：verify 没过时任何计数组合都不路由到 review",
      all(after_verify_router({"verify_passed": False, "skill_revised": sr,
                               "global_iteration": gi, "code_retry": cr}) != "review"
          for sr in (False, True) for gi in range(MAX_GLOBAL + 2)
          for cr in range(MAX_CODE + 2)))

# ★ 沙箱环境故障 ≠ 脚本有问题（2026-08-03 真机实测）
# Daytona 的 WebSocket 掉线被当成代码问题：code_retry 照加、加到超限还升级了 skill
# —— 拿一个完全正确的脚本反复"修"一个根本不在脚本里的问题。
print()
print("  ── 环境故障必须终止，不能计重试/升级 skill ──")
check("★ blocked（环境故障）→ block",
      after_verify_router({"verify_passed": False, "blocked": True}) == "block")
check("★ 环境故障优先于'超限升级 skill'判断（否则白升一次）",
      after_verify_router({"verify_passed": False, "blocked": True,
                           "code_retry": MAX_CODE}) == "block")
check("★ 环境故障优先于'全局耗尽转评审'（否则会交付未验证的脚本）",
      after_verify_router({"verify_passed": False, "blocked": True,
                           "global_iteration": MAX_GLOBAL}) == "block")
check("环境故障穷举：任何计数组合下都终止",
      all(after_verify_router({"verify_passed": False, "blocked": True,
                               "code_retry": cr, "review_retry": rr,
                               "global_iteration": gi,
                               "skill_revised": sr}) == "block"
          for cr in (0, MAX_CODE) for rr in (0, MAX_REVIEW)
          for gi in (0, MAX_GLOBAL) for sr in (False, True)))
# 反向：没有 blocked 标志时不能误终止（否则普通失败也走不到重试）
check("未置 blocked 的普通失败仍走重试（不误终止）",
      after_verify_router({"verify_passed": False, "code_retry": 1}) == "retry")


# ============================================================
print()
print("=" * 60)
print("[6] 评审路由（★ 降级交付 vs 终止：脚本能跑才允许降级）")
print("=" * 60)

# 能走到评审的真实 state 一定带着合格结果表（verify_passed + 恰好一个 result_files）
_OK = {"verify_passed": True, "result_files": {"结果.xlsx": "eA=="}}

check("评审通过 → 交付", after_review_router({"review_passed": True, **_OK}) == "deliver")
check("打回 + 未超限 → 回 codegen",
      after_review_router({"review_passed": False, "review_retry": 1, **_OK}) == "retry")
check("打回 + 超限 → 升级 skill",
      after_review_router({"review_passed": False,
                           "review_retry": MAX_REVIEW, **_OK}) == "skill_gen")

# ★★ 交付闸（2026-09-28）：没有合格结果表，评审说什么都不交付
print()
print("  ── 交付闸：没有合格结果表绝不交付 ──")
check("★ 评审通过但没有结果表 → 终止",
      after_review_router({"review_passed": True, "verify_passed": True,
                           "result_files": {}}) == "block")
check("★ 评审通过但 verify 没过（残留了上轮 result_files）→ 终止",
      after_review_router({"review_passed": True, "verify_passed": False,
                           "result_files": {"r.xlsx": "x"}}) == "block")
check("★ 评审通过但结果文件不止一个 → 终止",
      after_review_router({"review_passed": True, "verify_passed": True,
                           "result_files": {"a.xlsx": "x", "b.xlsx": "y"}}) == "block")
_leak = []
for _vp in (False, True):
    for _rf in ({}, {"a.xlsx": "x", "b.xlsx": "y"}):
        for _rp in (False, True):
            for _sr in (False, True):
                for _gi in range(0, MAX_GLOBAL + 2):
                    for _rr in range(0, MAX_REVIEW + 2):
                        _st = {"verify_passed": _vp, "result_files": _rf, "review_passed": _rp,
                               "skill_revised": _sr, "global_iteration": _gi,
                               "review_retry": _rr, "static_passed": True}
                        if after_review_router(_st) == "deliver":
                            _leak.append(_st)
check("★ 穷举：结果表不合格时任何计数组合都不路由到 deliver",
      not _leak, f"{len(_leak)} 种组合泄漏，例：{_leak[:1]}")

# 降级交付：静态过 + 结果表合格 + 评审反复不过 → 交付但留痕
check("★ 已升级 + 脚本能跑（静态过+验证过）→ 降级交付",
      after_review_router({"review_passed": False, "skill_revised": True,
                           "static_passed": True, **_OK}) == "deliver")
check("★ 已升级 + 静态没过 → 终止（安全问题不许降级交付）",
      after_review_router({"review_passed": False, "skill_revised": True,
                           "static_passed": False, "verify_passed": True}) == "block")
check("★ 已升级 + 验证没过 → 终止（跑不起来的脚本交出去没意义）",
      after_review_router({"review_passed": False, "skill_revised": True,
                           "static_passed": True, "verify_passed": False}) == "block")
check("全局耗尽 + 脚本能跑 → 降级交付",
      after_review_router({"review_passed": False, "global_iteration": MAX_GLOBAL,
                           "static_passed": True, **_OK}) == "deliver")


# ============================================================
print()
print("=" * 60)
print("[7] 循环收敛（穷举：任何状态都不会无限打转）")
print("=" * 60)

# 模拟最坏路径：每轮都失败，看会不会在有限步内走到 block 或 deliver。
# 无限打转是这类回边设计最典型的 bug —— 一旦发生，用户永远等不到结果。
def _simulate(danger: bool, static_ok: bool, verify_ok: bool, review_ok: bool,
              max_steps: int = 60) -> tuple[str, int]:
    """按最坏情况推进：每次经过 tick 递增全局计数，各计数器只增不减
    （除了 skill 升级会归零，模拟 script_skill_gen 的行为）。"""
    st = {"global_iteration": 0, "code_retry": 0, "review_retry": 0,
          "skill_revised": False,
          "static_passed": static_ok, "verify_passed": verify_ok,
          # sandbox_verify 的契约：verify_passed ⇔ 恰好取回一个合格结果表
          "result_files": {"r.xlsx": "x"} if verify_ok else {},
          "review_passed": review_ok,
          "static_result": {"has_dangerous": danger,
                            "issues": [{"kind": "dangerous" if danger else "argparse"}]}}
    steps = 0
    stage = "static"
    while steps < max_steps:
        steps += 1
        if stage == "static":
            dest = after_static_router(st)
        elif stage == "verify":
            dest = after_verify_router(st)
        else:
            dest = after_review_router(st)

        if dest == "block":
            return "block", steps
        if dest == "deliver":
            return "deliver", steps
        if dest == "skill_gen":
            # 模拟 script_skill_gen：置位 skill_revised + 归零两个计数器
            st["skill_revised"] = True
            st["code_retry"] = 0
            st["review_retry"] = 0
            st["global_iteration"] += 1   # 经 tick
            stage = "static"
            continue
        if dest == "retry":
            st["global_iteration"] += 1   # 经 tick
            if stage in ("static", "verify"):
                st["code_retry"] += 1
            else:
                st["review_retry"] += 1
            stage = "static"
            continue
        # 前进
        stage = {"verify": "verify", "review": "review"}[dest]
    return "LOOP", steps


for label, args, expect in [
    ("危险调用一直不改", dict(danger=True, static_ok=False, verify_ok=False, review_ok=False), "block"),
    # ★ 2026-09-28：这两条原期望 None（收敛即可）—— 当时终局可能是"验证没过却交付"。
    #   现在没有合格结果表必定终止。
    ("静态一直不过（非危险）", dict(danger=False, static_ok=False, verify_ok=False, review_ok=False), "block"),
    ("静态过但验证一直不过", dict(danger=False, static_ok=True, verify_ok=False, review_ok=False), "block"),
    ("跑得通但评审一直打回", dict(danger=False, static_ok=True, verify_ok=True, review_ok=False), "deliver"),
    ("一切正常", dict(danger=False, static_ok=True, verify_ok=True, review_ok=True), "deliver"),
]:
    outcome, steps = _simulate(**args)
    check(f"{label} → {outcome}（{steps} 步收敛）", outcome != "LOOP",
          "没有收敛，存在无限打转风险！")
    if expect:
        check(f"  └ 终局为 {expect}", outcome == expect, f"实际 {outcome}")

# ★ 单独确认：跑得通但评审不过，必须是降级交付而不是终止
outcome, _ = _simulate(danger=False, static_ok=True, verify_ok=True, review_ok=False)
check("★ 能跑但评审不过 → 降级交付（用户拿到东西 + 产物留痕），不是空手而归",
      outcome == "deliver", f"实际 {outcome}")
# ★ 危险脚本必须终止，绝不能降级交付
outcome, _ = _simulate(danger=True, static_ok=False, verify_ok=True, review_ok=True)
check("★ 危险脚本 → 硬终止（哪怕验证/评审都说好）", outcome == "block", f"实际 {outcome}")


# ============================================================
print()
print("=" * 60)
print("[8] 节点桩测（不调 LLM：确认中断节点 + 静态检查 + 记忆）")
print("=" * 60)

from v3.script_agents.agents.script_intake import (
    _resolve_answer, _rule_based_spec, _spec_summary_for_user, create_confirm_spec_node,
)

node_confirm = create_confirm_spec_node()
spec = _rule_based_spec(
    {"columns": [{"name": "部门", "dtype": "object"}, {"name": "金额", "dtype": "float64"}]},
    "按部门拆表")

check("已确认 → 直接放行（不重复中断）",
      node_confirm({"spec_confirmed": True, "script_spec": spec}) == {})

_saved = os.environ.get("SCRIPT_MAX_CONFIRM_ROUNDS")
os.environ["SCRIPT_MAX_CONFIRM_ROUNDS"] = "2"
out = node_confirm({"confirm_rounds": 2, "script_spec": spec})
check("超确认上限 → 按当前理解继续（不无限问）",
      out.get("spec_confirmed") is True, str(out))
if _saved is None:
    os.environ.pop("SCRIPT_MAX_CONFIRM_ROUNDS", None)
else:
    os.environ["SCRIPT_MAX_CONFIRM_ROUNDS"] = _saved

# resume 答复的归一化（前端可能回传多种形态）
check("resume: {'action':'confirm'} → confirm",
      _resolve_answer({"action": "confirm"}) == ("confirm", ""))
check("resume: {'action':'revise','feedback':X} → revise",
      _resolve_answer({"action": "revise", "feedback": "按月份"}) == ("revise", "按月份"))
check("resume: 裸字符串 → 当修正意见",
      _resolve_answer("改成按月份") == ("revise", "改成按月份"))
check("resume: None/空 → confirm（默认放行而不是卡住）",
      _resolve_answer(None) == ("confirm", "") and _resolve_answer("") == ("confirm", ""))
check("★ resume: revise 但没给意见 → 当 confirm（否则空转一轮）",
      _resolve_answer({"action": "revise"}) == ("confirm", ""))

# interrupt 的 summary 字段契约（前端按固定 key 读，改名即破坏契约）
summary = _spec_summary_for_user(spec)
check("interrupt summary 含前端约定的 key",
      set(summary) == {"task_summary", "input_columns", "steps", "output_desc", "deps"},
      str(sorted(summary)))


# ============================================================
print()
print("=" * 60)
print("[9] state 字段契约（★ 字段不在 schema 里会被 LangGraph 静默丢弃）")
print("=" * 60)

fields = set(ScriptState.__annotations__)
# 各节点会写的字段都必须在 schema 里，否则下游永远读不到、表现成"逻辑没生效"
for f in ["script_spec", "spec_confirmed", "confirm_rounds", "revise_feedback",
          "script_plan", "skill_name", "skill_content", "skill_file_path",
          "skill_lessons", "skill_revised", "script_code", "static_passed",
          "static_errors", "static_result", "verify_result", "verify_passed",
          "verify_error", "result_files", "script_review", "review_passed",
          "deliver_result", "degraded", "code_retry", "review_retry",
          "global_iteration", "blocked", "block_reason", "memory_entry",
          "data_profile", "sandbox_id"]:
    check(f"ScriptState 有 {f}", f in fields)

check("★ 没有 script_mode（oneshot/tool 二分已取消）", "script_mode" not in fields)


# ============================================================
print()
print("=" * 60)
print("[10] 教训通道闭环（★ 本子系统唯一的跨任务学习路径）")
print("=" * 60)

from v3.script_agents.agents.script_memory import LESSON_STAGE, _lessons_from_state
import inspect
from v3.script_agents.agents import script_skill_gen as _sg

# ★ 写一个 stage 名、读另一个 = 静默失联：教训写进去了但永远读不出来。
#   这类 bug 没有任何报错，只是"学习功能悄悄不工作"。
src = inspect.getsource(_sg._load_lessons)
check(f"script_skill_gen 读的 stage 名与 script_memory 写的一致（{LESSON_STAGE}）",
      f'"{LESSON_STAGE}"' in src or f"'{LESSON_STAGE}'" in src,
      f"读侧源码里找不到 {LESSON_STAGE}")

lessons = _lessons_from_state({
    "static_result": {"issues": [{"kind": "argparse"}, {"kind": "dangerous"}]},
    "verify_result": {"cases": [
        {"case": "missing_col", "passed": False, "verdict_reason": "抛出了裸 traceback"},
        {"case": "empty", "passed": False, "verdict_reason": "仍以退出码 0 结束"}]},
    "script_review": {"passed": False, "issues": [
        "报错提示应列出实际有哪些列",     # 可迁移
        "本次产出了 12 个文件"]},         # 流水账
})
check("从失败信号提炼出教训", len(lessons) >= 4, str(len(lessons)))
check("★ 流水账被过滤（不挤占注入额度）",
      not any("12 个" in l for l in lessons), str(lessons))
check("静态检查问题转成可迁移教训",
      any("argparse" in l for l in lessons))
check("沙箱失败转成可迁移教训",
      any("traceback" in l or "sys.exit" in l for l in lessons))

# ★ 可迁移性判据（2026-08-03 真机实测收紧）：第一版太松，4 条沉淀里 3 条是流水账。
#   评审意见天然是"针对这一版代码"的（提函数名、提具体文件名、说"当前脚本"），
#   直接收录等于把一次性内容塞进【唯一】的跨任务通道，还挤掉真有用的。
from v3.script_agents.agents.script_memory import (
    _STATIC_LESSON, _VERIFY_LESSON, _is_transferable,
)

print()
print("  ── 可迁移性判据（收进垃圾比漏收更贵）──")
for text, expect, why in [
    ("缺列检查要在 ffill 之前做，否则 KeyError 先炸", True, "通用做法"),
    ("必须 sys.exit(1) 非零退出，不能吞掉异常然后正常退出", True, "通用 API 不该被误滤"),
    ("读表时标识符列必须按字符串读入，否则身份证号会被改末位", True, "通用规则"),
    ("write_region_files 的异常分支被截断了", False, "★ 本次代码的函数名"),
    ("产出应为单个 处理结果.xlsx 而不是多个", False, "★ 本次的具体文件名"),
    ("当前脚本缺少成功完成后的结果反馈", False, "★ 指代本次实现"),
    ("本次拆了 12 个部门", False, "流水账"),
    ("太短", False, "太短没信息量"),
]:
    got = _is_transferable(text)
    check(f"{'收' if expect else '滤'}：{text[:30]}（{why}）", got == expect,
          f"实际 {'收' if got else '滤'}")

# ★ 反向：内置模板教训必须全部通过判据 —— 它们恰恰是最该保留的。
#   第一版判据把 sys.exit(1) 当"函数调用"误滤掉了内置教训，正是这条抓出来的。
_builtin = list(_STATIC_LESSON.values()) + [v for _, v in _VERIFY_LESSON]
_filtered = [v for v in _builtin if not _is_transferable(v)]
check("★ 内置模板教训一条都不被误滤（判据不能反噬自己的知识库）",
      not _filtered, f"误滤 {len(_filtered)} 条: {[v[:40] for v in _filtered]}")


# ============================================================
print()
print("=" * 60)
print("[11] 多形状检查（A1 新增：基座并列四个骨架，LLM 必须选一个）")
print("=" * 60)

from v3.script_agents.agents.script_skill_gen import (  # noqa: E402
    _adds_new_column, _mixed_shapes, _validate,
)

# ★ 负向用例优先（README §十四：光测正常代码能过不算覆盖）。
#   这条检查存在的意义就是拦"LLM 把四个骨架一起抄下来"，
#   所以必须证明它真的拦得住 —— 而不是只证明它不误伤。
_MIX_CASES = [
    # (代码, 期望混用数, 说明)
    ("""
for name, sub in df.groupby("部门"):
    sub.to_excel(name + ".xlsx", index=False)
agg = df.groupby("部门").agg({"金额": "sum"})
agg.to_excel("汇总.xlsx", index=False)
""", 2, "★ 形状①+② 拆文件又出汇总表"),
    # ★ 原表要真的被写出去，这才算"形状③ 加计算列"（见 _adds_new_column 条件 2）。
    #   夹具原先只写出了 kept，那种情况下"利润率"其实没进任何产出 ——
    #   按新判据本就不该算形状③（2026-08-06 收紧后此夹具需补 df.to_excel）。
    ("""
df["利润率"] = df["利润"] / df["金额"]
df.to_excel("full.xlsx", index=False)
kept = df.drop_duplicates(subset=["id"])
kept.to_excel("o.xlsx", index=False)
""", 2, "★ 形状③+④ 加列又去重"),
    ("""
pt = df.pivot_table(index="部门", values="金额", aggfunc="sum")
pt = pt.reset_index()
pt.to_excel("汇总.xlsx", index=False)
""", 0, "只有形状② —— 不该报"),
    ("""
df["部门"] = df["部门"].ffill()
for name, sub in df.groupby("部门"):
    sub.to_excel(name + ".xlsx", index=False)
""", 0, "★ 形状①含原地 ffill —— 不该被当成『加计算列』"),
    ("""
df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
df = df.sort_values("日期")
kept = df.drop_duplicates(subset=["身份证"], keep="last")
kept.to_excel("o.xlsx", index=False)
""", 0, "★ 形状④含原地类型转换 —— 不该被当成『加计算列』"),
]
for _code, _want, _why in _MIX_CASES:
    _got = _mixed_shapes(_code)
    check(f"{'报' if _want else '放'}：{_why}", len(_got) == _want,
          f"实际命中 {_got}")

# ★ _adds_new_column 的两条语义判据（都不满足就不算形状③）：
#   条件 1：赋值目标出现在右侧 = 原地清洗，不是加新列。
#     第一版只有这条，用单条正则 `df["x"] =` 导致基座自己的形状①④ 骨架全被误判混用。
#   条件 2（2026-08-06 真机补）：这一列必须**进最终产出**。
#     形状②的正常实现里常有中间辅助列（算完只为筛选/分组），
#     真机"按品类汇总投诉总次数"就因此被误判成混用②+③、白降级成基座 skill。
_WRITE = '\ndf.to_excel("o.xlsx", index=False)'
for _code, _want, _why in [
    (f'df["利润率"] = df["利润"] / df["金额"]{_WRITE}', True, "凭别的列算出新列"),
    (f'df[NEW_COL] = ratio.round(4){_WRITE}', True, "变量列名也算（骨架就这么写）"),
    (f'df["部门"] = df["部门"].ffill(){_WRITE}', False, "★ 拿这列自己算自己=原地清洗"),
    (f'df["金额"] = pd.to_numeric(df["金额"], errors="coerce"){_WRITE}', False,
     "★ 原地类型转换"),
    # ★★ 条件 2 的正反两面
    ('df["是否近一年"] = df["日期"] >= cutoff\n'
     'sub = df[df["是否近一年"]]\n'
     'agg = sub.groupby("品类").agg({"次数": "sum"}).reset_index()\n'
     'agg.to_excel("o.xlsx", index=False)', False,
     "★★ 中间辅助列没进产出 → 不算形状③（真机误报的那一版）"),
    ('agg = df.groupby("品类").agg({"金额": "sum"}).reset_index()\n'
     'agg["占比"] = agg["金额"] / agg["金额"].sum()\n'
     'agg.to_excel("o.xlsx", index=False)', False,
     "★★ 在【汇总表】上加派生列 → 仍是形状②，不是③"),
    ('result = {}\nresult["ok"] = True' + _WRITE, False,
     "★ 普通 dict 赋值不是加列"),
]:
    check(f"{'新列' if _want else '不算'}：{_why}",
          _adds_new_column(_code) is _want, _code[:60])

# 混用必须真的让 _validate 拒掉（不只是 _mixed_shapes 返回非空）
_mixed_md = """# t
## 描述
x
## 何时使用
x
## 参考案例
```python
import argparse
import sys
def main():
    if not sys.argv:
        sys.exit(1)
    for n, sub in df.groupby("部门"):
        sub.to_excel(n + ".xlsx", index=False)
    df.groupby("部门").agg({"金额": "sum"}).to_excel("汇总.xlsx", index=False)
if __name__ == "__main__":
    main()
```
## 约束条件
x
## 输出要求
x
"""
_errs = _validate(_mixed_md)
check("★ 混用形状的 skill 被 _validate 拒掉（四条硬检查都过也要拒）",
      any("混用" in e for e in _errs), str(_errs))
# 反向：证明这份 md 只栽在混用上，不是因为缺 argparse 之类顺带被拒
check("★ 该用例仅因混用被拒（证明这条检查独立生效，不是别的检查替它挡的）",
      len(_errs) == 1, str(_errs))

# 基座自己必须过（改基座时最容易把它写成混用）
import pathlib as _pl  # noqa: E402

_base_md = (_pl.Path(__file__).resolve().parents[2]
            / "skills" / "script_excel_tool.md").read_text(encoding="utf-8")
check("★ 基座 skill 自己过 _validate（含多形状检查）",
      _validate(_base_md) == [], str(_validate(_base_md)))

# 每个骨架单独看只能命中一种 —— 否则 LLM 照抄一个骨架就自带"混用"
import re as _re2  # noqa: E402

_blocks = _re2.findall(r"```python\n(.*?)```", _base_md, _re2.DOTALL)
check("基座有 4 个代码块（参考案例 + 三个形状骨架）", len(_blocks) == 4,
      f"实际 {len(_blocks)}")
for _i, _b in enumerate(_blocks):
    check(f"基座代码块{_i} 自身不混用（照抄单个骨架不该被拒）",
          _mixed_shapes(_b) == [], str(_mixed_shapes(_b)))

# prompt 必须把"选一个"讲清楚，否则检查只会不停打回
from v3.script_agents.agents.script_skill_gen import _SYSTEM_PROMPT  # noqa: E402

check("★ prompt 要求先判断形状再写（不说这句 LLM 会全抄）",
      "先判断本任务属于哪一种形状" in _SYSTEM_PROMPT)
check("prompt 说明四种形状互斥、其余要删掉",
      "互斥" in _SYSTEM_PROMPT and "删掉" in _SYSTEM_PROMPT)
# ★ 2026-09-28：原"分不清时看产出（多个文件→①）"判据删了 —— 形状已由 intake 定在
#   output_shape 里，skill_gen 照它选；"多个文件"也不再是合法产出。
check("prompt 让 skill_gen 按 intake 给的 output_shape 选形状",
      "output_shape" in _SYSTEM_PROMPT and "split_sheets" in _SYSTEM_PROMPT)
check("★ prompt 写明输出契约：只写一个 xlsx、分组用多个 sheet",
      "只写【一个】.xlsx" in _SYSTEM_PROMPT and "ExcelWriter" in _SYSTEM_PROMPT)
check("★ prompt 不再教『逐组输出多文件』（那是改契约前的形状①）",
      "输出多文件" not in _SYSTEM_PROMPT)
check("prompt 要求保留骨架里的 ★ 坑注释",
      "保留在代码里" in _SYSTEM_PROMPT)
check("prompt 说明脚手架照抄不改（只换 process）",
      "照抄不改" in _SYSTEM_PROMPT and "process()" in _SYSTEM_PROMPT)


print()
print("=" * 60)
print(f"结果: {_passed} PASS / {_failed} FAIL")
print("=" * 60)
if _failed:
    raise SystemExit(1)
