"""Exercise native CPU training and CBM portability using synthetic Excel workbooks."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor

from v3.ann_agents.catboost_input import prepare_features


TASKS = ("binary_cls", "multi_cls", "regression")
NUMERIC = ["金额"]
CATEGORICAL = ["channel"]


def excel_features(path):
    return prepare_features(pd.read_excel(path), NUMERIC, CATEGORICAL)


def train_examples(root):
    amount = np.arange(90)
    training = pd.DataFrame({"金额": amount, "channel": ["门店", "web", None] * 30})
    training["binary_cls"] = np.where(amount < 45, "低", "高")
    training["multi_cls"] = np.select([amount < 30, amount < 60], ["A", "中"], default="Z")
    training["regression"] = 5000 + amount * 12.5
    training.to_excel(root / "train.xlsx", index=False)
    training = pd.read_excel(root / "train.xlsx")
    features = prepare_features(training, NUMERIC, CATEGORICAL)
    pd.DataFrame({"channel": ["未见", None, "web"], "金额": [5, 45, None]}).to_excel(
        root / "predict.xlsx", index=False)
    query = excel_features(root / "predict.xlsx")
    for task in TASKS:
        estimator = CatBoostRegressor if task == "regression" else CatBoostClassifier
        model = estimator(iterations=35, depth=3, thread_count=2, random_seed=42,
                          task_type="CPU", verbose=False, allow_writing_files=False)
        model.fit(features, training[task], cat_features=CATEGORICAL)
        model.save_model(str(root / f"{task}.cbm"))
        reference = {"prediction": model.predict(query).reshape(-1).tolist()}
        if task != "regression":
            reference.update(classes=model.classes_.tolist(), probability=model.predict_proba(query).tolist())
        (root / f"{task}.json").write_text(json.dumps(reference), encoding="utf-8")


def verify_download(root):
    query = excel_features(root / "predict.xlsx")
    for task in TASKS:
        expected = json.loads((root / f"{task}.json").read_text(encoding="utf-8"))
        model = CatBoostRegressor() if task == "regression" else CatBoostClassifier()
        model.load_model(str(root / f"{task}.cbm"))
        actual = model.predict(query).reshape(-1)
        if task == "regression":
            np.testing.assert_allclose(actual, expected["prediction"], rtol=1e-12)
            assert np.all((actual >= 5000) & (actual <= 6200))
        else:
            np.testing.assert_array_equal(actual, expected["prediction"])
            np.testing.assert_array_equal(model.classes_, expected["classes"])
            np.testing.assert_allclose(model.predict_proba(query), expected["probability"], atol=1e-12)


def verify_application(root):
    from v3.ann_predict.inference import load_bundle, predict
    import shutil

    raw = pd.read_excel(root / "predict.xlsx")
    for task in TASKS:
        directory = root / task
        directory.mkdir()
        shutil.copyfile(root / f"{task}.cbm", directory / "model.cbm")
        expected = json.loads((root / f"{task}.json").read_text(encoding="utf-8"))
        result = predict(raw, load_bundle(str(directory), task_type=task), {})
        if task == "regression":
            np.testing.assert_allclose(result["values"], expected["prediction"], rtol=1e-12)
        else:
            np.testing.assert_array_equal(result["labels"], expected["prediction"])
            np.testing.assert_array_equal(result["class_names"], expected["classes"])
            np.testing.assert_allclose(result["proba"], expected["probability"], atol=1e-12)


class CatBoostRoundTrip(unittest.TestCase):
    def test_native_roundtrip(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            train_examples(root)
            verify_download(root)
            verify_application(root)


if __name__ == "__main__":
    unittest.main()
