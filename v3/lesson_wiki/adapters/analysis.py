"""analysis 适配器（T10）。

签名：`analysis|<dp>|<诉求类别>|time:<有无>|cat:<档>|mea:<档>|id:<档>|act:<category>`
场景分档全部来自 scenes/analysis.py（T03 定档，档名不改）；分析深度只进 scene、不进签名。

【旧记录（chart_unrealizable，T10 之前写的）没有 scene】
只有 table_shape（列名，无 dtype），列角色判不出来 → 列相关段记 `_`（不知道 ≠ 没有）；
诉求类别按原话关键词规则照算（user_intent 字段存的就是原话）。
动作按 chart_type 补 `chart:<type>`，与新写的 unrealizable 事件同口径，新旧能落到同一签名。
"""
from __future__ import annotations

from ..adapter import MISSING, register, seg
from ..scenes import analysis as SC


def legacy_scene(event: dict) -> dict:
    return {"has_time": MISSING, "cat_bucket": MISSING, "num_bucket": MISSING,
            "id_bucket": MISSING, "intent_cat": SC.intent_category(event.get("user_intent", "")),
            "depth": MISSING}


def scene_for_event(event: dict) -> dict:
    sc = event.get("scene")
    return sc if isinstance(sc, dict) and sc else legacy_scene(event)


def action_category(event: dict) -> str:
    act = event.get("action")
    if isinstance(act, dict) and act.get("category"):
        return str(act["category"])
    if event.get("stage") == "chart_unrealizable" and event.get("chart_type"):
        return f"chart:{event['chart_type']}"
    return MISSING


class AnalysisAdapter:
    intent = "analysis"
    decision_points = ("planning", "ui_design", "codegen", "review")

    def signature(self, event: dict) -> str:
        sc = scene_for_event(event)
        return "|".join([
            "analysis",
            seg(event.get("decision_point")),
            seg(sc.get("intent_cat")),
            f"time:{seg(sc.get('has_time'))}",
            f"cat:{seg(sc.get('cat_bucket'))}",
            f"mea:{seg(sc.get('num_bucket'))}",
            f"id:{seg(sc.get('id_bucket'))}",
            f"act:{seg(action_category(event))}",
        ])

    def scene_query(self, decision_point: str, state: dict) -> dict:
        return SC.scene_of(state)


ADAPTER = register(AnalysisAdapter())
