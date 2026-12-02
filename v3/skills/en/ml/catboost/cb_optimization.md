# CatBoost optimization Skill

## Description

Use validation metrics, loss curves and previous attempts to recommend the next executable adjustment and explain the evidence.

## When to use

Use after the CatBoost baseline has trained and the validation metric falls below threshold. Compare subsequent rounds on the same split and metric.

## How to interpret metrics

- For classification, inspect class support and recall. High accuracy can coexist with missed minority cases. Read the confusion matrix alongside macro metrics. For regression compare R² on predictions in the original units.
- Compare `train_metric_final` and `val_metric_final`. Improving training loss with worsening validation loss supports an overfit diagnosis. Low scores on both sets with a small gap suggest limited capacity.
- Check the change in the primary metric after previous attempts at the same action. Record small fluctuations as observations. A claim of improvement requires comparable validation results.

## Tunable parameters (plan overrides with the original training Skill)

| Evidence | Candidate action | Check next round |
| --- | --- | --- |
| Large training–validation gap | Increase L2 with `add_regularization` or reduce depth with `reduce_capacity` | Validation gain and change in gap |
| Low training and validation scores | Increase depth with `add_capacity` | Whether validation improves with training |
| Missed minority examples in classification | Enable class weights with `balance_data` | Minority recall, false positives and the primary metric |
| Parameter tuning stalls | Try a numeric ratio or a categorical pair from the best configuration | Compare with the parent on the same validation rows |

## Examples

Suppose a binary validation confusion matrix changes from `[[90, 0], [10, 0]]` to `[[73, 17], [8, 2]]`. The weighted run gains two minority hits and adds 17 false positives. If the configured primary metric also falls, flag evidence of excessive weighting so the controller can try a milder weight using the paired results.

```python
def class_recall(matrix, index):
    support = sum(matrix[index])
    return matrix[index][index] / support if support else None
```

## Constraints

Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
Name one first-choice action. Apply class weighting only to classification. Retain the training Skill, split and evaluation metric. Reserve the test set for final delivery. The controller enforces parameter bounds, duplicate-plan checks, feature transformations and round limits. Write display text in English.

## Output

Return the diagnosis, evidence and ordered candidate actions in the review interface. Cite observed metrics, confusion counts or loss trends. State what to check next round. The next validation run determines the actual effect.
