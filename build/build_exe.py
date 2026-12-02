"""后端打包脚本 —— PyInstaller 冻结成 onedir，产出一份可以直接交给 Inno Setup 的干净目录。

用法（仓库根，用项目 venv 跑）：
    python build\\build_exe.py                     # 增量，输出到默认的 packaged\\dist
    python build\\build_exe.py --clean             # 清掉旧中间产物重来（改了依赖时用）
    python build\\build_exe.py --dist D:\\xxx\\packaged\\dist   # 打包项目隔离出去后，指向它的 dist
    python build\\build_exe.py --skip-selfcheck

★ 不能用 `python -m build.build_exe`：venv 里装着 PyPA 的 `build` 包（site-packages\\build），
  -m build 会先命中那个包而不是本目录，报 No module named build.build_exe。直接按文件路径跑。

产物（Inno 只认这两样）：
    <dist>/AnalysisBackend/         ← 整个目录装到 {app}\\backend
        AnalysisBackend.exe
        _internal/                   PyInstaller 依赖（只读）
        skills/                      内置 skill（运行时可读写：生成变体、注册表都写这）
    <dist>/env.template             ← 安装时落成 {app}\\backend\\.env（已存在则不覆盖）

为什么 .env 不放进 AnalysisBackend/：
  设置页（/settings）会原地改写 exe 同级的 .env。模板若放在程序目录里，Inno 用
  `recursesubdirs ignoreversion` 整目录复制时会在升级安装时把用户填好的密钥覆盖掉。
  拆成单独文件，Inno 才能对它单独用 onlyifdoesntexist。

相对旧版 exe_builder.py 的改动：
  · 补收集 streamlit / plotly / openpyxl：仪表盘的 app.py 由冻结的 exe 自己执行
    （server_entry 接管 `-m streamlit`），app.py 里 import 的包静态分析看不到，必须整包收。
  · 补 torch（预测子系统在函数内 import）、langchain_chroma（漏了是向量检索静默降级）。
  · skills 只发内置件：_registry.json 写空表。开发机的注册表引用着本机 generated/ 下的
    变体，原样拷过去等于把开发数据发给用户（且那些路径在用户机上不存在）。
    _trials.json / _registry_archive.json 同理不发。
  · env.template 由 .env.example 生成，占位值（sk-your-key-here 之类）清空 —— 非空占位
    会让设置页的"缺必填项"检查放行，用户第一次用就拿假密钥去调 API。
  · 打完自动跑 `AnalysisBackend.exe --selfcheck`（在临时目录里，不污染产物）。
  · 关 UPX：压 torch / numpy 的 DLL 会导致运行时加载失败，换来的体积收益很小。
  · 清掉产物里的运行期目录（output/logs/memory/history/.env）：有人在 dist 里双击测过
    exe 就会生成它们，不清就会被 Inno 一起打进安装包。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# ---- 路径锚点 ----
BUILD_DIR = Path(__file__).resolve().parent
REPO_ROOT = BUILD_DIR.parent
V3_DIR = REPO_ROOT / "v3"
ENTRY = REPO_ROOT / "server_entry.py"
SKILLS_SRC = V3_DIR / "skills"
CHANGELOG_SRC = V3_DIR / "changelog"
I18N_SRC = V3_DIR / "i18n"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
WORK_DIR = BUILD_DIR / "_pyi_work"
# 输出目录 = 打包项目的 dist\（Tabula.iss 只读那里）。
# ★ 打包项目以后会和后端分成两个目录，所以用 --dist 指定；默认值只是现在两者还在同一仓库时的位置。
DEFAULT_DIST = REPO_ROOT / "packaged" / "dist"
DIST_DIR = DEFAULT_DIST
ENV_TEMPLATE = DIST_DIR / "env.template"

NAME = "AnalysisBackend"

# ---- 需要整包收集的库（动态 import / 数据文件 / 元数据，静态分析抓不全）----
COLLECT_ALL = [
    # langchain 系靠 importlib.metadata 入口点发现插件，少一个就是运行时 ModuleNotFoundError
    "langchain", "langchain_core", "langchain_community", "langchain_openai",
    "langchain_text_splitters", "langgraph", "langgraph_checkpoint",
    "langgraph_prebuilt", "langgraph_sdk",
    # ★ langchain_chroma：漏了不崩，是教训向量检索永久静默降级成规则检索（2026-09-15 实测）
    "chromadb", "langchain_chroma",
    "pydantic", "tiktoken", "tiktoken_ext",
    "sse_starlette", "uvicorn", "matplotlib", "pandas", "numpy",
    "dotenv", "daytona", "daytona_sdk", "tavily",
    # ★ 仪表盘：app.py 由冻结 exe 执行，它的 import 只有运行时才知道
    #   streamlit 还带前端静态资源（static/），不 collect-all 页面是白的
    "streamlit", "plotly", "openpyxl",
    # ★ CatBoost 模型训练/本地交付验证与预测（带 _catboost.pyd 原生库；缺包则 model_kinds 自动隐藏 CatBoost）
    "catboost",
    # ★ MCP 工坊 / 通用助手（2026-10-15 补）：这两个只在函数里 import，selfcheck 的
    #   `import v3.main` 走不到，漏了不报错，点进功能才 ModuleNotFoundError
    "mcp", "langchain_mcp_adapters", "deepagents", "jsonschema",
    # ★ 通用助手 read_document（2026-10-18 补）：documents.py 里函数内 import，同上走不到。
    #   pptx / docx 带 .xml 模板数据文件（新建文档要用），只收 .py 会在读文件时报找不到 default.pptx
    "fitz", "pymupdf", "docx", "pptx", "xlrd",
    # ★ 通用助手 web_search（2026-10-20）：web_search.py 函数内 import langchain_tavily。
    #   以前 Tabula 的 web_search_agent 也 import 它，删了那个文件之后就没有别处带进包了
    "langchain_tavily",
]

COPY_METADATA = [
    "langchain", "langchain_core", "langgraph", "numpy", "pandas",
    "tqdm", "regex", "requests", "pyyaml", "streamlit",
]

# venv 里装着、但 v3 不 import、也没有别的包依赖它们的大件（uv pip show 的 Required-by 为空）。
# 被 collect-all 的库以"可选依赖"方式探测到就会整包带进来。polars 一个就 158MB。
# ⚠ pyarrow 不能排除：streamlit 硬依赖。
# ⚠ fitz / pymupdf 不能再排除：2026-10-18 起通用助手 read_document 用它读 pdf（约 +30MB）。
EXCLUDES = [
    "polars", "_polars_runtime_32",
    "matplotlib.tests", "numpy.tests", "pandas.tests", "torch.testing._internal",
]

HIDDEN_IMPORTS = [
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
    "encodings.idna",
    "yaml",    # viz 基座清单 _viz_bases.yaml，函数内 import
    "torch",   # ann_predict/inference.py 函数内 import；torch 有官方 hook，不必 collect-all
    "joblib",  # sklearn 模型（线性 / 随机森林）加载与保存
]

# 整包收子模块（只收 .py 子模块，不像 collect-all 带数据文件/二进制，体积影响小）。
# ★ 2026-10-16 真机：ANN 预测读 scaler.pkl 报 No module named
#   'scipy._external.array_api_compat.numpy.fft' → 冒烟测试/基线/预测全挂。
#   沙箱里训练的 sklearn 对象 pickle 时引用了这个子模块；本机代码从不 import 它，
#   PyInstaller 静态分析就漏掉了。pickle 反序列化需要的模块只有运行时才知道，所以
#   sklearn / scipy 子模块整包收。
COLLECT_SUBMODULES = ["scipy._external", "sklearn"]

# 打包产物里不该出现的运行期内容（相对 app 目录）
RUNTIME_LEFTOVERS = ["output", "logs", "memory", "history", ".env"]

# .env.example 里视为"占位"的值 —— 生成模板时清空
_PLACEHOLDER = re.compile(r"your[-_]|sk-your|<.*>|xxx", re.IGNORECASE)

# 开发态才对的部署项 —— 生成模板时强制清空，回到 _paths 的冻结态默认（exe 同级）。
# ★ 实测：.env.example 里 SKILLS_DIR=v3/skills，原样带进安装包后 skills 目录解析到
#   {app}\backend\v3\skills（不存在）→ viz 基座清单读不到，规划层没有任何图型。
_DEV_ONLY_KEYS = {"SKILLS_DIR", "HISTORY_DIR", "CHANGELOG_DIR", "V2_ENV_FILE", "V3_ENV_FILE"}


def _log(msg: str) -> None:
    print(f"[build_exe] {msg}", flush=True)


def _v3_add_data() -> list[tuple[Path, str]]:
    """v3 运行期需要随代码一起打进 _internal 的数据文件。

    1) 各子系统双语提示词目录 v3/*/prompts/{zh,en}/*.md（prompts.py 按 __file__ 相对定位）
    2) CatBoost 沙箱运行时会直接读取并上传磁盘上的 catboost_input.py / catboost_training.py 原文件
    """
    items: list[tuple[Path, str]] = []
    for pdir in sorted(V3_DIR.glob("*/prompts")):
        if pdir.is_dir():
            items.append((pdir, f"v3/{pdir.parent.name}/prompts"))
    for fname in ("catboost_input.py", "catboost_training.py"):
        src = V3_DIR / "ann_agents" / fname
        items.append((src, "v3/ann_agents"))
    return items


def _preflight() -> None:
    if not ENTRY.exists():
        sys.exit(f"[build_exe] 找不到入口 {ENTRY}")
    if not SKILLS_SRC.exists():
        sys.exit(f"[build_exe] 找不到 skills 目录 {SKILLS_SRC}")
    if not (I18N_SRC / "zh.json").is_file() or not (I18N_SRC / "en.json").is_file():
        sys.exit(f"[build_exe] 找不到双语文案 {I18N_SRC}/{{zh,en}}.json")
    for src, _dst in _v3_add_data():
        if not src.exists():
            sys.exit(f"[build_exe] 找不到待打包资源 {src}")
    if not ENV_EXAMPLE.exists():
        sys.exit(f"[build_exe] 找不到 {ENV_EXAMPLE}（env.template 由它生成）")
    if sys.prefix == sys.base_prefix:
        sys.exit("[build_exe] 请用项目 venv 运行：.venv/Scripts/python.exe build/build_exe.py")
    # 正在运行的旧 exe 会锁住 dist 里的文件，PyInstaller 清目录时报一个看不懂的 PermissionError。
    # ★ 只拦 dist 里那一份：装在别处的 Tabula（Excel 正在用的）不锁 dist，不该挡打包。
    if sys.platform.startswith("win"):
        target = str((DIST_DIR / NAME / f"{NAME}.exe").resolve()).lower()
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"Get-Process {NAME} -EA SilentlyContinue | ForEach-Object {{ $_.Path }}"],
            capture_output=True, text=True, errors="ignore").stdout
        if any(line.strip().lower() == target for line in out.splitlines()):
            sys.exit(f"[build_exe] {target} 正在运行，先关掉再打包")
    missing = []
    for m in ("PyInstaller", "streamlit", "plotly", "openpyxl", "torch", "catboost", "joblib", "langchain_chroma"):
        try:
            __import__(m)
        except ImportError:
            missing.append(m)
    if missing:
        sys.exit(f"[build_exe] venv 里缺包：{', '.join(missing)}（打出来也是缺的）")


def _run_pyinstaller(clean: bool) -> Path:
    import PyInstaller.__main__

    if clean:
        # ★ 只清自己的那份：dist 里还有前端复制进来的 net48\，整目录删会连带删掉
        for d in (WORK_DIR, DIST_DIR / NAME):
            if d.exists():
                _log(f"清理 {d}")
                shutil.rmtree(d)

    args: list[str] = [
        str(ENTRY),
        "--name", NAME,
        "--onedir",
        "--noconfirm",
        "--console",           # 由插件用隐藏窗口拉起；保留控制台方便手动双击排错
        "--noupx",
        "--distpath", str(DIST_DIR),
        "--workpath", str(WORK_DIR),
        "--specpath", str(BUILD_DIR),
        "--paths", str(REPO_ROOT),
    ]
    for src, dst in _v3_add_data():
        args += ["--add-data", f"{src}{os.pathsep}{dst}"]
    for m in COLLECT_ALL:
        args += ["--collect-all", m]
    for m in COPY_METADATA:
        args += ["--copy-metadata", m]
    for h in HIDDEN_IMPORTS:
        args += ["--hidden-import", h]
    for m in COLLECT_SUBMODULES:
        args += ["--collect-submodules", m]
    for x in EXCLUDES:
        args += ["--exclude-module", x]

    _log("PyInstaller 参数：\n  " + " ".join(args))
    PyInstaller.__main__.run(args)
    return DIST_DIR / NAME


# skills 里不进安装包的东西：
#   generated/            运行期生成的 skill 变体（开发机数据）
#   _trials.json / _registry_archive.json   变体的试用账本 / 归档，只记 generated/ 里的东西
#   _registry.json        单独写空表（见下）
#   previews 下的子目录    _verify_artifacts 之类的测试产物
_SKILLS_SKIP_TOP = {"generated", "_trials.json", "_registry_archive.json", "_registry.json",
                    "__pycache__"}


def _install_skills(app_dir: Path) -> None:
    """整棵 v2/skills 复制（general/、mcp/、previews/ 都要），只排除上面的运行期产物。

    ★ 2026-10-15：原先按白名单只拷 *.md + _viz_bases.yaml + previews，后来加的
      general/（通用助手 SKILL.md）和 mcp/（MCP 注册表 + 每个 server 的 SKILL.md）全漏了，
      MCP 工坊打开是空的。改成黑名单：新加的子目录默认就会进包。
    """
    dst = app_dir / "skills"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)

    def _ignore(dir_: str, names: list[str]) -> set[str]:
        here = Path(dir_).resolve()
        skip = {n for n in names if n == "__pycache__"}
        if here == SKILLS_SRC.resolve():
            skip |= {n for n in names if n in _SKILLS_SKIP_TOP}
        elif here == (SKILLS_SRC / "previews").resolve():
            skip |= {n for n in names if (here / n).is_dir()}
        return skip

    shutil.copytree(SKILLS_SRC, dst, ignore=_ignore, dirs_exist_ok=True)
    mds = sorted(dst.glob("*.md"))
    subdirs = sorted(p.name for p in dst.iterdir() if p.is_dir())

    # 空注册表：内置 skill 不登记在注册表里（直接按 .md 加载），注册表只记生成的变体
    version = 1
    reg_src = SKILLS_SRC / "_registry.json"
    if reg_src.exists():
        try:
            version = json.loads(reg_src.read_text(encoding="utf-8")).get("version", 1)
        except (ValueError, OSError):
            pass
    (dst / "_registry.json").write_text(
        json.dumps({"version": version, "skills": {}}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    (dst / "generated").mkdir(exist_ok=True)

    # 关键文件缺了直接失败：缺 _viz_bases.yaml = 图基工坊/规划层零图型，缺 mcp 注册表 = MCP 工坊空
    for must in ("_viz_bases.yaml", "previews/_demo.xlsx", "mcp/_mcp_servers.yaml",
                 "ml/catboost/model.yaml", "en/ml/catboost/model.yaml"):
        if (SKILLS_SRC / must).exists() and not (dst / must).exists():
            sys.exit(f"[build_exe] skills 复制不完整：缺 {must}")

    n_prev = sum(1 for _ in (dst / "previews").glob("*")) if (dst / "previews").is_dir() else 0
    _log(f"skills：{len(mds)} 个内置 .md，子目录 {subdirs}，{n_prev} 个预览文件，注册表已置空")


def _install_i18n(app_dir: Path) -> None:
    """双语文案 JSON 复制到 exe 同级 i18n/（v3/infra/i18n.py 冻结态读这里）。"""
    dst = app_dir / "i18n"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    jsons = sorted(I18N_SRC.glob("*.json")) if I18N_SRC.is_dir() else []
    for p in jsons:
        json.loads(p.read_text(encoding="utf-8"))   # 打包期校验 JSON 合法性
        shutil.copy2(p, dst / p.name)
    for must in ("zh.json", "en.json"):
        if not (dst / must).is_file():
            sys.exit(f"[build_exe] i18n 复制不完整：缺 {must}")
    _log(f"i18n：{[p.name for p in jsons]}")


def _install_changelog(app_dir: Path) -> None:
    """开发日志 .md 复制到 exe 同级 changelog/（_paths.get_changelog_dir 冻结态读这里）。"""
    dst = app_dir / "changelog"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    mds = sorted(CHANGELOG_SRC.glob("*.md")) if CHANGELOG_SRC.is_dir() else []
    for p in mds:
        shutil.copy2(p, dst / p.name)
    _log(f"changelog：{len(mds)} 篇")


def _write_env_template() -> None:
    """.env.example → env.template：保留注释和默认值，占位值清空。"""
    raw = ENV_EXAMPLE.read_text(encoding="utf-8-sig")
    out, blanked = [], []
    # key= 值 [空白#注释]：只把"值"换成空，行尾注释原样留（前面的空白也留，dotenv 认注释靠它）
    line_re = re.compile(r"^(\s*([A-Z][A-Z0-9_]*)\s*=)(\S*)(.*)$")
    for line in raw.splitlines():
        m = line_re.match(line)
        if m and m.group(3) and (_PLACEHOLDER.search(m.group(3)) or m.group(2) in _DEV_ONLY_KEYS):
            blanked.append(m.group(2))
            line = (m.group(1) + m.group(4)).rstrip()
            m = line_re.match(line)
        # ★ 空值 + 行尾注释（`KEY=   # 说明`）：python-dotenv 会把 "# 说明" 整个当成值
        #   （实测 .env.example 的 EMBEDDING_MODEL_NAME 就是这样），设置页会把注释显示成模型名。
        #   把注释挪到上一行。
        if m and not m.group(3) and m.group(4).strip().startswith("#"):
            out.append(m.group(4).strip())
            line = m.group(1)
        out.append(line)
    # CRLF：用户可能拿记事本打开
    ENV_TEMPLATE.write_text("\r\n".join(out) + "\r\n", encoding="utf-8")
    _log(f"env.template 已生成，清空的占位项：{', '.join(blanked) or '无'}")
    _check_template_clean()


def _check_template_clean() -> None:
    """模板会原样装到每个用户机器上 —— 有任何非空的 *KEY*/*TOKEN*/*SECRET* 就拒绝。"""
    from dotenv import dotenv_values
    vals = dotenv_values(ENV_TEMPLATE, encoding="utf-8-sig")
    leaked = [k for k, v in vals.items()
              if v and re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.IGNORECASE)]
    dev = [k for k in _DEV_ONLY_KEYS if vals.get(k)]
    if leaked or dev:
        ENV_TEMPLATE.unlink()
        sys.exit(f"[build_exe] env.template 不干净，已删除：密钥项有值 {leaked}，开发路径项有值 {dev}。"
                 f"检查 {ENV_EXAMPLE} 是否被换成了真实 .env")


def _strip_runtime_leftovers(app_dir: Path) -> None:
    for name in RUNTIME_LEFTOVERS:
        p = app_dir / name
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            _log(f"移除运行期目录 {p.name}/")
        elif p.exists():
            p.unlink()
            _log(f"移除运行期文件 {p.name}")


def _selfcheck(app_dir: Path) -> bool:
    exe = app_dir / f"{NAME}.exe"
    _log(f"自检：{exe.name} --selfcheck")
    try:
        r = subprocess.run([str(exe), "--selfcheck"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        _log("自检超时（600s）")
        return False
    lines = [l for l in (r.stdout + r.stderr).splitlines() if "[selfcheck]" in l or "Error" in l]
    print("\n".join(lines[-40:]))
    return r.returncode == 0


def _dir_size_mb(p: Path) -> float:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1024 / 1024


def main() -> None:
    ap = argparse.ArgumentParser(description="打包后端为 onedir exe（供 Inno Setup 使用）")
    ap.add_argument("--clean", action="store_true",
                    help="清掉 _pyi_work 与 <dist>\\AnalysisBackend 后重新打包")
    ap.add_argument("--skip-selfcheck", action="store_true", help="跳过打包后的导入自检")
    ap.add_argument("--dist", type=Path, default=DEFAULT_DIST,
                    help=f"输出目录（打包项目的 dist\\），默认 {DEFAULT_DIST}")
    ap.add_argument("--env-only", action="store_true",
                    help="只重新生成 env.template（不跑 PyInstaller，几秒钟）")
    a = ap.parse_args()

    global DIST_DIR, ENV_TEMPLATE
    DIST_DIR = a.dist.resolve()
    ENV_TEMPLATE = DIST_DIR / "env.template"
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    if a.env_only:
        if not ENV_EXAMPLE.exists():
            sys.exit(f"[build_exe] 找不到 {ENV_EXAMPLE}")
        _write_env_template()
        _log(f"模板：{ENV_TEMPLATE}")
        return

    _preflight()
    app_dir = _run_pyinstaller(a.clean)
    _install_skills(app_dir)
    _install_i18n(app_dir)
    _install_changelog(app_dir)
    _write_env_template()

    ok = True
    if not a.skip_selfcheck:
        ok = _selfcheck(app_dir)
    _strip_runtime_leftovers(app_dir)   # 放在自检之后：万一自检漏写到了 app 目录也一并清掉

    _log(f"产物：{app_dir}  ({_dir_size_mb(app_dir):.0f} MB)")
    _log(f"模板：{ENV_TEMPLATE}")
    if not ok:
        sys.exit("[build_exe] 自检失败 —— 产物不可发布，见上方 FAIL 项")
    _log("完成，可以交给 Inno Setup。")


if __name__ == "__main__":
    main()
