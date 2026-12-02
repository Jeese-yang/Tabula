# ML 数据预处理 Skill

## 描述
为 ANN 训练准备数据：类别特征编码、数值特征标准化、缺失值处理、标签编码。**核心铁律：先划分训练/验证集，再用训练集统计量做 fit，杜绝数据泄露。**

## 何时使用
洞察判定 `needs_preprocessing=True`（有类别列 / 有缺失 / 数值量纲差异大）时，在训练代码之前生成预处理代码。

## 参考案例

```python
import pandas as pd
import numpy as np
import pickle
import json
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler, LabelEncoder

# 说明：回归目标(y)必须标准化。销售额/价格等目标常是几万量级，不标准化会让 MSE
# loss 高达数十亿、梯度巨大而 lr 相对太小，模型永远学不动(val_r2 恒为负)。
# 分类标签(类别索引)不标准化。

# 1. 读数据（列名必须来自真实数据）
df = pd.read_csv(DATA_PATH)  # 或 pd.read_excel
target_col = TARGET_COLUMN            # 洞察给出的真实标签列名
numeric_features = NUMERIC_FEATURES   # 洞察给出的数值特征列
categorical_features = CATEGORICAL_FEATURES  # 洞察给出的类别特征列

# 1.5 关键：只保留洞察选定的特征列 + 标签列，丢弃其余列（如订单号/ID/身份证号等
#     高基数无意义列）。洞察已把这些列排除在 NUMERIC_FEATURES/CATEGORICAL_FEATURES 之外，
#     若这里仍用“所有列除标签”当特征，未编码的字符串 ID 列会混进特征矩阵，
#     astype(float) 会抛 “could not convert string to float: 'ORD...'”。
df = df[numeric_features + categorical_features + [target_col]]

# 1.6 关键：丢弃标签列为空的行。标签的缺失绝不能用中位数/众数填充（那等于伪造监督
#     信号），必须整行删除。否则回归 y 带 NaN、分类标签含 NaN，训练时 sklearn 的
#     r2_score/mean_squared_error 会抛 “ValueError: Input contains NaN”。
df = df.dropna(subset=[target_col]).reset_index(drop=True)

# 2. 缺失值处理（数值填中位数，类别填众数）—— 在 split 前做纯行级填充是安全的
for col in numeric_features:
    if df[col].isnull().any():
        df[col] = df[col].fillna(df[col].median())
for col in categorical_features:
    if df[col].isnull().any():
        df[col] = df[col].fillna(df[col].mode()[0])

# 3. 类别特征编码（one-hot）—— 否则字符串无法进 Linear，astype(float) 会崩
#    用 get_dummies 后列会膨胀，记录最终列顺序供预测阶段对齐
if categorical_features:
    df = pd.get_dummies(df, columns=categorical_features, dummy_na=False)

# 4. 标签编码
#    分类：LabelEncoder → int64 类别索引（CrossEntropyLoss 要求）
#    回归：保持 float，不编码
if TASK_TYPE in ("binary_cls", "multi_cls"):
    label_encoder = LabelEncoder()
    y = label_encoder.fit_transform(df[target_col]).astype(np.int64)
    label_map = {int(i): str(c) for i, c in enumerate(label_encoder.classes_)}
else:  # regression
    y = df[target_col].astype(np.float32).values
    label_map = None

# 5. 拆特征矩阵（编码后的全部特征列，排除标签）
#    最后防线：即便洞察漏筛，这里也强制只保留数值型列。datetime/未编码 object 等
#    非数值列若混入，X.astype(np.float32) 会抛 "Cannot cast DatetimeArray to float32"。
#    get_dummies 已把类别列转成 0/1 数值列，此处 select_dtypes 只留 number/bool 即安全。
_feat_df = df.drop(columns=[target_col])
_dropped = [c for c in _feat_df.columns
            if not (pd.api.types.is_numeric_dtype(_feat_df[c]) or pd.api.types.is_bool_dtype(_feat_df[c]))]
if _dropped:
    print(f"警告：丢弃 {len(_dropped)} 个非数值列（datetime/未编码等，无法进网络）：{_dropped}")
_feat_df = _feat_df.select_dtypes(include=["number", "bool"])
feature_cols = list(_feat_df.columns)
X = _feat_df.astype(np.float32).values

# 6. 三分：先切出 held-out test（永不参与优化选择，只在末尾对交付模型测一次=无偏泛化估计），
#    再从剩余切 train/val。分类全程 stratify 保证 test/val 都含正类（小数据关键）。
_strat = y if TASK_TYPE != "regression" else None
if TEST_SPLIT and TEST_SPLIT > 0:
    X_rest, X_test, y_rest, y_test = train_test_split(
        X, y, test_size=TEST_SPLIT, random_state=0, stratify=_strat,
    )
    _strat_rest = y_rest if TASK_TYPE != "regression" else None
    # val 占比按剩余重新归一，使 val 相对原始总量仍约为 VAL_SPLIT
    _val_rel = min(0.9, VAL_SPLIT / (1.0 - TEST_SPLIT))
    X_train, X_val, y_train, y_val = train_test_split(
        X_rest, y_rest, test_size=_val_rel, random_state=0, stratify=_strat_rest,
    )
else:  # 关闭 test（TEST_SPLIT=0）：退回二分，X_test 置空
    X_train, X_val, y_train, y_val = train_test_split(
        X, y, test_size=VAL_SPLIT, random_state=0, stratify=_strat,
    )
    X_test, y_test = X[:0], y[:0]

# 7. StandardScaler 只在训练集 fit，val/test 都只 transform（test 也算特征泄露源，必须只 transform）
scaler = StandardScaler()
X_train = scaler.fit_transform(X_train)   # 只 fit 训练集
X_val = scaler.transform(X_val)           # 验证集只 transform，不 fit
if len(X_test) > 0:
    X_test = scaler.transform(X_test)     # 测试集只 transform，不 fit

# 7.5 回归目标标准化（关键！）—— 只 fit 训练集，落盘 target_scaler 供训练脚本反标准化。
#      不标准化会让大量级目标(如销售额)的 MSE loss 达数十亿、模型学不动(val_r2 恒负)。
#      分类不做（y 是类别索引）。y_train/y_val 标准化后仍是训练脚本直接用的标签。
target_scaler = None
if TASK_TYPE == "regression":
    target_scaler = StandardScaler()
    y_train = target_scaler.fit_transform(y_train.reshape(-1, 1)).ravel().astype(np.float32)
    y_val = target_scaler.transform(y_val.reshape(-1, 1)).ravel().astype(np.float32)
    if len(y_test) > 0:
        y_test = target_scaler.transform(y_test.reshape(-1, 1)).ravel().astype(np.float32)

# 8. 落盘供训练/预测复用（缺一不可）
with open(f"{OUTPUT_DIR}/scaler.pkl", "wb") as f:
    pickle.dump(scaler, f)
with open(f"{OUTPUT_DIR}/feature_cols.json", "w", encoding="utf-8") as f:
    json.dump(feature_cols, f, ensure_ascii=False)
if label_map is not None:
    with open(f"{OUTPUT_DIR}/label_map.json", "w", encoding="utf-8") as f:
        json.dump(label_map, f, ensure_ascii=False)
# 回归目标 scaler 落盘：训练脚本算 r2/rmse 前必须用它把预测值/真实值反标准化回原始量级
if target_scaler is not None:
    with open(f"{OUTPUT_DIR}/target_scaler.pkl", "wb") as f:
        pickle.dump(target_scaler, f)

# 8.5 落盘切分后的数组（供交付前的本地推理复核与基线对比，缺它这两项验证做不了）
#     存的就是模型实际吃进去的形态（已标准化）。行数设上限防文件过大。
_MAX_DUMP = 20000
np.savez_compressed(
    f"{OUTPUT_DIR}/split_data.npz",
    X_train=X_train[:_MAX_DUMP].astype(np.float32),
    y_train=y_train[:_MAX_DUMP],
    X_val=X_val[:_MAX_DUMP].astype(np.float32),
    y_val=y_val[:_MAX_DUMP],
)

# 8.6 单变量泄露排行（数值兜底，只告警不剔除）：算每个特征与目标的关联度。
#     >0.95 极可能是标签泄露（如"订单状态_已退款"直接透露了"是否退款"）。
#     不自动剔除——那会误伤真实强特征；交由评审与报告提示人来判断。
try:
    from sklearn.feature_selection import mutual_info_classif
    if TASK_TYPE == "regression":
        _corr = np.abs(np.array([
            np.corrcoef(X_train[:, i], y_train)[0, 1] if np.std(X_train[:, i]) > 1e-12 else 0.0
            for i in range(X_train.shape[1])
        ]))
        _corr = np.nan_to_num(_corr)
    else:
        # 用【标签熵 H(y)】归一化，不能用 _mi.max()！按最大值归一会让最强特征恒等于 1.0、
        # 必然触发 >0.95 告警 —— 每次分类任务都误报"标签泄露"，用户很快就学会无视它。
        # 除以 H(y) 的含义是"该特征解释了标签信息量的百分之几"：完全决定标签时 MI=H(y)、
        # 比值=1.0，这才是真泄露的信号。
        _mi = mutual_info_classif(X_train, y_train, random_state=0)
        _, _cnt = np.unique(y_train, return_counts=True)
        _p = _cnt / _cnt.sum()
        _hy = float(-(_p * np.log(_p)).sum())      # 自然对数，与 sklearn 的 MI 同单位(nats)
        _corr = _mi / (_hy + 1e-12) if _hy > 1e-12 else np.zeros_like(_mi)
        _corr = np.clip(np.nan_to_num(_corr), 0.0, 1.0)   # MI 估计有噪声，可能略超 H(y)
    _rank = sorted(zip(feature_cols, _corr.tolist()), key=lambda t: -t[1])
    with open(f"{OUTPUT_DIR}/leakage_rank.json", "w", encoding="utf-8") as f:
        json.dump([{"feature": c, "score": round(float(s), 4)} for c, s in _rank],
                  f, ensure_ascii=False)
    _suspects = [c for c, s in _rank if s > 0.95]
    if _suspects:
        print(f"警告：以下特征与目标关联度极高（>0.95），疑似标签泄露：{_suspects[:5]}")
except Exception as _e:
    print(f"提示：泄露排行计算跳过（{_e}）")

print(f"预处理完成：训练 {X_train.shape}, 验证 {X_val.shape}, 测试 {X_test.shape}, 输入维度 {X_train.shape[1]}")
print(f"类别特征已编码，特征列数 {len(feature_cols)}")
if TASK_TYPE == "regression":
    print("回归目标已标准化，target_scaler.pkl 已落盘（训练脚本需反标准化后算指标）")
```

## 约束条件

- **输出语言**：本 Skill 新写的说明、结论及生成产物中的展示文案使用中文。原始列名、数据值、文件名，以及输出契约规定的标识符、固定值和格式保持原样。
- **必须先按洞察选定的特征裁剪 df**：读数据后立刻 `df = df[numeric_features + categorical_features + [target_col]]`，丢弃订单号/ID/身份证号等未被选中的高基数列。绝不能用“所有原始列除标签”当特征——未编码的字符串 ID 列会让 `astype(float)` 崩（`could not convert string to float`）。
- **必须丢弃标签列为空的行**：`df = df.dropna(subset=[target_col])`。标签缺失绝不能填充（伪造监督信号），只能删行。漏掉会让 y 带 NaN，训练时 sklearn 指标抛 `Input contains NaN`。此外 one-hot / 标准化后仍要确保 X 无 NaN（`np.nan_to_num` 兜底或检查特征填充是否覆盖全部特征列）。
- **先 `train_test_split` 再 `fit`**：scaler / 任何统计量只能在训练集上 fit，验证集/测试集只 transform。这是最重要的铁律。
- **三分 train/val/test**：`TEST_SPLIT>0` 时先切出 held-out test（只在训练末尾对交付模型评估一次，不参与任何优化选择），再从剩余切 train/val。分类三分全程 `stratify` 保证 test/val 都含正类。必须产出 `X_test/y_test`（可为空数组当 TEST_SPLIT=0）供训练脚本末尾无偏评估。test 与 val 一样只 `scaler.transform`，回归的 y_test 也只 `target_scaler.transform`。
- **类别特征必须编码**：字符串列直接 `astype(float)` 会崩，且直接进 Linear 无意义。用 `pd.get_dummies` 或 LabelEncoder。
- 分类标签用 LabelEncoder 转 int64 类别索引（不是 one-hot，CrossEntropyLoss 要索引）。
- **回归标签必须标准化**：`target_scaler = StandardScaler()`，只 `fit` 训练集 y、验证集只 `transform`，并落盘 `target_scaler.pkl`。销售额/价格等大量级目标不标准化会让 MSE loss 达数十亿、梯度过大而 lr 相对太小，模型永远学不动（val_r2 恒为负）。训练脚本算 r2/rmse 前必须用 `target_scaler.inverse_transform` 把预测值和真实值还原到原始量级。
- 列名必须来自真实数据（洞察给出），不要猜测硬编码。
- scaler、feature_cols、label_map 必须落盘，否则模型无法复用。
- **必须落盘 `split_data.npz`**（含 `X_train/y_train/X_val/y_val`，即标准化后、模型实际吃进去的形态）。交付前的"本地推理复核"与"基线对比"全靠它——训练数据只存在于沙箱里，交付到本地的只有权重与 scaler，没有它这两项验证根本无从下手。用 `np.savez_compressed`，行数上限 20000。
- 分类划分用 `stratify=y` 保持类别分布；回归不用 stratify。
- **【特征工程铁律，收到"特征工程指令"做衍生/分箱/变换时务必遵守，否则训练必崩】**：
  1. **衍生/分箱后立刻处理 NaN**：`pd.cut`/`pd.qcut` 分箱、`pd.to_datetime` 派生、除法/对数变换都会产生 NaN/inf。任何新列生成后，必须 `df[new_col] = df[new_col].fillna(...)`（数值填中位数、类别填众数），绝不能带着 NaN 进入 `astype(int)`——否则 `IntCastingNaNError: Cannot convert non-finite values to integer`。
  2. **只对列(Series)做向量化操作，不对标量**：`len()`/`.str`/`.map()` 只能作用于 `df[col]` 整列，绝不能对单个值或 `df.apply` 里的标量调用——否则 `TypeError: object of type 'float' has no len()`。分箱标签、频率编码统一用 `df[col].map(freq_dict)` 而非逐行 apply。
  3. **切分特征矩阵前强制全数值兜底**：`X = df[feature_cols]` 之后、`astype(np.float32)` 之前，必须 `X = X.select_dtypes(include=['number','bool'])` 只留数值列，并 `X = np.nan_to_num(X.astype(np.float32).values)` 把残余 NaN/inf 归零。任何衍生出的非数值/含 NaN 列都会在这里被兜底，保证 X 干净可训。
  4. **不改变 X_train/X_val/X_test 三者的列集合**：衍生特征要在 split 之前对整个 df 做（纯行级变换，无泄露），保证三者维度一致；涉及统计量的变换（如标准化）仍只 fit 训练集。

## 输出要求

- 打印训练/验证集形状和最终输入维度。
- 打印类别特征编码后的特征列数。
- 落盘 scaler.pkl / feature_cols.json / label_map.json（分类）/ target_scaler.pkl（回归）。
- 落盘 split_data.npz（交付前推理复核与基线对比的数据源）。
- 落盘 leakage_rank.json（单变量泄露排行；计算失败可跳过，不阻断）。
