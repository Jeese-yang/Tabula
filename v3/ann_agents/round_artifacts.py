"""Publish the selected ANN/sklearn run at the existing model download location."""
import filecmp
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory


def publish_round(artifacts: dict, local_dir: str) -> dict:
    source = Path(artifacts["round_dir"])
    destination = Path(local_dir)
    already_published = destination.exists()
    if not already_published:
        with TemporaryDirectory(dir=destination.parent) as temp:
            stage = Path(temp) / "model"
            shutil.copytree(source, stage)
            for script in (destination.parent / "training_scripts").glob("train_script_r*.py"):
                shutil.copy2(script, stage / script.name)
            try:
                stage.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
                already_published = True
    if already_published:
        # A checkpoint replay or concurrent publisher must refer to the same assets.
        for asset in source.iterdir():
            published = destination / asset.name
            if not published.is_file() or not filecmp.cmp(asset, published, shallow=False):
                raise ValueError(f"Conflicting published round asset: {asset.name}")
    return {key: str(destination / Path(path).name)
            for key, path in artifacts.items() if key.endswith("_path")}
