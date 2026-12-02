"""确定性数据画像 — 纯 pandas，不依赖 LLM"""
import json
import pandas as pd
from loguru import logger


def profile_excel(file_path: str, sheet_name: str | None = None) -> dict:
    """
    读取 Excel 文件，提取结构化的数据画像。
    返回 dict，包含 schema、类型、空值率、样本数据等。

    sheet_name：画像哪个 sheet（默认第一个，行为与原先一致）。
    脚本子系统在用户选定 sheet 后按它重画像；active_sheet 反映实际画像的那张。
    """
    xl = pd.ExcelFile(file_path, engine="openpyxl")
    target = sheet_name if sheet_name in xl.sheet_names else xl.sheet_names[0]
    df = pd.read_excel(xl, sheet_name=target)

    columns_info = []
    for col in df.columns:
        series = df[col]
        info = {
            "name": str(col),
            "dtype": str(series.dtype),
            "null_count": int(series.isnull().sum()),
            "null_rate": round(float(series.isnull().mean()), 4),
            "unique_count": int(series.nunique()),
            "sample_values": [
                str(v)[:100] for v in series.dropna().head(5).tolist()
            ],
        }
        # 数值列补充统计
        if pd.api.types.is_numeric_dtype(series):
            desc = series.describe()
            info.update({
                "min": _safe_num(desc.get("min")),
                "max": _safe_num(desc.get("max")),
                "mean": _safe_num(desc.get("mean")),
                "std": _safe_num(desc.get("std")),
            })
        # 日期列补充范围
        elif pd.api.types.is_datetime64_any_dtype(series):
            non_null = series.dropna()
            if len(non_null) > 0:
                info.update({
                    "min": str(non_null.min()),
                    "max": str(non_null.max()),
                })
        # 低基数分类列列出所有值
        elif info["unique_count"] <= 20:
            info["categories"] = [str(v) for v in series.dropna().unique().tolist()]

        columns_info.append(info)

    profile = {
        "file_name": file_path.split("/")[-1].split("\\")[-1],
        "sheet_names": xl.sheet_names,
        "active_sheet": target,
        "row_count": len(df),
        "column_count": len(df.columns),
        "columns": columns_info,
        "sample_rows": json.loads(
            df.head(5).to_json(orient="records", force_ascii=False, default_handler=str)
        ),
    }
    logger.info(f"数据画像完成: {profile['row_count']}行 x {profile['column_count']}列")
    return profile


def _safe_num(val) -> float | None:
    """安全转换数值，处理 NaN"""
    if val is None or pd.isna(val):
        return None
    return round(float(val), 4)
