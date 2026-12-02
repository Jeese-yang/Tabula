"""生成海报演示表 `{SKILLS_DIR}/previews/_demo.xlsx`。

为什么需要它（2026-09-21 真机）：
  海报此前一律用 `skill_dry_run.build_synthetic_xlsx` 按参考案例列名现造。
  对写死列名的基座够用，但两类基座会拍出没法看的图：
    ① `viz_correlation` 用 `select_dtypes(include='number')` **自动筛列**、
       一个列名都不写死 —— 兜底列表只给了 1 个数值列，
       `corr()` 成了 1×1 矩阵：热力图只有一个格子、值恒为 1。
       用户看到的就是"为什么关系图选了两个同列"。
    ② 机械造数（`(i*37)%500-120`）让列间相关性是人造规律，
       热力图会画出假的强相关 —— 比难看更糟，它是错的。

  所以单独造一份**形状够、相关性真**的演示表：
    3 个数值列（强正相关 / 弱相关 / 负相关各一对）
    + 1 个小一个数量级的比率（柱线复合的副轴；和销售额不是同量级）
    + 1 个目标列（子弹图的目标；与销售额同量级，按渠道给定额）
    + 2 个低基数分类列（够分组柱、树图、桑基两层）
    + 1 个时间列（够趋势）
  雷达要 ≥3 个数值列，这份表已经够。瀑布用销售区域当构成项。

★ 仍然只是演示数据：它不是用户的表，也不该被分析链路读到。
  只给海报用（`preview_agents` 在解析不出列名时取它）。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.viz_studio.tools.gen_demo_xlsx
"""
from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pandas as pd

from v3._paths import get_skills_dir
from v3.viz_studio.preview import demo_xlsx_path

# 固定种子：同一份演示表每次生成都一样，海报不会因为重拍而漂移
_SEED = 920
_N = 120

# 低基数（2-10）才画得好看：分类对比、分组柱、树图都按这个基数设计
_REGIONS = ["华东", "华北", "华南", "西南", "华中"]
_REGION_W = [0.30, 0.24, 0.20, 0.14, 0.12]
_CHANNELS = ["线上", "门店", "分销"]
_CHANNEL_W = [0.48, 0.34, 0.18]

_REGION_MULT = {"华东": 1.30, "华北": 1.15, "华南": 1.05, "西南": 0.82, "华中": 0.90}
_CHANNEL_MULT = {"线上": 1.20, "门店": 1.00, "分销": 0.78}
_CHANNEL_TARGET = {"线上": 32000.0, "门店": 26000.0, "分销": 18000.0}


def build_demo_frame() -> pd.DataFrame:
    random.seed(_SEED)
    rng = np.random.default_rng(_SEED)

    regions = random.choices(_REGIONS, weights=_REGION_W, k=_N)
    channels = random.choices(_CHANNELS, weights=_CHANNEL_W, k=_N)
    dates = pd.date_range("2025-01-01", periods=_N, freq="D")

    sales, cost, satisfaction, margin, target = [], [], [], [], []
    for r, c in zip(regions, channels):
        base = 26000 * _REGION_MULT[r] * _CHANNEL_MULT[c]
        # 对数正态 → 有长尾，柱状/箱线图才有分布形态可看
        amt = float(rng.lognormal(mean=np.log(base), sigma=0.42))
        sales.append(round(amt, 2))
        # ★ 中等正相关（目标 ~0.7），**不要接近 1**：
        #   只按比例缩放会得到 r=0.99，热力图上是两个几乎纯色的格子，
        #   看不出层次、也不像真实数据。所以叠一份与 amt 无关的独立项。
        this_cost = amt * 0.55 + float(rng.lognormal(np.log(base * 0.45), 0.5))
        cost.append(round(this_cost, 2))
        # ★ 负相关：单价越高满意度略低 + 较大噪声 → 浅色格子。
        #   三列凑出"强正 / 弱 / 负"三种，热力图才有信息量。
        satisfaction.append(round(
            float(np.clip(9.4 - amt / base * 1.1 + rng.normal(0, 0.55), 1.0, 10.0)), 2))
        # 毛利率是百分数，和销售额差一个数量级以上。柱线复合才会把线挂到副轴；
        # 同量级的两列叠在一起，线会被柱淹没，海报上看不出「复合」。
        # 噪声要够：按成本比例反推会和销售额共线，热力图的「有层次」断言会红。
        margin.append(round(float(np.clip(
            28 + (amt / base - 1) * 12 + rng.normal(0, 6), 3.0, 60.0)), 2))
        target.append(_CHANNEL_TARGET[c])

    return pd.DataFrame({
        "订单日期": dates,
        "销售区域": regions,
        "销售渠道": channels,
        "销售额": sales,
        "成本": cost,
        "满意度评分": satisfaction,
        "毛利率": margin,
        "销售目标": target,
    })


def write_demo_xlsx() -> Path:
    out = demo_xlsx_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    build_demo_frame().to_excel(out, index=False, engine="openpyxl")
    return out


if __name__ == "__main__":
    print(f"skills_dir={get_skills_dir()}")
    df = build_demo_frame()
    p = write_demo_xlsx()
    num = df.select_dtypes(include="number")
    print(f"写入 {p}（{len(df)} 行 × {len(df.columns)} 列，{p.stat().st_size / 1024:.0f} KB）")
    print(f"数值列 {list(num.columns)} → 热力图 {num.shape[1]}×{num.shape[1]}")
    print("相关系数：")
    print(num.corr().round(2).to_string())
