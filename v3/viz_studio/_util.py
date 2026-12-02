"""插入端子系统内部工具。"""
from __future__ import annotations


def safe_stream_writer():
    try:
        from langgraph.config import get_stream_writer
        return get_stream_writer()
    except Exception:  # noqa: BLE001
        return lambda *_a, **_k: None
