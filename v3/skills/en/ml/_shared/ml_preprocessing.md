# ML data preprocessing Skill

## Description
Prepare data for ANN training: encode categorical features, standardize numeric features, handle missing values, and encode labels. **Core rule: split the training/validation sets first, then fit using training set statistics to prevent data leakage.**

## When to use
Generate preprocessing code before training code when the insight stage sets `needs_preprocessing=True` (categorical columns, missing values, or large differences in numeric scales).

## Examples

```python
import pandas as pd
import numpy as np
import pickle
import json
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler, LabelEncoder

# Note: regression targets (y) must be standardized. Targets such as sales or prices often reach tens of thousands;
# without standardization, MSE loss can reach billions, with huge gradients and a relatively tiny lr,
# preventing learning (val_r2 stays negative). Do not standardize classification labels (class indices).

# 1. Read data (column names must come from actual data)
df = pd.read_csv(DATA_PATH)  # Or pd.read_excel
target_col = TARGET_COLUMN            # Actual label column name from the insight stage
numeric_features = NUMERIC_FEATURES   # Numeric feature columns from the insight stage
categorical_features = CATEGORICAL_FEATURES  # Categorical feature columns from the insight stage

# 1.5 Critical: retain only the selected feature columns and label column; discard other columns such as
#     order numbers, IDs, or national ID numbers with high cardinality and no useful signal. The insight stage
#     already excludes them from NUMERIC_FEATURES/CATEGORICAL_FEATURES. Using all non-label columns would
#     admit unencoded string IDs, making astype(float) raise "could not convert string to float: 'ORD...'".
df = df[numeric_features + categorical_features + [target_col]]

# 1.6 Critical: drop rows with missing labels. Never impute labels with a median or mode, which would fabricate
#     supervision. Drop the entire row instead. Otherwise regression/classification labels contain NaN and
#     sklearn r2_score/mean_squared_error raises "ValueError: Input contains NaN" during training.
df = df.dropna(subset=[target_col]).reset_index(drop=True)

# 2. Handle missing values (median for numeric, mode for categorical); purely row-level filling before split is safe
for col in numeric_features:
    if df[col].isnull().any():
        df[col] = df[col].fillna(df[col].median())
for col in categorical_features:
    if df[col].isnull().any():
        df[col] = df[col].fillna(df[col].mode()[0])

# 3. Encode categorical features (one-hot); strings cannot enter Linear and make astype(float) fail
#    get_dummies expands columns; record their final order for alignment during prediction
if categorical_features:
    df = pd.get_dummies(df, columns=categorical_features, dummy_na=False)

# 4. Encode labels
#    Classification: LabelEncoder -> int64 class indices (required by CrossEntropyLoss)
#    Regression: keep float values without encoding
if TASK_TYPE in ("binary_cls", "multi_cls"):
    label_encoder = LabelEncoder()
    y = label_encoder.fit_transform(df[target_col]).astype(np.int64)
    label_map = {int(i): str(c) for i, c in enumerate(label_encoder.classes_)}
else:  # regression
    y = df[target_col].astype(np.float32).values
    label_map = None

# 5. Extract the feature matrix (all encoded feature columns, excluding the label)
#    Final safeguard: retain only numeric columns even if the insight stage missed one. Non-numeric columns
#    such as datetime or unencoded object values make X.astype(np.float32) raise "Cannot cast DatetimeArray to float32".
#    get_dummies already converts categories to 0/1 values; select_dtypes retaining number/bool is safe here.
_feat_df = df.drop(columns=[target_col])
_dropped = [c for c in _feat_df.columns
            if not (pd.api.types.is_numeric_dtype(_feat_df[c]) or pd.api.types.is_bool_dtype(_feat_df[c]))]
if _dropped:
    print(f"Warning: dropping {len(_dropped)} non-numeric columns (datetime/unencoded values cannot enter the network): {_dropped}")
_feat_df = _feat_df.select_dtypes(include=["number", "bool"])
feature_cols = list(_feat_df.columns)
X = _feat_df.astype(np.float32).values

# 6. Reserve held-out test first (never used for optimization selection; evaluate the delivered model once at the end for an unbiased generalization estimate),
#    then split the rest into train/val. Stratify classification throughout so test/val both contain the positive class (critical for small datasets).
_strat = y if TASK_TYPE != "regression" else None
if TEST_SPLIT and TEST_SPLIT > 0:
    X_rest, X_test, y_rest, y_test = train_test_split(
        X, y, test_size=TEST_SPLIT, random_state=0, stratify=_strat,
    )
    _strat_rest = y_rest if TASK_TYPE != "regression" else None
    # Renormalize the validation fraction within the remainder so its share of all rows stays near VAL_SPLIT
    _val_rel = min(0.9, VAL_SPLIT / (1.0 - TEST_SPLIT))
    X_train, X_val, y_train, y_val = train_test_split(
        X_rest, y_rest, test_size=_val_rel, random_state=0, stratify=_strat_rest,
    )
else:  # Disable test (TEST_SPLIT=0): use a two-way split and leave X_test empty
    X_train, X_val, y_train, y_val = train_test_split(
        X, y, test_size=VAL_SPLIT, random_state=0, stratify=_strat,
    )
    X_test, y_test = X[:0], y[:0]

# 7. Fit StandardScaler only on the training set; transform val/test only (test can also cause feature leakage)
scaler = StandardScaler()
X_train = scaler.fit_transform(X_train)   # Fit the training set only
X_val = scaler.transform(X_val)           # Transform the validation set only; do not fit
if len(X_test) > 0:
    X_test = scaler.transform(X_test)     # Transform the test set only; do not fit

# 7.5 Standardize the regression target (critical): fit the training set only; save target_scaler for inverse transformation.
#      Large targets (such as sales) otherwise produce MSE loss in the billions and prevent learning (val_r2 stays negative).
#      Skip classification (y contains class indices). Training scripts directly use standardized y_train/y_val labels.
target_scaler = None
if TASK_TYPE == "regression":
    target_scaler = StandardScaler()
    y_train = target_scaler.fit_transform(y_train.reshape(-1, 1)).ravel().astype(np.float32)
    y_val = target_scaler.transform(y_val.reshape(-1, 1)).ravel().astype(np.float32)
    if len(y_test) > 0:
        y_test = target_scaler.transform(y_test.reshape(-1, 1)).ravel().astype(np.float32)

# 8. Save all required assets for reuse in training/prediction
with open(f"{OUTPUT_DIR}/scaler.pkl", "wb") as f:
    pickle.dump(scaler, f)
with open(f"{OUTPUT_DIR}/feature_cols.json", "w", encoding="utf-8") as f:
    json.dump(feature_cols, f, ensure_ascii=False)
if label_map is not None:
    with open(f"{OUTPUT_DIR}/label_map.json", "w", encoding="utf-8") as f:
        json.dump(label_map, f, ensure_ascii=False)
# Save the regression target scaler: training scripts must inverse-transform predictions/labels before computing r2/rmse
if target_scaler is not None:
    with open(f"{OUTPUT_DIR}/target_scaler.pkl", "wb") as f:
        pickle.dump(target_scaler, f)

# 8.5 Save split arrays for local inference verification and baseline comparison before delivery; both checks require them
#     Save the standardized representation actually consumed by the model. Cap rows to limit file size.
_MAX_DUMP = 20000
np.savez_compressed(
    f"{OUTPUT_DIR}/split_data.npz",
    X_train=X_train[:_MAX_DUMP].astype(np.float32),
    y_train=y_train[:_MAX_DUMP],
    X_val=X_val[:_MAX_DUMP].astype(np.float32),
    y_val=y_val[:_MAX_DUMP],
)

# 8.6 Univariate leakage ranking (numeric safeguard; warn without dropping): measure each feature's association with the target.
#     Scores >0.95 strongly suggest label leakage (e.g., "order_status_refunded" reveals "is_refunded").
#     Do not auto-drop genuine strong features; leave the decision to review and report warnings for the user.
try:
    from sklearn.feature_selection import mutual_info_classif
    if TASK_TYPE == "regression":
        _corr = np.abs(np.array([
            np.corrcoef(X_train[:, i], y_train)[0, 1] if np.std(X_train[:, i]) > 1e-12 else 0.0
            for i in range(X_train.shape[1])
        ]))
        _corr = np.nan_to_num(_corr)
    else:
        # Normalize by label entropy H(y), never _mi.max()! Normalizing by the maximum always assigns the strongest feature 1.0,
        # triggering >0.95 warnings and falsely reporting "label leakage" for every classification task; users soon ignore it.
        # Dividing by H(y) measures the share of label information explained by the feature. A fully determining feature has MI=H(y),
        # giving a ratio of 1.0, which is a true leakage signal.
        _mi = mutual_info_classif(X_train, y_train, random_state=0)
        _, _cnt = np.unique(y_train, return_counts=True)
        _p = _cnt / _cnt.sum()
        _hy = float(-(_p * np.log(_p)).sum())      # Natural logarithm; same units as sklearn MI (nats)
        _corr = _mi / (_hy + 1e-12) if _hy > 1e-12 else np.zeros_like(_mi)
        _corr = np.clip(np.nan_to_num(_corr), 0.0, 1.0)   # MI estimates are noisy and can slightly exceed H(y)
    _rank = sorted(zip(feature_cols, _corr.tolist()), key=lambda t: -t[1])
    with open(f"{OUTPUT_DIR}/leakage_rank.json", "w", encoding="utf-8") as f:
        json.dump([{"feature": c, "score": round(float(s), 4)} for c, s in _rank],
                  f, ensure_ascii=False)
    _suspects = [c for c, s in _rank if s > 0.95]
    if _suspects:
        print(f"Warning: these features are strongly associated with the target (>0.95); possible label leakage: {_suspects[:5]}")
except Exception as _e:
    print(f"Note: leakage ranking skipped ({_e})")

print(f"Preprocessing complete: training set {X_train.shape}, validation set {X_val.shape}, test set {X_test.shape}, input dimension {X_train.shape[1]}")
print(f"Categorical features encoded; feature count {len(feature_cols)}")
if TASK_TYPE == "regression":
    print("Regression target standardized; target_scaler.pkl saved (training script must inverse-transform before computing metrics)")
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- **Subset df to the features selected by the insight stage first**: immediately after reading the data, run `df = df[numeric_features + categorical_features + [target_col]]` to discard unselected high-cardinality columns such as order numbers, IDs, and national ID numbers. Never use all original columns except the label as features: unencoded string IDs make `astype(float)` fail (`could not convert string to float`).
- **Drop rows with missing labels**: `df = df.dropna(subset=[target_col])`. Never impute missing labels, which fabricates supervision; delete the rows. Otherwise y contains NaN and sklearn metrics raise `Input contains NaN` during training. Ensure X remains free of NaN after one-hot encoding / standardization (`np.nan_to_num` as a safeguard, or check that imputation covers every feature column).
- **Run `train_test_split` before `fit`**: fit scalers / any statistics on the training set only; transform the validation set / test set only. This is the most important rule.
- **Three-way train/val/test split**: when `TEST_SPLIT>0`, reserve the held-out test set first (evaluate the delivered model once at the end of training; never use it for optimization selection), then split the remainder into train/val. For classification, use `stratify` throughout so test/val both contain the positive class. Always produce `X_test/y_test` (empty arrays are allowed when TEST_SPLIT=0) for unbiased evaluation at the end of the training script. Like val, test uses only `scaler.transform`; regression y_test also uses only `target_scaler.transform`.
- **Encode categorical features**: string columns make direct `astype(float)` fail and cannot meaningfully enter Linear. Use `pd.get_dummies` or LabelEncoder.
- Use LabelEncoder to convert classification labels to int64 class indices (not one-hot; CrossEntropyLoss requires indices).
- **Standardize regression labels**: use `target_scaler = StandardScaler()`, `fit` training set y only, `transform` the validation set only, and save `target_scaler.pkl`. Without standardization, large targets such as sales/prices can yield MSE loss in the billions, huge gradients and a relatively tiny lr, preventing learning (val_r2 stays negative). Before computing r2/rmse, the training script must use `target_scaler.inverse_transform` to restore predictions and true values to the original scale.
- Column names must come from actual data (provided by the insight stage); do not guess or hardcode them.
- Save scaler, feature_cols, and label_map; otherwise the model cannot be reused.
- **Save `split_data.npz`** containing `X_train/y_train/X_val/y_val`, the standardized representation actually consumed by the model. Local inference verification and baseline comparison before delivery depend on it: training data exists only in the sandbox, while only weights and scalers are delivered locally. Without this file, neither check is possible. Use `np.savez_compressed` and cap rows at 20000.
- Use `stratify=y` for classification splits to preserve class distribution; do not stratify regression.
- **Feature engineering rules: follow these whenever instructions request derived features, binning, or transformations, or training will fail**:
  1. **Handle NaN immediately after derivation/binning**: `pd.cut`/`pd.qcut`, `pd.to_datetime` derivations, division, and logarithms can produce NaN/inf. After creating any column, run `df[new_col] = df[new_col].fillna(...)` (median for numeric, mode for categorical). Never pass NaN into `astype(int)`, which raises `IntCastingNaNError: Cannot convert non-finite values to integer`.
  2. **Apply vectorized operations to columns (Series), never scalars**: apply `len()`/`.str`/`.map()` to entire `df[col]` columns, never individual values or scalars inside `df.apply`; otherwise `TypeError: object of type 'float' has no len()` occurs. Use `df[col].map(freq_dict)` for bin labels and frequency encoding instead of row-wise apply.
  3. **Enforce a numeric-only safeguard before splitting the feature matrix**: after `X = df[feature_cols]` and before `astype(np.float32)`, run `X = X.select_dtypes(include=['number','bool'])` to retain only numeric columns, then `X = np.nan_to_num(X.astype(np.float32).values)` to replace residual NaN/inf with zero. This catches derived non-numeric/NaN-containing columns and ensures X is clean and trainable.
  4. **Keep identical column sets in X_train/X_val/X_test**: derive features on the entire df before split (purely row-level transformations without leakage) so all three have matching dimensions. Transformations involving statistics, such as standardization, must still fit the training set only.

## Output

- Print training/validation set shapes and the final input dimension.
- Print the feature count after categorical encoding.
- Save scaler.pkl / feature_cols.json / label_map.json (classification) / target_scaler.pkl (regression).
- Save split_data.npz (data source for pre-delivery inference verification and baseline comparison).
- Save leakage_rank.json (univariate leakage ranking; skip calculation failures without blocking).
