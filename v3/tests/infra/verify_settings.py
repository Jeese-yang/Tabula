"""设置页接口验证（2026-09-29）。不调真实模型、不建沙箱。

运行：./.venv/Scripts/python.exe -m v3.tests.infra.verify_settings

  [1] 清单默认值 == 各子系统真实读取函数的默认值（清空环境逐项调）
  [2] .env 读写：注释 / 行尾注释 / CRLF / BOM / 引号 / 删除 / 追加 / 重复键
  [3] 设置接口：打码、校验、原子性、必填不能清空、重建钩子、来源校验
  [4] 测试连接：本机假 OpenAI 服务，用真 ChatOpenAI + with_structured_output 跑
      正常 / 401 / 模型不存在 / 地址 404 / 不调工具(None) / 字段类型错 / 参数非 JSON /
      内容错 / 不收图 / 看不见图 / 超时 / 429 / 500 / 连不上 / 地址格式错 / 缺项
  [5] main 接线：空 .env 能启动、/route 412、/health 标缺项、改模型后智能体被重建
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ★ 必须在 import 任何 v3 模块之前：指向临时 .env，免得读到/写坏开发机的真 .env、
#   也免得真凭证经 import 链传染进来（memory: dotenv_contagion_offline_tests）
_TMP = tempfile.mkdtemp(prefix="vset_")
_ENV = pathlib.Path(_TMP) / ".env"
os.environ["V3_ENV_FILE"] = str(_ENV)

from v3.infra import settings_schema as ss  # noqa: E402

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def section(t):
    print()
    print("=" * 60)
    print(t)
    print("=" * 60)


ALL_KEYS = [s.key for s in ss.SETTINGS]


def _clear_env():
    for k in ALL_KEYS:
        os.environ.pop(k, None)


# ================================================================
section("[1] 清单默认值与真实读取处一致")
# ================================================================
_clear_env()
from v3.ann_agents.config import mining_config as mc  # noqa: E402
from v3.ann_predict.config import predict_config as pc  # noqa: E402
from v3.config import embedding_config as ec, retry_config as rc  # noqa: E402
from v3.infra.history_store import _max_bytes  # noqa: E402
from v3.infra.local_dashboard import LocalDashboardManager  # noqa: E402
from v3.script_agents.config import script_config as sc  # noqa: E402
from v3.mcp_studio import probe as mp  # noqa: E402
from v3.mcp_studio import places as pl  # noqa: E402
from v3.general_agents import config as gc  # noqa: E402
from v3.general_agents import routes as gr  # noqa: E402
from v3.general_agents import memory as gm  # noqa: E402

READERS = {
    "MAX_CODE_RETRY": lambda: rc.max_code_retry,
    "MAX_VISUAL_RETRY": lambda: rc.max_visual_retry,
    "MAX_REVIEW_RETRY": lambda: rc.max_review_retry,
    "MAX_UI_DESIGN_RETRY": lambda: rc.max_ui_design_retry,
    "MAX_CLEANING_RETRY": lambda: rc.max_cleaning_retry,
    "MAX_GLOBAL_ITERATION": lambda: rc.max_global_iteration,
    "MIN_CHARTS": lambda: rc.min_charts,
    "RICHER_MIN": lambda: rc.richer_min,
    "RICHER_MAX": lambda: rc.richer_max,
    "REVIEW_PASS_SCORE": lambda: rc.review_pass_score,
    "MERGE_MIN_FINGERPRINTS": lambda: rc.merge_min_fingerprints,
    "SKILL_AUTO_MERGE": lambda: rc.skill_auto_merge,
    "EMBEDDING_ENABLED": lambda: ec.enabled,
    "EMBEDDING_MIN_SCORE": lambda: ec.min_score,
    "EMBEDDING_TOP_K": lambda: ec.top_k,
    "LESSON_ENGINE": lambda: __import__("v3.config", fromlist=["lesson_config"]).lesson_config.engine,
    "LESSON_PER_DECISION_LIMIT":
        lambda: __import__("v3.config", fromlist=["lesson_config"]).lesson_config.per_decision_limit,
    "LESSON_DEDUP_THRESHOLD":
        lambda: __import__("v3.config", fromlist=["lesson_config"]).lesson_config.dedup_threshold,
    "LESSON_DEDUP_TOP_K":
        lambda: __import__("v3.config", fromlist=["lesson_config"]).lesson_config.dedup_top_k,
    "LESSON_REVIEW_CHECKLIST":
        lambda: __import__("v3.config", fromlist=["lesson_config"]).lesson_config.review_checklist,
    # 存量缺口（基线就缺，T06 顺手补）：清单里有这项、此处没有对照读取函数
    "MODEL_ANN_MIN_ROWS":
        lambda: __import__("v3.ann_agents.agents.model_select", fromlist=["ann_min_rows"]).ann_min_rows(),
    "MINING_PASS_METRIC": lambda: mc.mining_pass_metric,
    "MINING_PASS_THRESHOLD": lambda: mc.mining_pass_threshold,
    "TEST_SPLIT": lambda: mc.test_split,
    "MAX_TRAIN_CODE_RETRY": lambda: mc.max_code_retry,
    "MAX_OPTIMIZE_ITERATION": lambda: mc.max_optimize_iteration,
    "MAX_MINING_GLOBAL_ITERATION": lambda: mc.max_global_iteration,
    "TRAIN_TIMEOUT": lambda: mc.train_timeout,
    "EARLY_STOP_PATIENCE": lambda: mc.early_stop_patience,
    "IMBALANCE_RATIO": lambda: mc.imbalance_ratio,
    "MIN_SAMPLES_TO_MODEL": lambda: mc.min_samples_to_model,
    "DEFAULT_NUM_EPOCHS": lambda: mc.default_num_epochs,
    "DEFAULT_BATCH_SIZE": lambda: mc.default_batch_size,
    "DEFAULT_LEARNING_RATE": lambda: mc.default_learning_rate,
    "OPTIMIZE_MIN_DELTA": lambda: mc.optimize_min_delta,
    "OPTIMIZE_STALL_PATIENCE": lambda: mc.optimize_stall_patience,
    "MAX_FEATURE_ATTEMPTS": lambda: mc.max_feature_attempts,
    "SANDBOX_AUTO_STOP_INTERVAL": lambda: mc.sandbox_auto_stop_interval,
    "SANDBOX_AUTO_DELETE_INTERVAL": lambda: mc.sandbox_auto_delete_interval,
    "PREDICT_MATCH_THRESHOLD": lambda: pc.match_threshold,
    "PREDICT_MATCH_MARGIN": lambda: pc.match_margin,
    "PREDICT_UNSEEN_CAT_RATIO": lambda: pc.unseen_cat_ratio,
    "PREDICT_DRIFT_STD": lambda: pc.drift_std,
    "PREDICT_MISSING_RATIO_DELTA": lambda: pc.missing_ratio_delta,
    "SMOKE_TEST_TOLERANCE": lambda: pc.smoke_test_tolerance,
    "SMOKE_TEST_MAX_ROWS": lambda: pc.smoke_test_max_rows,
    "SPLIT_DUMP_MAX_TRAIN": lambda: pc.split_dump_max_train,
    "SPLIT_DUMP_MAX_VAL": lambda: pc.split_dump_max_val,
    "SCRIPT_MAX_CODE_RETRY": lambda: sc.max_code_retry,
    "SCRIPT_MAX_REVIEW_RETRY": lambda: sc.max_review_retry,
    "SCRIPT_MAX_GLOBAL_ITER": lambda: sc.max_global_iteration,
    "SCRIPT_VERIFY_TIMEOUT": lambda: sc.verify_timeout,
    "SCRIPT_MAX_CONFIRM_ROUNDS": lambda: sc.max_confirm_rounds,
    "MCP_ALLOW_STDIO": lambda: mp.allow_stdio(),
    "MCP_FS_DIRS": lambda: ";".join(pl.extra_dirs()),
    "MCP_CONNECT_TIMEOUT": lambda: mp.connect_timeout(),
    "MCP_TRIAL_TIMEOUT": lambda: mp.trial_timeout(),
    "MCP_MAX_TRIALS": lambda: mp.max_trials(),
    "GENERAL_SHELL_BACKEND": lambda: gc.shell_backend(),
    "GENERAL_MAX_APPROVALS": lambda: gc.max_approvals(),
    "GENERAL_MAX_REPEAT": lambda: gc.max_repeat(),
    "GENERAL_MAX_TOOL_CALLS": lambda: gc.max_tool_calls(),
    "GENERAL_MAX_SECONDS": lambda: gc.max_seconds(),
    "GENERAL_REVIEW_TIMEOUT": lambda: gc.review_timeout(),
    "GENERAL_EXEC_TIMEOUT": lambda: gc.exec_timeout(),
    "GENERAL_SESSION_TTL": lambda: gr.session_ttl(),
    "GENERAL_MAX_SESSIONS": lambda: gr.max_sessions(),
    "GENERAL_MEMORY": lambda: gm.enabled(),
    "GENERAL_MODEL_CONTEXT": lambda: gm.model_context(),
    "DASHBOARD_IDLE_MINUTES": lambda: LocalDashboardManager.idle_seconds() / 60,
    "DASHBOARD_MAX_RUNNING": lambda: LocalDashboardManager.max_running(),
    "HISTORY_MAX_MB": lambda: _max_bytes() / 1024 / 1024,
    "APP_LANG": lambda: __import__("v3.infra.i18n", fromlist=["get_lang"]).get_lang(),
}
# 沙箱三个超时的默认值写在 create_sandbox 函数体里（_env_int("KEY", N)），
# 不建沙箱调不到 —— 这三个只能按源码核对，是本节唯一的“看字符串”判据。
_SANDBOX_SRC = (pathlib.Path(__file__).resolve().parents[2] / "infra" / "sandbox.py").read_text(encoding="utf-8")
for k in ("SANDBOX_CREATE_TIMEOUT", "SANDBOX_START_TIMEOUT", "SANDBOX_INIT_TIMEOUT"):
    READERS[k] = (lambda key: (lambda: next(
        int(line.split(",")[1].split(")")[0]) for line in _SANDBOX_SRC.splitlines()
        if f'_env_int("{key}"' in line)))(k)

bad = []
for s in ss.SETTINGS:
    if s.default == "" and s.type in ("str", "secret"):
        continue      # 没有默认值的（模型/密钥），不用比
    fn = READERS.get(s.key)
    if fn is None:
        bad.append(f"{s.key}: 没有对照的读取函数")
        continue
    got = fn()
    if isinstance(got, float) or isinstance(s.default, float):
        same = abs(float(got) - float(s.default)) < 1e-9
    else:
        same = got == s.default
    if not same:
        bad.append(f"{s.key}: 清单={s.default!r} 代码={got!r}")
check("★ 每个有默认值的配置项都和代码里的默认一致", not bad, "；".join(bad))
check("必填项正好四个", ss.REQUIRED_KEYS == ["BASE_URL", "API_KEY", "MODEL_NAME", "DAYTONA_API_KEY"],
      str(ss.REQUIRED_KEYS))
check("部署项不在清单里（前端改不到）",
      not {"SKILLS_DIR", "HISTORY_DIR", "BACKEND_HOST", "BACKEND_PORT"} & set(ALL_KEYS))
check("键不重复", len(ALL_KEYS) == len(set(ALL_KEYS)))
check("每项都挂在已知分组下", all(s.group in {g["id"] for g in ss.GROUPS} for s in ss.SETTINGS))
check("每项都有中文说明", all(s.label and len(s.desc) >= 6 for s in ss.SETTINGS))
check("enum 的默认值在选项里", all(s.default in s.options for s in ss.SETTINGS if s.type == "enum"))

tpl = ss.render_env_template()
from dotenv import dotenv_values  # noqa: E402
import io  # noqa: E402

parsed = dotenv_values(stream=io.StringIO(tpl))
check("★ 交付模板：必填项全为空", all(parsed.get(k) == "" for k in ss.REQUIRED_KEYS),
      str({k: parsed.get(k) for k in ss.REQUIRED_KEYS}))
check("交付模板：覆盖清单全部键", set(parsed) == set(ALL_KEYS))
check("交付模板：REVIEW_PASS_SCORE 写的是 9 不是开发机临时值", parsed.get("REVIEW_PASS_SCORE") == "9")


# ================================================================
section("[2] .env 读写：只动改到的行")
# ================================================================
from v3.infra.env_file import read_env, update_env  # noqa: E402

ORIG = ("\ufeff# 顶部注释\r\n"
        "BASE_URL=https://old/v1\r\n"
        "API_KEY=sk-old   # 行尾注释要留着\r\n"
        "#MODEL_NAME=被注释掉的不算\r\n"
        "MODEL_NAME=gpt-x\r\n"
        "\r\n"
        "# 分组说明\r\n"
        "MAX_CODE_RETRY=2          # 单段代码重试\r\n"
        "MAX_CODE_RETRY=5\r\n")
_ENV.write_bytes(ORIG.encode("utf-8"))
update_env({"API_KEY": "sk-new", "MODEL_NAME": None, "MAX_CODE_RETRY": "4",
            "TAVILY_API_KEY": "tv-1", "VISION_MODEL_NAME": "qwen vl #max"})
raw = _ENV.read_bytes()
txt = raw.decode("utf-8-sig")
vals = read_env()
check("BOM 保留", raw.startswith(b"\xef\xbb\xbf"))
check("CRLF 保留（没有裸 LF）", "\n" not in txt.replace("\r\n", ""))
check("注释行原样保留", "# 顶部注释" in txt and "# 分组说明" in txt and "#MODEL_NAME=被注释掉的不算" in txt)
check("★ 行尾注释保留", "API_KEY=sk-new   # 行尾注释要留着" in txt, txt)
check("改值生效", vals.get("API_KEY") == "sk-new" and vals.get("MAX_CODE_RETRY") == "4", str(vals))
check("None = 删行（回默认），被注释的同名行不受影响",
      "MODEL_NAME" not in vals and "#MODEL_NAME=被注释掉的不算" in txt)
check("重复键只留第一行", txt.count("MAX_CODE_RETRY=") == 1, txt)
check("新键追加到末尾", vals.get("TAVILY_API_KEY") == "tv-1")
check("★ 含空格和 # 的值加引号，读回来一字不差", vals.get("VISION_MODEL_NAME") == "qwen vl #max",
      repr(vals.get("VISION_MODEL_NAME")))
check("未改的键不动", vals.get("BASE_URL") == "https://old/v1")
check("写完同步到 os.environ", os.environ.get("API_KEY") == "sk-new" and "MODEL_NAME" not in os.environ)
check("没留下临时文件", [p.name for p in pathlib.Path(_TMP).iterdir()] == [".env"],
      str(list(pathlib.Path(_TMP).iterdir())))
try:
    update_env({"API_KEY": "a\nEVIL=1"})
    check("★ 值里带换行被拒（防注入第二个键）", False)
except ValueError:
    check("★ 值里带换行被拒（防注入第二个键）", "EVIL" not in read_env())
_ENV.unlink()
update_env({"BASE_URL": "https://x/v1"})
check("文件不存在时新建", read_env() == {"BASE_URL": "https://x/v1"})
update_env({"API_KEY": 'k"q\\z'})
check("引号/反斜杠转义往返", read_env().get("API_KEY") == 'k"q\\z', repr(read_env().get("API_KEY")))


# ================================================================
section("[3] 设置接口")
# ================================================================
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from v3.infra import settings_http as sh  # noqa: E402

_calls = {"rebuild": 0, "drop": 0}


def _rebuild():
    _calls["rebuild"] += 1


def _drop():
    _calls["drop"] += 1
    return 2


sh.set_settings_hooks(rebuild=_rebuild, drop_interrupts=_drop)
mini = FastAPI()
mini.include_router(sh.settings_router)
cl = TestClient(mini)


def _reset_env_file(text: str):
    _clear_env()
    _ENV.write_text(text, encoding="utf-8")
    for k, v in read_env().items():
        os.environ[k] = v


_reset_env_file("BASE_URL=https://api.example/v1\nAPI_KEY=sk-abcdefghijklmnop1234\n"
                "MODEL_NAME=deepseek-chat\nMAX_CODE_RETRY=abc\n")

r = cl.get("/settings")
body = r.json()
items = {i["key"]: i for g in body["groups"] for i in g["items"]}
check("GET 200", r.status_code == 200)
check("★ 密钥只给打码值", items["API_KEY"]["value"] == "sk-****1234" and "default" not in items["API_KEY"],
      str(items["API_KEY"]))
check("★ 整个响应里不出现明文密钥", "sk-abcdefghijklmnop1234" not in r.text)
check("没配的密钥 value 为空、is_set=false", items["DAYTONA_API_KEY"]["value"] == ""
      and items["DAYTONA_API_KEY"]["is_set"] is False)
check("ready=false，缺的是 Daytona", body["ready"] is False
      and [m["key"] for m in body["missing_required"]] == ["DAYTONA_API_KEY"], str(body["missing_required"]))
check("没配的数值项给默认值且 is_default", items["TRAIN_TIMEOUT"]["value"] == 1800
      and items["TRAIN_TIMEOUT"]["is_default"] is True)
check("★ 非法值如实标 invalid（代码其实在用默认值）", items["MAX_CODE_RETRY"]["invalid"] is True
      and items["MAX_CODE_RETRY"]["value"] == 2 and items["MAX_CODE_RETRY"]["raw"] == "abc")
check("bool 按类型返回", items["EMBEDDING_ENABLED"]["value"] is False)
check("features 标出视觉未开", body["features"]["vision"] is False)

r = cl.get("/settings", headers={"Origin": "https://evil.example"})
check("★ 外部网页来源 → 403", r.status_code == 403 and r.json()["code"] == "forbidden_origin")
r = cl.get("/settings", headers={"Origin": "http://127.0.0.1:33448"})
check("插件页面来源（127.0.0.1:33448）放行", r.status_code == 200)
r = cl.get("/settings", headers={"Origin": "http://localhost:3100"})
check("开发服务器来源（localhost:3100）放行", r.status_code == 200)
r = cl.put("/settings", json={"values": {"MAX_CODE_RETRY": 3}}, headers={"Origin": "http://evil.127.0.0.1.nip.io"})
check("★ 伪装成含 127.0.0.1 的域名 → 403", r.status_code == 403)

before = _ENV.read_text(encoding="utf-8")
r = cl.put("/settings", json={"values": {"MAX_CODE_RETRY": 3, "TRAIN_TIMEOUT": 5,
                                         "MINING_PASS_METRIC": "auc", "NOT_A_KEY": 1,
                                         "SKILLS_DIR": "C:/"}})
e = r.json().get("errors", {})
check("★ 非法值 → 422，逐项给原因", r.status_code == 422 and set(e) == {
    "TRAIN_TIMEOUT", "MINING_PASS_METRIC", "NOT_A_KEY", "SKILLS_DIR"}, str(e))
check("★ 一项不合法就一项都不写（合法的 MAX_CODE_RETRY 也没写）", _ENV.read_text(encoding="utf-8") == before)
check("  └ 提示是人话", "不能小于" in e.get("TRAIN_TIMEOUT", "") and "f1_macro" in e.get("MINING_PASS_METRIC", ""))

for bad_val, label in [(True, "int 字段传 true"), ("3.5", "int 字段传小数"), ("x", "int 字段传文字")]:
    r = cl.put("/settings", json={"values": {"MAX_CODE_RETRY": bad_val}})
    check(f"{label} → 422", r.status_code == 422, r.text[:120])
r = cl.put("/settings", json={"values": {"BASE_URL": "api.example/v1"}})
check("地址不带 http(s) → 422", r.status_code == 422)
r = cl.put("/settings", json={"values": {"API_KEY": ""}})
check("★ 必填项不能清空（空串）", r.status_code == 422)
r = cl.put("/settings", json={"values": {"MODEL_NAME": None}})
check("★ 必填项不能清空（null）", r.status_code == 422)

_calls.update(rebuild=0, drop=0)
r = cl.put("/settings", json={"values": {"MAX_CODE_RETRY": 4, "EMBEDDING_ENABLED": True}})
j = r.json()
check("改运行时参数 → 200，写进文件", r.status_code == 200 and read_env().get("MAX_CODE_RETRY") == "4"
      and read_env().get("EMBEDDING_ENABLED") == "true", r.text[:200])
check("  └ 立即生效（真实读取函数读到新值）", rc.max_code_retry == 4 and ec.enabled is True)
check("★ 只改运行时参数不重建智能体、不丢中断", j["rebuilt"] is False and _calls["rebuild"] == 0
      and _calls["drop"] == 0)
check("  └ 改了经验检索 → 清缓存", j["embedding_reset"] is True)
check("  └ changed 列出改动项", j["changed"] == ["EMBEDDING_ENABLED", "MAX_CODE_RETRY"], str(j["changed"]))

r = cl.put("/settings", json={"values": {"API_KEY": "sk-****1234", "MODEL_NAME": "deepseek-chat"}})
check("★ 把打码值原样送回 / 值没变 → 什么都不写、不重建",
      r.json()["changed"] == [] and _calls["rebuild"] == 0 and read_env()["API_KEY"] == "sk-abcdefghijklmnop1234")

r = cl.put("/settings", json={"values": {"MODEL_NAME": "qwen-plus", "DAYTONA_API_KEY": "dtn-1"}})
j = r.json()
check("★ 改模型/密钥 → 重建智能体", j["rebuilt"] is True and _calls["rebuild"] == 1)
check("  └ 先丢弃等待中的中断并告诉前端丢了几个", _calls["drop"] == 1 and j["dropped_interrupts"] == 2)
check("  └ 返回最新 settings，ready=true", j["settings"]["ready"] is True)

r = cl.put("/settings", json={"values": {"MAX_CODE_RETRY": None}})
check("null = 恢复默认（删行）", "MAX_CODE_RETRY" not in read_env() and rc.max_code_retry == 2)
r = cl.put("/settings", json={"values": {"REVIEW_PASS_SCORE": 8.5}})
check("REVIEW_PASS_SCORE 支持小数写入与生效", r.status_code == 200
      and read_env().get("REVIEW_PASS_SCORE") == "8.5" and abs(rc.review_pass_score - 8.5) < 1e-9, r.text[:200])
r = cl.put("/settings", json={"values": {"REVIEW_PASS_SCORE": 10.5}})
check("REVIEW_PASS_SCORE 越界小数被拒（422）", r.status_code == 422, r.text[:200])
r = cl.put("/settings", json={"values": {"REVIEW_PASS_SCORE": None}})
check("REVIEW_PASS_SCORE 恢复默认 9", "REVIEW_PASS_SCORE" not in read_env() and abs(rc.review_pass_score - 9.0) < 1e-9)
r = cl.put("/settings", json={"values": {"TAVILY_API_KEY": "tv-abc"}})
r = cl.put("/settings", json={"values": {"TAVILY_API_KEY": ""}})
check("可选密钥可以清空", read_env().get("TAVILY_API_KEY", "") == "" and
      not os.environ.get("TAVILY_API_KEY"))

# ---- 运行期动态切换 APP_LANG（不重启进程，不应出现中英混杂） + revision 递增 ----
import re as _re  # noqa: E402
_cjk = _re.compile(r"[\u4e00-\u9fff]")
rev_before = cl.get("/settings").json()["revision"]
r_en = cl.put("/settings", json={"values": {"APP_LANG": "en"}})
en_body = r_en.json()["settings"]
en_cjk_hits = []
for _g in en_body["groups"]:
    for _fld in ("label", "desc"):
        if _cjk.search(str(_g.get(_fld, ""))):
            en_cjk_hits.append(("group", _g["id"], _fld, _g[_fld]))
    for _it in _g["items"]:
        for _fld in ("label", "desc", "unit"):
            if _cjk.search(str(_it.get(_fld, ""))):
                en_cjk_hits.append(("item", _it["key"], _fld, _it[_fld]))
        for _ok, _ov in (_it.get("option_labels") or {}).items():
            if _ok != "zh" and _cjk.search(str(_ov)):
                en_cjk_hits.append(("opt", _it["key"], _ok, _ov))
check("★★ 运行期切 APP_LANG=en 后 GET /settings 全量英文、零中英混杂",
      r_en.status_code == 200 and en_body["app_lang"] == "en" and not en_cjk_hits, str(en_cjk_hits[:5]))
check("  └ 实际写入时 revision 自增", en_body["revision"] == rev_before + 1,
      f"before={rev_before} after={en_body['revision']}")
r_noop = cl.put("/settings", json={"values": {"APP_LANG": "en"}})
check("  └ 值未变时 revision 不自增", r_noop.json()["settings"]["revision"] == en_body["revision"])
r_zh = cl.put("/settings", json={"values": {"APP_LANG": "zh"}})
zh_body = r_zh.json()["settings"]
check("  └ 切回 APP_LANG=zh 后分组和说明同步恢复中文",
      zh_body["app_lang"] == "zh" and zh_body["groups"][0]["label"] == "对话模型",
      str(zh_body["groups"][0]["label"]))


# ================================================================
section("[4] 测试连接：假 OpenAI 服务 + 真 ChatOpenAI")
# ================================================================
from v3.infra import model_probe as mp  # noqa: E402

GOOD_KEY = "sk-good-key-000000"


def _completion(model, content=None, tool=None):
    msg = {"role": "assistant", "content": content}
    finish = "stop"
    if tool:
        name, args = tool
        msg["tool_calls"] = [{"id": "call_1", "type": "function",
                              "function": {"name": name, "arguments": args}}]
        msg["content"] = None
        finish = "tool_calls"
    return {"id": "c1", "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def _image_b64(req) -> str:
    for m in req.get("messages", []):
        c = m.get("content")
        if isinstance(c, list):
            for part in c:
                if part.get("type") == "image_url":
                    return part["image_url"]["url"].split(",", 1)[1]
    return ""


def _look(b64: str) -> tuple[str, str]:
    """像视觉模型一样“看”图：中心像素定颜色，(中心上方偏角落) 的像素定形状。"""
    import base64 as b, zlib as z
    png = b.b64decode(b64)
    size = int.from_bytes(png[16:20], "big")
    pix = z.decompress(png[png.index(b"IDAT") + 4: png.index(b"IEND") - 8])
    row = 1 + size * 3

    def at(x, y):
        o = y * row + 1 + x * 3
        return tuple(pix[o:o + 3])
    rgb = at(size // 2, size // 2)
    from v3.infra.model_probe import COLORS
    color = next(n for n, (c, _) in COLORS.items() if c == rgb)
    corner = at(int(size * 0.24), int(size * 0.24))   # 方形内、圆形外
    return color, ("正方形" if corner != (255, 255, 255) else "圆形")


def _has_image(req) -> bool:
    for m in req.get("messages", []):
        c = m.get("content")
        if isinstance(c, list) and any(p.get("type") == "image_url" for p in c):
            url = next(p["image_url"]["url"] for p in c if p.get("type") == "image_url")
            return url.startswith("data:image/png;base64,iVBOR")
    return False


SEEN: list[dict] = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        SEEN.append({"path": self.path, "auth": self.headers.get("Authorization"), "req": req})
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": {"message": "Not Found"}})
        if self.headers.get("Authorization") != f"Bearer {GOOD_KEY}":
            return self._send(401, {"error": {"message": "Incorrect API key provided"}})
        m = req.get("model", "")
        tools = req.get("tools") or []
        tname = tools[0]["function"]["name"] if tools else ""
        img = _has_image(req)
        if m == "missing":
            return self._send(404, {"error": {"message": "The model `missing` does not exist",
                                              "code": "model_not_found"}})
        if m == "ratelimit":
            return self._send(429, {"error": {"message": "quota exceeded"}})
        if m == "boom":
            return self._send(500, {"error": {"message": "internal"}})
        if m == "slow":
            time.sleep(8)
        if m == "notool-400" and tools:
            return self._send(400, {"error": {"message": "this model does not support tools"}})
        if m in ("novision",) and img:
            return self._send(400, {"error": {"message": "model does not support image input"}})
        if not tools:
            return self._send(200, _completion(m, "OK"))
        if m == "notool":
            return self._send(200, _completion(m, "好的，42，苹果香蕉橙子"))
        if tname == "ProbeAnswer":
            args = {"good": '{"total": 42, "words": ["苹果", "香蕉", "橙子"], "ok": true}',
                    "novision": '{"total": 42, "words": ["苹果", "香蕉", "橙子"], "ok": true}',
                    "blind": '{"total": 42, "words": ["苹果", "香蕉", "橙子"], "ok": true}',
                    "badschema": '{"total": "四十二", "words": "苹果,香蕉,橙子", "ok": "是"}',
                    "badjson": '{"total": 42, "words": ["苹果"',
                    "wrong": '{"total": 41, "words": ["苹果", "香蕉", "橙子"], "ok": true}',
                    }.get(m, '{"total": 42, "words": ["苹果", "香蕉", "橙子"], "ok": true}')
            return self._send(200, _completion(m, tool=(tname, args)))
        if tname == "VisionAnswer":
            if m == "blind" or not img:
                # 看不见图的模型：总是猜“红色圆形”（正是真机 deepseek 的行为）
                return self._send(200, _completion(m, tool=(tname, '{"color": "红色", "shape": "圆形"}')))
            c, sh = _look(_image_b64(req))
            return self._send(200, _completion(m, tool=(tname, json.dumps(
                {"color": c, "shape": sh}, ensure_ascii=False))))
        return self._send(400, {"error": {"message": f"unexpected tool {tname}"}})


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass    # 超时用例里客户端先断开，服务端写回时报 10053，属预期


srv = _QuietServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/v1"

import asyncio  # noqa: E402


def run(model, *, vision=False, url=URL, key=GOOD_KEY, timeout=10.0):
    return asyncio.run(mp.probe(url, key, model, vision=vision, timeout=timeout))


def codes(res):
    return [(s["name"], s["ok"], s["code"]) for s in res["steps"]]


res = run("good")
check("★ 正常模型：连通 + 结构化输出都过", res["ok"] is True
      and codes(res) == [("connect", True, ""), ("structured", True, "")], str(codes(res)))
check("  └ 结构化结果原样回给前端（能看到模型真返回了什么）",
      res["steps"][1]["detail"] == {"total": 42, "words": ["苹果", "香蕉", "橙子"], "ok": True})
req = next(x["req"] for x in reversed(SEEN) if x["req"].get("tools"))
check("★ 探针和生产同一种调用：tools + tool_choice=auto（不是 json_mode/strict）",
      req.get("tool_choice") == "auto" and req["tools"][0]["function"]["name"] == "ProbeAnswer"
      and "response_format" not in req, json.dumps(req, ensure_ascii=False)[:300])
check("  └ int / list / bool 三种字段类型都在 schema 里",
      {k: v.get("type") for k, v in req["tools"][0]["function"]["parameters"]["properties"].items()}
      == {"total": "integer", "words": "array", "ok": "boolean"})
check("每步带耗时", all(isinstance(s["elapsed_ms"], int) for s in res["steps"]))

res = run("good", vision=True)
check("★ 视觉正常：三步都过", res["ok"] and codes(res)[2] == ("vision", True, ""), str(codes(res)))
vreq = next(x["req"] for x in reversed(SEEN) if (x["req"].get("tools") or [{}])[0]
            .get("function", {}).get("name") == "VisionAnswer")
check("  └ 真的把 PNG 图发出去了（data:image/png;base64）", _has_image(vreq))

import base64 as _b64  # noqa: E402

ok_all = True
for _c in mp.COLORS:
    for _s in mp.SHAPES:
        png = _b64.b64decode(_b64.b64encode(mp.probe_png(_c, _s)))
        if png[:8] != b"\x89PNG\r\n\x1a\n" or _look(_b64.b64encode(png).decode()) != (_c, _s):
            ok_all = False
check("★ 8 种测试图都是合法 PNG，且按像素能认回原来的颜色和形状", ok_all)

import random as _rnd  # noqa: E402

_seen = set()
for _ in range(40):
    _r = run("good", vision=True)
    _seen.add(_r["steps"][2]["detail"].get("expected"))
check("★ 测试图每次随机（40 次里至少出现 6 种）", len(_seen) >= 6, str(_seen))
_blind_pass = sum(run("blind", vision=True)["ok"] for _ in range(40))
check("★★ 看不见图、总猜“红色圆形”的模型 40 次里通过不超过 12 次（期望 5 次，1/8）",
      _blind_pass <= 12, f"通过 {_blind_pass} 次")
check("  └ 真能看图的模型 40 次全过", all(run("good", vision=True)["ok"] for _ in range(10)))
check("判据：中英文都认", mp._matches("Red", mp.COLORS["红色"][1]) and mp._matches("正方形", mp.SHAPES["正方形"])
      and not mp._matches("橙色", mp.COLORS["红色"][1]))

CASES = [
    ("good", {"key": "sk-wrong"}, [("connect", False, "auth"), ("structured", None, "skipped")],
     "★ Key 错 → auth，后面标 skipped（没测≠没问题）"),
    ("missing", {}, [("connect", False, "model_not_found")], "★ 模型名不存在 → model_not_found"),
    ("good", {"url": URL.replace("/v1", "/v3")}, [("connect", False, "bad_url")],
     "地址路径错（404 非模型）→ bad_url"),
    ("notool", {}, [("connect", True, ""), ("structured", False, "no_tool_call")],
     "★★ 不调工具、直接回文字（生产里静默返回 None）→ no_tool_call"),
    ("notool-400", {}, [("connect", True, ""), ("structured", False, "no_tool_call")],
     "服务商明确拒绝 tools 参数 → no_tool_call"),
    ("badschema", {}, [("connect", True, ""), ("structured", False, "bad_schema")],
     "★★ 字段类型乱给（数字写成文字、列表写成字符串）→ bad_schema"),
    ("badjson", {}, [("connect", True, ""), ("structured", False, "bad_schema")],
     "★ 工具参数不是合法 JSON → bad_schema"),
    ("wrong", {}, [("connect", True, ""), ("structured", False, "bad_values")],
     "格式对但内容错（17+25=41）→ bad_values"),
    ("ratelimit", {}, [("connect", False, "rate_limit")], "429 → rate_limit"),
    ("boom", {}, [("connect", False, "server_error")], "500 → server_error"),
    ("slow", {"timeout": 5.0}, [("connect", False, "timeout")], "★ 响应超时 → timeout（不会卡住）"),
    ("good", {"url": "http://127.0.0.1:1/v1"}, [("connect", False, "network")], "连不上 → network"),
    ("good", {"url": "api.example.com/v1"}, [("connect", False, "bad_url")], "地址没写 http → bad_url"),
]
for model, kw, want, label in CASES:
    t0 = time.time()
    res = run(model, **kw)
    got = codes(res)[:len(want)]
    check(label, got == want and res["ok"] is False, f"{got} | {res['message']}")
    if model == "slow":
        check("  └ 超时耗时受控（< 15 秒）", time.time() - t0 < 15, f"{time.time() - t0:.1f}s")

for model, want, label in [
    ("novision", ("vision", False, "no_vision"), "★ 非视觉模型收到图报 400 → no_vision"),
    ("blind", ("vision", False, "cannot_see_image"), "★★ 调了工具但说错（没真读到图）→ cannot_see_image"),
]:
    _orig_choice = _rnd.choice
    _rnd.choice = lambda seq: [x for x in seq if x not in ("红色", "圆形")][0]  # 固定成非红圆
    try:
        res = run(model, vision=True)
    finally:
        _rnd.choice = _orig_choice
    check(label, codes(res)[2] == want and res["ok"] is False, f"{codes(res)} {res['message']}")
    check("  └ 前两步照常通过（问题只出在看图）", codes(res)[0][1] and codes(res)[1][1])
res = run("notool", vision=True)
check("结构化没过时视觉步照测（两个问题都报出来）", codes(res)[2][0] == "vision" and codes(res)[1][2] == "no_tool_call")

res = run("", url="", key="")
check("★ 缺项 → 不发请求，直接提示填哪些", res["ok"] is False and "接口地址" in res["message"]
      and all(s["code"] == "skipped" for s in res["steps"]), res["message"])
check("失败时 message 指明哪一步", "「结构化输出」没通过" in run("notool")["message"])
check("通过时 message", run("good")["message"] == "全部通过，可以使用。")
check("分类器：未知异常不抛、给类名", mp.classify_error(RuntimeError("x"))[0] == "unknown")

# 运行期切 en 时，探针步骤名、报错、缺项提示同步切英文
os.environ["APP_LANG"] = "en"
try:
    _en_probe = run("", url="", key="")
    check("★ 运行期切 APP_LANG=en 时 model_probe 步骤名和提示同步英文",
          not _cjk.search(_en_probe["message"])
          and all(not _cjk.search(s["label"]) and not _cjk.search(s["message"]) for s in _en_probe["steps"]),
          str(_en_probe))
finally:
    os.environ["APP_LANG"] = "zh"

# ---- 接口层：Key 留空用已保存的 / 防套 Key ----
_reset_env_file(f"BASE_URL={URL}\nAPI_KEY={GOOD_KEY}\nMODEL_NAME=good\n"
                f"VISION_BASE_URL={URL}\nVISION_API_KEY={GOOD_KEY}\nVISION_MODEL_NAME=good\n")
r = cl.post("/settings/test/llm", json={})
check("★ 什么都不填 = 测已保存的配置", r.status_code == 200 and r.json()["ok"] is True, r.text[:200])
r = cl.post("/settings/test/llm", json={"base_url": URL, "api_key": sh.mask_secret(GOOD_KEY), "model": "good"})
check("Key 传打码值 = 用已保存的", r.status_code == 200 and r.json()["ok"] is True)
r = cl.post("/settings/test/llm", json={"base_url": URL + "/", "model": "good"})
check("地址末尾多个 / 仍算同一个地址", r.status_code == 200 and r.json()["ok"] is True)
n_before = len(SEEN)
r = cl.post("/settings/test/llm", json={"base_url": "http://127.0.0.1:1/v1", "model": "good"})
check("★★ 换了地址却不填 Key → 400 key_required，不把已保存的 Key 发出去",
      r.status_code == 400 and r.json()["code"] == "key_required" and len(SEEN) == n_before)
r = cl.post("/settings/test/llm", json={"base_url": URL, "api_key": "sk-typed", "model": "good"})
check("填了新 Key 就用新 Key（没保存也能先测）", r.json()["steps"][0]["code"] == "auth")
check("  └ 测试不写 .env", read_env()["API_KEY"] == GOOD_KEY)
r = cl.post("/settings/test/vision", json={"model": "novision"})
check("视觉接口：模型可以临时换着测", r.json()["steps"][2]["code"] == "no_vision")
r = cl.post("/settings/test/vision", json={})
check("视觉接口：已保存配置三步全过", r.json()["ok"] is True and len(r.json()["steps"]) == 3)
r = cl.post("/settings/test/llm", json={}, headers={"Origin": "https://evil.example"})
check("★ 测试接口同样拒外部来源", r.status_code == 403)
r = cl.post("/settings/test/llm", json={"timeout": 9999, "model": "slow"})
check("timeout 上限被夹住（不会让请求挂 9999 秒）", r.json()["steps"][0]["ok"] is True)
srv.shutdown()


# ================================================================
section("[5] main 接线（空 .env 也能起、改模型后重建）")
# ================================================================
_reset_env_file("# 交付时的空配置\nBASE_URL=\nAPI_KEY=\nMODEL_NAME=\nDAYTONA_API_KEY=\n")
for k in list(os.environ):
    if k.startswith(("OPENAI_",)):
        os.environ.pop(k)
try:
    import v3.main as m  # noqa: E402
    import_ok, import_err = True, ""
except Exception as ex:  # noqa: BLE001
    import_ok, import_err = False, f"{type(ex).__name__}: {ex}"
check("★★ 交付状态（模型三项为空）后端能启动", import_ok, import_err)
if import_ok:
    mc_ = TestClient(m.app)
    h = mc_.get("/health").json()
    check("/health settings_ready=false 且列出四个必填", h["settings_ready"] is False
          and h["missing_required"] == ss.REQUIRED_KEYS, str(h.get("missing_required")))
    check("★ /health 返回 app_lang、boot_id、settings_revision（供前端轻量轮询）",
          h.get("app_lang") == "zh" and isinstance(h.get("boot_id"), str) and len(h["boot_id"]) >= 8
          and isinstance(h.get("settings_revision"), int), str(h))
    _rev0, _boot0 = h["settings_revision"], h["boot_id"]
    os.environ["APP_LANG"] = "en"
    try:
        r_en_412 = mc_.post("/route", data={"message": "hello"})
        check("★ APP_LANG=en 时 /route 412 错误提示为英文",
              r_en_412.status_code == 412 and not _cjk.search(r_en_412.json().get("error", "")),
              r_en_412.text[:200])
    finally:
        os.environ.pop("APP_LANG", None)
    r = mc_.post("/route", data={"message": "你好"})
    check("★ 没配模型时 /route → 412 settings_required", r.status_code == 412
          and r.json()["code"] == "settings_required"
          and r.json()["missing"] == ["BASE_URL", "API_KEY", "MODEL_NAME"], r.text[:200])
    check("GET /settings 已挂在 main 上", mc_.get("/settings").status_code == 200)
    old_main, old_chat = m.main_agent, m.chat_llm
    m._THREAD_INTENT["t-waiting"] = "script"
    r = mc_.put("/settings", json={"values": {"BASE_URL": "https://new.example/v1",
                                              "API_KEY": "sk-new-0000000000", "MODEL_NAME": "qwen-plus"}})
    j = r.json()
    check("★ 改模型后主管图被替换成新实例", r.status_code == 200 and j["rebuilt"]
          and m.main_agent is not old_main, r.text[:200])
    check("  └ 新的聊天 LLM 用的是新地址和新模型",
          str(m.chat_llm.openai_api_base) == "https://new.example/v1" and m.chat_llm.model_name == "qwen-plus"
          and m.chat_llm is not old_chat)
    check("  └ 等待中的中断被清掉，返回数量", j["dropped_interrupts"] == 1 and not m._THREAD_INTENT)
    r = mc_.post("/route", data={"thread_id": "t-waiting", "resume_value": "{}"})
    check("  └ 旧中断再 resume → 409（前端提示重新发起）", r.status_code == 409)
    r = mc_.post("/route", data={"message": ""})
    check("配齐模型后 /route 不再 412", r.status_code != 412, str(r.status_code))
    h2 = mc_.get("/health").json()
    check("/health 只剩 Daytona 缺", h2["missing_required"] == ["DAYTONA_API_KEY"])
    check("  └ /health boot_id 稳定且 settings_revision 同步递增",
          h2["boot_id"] == _boot0 and h2["settings_revision"] == _rev0 + 1, str(h2))


print()
print("=" * 60)
print(f"结果: {_passed} PASS / {_failed} FAIL")
print("=" * 60)
import shutil  # noqa: E402

shutil.rmtree(_TMP, ignore_errors=True)
if _failed:
    raise SystemExit(1)
