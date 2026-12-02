"""Publish a complete winning round and verify it through the application predictor."""
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from ...ann_predict.inference import load_bundle, predict
from ..catboost_training import scores
from ..catboost_input import prepare_features, read_workbook
from .catboost_sandbox import ASSETS


def publish(assets, directory):
    destination = Path(directory)
    hashes = json.loads(Path(assets["checksums_path"]).read_bytes())
    with TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary) / "model"
        stage.mkdir()
        for name, key in ASSETS.items():
            path = stage / name
            shutil.copyfile(assets[key], path)
            if name != "checksums.json" and hashlib.sha256(path.read_bytes()).hexdigest() != hashes[name]:
                raise ValueError(f"Incomplete CatBoost snapshot: {name}")
        if destination.exists():
            for name in ASSETS:
                if (destination / name).read_bytes() != (stage / name).read_bytes():
                    raise ValueError("Conflicting CatBoost snapshot")
        else:
            stage.rename(destination)
    return {key: str(destination / name) for name, key in ASSETS.items()}


def verify(directory, file_path, metrics):
    directory = Path(directory)
    manifest = json.loads((directory / "training_manifest.json").read_bytes())
    if hashlib.sha256(Path(file_path).read_bytes()).hexdigest() != manifest["content_sha256"]:
        raise ValueError("Workbook digest mismatch")
    frame = read_workbook(file_path)
    task = manifest["task_type"]
    bundle = load_bundle(str(directory), task_type=task)
    rows = frame.iloc[manifest["split"]["val"]]
    table = json.loads((directory / "validation_rows.json").read_bytes())
    saved = pd.DataFrame.from_records(table["data"])
    for field in table["schema"]["fields"]:
        if field["type"] == "datetime":
            saved[field["name"]] = pd.to_datetime(saved[field["name"]], format="ISO8601")
    schema = manifest["schema"]
    numeric, categorical = schema["numeric"], schema["categorical"]
    pd.testing.assert_frame_equal(prepare_features(rows, numeric, categorical).reset_index(drop=True),
                                  prepare_features(saved, numeric, categorical), check_dtype=False)
    if task == "regression":
        np.testing.assert_allclose(rows[manifest["target"]], saved[manifest["target"]])
    else:
        np.testing.assert_array_equal(rows[manifest["target"]], saved[manifest["target"]])
    output = predict(rows, bundle, {})
    replay = predict(saved, bundle, {})
    expected = json.loads((directory / "validation.json").read_bytes())
    values = output["values"] if task == "regression" else output["labels"]
    if task == "regression":
        np.testing.assert_allclose(values, expected["prediction"])
        np.testing.assert_allclose(replay["values"], values)
    else:
        np.testing.assert_array_equal(values, expected["prediction"])
        np.testing.assert_array_equal(output["class_names"], expected["classes"])
        np.testing.assert_allclose(output["proba"], expected["probability"], atol=1e-10)
        np.testing.assert_allclose(replay["proba"], output["proba"], atol=1e-10)
    metric = metrics["primary_metric_name"]
    score = scores(task, rows[manifest["target"]], values)[metric]
    np.testing.assert_allclose(score, metrics["val_metric_final"], atol=1e-10)
    test = frame.iloc[manifest["split"]["test"]]
    held_out = {}
    if len(test) >= 2:
        output = predict(test, bundle, {})
        values = output["values"] if task == "regression" else output["labels"]
        held_out = {"test_" + k: v for k, v in scores(task, test[manifest["target"]], values).items()}
        held_out["test_n_samples"] = len(test)
    return {"passed": True, "n_samples": len(rows), "reason": f"{metric} = {score:.6f}"}, held_out
