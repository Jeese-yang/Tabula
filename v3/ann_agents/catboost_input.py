"""Build CatBoost's raw feature frame from the feature lists in the model record.

The sandbox trainer and local predictor must apply the same transformation.
This module has no sandbox, LLM or CatBoost runtime dependency.
"""
from __future__ import annotations

import math
from numbers import Integral, Real

import pandas as pd


def read_workbook(path):
    """Preserve text category codes and literal 'NA' while keeping blank cells missing."""
    return pd.read_excel(path, dtype=object, keep_default_na=False, na_values=[""]).infer_objects()


def _category(value: object) -> str:
    if pd.isna(value):
        return "missing:"
    # Excel can return numeric category codes as floats when a column has blanks.
    if isinstance(value, Integral) and not isinstance(value, bool):
        value = int(value)
    elif isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value) and float(value).is_integer():
        value = int(value)
    return f"value:{value}"


def prepare_features(frame: pd.DataFrame, numeric: list[str], categorical: list[str]) -> pd.DataFrame:
    """Project a raw workbook onto the ordered training schema, preserving row identity."""
    columns = numeric + categorical
    if not columns or len(columns) != len(set(columns)):
        raise ValueError("Invalid CatBoost feature schema")
    result = frame.loc[:, columns].copy()
    if result.columns.has_duplicates:
        raise ValueError("Ambiguous CatBoost input columns")
    for column in numeric:
        result[column] = pd.to_numeric(result[column], errors="raise").astype("float64")
    for column in categorical:
        result[column] = result[column].astype(object).map(_category)
    return result


def apply_transform(features, transform):
    if not transform:
        return features
    result = features.copy()
    name = transform["output"]
    if name in result.columns:
        raise ValueError(f"Duplicate derived column {name}")
    left = result[transform["left"]]
    right = result[transform["right"]]
    if transform.get("operation") == "category_pair":
        result[name] = left.str.len().astype(str) + ":" + left + right
    else:
        result[name] = left.div(right.where(right.ne(0)))
    return result
