# CatBoost regression training Skill

## Description

For `regression`, predict a continuous target in its original units and compare rounds on fixed validation R².

## When to use

When Ming selects the CatBoost regression training Skill, generate the fitting function for this round. The shared runner reads the workbook, creates the splits, evaluates and saves the model. The function receives the prepared partitions.

## Examples

```python
def fit_model(params, X_train, y_train, X_val, y_val, cat_features):
    from catboost import CatBoostRegressor

    model = CatBoostRegressor(**params)
    model.fit(X_train, y_train, cat_features=cat_features,
              eval_set=(X_val, y_val), early_stopping_rounds=25)
    return model
```

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Use the seeded regression split. Keep continuous targets in their original units and pass native categorical inputs through `cat_features`. Regression parameters exclude class weights.
- Forward `params` intact. Depth, iteration limit, learning rate, L2 regularization and random seed come from the current PLAN. The runner supplies CPU settings and the schema metadata embedded in the CBM.
- Training and prediction share the raw feature transformation. Missing categories have a distinct representation. Derived categorical pairs are included in `cat_features`. Preserve column names, order and numeric missing values.
- Fit on training rows only. Use the validation set as `eval_set` for early stopping. Evaluate the held-out test set at final delivery.
- Use English for display text. Preserve original column names, labels, filenames and interface identifiers.

## Output

Return only a Python function with the example signature, returning the fitted `CatBoostRegressor`. The runner saves `model.cbm`, `metrics.json`, the feature list, split manifest, validation witnesses and loss curve. Compare validation R² across rounds, retaining negative values. Use loss curves to explain training. The runner pairs predictions with raw validation rows for replay on the original scale after CBM reload.
