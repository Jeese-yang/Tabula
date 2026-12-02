# Linear model optimization Skill

## Description
Optimization guidance when linear/logistic regression falls short. Linear models have few tunable parameters; **feature engineering is the main focus**.

## When to use
Use during diagnosis and optimization rounds after delivery review fails for `model_kind=linear`.

## Tunable parameters (overridden by the plan; retrain with the original skill)
- Overfitting (training set metrics substantially exceed validation set metrics): strengthen regularization by increasing regression `ALPHA` (0 → 1 → 10) or decreasing classification `C` (1 → 0.3 → 0.1).
- Underfitting caused by excessive regularization: decrease regression `ALPHA` or increase classification `C`.
- Class imbalance (classification): `CLASS_WEIGHT="balanced"`.
- **Parameter tuning does not help underfitting when training and validation scores are both low**: linear models have no capacity to add; proceed directly to feature engineering.

## Feature engineering directions (the most effective approach for linear models)
- Interaction terms: multiply two numeric features (e.g., unit price × quantity).
- Nonlinear transformations: apply `log1p` to right-skewed amounts/counts; bin features with clear breakpoints, then one-hot encode.
- Split date columns into year / month / weekday / weekend flag.
- Derive ratio and difference features.

## Examples

```python
# Feature engineering example (before split in preprocessing; adapt to actual column names)
df["unit_price_x_quantity"] = df["unit_price"] * df["quantity"]
df["amount_log"] = np.log1p(df["amount"].clip(lower=0))
```

## Constraints
- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Do not switch to another model; train only linear models within a task.
- Select optimization actions only from add_regularization / reduce_regularization / balance_data; handle the rest through feature engineering.

## Output
- Provide the diagnostic direction; the system overrides specific values according to the action.
