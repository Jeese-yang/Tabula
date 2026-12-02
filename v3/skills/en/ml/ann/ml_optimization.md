# ANN training diagnosis and optimization Skill

## Description
Diagnostic guidance for tuning when training falls short. **Core principle: diagnose underfitting vs. overfitting before selecting actions in opposite directions; avoid blind random search.** Delivery review uses diagnostic plots to choose a direction; optimize_dispatch injects this guidance into the prompt when overriding TrainingPlan.

## When to use
When delivery review finds the primary validation metric below its threshold, map the diagnosis to specific optimization actions and new hyperparameters. Always attach this skill alongside the classification/regression training skill.

## Diagnostic decision tree

Read **train/val loss curves and the primary metric curve** first; they drive the diagnosis:

### 1. Underfit — low training and validation metrics (both are poor)
Insufficient capacity or training. Actions (can be combined):
- `add_capacity`: add layers / neurons (e.g., `[128,256,128]` → `[256,512,256,128]`).
- `more_epochs`: train longer while loss is still decreasing (early stopping avoids wasted training).
- `tune_lr`: increase an overly small lr (e.g., 1e-4 → 1e-3).
- `tune_batch_size`: decrease an overly large batch size that makes updates too coarse.
- `change_optimizer`: SGD → Adam.

### 2. Overfit — high training and low validation metrics (large gap)
Actions (can be combined):
- `add_regularization`: Dropout (p=0.3~0.5) / BatchNorm / L2 (weight_decay=1e-4~1e-3).
- `reduce_capacity`: remove layers / neurons.
- `balance_data`: when class imbalance is also present.
- Early stopping is already enabled by default; reduce `early_stop_patience` if needed.

### 3. Vanishing gradients (grad_vanish) — loss barely decreases / gradient norm approaches 0
- `fix_init`: ensure relu uses kaiming (xavier when switching to tanh).
- `add_regularization`: add BatchNorm to stabilize layer distributions.
- `tune_lr`: increase moderately.

### 4. Exploding gradients (grad_explode) — oscillating loss / NaNs / surging gradient norm
- `tune_lr`: decrease (e.g., 1e-3 → 1e-4).
- Add gradient clipping with `grad_clip` (e.g., 1.0).
- `add_regularization`: BatchNorm.
- `change_loss`: for regression, MSE → SmoothL1 (does not square large errors, reducing exploding gradients).

### 5. Class imbalance — confusion matrix shows very low recall for a class
- `balance_data`: **prefer `use_class_weight=True`** (pass weight to CrossEntropyLoss; the simplest approach); resampling is secondary.

## Key coordination rules

- **Activation ↔ initialization**: relu family → kaiming; tanh → xavier. Changing activation requires changing initialization accordingly.
- **batch_size ↔ lr**: increasing batch size may allow a corresponding lr increase; avoid adjusting either in isolation.
- **Early stopping and best validation weights are always enabled mechanisms**, rather than optimization actions: the training loop retains weights from the epoch with the best validation score and loads them at the end to avoid continued overfitting.
- **Optimization is expensive**: each round is a full retraining. Make targeted changes based on the diagnosis; avoid changing many interacting hyperparameters at once. Choose 1-2 actions with clear directions per round.

## Constraints

- **Output language:** Use English for newly written explanations, findings, and user-facing text in generated artifacts. Preserve source column names, data values, file names, and any identifiers, fixed values, and formats required by the output contract.
- Select diagnoses from DIAGNOSES and actions from OPTIMIZE_ACTIONS; do not invent new values.
- Each optimization must output specific `new_hyperparams` (which TrainingPlan fields to override and their new values), rather than just a direction.
- Base the diagnosis on observable evidence in curves/confusion matrices (record it in `diagnosis_evidence`); do not speculate.
- If validation metrics barely improve across consecutive rounds (reaching the Bayes error ceiling), recommend `accept` and deliver the current best model instead of endlessly tuning.

## Output

- State the diagnosis (underfit/overfit/grad_vanish/grad_explode/imbalance/ok) and curve evidence.
- Provide 1-2 actions with clear directions and specific new hyperparameter values.
- Explain why the actions address the diagnosis.
