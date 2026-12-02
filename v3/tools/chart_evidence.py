"""图表证据解析器 —— 从生成的图表代码里还原"这张图到底用了哪些列"。

【为什么需要这个模块（2026-08-18）】
外层评审（review_expert）此前拿到的全部输入是：用户意图 / UI 方案概要 / 报告节选 /
**"图表生成结果：成功 N/M 张"这一个数字**。它看不到任何一张图实际用了哪些列，
于是"这两张图重复了""这个列不该出现在这张图里"这类判断，它**物理上说不出来** ——
拿不准时只能笼统扣分并选默认 target=skill，去重写一个根本不该改的 skill。

script 侧踩过同一个坑并已修好（script_review 原先只拿到文件名没列名，
于是写出"无法据此证明核心结果正确"这类打回 —— 它抱怨的是**证据不足**，不是脚本有错，
修法是补 `_format_output_shapes` 把源表列名与产出列名并排给它）。本模块是 analysis 侧的对应物。

【地基：`# 选定列:` 注释是真实存在的契约，不是新加的约定】
8 个 viz 基座（skills/viz_*.md）全都要求生成的代码开头写一行结构化注释，
实测两份真实产物里 LLM 100% 遵守（output/96b20f6f-*/dashboard/app.py 6 张图 6 行、
output/e09a282d-*/dashboard/app.py 同样 6 行）。而每张图的源码已存在
chart_results[].code。**证据一直在，只是没人解析、没人传给评审。**

【两种形态都必须处理 —— 别以为一个正则搞定】
形态 A `# 选定列: k=v, k=v`（6 个 skill：category/trend/boxplot/grouped_bar/treemap/sankey）
形态 B `# 选定方案: <自由中文>`（viz_correlation / viz_distribution）
  真实样子：`# 选定方案: 散点图（年龄 vs 月均访问次数，按会员等级着色）`
  —— 括号里是中文描述而不是 k=v，只能靠"拿真实列名去查表"抽列。

【设计原则：证据缺失 < 证据错误】
解析不出来就标 parse_ok=False 并留空，**绝不猜**。理由：错误证据会让评审做出
错误分派（把该 ui_design 的判成 skill），而错误分派会让整轮重做白费；
而"没有证据"下游本来就有正常措辞可走。所以本模块所有"抽列"动作都是
**在 data_profile 的真实列名里查表**，不做任何模糊构造。
"""
from __future__ import annotations

from ..infra.i18n import t

import re
from typing import Any
from ..infra.skill_contracts import MARKER_RE, is_metadata_key

# 注释前缀：两种形态。允许 # 后有无空格、允许全角冒号（LLM 偶发）。
_MARKER_RE = MARKER_RE

# 形态 A 里"键"的名字五花八门（时间列/分类列/主分类/层级/数值列/分组列/颜色分组列…），
# 所以**不枚举键名**，只把 `k=v` 全部拆出来再逐个值抽真实列名。
# 这样新增 skill 用了新键名也不会漏。
_KV_RE = re.compile(r"([^=,，]+)=([^=]*?)(?=,\s*[^=,，]+=|，\s*[^=,，]+=|$)")

# 非列名的值：策略/图表类型/barmode 这些是**参数**不是列。
# 它们不参与"这张图用了哪些列"的统计，否则列复用矩阵会被 "首选"/"box" 污染。

# 值里的装饰：`用户编号(计数)` 的后缀、`[地区, 销售渠道]` 的方括号。
_PAREN_SUFFIX_RE = re.compile(r"[（(][^）)]*[）)]\s*$")


def _clean_value(raw: str) -> str:
    """去掉值两侧空白、方括号、以及 `(计数)` 这类尾注。"""
    v = (raw or "").strip().strip("[]").strip()
    return _PAREN_SUFFIX_RE.sub("", v).strip()


def _split_candidates(raw: str) -> list[str]:
    """把一个值拆成候选列名。

    `层级=[地区, 销售渠道, 主力品类]` 是**一个键三个列**，必须拆开，
    否则 treemap 用的三个列会被记成一个不存在的长串、列覆盖率算低。
    """
    inner = (raw or "").strip().strip("[]")
    parts = re.split(r"[,，/、]|\s+vs\s+", inner)
    return [_clean_value(p) for p in parts if _clean_value(p)]


def _real_columns(data_profile: dict | None) -> list[str]:
    """data_profile 里的真实列名清单（查表用）。"""
    if not data_profile:
        return []
    return [str(c.get("name", "")) for c in (data_profile.get("columns") or [])
            if c.get("name")]


def _match_real_columns(text: str, real_cols: list[str]) -> list[str]:
    """在一段自由文本里找出现过的真实列名（形态 B 的退化路径）。

    ★ 这是**查表**不是猜：只认 data_profile 里确实存在的列名，
      文本里没有的一律不产出。所以形态 B 抽不到列时结果是空（parse_ok=False），
      而不是一个像列名的字符串。
    长列名优先，避免"年龄"把"年龄段"截短匹配掉。
    """
    if not text:
        return []
    found: list[str] = []
    for col in sorted(real_cols, key=len, reverse=True):
        if col and col in text and not any(col in f for f in found):
            found.append(col)
    # 按在原文里出现的先后排序，读起来跟注释一致
    return sorted(found, key=lambda c: text.index(c))


def parse_chart_comment(code: str, data_profile: dict | None = None) -> dict:
    """从一段图表代码里解析出它用了哪些列。

    Returns:
        {
          "parse_ok": bool,       # 是否解析出至少一个真实列
          "form": "A"|"B"|"",     # 命中的注释形态（诊断用）
          "columns": [str],       # 用到的真实列名（去重保序）
          "params": {k: v},       # 策略/图表类型/barmode 等非列参数
          "raw": str,             # 原始注释行（证据可追溯）
          "unknown_values": [str],# 像列名但不在 data_profile 里的值（可能是画错/幻觉列）
        }
    """
    out: dict[str, Any] = {"parse_ok": False, "form": "", "columns": [],
                           "params": {}, "raw": "", "unknown_values": []}
    if not code:
        return out

    m = _MARKER_RE.search(code)
    if not m:
        return out
    kind, body = m.group(1), m.group(2).strip()
    out["raw"] = m.group(0).strip()
    real_cols = _real_columns(data_profile)

    cols: list[str] = []
    unknown: list[str] = []
    kvs = _KV_RE.findall(body)

    if kvs:
        # ---- 形态 A：k=v ----
        out["form"] = "A"
        for k, v in kvs:
            key = k.strip().lstrip("#").strip()
            val = v.strip()
            if is_metadata_key(key):
                out["params"][key] = _clean_value(val)
                continue
            for cand in _split_candidates(val):
                if not cand:
                    continue
                if real_cols and cand not in real_cols:
                    # 不在真实列里：可能是 LLM 幻觉列，或值本身是个参数。
                    # 记下来但**不计入 columns** —— 宁可少算，不要拿假列去算复用。
                    if cand not in unknown:
                        unknown.append(cand)
                    continue
                if cand not in cols:
                    cols.append(cand)
    else:
        # ---- 形态 B：自由中文，只能查表 ----
        out["form"] = "B"
        cols = _match_real_columns(body, real_cols)

    # 形态 A 但真实列名清单为空（没给 profile）→ 退化成"照抄值"，仅供展示，
    # 此时不宣称 parse_ok（没有事实锚点可校验）。
    if not real_cols:
        out["columns"] = cols
        out["unknown_values"] = unknown
        out["parse_ok"] = False
        return out

    out["columns"] = cols
    out["unknown_values"] = unknown
    out["parse_ok"] = bool(cols)
    return out


def build_chart_evidence(chart_results: list[dict] | None,
                         data_profile: dict | None = None) -> list[dict]:
    """把 chart_results 逐张图解析成结构化证据。

    只读，不改 state。失败的图（unrealizable / success=False）也保留条目 ——
    评审需要知道"哪张图没出来、为什么"，这正是它此前只能看到一个笼统 note 的地方。
    """
    evidence: list[dict] = []
    for c in (chart_results or []):
        parsed = parse_chart_comment(c.get("code", ""), data_profile)
        evidence.append({
            "chart_id": c.get("chart_id", ""),
            "chart_type": c.get("chart_type", ""),
            "skill_hint": c.get("skill_hint", ""),
            "success": bool(c.get("success")),
            "unrealizable": bool(c.get("unrealizable")),
            "reason": c.get("reason", "") or "",
            **parsed,
        })
    return evidence


# ============================================================
# 确定性指标（★ 全是数字/布尔，不经 LLM）
# ============================================================
# 为什么这几个指标要算成"数"：
#   外层评审的分数是**饱和**的 —— prompt 要求"有任何瑕疵都扣到 8 分及以下"，
#   而通过门槛是 9，所以改进前后都是 8 以下，**分数变化读不出效果**。
#   要判断"这轮重写到底有没有用"、以及后续"参数变更够不够格合并回基座"，
#   只能靠可比较的确定性读数。这是 ANN 侧的做法（improved = cur > best + min_delta
#   是算术，"升级判定绝不给 LLM"），这里是 analysis 侧的对应物。

def compute_chart_metrics(evidence: list[dict] | None,
                          data_profile: dict | None = None) -> dict:
    """从图表证据算出四个确定性读数。

    Returns:
        {
          "total": int, "ok": int,
          "column_usage": {列名: 用了几张图},          # ① 列复用矩阵
          "duplicate_pairs": [{"columns": [...], "chart_ids": [...]}],  # ① 判重
          "chart_type_dist": {图型: 张数},              # ② 图型多样性
          "distinct_chart_types": int,
          "column_coverage": {"used": n, "total": m, "ratio": r},       # ③ 列覆盖率
          "unused_columns": [str],
          "unrealizable": [{"chart_id","skill_hint","reason"}],         # ④ 具体原因
          "parse_failed": [chart_id],   # 解析不出注释的图（证据缺口，需如实告知评审）
        }
    """
    ev = evidence or []
    real_cols = _real_columns(data_profile)

    # ① 列复用矩阵
    usage: dict[str, int] = {}
    for e in ev:
        for col in e.get("columns", []):
            usage[col] = usage.get(col, 0) + 1

    # ① 判重：同一组列被多张图使用 = 重复视角。
    #   用**整组列**（排序后）而非"(主分类,数值)对"，因为键名各 skill 不统一
    #   （主分类/分类列/层级…），按整组比更稳、也不会漏 treemap 这种多列图。
    combo_map: dict[tuple, list[str]] = {}
    for e in ev:
        cols = tuple(sorted(e.get("columns", [])))
        if len(cols) < 2:      # 单列图不算"重复视角"
            continue
        combo_map.setdefault(cols, []).append(e.get("chart_id", ""))
    duplicate_pairs = [{"columns": list(k), "chart_ids": v}
                       for k, v in combo_map.items() if len(v) > 1]

    # ② 图型多样性
    type_dist: dict[str, int] = {}
    for e in ev:
        t = e.get("chart_type") or "unknown"
        type_dist[t] = type_dist.get(t, 0) + 1

    # ③ 列覆盖率
    used_cols = [c for c in real_cols if c in usage] if real_cols else list(usage)
    total_cols = len(real_cols) if real_cols else 0
    ratio = round(len(used_cols) / total_cols, 3) if total_cols else 0.0

    # ④ unrealizable 的具体原因（此前评审只拿到一个笼统 note）
    unreal = [{"chart_id": e.get("chart_id", ""), "skill_hint": e.get("skill_hint", ""),
               "reason": e.get("reason", "")}
              for e in ev if e.get("unrealizable") or not e.get("success")]

    # ⑤ ★★ 只算**成功渲染**的图的那一份读数（2026-08-30 加，第 5a 步端到端暴露）
    #   上面 ①②③ 统计的是**全部**证据条目，包括 unrealizable / 执行失败的图。
    #   给评审看时这是对的（"你计划画的这些图覆盖了哪些列"），
    #   但**当作跨轮比较的量就是错的**：
    #     变体把一张不可实现的图修掉（改成不画那列 / 换列）后，
    #     那张失败图原先贡献的列和图型会一起消失 →
    #     覆盖率下降、图型数变少 → 判"读数变差" →
    #     **系统性地惩罚"修好了问题"的变体**，与合并门槛的目的正好相反。
    #   实测：同一份数据，含 1 张不可实现图时覆盖率 0.75 / 图型 2，
    #        修掉后变成 0.5 / 1 —— 修好反而"变差"。
    #   所以另给一份 ok_* 读数，只统计 success 的图，供 skill_trials 的 digest 用。
    #   ⚠ 不改上面四个字段的语义：review prompt 与 format_evidence_for_review
    #     已在用它们，改口径会连带改变评审看到的数。这里是**新增**不是替换。
    ok_ev = [e for e in ev if e.get("success")]
    ok_usage: dict[str, int] = {}
    for e in ok_ev:
        for col in e.get("columns", []):
            ok_usage[col] = ok_usage.get(col, 0) + 1
    ok_combo: dict[tuple, list[str]] = {}
    for e in ok_ev:
        cols = tuple(sorted(e.get("columns", [])))
        if len(cols) < 2:
            continue
        ok_combo.setdefault(cols, []).append(e.get("chart_id", ""))
    ok_types = {(e.get("chart_type") or "unknown") for e in ok_ev}
    ok_used = [c for c in real_cols if c in ok_usage] if real_cols else list(ok_usage)
    ok_ratio = round(len(ok_used) / total_cols, 3) if total_cols else 0.0

    return {
        "total": len(ev),
        "ok": len(ok_ev),
        "column_usage": dict(sorted(usage.items(), key=lambda kv: -kv[1])),
        "duplicate_pairs": duplicate_pairs,
        "chart_type_dist": type_dist,
        "distinct_chart_types": len(type_dist),
        "column_coverage": {"used": len(used_cols), "total": total_cols, "ratio": ratio},
        "unused_columns": [c for c in real_cols if c not in usage],
        "unrealizable": unreal,
        "parse_failed": [e.get("chart_id", "") for e in ev if not e.get("parse_ok")],
        # 只含成功图的那一份（跨轮比较用，见上面 ⑤ 的说明）
        "ok_column_usage": dict(sorted(ok_usage.items(), key=lambda kv: -kv[1])),
        "ok_duplicate_pairs": [{"columns": list(k), "chart_ids": v}
                               for k, v in ok_combo.items() if len(v) > 1],
        "ok_distinct_chart_types": len(ok_types),
        "ok_column_coverage": {"used": len(ok_used), "total": total_cols,
                               "ratio": ok_ratio},
    }


def format_evidence_for_review(evidence: list[dict] | None, metrics: dict | None) -> str:
    """把证据 + 指标渲染成给评审看的文本块。

    ★ 措辞上有一条铁律（照抄 script 侧 script_review 的教训）：
      读不到的东西要**明说"未能解析"**，不能写成"（无）" ——
      "（无）"会被评审读成"确认没有问题"，而事实是"我们没拿到证据"。
      script 侧真机就是这么被打回的：评审抱怨的是证据不足、不是脚本有错。
    """
    ev, m = evidence or [], metrics or {}
    if not ev:
        return t("chart_evidence.no_results")

    lines: list[str] = []
    lines.append(t("chart_evidence.heading"))
    for e in ev:
        tag = t('analysis.chart_insights.success') if e.get("success") else (t('analysis.chart_insights.unrealizable') if e.get("unrealizable") else t('analysis.chart_insights.failed'))
        cols = t("analysis.text.list_separator").join(e.get("columns", []))
        if not e.get("parse_ok"):
            cols = t("chart_evidence.unparsed")
        line = t("chart_evidence.chart_line", chart=e.get('chart_id','?'), kind=e.get('chart_type','?'),
                 skill=e.get('skill_hint','?'), status=tag, columns=cols)
        if e.get("unknown_values"):
            line += t("chart_evidence.unknown_columns", columns=t("analysis.text.list_separator").join(e['unknown_values']))
        if not e.get("success") and e.get("reason"):
            line += t("chart_evidence.failure_reason", reason=e['reason'])
        lines.append(line)

    usage = m.get("column_usage") or {}
    reused = {k: v for k, v in usage.items() if v > 1}
    lines.append("")
    lines.append(t("chart_evidence.reuse", details=t("analysis.text.semicolon").join(
        t("chart_evidence.reuse_item", column=k, count=v) for k, v in reused.items()))
        if reused else t("chart_evidence.no_reuse"))

    dups = m.get("duplicate_pairs") or []
    if dups:
        lines.append(t("chart_evidence.duplicates", details=t("analysis.text.semicolon").join(
            f"{'+'.join(d['columns'])} → {t('analysis.text.list_separator').join(d['chart_ids'])}" for d in dups)))

    td = m.get("chart_type_dist") or {}
    lines.append(t("chart_evidence.types", details=t("analysis.text.list_separator").join(f'{k}×{v}' for k, v in td.items()),
                   count=m.get('distinct_chart_types', 0)))

    cov = m.get("column_coverage") or {}
    if cov.get("total"):
        lines.append(t("chart_evidence.coverage", used=cov.get('used'), total=cov.get('total'), percent=cov.get('ratio', 0) * 100))
        if m.get("unused_columns"):
            lines.append(t("chart_evidence.unused", columns=t("analysis.text.list_separator").join(m['unused_columns'])))

    if m.get("parse_failed"):
        lines.append(t("chart_evidence.parse_failed", charts=t("analysis.text.list_separator").join(m['parse_failed'])))
    return "\n".join(lines)


def format_insights_for_prompt(chart_insights: dict | None,
                               chart_ids: list[str] | None = None) -> str:
    """把读图结论渲染成给报告/评审看的文本块。

    ★ 沿用本模块的措辞铁律（见 format_evidence_for_review）：**读不到就明说**。
      空结论必须渲染成"未能读图"，不能是"（无）"或空串 ——
      "（无）"会被下游读成"确认没问题/没什么可说的"，于是报告照旧从代码逻辑
      反推趋势（那正是这个功能要治的病），评审也会以为图文一致性没问题。
    chart_ids 给全了的话，会逐一标出哪几张图没拿到结论（部分成功要看得见）。
    """
    ins = chart_insights or {}
    if not ins:
        return t("chart_evidence.no_insights")

    # 键名双口径（同 local_dashboard._lookup_insight）：同一张图在系统里有两个名字，
    # chart_results 用裸 `chart_01`、streamlit_code 用 `viz_chart_01`。
    # 报告/评审这条路径的 chart_ids 来自 chart_results，但结论 dict 可能是任一口径，
    # 所以查表时两种都试 —— 否则会把"有结论"渲染成"未能读出结论"，
    # 反过来污染报告（让它以为没读到图，从而不敢引用真实存在的结论）。
    def _get(cid: str) -> str:
        for k in (cid, f"viz_{cid}", cid[4:] if cid.startswith("viz_") else cid):
            if ins.get(k):
                return str(ins[k]).strip()
        return ""

    lines = []
    for cid in (chart_ids or list(ins.keys())):
        text = _get(cid)
        if text:
            lines.append(t("chart_evidence.insight", chart=cid, text=text))
        else:
            lines.append(t("chart_evidence.missing_insight", chart=cid))
    return "\n".join(lines)


def format_used_columns_for_codegen(evidence: list[dict] | None) -> str:
    """给 codegen 的"已生成 viz 段摘要"（8 个基座的 ## 上下文感知 一直在等这个）。

    ★ 这个字符串此前**没有任何代码产生过**：8 个 viz 基座都写着
      "如果上下文中提示【已生成 viz 段摘要】已使用了某个列，本段应优先选择不同的列"，
      而 codegen 实际只喂"最近 3 段完整源码"，靠 LLM 自己从源码反推已用列 ——
      而 min_charts=4，画第 4 张图时第 1 张已经滑出那个 3 段窗口。
      所以"避免重复"这条约束一直是空转的。
    """
    ev = [e for e in (evidence or []) if e.get("columns")]
    if not ev:
        return ""
    parts = [t("chart_evidence.used_item", chart=e.get('chart_id','?'), kind=e.get('chart_type','?'),
               columns=t("analysis.text.list_separator").join(e['columns'])) for e in ev]
    used = sorted({c for e in ev for c in e["columns"]})
    return (t("chart_evidence.used_heading")
            + "\n".join(parts)
            + t("chart_evidence.used_total", columns=t("analysis.text.list_separator").join(used)))
