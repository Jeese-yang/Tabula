"""通用助手适配器（T13，只接工具经验）。

签名：`general|tool_use|srv:<server>|tool:<tool>|err:<类别>`
检索：scene_query 只填 srv（tool / err 留 `_`）→ 结构匹配按服务召回。
  调用方对本次每个可用服务各查一次再合并（见 lesson_wiki/general.py）。
"""
from __future__ import annotations

from ..adapter import MISSING, register, seg


class GeneralAdapter:
    intent = "general"
    decision_points = ("tool_use",)

    def signature(self, event: dict) -> str:
        sc = event.get("scene") if isinstance(event.get("scene"), dict) else {}
        return "|".join([
            "general",
            seg(event.get("decision_point")),
            f"srv:{seg(sc.get('server'))}",
            f"tool:{seg(sc.get('tool'))}",
            f"err:{seg(sc.get('err'))}",
        ])

    def scene_query(self, decision_point: str, state: dict) -> dict:
        return {"server": (state or {}).get("server") or MISSING, "tool": MISSING, "err": MISSING}


ADAPTER = register(GeneralAdapter())
