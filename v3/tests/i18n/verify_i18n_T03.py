"""T03 offline verification: ten ML bases, immutable Chinese sources, and example parity.

Run: PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.i18n.verify_i18n_T03
Synthetic data and temporary output directories only; no API, registry, or memory access.
T12 translates headings/comments; T13.1 changes only review terminology in three Chinese prose bases.
"""
from __future__ import annotations

import ast
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
import warnings
from v3.tests.i18n.verify_i18n_T12 import expected_headings, actual_headings, english_contract, skill_baseline_bytes

SKILLS = Path(__file__).resolve().parents[2] / "skills"
# Recorded before T03 edits on 2026-11-16.
ZH_SHA256 = {
    "_shared/ml_preprocessing.md": "51d3d40af35d584831719c4e3a7aa881566df972c3428ca5e51b0f115d671831",
    "ann/ann_classification.md": "8d9ea21fa0b8313d41d28b867d01a9039153dfd21d86422897a38f33388496bb",
    "ann/ann_regression.md": "76a57e1e4e6f49bbfe2e626c5c50cf6472a06ea154de95667c171cf357009350",
    "ann/ml_optimization.md": "90b6283f2387808cdc689a15372cc5427c3af96f4de698f4a9df72e6219a50c2",
    "linear/linear_classification.md": "253c733f83a830b2b9ed1f219f94df78bbdf954ff4eabea1e32a5170cc94685c",
    "linear/linear_optimization.md": "027a135238cd2d7a1665fa04d5d08226851025ed96c92c63c2be1c71b64c2a83",
    "linear/linear_regression.md": "4ad2685c7c3d036cb40567175ad9f7a987654b31443545e15703a3e5d56c3d3f",
    "random_forest/rf_classification.md": "6f3516dc3655e3ce5db1e32c7089508581fc9341f119fdef40fc27faa1d5c120",
    "random_forest/rf_optimization.md": "50b2cbfad86219f4d7c48182670e23c565ad22cef6562d57946497f23ae15293",
    "random_forest/rf_regression.md": "0c857531f68501271c1de5118c7a936a356bb85eeb63197b73b7d089ef47f8a0",
}
METADATA_SHA256 = {
    "ann": "f2fe75d7ba5a0a3cfd5d8c4ef4d72fd1ccde9f70fadabd459215e00543bd2ec3",
    "linear": "6855d3812b4f297b39949a953b3afc561e82ef52a8c4022859f4dede5c5bff60",
    "random_forest": "48041db7d26fe5f1715f26ae3bc565a87962df732725ce6c7ed34545451e6869",
}
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0002fa1f]")
HEADING = re.compile(r"^#{1,6}\s")
CONTRACT = re.compile(r"^\s*# (?:选定列|选定方案|Selected columns|Selected plan):")
COLUMNS = {
    "单价x数量": "unit_price_x_quantity", "单价": "unit_price", "数量": "quantity",
    "金额_log": "amount_log", "金额": "amount", "利润率": "profit_margin",
    "利润": "profit", "销售额": "sales",
}


def require(condition, detail=""):
    if not condition:
        raise AssertionError(detail)


def chinese_digest(path):
    """Reverse the language constraint and T13.1 terminology to compare original bytes."""
    raw = skill_baseline_bytes(path, 'zh')
    count = {'ml_optimization.md': 2, 'linear_optimization.md': 1, 'rf_optimization.md': 1}.get(path.name)
    if count is not None:
        require(raw.count('交付评审'.encode()) == count, str(path))
        raw = raw.replace('交付评审'.encode(), '外评审'.encode())
    return sha256(raw).hexdigest()


def sections(text):
    headings, contracts, prose, code, blocks, fences = [], [], [], [], [], []
    inside, current = False, []
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fences.append(line)
            if inside:
                blocks.append("\n".join(current))
                current = []
            inside = not inside
            continue
        if inside:
            current.append(line)
        if CONTRACT.match(line):
            contracts.append(line)
        elif not inside and HEADING.match(line):
            headings.append(line)
        elif inside:
            code.append((number, line))
        else:
            prose.append((number, line))
    require(not inside, "Unclosed code fence")
    return headings, contracts, prose, code, blocks, fences


def compare_ast(left, right):
    """Allow only localized string literals; identifiers, APIs, numbers and flow stay exact."""
    require(type(left) is type(right), (type(left), type(right)))
    if isinstance(left, ast.Constant) and isinstance(left.value, str):
        require(isinstance(right.value, str))
        if left.value in COLUMNS:
            require(right.value == COLUMNS[left.value], (left.value, right.value))
        elif CJK.search(left.value) or "）" in left.value:
            require(bool(right.value) and not CJK.search(right.value), right.value)
        else:
            require(left.value == right.value, (left.value, right.value))
    elif isinstance(left, ast.AST):
        for key, value in ast.iter_fields(left):
            compare_ast(value, getattr(right, key))
    elif isinstance(left, list):
        require(len(left) == len(right))
        for a, b in zip(left, right):
            compare_ast(a, b)
    else:
        require(left == right, (left, right))


def run_code(code, env, pd, frame=None):
    output = io.StringIO()

    def read_csv(path):
        require(path == "synthetic.csv" and frame is not None, str(path))
        return frame.copy(deep=True)

    with patch.object(pd, "read_csv", side_effect=read_csv), \
            patch("socket.create_connection", side_effect=AssertionError("Offline verification")), \
            warnings.catch_warnings(), redirect_stdout(output):
        warnings.simplefilter("ignore", FutureWarning)
        exec(compile(code, "<T03 synthetic example>", "exec"), env)
    return output.getvalue()


def fixture(task, np, pd):
    rng = np.random.default_rng(0)
    n = 120
    x = rng.normal(size=n)
    y = 50000 + x * 10000 if task == "regression" else np.arange(n) % (2 if task == "binary_cls" else 3)
    frame = pd.DataFrame({
        "feature": x, "target_copy": y, "category": [f"Group {i % 4}" for i in range(n)],
        "target": y, "event_time": pd.date_range("2026-01-01", periods=n),
        "order_id": [f"ORD-{i}" for i in range(n)],
    })
    frame.loc[0, "feature"] = np.nan
    frame.loc[1, "category"] = None
    frame.loc[2, "target"] = np.nan
    return frame


def compare_assets(left, right, np):
    names = {p.name for p in left.iterdir()}
    require(names == {p.name for p in right.iterdir()}, "Output filenames changed")
    for name in names:
        a, b = left / name, right / name
        require(a.stat().st_size > 0 and b.stat().st_size > 0, name)
        if a.suffix == ".json":
            require(json.loads(a.read_text(encoding="utf-8")) == json.loads(b.read_text(encoding="utf-8")), name)
        elif a.suffix == ".npz":
            with np.load(a) as av, np.load(b) as bv:
                require(av.files == bv.files)
                for key in av.files:
                    np.testing.assert_array_equal(av[key], bv[key])
        elif a.suffix == ".png":
            require(a.read_bytes() == b.read_bytes(), name)


def verify_pipeline(blocks, task, test_split, temp_root, np, pd, torch, check):
    frame = fixture(task, np, pd)
    environments = []
    outputs = []
    for lang in (0, 1):
        out = temp_root / f"pre_{task}_{test_split}_{lang}"
        out.mkdir()
        env = {
            "__name__": "__t03_example__", "DATA_PATH": "synthetic.csv", "TARGET_COLUMN": "target",
            "NUMERIC_FEATURES": ["feature", "target_copy", "event_time"],
            "CATEGORICAL_FEATURES": ["category"], "TASK_TYPE": task,
            "TEST_SPLIT": test_split, "VAL_SPLIT": 0.2, "OUTPUT_DIR": str(out),
        }
        outputs.append(run_code(blocks["_shared/ml_preprocessing.md"][lang][0], env, pd, frame))
        environments.append(env)

    def preprocessing():
        a, b = environments
        for key in ("X_train", "X_val", "X_test", "y_train", "y_val", "y_test"):
            np.testing.assert_array_equal(a[key], b[key])
        require(a["feature_cols"] == b["feature_cols"])
        require("order_id" not in b["feature_cols"] and "event_time" not in b["feature_cols"])
        require(not CJK.search(outputs[1]), outputs[1])
        require("Warning: dropping" in outputs[1] and "possible label leakage" in outputs[1], outputs[1])
        compare_assets(Path(a["OUTPUT_DIR"]), Path(b["OUTPUT_DIR"]), np)

    check(f"preprocessing {task}, test={test_split}: arrays/assets/English warnings", preprocessing)
    for family, prefix in (("ann", "ann"), ("linear", "linear"), ("random_forest", "rf")):
        kind = "regression" if task == "regression" else "classification"
        name = f"{family}/{prefix}_{kind}.md"

        def training():
            trained, stdout = [], []
            for lang, pre in enumerate(environments):
                out = temp_root / f"{family}_{task}_{test_split}_{lang}"
                out.mkdir()
                # The real training examples load target_scaler from OUTPUT_DIR.
                target_scaler = Path(pre["OUTPUT_DIR"]) / "target_scaler.pkl"
                if target_scaler.exists():
                    (out / target_scaler.name).write_bytes(target_scaler.read_bytes())
                env = {**pre, "OUTPUT_DIR": str(out), "BATCH_SIZE": 16, "HIDDEN_LAYERS": [8],
                       "DROPOUT_P": 0.1, "USE_BATCHNORM": False, "ACTIVATION": "tanh" if test_split else "relu",
                       "WEIGHT_INIT": "xavier" if test_split else "kaiming", "USE_CLASS_WEIGHT": True,
                       "OPTIMIZER": {"regression": "rmsprop", "binary_cls": "adam", "multi_cls": "sgd"}[task],
                       "LEARNING_RATE": 0.01, "WEIGHT_DECAY": 0.0001, "LOSS_FUNCTION": "smooth_l1",
                       "GRAD_CLIP": 1.0, "NUM_EPOCHS": 3, "EARLY_STOP_PATIENCE": 1,
                       "USE_EARLY_STOPPING": True, "C": 1.0, "CLASS_WEIGHT": "balanced", "MAX_ITER": 100,
                       "RANDOM_SEED": 0, "ALPHA": 1.0 if test_split else 0.0,
                       "N_ESTIMATORS": 8, "MAX_DEPTH": 3, "MIN_SAMPLES_LEAF": 2, "MAX_FEATURES": 1.0}
                stdout.append(run_code(blocks[name][lang][0], env, pd))
                trained.append(env)
            a, b = trained
            require(a["metrics"] == b["metrics"], name)
            require(not CJK.search(stdout[1]), stdout[1])
            require(("test_n_samples" in b["metrics"]) == bool(test_split))
            if family == "ann":
                for key, value in a["model"].state_dict().items():
                    require(torch.equal(value, b["model"].state_dict()[key]), key)
            else:
                np.testing.assert_array_equal(a["model"].predict(a["X_val"]), b["model"].predict(b["X_val"]))
            compare_assets(Path(a["OUTPUT_DIR"]), Path(b["OUTPUT_DIR"]), np)

        check(f"{name} {task}, test={test_split}: metrics/models/plots/assets", training)


def main():
    passed = failed = 0

    def check(label, action):
        nonlocal passed, failed
        try:
            action()
        except Exception as error:
            failed += 1
            print(f"FAIL {label}: {type(error).__name__}: {error}")
        else:
            passed += 1
            print(f"PASS {label}")

    check("scope: exactly ten paired ML Markdown bases", lambda: require(
        {p.relative_to(SKILLS / "ml").as_posix() for p in (SKILLS / "ml").rglob("*.md")}
        == set(ZH_SHA256)
        == {p.relative_to(SKILLS / "en/ml").as_posix() for p in (SKILLS / "en/ml").rglob("*.md")}))
    for family, digest in METADATA_SHA256.items():
        for root in (SKILLS / "ml", SKILLS / "en/ml"):
            check(f"{root.relative_to(SKILLS)}/{family}/model.yaml unchanged", lambda: require(
                sha256((root / family / "model.yaml").read_bytes()).hexdigest() == digest))
    blocks = {}
    for name, digest in ZH_SHA256.items():
        source, english = SKILLS / "ml" / name, SKILLS / "en/ml" / name
        check(f"{name}: paired files", lambda: require(source.is_file() and english.is_file()))
        if not source.is_file() or not english.is_file():
            continue
        check(f"{name}: Chinese baseline preserved", lambda: require(chinese_digest(source) == digest))
        source_text, english_text = source.read_text(encoding="utf-8"), english.read_text(encoding="utf-8")
        zh, en = sections(source_text), sections(english_text)
        blocks[name] = zh[4], en[4]
        check(f"{name}: all headings translated in order", lambda: require(expected_headings(source_text) == actual_headings(english_text)))
        check(f"{name}: full contract lines translated", lambda: require([english_contract(line) for line in zh[1]] == en[1]))
        check(f"{name}: English prose", lambda: require(not [(n, s) for n, s in en[2] if CJK.search(s)]))
        check(f"{name}: English code/comments except contracts", lambda: require(not [(n, s) for n, s in en[3] if CJK.search(s)]))
        check(f"{name}: fences unchanged", lambda: require(zh[5] == en[5]))

        def syntax():
            require(len(zh[4]) == len(en[4]))
            for a, b in zip(zh[4], en[4]):
                compare_ast(ast.parse(a), ast.parse(b))

        check(f"{name}: Python syntax/identifiers/parameters/computation unchanged", syntax)

    with TemporaryDirectory(prefix="verify_i18n_T03_") as tmp, patch.dict(os.environ, {"MPLCONFIGDIR": str(Path(tmp) / "mpl")}):
        import numpy as np
        import pandas as pd
        import torch
        torch.set_num_threads(1)
        for task in ("regression", "binary_cls", "multi_cls"):
            for test_split in (0.0, 0.2):
                verify_pipeline(blocks, task, test_split, Path(tmp), np, pd, torch, check)
        for name in ("linear/linear_optimization.md", "random_forest/rf_optimization.md"):
            def feature_example():
                original = pd.DataFrame({"单价": [2., 3.], "数量": [4., 5.], "金额": [8., 15.],
                                         "利润": [1., 2.], "销售额": [0., 10.]})
                frames = []
                for lang in (0, 1):
                    env = {"df": original.copy() if lang == 0 else original.rename(columns=COLUMNS), "np": np}
                    run_code(blocks[name][lang][0], env, pd)
                    frames.append(env["df"])
                pd.testing.assert_frame_equal(frames[0].rename(columns=COLUMNS), frames[1])
            check(f"{name}: translated example columns preserve calculations", feature_example)

    print(f"\nT03: {passed} passed, {failed} failed; 9 executable blocks, 26 paired runtime cases.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
