"""Stage a whole CatBoost round before exposing it to the optimizer."""
import base64
import hashlib
import json
from time import monotonic
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from v3.infra.i18n import t
from ..config import mining_config
from ..catboost_plan import TRAIN_CODE, check_fit_code
from .train_codegen import config_header_for, SANDBOX_DATA_PATH
from .sandbox_train import _fetch_file_b64


ASSETS = {"model.cbm": "model_path", "metrics.json": "metrics_path",
          "training_manifest.json": "manifest_path", "feature_cols.json": "feature_cols_path",
          "loss_curve.png": "loss_curve_path", "checksums.json": "checksums_path",
          "validation.json": "validation_path", "validation_rows.json": "validation_rows_path"}


def execute(manager, state, writer, *, run_training=None):
    token = uuid4().hex
    remote = f"/home/daytona/data/round_{token}"
    parent = Path("output") / state["thread_id"] / "catboost_rounds"
    parent.mkdir(parents=True, exist_ok=True)
    try:
        code = state.get("training_code", "")
        legacy = code == TRAIN_CODE and not state.get("training_code_skill")
        issues = [] if legacy else check_fit_code(code, state["training_plan"].get("task_type"))
        if issues or state.get("preprocessing_code"):
            return {"train_error": "; ".join(issues) or "Unexpected CatBoost preprocessing code",
                    "code_retry": state.get("code_retry", 0) + 1}
        if not state.get("model_artifacts"):
            setup = manager.run_code(
                "import pathlib, subprocess, sys\n"
                "subprocess.run([sys.executable,'-m','pip','install','catboost==1.2.10','scikit-learn==1.5.2'], check=True, capture_output=True)\n"
                "pathlib.Path('/home/daytona/data/ming_cb').mkdir(exist_ok=True)\n"
                "print('READY')", timeout=300)
            if "READY" not in setup.stdout:
                raise RuntimeError(setup.stderr)
            for name in ("catboost_input.py", "catboost_training.py"):
                module = Path(__file__).resolve().parents[1] / name
                manager.upload_file(str(module), f"/home/daytona/data/ming_cb/{name}")
                stage = "preprocessing" if name == "catboost_input.py" else "training"
                writer({"type": "code_token", "stage": stage,
                        "content": f"# ming_cb/{name}\n" + module.read_text(encoding="utf-8")})
                writer({"type": "code_done", "stage": stage})
        if code != TRAIN_CODE:
            code += ("\nfrom ming_cb.catboost_training import train_round\n"
                     "train_round(DATA_PATH, OUTPUT_DIR, INSIGHT, PLAN, fit_model=fit_model)")
        script = ("import sys\nsys.path.insert(0, '/home/daytona/data')\n" +
                  config_header_for(state, SANDBOX_DATA_PATH, remote) + code + "\nprint('ROUND_DONE')")
        writer({"type": "code_token", "stage": "training", "content": script})
        writer({"type": "code_done", "stage": "training"})
        started = monotonic()
        run = (run_training or manager.run_code)(script, timeout=mining_config.train_timeout)
        elapsed = monotonic() - started
        if "ROUND_DONE" not in run.stdout:
            error = t("mining.sandbox_train.training_execution_failed", v1=str(run.stderr)[-1500:])
            writer({"type": "error", "message": error})
            return {"train_error": error, "code_retry": state.get("code_retry", 0) + 1}
        snapshot = parent / token
        with TemporaryDirectory(dir=parent) as staging:
            local = Path(staging) / "round"
            local.mkdir()
            for name in ASSETS:
                data = _fetch_file_b64(manager, f"{remote}/{name}")
                if not data:
                    raise ValueError(f"Missing {name}")
                (local / name).write_bytes(data)
            hashes = json.loads((local / "checksums.json").read_bytes())
            for name in ASSETS.keys() - {"checksums.json"}:
                if hashlib.sha256((local / name).read_bytes()).hexdigest() != hashes[name]:
                    raise ValueError(f"Invalid {name}")
            manifest = json.loads((local / "training_manifest.json").read_bytes())
            previous = (state.get("model_artifacts") or {}).get("manifest_path")
            if previous:
                old = json.loads(Path(previous).read_bytes())
                if any(old[k] != manifest[k] for k in ("content_sha256", "split_sha256", "target")):
                    raise ValueError("CatBoost validation set changed")
            metrics = json.loads((local / "metrics.json").read_bytes())
            chart = base64.b64encode((local / "loss_curve.png").read_bytes()).decode()
            local.rename(snapshot)
        writer({"type": "train_done", "metrics": metrics, "charts": ["loss_curve"],
                "sandbox_train_seconds": round(elapsed, 3),
                "training_codegen_llm_calls": int(bool(state.get("training_code_skill"))
                                                  and not state.get("training_code_reused"))})
        return {"train_metrics": metrics, "diagnostic_charts": {"loss_curve": chart},
                "model_artifacts": {k: str(snapshot / name) for name, k in ASSETS.items()},
                "validation_id": f"{manifest['content_sha256']}:{manifest['split_sha256']}",
                "training_data_sha256": manifest["content_sha256"],
                "train_error": None}
    except Exception as error:
        message = t("mining.sandbox_train.training_execution_failed", v1=str(error)[:350])
        writer({"type": "error", "message": message})
        return {"train_error": message, "sandbox_dead": True}
