"""Skill 试用记账 —— 第 5 步（合并回基座）的**数据层**，本身不做任何合并。

为什么单独一层：第 5 步的合并门槛 2 要求"同一变更在 N 个不同 file_fingerprint 上
都通过过才有资格合并回基座"，而 2026-08-30 核实时发现 **这个计数没有任何数据源**：
  · `_registry.json` 的条目只有 path/active/created_at/validated/upgraded_from —— 没有 fingerprint
  · `memory/lessons/` 是空的（两轮真机 unrealizable 都是 0，没触发沉淀）
  · `memory/entries/` 的 lessons_learned 是纯字符串列表、不带 meta
所以"变体在哪份数据上通过过"这件事此前**根本没记**。这跟上一轮"变体活不过重排版
导致计数永远攒不满"是同一问题的下一层：那次是变体留不住，这次是留住了也没人记账。

★ 判据全是算术，不引入任何 LLM。理由（文档第四节）：review_expert 现在的病就是
  "LLM 打分驱动 LLM 重写、全程无可比较的数"，而合并是**写共享基座**，判错代价远大于
  污染一次会话。对照 ANN 的 `improved = cur > best + min_delta`。

★ 为什么不用评审分数：分数是**饱和**的 —— prompt 要求"有任何瑕疵扣到 8 分及以下"
  且门槛是 9，于是改进前后都落在 8 以下，读不出效果。这里只用
  `chart_evidence.compute_chart_metrics` 的确定性读数。

★ 为什么另存 `_trials.json` 而不是塞进 `_registry.json`：
  基线对比需要**基座自己的**试用记录，而 8 个内置基座根本不在 registry 里
  （registry 只记生成物）。硬给内置基座建 registry 条目会混淆"注册表=生成物清单"
  这个语义，也会被 `_next_version_name` 的版本号收割逻辑扫到。
  血缘仍以 registry 的 `upgraded_from` 为准，两边各司其职。
"""
import json
import os
from pathlib import Path

from loguru import logger

from .._paths import get_skills_dir
from ..config import retry_config

TRIALS_FILE = get_skills_dir() / "_trials.json"

# 单个 skill 最多留多少条 trial（防文件无界增长）。
# 超出时**按 fingerprint 去重后保留最近的** —— 见 _prune。
_MAX_TRIALS_PER_SKILL = 40


# ============================================================
# 读数摘要：把 compute_chart_metrics 的产出压成可比较的标量
# ============================================================
# ★ 每个字段必须标明方向，否则"变好"无从判断。
#   "lower" = 越小越好，"higher" = 越大越好。
_METRIC_DIRECTION = {
    "unrealizable_count": "lower",    # 不可实现的图数（逃生口跳过的）
    "duplicate_pairs": "lower",       # 重复视角的列组合数
    "max_column_reuse": "lower",      # 单列最多被几张图用（列复用）
    "ok_charts": "higher",            # 成功渲染的图数
    "coverage_ratio": "higher",       # 列覆盖率
    "distinct_chart_types": "higher", # 图型多样性
    # 证据缺口（解析不出列的图数）。方向 lower 只是形式上的完备 ——
    # 实际不靠方向判：缺口数**不同**时上面 compare_digests 直接拒绝比较，
    # 所以走到逐项比较时两边缺口必然相等、这项恒无差异。
    "parse_failed_count": "lower",
}


def metrics_digest(metrics: dict | None) -> dict:
    """从 compute_chart_metrics 的产出提取可比较的标量。

    ★ 只取标量：原始 metrics 里 column_usage / unused_columns 这类是
      **随数据变化**的集合，跨 fingerprint 没有可比性，混进来会让"变好"失去意义。

    ★★ 覆盖率/多样性/列复用一律取 `ok_*` 口径（只算**成功渲染**的图）——
      2026-08-30 第 5a 步端到端立刻暴露的缺陷：非 ok_* 口径把 unrealizable /
      执行失败的图也算进去，于是变体**修掉一张坏图**后，那张图贡献的列和图型
      随之消失 → 覆盖率下降、图型变少 → 判"读数变差" ——
      **系统性地惩罚修好了问题的变体**，与合并门槛的目的正好相反。
      实测：同一份数据含 1 张不可实现图时覆盖率 0.75 / 图型 2，修掉后 0.5 / 1。
      ⚠ 这个坑只在**端到端拿真实 profile 跑**时才现形：
        单测里手搓的 digest 自洽，怎么测都过（第一版 16 条断言全绿）。
    """
    m = metrics or {}
    usage = m.get("ok_column_usage") or {}
    coverage = m.get("ok_column_coverage") or {}
    return {
        "unrealizable_count": len(m.get("unrealizable") or []),
        "duplicate_pairs": len(m.get("ok_duplicate_pairs") or []),
        "max_column_reuse": max(usage.values()) if usage else 0,
        "ok_charts": int(m.get("ok") or 0),
        "coverage_ratio": float(coverage.get("ratio") or 0.0),
        "distinct_chart_types": int(m.get("ok_distinct_chart_types") or 0),
        # ★★ 证据缺口计数（2026-08-31 真机 eff14e19 量化出来的）：
        #   有些图的 `# 选定列:` 契约行写得不完整（实测 `# 选定方案: 散点图`
        #   —— 只有图型没有列名），于是那张图的列**解析不出来**。
        #   后果：coverage_ratio 从 0.733 掉到 0.6（差 13 个百分点），
        #   而覆盖率正是合并门槛的判据之一 ——
        #   **"我们没解析出来"会被读成"覆盖率真的低"**。
        #   更糟的是两轮之间缺口大小不同就会造出虚假的"变好/变差"：
        #   基座那轮缺 1 张、变体那轮缺 0 张，覆盖率自然"变好"，
        #   但那只是解析成功率的差别，不是图变好了。
        #   ⇒ 记下缺口数，compare_digests 在缺口不同时拒绝比较（见那里）。
        #   系统本来就知道自己没解析出来（compute_chart_metrics 的 parse_failed），
        #   此前只用于告知评审"别扣分"，合并判定完全没看它。
        "parse_failed_count": len(m.get("parse_failed") or []),
    }


def compare_digests(base: dict, variant: dict) -> tuple[bool, bool, list[str]]:
    """比较两个 digest。

    Returns:
        (not_worse, strictly_better, details)
        · not_worse：**每一项**都没变差
        · strictly_better：至少一项变好
      ★ 两者分开返回：合并门槛要求"不变差**且**至少一项变好" ——
        只判 not_worse 会让"完全没变化"也算通过，那样基座会被无意义地改写。

    ★★ 两轮的证据缺口数不同时**拒绝比较**（返回 not_worse=False 但
      strictly_better=False，即"不合格也不算改善"）：
      解析失败的图会拉低 coverage_ratio / max_column_reuse，
      缺口大小不同就会造出虚假的"变好/变差"（实测差 13 个百分点）。
      拿这种差值决定要不要改写**共享基座**是不可接受的。
      同"证据不足 ≠ 有问题"铁律的反面：证据不足也 ≠ 有改善。
    """
    b_gap = int(base.get("parse_failed_count") or 0)
    v_gap = int(variant.get("parse_failed_count") or 0)
    if b_gap != v_gap:
        return False, False, [
            f"证据缺口不同（基座 {b_gap} 张 / 变体 {v_gap} 张解析失败），"
            f"读数不可比，本轮不作为合并证据"]

    not_worse, better, details = True, False, []
    for key, direction in _METRIC_DIRECTION.items():
        b, v = base.get(key, 0), variant.get(key, 0)
        if b == v:
            continue
        improved = (v < b) if direction == "lower" else (v > b)
        details.append(f"{key}: {b}→{v}{'✓' if improved else '✗'}")
        if improved:
            better = True
        else:
            not_worse = False
    return not_worse, better, details


# ============================================================
# 落盘
# ============================================================

def _load_trials() -> dict:
    """读 _trials.json，容错返回空结构。"""
    if not TRIALS_FILE.exists():
        return {"version": 1, "trials": {}}
    try:
        with open(TRIALS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "trials" not in data:
            return {"version": 1, "trials": {}}
        return data
    except (json.JSONDecodeError, IOError):
        # 坏文件不能让主流程挂 —— 记账是**旁路**，丢账比中断分析便宜。
        logger.warning(f"skill_trials: {TRIALS_FILE} 读取失败，按空账处理")
        return {"version": 1, "trials": {}}


def _save_trials(data: dict) -> None:
    os.makedirs(TRIALS_FILE.parent, exist_ok=True)
    with open(TRIALS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _prune(records: list[dict]) -> list[dict]:
    """超出上限时，**按 fingerprint 保留每份数据最近的一条**再截断。

    ★ 不能简单地"保留最后 N 条"：同一份数据反复跑会把别的 fingerprint 挤出去，
      而门槛 2 数的正是**不同 fingerprint 的个数** —— 那样越跑越不够格，
      记账反而在破坏它要支撑的判据。
    """
    if len(records) <= _MAX_TRIALS_PER_SKILL:
        return records
    latest_by_fp: dict[str, dict] = {}
    for rec in records:                       # 顺序即时间序，后者覆盖前者
        latest_by_fp[rec.get("fingerprint", "")] = rec
    kept = list(latest_by_fp.values())
    if len(kept) > _MAX_TRIALS_PER_SKILL:
        kept = kept[-_MAX_TRIALS_PER_SKILL:]
    return kept


def record_trial(skill_name: str, *, fingerprint: str, thread_id: str,
                 metrics: dict | None, passed: bool,
                 user_intent: str = "", created_at: str = "") -> bool:
    """记一条试用：某 skill 在某份数据上跑完的确定性读数 + 是否通过终审。

    基座和变体**都记** —— 变体要不要合并，是拿它和**同一 fingerprint 上的基座**
    比出来的，没有基线就无从比较。

    Returns: 是否成功落盘（失败只告警，不抛 —— 记账是旁路）。
    """
    if not skill_name or not fingerprint:
        # 没有 fingerprint 的记录进不了门槛 2 的计数，记了反而制造"有账"的假象。
        logger.debug(f"skill_trials: 跳过记账（skill={skill_name!r} fp={fingerprint!r}）")
        return False
    if not thread_id:
        # ★★ 拒绝无 thread_id 的记账（2026-08-30 接线当天就踩到）：
        #   verify_sub_agents 的其它层会**直接驱动 review_expert_node** 来测评审逻辑，
        #   于是新接的记账把测试数据写进了生产账本 v3/skills/_trials.json
        #   （实测 4 条 thread_id='' 的脏记录）—— 而这个账本决定要不要改写**共享基座**。
        #   真实链路的 thread_id 一定非空（main.py 每个请求都带），
        #   所以"空 thread_id"是"非真实运行"的可靠信号。
        #   ⚠ 为什么防线放在这里而不是在 verify 里逐处打桩：
        #     打桩要求每个新增的 verify 层都记得打，漏一个就再次污染；
        #     放在写入口是一处防全部。同类教训见 skill_loader 的 active 字段
        #     （判据分散到调用方 = 迟早漂移）。
        logger.debug(f"skill_trials: 跳过记账（无 thread_id，非真实运行）skill={skill_name}")
        return False
    try:
        from datetime import datetime
        data = _load_trials()
        records = data["trials"].setdefault(skill_name, [])
        records.append({
            "fingerprint": fingerprint,
            "thread_id": thread_id,
            "passed": bool(passed),
            "digest": metrics_digest(metrics),
            "user_intent": str(user_intent or "")[:200],
            "created_at": created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        data["trials"][skill_name] = _prune(records)
        _save_trials(data)
        logger.info(f"skill_trials: 记账 {skill_name} @ {fingerprint[:12]} "
                    f"passed={passed}")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"skill_trials: 记账失败（不影响主流程）: {e}")
        return False


def get_trials(skill_name: str) -> list[dict]:
    """取某 skill 的全部 trial（按落盘顺序）。"""
    return list(_load_trials()["trials"].get(skill_name, []))


def trials_of_thread(thread_id: str) -> list[str]:
    """本轮（某 thread_id）真的记上账的 skill 名，去重后按名字排序。

    给"这轮让技能积累了经验"这条播报用（graph 的 skill_evolve_node）。

    ★ 为什么从**账本**读回而不是让 review_expert 直接播报它打算记什么：
      写入口有防线（空 thread_id / 无 fingerprint 一律拒收，见 record_trial），
      被拒的情况下播报"已记录"就是撒谎 —— 那正是本项目反复栽的
      "用一个标志顶替真实结论"。读真实产物是唯一可靠的判据。
    """
    if not thread_id:
        return []
    out: set[str] = set()
    for skill, records in _load_trials()["trials"].items():
        for rec in records:
            if rec.get("thread_id") == thread_id:
                out.add(skill)
                break
    return sorted(out)


# ============================================================
# 合并资格 —— 纯函数，判据全是算术
# ============================================================

def _root_of(skill_name: str) -> str:
    """viz_trend_v2 → viz_trend。与 skill_gen._next_version_name 的剥离规则一致。"""
    import re
    m = re.match(r"^(.*?)_v(\d+)$", skill_name or "")
    return m.group(1) if m else (skill_name or "")


def merge_eligibility(variant: str, *, min_fingerprints: int | None = None) -> dict:
    """判断某变体是否够格合并回基座。**只读账，不写任何东西。**

    判据（全部满足）：
      1) 在 ≥ N 个**不同 fingerprint** 上：变体 passed 且读数**不比基座差**、
         且至少一项**更好**
      2) 没有任何 fingerprint 上出现"变体比基座差"（一次变差就否决 ——
         基座是共享的，宁可不合并）

    Returns:
        {"eligible": bool, "reason": str, "variant": str, "base": str,
         "min_fingerprints": int, "qualified": [fp...], "regressed": [fp...],
         "details": {fp: [读数变化...]}}

    ★ 拿不到基线（同一 fingerprint 上基座没跑过）时**不算合格也不算变差** ——
      它只是没有可比较的数。把"无基线"当通过等于回到"无度量闭环"。
    """
    n = min_fingerprints if min_fingerprints is not None \
        else retry_config.merge_min_fingerprints
    base = _root_of(variant)
    out = {"eligible": False, "reason": "", "variant": variant, "base": base,
           "min_fingerprints": n, "qualified": [], "regressed": [],
           "no_baseline": [], "details": {}}

    if base == variant:
        out["reason"] = f"{variant} 不是变体（剥不出 _vN 后缀），无基座可合并"
        return out

    v_trials = get_trials(variant)
    if not v_trials:
        out["reason"] = f"{variant} 没有任何试用记录"
        return out

    # 同一 fingerprint 上基座的**最近一条**作基线
    base_by_fp: dict[str, dict] = {}
    for rec in get_trials(base):
        base_by_fp[rec.get("fingerprint", "")] = rec

    for rec in v_trials:
        fp = rec.get("fingerprint", "")
        if not rec.get("passed"):
            continue                       # 没通过终审的轮次不参与
        b = base_by_fp.get(fp)
        if b is None:
            if fp not in out["no_baseline"]:
                out["no_baseline"].append(fp)
            continue
        not_worse, better, details = compare_digests(b.get("digest") or {},
                                                     rec.get("digest") or {})
        out["details"][fp] = details
        if not not_worse:
            if fp not in out["regressed"]:
                out["regressed"].append(fp)
        elif better and fp not in out["qualified"]:
            out["qualified"].append(fp)

    if out["regressed"]:
        out["reason"] = (f"在 {len(out['regressed'])} 份数据上读数变差 "
                         f"({', '.join(fp[:8] for fp in out['regressed'])})，不合并")
        return out

    if len(out["qualified"]) >= n:
        out["eligible"] = True
        out["reason"] = (f"在 {len(out['qualified'])} 个不同 fingerprint 上"
                         f"读数不变差且有改善（门槛 {n}）")
    else:
        extra = ""
        if out["no_baseline"]:
            extra = f"；另有 {len(out['no_baseline'])} 份数据缺基座基线（无从比较）"
        out["reason"] = (f"合格 fingerprint 数 {len(out['qualified'])} < 门槛 {n}"
                         f"{extra}")
    return out


def eligible_variants(min_fingerprints: int | None = None) -> list[dict]:
    """扫全部账，列出够格合并的变体。供后续 5b（合并执行）与人工巡检使用。"""
    results = []
    for name in _load_trials()["trials"]:
        if _root_of(name) == name:
            continue                       # 基座本身不参与
        verdict = merge_eligibility(name, min_fingerprints=min_fingerprints)
        if verdict["eligible"]:
            results.append(verdict)
    return results
