"""analysis 场景特征：确定性分档（T03）。

档名进签名（T10），定下不改；改阈值后全量重建。缺失记 `_`。

列角色复用 `viz_eligibility.column_roles`（时间 / 数值 / 低基数类别）与
`viz_column_guard.is_identifier_column`（标识符），**不另写判据**。
诉求类别是关键词表规则分类，认不出给 `other`，不调 LLM。
分析深度用 richer 资格（`assess_richer` + `quota`，ui_design 与外评审共用的那套），
没有单独的"深度"配置项。
"""
from __future__ import annotations

MISSING = "_"

# 计数档：0 / 1 / 2-3 / 4+
_COUNT_BUCKETS: tuple[tuple[int, str], ...] = ((1, "0"), (2, "1"), (4, "2-3"))
_COUNT_TOP = "4+"

# 诉求类别关键词。按顺序匹配，先命中先得（"趋势对比"归 trend：时间维度更具体）。
# ★ 只收**单独出现就指明分析视角**的词，"分析""统计""看看"这类中立词不收。
INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("trend", ("趋势", "走势", "变化", "增长", "同比", "环比", "月度", "季度", "按月", "按年",
               "随时间", "时间序列")),
    ("composition", ("占比", "构成", "结构", "比例", "份额", "组成")),
    ("relation", ("相关", "关系", "关联", "影响", "驱动", "因素")),
    ("distribution", ("分布", "离散", "异常值", "区间", "集中", "波动")),
    ("comparison", ("对比", "比较", "排名", "排行", "差异", "哪个", "最高", "最低", "top", "TOP")),
)
INTENT_OTHER = "other"


def count_bucket(n: int) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return MISSING
    if n < 0:
        return MISSING
    for upper, label in _COUNT_BUCKETS:
        if n < upper:
            return label
    return _COUNT_TOP


def intent_category(text: str) -> str:
    """用户原话 → 诉求类别。空串记 `_`（没原话 ≠ 其他）。"""
    s = str(text or "").strip()
    if not s:
        return MISSING
    for cat, kws in INTENT_KEYWORDS:
        if any(k in s for k in kws):
            return cat
    return INTENT_OTHER


def column_mix(profile: dict | None) -> dict:
    cols = [c for c in ((profile or {}).get("columns") or [])
            if isinstance(c, dict) and c.get("name")]
    if not cols:
        return {"has_time": MISSING, "cat_bucket": MISSING,
                "num_bucket": MISSING, "id_bucket": MISSING}
    from ...analysis_agents.agents.viz_eligibility import column_roles
    from ...tools.viz_column_guard import is_identifier_column
    ids = {str(c["name"]) for c in cols if is_identifier_column(c)}
    roles = column_roles(profile)
    # 标识符列不算度量（订单编号是 int 也不该进"度量列数"）
    numeric = [n for n in roles["numeric"] if n not in ids]
    return {
        "has_time": "yes" if roles["time"] else "no",
        "cat_bucket": count_bucket(len(roles["low_cat"])),
        "num_bucket": count_bucket(len(numeric)),
        "id_bucket": count_bucket(len(ids)),
    }


def depth_label(profile: dict | None, layout_plan: dict | None = None) -> str:
    """分析深度档：表有没有资格上更丰富的图（none / some / many）。

    布局里已写了 richer_required（complex 路径的 ui_design 写）就用它，
    否则按画像现算 —— 与 review_expert._richer_bar_for_prompt 同一口径。
    """
    lp = layout_plan or {}
    if "richer_eligible" in lp:
        n = len(lp.get("richer_eligible") or [])
    else:
        if not (profile or {}).get("columns"):
            return MISSING
        from ...analysis_agents.agents.viz_eligibility import assess_richer
        n = len(assess_richer(profile)["eligible"])
    return "none" if n == 0 else ("some" if n <= 2 else "many")


def scene_of(state: dict) -> dict:
    profile = state.get("data_profile") or {}
    return {
        **column_mix(profile),
        "intent_cat": intent_category(state.get("user_raw", "")),
        "depth": depth_label(profile, state.get("layout_plan")),
    }
