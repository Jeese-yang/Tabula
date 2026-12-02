"""Live /route smoke test with synthetic data and isolated memory and registry."""
from contextlib import chdir, ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from dotenv import load_dotenv
from fastapi.testclient import TestClient


def main():
    repo = Path(__file__).resolve().parents[3]
    load_dotenv(repo / ".env")
    os.environ["SKILLS_DIR"] = str(repo / "v3/skills")
    os.environ["EMBEDDING_ENABLED"] = "false"
    rng = np.random.default_rng(42)
    units = rng.integers(1, 20, 350)
    price = rng.uniform(20, 30, 350)
    frame = pd.DataFrame({"units": units, "price": price, "channel": rng.choice(["门店", "web"], 350),
                          "sales": units * price + rng.normal(0, 4, 350)})
    workbook = BytesIO()
    frame.to_excel(workbook, index=False)
    with TemporaryDirectory() as tmp, chdir(tmp), ExitStack() as cleanup:
        from v3.main import app
        from loguru import logger
        cleanup.callback(logger.remove)
        client = TestClient(app)
        prompt = ("请训练 CatBoost 回归模型，目标列 sales。" if os.environ.get("APP_LANG") == "zh"
                  else "Train a CatBoost regression model with sales as the target.")
        response = client.post("/route", data={"message": prompt, "target_column": "sales"},
                               files={"file": ("sales.xlsx", workbook.getvalue())})
        response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        selected = any(e.get("model_kind") == "catboost" for e in events)
        models = client.get("/models").json()["models"]
        if not selected or not models:
            raise RuntimeError([(e.get("type"), e.get("message") or e.get("error")) for e in events
                                if e.get("type") in ("error", "interrupt", "progress") or e.get("error")][-10:])
        record = models[0]
        query = BytesIO()
        frame.drop(columns="sales").head(4).to_excel(query, index=False)
        result = client.post("/predict", data={"model_id": record["model_id"]},
                             files={"file": ("next.xlsx", query.getvalue())}).json()
        if result.get("n_rows") != 4:
            raise RuntimeError(result)
        print("PASS", os.environ.get("APP_LANG"), "route -> CatBoost -> models -> predict", record["metrics"])


if __name__ == "__main__":
    main()
