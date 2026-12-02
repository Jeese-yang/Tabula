"""适配器协议 + 注册表（T05）。

引擎（编译 / 存储 / 检索 / 图谱）只认这个小接口；每个子系统各写一个适配器，
声明自己的决策点、签名字段、检索时怎么构造场景。设计稿 §5。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

MISSING = "_"


@runtime_checkable
class LessonAdapter(Protocol):
    intent: str
    decision_points: tuple[str, ...]

    def signature(self, event: dict) -> str:
        """事件 → 签名。确定性；字段缺失用 `_`，不跳过（保证签名稳定）。"""

    def scene_query(self, decision_point: str, state: dict) -> dict:
        """检索时：从当前任务 state 构造场景（T06 用）。"""


_REGISTRY: dict[str, LessonAdapter] = {}


def register(adapter: LessonAdapter) -> LessonAdapter:
    _REGISTRY[adapter.intent] = adapter
    return adapter


def get_adapter(intent: str | None) -> LessonAdapter | None:
    _ensure_builtin()
    return _REGISTRY.get(str(intent or ""))


def registered_intents() -> tuple[str, ...]:
    _ensure_builtin()
    return tuple(sorted(_REGISTRY))


_loaded = False


def _ensure_builtin() -> None:
    """内置适配器在首次查询时注册（避免包 import 时就拉起各子系统依赖）。"""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from .adapters import analysis, general, mining, script  # noqa: F401  T05 mining；T10 analysis / script；T13 general


def seg(v) -> str:
    """签名片段：空值 → `_`，去掉分隔符 `|` 防签名串位。"""
    s = str(v if v is not None else "").strip().replace("|", "/")
    return s or MISSING
