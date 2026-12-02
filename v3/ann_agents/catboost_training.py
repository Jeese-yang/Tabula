"""CPU training round shared by local validation and the mining sandbox."""
import hashlib
import json
from pathlib import Path

import numpy as np
from catboost import CatBoostClassifier, CatBoostRegressor
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score, r2_score, recall_score
from sklearn.model_selection import train_test_split

from .catboost_input import apply_transform, prepare_features, read_workbook


def scores(task, actual, predicted):
    if task == "regression":
        return {"r2": float(r2_score(actual, predicted))}
    return {"accuracy": float(accuracy_score(actual, predicted)),
            "f1_macro": float(f1_score(actual, predicted, average="macro", zero_division=0)),
            "recall_macro": float(recall_score(actual, predicted, average="macro", zero_division=0))}


def train_round(data_path, directory, insight, plan, fit_model=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = insight["target_column"]
    numeric = list(insight["numeric_features"])
    categorical = list(insight["categorical_features"])
    task = insight["task_type"]
    if target in numeric + categorical or task not in ("binary_cls", "multi_cls", "regression"):
        raise ValueError("Invalid CatBoost target or task")
    frame = read_workbook(data_path).dropna(subset=[target])
    y = frame[target]
    transform = plan.get("transform")
    features = apply_transform(prepare_features(frame, numeric, categorical), transform)
    stratify = None if task == "regression" else y
    seed = plan["random_seed"]
    indices = np.arange(len(y))
    test = []
    if plan["test_split"]:
        indices, test = train_test_split(indices, test_size=plan["test_split"], random_state=seed,
                                         stratify=stratify)
    train, val = train_test_split(indices, test_size=plan["val_split"], random_state=seed,
                                  stratify=None if stratify is None else y.iloc[indices])
    if min(len(train), len(val)) < 2:
        raise ValueError("Insufficient rows for train and validation")
    schema = {"numeric": numeric, "categorical": categorical, "transform": transform}
    params = {k: plan[k] for k in ("depth", "iterations", "learning_rate", "l2_leaf_reg", "random_seed")}
    weights = {"balanced": "Balanced", "sqrt_balanced": "SqrtBalanced"}
    if task != "regression" and plan.get("class_weight") in weights:
        params["auto_class_weights"] = weights[plan["class_weight"]]
    params.update(thread_count=2, task_type="CPU", verbose=False,
                  metadata={"ming_schema": json.dumps(schema)}, allow_writing_files=False)
    cat_features = list(categorical)
    if transform and transform.get("operation") == "category_pair":
        cat_features.append(transform["output"])
    X_train, y_train = features.iloc[train], y.iloc[train]
    X_val, y_val = features.iloc[val], y.iloc[val]
    estimator = CatBoostRegressor if task == "regression" else CatBoostClassifier
    if fit_model is None:  # Legacy scripts and direct, offline callers.
        model = estimator(**params)
        model.fit(X_train, y_train, cat_features=cat_features,
                  eval_set=(X_val, y_val), early_stopping_rounds=25)
    else:
        model = fit_model(params.copy(), X_train, y_train, X_val, y_val, cat_features)
        if not isinstance(model, estimator) or not model.is_fitted():
            raise ValueError(f"fit_model must return a fitted {estimator.__name__}")
        if any(model.get_params().get(key) != value for key, value in params.items()):
            raise ValueError("fit_model must forward the training plan and CBM metadata")
    model.save_model(str(directory / "model.cbm"))
    metric = "r2" if task == "regression" else plan["primary_metric"]
    predicted = model.predict(features.iloc[val]).reshape(-1)
    val_scores = scores(task, y.iloc[val], predicted)
    train_scores = scores(task, y.iloc[train], model.predict(features.iloc[train]).reshape(-1))
    history = model.get_evals_result()
    curve = next(iter(history["validation"].values()))
    metrics = dict(val_scores, task_type=task, primary_metric_name=metric,
                   train_metric_final=train_scores[metric], val_metric_final=val_scores[metric],
                   best_epoch=model.tree_count_, iterations_run=len(curve),
                   stop_reason="early_stopping" if len(curve) < plan["iterations"] else "iteration_limit")
    if task != "regression":
        metrics["n_classes"] = len(model.classes_)
        metrics["confusion_matrix"] = confusion_matrix(y.iloc[val], predicted, labels=model.classes_).tolist()
    metrics["feature_importance"] = dict(zip(model.feature_names_, model.feature_importances_.tolist()))
    from matplotlib.figure import Figure
    fig = Figure()
    ax = fig.subplots()
    loss = next(iter(history["validation"]))
    for group in ("learn", "validation"):
        ax.plot(history[group][loss], label=group)
    ax.set(xlabel="Iteration", ylabel=loss)
    ax.legend()
    fig.savefig(directory / "loss_curve.png")
    split = {k: frame.index.take(v).tolist() for k, v in (("train", train), ("val", val), ("test", test))}
    manifest = {"plan": plan, "schema": schema, "target": target, "task_type": task,
                "split": split, "content_sha256": hashlib.sha256(Path(data_path).read_bytes()).hexdigest(),
                "split_sha256": hashlib.sha256(json.dumps(split, sort_keys=True).encode()).hexdigest()}
    witness = {"prediction": predicted.tolist()}
    frame.iloc[val][numeric + categorical + [target]].to_json(
        directory / "validation_rows.json", orient="table", index=False, force_ascii=False,
        date_format="iso", date_unit="ns", double_precision=15)
    if task != "regression":
        witness.update(classes=model.classes_.tolist(), probability=model.predict_proba(features.iloc[val]).tolist())
    for name, payload in (("metrics", metrics), ("training_manifest", manifest),
                          ("feature_cols", model.feature_names_), ("validation", witness)):
        (directory / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False),
                                                encoding="utf-8")
    files = ("model.cbm", "metrics.json", "feature_cols.json", "loss_curve.png", "training_manifest.json",
             "validation.json", "validation_rows.json")
    hashes = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in files}
    (directory / "checksums.json").write_text(json.dumps(hashes), encoding="utf-8")
    return metrics
