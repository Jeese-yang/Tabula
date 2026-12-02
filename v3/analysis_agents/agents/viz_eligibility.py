"""更丰富图型的资格 —— ui_design 与外评审共用的唯一纯函数。

口径（9.23 文档第三节，2026-09-25 按感官规则收口）：

  单一 / 复合只看画法，不看业务语义。柱+折线（含帕累托的降序柱+累计线）
  是同一种 overlay，不单开「帕累托够不够格」。雷达、瀑布是加深单一。

  够不够格只看画像：dtype、基数、数值列个数。不调 LLM 解释
  「两列像不像规模或水平」——顾问置信度低会和「表根本不够格」混成
  同一种空 eligible，外评审分不清「没问过」和「问过了、不够」。
  量级差只写在 skill 正文里（差一个数量级才挂副轴），不挡资格。

  eligible 里的图型必须已经在清单里、且 is_richer。没有 md 的图型
  放进来，ui 选中后会绕去现场生成 skill。
"""
from __future__ import annotations

from v3.infra.i18n import t

from typing import Any

from ...agents.viz_bases import base_by_chart_type, richer_chart_types


# 低基数分类：2 个才对比得起来，超过 12 个类目雷达/子弹/瀑布都不可读。
_CARD_MIN = 2
_CARD_MAX = 12

# 瀑布的构成项：太少不成「加减」，太多一屏画不下。仍是低基数的子区间。
_WATERFALL_CARD_MAX = 12

_TIME_NAME_SUFFIXES = ("时间", "日期", "date", "time")


def _columns(profile: dict | None) -> list[dict]:
    cols = (profile or {}).get("columns") or []
    return [c for c in cols if isinstance(c, dict) and c.get("name")]


def _is_numeric(col: dict) -> bool:
    dtype = str(col.get("dtype") or "").lower()
    return "int" in dtype or "float" in dtype


def _is_low_card(col: dict, *, hi: int = _CARD_MAX) -> bool:
    if _is_numeric(col):
        return False
    n = col.get("unique_count")
    try:
        n = int(n)
    except (TypeError, ValueError):
        return False
    return _CARD_MIN <= n <= hi


def _looks_like_time_name(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(low.endswith(s) for s in _TIME_NAME_SUFFIXES)


def column_roles(profile: dict | None) -> dict[str, list[str]]:
    """从画像拆出资格要用的三类列。纯函数，不读 yaml。

    time    dtype 含 datetime，或列名以 时间/日期/date/time 结尾且不是数值。
            数值列即使叫「交易时间」也不算——那是毫秒时间戳或编号，横轴语义不稳定。
    numeric dtype 含 int / float。
    low_cat 非数值、unique_count 在 2–12。
    """
    time_cols: list[str] = []
    numeric: list[str] = []
    low_cat: list[str] = []
    for col in _columns(profile):
        name = str(col["name"])
        dtype = str(col.get("dtype") or "").lower()
        if "datetime" in dtype or (_looks_like_time_name(name) and not _is_numeric(col)):
            time_cols.append(name)
            continue
        if _is_numeric(col):
            numeric.append(name)
            continue
        if _is_low_card(col):
            low_cat.append(name)
    return {"time": time_cols, "numeric": numeric, "low_cat": low_cat}


def _rule_bar_line(roles: dict[str, list[str]]) -> str:
    """空串 = 够格。柱线要一条横轴（时间或低基数分类）和至少两个数值列。"""
    if not roles["time"] and not roles["low_cat"]:
        return t('analysis.viz_eligibility.no_time_column_or_low_cardinality_category')
    if len(roles["numeric"]) < 2:
        return t('analysis.viz_eligibility.fewer_than_numeric_columns_bars_and_lines')
    return ""


def _rule_bar_dot(roles: dict[str, list[str]]) -> str:
    """柱点对照要分类轴。时间轴上的两个量走柱线，不走这里。"""
    if not roles["low_cat"]:
        return t('analysis.viz_eligibility.no_low_cardinality_category_for_bar_and')
    if len(roles["numeric"]) < 2:
        return t('analysis.viz_eligibility.fewer_than_numeric_columns_cannot_assign_separate')
    return ""


def _rule_bullet(roles: dict[str, list[str]]) -> str:
    if not roles["low_cat"]:
        return t('analysis.viz_eligibility.no_low_cardinality_category_for_bullet_chart')
    if len(roles["numeric"]) < 2:
        return t('analysis.viz_eligibility.fewer_than_numeric_columns_cannot_separate_actual')
    return ""


def _rule_radar(roles: dict[str, list[str]]) -> str:
    # 画像不判断量纲可不可比。skill 正文负责画前归一化；
    # 在资格层卡「可比」没有确定性判据，会退回 LLM 顾问。
    if len(roles["numeric"]) < 3:
        return t('analysis.viz_eligibility.fewer_than_numeric_columns_a_radar_polygon')
    return ""


def _rule_waterfall(profile: dict | None, roles: dict[str, list[str]]) -> str:
    parts = [
        str(c["name"]) for c in _columns(profile)
        if _is_low_card(c, hi=_WATERFALL_CARD_MAX)
    ]
    if not parts:
        return t('analysis.viz_eligibility.no_category_with_distinct_values_for_waterfall')
    if not roles["numeric"]:
        return t('analysis.viz_eligibility.no_numeric_columns_for_waterfall_increases_and')
    return ""


# chart_type → (role 名, 判定)。新增 richer 图型必须在这里登记一条，
# 否则 assess 会跳过并记一条 skipped（「未登记资格规则」），不会默默放进 eligible。
_RULES = {
    "bar_line_combo": ("combo", _rule_bar_line),
    "bar_dot": ("bar_dot", _rule_bar_dot),
    "bullet_chart": ("bullet", _rule_bullet),
    "radar_chart": ("radar", _rule_radar),
    "waterfall": ("waterfall", None),  # 需要 profile，下面单独走
}


def assess_richer(profile: dict | None) -> dict[str, Any]:
    """这份表允许多丰富的图。

    返回：
      eligible  够格且清单里真有基座的 chart_type（保序）
      skipped   [{type, reason}]，含「不够格」和「够格但没有基座」
      roles     column_roles 的结果，测试和日志用

    ★ 调用方不要自己再滤一遍 is_richer。这里已经只收 richer_chart_types()。
    """
    roles = column_roles(profile)
    registered = richer_chart_types()
    eligible: list[str] = []
    skipped: list[dict[str, str]] = []

    for chart_type, _skill in registered.items():
        spec = _RULES.get(chart_type)
        if spec is None:
            skipped.append({
                "type": chart_type,
                "reason": t('analysis.viz_eligibility.listed_as_richer_but_no_eligibility_rule'),
            })
            continue
        if chart_type == "waterfall":
            reason = _rule_waterfall(profile, roles)
        else:
            reason = spec[1](roles)
        if reason:
            skipped.append({"type": chart_type, "reason": reason})
        else:
            eligible.append(chart_type)

    return {"eligible": eligible, "skipped": skipped, "roles": roles}


def quota(n_eligible: int, *, richer_min: int, richer_max: int) -> tuple[int, int]:
    """(required, cap)。required = min(RICHER_MIN, 资格数)，不许为凑数降低门槛。

    cap 至少等于 required：RICHER_MAX 配得比 MIN 小，下限不能被静默丢掉。
    资格为空 → (0, 0)，全普通单一合法。
    """
    n = max(0, int(n_eligible))
    lo = max(0, int(richer_min))
    hi = max(0, int(richer_max))
    required = min(lo, n)
    cap = min(max(hi, required), n)
    return required, cap


def count_richer_used(charts: list[dict] | None, eligible: list[str]) -> list[str]:
    """布局里实际选中、且在 eligible 内的 chart_type。保序去重。

    不在 eligible 里的 richer 图型不算 used——那是规划层自己的错，
    不能拿来抵配额。
    """
    allow = set(eligible or [])
    used: list[str] = []
    for chart in charts or []:
        if not isinstance(chart, dict):
            continue
        ct = str(chart.get("chart_type") or "").strip()
        if ct in allow and ct not in used:
            used.append(ct)
    return used


def depth_complaint(text: str) -> bool:
    """这句话是不是在抱怨「观感深度不够」。外评审禁令只改写这一类理由。

    列复用、图文不一致、缺了用户点名的趋势，都不是这一类——那些该打回。
    """
    s = text or ""
    if not s.strip():
        return False
    needles = (
        t('analysis.text.all_simple'), t('analysis.text.all_single'), t('analysis.text.too_uniform'), t('analysis.text.uniform_chart_types'), t('analysis.text.uniform_charts'),
        t('analysis.text.insufficient_depth'), t('analysis.text.insufficient_analysis_depth'), t('analysis.text.visual_depth'), t('analysis.text.not_rich_enough'), t('analysis.text.richer'),
        t('analysis.text.no_combo'), t('analysis.text.missing_combo'), t('analysis.text.all_bars'), t('analysis.text.all_same'), t('analysis.text.no_overlay'),
    )
    return any(n in s for n in needles)


def apply_depth_ban(
    *,
    target: str,
    reason: str,
    suggestion: str,
    issues: list[str] | None,
    richer_required: int,
    n_used: int,
) -> tuple[str, str]:
    """第六节禁令。返回改写后的 (target, reason)。

    required 为 0，或 used 已经达到 required：不得再以观感深度打回 ui_design。
    理由对不上深度口径就原样放行（列错、图文不一致仍可打回）。
    used 还没达到 required：允许打回，这里不动。
    """
    if target != "ui_design":
        return target, reason
    if richer_required > 0 and n_used < richer_required:
        return target, reason
    blob = "\n".join([reason or "", suggestion or "", *(issues or [])])
    if not depth_complaint(blob):
        return target, reason
    return "accept", t('analysis.viz_eligibility.eligibility_requirements_are_satisfied_no_eligible_types')


def skill_for(chart_type: str) -> str:
    """eligible 里的图型 → 根名。没有则空串（调用方不得当成可规划）。"""
    base = base_by_chart_type(chart_type)
    return base.name if base is not None else ""
