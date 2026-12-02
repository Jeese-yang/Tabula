# Random forest optimization Skill

## Description
Optimization guidance when random forests fall short.

## When to use
Use during diagnosis and optimization rounds after delivery review fails for `model_kind=random_forest`.

## How to interpret metrics
- Random forest **training set metrics are naturally close to 1** (each tree nearly memorizes the training samples); a high training score alone does not indicate overfitting.
  Look for a large validation-to-training gap (> 0.3) and a held-out test score substantially below the validation score.

## Tunable parameters (overridden by the plan; retrain with the original skill)
- Underfitting (both training and validation scores are low): increase capacity by raising `N_ESTIMATORS` (200 → 400), removing the `MAX_DEPTH` limit (None) or increasing depth, and decreasing `MIN_SAMPLES_LEAF`.
- Overfitting (large gap): reduce capacity / strengthen regularization by increasing `MIN_SAMPLES_LEAF` (1 → 3 → 5), limiting `MAX_DEPTH` (e.g., 10), and decreasing `MAX_FEATURES` ("sqrt" → 0.3).
- Class imbalance (classification): `CLASS_WEIGHT="balanced"`.
- If parameter tuning yields little improvement, move to feature engineering (ratios/differences, date decomposition, frequency encoding for high-cardinality categories).

## Examples

```python
# Feature engineering example (before split in preprocessing; adapt to actual column names)
df["profit_margin"] = df["profit"] / df["sales"].replace(0, np.nan)
df["profit_margin"] = df["profit_margin"].fillna(0)
```

## Constraints
- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Do not switch to another model; train only random forests within a task.
- Select optimization actions only from add_capacity / reduce_capacity / add_regularization / balance_data.

## Output
- Provide the diagnostic direction; the system overrides specific values according to the action.
