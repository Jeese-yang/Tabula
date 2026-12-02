"""viz 图表基座清单 —— 规划白名单的单一事实源。

读 `skills/_viz_bases.yaml`（冻结态 = exe 同级 skills/，与 .md 一起可写）。
mtime+size 缓存：进程内改文件下次读取即生效，不必重启。

custom_chart 不进这份清单，它走任务级 skill_gen（见 `_SKILL_GEN_CHART_TYPES`），
和「用户预置基座」不是一条路。

★ 2026-09-24：`waterfall` 原先也在保留位里，现已解禁为用户基座（viz_waterfall）。
  理由见 9.23 文档第二节：瀑布是「加深单一」的一种，和雷达/帕累托同层，
  由用户预置比每次任务级现造更可控。custom_chart 仍然保留。

分层标签（kind / depth_role，9.23 文档第二、七节）：
  kind=single    一种读法（含「加深单一」）
  kind=overlay   同一坐标系叠度量（combo / bullet）
  depth_role     仅 single 有意义：radar / pareto / waterfall = 加深单一，"" = 普通单一
标签只写 yaml。分析侧、列表、评审只读，禁止在 Python 里另维护一份「哪些是复合」。
「够不够格用」不在这里判，见 viz_eligibility.assess_richer（ui 与外评审共用）。

写路径：`apply_viz_command`。插入端出命令，这里只改磁盘。无 LLM、不起名。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from loguru import logger

from .._paths import get_skills_dir, lang_base


# 任务级 skill_gen 才认的图型。出现在 CHART_TO_SKILL 里值为 None。
# 不在 yaml 里：用户预置基座不得用这条路顶替。
# waterfall 已于 2026-09-24 解禁为用户基座，不再保留（见模块 docstring）。
_SKILL_GEN_CHART_TYPES: tuple[str, ...] = ("custom_chart",)

_NAME_RE = re.compile(r"^viz_[a-z][a-z0-9_]*$")
_VERSION_RE = re.compile(r"^viz_.+_v\d+$")

# kind：图的叠加形态。枚举锁死，非法值按 single（大声警告，不静默扩展）。
VIZ_KINDS = frozenset({"single", "overlay"})

# depth_role：仅 kind=single 有意义。非空 = 「加深单一」（仍一张图，读法有结构）。
# 空串 = 普通单一。枚举锁死：资格函数按这些值找图，写错就等于没通电。
# pareto 不在这里：柱+累计占比线在感官上就是柱线复合，归 viz_combo（kind=overlay）。
DEPTH_ROLES = frozenset({"radar", "waterfall"})

# simple 路径（default_layout_builder）何时出这张图。
# never = 只走 ui_design LLM，不进保底布局（现有 treemap/sankey 就是这样）。
SIMPLE_WHEN = frozenset({
    "never",
    "time_metric",      # 有时间列 + 数值
    "cat_metric",       # 有分类维度 + 数值
    "two_numeric",      # ≥2 个数值列
    "two_cat_metric",   # ≥2 个分类列 + 数值
    "pad",              # 补齐 min_charts，不要当主图
})

# (path, mtime, size) → parsed
_cache: tuple[str, float, int, list["VizBase"]] | None = None


@dataclass(frozen=True)
class VizBase:
    name: str
    chart_types: tuple[str, ...]
    file: str
    when_to_use: str = ""
    simple_when: str = "never"
    simple_title: str = ""
    simple_position: str = "full_width"
    kind: str = "single"
    depth_role: str = ""

    @property
    def is_richer(self) -> bool:
        """是不是「更丰富」的图 = overlay ∪ 加深单一。

        ★ 资格函数 / ui_design 配额 / 外评审禁令共用这一个判据。
          别在三处各写一遍 `kind == "overlay" or depth_role`。
        """
        return self.kind == "overlay" or bool(self.depth_role)


def viz_bases_path() -> Path:
    """清单路径。测试可替换本函数。"""
    return get_skills_dir() / "_viz_bases.yaml"


def _invalidate_cache() -> None:
    """清单刚被写过，下次 load 必须重新 stat。"""
    global _cache
    _cache = None


def _reset_for_test() -> None:
    """清缓存。测试改清单或替换 viz_bases_path 之后必须调。"""
    _invalidate_cache()


def load_viz_bases() -> list[VizBase]:
    """读清单。文件缺失或解析失败返回空列表（规划层会没有 viz 基座，是大声的）。"""
    global _cache
    path = viz_bases_path()
    try:
        st = path.stat()
    except FileNotFoundError:
        logger.error(f"viz 基座清单不存在: {path}（规划层将没有任何 viz 图型）")
        _cache = None
        return []

    key_path, mtime, size = str(path), st.st_mtime, st.st_size
    if _cache and _cache[0] == key_path and _cache[1] == mtime and _cache[2] == size:
        return list(_cache[3])

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        logger.error(f"viz 基座清单读失败: {path}: {e}")
        return list(_cache[3]) if _cache and _cache[0] == key_path else []

    bases = _parse_yaml(text, path)
    _cache = (key_path, mtime, size, bases)
    return list(bases)


def is_valid_root_name(name: str) -> bool:
    """合法基座根名：viz_* 且不是变体 _vN。插入端起名、接收端核名共用。"""
    n = (name or "").strip()
    return bool(_NAME_RE.match(n)) and not bool(_VERSION_RE.match(n))


# 卡片标题里的图标。只剥图标，不剥中文标点和全角括号。
# FE0F 是 emoji 变体选择符，不剥会在图标后面留下一个看不见的字符。
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002190-\U000021FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE0F"
    "]+"
)
# 拉丁字母夹着汉字 = 中英混名。纯英文标题不算混。
_MIXED_SCRIPT_RE = re.compile(r"[A-Za-z].*[一-鿿]|[一-鿿].*[A-Za-z]")


def sanitize_display_title(raw: str) -> str:
    """卡片标题只留文字。图标剥掉；中英混写整段丢掉（调用方改用图型名）。

    ★ 不发明替换文本。混写标题该换成「气泡图」还是「面积图」只有调用方知道，
      这里只回答这段能不能当标题。工坊展示、归类收口、yaml 落盘共用这一份。
    """
    text = _EMOJI_RE.sub("", raw or "")
    text = re.sub(r"\s+", " ", text).strip(" \t\r\n-—:：|/")
    if not text or _MIXED_SCRIPT_RE.search(text):
        return ""
    return text[:24]


def viz_base_names() -> list[str]:
    """清单里的根 skill 名，保序。"""
    return [b.name for b in load_viz_bases()]


def builtin_skill_hints() -> set[str]:
    """规划层合法的内置 skill_hint = dashboard_layout ∪ 清单根名。

    变体（viz_foo_vN）不在这里，由 _valid_skill_hints 按前缀放开。
    """
    return {"dashboard_layout"} | set(viz_base_names())


def valid_chart_types() -> set[str]:
    """规划层合法的 chart_type = 清单里出现过的全部 chart_types。

    waterfall / custom_chart 故意不在这里：ui_design 不能规划它们，
    它们只在 skill_select 碰到已写入的 ChartSpec 时才走 skill_gen。
    """
    out: set[str] = set()
    for b in load_viz_bases():
        out.update(b.chart_types)
    return out


def build_chart_to_skill() -> dict[str, str | None]:
    """chart_type → 根 skill 名。skill_gen 图型映射为 None。

    调用方若要区分「未登记」和「登记为 skill_gen」，用 `chart_type in mapping`，
    不要用 `.get()`（缺 key 和值为 None 都返回 None）。
    """
    out: dict[str, str | None] = {}
    for b in load_viz_bases():
        for ct in b.chart_types:
            if ct in out and out[ct] != b.name:
                logger.warning(
                    f"viz 清单 chart_type={ct} 重复登记："
                    f"{out[ct]} vs {b.name}，保留先出现的"
                )
                continue
            out[ct] = b.name
    # KPI 不是 viz 基座，但仍要能从 chart_type 反查到 dashboard_layout
    out.setdefault("kpi_cards", "dashboard_layout")
    for ct in _SKILL_GEN_CHART_TYPES:
        out.setdefault(ct, None)
    return out


def richer_chart_types() -> dict[str, str]:
    """「更丰富」图型 → 根 skill 名。资格函数拿这张表决定能不能进 eligible。

    ★ 只收**清单里真的有基座**的图型。资格函数不得凭空把没有 skill 的图型
      放进 eligible：那会让 ui_design 选中后 skill_select 映射为 None，
      在一次真实分析里绕去现场生成 skill（成功率不可控）。
      新图型的正确顺序是先在工坊里生成基座，再让它自动出现在这里。
    """
    out: dict[str, str] = {}
    for b in load_viz_bases():
        if not b.is_richer:
            continue
        for ct in b.chart_types:
            out.setdefault(ct, b.name)
    return out


def base_by_chart_type(chart_type: str) -> VizBase | None:
    """chart_type → 基座。外评审读结构条时要回查 kind/depth_role。"""
    want = (chart_type or "").strip()
    if not want:
        return None
    for b in load_viz_bases():
        if want in b.chart_types:
            return b
    return None


def format_viz_design_hints() -> str:
    """拼进 ui_design system prompt 的设计原则（来自 when_to_use）。"""
    lines: list[str] = []
    for b in load_viz_bases():
        if b.when_to_use:
            lines.append(f"- {b.when_to_use}（skill_hint = {b.name}）")
    return "\n".join(lines)


def format_chart_catalog(eligible: list[str] | None = None) -> str:
    """拼进 ui_design user prompt 的「可选图型 → skill」目录。

    eligible 给定时，richer 图型只有 type 落在里面才出现。
    None = 不过滤（工坊生成、测试）。分析规划必须传入，
    否则不够格的雷达/瀑布仍会被模型选中，再被校验打回空转一轮。
    """
    allow = None if eligible is None else set(eligible)
    lines: list[str] = []
    for b in load_viz_bases():
        if allow is not None and b.is_richer:
            types = [t for t in b.chart_types if t in allow]
        else:
            types = list(b.chart_types)
        if not types:
            continue
        shown = " | ".join(types)
        extra = f"：{b.when_to_use}" if b.when_to_use else ""
        lines.append(f"- {shown} → {b.name}{extra}")
    return "\n".join(lines) or _t('vizstudio.receiver.the_base_catalog_is_empty_no_viz_chart_types_are_available_for_planning')


def _parse_yaml(text: str, path: Path) -> list[VizBase]:
    try:
        import yaml
    except ImportError:
        logger.error("未安装 PyYAML，无法读取 viz 基座清单")
        return []

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        logger.error(f"viz 基座清单 YAML 解析失败: {path}: {e}")
        return []

    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.error(f"viz 基座清单必须是列表: {path}")
        return []

    bases: list[VizBase] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        parsed = _parse_item(item, i)
        if parsed is None:
            continue
        if parsed.name in seen:
            logger.warning(f"viz 清单重复 name={parsed.name}，跳过后出现的")
            continue
        seen.add(parsed.name)
        bases.append(parsed)
    return bases


def _parse_item(item: object, index: int) -> VizBase | None:
    if not isinstance(item, dict):
        logger.warning(f"viz 清单第 {index} 项不是映射，跳过")
        return None
    name = str(item.get("name") or "").strip()
    if not name:
        logger.warning(f"viz 清单第 {index} 项缺 name，跳过")
        return None
    if _VERSION_RE.match(name):
        logger.warning(f"viz 清单 name={name} 是变体名（_vN），基座不能叫这个，跳过")
        return None
    if not _NAME_RE.match(name):
        logger.warning(f"viz 清单 name={name} 必须匹配 viz_[a-z][a-z0-9_]*，跳过")
        return None

    raw_types = item.get("chart_types") or []
    if isinstance(raw_types, str):
        raw_types = [raw_types]
    if not isinstance(raw_types, list) or not raw_types:
        logger.warning(f"viz 清单 {name} 缺 chart_types，跳过")
        return None
    chart_types = tuple(str(t).strip() for t in raw_types if str(t).strip())
    if not chart_types:
        logger.warning(f"viz 清单 {name} 的 chart_types 为空，跳过")
        return None

    file_name = str(item.get("file") or f"{name}.md").strip()
    when = str(item.get("when_to_use") or "").strip()
    simple = item.get("simple") or {}
    if not isinstance(simple, dict):
        logger.warning(f"viz 清单 {name} 的 simple 不是映射，忽略")
        simple = {}
    simple_when = str(simple.get("when") or "never").strip() or "never"
    if simple_when not in SIMPLE_WHEN:
        logger.warning(f"viz 清单 {name} 的 simple.when={simple_when!r} 非法，按 never")
        simple_when = "never"
    simple_title = str(simple.get("title") or "").strip()
    simple_position = str(simple.get("position") or "full_width").strip() or "full_width"
    kind, depth_role = _parse_kind(item, name)
    return VizBase(
        name=name,
        chart_types=chart_types,
        file=file_name,
        when_to_use=when,
        simple_when=simple_when,
        simple_title=simple_title,
        simple_position=simple_position,
        kind=kind,
        depth_role=depth_role,
    )


def _parse_kind(item: dict, name: str) -> tuple[str, str]:
    """读 kind / depth_role。缺失 = 旧基座 → ('single', '')。

    ★ overlay 必须清空 depth_role：depth_role 是「加深单一」的角色，
      两者同时为真是矛盾态。让它静默留着，资格函数会把同一张图
      既算进 overlay 又算进加深单一，配额就会重复计数。
    """
    kind = str(item.get("kind") or "single").strip().lower() or "single"
    if kind not in VIZ_KINDS:
        logger.warning(f"viz 清单 {name} 的 kind={kind!r} 非法，按 single（不扩展枚举）")
        kind = "single"

    role = str(item.get("depth_role") or "").strip().lower()
    if role and role not in DEPTH_ROLES:
        logger.warning(
            f"viz 清单 {name} 的 depth_role={role!r} 不在 {sorted(DEPTH_ROLES)}，"
            "按普通单一（资格函数不会认它，等于没写）"
        )
        role = ""
    if kind == "overlay" and role:
        logger.warning(
            f"viz 清单 {name} 同时是 overlay 和 depth_role={role!r}，"
            "矛盾态；按 overlay 处理并清空 depth_role"
        )
        role = ""
    return kind, role


# ============================================================
# 写路径：插入端出命令，接收端改磁盘
# ============================================================

# 不是用户基座，insert/overwrite 不得占用。
_RESERVED_CHART_TYPES: frozenset[str] = frozenset(
    _SKILL_GEN_CHART_TYPES + ("kpi_cards",)
)

_YAML_HEADER = """\
# viz 图表基座清单 —— 规划白名单 / CHART_TO_SKILL / ui_design 枚举 / simple 路径的单一事实源。
# 由 apply_viz_command 维护。不要手改 Python 白名单。
# custom_chart 不在此清单：那是任务级 skill_gen，不是用户预置基座。
#
#   name         根 skill 名，必须 viz_*，且不能是 viz_foo_vN
#   file         skills/ 下的 md 文件名
#   chart_types  该基座承接的 chart_type（可多个；simple 路径用第一个）
#   when_to_use  短句，拼进 ui_design 的设计原则
#   simple.when  never | time_metric | cat_metric | two_numeric | two_cat_metric | pad
#   kind         single（默认，省略即此值）| overlay（同坐标系叠度量）
#   depth_role   仅 single 有意义：radar | waterfall = 加深单一；省略 = 普通单一
#                柱+折线（含帕累托）不是加深单一，是 kind=overlay 的 viz_combo
"""

_REGISTRY_FILES: tuple[str, ...] = ("_registry.json", "_registry_archive.json")


def apply_viz_command(command: dict[str, Any] | None) -> dict[str, Any]:
    """执行插入端命令：insert / overwrite / delete。无 LLM，不发明名字。

    成功：{"ok": True, "action", "name", "reason"}
    失败：{"ok": False, "action", "name", "error", "reason"} —— yaml / md 都不动。

    overwrite 写侧双把关：槽位已有 **且** 来稿 chart_types 与该槽同类
    （有交集、且没有任何 type 属于别的槽）。来稿叫 viz_trend 却带 pie_chart → 拒。
    """
    cmd = dict(command or {})
    action = str(cmd.get("action") or "").strip().lower()
    name = str(cmd.get("name") or "").strip()
    reason = str(cmd.get("reason") or "").strip()

    if action not in ("insert", "overwrite", "delete"):
        return _fail(action or "unknown", name, "invalid_action",
                     _t('vizstudio.receiver.the_receiver_only_executes_insert_overwrite_delete_reject_stops_at_insertion'))

    name_err = _check_name(name)
    if name_err:
        return _fail(action, name, name_err[0], name_err[1])

    if action == "insert":
        return _do_insert(cmd, name, reason)
    if action == "overwrite":
        return _do_overwrite(cmd, name, reason)
    return _do_delete(name, reason)


def _fail(action: str, name: str, error: str, reason: str) -> dict[str, Any]:
    logger.warning(f"apply_viz_command 拒绝: action={action} name={name} error={error} — {reason}")
    return {"ok": False, "action": action, "name": name, "error": error, "reason": reason}


def _ok(action: str, name: str, reason: str) -> dict[str, Any]:
    logger.info(f"apply_viz_command 完成: action={action} name={name} — {reason}")
    return {"ok": True, "action": action, "name": name, "reason": reason}


def _check_name(name: str) -> tuple[str, str] | None:
    """接收端只核合法性，不改写、不起名。"""
    if not name:
        return "invalid_name", _t('vizstudio.receiver.missing_name_the_receiver_does_not_invent_viz_names')
    if _VERSION_RE.match(name):
        return "invalid_name", _t('vizstudio.receiver.is_a_variant_name_vn_not_a_valid_base_slot_name' ,p0=name)
    if not _NAME_RE.match(name):
        return "invalid_name", _t('vizstudio.receiver.must_match_viz_a_z_a_z0_9_the_receiver_does_not_rename_it' ,p0=name)
    return None


def _parse_chart_types(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        t = str(item).strip()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def _cmd_kind(cmd: dict[str, Any], name: str) -> tuple[str, str]:
    """插入端命令里的 kind / depth_role。校验与读侧共用 `_parse_kind`。"""
    return _parse_kind(
        {"kind": cmd.get("kind"), "depth_role": cmd.get("depth_role")}, name
    )


def _parse_simple(cmd: dict[str, Any]) -> tuple[str, str, str]:
    simple = cmd.get("simple")
    if not isinstance(simple, dict):
        simple = {}
    when = str(simple.get("when") or cmd.get("simple_when") or "never").strip() or "never"
    if when not in SIMPLE_WHEN:
        logger.warning(f"apply_viz_command: simple.when={when!r} 非法，按 never（不扩展枚举）")
        when = "never"
    title = sanitize_display_title(
        str(simple.get("title") or cmd.get("simple_title") or "")
    )
    position = str(
        simple.get("position") or cmd.get("simple_position") or "full_width"
    ).strip() or "full_width"
    return when, title, position


def _md_body(cmd: dict[str, Any]) -> str:
    body = cmd.get("file")
    if body is None:
        return ""
    return body if isinstance(body, str) else str(body)


def _skills_dir() -> Path:
    return viz_bases_path().parent


def _owners() -> dict[str, str]:
    """chart_type → 已有根名。None（skill_gen）不进这张表。"""
    out: dict[str, str] = {}
    for b in load_viz_bases():
        for ct in b.chart_types:
            out.setdefault(ct, b.name)
    return out


def _base_by_name(name: str) -> VizBase | None:
    for b in load_viz_bases():
        if b.name == name:
            return b
    return None


def _type_gate(name: str, chart_types: list[str], *, for_overwrite: bool) -> tuple[str, str] | None:
    """图型占用闸。overwrite 还要求与目标槽有交集（双把关的「同类」）。"""
    if not chart_types:
        return "missing_chart_types", _t('vizstudio.receiver.missing_chart_types')
    reserved = [t for t in chart_types if t in _RESERVED_CHART_TYPES]
    if reserved:
        return "reserved_chart_type", _t('vizstudio.receiver.is_a_task_level_kpi_chart_type_and_cannot_enter_the_user_base_catalog' ,p0=reserved)
    if for_overwrite:
        slot = _base_by_name(name)
        if slot is None:
            return "slot_missing", _t('vizstudio.receiver.no_slot_named_cannot_overwrite' ,p0=name)
        # 双把关的「同类」：先判与本槽有没有交集，再判有没有占别人的 type。
        # viz_trend + pie_chart 必须是 mismatch，不能先被 pie←distribution 说成 occupied。
        if not (set(chart_types) & set(slot.chart_types)):
            return (
                "overwrite_type_mismatch",
                _t('vizstudio.receiver.currently_supports_submitted_types_do_not_overlap_overwrite_rejected_by_slot_type_val' ,p0=name, p1=list(slot.chart_types), p2=chart_types),
            )
    owners = _owners()
    foreign = [t for t in chart_types if t in owners and owners[t] != name]
    if foreign:
        claimed = ", ".join(f"{t}←{owners[t]}" for t in foreign)
        return "type_occupied", _t('vizstudio.receiver.chart_type_already_owned_by_other_slots' ,p0=claimed)
    return None


def _do_insert(cmd: dict[str, Any], name: str, reason: str) -> dict[str, Any]:
    if _base_by_name(name) is not None:
        return _fail("insert", name, "slot_exists", _t('vizstudio.receiver.already_exists_use_overwrite_or_choose_another_name' ,p0=name))
    body = _md_body(cmd)
    if not body.strip():
        return _fail("insert", name, "missing_body", _t('vizstudio.receiver.insert_requires_file_markdown_body'))
    chart_types = _parse_chart_types(cmd.get("chart_types"))
    gated = _type_gate(name, chart_types, for_overwrite=False)
    if gated:
        return _fail("insert", name, gated[0], gated[1])
    when, title, position = _parse_simple(cmd)
    kind, depth_role = _cmd_kind(cmd, name)
    when_to_use = str(cmd.get("when_to_use") or "").strip()
    new = VizBase(
        name=name,
        chart_types=tuple(chart_types),
        file=f"{name}.md",
        when_to_use=when_to_use,
        simple_when=when,
        simple_title=title,
        simple_position=position,
        kind=kind,
        depth_role=depth_role,
    )
    bases = load_viz_bases() + [new]
    _commit(bases, md_name=name, md_body=body)
    return _ok("insert", name, reason or _t('vizstudio.receiver.inserted' ,p0=name))


def _do_overwrite(cmd: dict[str, Any], name: str, reason: str) -> dict[str, Any]:
    slot = _base_by_name(name)
    if slot is None:
        return _fail("overwrite", name, "slot_missing",
                     _t('vizstudio.receiver.no_slot_named_overwrite_identifies_an_existing_root_not_the_submitted_filename' ,p0=name))
    body = _md_body(cmd)
    if not body.strip():
        return _fail("overwrite", name, "missing_body", _t('vizstudio.receiver.overwrite_requires_file_markdown_body'))
    raw_types = cmd.get("chart_types")
    if raw_types is None:
        chart_types = list(slot.chart_types)
    else:
        chart_types = _parse_chart_types(raw_types)
        gated = _type_gate(name, chart_types, for_overwrite=True)
        if gated:
            return _fail("overwrite", name, gated[0], gated[1])
    has_simple = isinstance(cmd.get("simple"), dict) or any(
        k in cmd for k in ("simple_when", "simple_title", "simple_position")
    )
    if has_simple:
        when, title, position = _parse_simple(cmd)
    else:
        when, title, position = slot.simple_when, slot.simple_title, slot.simple_position
    when_to_use = (
        str(cmd["when_to_use"]).strip()
        if "when_to_use" in cmd else slot.when_to_use
    )
    # 没传 kind/depth_role 就沿用槽位原值：覆盖一份 md 不该顺手把
    # overlay 降成 single（同 simple 的处理）。
    if "kind" in cmd or "depth_role" in cmd:
        kind, depth_role = _cmd_kind(
            {"kind": cmd.get("kind", slot.kind),
             "depth_role": cmd.get("depth_role", slot.depth_role)},
            name,
        )
    else:
        kind, depth_role = slot.kind, slot.depth_role
    updated = replace(
        slot,
        chart_types=tuple(chart_types),
        file=f"{name}.md",
        when_to_use=when_to_use,
        simple_when=when,
        simple_title=title,
        simple_position=position,
        kind=kind,
        depth_role=depth_role,
    )
    bases = [updated if b.name == name else b for b in load_viz_bases()]
    _commit(bases, md_name=name, md_body=body)
    return _ok("overwrite", name, reason or _t('vizstudio.receiver.replaced_variant_lineage_still_points_to_this_root' ,p0=name))


def _do_delete(name: str, reason: str) -> dict[str, Any]:
    if _base_by_name(name) is None:
        return _fail("delete", name, "slot_missing", _t('vizstudio.receiver.no_slot_named_in_the_catalog' ,p0=name))
    pointers = lineage_pointing_at(name)
    if pointers:
        shown = ", ".join(pointers[:6])
        extra = _t('vizstudio.receiver.total' ,p0=len(pointers)) if len(pointers) > 6 else ""
        return _fail(
            "delete", name, "has_lineage",
            _t('vizstudio.receiver.is_still_referenced_by_upgraded_from_deletion_refused_archive_the_variants_first' ,p0=name, p1=shown, p2=extra),
        )
    bases = [b for b in load_viz_bases() if b.name != name]
    _commit(bases, md_name=name, md_body=None, unlink_md=True)
    try:
        from ..viz_studio.preview import unlink_preview
        unlink_preview(name)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"apply_viz_command: 清海报失败（yaml 已删）: {e}")
    return _ok("delete", name, reason or _t('vizstudio.receiver.deleted' ,p0=name))


def lineage_pointing_at(name: str) -> list[str]:
    """registry / archive 里 upgraded_from == name 的变体名，保序去重。"""
    import json

    found: list[str] = []
    seen: set[str] = set()
    root = _skills_dir()
    for fname in _REGISTRY_FILES:
        path = root / fname
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            logger.warning(f"apply_viz_command: 读 {fname} 失败，按有血缘处理（保守）: {e}")
            return [f"<{fname} unreadable>"]
        skills = data.get("skills") if isinstance(data, dict) else None
        if not isinstance(skills, dict):
            continue
        for variant, entry in skills.items():
            if not isinstance(entry, dict):
                continue
            if str(entry.get("upgraded_from") or "").strip() == name:
                key = str(variant)
                if key not in seen:
                    seen.add(key)
                    found.append(key)
    return found


def _commit(
    bases: list[VizBase],
    *,
    md_name: str,
    md_body: str | None,
    unlink_md: bool = False,
) -> None:
    """先写临时文件再 replace。失败则 yaml / md 保持原样。"""
    skills = _skills_dir()
    skills.mkdir(parents=True, exist_ok=True)
    yaml_path = viz_bases_path()
    # 基座 md 跟 yaml 同根，再按语言下沉（zh = 同目录）。必须从 yaml 路径推，不能直接 get_base_dir()：
    # verify 只替换 viz_bases_path 来隔离生产目录，另取根会把测试 md 写进生产 skills/（T01 踩过）。
    md_path = lang_base(skills) / f"{md_name}.md"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_tmp = yaml_path.with_name(yaml_path.name + ".tmp")
    # 注册表共用：新基座在另一语言尚无版本时先补同文副本；已有翻译绝不覆盖。
    md_paths = [skills / f"{md_name}.md", skills / "en" / f"{md_name}.md"]
    writes = [md_path] + [p for p in md_paths if p != md_path and not p.exists()]
    targets = md_paths if unlink_md else writes if md_body is not None else []
    originals = {p: p.read_bytes() if p.exists() else None for p in [yaml_path, *targets]}
    temps = [yaml_tmp] + [p.with_name(p.name + ".tmp") for p in targets]
    try:
        yaml_tmp.write_text(_dump_bases(bases), encoding="utf-8")
        if md_body is not None:
            for path in writes:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(md_body, encoding="utf-8")
            for path in writes:
                os.replace(path.with_name(path.name + ".tmp"), path)
        if unlink_md:
            for path in md_paths:
                path.unlink(missing_ok=True)
        os.replace(yaml_tmp, yaml_path)
        # Windows 同秒 mtime 可能不变，读侧缓存会以为没改
        os.utime(yaml_path, None)
        for path in writes if md_body is not None else []:
            if path != md_path:
                logger.warning(f"i18n: {path} 缺少翻译，已用 {md_path} 的原文补齐；请后续翻译")
    except BaseException:
        for path, original in originals.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(original)
        _invalidate_cache()
        raise
    finally:
        for tmp in temps:
            try:
                if tmp.is_file():
                    tmp.unlink()
            except OSError:
                pass
    _invalidate_cache()


def _dump_bases(bases: list[VizBase]) -> str:
    try:
        import yaml
    except ImportError as e:
        raise RuntimeError(_t('vizstudio.receiver.pyyaml_is_not_installed_cannot_write_the_viz_base_catalog')) from e

    items: list[dict[str, Any]] = []
    for b in bases:
        item: dict[str, Any] = {
            "name": b.name,
            "file": b.file or f"{b.name}.md",
            "chart_types": list(b.chart_types),
        }
        if b.when_to_use:
            item["when_to_use"] = b.when_to_use
        # kind 只在非默认时落盘：旧基座回写后不会凭空多出 kind: single 一行，
        # 读侧缺失即 single，两边口径一致。depth_role 非空才写。
        if b.kind != "single":
            item["kind"] = b.kind
        if b.depth_role:
            item["depth_role"] = b.depth_role
        if b.simple_when != "never" or b.simple_title:
            simple: dict[str, Any] = {"when": b.simple_when}
            # 图标 / 中英混写不落盘。存量标题（📈 累计走势）在下一次任何写入时被洗掉，
            # 不必单独开一次迁移；洗掉后卡片退回根名，不再显示图标。
            title = sanitize_display_title(b.simple_title)
            if title:
                simple["title"] = title
            if b.simple_position:
                simple["position"] = b.simple_position
            item["simple"] = simple
        items.append(item)
    body = yaml.safe_dump(
        items,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    return _YAML_HEADER + "\n" + body
