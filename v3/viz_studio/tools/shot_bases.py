"""给现有 8 个基座各画一张 4:3 海报（刀 1 demo）。

skill 没有数据源：按参考案例列名现造（与 dry_run 同一套猜类型）。
不跑 Playwright、不读用户表。一张图 = 这一类 chart。

仓库根：
    .venv/Scripts/python.exe -m v3.viz_studio.tools.shot_bases
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch, Rectangle
import numpy as np
import pandas as pd

from v3.agents.viz_bases import load_viz_bases
from v3._paths import get_base_dir, get_skills_dir
from v3.tools.skill_dry_run import _guess_kind, build_synthetic_xlsx, extract_referenced_columns
from v3.viz_studio.preview import preview_dir, preview_path, reference_code

_COLORS = ["#0F4D92", "#8BCF8B", "#B64342", "#42949E", "#9A4D8E", "#3775BA"]
_W, _H, _DPI = 9.6, 7.2, 100  # 960×720 4:3


def _cjk_font() -> str:
    names = {f.name for f in font_manager.fontManager.ttflist}
    for n in ("Microsoft YaHei", "SimHei", "Microsoft JhengHei",
              "Noto Sans CJK SC", "Source Han Sans SC"):
        if n in names:
            return n
    return "sans-serif"


def _style(ax) -> None:
    ax.set_facecolor("white")
    ax.figure.set_facecolor("white")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.tick_params(colors="#333", labelsize=11)


def _first_code_block(md: str) -> str:
    """取参考案例代码。判据与预览子图共用，见 preview.reference_code。"""
    return reference_code(md)


def _load_synth(name: str) -> pd.DataFrame:
    root = get_base_dir()
    md = (root / f"{name}.md").read_text(encoding="utf-8")
    cols = extract_referenced_columns(_first_code_block(md))
    # 海报至少要能画出一类图：缺列就补，不读用户表
    for extra in ("交易金额", "调单银行", "收付标志", "交易时间"):
        if extra not in cols:
            cols.append(extra)
    tmp = preview_dir() / f"_{name}_demo.xlsx"
    preview_dir().mkdir(parents=True, exist_ok=True)
    build_synthetic_xlsx(cols, str(tmp))
    df = pd.read_excel(tmp)
    try:
        tmp.unlink()
    except OSError:
        pass
    return df


def _save(fig, name: str) -> Path:
    out = preview_path(name)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=_DPI, facecolor="white")
    plt.close(fig)
    return out


def _fig():
    fig, ax = plt.subplots(figsize=(_W, _H), dpi=_DPI)
    _style(ax)
    return fig, ax


def _pick(df: pd.DataFrame, kind: str, skip: set[str] | None = None) -> str:
    skip = skip or set()
    cols = [str(c) for c in df.columns if str(c) not in skip]
    if kind == "number":
        nums = [c for c in cols if pd.api.types.is_numeric_dtype(df[c])]
        if nums:
            return nums[0]
    if kind == "time":
        times = [c for c in cols if pd.api.types.is_datetime64_any_dtype(df[c])
                 or _guess_kind(c) == "time"]
        if times:
            return times[0]
    named = [c for c in cols if _guess_kind(c) == kind]
    if named:
        return named[0]
    if kind == "category":
        cats = [c for c in cols if not pd.api.types.is_numeric_dtype(df[c])]
        if cats:
            return cats[0]
        # 只有一列分类时，第二维用占位分组，避免 groupby 两个相同列名
        dummy = "_分组"
        if dummy not in df.columns:
            df[dummy] = [f"组{i % 3}" for i in range(len(df))]
        return dummy
    return cols[0] if cols else "占位列"


def shot_category(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat, num = _pick(df, "category"), _pick(df, "number")
    g = df.groupby(cat)[num].sum().nlargest(8).sort_values()
    cmap = plt.cm.colors.LinearSegmentedColormap.from_list("n", ["#8BCF8B", "#0F4D92"])
    ax.barh(g.index.astype(str), g.values,
            color=[cmap(i / max(len(g) - 1, 1)) for i in range(len(g))])
    ax.set_xlabel(num)
    ax.set_title(f"{cat} {num}对比")
    _save(fig, "viz_category")


def shot_trend(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    tcol, num = _pick(df, "time"), _pick(df, "number")
    d = df.copy()
    d["_d"] = pd.to_datetime(d[tcol], errors="coerce")
    daily = d.dropna(subset=["_d"]).groupby(d["_d"].dt.date)[num].sum()
    ax.plot(range(len(daily)), daily.values, color="#0F4D92",
            marker="o", linewidth=2.5, markersize=4)
    ax.set_title(f"{num}按日趋势")
    ax.set_xlabel("日期")
    ax.set_ylabel(num)
    ax.yaxis.grid(True, color="#EFEFEF")
    ax.set_xticks([])
    _save(fig, "viz_trend")


def shot_distribution(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat, num = _pick(df, "category"), _pick(df, "number")
    g = df.groupby(cat)[num].sum()
    ax.pie(g.values, labels=g.index.astype(str), colors=_COLORS[: len(g)],
           wedgeprops=dict(width=0.45), startangle=90)
    ax.set_title(f"{cat}占比")
    _save(fig, "viz_distribution")


def shot_correlation(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    num = df.select_dtypes(include="number")
    num = num.loc[:, num.nunique() > 1]
    if num.shape[1] < 2:
        n = len(df)
        num = pd.DataFrame({
            "指标A": np.arange(n, dtype=float),
            "指标B": (np.arange(n) * 0.4 + 3).astype(float),
        })
    corr = num.corr()
    im = ax.imshow(corr, cmap="RdBu_r", vmin=-1, vmax=1, aspect="auto")
    ax.set_xticks(range(len(corr.columns)))
    ax.set_yticks(range(len(corr.columns)))
    ax.set_xticklabels(list(corr.columns), rotation=30, ha="right")
    ax.set_yticklabels(list(corr.columns))
    fig.colorbar(im, ax=ax, fraction=0.046)
    ax.set_title("数值列相关性热力图")
    _save(fig, "viz_correlation")


def shot_grouped_bar(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat = _pick(df, "category")
    cat2 = _pick(df, "category", skip={cat})
    num = _pick(df, "number")
    top = df.groupby(cat)[num].sum().nlargest(6).index
    sub = df[df[cat].isin(top)]
    pivot = sub.groupby([cat, cat2])[num].sum().unstack(fill_value=0)
    x = np.arange(len(pivot.index))
    width = 0.35
    cols = list(pivot.columns)[:2] or list(pivot.columns)
    if not cols:
        ax.set_title(f"{cat} × {cat2}")
        _save(fig, "viz_grouped_bar")
        return
    for i, col in enumerate(cols):
        ax.bar(x + (i - 0.5) * width, pivot[col].values, width,
               label=str(col), color=_COLORS[i])
    ax.set_xticks(x)
    ax.set_xticklabels([str(v) for v in pivot.index], rotation=20, ha="right")
    ax.legend()
    ax.set_title(f"{cat} × {cat2}")
    ax.yaxis.grid(True, color="#EFEFEF")
    _save(fig, "viz_grouped_bar")


def shot_boxplot(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat, num = _pick(df, "category"), _pick(df, "number")
    top = df[cat].value_counts().nlargest(6).index
    data = [df.loc[df[cat] == c, num].values for c in top]
    labels = [str(c) for c in top]
    try:
        bp = ax.boxplot(data, tick_labels=labels, patch_artist=True)
    except TypeError:
        bp = ax.boxplot(data, labels=labels, patch_artist=True)
    for i, box in enumerate(bp["boxes"]):
        box.set_facecolor(_COLORS[i % len(_COLORS)])
        box.set_alpha(0.7)
    ax.set_title(f"{cat} {num}分布")
    ax.yaxis.grid(True, color="#EFEFEF")
    plt.setp(ax.get_xticklabels(), rotation=20, ha="right")
    _save(fig, "viz_boxplot")


def shot_treemap(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat = _pick(df, "category")
    cat2 = _pick(df, "category", skip={cat})
    num = _pick(df, "number")
    agg = df.groupby([cat, cat2])[num].sum().reset_index()
    total = float(agg[num].sum()) or 1.0
    agg = agg[agg[num] >= total * 0.01]
    values = agg[num].clip(lower=1).tolist()
    labels = [f"{a}\n{b}" for a, b in zip(agg[cat], agg[cat2])]
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    n = max(len(values), 1)
    cols_n = max(1, int(np.ceil(np.sqrt(n))))
    rows_n = int(np.ceil(n / cols_n))
    cell_w, cell_h = 1 / cols_n, 1 / rows_n
    vmax = max(values) if values else 1
    cmap = plt.cm.colors.LinearSegmentedColormap.from_list(
        "t", ["#8BCF8B", "#3775BA", "#0F4D92"]
    )
    for i, (val, lab) in enumerate(zip(values, labels)):
        c, r = i % cols_n, i // cols_n
        w, h = cell_w * 0.96, cell_h * 0.96
        xx = c * cell_w + 0.02 * cell_w
        yy = 1 - (r + 1) * cell_h + 0.02 * cell_h
        ax.add_patch(Rectangle((xx, yy), w, h, facecolor=cmap(val / vmax),
                               edgecolor="white", linewidth=2))
        ax.text(xx + w / 2, yy + h / 2, lab, ha="center", va="center",
                color="white", fontsize=9)
    ax.set_title(f"{cat} / {cat2} 层级占比", pad=12)
    _save(fig, "viz_treemap")


def shot_sankey(df: pd.DataFrame) -> None:
    fig, ax = _fig()
    cat = _pick(df, "category")
    cat2 = _pick(df, "category", skip={cat})
    num = _pick(df, "number")
    flow = df.groupby([cat, cat2])[num].sum().nlargest(8)
    left = [str(i[0]) for i in flow.index]
    right = [str(i[1]) for i in flow.index]
    vals = flow.values.astype(float)
    left_u = list(dict.fromkeys(left))
    right_u = list(dict.fromkeys(right))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    def _ys(keys):
        n = max(len(keys), 1)
        return {k: 1 - (i + 0.5) / n for i, k in enumerate(keys)}

    ly, ry = _ys(left_u), _ys(right_u)
    vmax = max(vals) if len(vals) else 1
    for s, t, v in zip(left, right, vals):
        ax.annotate(
            "",
            xy=(0.78, ry[t]),
            xytext=(0.22, ly[s]),
            arrowprops=dict(
                arrowstyle="-",
                color="#0F4D92",
                alpha=0.35,
                linewidth=1.5 + 6 * (v / vmax),
            ),
        )
    for k, y in ly.items():
        ax.add_patch(FancyBboxPatch((0.02, y - 0.04), 0.18, 0.08,
                                    boxstyle="round,pad=0.01", facecolor="#0F4D92"))
        ax.text(0.11, y, k, ha="center", va="center", color="white", fontsize=9)
    for k, y in ry.items():
        ax.add_patch(FancyBboxPatch((0.80, y - 0.04), 0.18, 0.08,
                                    boxstyle="round,pad=0.01", facecolor="#42949E"))
        ax.text(0.89, y, k, ha="center", va="center", color="white", fontsize=9)
    ax.set_title(f"{cat} → {cat2}")
    _save(fig, "viz_sankey")


_SHOTS = {
    "viz_category": shot_category,
    "viz_trend": shot_trend,
    "viz_distribution": shot_distribution,
    "viz_correlation": shot_correlation,
    "viz_grouped_bar": shot_grouped_bar,
    "viz_boxplot": shot_boxplot,
    "viz_treemap": shot_treemap,
    "viz_sankey": shot_sankey,
}


def run(names: list[str] | None = None) -> list[str]:
    font = _cjk_font()
    plt.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    wanted = names or [b.name for b in load_viz_bases()]
    done: list[str] = []
    for name in wanted:
        fn = _SHOTS.get(name)
        if fn is None:
            print(f"  skip {name}（没有 demo 画法，刀 2 再拍）")
            continue
        df = _load_synth(name)
        fn(df)
        p = preview_path(name)
        kb = p.stat().st_size / 1024 if p.is_file() else 0
        print(f"  {name} → {p} ({kb:.0f} KB)")
        done.append(name)
    return done


if __name__ == "__main__":
    print(f"skills_dir={get_skills_dir()}")
    done = run()
    print(f"画了 {len(done)} 张")
    raise SystemExit(0 if done else 1)
