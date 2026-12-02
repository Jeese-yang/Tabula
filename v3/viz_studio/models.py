"""插入端纯函数：起名、归类决策、interrupt 答复归一。无 LLM、不写盘。

图节点只编排；双把关的对错必须能在这里穷举（须知 §四 / §八 反例）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..agents.viz_bases import (
    SIMPLE_WHEN,
    VizBase,
    is_valid_root_name,
    lineage_pointing_at,
    load_viz_bases,
    sanitize_display_title,
)


# 常见口语 / 简写 → 清单里的 chart_type。未知的原样保留（新图型要能 insert）。
_TYPE_ALIASES: dict[str, str] = {
    "pie": "pie_chart", "piechart": "pie_chart", "donut": "pie_chart",
    "doughnut": "pie_chart", "占比": "pie_chart",
    "bar": "bar_chart", "barchart": "bar_chart", "horizontal_bar": "bar_chart",
    "column": "bar_chart",
    "line": "line_chart", "linechart": "line_chart", "trend": "line_chart",
    "scatter": "scatter", "heatmap": "heatmap",
    "bubble": "bubble_chart", "bubblechart": "bubble_chart",
    "气泡": "bubble_chart", "气泡图": "bubble_chart",
    "groupedbar": "grouped_bar", "grouped_bar": "grouped_bar",
    "stackedbar": "stacked_bar", "stacked_bar": "stacked_bar",
    "box": "boxplot", "box_plot": "boxplot", "boxplot": "boxplot",
    "violin": "violin",
    "tree": "treemap", "treemap": "treemap", "sunburst": "sunburst",
    "sankey": "sankey", "funnel": "funnel",
    "radar": "radar_chart", "radarchart": "radar_chart", "radar_chart": "radar_chart",
    # 柱+折线只有一种复合图。帕累托（降序柱+累计占比线）感官上同属此类，
    # 不单开 pareto_chart，否则和 bar_line_combo 会再长出两份几乎一样的 skill。
    "pareto": "bar_line_combo", "paretochart": "bar_line_combo",
    "pareto_chart": "bar_line_combo",
    "waterfall": "waterfall", "waterfallchart": "waterfall",
    "bullet": "bullet_chart", "bulletchart": "bullet_chart",
    "bullet_chart": "bullet_chart",
    "combo": "bar_line_combo", "bar_line_combo": "bar_line_combo",
    "bar_dot": "bar_dot", "bardot": "bar_dot",
    "custom_chart": "custom_chart",
    "kpi": "kpi_cards", "kpi_cards": "kpi_cards",
}

# 不是用户基座，insert/overwrite 不得占用。
# ★ 与 v3.agents.viz_bases._RESERVED_CHART_TYPES 必须同口径：
#   那边是接收端（改磁盘），这里是插入端（出命令）。两边分歧会让
#   插入端放过、接收端再拒，用户看到的是「过闸了但没生效」。
#   waterfall 已于 2026-09-24 解禁为用户基座（viz_waterfall），两边一起去掉。
_RESERVED = frozenset({"custom_chart", "kpi_cards"})

_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_VERSION_RE = re.compile(r"^viz_.+_v\d+$")


@dataclass
class ClassifyResult:
    """LLM（或测试桩）的归类结果。决策层只认这些字段。"""
    chart_types: list[str] = field(default_factory=list)
    match_slot: str = ""          # 语义同类的已有根名；没有则空
    match_kind: str = "none"      # none | similar | same
    proposed_name: str = ""
    simple_when: str = "never"
    simple_title: str = ""
    simple_position: str = "full_width"
    when_to_use: str = ""
    content_ok: bool = True
    content_reject_reason: str = ""
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "ClassifyResult":
        d = dict(raw or {})
        types = d.get("chart_types") or []
        if isinstance(types, str):
            types = [types]
        when = str(d.get("simple_when") or "never").strip() or "never"
        if when not in SIMPLE_WHEN:
            when = "never"
        kind = str(d.get("match_kind") or "none").strip().lower()
        if kind not in ("none", "similar", "same"):
            kind = "none"
        return cls(
            chart_types=[str(t).strip() for t in types if str(t).strip()],
            match_slot=str(d.get("match_slot") or "").strip(),
            match_kind=kind,
            proposed_name=str(d.get("proposed_name") or "").strip(),
            simple_when=when,
            simple_title=str(d.get("simple_title") or "").strip(),
            simple_position=str(d.get("simple_position") or "full_width").strip()
            or "full_width",
            when_to_use=str(d.get("when_to_use") or "").strip(),
            content_ok=bool(d.get("content_ok", True)),
            content_reject_reason=str(d.get("content_reject_reason") or "").strip(),
            reason=str(d.get("reason") or "").strip(),
        )


@dataclass
class InsertDecision:
    """decide_action 的输出。action=confirm 时还不能发命令。"""
    action: str                   # insert | overwrite | reject | confirm
    name: str = ""
    chart_types: list[str] = field(default_factory=list)
    simple_when: str = "never"
    simple_title: str = ""
    simple_position: str = "full_width"
    when_to_use: str = ""
    reason: str = ""
    compare_slot: str = ""        # confirm 时：拿来对比的已有根名

    def to_command(self, draft_md: str) -> dict[str, Any]:
        body = draft_md if self.action in ("insert", "overwrite") else ""
        return {
            "action": self.action,
            "name": self.name,
            "chart_types": list(self.chart_types),
            "simple": {
                "when": self.simple_when,
                "title": self.simple_title,
                "position": self.simple_position,
            },
            "when_to_use": self.when_to_use,
            "file": body,
            "reason": self.reason,
        }

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "InsertDecision":
        d = dict(raw or {})
        types = d.get("chart_types") or []
        if isinstance(types, str):
            types = [types]
        return cls(
            action=str(d.get("action") or "reject"),
            name=str(d.get("name") or ""),
            chart_types=[str(t) for t in types],
            simple_when=str(d.get("simple_when") or "never"),
            simple_title=str(d.get("simple_title") or ""),
            simple_position=str(d.get("simple_position") or "full_width"),
            when_to_use=str(d.get("when_to_use") or ""),
            reason=str(d.get("reason") or ""),
            compare_slot=str(d.get("compare_slot") or ""),
        )


def normalize_chart_type(raw: str) -> str:
    s = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    s = _SLUG_RE.sub("", s)
    return _TYPE_ALIASES.get(s, s)


def normalize_skill_name(raw: str) -> str:
    """能改写的改写：`饼图.md` 改不成 ASCII 则返回空（交给 LLM proposed_name）。

    `_vN` 直接非法。接收端不会再改一次。
    """
    stem = Path(str(raw or "").strip()).stem.strip()
    if not stem:
        return ""
    if _VERSION_RE.match(stem.lower()):
        return ""
    lowered = stem.replace("-", "_").replace(" ", "_")
    ascii_only = _SLUG_RE.sub("", lowered.lower())
    if not ascii_only:
        return ""
    if not ascii_only.startswith("viz_"):
        ascii_only = "viz_" + ascii_only.lstrip("_")
    if is_valid_root_name(ascii_only):
        return ascii_only
    return ""


def name_from_chart_type(chart_type: str, taken: set[str]) -> str:
    ct = normalize_chart_type(chart_type)
    base = ct[:-6] if ct.endswith("_chart") else ct
    base = _SLUG_RE.sub("", base) or "chart"
    cand = f"viz_{base}"
    if is_valid_root_name(cand) and cand not in taken:
        return cand
    n = 2
    while n < 50:
        alt = f"viz_{base}_{n}"
        if is_valid_root_name(alt) and alt not in taken:
            return alt
        n += 1
    return ""


def _reject(reason: str, name: str = "") -> InsertDecision:
    return InsertDecision(action="reject", name=name, reason=reason)


def decide_action(
    *,
    source_name: str,
    content_errors: list[str],
    classify: ClassifyResult | dict | None,
    bases: list[VizBase] | None = None,
    user_choice: str = "",
    chart_hint: str = "",
) -> InsertDecision:
    """内容闸 → 双把关 → insert / overwrite / confirm / reject。

    覆盖身份 = 已有根名。来稿叫 `viz_trend` 却是饼图 → 不得覆盖趋势槽；
    `pie_chart` 已被 `viz_distribution` 占用 → 对比的是占比槽。
    """
    if content_errors:
        return _reject(_t('vizstudio.models.content_rejected') + "；".join(content_errors[:4]),
                       normalize_skill_name(source_name))

    clf = classify if isinstance(classify, ClassifyResult) else ClassifyResult.from_dict(classify)
    if not clf.content_ok:
        return _reject(clf.content_reject_reason or _t('vizstudio.models.template_failed_semantic_validation'),
                       normalize_skill_name(source_name) or clf.proposed_name)

    types = [normalize_chart_type(t) for t in clf.chart_types if str(t).strip()]
    types = [t for t in types if t]
    # 去重保序
    seen: set[str] = set()
    chart_types: list[str] = []
    for t in types:
        if t not in seen:
            seen.add(t)
            chart_types.append(t)
    if not chart_types:
        return _reject(_t('vizstudio.models.classification_supplied_no_chart_types_write_rejected'))

    # 用户原话抽出的图型优先于归类。归类只读正文，正文里
    # 「气泡是散点的扩展」会让它把主图型报成 scatter / heatmap。
    # chart_hint 是生成端从原话确定性抽出的，有值就把它提到第一位，
    # 后面的「只认主图型」自然按用户要的那个图型走。
    # 手动上传 md 没有原话，hint 为空，行为与从前一致。
    hint = normalize_chart_type(chart_hint)
    if hint and hint not in _RESERVED:
        chart_types = [hint] + [t for t in chart_types if t != hint]

    reserved = [t for t in chart_types if t in _RESERVED]
    if reserved:
        return _reject(_t('vizstudio.models.is_a_task_level_kpi_chart_type_and_cannot_be_a_user_base', p0=reserved))

    catalog = list(bases if bases is not None else load_viz_bases())
    by_name = {b.name: b for b in catalog}
    taken = set(by_name)
    owners: dict[str, str] = {}
    for b in catalog:
        for ct in b.chart_types:
            owners.setdefault(ct, b.name)

    proposed = (
        normalize_skill_name(clf.proposed_name)
        or normalize_skill_name(source_name)
    )

    # 字面占用：这些 type 已经有槽。
    # ★ 只认**主图型**（归类给出的第一个）。气泡稿常被顺带报成
    #   [bubble_chart, scatter]：scatter 有槽、bubble_chart 没有。
    #   若把顺带的那个也算占用，无槽的新图会被拖去覆盖 viz_correlation
    #   （2026-09-26 真机：用户要气泡图，对比卡给出热力图）。
    #   主图型自己有槽时才是真同类，后面的类型是归类噪声。
    occupied = []
    primary = chart_types[0]
    if primary in owners:
        occupied.append(owners[primary])

    # 语义槽：LLM 说像谁。两种情况都不算同类：
    #   1. 类型与该槽无交集（文件名骗不过）
    #   2. 主图型没有槽。归类把气泡说成「像 viz_correlation」只是因为
    #      它顺手加了 scatter/heatmap；主图型 bubble_chart 清单里没有，
    #      这是新图，不是热力图的新版。
    semantic = clf.match_slot if clf.match_slot in by_name else ""
    if semantic:
        slot = by_name[semantic]
        if primary not in owners or primary not in slot.chart_types:
            semantic = ""

    candidate = ""
    if semantic:
        candidate = semantic
    elif len(occupied) == 1:
        candidate = occupied[0]
    elif len(occupied) > 1:
        return _reject(
            _t('vizstudio.models.chart_types_occupy_multiple_slots_cannot_determine_which_to_overwrite', p0=chart_types, p1=occupied),
        )
    elif proposed in by_name:
        slot = by_name[proposed]
        if primary in slot.chart_types:
            candidate = proposed
        else:
            # 反例：来稿名 viz_trend，类型却是饼。禁止覆盖趋势；若饼已被占用走 occupied。
            # 气泡稿被起名 viz_correlation 也走这里：主图型没有槽，改名 insert。
            proposed = name_from_chart_type(chart_types[0], taken)

    simple_when = clf.simple_when if clf.simple_when in SIMPLE_WHEN else "never"
    extra = {
        "chart_types": chart_types,
        "simple_when": simple_when,
        "simple_title": clf.simple_title,
        "simple_position": clf.simple_position or "full_width",
        "when_to_use": clf.when_to_use,
    }

    if candidate:
        slot = by_name[candidate]
        # 覆盖用槽上已登记的 types，来稿只换正文，避免饼稿把 heatmap 槽改掉
        out_types = list(slot.chart_types)
        reason = clf.reason or _t('vizstudio.models.same_chart_type_as_existing_base', p0=candidate)
        if user_choice == "original":
            return _reject(_t('vizstudio.models.user_kept_the_original_yaml_unchanged'), candidate)
        if user_choice == "new":
            return InsertDecision(
                action="overwrite", name=candidate, reason=reason or _t('vizstudio.models.user_chose_the_new_version'),
                **{**extra, "chart_types": out_types,
                   "simple_when": slot.simple_when,
                   "simple_title": slot.simple_title,
                   "simple_position": slot.simple_position,
                   "when_to_use": slot.when_to_use or clf.when_to_use},
            )
        return InsertDecision(
            action="confirm", name=candidate, compare_slot=candidate,
            reason=reason, **{**extra, "chart_types": out_types},
        )

    # 无同类 → insert。名字必须合法且不撞槽。
    name = proposed
    if not is_valid_root_name(name) or name in taken:
        name = name_from_chart_type(chart_types[0], taken)
    if not is_valid_root_name(name):
        return _reject(_t('vizstudio.models.cannot_obtain_a_valid_viz_root_name_the_receiver_does_not_assign_names'))
    if name in taken:
        return _reject(_t('vizstudio.models.already_exists_with_a_different_chart_type_overwrite_rejected', p0=name))
    insert_types = [t for t in chart_types if t not in owners] or [primary]

    return InsertDecision(
        action="insert",
        name=name,
        reason=clf.reason or _t('vizstudio.models.new_chart_type_inserting_as', p0=name),
        **{**extra, "chart_types": insert_types},
    )


def build_compare_payload(
    decision: InsertDecision,
    draft_md: str,
    source_name: str,
    bases: list[VizBase] | None = None,
) -> dict[str, Any]:
    """interrupt 给用户看的对比材料。不含 LLM 调用。"""
    catalog = list(bases if bases is not None else load_viz_bases())
    slot = next((b for b in catalog if b.name == decision.compare_slot), None)
    existing_md = ""
    if slot is not None:
        from .._paths import get_base_dir
        path = get_base_dir() / (slot.file or f"{slot.name}.md")
        try:
            existing_md = path.read_text(encoding="utf-8")
        except OSError:
            existing_md = ""
    lineage = lineage_pointing_at(decision.compare_slot) if decision.compare_slot else []
    return {
        "kind": "viz_skill_compare",
        "question": (
            _t('vizstudio.models.the_draft_has_the_same_chart_type_as_existing_base_keeping_the_original_leaves_the_ca', p0=decision.compare_slot, p1=_t('vizstudio.models.previously_used_improvements') + '、'.join(lineage[:6]) + _t('vizstudio.models.remain_and_will_not_be_deleted') if lineage else '')
        ),
        "source_name": source_name,
        "slot": decision.compare_slot,
        "chart_types": list(decision.chart_types),
        "existing_excerpt": (existing_md or "")[:1200],
        "incoming_excerpt": (draft_md or "")[:1200],
        "lineage": lineage,
        "lineage_warning": (
            _t('vizstudio.models.only_the_base_template_will_be_replaced_previously_generated_improvements_remain_they', p0=', '.join(lineage[:6]))
            if lineage else ""
        ),
        "options": [
            {"value": "original", "label": _t('vizstudio.init.keep_original'), "recommended": True,
             "reason": _t('vizstudio.models.keep_the_production_base_unchanged_by_default')},
            {"value": "new", "label": _t('vizstudio.models.replace_with_new_version'), "recommended": False,
             "reason": ""},
        ],
    }


def resolve_compare_choice(answer, shown: list[str] | None = None) -> str:
    """resume → original | new。认不出或空值 = 保留原版（覆盖要明确点头）。

    与 review_choice 相反：那里默认推荐项；这里默认不改 yaml。
    """
    _shown = shown or []

    def _echo(text: str) -> bool:
        f = "".join((text or "").split())
        if not f:
            return False
        return any(f == "".join((s or "").split()) for s in _shown if s)

    if answer is None:
        return "original"
    if isinstance(answer, str):
        s = answer.strip().lower()
        if s in ("", "confirm", "original", "keep", "原版", "保留"):
            return "original"
        if s in ("new", "overwrite", "新版", "覆盖"):
            return "new"
        if _echo(answer):
            return "original"
        # 裸串当意见但不改方向 → 仍保留原版（覆盖必须 pick）
        return "original"
    if isinstance(answer, dict):
        action = (answer.get("action") or "").strip().lower()
        picked = (answer.get("value") or answer.get("target") or "").strip().lower()
        if action in ("new", "overwrite") or picked in ("new", "overwrite"):
            return "new"
        if action in ("original", "keep", "confirm") or picked in ("original", "keep"):
            return "original"
        if action == "pick" and picked in ("new", "original"):
            return picked
        return "original"
    return "original"
