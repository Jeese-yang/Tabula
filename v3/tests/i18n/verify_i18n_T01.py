"""T01 验收：APP_LANG + t() + 基座语言目录。离线，不读写生产 registry。

跑法：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.i18n.verify_i18n_T01

每个跟语言有关的断言都在子进程里跑：各模块在 import 时就把基座目录算好了，
同一进程里切 APP_LANG 测不出真实启动行为。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

V3 = Path(__file__).resolve().parents[2]
REPO = V3.parent
SKILLS = V3 / "skills"

_passed = _failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def run_py(code: str, lang: str | None, **extra_env) -> dict:
    """在干净子进程里跑 code，code 最后一行 print(json.dumps(...))。"""
    env = {k: v for k, v in os.environ.items() if k not in ("APP_LANG", "SKILLS_DIR")}
    env["PYTHONUTF8"] = "1"
    if lang is not None:
        env["APP_LANG"] = lang
    env.update(extra_env)
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=180)
    if r.returncode != 0:
        return {"_error": (r.stderr or r.stdout)[-800:]}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e:  # noqa: BLE001
        return {"_error": f"{e}: {r.stdout[-400:]}"}


print("== [1] get_lang ==")
_GL = "import json; from v3.infra.i18n import get_lang; print(json.dumps({'lang': get_lang()}))"
for raw, want in ((None, "zh"), ("en", "en"), ("EN", "en"), ("zh", "zh"), ("fr", "zh"), ("", "zh")):
    got = run_py(_GL, raw).get("lang")
    check(f"APP_LANG={raw!r} → {want}", got == want, str(got))
got = run_py(_GL, None, LANG="en_US.UTF-8").get("lang")
check("系统 LANG=en_US.UTF-8 不影响（只认 APP_LANG）", got == "zh", str(got))

print("== [2]-[4] t() ==")
_T = """
import json
from v3.infra import i18n as I
out = {"ready": I.t("common.ready"), "missing": I.t("不存在的.key")}
I._catalogs[I.get_lang()]["x"] = "共 {n} 项"
I._catalogs[I.get_lang()]["plain"] = "没有占位符"
I._catalogs[I.get_lang()]["badfmt"] = "缺参数 {m}"
out["fmt"] = I.t("x", n=1)
out["plain_kw"] = I.t("plain", n=1)
out["badfmt"] = I.t("badfmt", n=1)
print(json.dumps(out, ensure_ascii=False))
"""
zh = run_py(_T, "zh")
en = run_py(_T, "en")
check("zh: common.ready = 准备就绪", zh.get("ready") == "准备就绪", str(zh))
check("en: common.ready = Ready", en.get("ready") == "Ready", str(en))
check("缺 key 返回 key 本身且不抛", zh.get("missing") == "不存在的.key", str(zh.get("missing")))
check("'共 {n} 项' + n=1 → '共 1 项'", zh.get("fmt") == "共 1 项", str(zh.get("fmt")))
check("无占位符的文案传 kwargs 不抛", zh.get("plain_kw") == "没有占位符", str(zh.get("plain_kw")))
check("占位符对不上返回原文不抛", zh.get("badfmt") == "缺参数 {m}", str(zh.get("badfmt")))

_BROKEN = """
import json
from pathlib import Path
from v3.infra import i18n as I
I.i18n_dir = lambda: Path(r"%s")
print(json.dumps({"v": I.t("common.ready")}))
"""
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "zh.json").write_text("{ 坏 json", encoding="utf-8")
    r = run_py(_BROKEN % td, "zh")
    check("JSON 坏了按空表处理、不抛", r.get("v") == "common.ready", str(r))

zh_keys = set(json.loads((V3 / "i18n" / "zh.json").read_text(encoding="utf-8")))
en_keys = set(json.loads((V3 / "i18n" / "en.json").read_text(encoding="utf-8")))
check("zh.json 与 en.json key 集合相同", zh_keys == en_keys, str(zh_keys ^ en_keys))

print("== [5]-[7] 基座目录 ==")
_P = """
import json
from v3._paths import get_skills_dir, get_base_dir
from v3.agents import skill_loader as SL
from v3.agents import skill_gen_agent as SG
from v3.tools import skill_merge as SM
from v3.tools import skill_trials as ST
from v3.script_agents.agents import script_skill_gen as SS
from v3.ann_agents import ml_models as MM
from v3.agents.viz_bases import viz_bases_path
from v3.mcp_studio.registry import mcp_dir
from v3.viz_studio.preview import preview_dir
p = SL.builtin_skill_path("viz_category")
print(json.dumps({
  "root": str(get_skills_dir()), "base": str(get_base_dir()),
  "viz": str(p), "viz_head": p.read_text(encoding="utf-8").splitlines()[0],
  "ml": str(SL.builtin_skill_path("ann_classification")),
  "registry": str(SL.REGISTRY_FILE), "generated": str(SL.GENERATED_DIR),
  "gen_registry": str(SG.REGISTRY_FILE),
  "merge_base": str(SM._base_path("viz_trend")),
  "trials": str(ST.TRIALS_FILE),
  "script_base": str(SS.BASE_SKILL_PATH),
  "script_gen": str(SS.GENERATED_SCRIPT_DIR),
  "ml_kinds": MM.model_kinds(),
  "viz_yaml": str(viz_bases_path()),
  "mcp": str(mcp_dir()),
  "previews": str(preview_dir()),
}, ensure_ascii=False))
"""
zh = run_py(_P, None)
en = run_py(_P, "en")
for tag, r in (("zh", zh), ("en", en)):
    if "_error" in r:
        check(f"{tag}: 导入与路径解析", False, r["_error"])
if "_error" not in zh and "_error" not in en:
    root = str(SKILLS)
    orig_head = (SKILLS / "viz_category.md").read_text(encoding="utf-8").splitlines()[0]
    check("zh: viz_category → skills/viz_category.md（与改造前同一路径）",
          zh["viz"] == str(SKILLS / "viz_category.md"), zh["viz"])
    check("zh: 内容首行与原文一致", zh["viz_head"] == orig_head, zh["viz_head"])
    check("en: viz_category → skills/en/viz_category.md",
          en["viz"] == str(SKILLS / "en" / "viz_category.md"), en["viz"])
    check("en: ml 基座 → skills/en/ml/ann/",
          en["ml"] == str(SKILLS / "en" / "ml" / "ann" / "ann_classification.md"), en["ml"])
    check("zh: ml 基座 → skills/ml/ann/",
          zh["ml"] == str(SKILLS / "ml" / "ann" / "ann_classification.md"), zh["ml"])
    check("en: skill_merge 基座 → skills/en/", en["merge_base"] == str(SKILLS / "en" / "viz_trend.md"), en["merge_base"])
    check("en: 脚本基座 → skills/en/", en["script_base"] == str(SKILLS / "en" / "script_excel_tool.md"), en["script_base"])
    check("en: 训练模型清单仍能读到 3 种", sorted(en["ml_kinds"]) == sorted(zh["ml_kinds"]) and len(en["ml_kinds"]) == 3,
          f"{zh['ml_kinds']} / {en['ml_kinds']}")
    shared = ("root", "registry", "generated", "gen_registry", "trials", "script_gen", "viz_yaml", "mcp", "previews")
    for k in shared:
        check(f"两种语言共用根上的 {k}", zh[k] == en[k] and zh[k].startswith(root), f"zh={zh[k]} en={en[k]}")
    check("_registry.json 在 skills/ 根上", Path(en["registry"]) == SKILLS / "_registry.json", en["registry"])

print("== [8] SKILLS_DIR 覆盖仍生效、en 跟着走 ==")
with tempfile.TemporaryDirectory() as td:
    r = run_py("import json; from v3._paths import get_skills_dir, get_base_dir;"
               "print(json.dumps({'r': str(get_skills_dir()), 'b': str(get_base_dir())}))",
               "en", SKILLS_DIR=td)
    tdp = str(Path(td).resolve())
    check("SKILLS_DIR 覆盖根，en 基座在其下 en/", r.get("r") == tdp and r.get("b") == str(Path(tdp) / "en"), str(r))

print("== [9] en 副本完整、与 zh 一一对应 ==")
zh_files = sorted(p.relative_to(SKILLS).as_posix() for p in SKILLS.glob("*.md"))
zh_files += sorted(p.relative_to(SKILLS).as_posix() for d in ("ml", "general") for p in (SKILLS / d).rglob("*") if p.is_file())
missing = [f for f in zh_files if not (SKILLS / "en" / f).is_file()]
check(f"zh 的 {len(zh_files)} 个基座在 en/ 下都有", not missing, str(missing))
check("en/ 下没有 mcp/（工坊产物不分语言）", not (SKILLS / "en" / "mcp").exists())
check("en/ 下没有运行期文件", not any((SKILLS / "en" / n).exists() for n in
      ("_registry.json", "_trials.json", "_viz_bases.yaml", "generated", "previews")))

print("== [10] 设置项 ==")
from v3.infra import settings_schema as SSc  # noqa: E402
s = SSc.BY_KEY.get("APP_LANG")
check("APP_LANG 在清单里：enum zh/en、默认 zh、local、rebuild",
      s is not None and s.type == "enum" and s.options == ["zh", "en"] and s.default == "zh"
      and s.group == "local" and s.apply == "rebuild", str(s))

print()
print(f"汇总：PASS {_passed}  FAIL {_failed}")
sys.exit(1 if _failed else 0)
