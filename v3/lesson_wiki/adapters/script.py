"""script 适配器（T10）。

签名：`script|<dp>|<output_shape>|sheets:<档>|id:<有无>|date:<有无>|act:<category>`
场景分档来自 scenes/script.py（T04 定档）。

【旧记录（T04 之前的失败教训）没有 scene】
场景段全记 `_`（旧记录没存 spec / sheet 数，不猜）；动作按失败环节补 `fail:<stage>`
（static_review / sandbox_verify / script_review），与新写的失败教训同口径。
"""
from __future__ import annotations

from ..adapter import MISSING, register, seg
from ..scenes import script as SC


def scene_for_event(event: dict) -> dict:
    sc = event.get("scene")
    if isinstance(sc, dict) and sc:
        return sc
    return {"output_shape": MISSING, "sheet_bucket": MISSING, "has_id": MISSING, "has_date": MISSING}


def action_category(event: dict) -> str:
    act = event.get("action")
    if isinstance(act, dict) and act.get("category"):
        return str(act["category"])
    stage = str(event.get("stage") or "")
    return f"fail:{stage}" if stage else MISSING


class ScriptAdapter:
    intent = "script"
    decision_points = ("intake", "codegen", "review")

    def signature(self, event: dict) -> str:
        sc = scene_for_event(event)
        return "|".join([
            "script",
            seg(event.get("decision_point")),
            seg(sc.get("output_shape")),
            f"sheets:{seg(sc.get('sheet_bucket'))}",
            f"id:{seg(sc.get('has_id'))}",
            f"date:{seg(sc.get('has_date'))}",
            f"act:{seg(action_category(event))}",
        ])

    def scene_query(self, decision_point: str, state: dict) -> dict:
        return SC.scene_of(state)


ADAPTER = register(ScriptAdapter())
