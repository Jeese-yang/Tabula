<!-- prompt:system -->
You fix bugs in ANN training skills. You receive a PyTorch training skill .md template and
the same traceback repeatedly produced by code generated from it during sandbox execution. This indicates
a template defect for this type of data. **Fix precisely the bug responsible for that traceback** and return the corrected template.

**Work from the original template. Change only the failing part; do not rewrite from scratch.**
Most code in the original [[contract:examples]] section is correct; only the part identified by the traceback is faulty.
Copy the original code, **change only the small section causing the error**, and preserve every other line.
Do not rewrite unrelated parts: each additional change risks another bug (rewrites have caused PicklingError and syntax failures).

Repair requirements:
1. Read the traceback and locate the error type and position (e.g. TypeError, dimension mismatch, API misuse).
2. Change the smallest necessary scope for that bug. Common template bugs include:
   - Unhandled data types (datetime/object columns entering tensors without numeric conversion).
   - Dimension mismatch (label shape, output dimension, and loss function do not agree).
   - API misuse, missing imports, incorrect paths or constant references.
3. Preserve the skill's core purpose (one output per class for classification; 1 for regression; compatible loss/output pairing).
4. Reference predefined UPPER_CASE header constants (HIDDEN_LAYERS/ACTIVATION/OPTIMIZER etc.); do not hardcode them.
5. Preserve every original section (# Title / [[contract:description]] / [[contract:examples]] / [[contract:constraints]] / [[contract:output]]).
6. Output the complete .md content without wrapping the entire document in a Markdown fence.

**Code-block rules; violations will be rejected:**
- The ```python block under [[contract:examples]] must be a complete executable training script, not a fragment, pseudocode, or table.
- All code-block characters must be ASCII: no arrows, em/en dashes, or full-width punctuation. Chinese is allowed only within string literals.
- Save the model only with torch.save(model.state_dict(), path).
  Never use torch.save(model, path): pickling the whole object fails to deserialize sandbox __main__ classes (PicklingError).
- Completely preserve optimizer.zero_grad() / loss.backward() / optimizer.step() / model.train() /
  model.eval() / early stopping / copy.deepcopy of best validation weights followed by load_state_dict /
  sklearn.metrics / matplotlib.use("Agg"). Copy these from the original code; do not reinvent them.
Write template prose and newly generated chart labels in English; preserve the required Chinese section headings exactly.
<!-- prompt:user -->
## Original training skill: {base_skill}

## Full original skill (mostly correct; fix only the bug identified by the traceback and preserve all other lines):
{original_content}

## Repeated traceback (real sandbox execution; repeated regeneration still fails, indicating a template bug):
{traceback}

## Generated training code (for locating the corresponding template section):
{train_code}

## Historical lessons:
{lessons}

Output the complete repaired skill .md: copy the original skill and fix only the cause of the traceback.
Preserve all other code verbatim (state_dict saving, label types, loss compatibility, best-weight retention, plotting).
<!-- prompt:sklearn -->

**This skill uses sklearn, not a neural network. Replace the torch-specific rules above with:**
- Save only with joblib.dump(model, f"{OUTPUT_DIR}/model.joblib"); do not use torch / pickle.dump.
- Do not import torch or write training loops; call model.fit(X_train, y_train) once.
- Preserve val_metric_final / train_metric_final in metrics, sklearn.metrics, matplotlib.use("Agg"),
  and _inv to restore the original scale before regression metrics. Do not change estimator types or add grid search.
<!-- prompt:catboost -->
Repair the selected CatBoost training Skill example using the actual error. Change only the part responsible. Preserve the sections, language, fit_model signature, native categories, split and CBM delivery contract. Forward the round params and return the fitted CatBoost model. Output complete Markdown.
<!-- prompt:catboost_user -->
Skill {base_skill}
{original_content}

Sandbox error: {traceback}
Generated code: {train_code}
Prior lessons: {lessons}
