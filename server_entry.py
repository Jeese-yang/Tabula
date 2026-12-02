"""Backend startup entry for PyInstaller packaging (do not use it for development; for development, continue to use python -m v3.main).
Why create this file separately instead of using v3/main.py as the entry directly: - v3 is a package, and main.py is full of relative imports (from .log_config import ...),
which causes ImportError if run directly as a script. - After packaging into an exe, several runtime tasks need to be handled,
and these should not be placed into v3 business code: 1) Change the working directory to the exe's directory — this way load_dotenv() looks for the .env in the same directory as the exe,
and os.makedirs("output") creates output in the same directory, matching the "manually copy .env to the backend folder" workflow. 2)
When packaged with noconsole, sys.stdout/stderr may be None, which will crash uvicorn/loguru logging — so redirect as a safeguard. 3) Turn off uvicorn's reload (must be off in production,
and under PyInstaller reload will try to restart the frozen process and directly fail). 4) Imitate `python -m streamlit`:
infra/local_dashboard.py uses sys.executable -m streamlit run to start the dashboard. After freezing, sys.executable is this exe — without this handling, it would start a duplicate backend (competing on port 38471),
and the dashboard would never launch. Here, such calls are identified and redirected to streamlit's CLI. 5)
`--selfcheck`: build_exe.py uses this after packaging to verify critical dependencies,
bilingual texts/prompts, CatBoost source code, and whether lesson_wiki is truly included in the package
(missing packages/resources often fail silently, you won't know unless you run it). 6) Fix the crash in frozen state for environs.read_env, see _patch_environs_read_env.
"""
import multiprocessing
import os
import sys


def _resolve_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _guard_std_streams() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _patch_environs_read_env() -> None:
    try:
        from environs import Env
    except ImportError:
        return
    orig = Env.read_env
    if getattr(orig, "_frozen_patched", False):
        return

    def read_env(path=None, *args, **kwargs):
        if path is None:
            path = os.path.join(os.getcwd(), ".env")
        return orig(path, *args, **kwargs)

    read_env._frozen_patched = True
    Env.read_env = staticmethod(read_env)


def _run_streamlit(args: list[str]) -> None:
    if args and args[0] == "run" and not any(a.startswith("--global.developmentMode") for a in args):
        args = [*args, "--global.developmentMode=false"]
    from streamlit.web import cli as stcli
    sys.argv = ["streamlit", *args]
    sys.exit(stcli.main())


def _selfcheck() -> None:
    from pathlib import Path
    import re
    import shutil
    import tempfile
    import traceback

    tmp = tempfile.mkdtemp(prefix="ab_selfcheck_")
    os.chdir(tmp)
    os.environ["V3_ENV_FILE"] = os.path.join(tmp, ".env")

    mods = ["v3.main", "streamlit.web.cli", "plotly.express", "openpyxl",
            "torch", "catboost", "joblib", "langchain_chroma", "chromadb",
            "v3.lesson_wiki.adapter", "v3.ann_predict.export",
            "mcp.client.stdio", "langchain_mcp_adapters.client", "deepagents", "jsonschema",
            "fitz", "docx", "pptx", "xlrd", "charset_normalizer",
            "langchain_tavily",
            "scipy._external.array_api_compat.numpy.fft", "sklearn.preprocessing"]
    failed = 0
    for m in mods:
        try:
            __import__(m)
            print(f"[selfcheck] OK    {m}", flush=True)
        except Exception:                                   # noqa: BLE001
            failed += 1
            print(f"[selfcheck] FAIL  {m}\n{traceback.format_exc()}", flush=True)

    try:
        from v3.infra import i18n as _i18n
        old_lang = os.environ.get("APP_LANG")
        try:
            for lang in ("zh", "en"):
                os.environ["APP_LANG"] = lang
                val = _i18n.t("settings.base_url.label")
                if not val or val == "settings.base_url.label":
                    raise RuntimeError(f"i18n({lang}) 缺失或未加载，目录={_i18n.i18n_dir()}")
        finally:
            if old_lang is None:
                os.environ.pop("APP_LANG", None)
            else:
                os.environ["APP_LANG"] = old_lang
        print(f"[selfcheck] OK    i18n zh/en ({_i18n.i18n_dir()})", flush=True)
    except Exception:                                       # noqa: BLE001
        failed += 1
        print(f"[selfcheck] FAIL  i18n zh/en\n{traceback.format_exc()}", flush=True)

    try:
        prompt_mods = [
            "v3.agents.prompts", "v3.analysis_agents.prompts", "v3.ann_agents.prompts",
            "v3.general_agents.prompts", "v3.graph.prompts", "v3.infra.prompts",
            "v3.mcp_studio.prompts", "v3.script_agents.prompts", "v3.viz_studio.prompts",
        ]
        marker_re = re.compile(r"<!-- prompt:([a-z_]+) -->\n")
        old_lang = os.environ.get("APP_LANG")
        try:
            for pm in prompt_mods:
                mod = __import__(pm, fromlist=["PROMPT_DIR", "load_prompt"])
                pdir = Path(mod.PROMPT_DIR)
                for lang in ("zh", "en"):
                    mds = sorted((pdir / lang).glob("*.md"))
                    if not mds:
                        raise FileNotFoundError(f"{pm} 缺少 {lang} 提示词: {pdir / lang}")
                    os.environ["APP_LANG"] = lang
                    m = marker_re.search(mds[0].read_text(encoding="utf-8"))
                    if not m:
                        raise ValueError(f"{mds[0]} 未找到 prompt 标记")
                    txt = mod.load_prompt(mds[0].stem, m.group(1))
                    if not txt.strip():
                        raise ValueError(f"{pm} 读取 {lang}/{mds[0].name}:{m.group(1)} 为空")
        finally:
            if old_lang is None:
                os.environ.pop("APP_LANG", None)
            else:
                os.environ["APP_LANG"] = old_lang
        print(f"[selfcheck] OK    prompts ({len(prompt_mods)} 组 zh/en)", flush=True)
    except Exception:                                       # noqa: BLE001
        failed += 1
        print(f"[selfcheck] FAIL  prompts\n{traceback.format_exc()}", flush=True)

    try:
        from v3.ann_agents import ml_models as _ml_models
        from v3.ann_agents.agents import catboost_sandbox as _cb_sb
        kinds = _ml_models.model_kinds()
        if "catboost" not in kinds:
            raise RuntimeError(f"model_kinds 缺少 catboost: {kinds}")
        cb_root = Path(_cb_sb.__file__).resolve().parents[1]
        for fname in ("catboost_input.py", "catboost_training.py"):
            fp = cb_root / fname
            if not fp.is_file():
                raise FileNotFoundError(f"冻结态缺少 CatBoost 沙箱源文件: {fp}")
        print(f"[selfcheck] OK    CatBoost 资产与模型清单 ({kinds})", flush=True)
    except Exception:                                       # noqa: BLE001
        failed += 1
        print(f"[selfcheck] FAIL  CatBoost 资产与模型清单\n{traceback.format_exc()}", flush=True)

    try:
        from v3.lesson_wiki.adapter import registered_intents
        intents = set(registered_intents())
        expected_intents = {"analysis", "general", "mining", "script"}
        if not expected_intents.issubset(intents):
            raise RuntimeError(f"lesson_wiki 适配器不完整: {sorted(intents)}")
        print(f"[selfcheck] OK    lesson_wiki adapters ({sorted(intents)})", flush=True)
    except Exception:                                       # noqa: BLE001
        failed += 1
        print(f"[selfcheck] FAIL  lesson_wiki adapters\n{traceback.format_exc()}", flush=True)

    try:
        if getattr(sys, "frozen", False):
            _patch_environs_read_env()
        from daytona_sdk import Daytona, DaytonaConfig
        Daytona(DaytonaConfig(api_key="selfcheck-dummy"))
        print("[selfcheck] OK    Daytona() 构造", flush=True)
    except Exception:                                       # noqa: BLE001
        failed += 1
        print(f"[selfcheck] FAIL  Daytona() 构造\n{traceback.format_exc()}", flush=True)


    model_dir = next((a for a in sys.argv[2:] if os.path.isdir(a)), None)
    if model_dir:
        try:
            from v3.ann_predict.inference import smoke_test
            r = smoke_test(model_dir)
            ok = bool(r.get("passed")) if isinstance(r, dict) else bool(getattr(r, "passed", False))
            print(f"[selfcheck] {'OK  ' if ok else 'FAIL'}  smoke_test({model_dir}) -> {r}", flush=True)
            failed += 0 if ok else 1
        except Exception:                                   # noqa: BLE001
            failed += 1
            print(f"[selfcheck] FAIL  smoke_test\n{traceback.format_exc()}", flush=True)

    print(f"[selfcheck] {'PASS' if failed == 0 else f'{failed} FAILED'}", flush=True)
    os.chdir(os.path.dirname(tmp))
    shutil.rmtree(tmp, ignore_errors=True)                  # loguru 句柄未关时删不干净，无害
    sys.exit(1 if failed else 0)


def main() -> None:
    multiprocessing.freeze_support()   # chromadb / torch 可能起子进程，冻结态必需
    _guard_std_streams()

    argv = sys.argv[1:]
    if argv[:2] == ["-m", "streamlit"]:
        _run_streamlit(argv[2:])
        return
    if argv[:1] == ["--selfcheck"]:
        _selfcheck()
        return

    base_dir = _resolve_base_dir()
    os.chdir(base_dir)

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    from dotenv import load_dotenv
    load_dotenv(os.path.join(base_dir, ".env"))

    if getattr(sys, "frozen", False):
        _patch_environs_read_env()


    from v3.main import app
    from v3.infra.env_file import backend_port
    import uvicorn

    host = os.getenv("BACKEND_HOST", "127.0.0.1")
    uvicorn.run(app, host=host, port=backend_port(), reload=False, log_level="info")


if __name__ == "__main__":
    main()
