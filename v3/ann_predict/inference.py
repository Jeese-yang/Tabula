"""推理内核 —— 确定性纯函数，不调 LLM、不进沙箱。

设计依据：README.md §四（资产包契约）、§六（冒烟测试）、§七（键名兜底）。

六个职责：
  derive_arch      从 state_dict 反演网络结构（保证 arch 与权重由构造一致）
  build_model      按 mlp_v1 契约重建 nn.Module
  load_bundle      加载全套推理资产
  align_features   新数据 → 模型输入矩阵（列对齐）
  predict          forward + 后处理（反标准化 / 标签反映射）
  smoke_test       交付前验证（一条验四件事，见 §六）

为什么不进沙箱：沙箱是为隔离"LLM 生成的不可信代码"；本文件是我们自己写的可信代码，
主进程已有 torch + sklearn。预测应当秒级同步返回（Excel 插件点一下就出结果）。
"""
from __future__ import annotations

from v3.infra.i18n import t

import json
import os
import pickle
import re

import numpy as np
from loguru import logger

from .config import predict_config
from .models import BUILDER_CONTRACT


# ============================================================
# 1. 从 state_dict 反演网络结构
# ============================================================

def _linear_entries(state_dict: dict) -> list[tuple[int, str, tuple]]:
    """抽出所有 Linear 层的权重 (模块索引, 键名, shape)，按模块索引升序。

    Linear 权重是 2D；BatchNorm 的 weight/bias/running_* 都是 1D，天然不会混淆。
    索引从键名 "net.0.weight" / "layers.4.weight" 里解析 —— 不依赖 dict 插入顺序，
    因为 torch.load 后的顺序理论上稳定但不该赖它。
    """
    out = []
    for key, tensor in state_dict.items():
        if not key.endswith(".weight"):
            continue
        shape = tuple(getattr(tensor, "shape", ()))
        if len(shape) != 2:
            continue      # 只要 2D（Linear）；BN 的 weight 是 1D
        m = re.search(r"\.(\d+)\.weight$", key)
        idx = int(m.group(1)) if m else len(out)
        out.append((idx, key, shape))
    out.sort(key=lambda t: t[0])
    return out


def derive_arch(state_dict: dict, activation: str = "relu",
                task_type: str = "") -> dict:
    """从 state_dict 反演 ModelArch。

    ★ 核心设计（README §四）：不从 training_plan 抄结构，而是从权重反演，这样
    arch 与权重【由构造保证一致】，不存在"plan 说 hidden=[128,64] 但生成代码实际
    写了 [128]"的漂移，也不怕 skill_fix 改写模板。

    反演规则：
      in_dim   = 第一个 2D 权重的 shape[1]
      out_dim  = 最后一个 2D 权重的 shape[0]
      hidden   = 中间各 2D 权重的 shape[0]
      use_bn   = 是否存在 *.running_mean 键
      has_dropout = 由相邻 Linear 的【索引步长】反推（见下）

    ★ has_dropout 为什么必须反演出来：nn.Sequential 里 Dropout 虽无参数，但【占一个
    索引位】。训练时带 dropout 是 Linear(0) BN(1) ReLU(2) Dropout(3) Linear(4)…，
    不带是 Linear(0) BN(1) ReLU(2) Linear(3)…。本地重建若漏掉 Dropout，net.4.weight
    就对不上 net.3.weight，strict 加载直接失败。
    步长关系：stride = 2(Linear+Act) + (1 if BN) + (1 if Dropout)
    所以 has_dropout = stride - 2 - (1 if use_bn) == 1。
    存 has_dropout(bool) 而非 dropout_p(float)：重建时用 nn.Dropout(0.0) 占位即可，
    索引对齐，p 值真的无所谓（eval() 下 Dropout 是恒等映射）。

    唯一不可反演项：activation（无参数）。只能取 training_plan['activation']，
    这是残留的漂移风险点，由 smoke_test 确定性检出。

    Raises:
        ValueError: state_dict 里找不到任何 Linear 权重（不是一个 MLP）
    """
    entries = _linear_entries(state_dict)
    if not entries:
        raise ValueError(t('predict.inference.no_d_weights_linear_layers_were_found'))

    in_dim = int(entries[0][2][1])
    out_dim = int(entries[-1][2][0])
    hidden = [int(shape[0]) for _, _, shape in entries[:-1]]
    use_bn = any(k.endswith("running_mean") for k in state_dict)

    # 索引步长反推 dropout（需至少两个 Linear 才有步长；无隐藏层时无所谓）
    has_dropout = False
    if len(entries) >= 2:
        stride = entries[1][0] - entries[0][0]
        extra = stride - 2 - (1 if use_bn else 0)
        has_dropout = extra >= 1
        if extra not in (0, 1):
            # 步长与 mlp_v1 契约不符 —— 模板可能已改结构（多了/少了模块）。
            # 不在这里抛错：仍按最接近的解释重建，让 smoke_test 用指标说话。
            logger.warning(
                f"derive_arch: Linear 索引步长 {stride} 与 mlp_v1 契约不符"
                f"（use_bn={use_bn} 时应为 {2 + (1 if use_bn else 0)} 或 "
                f"{3 + (1 if use_bn else 0)}），skill 模板可能已改结构，"
                f"按 has_dropout={has_dropout} 尝试重建，请关注冒烟测试结果")

    arch = {
        "builder_contract": BUILDER_CONTRACT,
        "in_dim": in_dim,
        "out_dim": out_dim,
        "hidden_layers": hidden,
        "activation": (activation or "relu").lower(),
        "use_batchnorm": use_bn,
        "has_dropout": has_dropout,
        "task_type": task_type,
        "derived_from": "state_dict",
        "state_dict_keys": list(state_dict.keys()),
    }
    logger.info(f"derive_arch: in={in_dim} hidden={hidden} out={out_dim} "
                f"bn={use_bn} dropout={has_dropout} act={arch['activation']}")
    return arch


def derive_arch_from_file(model_path: str, activation: str = "relu",
                          task_type: str = "") -> dict:
    """从 model.pth 文件反演 arch（便捷包装）。"""
    import torch
    sd = torch.load(model_path, map_location="cpu", weights_only=True)
    return derive_arch(sd, activation=activation, task_type=task_type)


# ============================================================
# 2. 按 mlp_v1 契约重建网络
# ============================================================

def build_model(arch: dict):
    """按 arch 重建 nn.Module。

    mlp_v1 契约（与 skills/ann_classification.md、ann_regression.md 模板一致）：
        for h in hidden: Linear → [BatchNorm1d] → Activation → [Dropout]
        末层：裸 Linear（分类无 softmax，CrossEntropyLoss 内含；回归无激活）

    Dropout 用 p=0.0 占位：只为对齐模块索引，eval() 下本就是恒等映射。
    """
    import torch.nn as nn

    contract = arch.get("builder_contract", BUILDER_CONTRACT)
    if contract != BUILDER_CONTRACT:
        # 显式版本号的意义：将来模板换形态就升 mlp_v2，旧模型仍按各自 contract 加载。
        # 现在只有 v1，遇到别的先警告再尽力而为，不静默错配。
        logger.warning(f"build_model: 未知 builder_contract={contract}，"
                       f"按 {BUILDER_CONTRACT} 尝试重建")

    act_name = (arch.get("activation") or "relu").lower()
    act_cls = {"relu": nn.ReLU, "tanh": nn.Tanh}.get(act_name)
    if act_cls is None:
        logger.warning(f"build_model: 未知激活 {act_name}，回退 ReLU")
        act_cls = nn.ReLU

    layers: list = []
    prev = int(arch["in_dim"])
    for h in arch.get("hidden_layers", []):
        h = int(h)
        layers.append(nn.Linear(prev, h))
        if arch.get("use_batchnorm"):
            layers.append(nn.BatchNorm1d(h))
        layers.append(act_cls())
        if arch.get("has_dropout"):
            layers.append(nn.Dropout(0.0))   # 仅占索引位，见 derive_arch 注释
        prev = h
    layers.append(nn.Linear(prev, int(arch["out_dim"])))

    class MLP(nn.Module):
        """成员名必须是 self.net —— 与 skill 模板的键名契约一致（README §七）。"""
        def __init__(self):
            super().__init__()
            self.net = nn.Sequential(*layers)

        def forward(self, x):
            return self.net(x)

    return MLP()


def _load_state_dict_tolerant(model, state_dict: dict) -> bool:
    """加载权重。返回是否走了位置重映射（True = 检出模板漂移）。

    主路径 strict=True。失败则按【顺序 + 形状】位置重映射（README §七）：
    builder 的第 i 个参数对应 state_dict 里第 i 个同形状参数。形状已由 derive_arch
    反演保证一致，所以位置映射必然成立。

    典型触发：LLM 生成的模型类把成员命名成 self.layers 而非 self.net，
    键名 layers.0.weight ≠ net.0.weight。
    """
    try:
        model.load_state_dict(state_dict, strict=True)
        return False
    except (RuntimeError, KeyError) as e:
        logger.warning(f"load_state_dict: strict 加载失败（{str(e)[:120]}），"
                       f"改用形状位置重映射")

    target_keys = list(model.state_dict().keys())
    src_items = list(state_dict.items())
    if len(target_keys) != len(src_items):
        raise RuntimeError(
            t('predict.inference.weight_count_mismatch_local_reconstruction_entries_vs', v1=len(target_keys), v2=len(src_items)))

    tgt_sd = model.state_dict()
    remapped = {}
    for tk, (sk, sv) in zip(target_keys, src_items):
        if tuple(tgt_sd[tk].shape) != tuple(sv.shape):
            raise RuntimeError(
                t('predict.inference.remapping_failed_and_have_incompatible_shapes', v1=tk, v2=tuple(tgt_sd[tk].shape), v3=sk, v4=tuple(sv.shape)))
        remapped[tk] = sv
    model.load_state_dict(remapped, strict=True)
    logger.info("load_state_dict: 位置重映射成功（请关注 skill 模板是否已漂移）")
    return True


# ============================================================
# 3. 加载全套推理资产
# ============================================================

# 10-21：线性 / 随机森林（sklearn 估计器，joblib 存）。和 ANN 共用预处理产物
# （scaler / target_scaler / feature_cols / label_map / split_data），只有模型文件和前向不同。
SKLEARN_MODEL_FILE = "model.joblib"


def _load_sklearn_bundle(d: str, task_type: str) -> dict:
    import joblib
    est = joblib.load(os.path.join(d, SKLEARN_MODEL_FILE))
    tt = task_type or ("multi_cls" if hasattr(est, "classes_") else "regression")
    arch = {
        "format": "sklearn", "estimator": type(est).__name__, "task_type": tt,
        "in_dim": int(getattr(est, "n_features_in_", 0) or 0),
        "out_dim": 1 if tt == "regression" else int(len(getattr(est, "classes_", []))),
    }
    return {
        "arch": arch, "model": est,
        "scaler": _load_pickle(os.path.join(d, "scaler.pkl")),
        "target_scaler": _load_pickle(os.path.join(d, "target_scaler.pkl")),
        "feature_cols": _load_json(os.path.join(d, "feature_cols.json")) or [],
        "label_map": _load_json(os.path.join(d, "label_map.json")),
        "remapped": False, "artifacts_dir": d,
    }


def load_bundle(artifacts_dir: str, activation: str = "relu",
                task_type: str = "") -> dict:
    """加载 output/{tid}/model/ 下的全套资产，返回 PredictBundle。

    model_arch.json 不存在时（老模型）就地从 model.pth 反演 —— 向后兼容，
    不必为了预测去重跑训练。

    Raises:
        FileNotFoundError: model.pth 缺失（无法推理）
    """
    d = artifacts_dir
    model_path = os.path.join(d, "model.pth")
    if not os.path.isfile(model_path) and os.path.isfile(os.path.join(d, SKLEARN_MODEL_FILE)):
        return _load_sklearn_bundle(d, task_type)
    cbm_path = os.path.join(d, "model.cbm")
    if not os.path.isfile(model_path) and os.path.isfile(cbm_path):
        from catboost import CatBoost
        model = CatBoost().load_model(cbm_path)
        classes = model.classes_
        labels = classes.tolist() if classes is not None else []
        task = ("binary_cls" if len(labels) == 2 else "multi_cls") if labels else "regression"
        if task_type and task != task_type:
            raise ValueError(f"CatBoost task_type: {task} != {task_type}")
        return {"arch": {"format": "catboost", "task_type": task,
                         "in_dim": len(model.feature_names_), "out_dim": len(labels) or 1},
                "model": model, "feature_cols": model.feature_names_,
                "label_map": dict(enumerate(labels)), "artifacts_dir": d}
    import torch
    if not os.path.isfile(model_path):
        raise FileNotFoundError(t('predict.inference.model_weights_do_not_exist', v1=model_path))

    state_dict = torch.load(model_path, map_location="cpu", weights_only=True)

    arch_path = os.path.join(d, "model_arch.json")
    if os.path.isfile(arch_path):
        with open(arch_path, "r", encoding="utf-8") as f:
            arch = json.load(f)
        # 调用方显式给了 activation/task_type 时优先（arch 里的可能是旧值）
        if activation:
            arch.setdefault("activation", activation)
        if task_type:
            arch.setdefault("task_type", task_type)
    else:
        logger.info(f"load_bundle: {arch_path} 不存在，就地从 state_dict 反演")
        arch = derive_arch(state_dict, activation=activation, task_type=task_type)

    model = build_model(arch)
    remapped = _load_state_dict_tolerant(model, state_dict)
    model.eval()          # ★ 关闭 Dropout / 固定 BN 的 running 统计，推理必须

    return {
        "arch": arch,
        "model": model,
        "scaler": _load_pickle(os.path.join(d, "scaler.pkl")),
        "target_scaler": _load_pickle(os.path.join(d, "target_scaler.pkl")),
        "feature_cols": _load_json(os.path.join(d, "feature_cols.json")) or [],
        "label_map": _load_json(os.path.join(d, "label_map.json")),
        "remapped": remapped,
        "artifacts_dir": d,
    }


def _load_pickle(path: str):
    """读 pickle，不存在返回 None（target_scaler 只有回归才有）。"""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            return pickle.load(f)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"load_bundle: 读取 {path} 失败: {e}")
        return None


def _load_json(path: str):
    """读 json，不存在返回 None。"""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"load_bundle: 读取 {path} 失败: {e}")
        return None


# ============================================================
# 4. 列对齐：新数据 → 模型输入矩阵
# ============================================================

def align_features(df, bundle: dict, record: dict) -> tuple[np.ndarray, dict]:
    """把新数据对齐成模型能吃的特征矩阵。返回 (X, 对齐报告)。

    确定性部分（本函数）：
      1. 按原始列名取数值列 + 类别列（缺列由 validate 提前拦，这里不重复报错）
      2. 数值列 to_numeric + 中位数填充；类别列 get_dummies
      3. reindex(feature_cols, fill_value=0) 对齐到训练时的列顺序与集合
      4. select_dtypes + nan_to_num 兜底，保证全数值无 NaN
      5. scaler.transform

    ★ reindex 是关键一步：训练时 get_dummies 展开出的类别取决于训练数据。新数据
    少某个类别 → 该 dummy 列补 0；多出训练时没见过的类别 → 该列被丢弃（validate
    已就此告警）。fill_value=0 语义上等于"这一行不属于该类别"，与 one-hot 一致。

    语义层面的同义列映射（"客户等级" vs "等级"）不在这里做 —— 那需要 LLM 判断 +
    用户确认，由上层 confirm_mapping 节点处理后把 df 改好再传进来。
    """
    import pandas as pd

    feature_cols = bundle["feature_cols"]
    num_cols = list(record.get("raw_numeric", []))
    cat_cols = list(record.get("raw_categorical", []))

    work = df.copy()
    filled: dict[str, float] = {}
    for col in num_cols:
        if col not in work.columns:
            continue
        s = pd.to_numeric(work[col], errors="coerce")
        if s.isna().any():
            # 用新数据自身的中位数填充。注：训练时用的是训练集中位数，这里拿不到
            # （scaler 只存均值/标准差，不存中位数）。差异会被标准化吸收大半，
            # 且 validate 已对缺失率异常升高告警。
            med = float(s.median()) if s.notna().any() else 0.0
            filled[col] = med
            s = s.fillna(med)
        work[col] = s.astype(np.float32)

    for col in cat_cols:
        if col in work.columns:
            work[col] = work[col].astype(str).fillna("__missing__")

    keep = [c for c in num_cols + cat_cols if c in work.columns]
    work = work[keep]
    if cat_cols:
        present_cat = [c for c in cat_cols if c in work.columns]
        if present_cat:
            work = pd.get_dummies(work, columns=present_cat, dummy_na=False)

    # 对齐到训练时的列集合与顺序
    before = set(work.columns)
    if feature_cols:
        work = work.reindex(columns=feature_cols, fill_value=0)
        dropped = sorted(before - set(feature_cols))
        added = sorted(set(feature_cols) - before)
    else:
        dropped, added = [], []
        logger.warning("align_features: feature_cols 为空，跳过 reindex（对齐可能不准）")

    # 全数值 + 无 NaN 兜底（与 ml_preprocessing 的铁律3同源）
    work = work.select_dtypes(include=["number", "bool"])
    X = np.nan_to_num(work.astype(np.float32).values, nan=0.0, posinf=0.0, neginf=0.0)

    scaler = bundle.get("scaler")
    if scaler is not None:
        expected = getattr(scaler, "n_features_in_", None)
        if expected is not None and X.shape[1] != expected:
            raise ValueError(
                t('predict.inference.feature_dimension_alignment_failed_got_columns_scaler', v1=X.shape[1], v2=expected))
        X = scaler.transform(X)

    in_dim = int(bundle["arch"]["in_dim"])
    if X.shape[1] != in_dim:
        raise ValueError(
            t('predict.inference.feature_dimension_alignment_failed_got_columns_model', v1=X.shape[1], v2=in_dim))

    return X.astype(np.float32), {
        "n_rows": int(X.shape[0]), "n_features": int(X.shape[1]),
        "dummy_filled": added, "dummy_dropped": dropped,
        "numeric_filled": filled,
    }


# ============================================================
# 5. 前向 + 后处理
# ============================================================

def forward(model, X: np.ndarray, batch_size: int = 4096) -> np.ndarray:
    """批量前向，返回原始输出 logits/预测值（numpy）。

    分批是为大表着想（几十万行一次性进显存/内存不划算）。
    torch.no_grad 必须 —— 否则建计算图，内存翻倍且无意义。
    """
    if not hasattr(model, "forward"):
        # sklearn 估计器（10-21）：分类返回各类概率（postprocess 走同一条 argmax / 置信度路径），回归返回预测值
        if X.shape[0] == 0:
            return np.zeros((0, 1), dtype=np.float32)
        if hasattr(model, "predict_proba"):
            return np.asarray(model.predict_proba(X), dtype=np.float64)
        return np.asarray(model.predict(X), dtype=np.float64).reshape(-1, 1)

    import torch

    if X.shape[0] == 0:
        return np.zeros((0, 1), dtype=np.float32)
    outs = []
    with torch.no_grad():
        for i in range(0, X.shape[0], batch_size):
            xb = torch.from_numpy(np.ascontiguousarray(X[i:i + batch_size]))
            outs.append(model(xb).cpu().numpy())
    return np.concatenate(outs, axis=0)


def postprocess(raw: np.ndarray, bundle: dict) -> dict:
    """把模型原始输出转成业务可读结果。

    分类：softmax → argmax → label_map 反映射成原始标签名，附各类概率与置信度。
    回归：target_scaler.inverse_transform 还原到原始量级（★ 不做的话预测值是
          标准化尺度上的数，业务上毫无意义 —— 与 ann_regression.md 的铁律同源）。
    """
    arch = bundle["arch"]
    task_type = arch.get("task_type", "")
    is_reg = task_type == "regression" or (arch.get("out_dim") == 1 and not task_type)

    if is_reg:
        y = raw.reshape(-1)
        ts = bundle.get("target_scaler")
        if ts is not None:
            y = ts.inverse_transform(y.reshape(-1, 1)).reshape(-1)
        return {"task": "regression", "values": y, "labels": None,
                "confidence": None, "proba": None}

    if arch.get("format") in ("sklearn", "catboost"):
        # sklearn 的 forward 已经是概率，不能再 softmax（再做一次会把置信度压平）
        proba = np.asarray(raw, dtype=np.float64)
    else:
        # 分类：数值稳定的 softmax（减最大值防 exp 溢出）
        z = raw - raw.max(axis=1, keepdims=True)
        e = np.exp(z)
        proba = e / e.sum(axis=1, keepdims=True)
    idx = proba.argmax(axis=1)
    conf = proba.max(axis=1)

    label_map = bundle.get("label_map") or {}
    # label_map 的键从 json 读出来是字符串（json 键只能是 string），要兼容两种
    names = [label_map.get(str(i), label_map.get(i, str(i))) for i in idx]
    class_names = [label_map.get(str(i), label_map.get(i, str(i)))
                   for i in range(proba.shape[1])]
    return {"task": "classification", "values": idx, "labels": names,
            "confidence": conf, "proba": proba, "class_names": class_names}


def predict(df, bundle: dict, record: dict) -> dict:
    """端到端预测：新数据 DataFrame → 结果字典。

    调用方（run_predict 节点 / POST /predict）应先跑 validate_input，
    本函数不重复校验，只在维度对不上时抛错。
    """
    if bundle["arch"].get("format") == "catboost":
        from ..ann_agents.catboost_input import apply_transform, prepare_features
        model = bundle["model"]
        cat_indices = set(model.get_cat_feature_indices())
        numeric = [name for i, name in enumerate(model.feature_names_) if i not in cat_indices]
        categorical = [name for i, name in enumerate(model.feature_names_) if i in cat_indices]
        schema = json.loads(model.get_metadata().get("ming_schema", "{}"))
        X = prepare_features(df, schema.get("numeric", numeric), schema.get("categorical", categorical))
        X = apply_transform(X, schema.get("transform")).loc[:, model.feature_names_]
        prediction_type = "RawFormulaVal" if bundle["arch"]["task_type"] == "regression" else "Probability"
        raw = np.asarray(model.predict(X, prediction_type=prediction_type))
        align_report = {"n_rows": len(X), "n_features": len(X.columns), "dummy_filled": [],
                        "dummy_dropped": [], "numeric_filled": []}
    else:
        X, align_report = align_features(df, bundle, record)
        raw = forward(bundle["model"], X)
    result = postprocess(raw, bundle)
    result["align"] = align_report
    result["remapped"] = bundle.get("remapped", False)
    return result


# ============================================================
# 6. 交付前冒烟测试（README §六）
# ============================================================

def _primary_metric(task_type: str) -> str:
    """主指标名：分类 f1_macro，回归 r2（与 outer_review 裁决口径一致）。"""
    return "r2" if task_type == "regression" else "f1_macro"


def smoke_test(artifacts_dir: str, activation: str = "relu",
               task_type: str = "") -> dict:
    """交付前推理冒烟测试。返回 SmokeTestResult。

    ★ 一条同时验证四件事（README §六）：
      1. arch 契约没漂移（含唯一残留风险点 activation —— 猜错则指标必崩）
      2. 模型真的可推理（load_state_dict 能成、forward 能跑）
      3. artifacts 三者同源 —— 正是反复踩过的那类坑（model.pth 被后续轮覆盖、
         metrics 与 verdict 不同源）
      4. scaler / target_scaler / label_map 配套正确

    做法：读 split_data.npz 的 val 集（训练时落盘的、已标准化的、模型实际吃进去的
    形态），本地 forward、重算主指标，与 metrics.json 的 val_metric_final 比对。
    同数据同模型的确定性推理，全对时应吻合到 ~1e-6。

    差异超 config.smoke_test_tolerance → passed=False → 报告标红且【不写注册表】。
    宁可不推荐，也不能推荐一个坏模型。

    任何异常都返回 passed=False（不抛），因为它是交付流程里的一个检查点，
    不该让检查本身的失败阻断交付。
    """
    tol = predict_config.smoke_test_tolerance
    base = {"passed": False, "reason": "", "metric_name": "", "recomputed": None,
            "reported": None, "diff": None, "tolerance": tol, "n_samples": 0,
            "load_strict": False, "remapped": False}

    npz_path = os.path.join(artifacts_dir, "split_data.npz")
    metrics_path = os.path.join(artifacts_dir, "metrics.json")
    if not os.path.isfile(npz_path):
        return {**base, "reason": t('predict.inference.missing_split_data_npz_local_inference_verification')}
    if not os.path.isfile(metrics_path):
        return {**base, "reason": t('predict.inference.missing_metrics_json_no_reference_for_comparison')}

    try:
        metrics = _load_json(metrics_path) or {}
        tt = task_type or metrics.get("task_type", "")
        metric_name = _primary_metric(tt)
        base["metric_name"] = metric_name

        bundle = load_bundle(artifacts_dir, activation=activation, task_type=tt)
        base["remapped"] = bundle["remapped"]
        base["load_strict"] = not bundle["remapped"]

        data = np.load(npz_path, allow_pickle=False)
        if "X_val" not in data or "y_val" not in data:
            return {**base, "reason": t('predict.inference.split_data_npz_is_missing_x_val')}
        X_val = np.asarray(data["X_val"], dtype=np.float32)
        y_val = np.asarray(data["y_val"])
        if X_val.shape[0] == 0:
            return {**base, "reason": t('predict.inference.the_validation_set_in_split_data_npz')}

        cap = predict_config.smoke_test_max_rows
        if cap and X_val.shape[0] > cap:
            # 截断会让指标与 metrics.json 不再逐位可比，只能宽松判断，故默认不截断
            logger.warning(f"smoke_test: val 集被截断到 {cap} 行，指标比对将不精确")
            X_val, y_val = X_val[:cap], y_val[:cap]
        base["n_samples"] = int(X_val.shape[0])

        # X_val 已是标准化后的形态（ml_preprocessing 落盘时就已 transform），
        # 所以这里【不能】再走 scaler.transform，直接喂给模型。
        raw = forward(bundle["model"], X_val)
        recomputed = _recompute_metric(raw, y_val, tt, bundle)
        reported = metrics.get("val_metric_final")
        if reported is None:
            reported = metrics.get(metric_name)

        base["recomputed"] = None if recomputed is None else round(float(recomputed), 6)
        base["reported"] = None if reported is None else round(float(reported), 6)

        if recomputed is None:
            return {**base, "reason": t('predict.inference.cannot_recompute_the_primary_metric_unexpected_data')}
        if reported is None:
            # 没有比对基准，但推理本身跑通了 —— 算通过并说明
            return {**base, "passed": True,
                    "reason": t('predict.inference.inference_succeeded_but_metrics_json_has_no', v1=metric_name, v2=recomputed)}

        diff = abs(float(recomputed) - float(reported))
        base["diff"] = round(diff, 6)
        if diff <= tol:
            reason = t('predict.inference.locally_recomputed_consistent_with_the_training_record', v1=metric_name, v2=recomputed, v3=reported)
            if bundle["remapped"]:
                reason += t('predict.inference.note_weight_keys_were_positionally_remapped_the')
            return {**base, "passed": True, "reason": reason}
        return {**base, "reason":
                t('predict.inference.locally_recomputed_differs_from_the_training_record', v1=metric_name, v2=recomputed, v3=reported, v4=diff, v5=tol)}
    except Exception as e:  # noqa: BLE001 — 检查点自身失败不该阻断交付
        logger.warning(f"smoke_test: 执行异常: {e}")
        return {**base, "reason": t('predict.inference.smoke_test_failed', v1=type(e).__name__, v2=e)}


def _recompute_metric(raw: np.ndarray, y_true: np.ndarray,
                      task_type: str, bundle: dict) -> float | None:
    """用与训练脚本相同的口径重算主指标。

    ★ 回归的关键：split_data.npz 里的 y_val 是【标准化后】的（ml_preprocessing
    对回归目标做了 target_scaler.transform），而 metrics.json 里的 r2 是在【原始
    量级】上算的（ann_regression.md 明确要求 inverse_transform 后再算）。
    所以比对前必须把预测值和真实值都反标准化，否则两个 r2 口径不同、必然不匹配。
    """
    from sklearn.metrics import f1_score, r2_score

    if task_type == "regression":
        pred = raw.reshape(-1).astype(np.float64)
        true = np.asarray(y_true).reshape(-1).astype(np.float64)
        ts = bundle.get("target_scaler")
        if ts is not None:
            pred = ts.inverse_transform(pred.reshape(-1, 1)).reshape(-1)
            true = ts.inverse_transform(true.reshape(-1, 1)).reshape(-1)
        if true.size == 0:
            return None
        return float(r2_score(true, pred))

    if raw.ndim != 2 or raw.shape[1] < 2:
        return None
    pred = raw.argmax(axis=1)
    true = np.asarray(y_true).reshape(-1).astype(np.int64)
    if true.size == 0:
        return None
    return float(f1_score(true, pred, average="macro", zero_division=0))
