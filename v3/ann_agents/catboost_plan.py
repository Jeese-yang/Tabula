"""Deterministic CatBoost baseline and bounded, replayable tuning actions."""
from itertools import chain, combinations, islice, permutations

from .config import mining_config

TRAIN_CODE = "from ming_cb.catboost_training import train_round\ntrain_round(DATA_PATH, OUTPUT_DIR, INSIGHT, PLAN)"


def check_fit_code(code, task):
    """Validate the Skill's fitting function before it enters the training sandbox."""
    import ast
    from ..tools.syntax_checker import ast_syntax_check

    errors = ast_syntax_check(code)["errors"]
    if errors:
        return errors
    tree = ast.parse(code)
    if any(not isinstance(node, (ast.FunctionDef, ast.Import, ast.ImportFrom)) for node in tree.body):
        return ["Return only imports and the fit_model function"]
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    expected = ["params", "X_train", "y_train", "X_val", "y_val", "cat_features"]
    if (len(functions) != 1 or functions[0].name != "fit_model"
            or [arg.arg for arg in functions[0].args.args] != expected):
        return [f"Define fit_model({', '.join(expected)})"]
    estimator = "CatBoostRegressor" if task == "regression" else "CatBoostClassifier"
    calls = [node for node in ast.walk(functions[0]) if isinstance(node, ast.Call)]
    if not any(ast.unparse(call.func).split(".")[-1] == estimator
               and any(kw.arg is None and ast.unparse(kw.value) == "params" for kw in call.keywords)
               for call in calls):
        return [f"Construct {estimator}(**params) inside fit_model"]
    fits = [call for call in calls if isinstance(call.func, ast.Attribute) and call.func.attr == "fit"]
    if len(fits) != 1:
        return ["Fit once on X_train and y_train"]
    fit = fits[0]
    kwargs = {kw.arg: ast.unparse(kw.value) for kw in fit.keywords}
    x = ast.unparse(fit.args[0]) if fit.args else kwargs.get("X")
    y = ast.unparse(fit.args[1]) if len(fit.args) > 1 else kwargs.get("y")
    if ((x, y) != ("X_train", "y_train")
            or kwargs.get("eval_set") != "(X_val, y_val)" or kwargs.get("cat_features") != "cat_features"):
        return ["Use fit(X_train, y_train, cat_features=cat_features, eval_set=(X_val, y_val), ...)"]
    return []


def baseline(insight):
    metric = mining_config.mining_pass_metric
    if insight["task_type"] == "regression":
        metric = "r2"
    elif metric not in ("accuracy", "recall_macro", "f1_macro"):
        metric = "f1_macro"
    return {"model_kind": "catboost", "task_type": insight["task_type"], "random_seed": 42,
            "iterations": 250, "learning_rate": 0.08, "depth": 5, "l2_leaf_reg": 3,
            "class_weight": None, "val_split": 0.2, "test_split": mining_config.test_split,
            "primary_metric": metric}


def adjust(plan, actions):
    candidates = {"add_regularization": ("l2_leaf_reg", min(48, plan["l2_leaf_reg"] * 2)),
                  "reduce_capacity": ("depth", max(2, plan["depth"] - 1)),
                  "add_capacity": ("depth", min(8, plan["depth"] + 1)),
                  "moderate_class_weight": ("class_weight", "sqrt_balanced"),
                  "balance_data": ("class_weight", "balanced")}
    for action in actions:
        if action not in candidates:
            continue
        key, value = candidates[action]
        if plan.get(key) != value:
            return {**plan, key: value}, action
    return dict(plan), None


def weight_feedback(plan, metrics, history):
    """Compare paired validation trials on the same binary split."""
    if plan.get("task_type") != "binary_cls":
        return False
    matrix = metrics.get("confusion_matrix") or []
    if len(matrix) != 2 or any(len(row) != 2 for row in matrix):
        return False
    totals = list(map(sum, matrix))
    if min(totals) == 0 or totals[0] == totals[1]:
        return False
    minority = totals.index(min(totals))
    if plan.get("class_weight") is None:
        return (matrix[minority][minority] == 0
                and any(entry.get("weight_overshoot") for entry in history))
    if plan.get("class_weight") != "balanced" or not history:
        return False
    parent = history[-1]
    before = parent.get("validation_confusion") or []
    if (parent.get("actions") != ["balance_data"] or len(before) != 2
            or list(map(sum, before)) != totals
            or metrics["val_metric_final"] >= parent["val_metric"]):
        return False
    hits = matrix[minority][minority] - before[minority][minority]
    false_alarms = matrix[1-minority][minority] - before[1-minority][minority]
    return false_alarms > hits >= 0


def rank_actions(state, actions):
    """Rank single actions for callers of the original CatBoost planning API."""
    from .round_experience import select_actions
    hits = []
    chosen, _, _ = select_actions(state, actions, lambda group: adjust(state["training_plan"], group)[0],
                                  single=True, matched=hits)
    records = [(next(iter(group)), key, positive) for group, key, positive, _ in hits]
    return chosen + [action for action in actions if action not in chosen], records


def next_transform(plan, insight, attempt, importance=None):
    importance = importance or {}

    def ordered(field):
        return sorted(insight.get(field, []), key=lambda name: -importance.get(name, 0))

    options = chain((("ratio", a, b) for a, b in permutations(ordered("numeric_features"), 2)),
                    (("category_pair", a, b) for a, b in combinations(ordered("categorical_features"), 2)))
    candidate = next(islice(options, attempt, None), None)
    if not candidate:
        return None
    operation, left, right = candidate
    name = "__ming_" + operation
    existing = insight.get("numeric_features", []) + insight.get("categorical_features", [])
    while name in existing:
        name += "_"
    return {**plan, "transform": {"operation": operation, "left": left, "right": right, "output": name}}
