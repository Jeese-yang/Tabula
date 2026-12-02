<!-- prompt:config -->
## Predefined training configuration constants (reference directly; do not redefine or change their values):<!-- prompt:generate -->

Generate complete executable code (output code directly, without Markdown fences):<!-- prompt:retry -->

## The previous generated code failed checks:
{v1}
Fix the issues and regenerate the complete code.<!-- prompt:preprocessed -->

## Preprocessing context:
Preprocessing code has already been generated and will run before the training script. It produces X_train/X_val/y_train/y_val and saves scaler.pkl/feature_cols.json/label_map.json.
Assume these variables are already available in the same runtime and use them directly (do not reread files or split the data again).<!-- prompt:prepare -->

## Data preparation (no separate preprocessing stage; the training script must do this itself; follow every rule):
1. After reading DATA_PATH, keep only selected feature columns plus the target:
   df = df[{v1!r} + {v2!r} + [{v3!r}]]
   Never use all original columns except the target: unencoded string columns such as order/identity numbers will crash astype(float) (could not convert string to float).
2. Drop rows with missing targets: df = df.dropna(subset=[{v4!r}]).reset_index(drop=True). Missing targets must be removed, never imputed, or sklearn metrics will raise Input contains NaN.
3. Impute numeric features with medians and categorical features with modes; ensure X contains no NaN.
4. One-hot encode categorical features with pd.get_dummies before feeding them to the network.
5. Run train_test_split with random_state=RANDOM_SEED before fitting the scaler (prevent data leakage and keep validation splits identical across optimization rounds).
6. Save scaler.pkl / feature_cols.json / label_map.json (classification) to OUTPUT_DIR.

## Critical code rules:
All Python punctuation (commas, periods, quotes, parentheses, colons) must be ASCII; no full-width punctuation is allowed. Chinese may appear only inside string literals. Comments must also use ASCII punctuation, or Python will raise SyntaxError: invalid character.<!-- prompt:lessons -->

## Historical lessons (from previous training experience; follow them):
<!-- prompt:model_hints -->

Feature engineering preferences for this model:
<!-- prompt:runtime_error -->
The previous training script failed in the sandbox (fix the specific problem; do not repeat the same implementation):
<!-- prompt:features -->

## Feature engineering directive:
<!-- prompt:catboost -->
Generate only the fit_model function specified by the selected training Skill. The runner passes the round parameters, training and validation sets and categorical columns, calls the function and saves the model.
