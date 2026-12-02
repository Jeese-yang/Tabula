"""预处理 skill 代码自测 —— 直接执行 ml_preprocessing.md 里的参考代码。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_predict._skill_selftest

为什么需要这个（这不是多余的测试）：
skill 的参考代码是 **markdown 里的文本**，平时只当提示词喂给 LLM，从不在本地执行。
于是往里加的代码（split_data.npz 落盘、泄露排行）是"写完就没验过"的状态 ——
一旦有 bug，训练时才在沙箱里炸，或者更糟：静默产出错误结果。
实测就抓到一个真 bug（分类泄露排行按 _mi.max() 归一化 → 最强特征恒为 1.0 → 每次
分类任务都误报标签泄露）。

本文件用真实测试数据（v3/docs_开发日志/*.xlsx）在本地跑那段代码，验证：
  1. 分类 / 回归两条路都能跑通
  2. split_data.npz 落盘且维度与 feature_cols 一致、内容确实是标准化后的
  3. 回归目标已标准化 + target_scaler 落盘
  4. 泄露排行：干净数据不误报、人为注入的泄露列能抓到
"""
from __future__ import annotations

import json
import os
import re
import tempfile

import numpy as np

_PASS, _FAIL = [], []

# 真实测试数据（与 docs_开发日志/gen_test_data.py 产出的一致）
_CLS_DATA = os.path.join("v3", "docs_开发日志", "test_classification.xlsx")
_REG_DATA = os.path.join("v3", "docs_开发日志", "test_regression.xlsx")
_NUM = ["数量", "单价", "客户年龄", "会员年限"]
_CAT = ["地区", "产品类别", "销售渠道"]


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _skill_code() -> str:
    """抽出 ml_preprocessing.md 的参考代码块。

    read_csv → read_excel：参考代码写的是 read_csv（注释里标了"或 pd.read_excel"），
    而实际管线固定喂 input.xlsx。这里替换以便本地跑真实 xlsx。
    """
    from v3.agents.skill_loader import load_skill_from_md
    md = load_skill_from_md("ml_preprocessing")   # 在 skills/ml/_shared/（10-21）
    m = re.search(r"```python\n(.*?)\n```", md, re.S)
    if not m:
        raise RuntimeError("ml_preprocessing.md 里找不到 python 代码块")
    return m.group(1).replace("pd.read_csv(DATA_PATH)", "pd.read_excel(DATA_PATH)")


def _run(code: str, task: str, data: str, target: str,
         num: list[str], cat: list[str]) -> str:
    """用与 build_config_header 一致的配置头执行 skill 代码，返回产物目录。"""
    tmp = tempfile.mkdtemp(prefix="skill_prep_")
    header = (
        f"DATA_PATH = r{data!r}\n"
        f"OUTPUT_DIR = r{tmp!r}\n"
        f"TASK_TYPE = {task!r}\n"
        f"TARGET_COLUMN = {target!r}\n"
        f"NUMERIC_FEATURES = {num!r}\n"
        f"CATEGORICAL_FEATURES = {cat!r}\n"
        f"VAL_SPLIT = 0.2\n"
        f"TEST_SPLIT = 0.15\n"
    )
    exec(compile(header + code, "ml_preprocessing_skill", "exec"), {})
    return tmp


def test_classification(code: str) -> None:
    print("\n[1] 分类预处理")
    try:
        d = _run(code, "binary_cls", _CLS_DATA, "是否高价值订单", _NUM, _CAT)
    except Exception as e:  # noqa: BLE001
        _check("分类代码可执行", False, f"{type(e).__name__}: {e}")
        return
    _check("分类代码可执行", True)

    files = set(os.listdir(d))
    for fn in ("scaler.pkl", "feature_cols.json", "label_map.json",
               "split_data.npz", "leakage_rank.json"):
        _check(f"落盘 {fn}", fn in files, str(sorted(files)))

    npz = np.load(os.path.join(d, "split_data.npz"))
    _check("npz 含四个数组",
           all(k in npz for k in ("X_train", "y_train", "X_val", "y_val")),
           str(sorted(npz.keys())))
    with open(os.path.join(d, "feature_cols.json"), encoding="utf-8") as f:
        fc = json.load(f)
    _check("npz 的 X 维度 == len(feature_cols)",
           npz["X_train"].shape[1] == len(fc),
           f"{npz['X_train'].shape[1]} vs {len(fc)}")
    # 冒烟测试直接把 X_val 喂给模型，所以它必须是【已标准化】的形态
    _check("npz 的 X 是标准化后的（均值≈0 标准差≈1）",
           abs(float(npz["X_train"].mean())) < 0.05
           and abs(float(npz["X_train"].std()) - 1.0) < 0.15,
           f"均值={npz['X_train'].mean():.4f} 标准差={npz['X_train'].std():.4f}")
    _check("分类标签是整数类别索引",
           np.issubdtype(npz["y_train"].dtype, np.integer),
           str(npz["y_train"].dtype))


def test_regression(code: str) -> None:
    print("\n[2] 回归预处理")
    try:
        d = _run(code, "regression", _REG_DATA, "销售额", _NUM, _CAT)
    except Exception as e:  # noqa: BLE001
        _check("回归代码可执行", False, f"{type(e).__name__}: {e}")
        return
    _check("回归代码可执行", True)

    files = set(os.listdir(d))
    _check("落盘 target_scaler.pkl（回归必须）", "target_scaler.pkl" in files,
           str(sorted(files)))
    _check("落盘 split_data.npz", "split_data.npz" in files, str(sorted(files)))

    npz = np.load(os.path.join(d, "split_data.npz"))
    # 目标未标准化会让 MSE 达数十亿、模型永远学不动（val_r2 恒为负）——历史踩过的坑
    _check("回归目标已标准化（y 均值≈0）",
           abs(float(npz["y_train"].mean())) < 0.05,
           f"y_train 均值={npz['y_train'].mean():.4f}")
    _check("回归目标是 float", np.issubdtype(npz["y_train"].dtype, np.floating),
           str(npz["y_train"].dtype))


def test_leakage_rank(code: str) -> None:
    """★ 泄露排行：干净数据不误报 + 真泄露能抓到。

    这条测的是实测抓到的那个 bug：按 _mi.max() 归一化会让最强特征恒为 1.0，
    于是每次分类任务都误报"标签泄露"，用户很快学会无视这个告警。
    正确做法是按标签熵 H(y) 归一（"该特征解释了标签信息量的百分之几"）。
    """
    print("\n[3] 泄露排行（误报 / 漏报 两头都要守住）")
    import pandas as pd

    d = _run(code, "binary_cls", _CLS_DATA, "是否高价值订单", _NUM, _CAT)
    with open(os.path.join(d, "leakage_rank.json"), encoding="utf-8") as f:
        rank = json.load(f)
    _check("排行按分数降序",
           all(rank[i]["score"] >= rank[i + 1]["score"] for i in range(len(rank) - 1)),
           str([r["score"] for r in rank[:5]]))
    suspects = [r["feature"] for r in rank if r["score"] > 0.95]
    _check("干净数据不误报泄露（>0.95 为空）", not suspects,
           f"误报了 {suspects}；最高分={rank[0]['score']}")

    # 人为注入一列 = 标签本身 → 必须被抓到
    df = pd.read_excel(_CLS_DATA)
    df["泄露列"] = df["是否高价值订单"]
    leak_path = os.path.join(tempfile.mkdtemp(prefix="leak_"), "leak.xlsx")
    df.to_excel(leak_path, index=False)

    d2 = _run(code, "binary_cls", leak_path, "是否高价值订单", _NUM + ["泄露列"], _CAT)
    with open(os.path.join(d2, "leakage_rank.json"), encoding="utf-8") as f:
        rank2 = json.load(f)
    suspects2 = [r["feature"] for r in rank2 if r["score"] > 0.95]
    _check("真泄露列被抓到（>0.95）", "泄露列" in suspects2,
           f"suspects={suspects2}, top={[(r['feature'], r['score']) for r in rank2[:3]]}")
    _check("泄露列排在第一位", rank2[0]["feature"] == "泄露列",
           str(rank2[0]))


def main() -> int:
    print("=" * 66)
    print("预处理 skill 代码自测（直接执行 ml_preprocessing.md 的参考代码）")
    print("=" * 66)

    for p in (_CLS_DATA, _REG_DATA):
        if not os.path.isfile(p):
            print(f"[SKIP] 缺测试数据 {p}（用 docs_开发日志/gen_test_data.py 生成）")
            return 0

    code = _skill_code()
    print(f"提取到参考代码 {len(code.splitlines())} 行")
    test_classification(code)
    test_regression(code)
    test_leakage_rank(code)

    print("\n" + "=" * 66)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 66)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
