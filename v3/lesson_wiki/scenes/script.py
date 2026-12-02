"""script 场景特征：确定性分档（T04）。缺失记 `_`，档名定下不改。"""
from __future__ import annotations

MISSING = "_"

_DATE_DTYPES = ("datetime", "date")
_DATE_NAME_SUFFIXES = ("日期", "时间", "date", "time", "月份", "年月")


def sheet_bucket(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return MISSING
    if n <= 0:
        return MISSING
    return "1" if n == 1 else ("2-3" if n <= 3 else "4+")


def _col_info(profile: dict | None) -> dict[str, dict]:
    return {str(c["name"]): c for c in ((profile or {}).get("columns") or [])
            if isinstance(c, dict) and c.get("name")}


def _is_date(name: str, info: dict | None) -> bool:
    dtype = str((info or {}).get("dtype") or "").lower()
    if any(d in dtype for d in _DATE_DTYPES):
        return True
    low = name.lower()
    return any(low.endswith(s) for s in _DATE_NAME_SUFFIXES)


def scene_of(state: dict) -> dict:
    """涉及的列 = spec.required_columns（脚本真正要读的列），不是整张表。

    required_columns 为空时退回整张表的列：总比记 `_` 多一点信息，
    且"表里有 ID 列"本身就是需要注意 dtype 的信号。
    """
    from ...script_agents.id_columns import looks_like_id_column
    spec = state.get("script_spec") or {}
    shape = str(spec.get("output_shape") or "") or MISSING
    info = _col_info(state.get("data_profile"))
    cols = [str(c) for c in (spec.get("required_columns") or []) if c] or list(info)
    if not cols:
        has_id = has_date = MISSING
    else:
        has_id = "yes" if any(looks_like_id_column(c, info.get(c)) for c in cols) else "no"
        has_date = "yes" if any(_is_date(c, info.get(c)) for c in cols) else "no"
    return {
        "output_shape": shape,
        "sheet_bucket": sheet_bucket(len(state.get("sheet_candidates") or [])),
        "has_id": has_id,
        "has_date": has_date,
    }
