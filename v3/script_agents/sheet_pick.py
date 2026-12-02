"""源 sheet 选择 —— 扫描 / 推荐 / 解析答复（确定性，不调 LLM）。

★ 为什么需要（2026-09-28）：前端上传的是用户当前打开工作簿的副本（SaveCopyAs），
  本子系统的产物又会被前端插回这个工作簿作为新 sheet。于是处理过几次之后，
  同一个文件里会有"原始数据 + 之前几次的结果"好几个 sheet。
  原先 data_profiler 只读第一个 sheet、脚本裸 read_excel 也只读第一个 ——
  用户想在上一次结果上接着处理时，拿到的却是对第一个 sheet 的处理，
  流程照样"成功"，只是处理错了表。这正是"流程成功了但产物是错的"那一类。

推荐顺序（第一个命中即用）：
  1. 用户原话里点名了某个 sheet → 直接用，**不中断**（不确定性为零，不该打扰）
  2. 工作簿的活动 sheet（SaveCopyAs 会保留"用户正在看哪一张"）
  3. 数据行最多的那张
只有一个有数据的 sheet 时也不中断。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

from loguru import logger

# 前端倒计时建议值（后端不计时，与 review_choice 同一约定：到点前端自己发 confirm）
AUTO_CONFIRM_SECONDS = 20


def scan_sheets(path: str) -> list[dict]:
    """列出每个可见 sheet 的行列数与表头。读失败返回空列表（调用方按单 sheet 处理）。

    返回 [{name, rows, cols, columns, active}]，顺序同工作簿。
    """
    import pandas as pd
    from openpyxl import load_workbook

    active, visible = "", None
    try:
        wb = load_workbook(path, read_only=True)
        try:
            active = wb.active.title if wb.active is not None else ""
            visible = [ws.title for ws in wb.worksheets
                       if getattr(ws, "sheet_state", "visible") == "visible"]
        finally:
            wb.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"scan_sheets: openpyxl 读工作簿失败（{e}），退回 pandas")

    try:
        frames = pd.read_excel(path, sheet_name=None, engine="openpyxl")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"scan_sheets: 读取 sheet 失败: {e}")
        return []

    # 隐藏 sheet 多是辅助表，不摆给用户选；全是隐藏的（罕见）就全列出来
    names = [n for n in frames if visible is None or n in visible] or list(frames)
    out = []
    for name in names:
        df = frames[name]
        out.append({
            "name": str(name),
            "rows": int(len(df)),
            "cols": int(len(df.columns)),
            "columns": [str(c) for c in df.columns][:12],
            "active": str(name) == active,
        })
    return out


def recommend_sheet(sheets: list[dict], user_text: str = "") -> tuple[str, str, bool]:
    """返回 (推荐的 sheet 名, 推荐理由, 是否需要问用户)。

    sheets 为空（读不出）→ ("", "", False)：调用方按默认第一个 sheet 走，不中断。
    """
    with_data = [s for s in sheets if s["rows"] > 0]
    if not with_data:
        return (sheets[0]["name"] if sheets else ""), "", False
    if len(with_data) == 1:
        return with_data[0]["name"], _t('script.sheet_pick.this_is_the_only_sheet_in_the_file_with'), False

    # 1. 用户点名。长名优先，避免"销售"抢走"销售明细"
    text = user_text or ""
    for s in sorted(with_data, key=lambda s: -len(s["name"])):
        if s["name"] and s["name"] in text:
            return s["name"], _t('script.sheet_pick.you_named_this_sheet_in_your_request'), False

    # 2. 活动 sheet
    for s in with_data:
        if s.get("active"):
            return s["name"], _t('script.sheet_pick.this_is_the_sheet_you_currently_have_open'), True

    # 3. 数据最多
    best = max(with_data, key=lambda s: s["rows"])
    return best["name"], _t('script.sheet_pick.this_sheet_has_the_most_data'), True


def build_pick_payload(sheets: list[dict], recommended: str, reason: str) -> dict:
    """interrupt 的 payload（kind=pick_sheet）。推荐项在第一个，其余按工作簿顺序。"""
    with_data = [s for s in sheets if s["rows"] > 0]
    ordered = ([s for s in with_data if s["name"] == recommended]
               + [s for s in with_data if s["name"] != recommended])
    options = [{
        "value": s["name"],
        "label": _t('script.sheet_pick.v_v_rows_v_columns', v1=s['name'], v2=s['rows'], v3=s['cols']),
        # ★ 只有推荐项带理由，其余为空串（同 review_choice 的约定：没评估过的不编理由）
        "reason": reason if s["name"] == recommended else "",
        "rows": s["rows"],
        "cols": s["cols"],
        "columns": s["columns"][:8],
    } for s in ordered]
    return {
        "kind": "pick_sheet",
        "question": (_t('script.sheet_pick.this_file_has_v_sheets_with_data_which_one', v1=len(options), v2=recommended, v3=reason)),
        "options": options,
        "recommended": recommended,
        "auto_confirm_seconds": AUTO_CONFIRM_SECONDS,
    }


def resolve_sheet_answer(answer, sheets: list[dict], recommended: str) -> str:
    """把 resume 答复归一成 sheet 名。认不出一律按推荐（不卡住、不报错）。

      {"action":"confirm"} / "confirm" / "" / None → 推荐项
      {"action":"pick","sheet":"X"}               → X（X 必须真实存在）
      "X"（裸字符串且是某个 sheet 名）              → X
    """
    names = {s["name"] for s in sheets}
    picked = ""
    if isinstance(answer, dict):
        if (answer.get("action") or "").lower() == "pick":
            picked = str(answer.get("sheet") or answer.get("value") or "").strip()
    elif isinstance(answer, str):
        picked = answer.strip()
    if picked in names:
        return picked
    if picked and picked.lower() != "confirm":
        logger.warning(f"pick_sheet: 答复里的 sheet {picked!r} 不存在，按推荐 {recommended!r}")
    return recommended
