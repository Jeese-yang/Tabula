"""Run the A1 synthetic workbook on Daytona and replay downloaded models locally."""
from importlib.metadata import version
from contextlib import chdir
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from dotenv import load_dotenv

from v3.infra.sandbox import DaytonaSandboxManager
from v3.tests.ann_agents.verify_catboost_roundtrip import TASKS, verify_download, verify_application


def main():
    load_dotenv()
    manager = DaytonaSandboxManager(api_key=os.environ["DAYTONA_API_KEY"])
    module_dir = Path(__file__).resolve().parents[2] / "ann_agents"
    root = "/home/daytona/data/a1"

    def run(script, timeout):
        result = manager.run_code(script, timeout=timeout)
        if not result.success:
            raise RuntimeError(result.stderr)
        return result.stdout.strip()

    try:
        manager.create_sandbox(f"catboost-a1-{uuid4().hex}")
        package = f"catboost=={version('catboost')}"
        print(run(f"""from pathlib import Path
import sys, subprocess, time
start = time.monotonic()
subprocess.run([sys.executable, '-m', 'pip', 'install', {package!r}], check=True, capture_output=True)
import catboost
print(catboost.__version__, round(time.monotonic()-start, 2), 'seconds')
Path({root!r}).mkdir()
""", 300))
        for name in ("catboost_input.py", "verify_catboost_roundtrip.py"):
            manager.upload_file(str(module_dir / name), f"{root}/{name}")
        print(run(f"""sys.path.insert(0, '/home/daytona/data')
from a1.verify_catboost_roundtrip import train_examples, verify_download
train_examples(Path({root!r}))
verify_download(Path({root!r}))
print('CPU training and reload passed')
""", 120))
        with TemporaryDirectory() as directory:
            local = Path(directory)
            names = ["predict.xlsx"] + [f"{t}.{ext}" for t in TASKS for ext in ("cbm", "json")]
            for name in names:
                data = manager.download_file(f"{root}/{name}", timeout=90)
                if not data:
                    raise RuntimeError(f"Missing artifact {name}")
                (local / name).write_bytes(data)
            verify_download(local)
            verify_application(local)
            print("Downloaded models passed local prediction replay")
            from v3.ann_agents.agents.catboost_sandbox import execute
            from v3.ann_agents.agents.catboost_delivery import publish, verify
            from v3.ann_agents.catboost_plan import baseline, TRAIN_CODE
            from v3.ann_agents.agents.train_codegen import SANDBOX_DATA_PATH
            workbook = local / "train.xlsx"
            workbook.write_bytes(manager.download_file(f"{root}/train.xlsx", timeout=90))
            manager.upload_file(str(workbook), SANDBOX_DATA_PATH)
            with chdir(local):
                for task in TASKS:
                    insight = {"task_type": task, "target_column": task, "numeric_features": ["金额"],
                               "categorical_features": ["channel"]}
                    state = {"thread_id": task, "task_type": task, "model_kind": "catboost",
                             "training_code": TRAIN_CODE, "mining_insight": insight, "training_plan": baseline(insight)}
                    outcome = execute(manager, state, lambda event: None)
                    if outcome.get("train_error"):
                        raise RuntimeError(outcome["train_error"])
                    delivery = Path("output") / task / "model"
                    publish(outcome["model_artifacts"], delivery)
                    smoke, test = verify(delivery, workbook, outcome["train_metrics"])
                    print(task, smoke["reason"], test)
    finally:
        manager.cleanup()


if __name__ == "__main__":
    main()
