"""预测子系统内部工具（对齐 ann_agents/_util.py）。"""
from __future__ import annotations


def safe_stream_writer():
    """返回一个可安全调用的 stream writer。

    在 LangGraph 运行上下文内返回真实 writer；在其外（如单测直接调用节点）
    返回 no-op，避免 get_stream_writer() 抛 "Called get_config outside of a
    runnable context"。支持本子系统"独立可跑可测"的目标。
    """
    try:
        from langgraph.config import get_stream_writer
        return get_stream_writer()
    except Exception:
        return lambda *a, **k: None
