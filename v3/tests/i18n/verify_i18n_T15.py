"""T15 离线验收：python -B -m v3.tests.i18n.verify_i18n_T15。

每种语言独立进程；临时 .env、ASGI 接口、真实结构化解析和内存假服务。
禁止网络连接，不加载 main/dotenv，不启动浏览器或仪表盘进程。
路由的离线检查不证明真实 LLM 的分类质量。
"""
from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import socket
import string
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib


def children() -> int:
    codes = []
    for lang in ("zh", "en"):
        env = dict(os.environ, APP_LANG=lang, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, "-B", "-m", "v3.tests.i18n.verify_i18n_T15", "--child"], env=env)
        codes.append(result.returncode)
        print(f"T15 {lang}: exit={result.returncode}", flush=True)
    return int(any(codes))


if __name__ == "__main__" and "--child" not in sys.argv:
    raise SystemExit(children())


LANG = os.environ.get("APP_LANG", "zh")
_TMP = tempfile.TemporaryDirectory(prefix="verify_i18n_t15_")
ROOT = Path(_TMP.name)
for _key in list(os.environ):
    if any(token in _key for token in ("API_KEY", "API_TOKEN")):
        os.environ.pop(_key, None)
os.environ.update(V3_ENV_FILE=str(ROOT / ".env"), EMBEDDING_ENABLED="false",
                  LESSON_LLM_ENABLED="false", LESSON_DEDUP_ENABLED="false")

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_openai import ChatOpenAI
from v3.infra import settings_schema as S, settings_http as H, model_probe as P, local_dashboard as D
from v3.infra import env_file
from v3.infra.i18n import t
from v3.agents import router_agent as R
from v3.agents.prompts import load_prompt

V3 = Path(__file__).resolve().parents[2]
APP = FastAPI()
APP.include_router(H.settings_router)
CJK = re.compile(r"[\u4e00-\u9fff]")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


_SOCKETPAIR = socket.socketpair
_CONNECT = socket.socket.connect
_LOCAL = threading.local()


def self_pipe(*args, **kwargs):
    # Windows asyncio uses socketpair's loopback fallback for its internal wakeup pipe.
    _LOCAL.self_pipe = True
    try:
        return _SOCKETPAIR(*args, **kwargs)
    finally:
        _LOCAL.self_pipe = False


def no_network(sock, address):
    if getattr(_LOCAL, "self_pipe", False):
        return _CONNECT(sock, address)
    raise AssertionError("T15 attempted a network connection")


def completion(content=None, tool=None):
    message = {"role": "assistant", "content": content}
    if tool:
        name, arguments = tool
        message["tool_calls"] = [{"id": "call_probe", "type": "function",
                                  "function": {"name": name, "arguments": arguments}}]
    return {"id": "offline", "object": "chat.completion", "created": 0, "model": "offline",
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if tool else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def read_png(data):
    """独立按像素辨认探针图片；不从随机选择或提示词读取答案。"""
    size = int.from_bytes(data[16:20], "big")
    pos, compressed = 8, b""
    while pos < len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        if data[pos + 4:pos + 8] == b"IDAT":
            compressed += data[pos + 8:pos + 8 + length]
        pos += 12 + length
    pixels = zlib.decompress(compressed)

    def at(x, y):
        offset = y * (1 + size * 3) + 1 + x * 3
        return tuple(pixels[offset:offset + 3])

    rgb = at(size // 2, size // 2)
    color = {(220, 20, 20): ("红色", "red"), (20, 160, 40): ("绿色", "green"),
             (20, 60, 220): ("蓝色", "blue"), (240, 200, 0): ("黄色", "yellow")}[rgb]
    shape = ("圆形", "circle") if at(int(size * .24), int(size * .24)) == (255, 255, 255) else ("正方形", "square")
    return color, shape


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ)
        self.env.start()
        self.addCleanup(self.env.stop)
        for setting in S.SETTINGS:
            os.environ.pop(setting.key, None)
        os.environ["APP_LANG"] = LANG
        self.path = ROOT / (self.id().rsplit(".", 1)[-1] + ".env")
        os.environ["V3_ENV_FILE"] = str(self.path)
        self.rebuild, self.drop = Mock(), Mock(return_value=2)
        self.patch(H, "_rebuild_hook", self.rebuild)
        self.patch(H, "_drop_interrupts_hook", self.drop)
        self.client = TestClient(APP)
        self.addCleanup(self.client.close)
        self.requests, self.clients = [], []
        self.mode = "good"
        self.vision_language = "en"
        self.real_llm = P._llm
        self.patch(P, "_llm", self.llm)
        self.addCleanup(self.close_clients)

    def patch(self, obj, name, value):
        item = patch.object(obj, name, value)
        item.start()
        self.addCleanup(item.stop)
        return value

    def close_clients(self):
        for client in self.clients:
            asyncio.run(client.aclose())

    def llm(self, url, key, model, timeout):
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        self.clients.append(client)
        # Exercise the production factory; replace only its HTTP transport.
        with patch.object(P, "ChatOpenAI", side_effect=lambda **kw: ChatOpenAI(**kw, http_async_client=client)):
            return self.real_llm(url, key, model, timeout)

    def respond(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        if "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "Only the default temperature is supported"}})
        tools = body.get("tools") or []
        tool = tools[0]["function"]["name"] if tools else ""
        failures = {"auth": (401, "bad key"), "permission": (403, "denied"),
                    "model_not_found": (404, "model missing"), "bad_url": (404, "not found"),
                    "rate_limit": (429, "quota exceeded"), "server_error": (500, "provider failure"),
                    "bad_request": (400, "provider detail 原始错误")}
        if self.mode in failures:
            code, message = failures[self.mode]
            return httpx.Response(code, json={"error": {"message": message}})
        if self.mode == "timeout":
            raise httpx.ReadTimeout("offline timeout", request=request)
        if self.mode == "network":
            raise httpx.ConnectError("offline failure", request=request)
        if not tool:
            return httpx.Response(200, json=completion("OK"))
        if self.mode == "no_tool_call" or self.mode == "vision_no_call" and tool == "VisionAnswer":
            return httpx.Response(200, json=completion("No tool call"))
        if self.mode == "tool_400":
            return httpx.Response(400, json={"error": {"message": "tools are unsupported"}})
        if self.mode == "no_vision" and tool == "VisionAnswer":
            return httpx.Response(400, json={"error": {"message": "image input unsupported"}})
        if self.mode == "bad_json":
            arguments = '{"total":'
        elif self.mode == "bad_schema":
            arguments = '{"total": "四十二", "words": "not a list", "ok": true}'
        elif tool == "ProbeAnswer":
            text = body["messages"][-1]["content"]
            words = ["apple", "banana", "orange"] if "apple,banana,orange" in text else ["苹果", "香蕉", "橙子"]
            args = {"total": 42, "words": words, "ok": True}
            if self.mode == "wrong_total":
                args["total"] = 41
            if self.mode == "wrong_words":
                args["words"] = [words[0]] * 3
            if self.mode == "wrong_ok":
                args["ok"] = False
            if self.mode == "other_language_words":
                args["words"] = ["苹果", "香蕉", "橙子"] if LANG == "en" else ["apple", "banana", "orange"]
            if self.mode == "reverse_words":
                args["words"] = list(reversed(words))
            arguments = json.dumps(args, ensure_ascii=False)
        else:
            parts = body["messages"][-1]["content"]
            data = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
            color, shape = read_png(base64.b64decode(data.split(",", 1)[1]))
            index = 1 if self.vision_language == "en" else 0
            args = {"color": color[index], "shape": shape[index]}
            if self.mode == "blind":
                args = {"color": "red", "shape": "circle"}
            if self.mode == "wrong_color":
                args["color"] = "purple"
            if self.mode == "wrong_shape":
                args["shape"] = "triangle"
            arguments = json.dumps(args, ensure_ascii=False)
        return httpx.Response(200, json=completion(tool=(tool, arguments)))

    def probe(self, vision=False):
        return asyncio.run(P.probe("https://offline.invalid/v1", "offline-key", "offline",
                                   vision=vision, timeout=5))

    def localized(self, text):
        self.assertTrue(text)
        if LANG == "en":
            self.assertFalse(CJK.search(text), text)

    def test_settings_machine_contract_and_zh_snapshot(self):
        self.assertEqual(len(S.SETTINGS), 87)
        machine = [{k: v for k, v in s.to_dict().items() if k not in ("label", "desc", "unit", "option_labels")}
                   for s in S.SETTINGS]
        self.assertEqual(digest(canonical(machine)), "ae7815f91381f6204de2d2d0335b714868aed1995125ef86617f63c0e4503656")
        if LANG == "zh":
            before_shape = {"groups": S.GROUPS, "items": [{k: v for k, v in s.to_dict().items() if k != "option_labels"}
                                                        for s in S.SETTINGS]}
            self.assertEqual(digest(canonical(before_shape)), "63166422cf4d9daaf18d4a700713b88a25aa4c502464ba69e9dd379a990676e6")
            self.assertEqual(digest(S.render_env_template()), "1fb456e594b0a3ba0327ecf65b96a646dd962a8ec87d359d4a014fb21a0d2f41")
        for group in S.GROUPS:
            self.localized(group["label"])
            self.localized(group["desc"])
        for setting in S.SETTINGS:
            self.localized(setting.label)
            self.localized(setting.desc)
            if setting.unit:
                self.localized(setting.unit)
            if setting.options:
                labels = setting.to_dict()["option_labels"]
                self.assertEqual(list(labels), setting.options)
                for label in labels.values():
                    self.localized(label)

    def test_settings_get_missing_and_secret_mask(self):
        response = self.client.get("/settings")
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertFalse(result["ready"])
        self.assertEqual([s["key"] for s in result["missing_required"]], S.REQUIRED_KEYS)
        for missing in result["missing_required"]:
            self.assertEqual(missing["label"], S.BY_KEY[missing["key"]].label)
            self.localized(missing["label"])
        self.assertEqual(result["features"], {"vision": False, "web_search": False, "sandbox": False, "embedding": False})
        for group in result["groups"]:
            self.localized(group["label"])
            self.localized(group["desc"])
            for item in group["items"]:
                self.localized(item["label"])
                self.localized(item["desc"])
                self.assertEqual(item.get("options"), S.BY_KEY[item["key"]].options or None)
                if "option_labels" in item:
                    self.assertEqual(set(item["option_labels"]), set(item["options"]))
        with patch.dict(os.environ, API_KEY="sk-offline-secret-value", MAX_CODE_RETRY="bad"):
            items = {i["key"]: i for g in self.client.get("/settings").json()["groups"] for i in g["items"]}
            self.assertEqual(items["API_KEY"]["value"], "sk-****alue")
            self.assertNotIn("default", items["API_KEY"])
            self.assertTrue(items["MAX_CODE_RETRY"]["invalid"])
            self.assertEqual(items["MAX_CODE_RETRY"]["value"], 2)

    def test_settings_validation_atomic(self):
        cases = [("BASE_URL", "bad", "settings.error.url"), ("SKILL_AUTO_MERGE", "maybe", "settings.error.bool"),
                 ("MAX_CODE_RETRY", "1.5", "settings.error.int"), ("TEST_SPLIT", "x", "settings.error.number"),
                 ("MODEL_NAME", True, "settings.error.type"), ("API_KEY", None, "settings.error.required"),
                 ("BASE_URL", "", "settings.error.required"), ("NOT_MANAGED", 1, "settings.error.unknown")]
        for key, value, expected in cases:
            with self.subTest(key=key):
                res = self.client.put("/settings", json={"values": {key: value, "MIN_CHARTS": 5}})
                self.assertEqual(res.status_code, 422)
                self.assertEqual(res.json()["errors"][key], t(expected))
                self.assertEqual(res.json()["code"], "invalid")
                self.assertEqual(res.json()["error"], t("settings.error.invalid"))
                self.assertFalse(self.path.exists())
        for key, value, expected in [("MAX_CODE_RETRY", -1, t("settings.error.min", value="0")),
                                     ("MAX_CODE_RETRY", 11, t("settings.error.max", value="10")),
                                     ("APP_LANG", "xx", t("settings.error.enum", options="zh / en"))]:
            res = self.client.put("/settings", json={"values": {key: value}})
            self.assertEqual(res.json()["errors"][key], expected)
            self.localized(expected)

    def test_settings_save_reset_and_rebuild_order(self):
        seen = []
        self.drop.side_effect = lambda: seen.append("drop") or 2
        self.rebuild.side_effect = lambda: seen.append(("rebuild", os.environ.get("MODEL_NAME"), self.path.read_text()))
        res = self.client.put("/settings", json={"values": {"BASE_URL": "https://offline.invalid/v1", "MODEL_NAME": "offline"}})
        self.assertTrue(res.json()["rebuilt"])
        self.assertEqual(res.json()["dropped_interrupts"], 2)
        self.assertEqual(seen[0], "drop")
        self.assertEqual(seen[1][0:2], ("rebuild", "offline"))
        self.assertIn("MODEL_NAME=offline", seen[1][2])
        self.assertEqual(self.client.put("/settings", json={"values": {"MODEL_NAME": "offline"}}).json()["changed"], [])
        self.assertEqual(self.client.put("/settings", json={"values": {"MAX_CODE_RETRY": 4}}).json()["changed"], ["MAX_CODE_RETRY"])
        self.client.put("/settings", json={"values": {"MAX_CODE_RETRY": None}})
        self.assertNotIn("MAX_CODE_RETRY", self.path.read_text())
        self.assertEqual(H._item(S.BY_KEY["MAX_CODE_RETRY"])["value"], 2)

    def test_language_from_temporary_dotenv_before_schema_import(self):
        self.path.write_text(f"APP_LANG={LANG}\n", encoding="utf-8")
        env = dict(os.environ)
        env.pop("APP_LANG", None)
        code = ("from v3.infra.env_file import env_path\n"
                "from dotenv import load_dotenv\n"
                "load_dotenv(env_path())\n"
                "from v3.infra import settings_schema as s, model_probe as p\n"
                "import json\n"
                "print(json.dumps([s.GROUPS[0]['label'],s.BY_KEY['APP_LANG'].desc,p._LABELS['structured']]))\n")
        result = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [S.GROUPS[0]["label"], S.BY_KEY["APP_LANG"].desc, P._LABELS["structured"]])
        tree = ast.parse((V3 / "main.py").read_text("utf-8"))
        load_line = next(n.lineno for n in tree.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                         and isinstance(n.value.func, ast.Name) and n.value.func.id == "load_dotenv")
        settings_line = next(n.lineno for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "infra.settings_http")
        self.assertLess(load_line, settings_line)

    def test_settings_origin_and_write_error(self):
        for method, path in [("get", "/settings"), ("put", "/settings"), ("post", "/settings/test/llm"), ("post", "/settings/test/vision")]:
            kwargs = {} if method == "get" else {"json": {"values": {}} if method == "put" else {}}
            res = getattr(self.client, method)(path, headers={"Origin": "https://foreign.invalid"}, **kwargs)
            self.assertEqual((res.status_code, res.json()["code"]), (403, "forbidden_origin"))
            self.assertEqual(res.json()["error"], t("settings.error.forbidden_origin"))
        with patch.object(H, "update_env", side_effect=OSError("offline disk error")):
            res = self.client.put("/settings", json={"values": {"MIN_CHARTS": 5}})
        self.assertEqual((res.status_code, res.json()["code"]), (500, "write_failed"))
        self.assertEqual(res.json()["error"], t("settings.error.write_failed", error="offline disk error"))

    def test_probe_http_saved_key_protection_and_no_write(self):
        with patch.dict(os.environ, BASE_URL="https://offline.invalid/v1", API_KEY="sk-saved-offline", MODEL_NAME="offline",
                        VISION_BASE_URL="https://offline.invalid/v1", VISION_API_KEY="sk-vision-offline", VISION_MODEL_NAME="offline"):
            for route in ("llm", "vision"):
                res = self.client.post(f"/settings/test/{route}", json={})
                self.assertTrue(res.json()["ok"], res.text)
                before = len(self.requests)
                res = self.client.post(f"/settings/test/{route}", json={"base_url": "https://foreign.invalid/v1"})
                self.assertEqual((res.status_code, res.json()["code"]), (400, "key_required"))
                self.assertEqual(res.json()["error"], t("settings.error.key_required"))
                self.assertEqual(len(self.requests), before)
        self.assertFalse(self.path.exists())

    def test_probe_structured_real_parser_and_language(self):
        result = self.probe()
        self.assertTrue(result["ok"], result)
        self.assertEqual([(s["name"], s["ok"], s["code"]) for s in result["steps"]], [("connect", True, ""), ("structured", True, "")])
        self.localized(result["message"])
        req = self.requests[-1]
        self.assertEqual(req["tool_choice"], "auto")
        self.assertNotIn("response_format", req)
        schema = req["tools"][0]["function"]
        self.assertEqual(schema["name"], "ProbeAnswer")
        self.assertEqual({k: v["type"] for k, v in schema["parameters"]["properties"].items()},
                         {"total": "integer", "words": "array", "ok": "boolean"})
        self.assertEqual(result["steps"][1]["detail"], {"total": 42, "words": t("probe.expected_words").split(","), "ok": True})
        for request in self.requests:
            for message in request["messages"]:
                self.localized(message["content"])
        for field in schema["parameters"]["properties"].values():
            self.localized(field["description"])
        self.mode = "reverse_words"
        self.assertTrue(self.probe()["ok"])

    def test_probe_uses_provider_default_temperature(self):
        for model in ("gpt-6.1-terra", "deepseek-chat"):
            with self.subTest(model=model):
                self.requests.clear()
                result = asyncio.run(P.probe("https://offline.invalid/v1", "offline-key", model,
                                             vision=True, timeout=5))
                self.assertTrue(result["ok"], result)
                self.assertEqual(len(self.requests), 3)
                for body in self.requests:
                    self.assertNotIn("temperature", body)
                    self.assertEqual(body["model"], model)
                self.assertEqual(self.requests[1]["tool_choice"], "auto")

    def test_probe_rejects_wrong_values_and_bad_schema(self):
        for mode, code in [("wrong_total", "bad_values"), ("wrong_words", "bad_values"), ("wrong_ok", "bad_values"),
                           ("other_language_words", "bad_values"), ("bad_schema", "bad_schema"), ("bad_json", "bad_schema"),
                           ("no_tool_call", "no_tool_call"), ("tool_400", "no_tool_call")]:
            with self.subTest(mode=mode):
                self.mode = mode
                result = self.probe()
                self.assertFalse(result["ok"])
                self.assertEqual(result["steps"][1]["code"], code)
                self.localized(result["message"])

    def test_probe_provider_errors_skip_and_preserve_detail(self):
        for mode in ("auth", "permission", "model_not_found", "bad_url", "rate_limit", "server_error", "timeout", "network"):
            with self.subTest(mode=mode):
                self.mode = mode
                result = self.probe(vision=True)
                self.assertFalse(result["ok"])
                self.assertEqual(result["steps"][0]["code"], mode)
                self.assertEqual([s["code"] for s in result["steps"][1:]], ["skipped", "skipped"])
                self.localized(result["message"])
        self.mode = "bad_request"
        result = self.probe()
        self.assertEqual(result["steps"][0]["code"], "bad_request")
        self.assertIn("provider detail 原始错误", result["message"])
        self.assertTrue(result["message"].endswith("provider detail 原始错误"))
        self.assertEqual(P.classify_error(RuntimeError("raw detail")), ("unknown", "RuntimeError: raw detail"))

    def test_probe_missing_and_url_do_not_call_model(self):
        for url, key, model in [("", "", ""), ("invalid", "offline", "offline")]:
            result = asyncio.run(P.probe(url, key, model, vision=True))
            self.assertFalse(result["ok"])
            self.localized(result["message"])
            self.assertFalse(self.requests)
        if LANG == "zh":
            self.assertEqual(asyncio.run(P.probe("", "", ""))["message"], "请先填写：接口地址、API Key、模型名称")

    def test_probe_vision_all_eight_images_both_languages(self):
        for color in P.COLORS:
            for shape in P.SHAPES:
                for language in ("zh", "en"):
                    with self.subTest(color=color, shape=shape, language=language):
                        self.vision_language = language
                        with patch.object(P.random, "choice", side_effect=[color, shape]):
                            result = self.probe(vision=True)
                        self.assertTrue(result["ok"], result)
                        step = result["steps"][2]
                        self.localized(step["label"])
                        self.localized(step["message"])
                        self.localized(step["detail"]["expected"])
                        req = self.requests[-1]
                        for field in req["tools"][0]["function"]["parameters"]["properties"].values():
                            self.localized(field["description"])
                        self.localized(req["messages"][-1]["content"][0]["text"])

    def test_probe_vision_wrong_answers_and_both_requirements(self):
        for mode, code in [("wrong_color", "cannot_see_image"), ("wrong_shape", "cannot_see_image"),
                           ("blind", "cannot_see_image"), ("no_vision", "no_vision"), ("vision_no_call", "no_tool_call")]:
            self.mode = mode
            with patch.object(P.random, "choice", side_effect=["蓝色", "正方形"]):
                result = self.probe(vision=True)
            self.assertFalse(result["ok"])
            self.assertEqual(result["steps"][2]["code"], code)
            self.assertTrue(all(s["ok"] for s in result["steps"][:2]))
            self.localized(result["message"])
        self.mode = "no_tool_call"
        self.probe(vision=True)
        self.assertEqual(self.requests[-1]["tools"][0]["function"]["name"], "VisionAnswer")

    def test_probe_chinese_prompt_bytes_preserved(self):
        if LANG != "zh":
            return
        self.assertEqual(P._CONNECT_PROMPT, "这是一次接口自检，只回复 OK。")
        self.assertEqual(P._STRUCT_PROMPT, "这是一次接口自检。请调用工具返回：total = 17 + 25 的结果；words = 把“苹果,香蕉,橙子”按逗号拆开的列表；ok = true。")
        self.assertEqual(P._VISION_PROMPT, "这是一次接口自检。看这张图，调用工具告诉我图中间那个图形的颜色和形状。")

    def test_dashboard_generated_program_and_layout_unchanged(self):
        stream = {"data_cleaning": "df = df.dropna()", "dashboard_layout": "st.title('Quarterly report')\nst.sidebar.metric('Revenue', 123)",
                  "viz_chart_01": "st.subheader('📊 Revenue')\nst.write(df['sales'])", "viz_chart_02": "st.write('Second')", "viz_chart_03": "st.write('Third')"}
        plan = ["viz_chart_03", "viz_chart_01"]
        insights = {"chart_01": "A quote: 'x'\nSecond line\\tail", "viz_chart_03": "Stable trend"}
        code = D._build_app_code(stream, "C:\\demo\\data.xlsx", plan, insights, "tabs")
        tree = ast.parse(code)
        self.assertEqual(code, D._build_app_code(stream, "C:\\demo\\data.xlsx", plan, insights, "two_col"))
        self.assertLess(code.index("# ----- viz_chart_03"), code.index("# ----- viz_chart_01"))
        self.assertEqual(code.count("st.caption("), 2)
        self.assertIn("DATA_PATH = r'C:/demo/data.xlsx'", code)
        self.assertNotIn("📊", code)
        if LANG == "zh":
            self.assertEqual(digest(code), "859f9e831f18632e447316897b1a3a5b664aa01aeb1480bd1a18678b8e6249ac")
        else:
            self.assertFalse(CJK.search(code))
        # Restore only the two localized program literals; executable layout/data logic must match baseline.
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == t("dashboard.page_title"):
                node.value = "数据分析仪表盘"
            elif isinstance(node, ast.Constant) and node.value == t("dashboard.data_not_found", path=""):
                node.value = "数据文件未找到: "
        self.assertEqual(digest(ast.dump(tree)), "7d7432be2a2118079662d834e186b589e6816e719f3a30227a7efdc0f5af68f3")

    def test_dashboard_generated_program_executes_missing_data_message(self):
        class Stop(Exception):
            pass
        st = SimpleNamespace(set_page_config=Mock(), markdown=Mock(), error=Mock(), stop=Mock(side_effect=Stop))
        code = D._build_app_code({}, str(ROOT / "absent.xlsx"))
        with patch.dict(sys.modules, {"streamlit": st}):
            with self.assertRaises(Stop):
                exec(compile(code, "temporary-app.py", "exec"), {})
        self.assertEqual(st.error.call_args.args[0], t("dashboard.data_not_found", path=str(ROOT / "absent.xlsx").replace("\\", "/")))

    def test_dashboard_port_and_dependency_errors_without_binding(self):
        sock = Mock()
        sock.__enter__ = Mock(return_value=sock)
        sock.__exit__ = Mock(return_value=False)
        with patch.object(D.socket, "socket", return_value=sock):
            with self.assertRaisesRegex(RuntimeError, re.escape(t("dashboard.ports_busy", start=8510, end=8511))):
                D._find_free_port(8510, 8511)
        proc = Mock(returncode=7)
        proc.poll.return_value = 7
        self.assertEqual(D._wait_port_ready("127.0.0.1", 8510, proc=proc), (False, t("dashboard.process_exited", code=7)))
        self.assertEqual(D._wait_port_ready("127.0.0.1", 8510, timeout=0), (False, t("dashboard.port_timeout", timeout=0)))
        with patch("importlib.util.find_spec", return_value=None):
            self.assertEqual(D._check_streamlit_available(), t("dashboard.install_streamlit", python=sys.executable))
        with patch("importlib.util.find_spec", side_effect=RuntimeError("raw detail")):
            self.assertEqual(D._check_streamlit_available(), t("dashboard.streamlit_check_failed", error="raw detail"))

    def test_dashboard_deploy_relaunch_errors_and_files(self):
        mgr = D.LocalDashboardManager(output_root=str(ROOT))
        tid = "12345678-1234-1234-1234-123456789abc"
        with self.assertRaisesRegex(ValueError, re.escape(t("dashboard.invalid_thread_id", thread_id=repr("../x")))):
            mgr.relaunch("../x")
        with self.assertRaisesRegex(FileNotFoundError, re.escape(t("dashboard.code_missing", path=ROOT / tid / "dashboard" / "app.py"))):
            mgr.relaunch(tid)
        with patch.object(D, "_check_streamlit_available", return_value=None):
            with self.assertRaisesRegex(FileNotFoundError, re.escape(t("dashboard.data_missing", path="absent.xlsx"))):
                mgr.deploy(tid, {}, "absent.xlsx", output_root=str(ROOT))
            folder = ROOT / tid / "dashboard"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "app.py").write_text("# no data path", encoding="utf-8")
            with self.assertRaisesRegex(FileNotFoundError, re.escape(t("dashboard.app_data_missing", path=t("dashboard.no_data_path")))):
                mgr.relaunch(tid)
            source = ROOT / "sample.xlsx"
            source.write_bytes(b"not opened by deployment")
            with patch.object(mgr, "_spawn", return_value="http://offline") as spawn:
                self.assertEqual(mgr.deploy(tid, {}, str(source), output_root=str(ROOT)), "http://offline")
            self.assertTrue((folder / "sample.xlsx").is_file())
            ast.parse((folder / "app.py").read_text("utf-8"))
            self.assertEqual(spawn.call_args.args[0:2], (tid, ROOT))

    def test_dashboard_start_failure_preserves_log_and_cleanup(self):
        for blocking in (False, True):
            mgr = D.LocalDashboardManager(output_root=str(ROOT))
            folder = ROOT / ("spawn_" + str(blocking)) / "dashboard"
            folder.mkdir(parents=True, exist_ok=True)
            proc = Mock(pid=123, returncode=9)
            proc.poll.return_value = 9
            sink = io.StringIO()
            with patch.object(D, "_find_free_port", return_value=8510), patch("builtins.open", return_value=sink), \
                 patch.object(D.subprocess, "Popen", return_value=proc) as popen, patch.object(D.time, "sleep"), \
                 patch.object(D, "_wait_port_ready", return_value=(False, "offline reason")), \
                 patch.object(mgr, "_read_log_tail", return_value="provider log 原始日志"), patch.object(mgr, "stop") as stop:
                with self.assertRaises(RuntimeError) as caught:
                    mgr._spawn(folder.parent.name, ROOT, wait_ready=blocking, wait_timeout=30)
            expected = t("dashboard.start_failed", reason="offline reason", log_path=(folder / "streamlit.log").resolve(), tail="provider log 原始日志") if blocking else t("dashboard.process_quit", code=9, log_path=(folder / "streamlit.log").resolve(), tail="provider log 原始日志")
            self.assertEqual(str(caught.exception), expected)
            stop.assert_called_once_with(folder.parent.name)
            self.assertEqual(popen.call_args.args[0][0:4], [sys.executable, "-m", "streamlit", "run"])
            self.assertIn("--server.port=8510", popen.call_args.args[0])

    def test_router_bilingual_rules_and_prompt_placeholders(self):
        cases = [("分析趋势并画图", "analysis"), ("analyze trends and charts", "analysis"),
                 ("训练随机森林模型", "mining"), ("train a random forest model", "mining"),
                 ("每个月拆表生成脚本", "script"), ("write a reusable script to split tables", "script"),
                 ("用已有模型给新数据打分", "predict"), ("use an existing model to score new data", "predict")]
        with patch.object(R, "_has_usable_model", return_value=True), patch.object(R, "_looks_like_predict_data", return_value=False):
            for text, expected in cases:
                if LANG == "zh" and not CJK.search(text):
                    continue  # Original zh fallback vocabulary is unchanged; en supports both input languages.
                self.assertEqual(R._rule_based_route(text, True).intent, expected)
            for text in ("你好", "hello", "search the latest weather"):
                self.assertEqual(R._rule_based_route(text, False).intent, "chat")
            for text in (("分析趋势", "训练模型") if LANG == "zh" else ("分析趋势", "train a model")):
                self.assertTrue(R._rule_based_route(text, False).needs_clarify)
        for name in ("_MINING_KWS", "_ANALYSIS_KWS", "_SCRIPT_KWS", "_PREDICT_KWS"):
            words = getattr(R, name)
            self.assertTrue(any(CJK.search(w) for w in words))
            if LANG == "en":
                self.assertTrue(any(re.search("[a-z]", w) for w in words))
        system = load_prompt("router", "system")
        for token in R.ROUTE_INTENTS | {"needs_clarify", "cleaned_query", "target_column", "confidence"}:
            self.assertIn(token, system)
        self.assertEqual({f for _, f, _, _ in string.Formatter().parse(load_prompt("router", "user")) if f}, {"message", "has_file", "file_brief", "model_brief"})
        if LANG == "en":
            # Chinese remains only in quoted recognition examples; explanatory prose is English.
            self.assertFalse(CJK.search(re.sub(r'"[^"]*"', "", system)))
            for phrase in ("without retraining", "Apply these rules in order", "without a named target", "reusable script", "available-model list is empty"):
                self.assertIn(phrase, system)

    def test_id_columns_example_code_behavior(self):
        en = (V3 / "script_agents/prompts/en/id_columns.md").read_text("utf-8")
        zh = (V3 / "script_agents/prompts/zh/id_columns.md").read_text("utf-8")
        rendered = en.format(v1="account", v2="'account', 'absent'")
        code = re.search(r"```python\n(.*?)\n```", rendered, re.S)[1]
        before = re.search(r"```python\n(.*?)\n```", zh.format(v1="account", v2="'account', 'absent'"), re.S)[1]
        self.assertEqual(ast.dump(ast.parse(code)), ast.dump(ast.parse(before)))
        self.assertFalse(CJK.search(en))
        pandas = SimpleNamespace(read_excel=Mock(side_effect=[SimpleNamespace(columns=["account", "amount"]), "frame"]))
        scope = {"pd": pandas, "path": "sample.xlsx"}
        exec(code, scope)
        self.assertEqual(pandas.read_excel.call_args_list[0].kwargs, {"nrows": 0})
        self.assertEqual(pandas.read_excel.call_args_list[1].kwargs, {"dtype": {"account": str}})

    def test_resources_catalogs_preserve_old_values_and_placeholders(self):
        cats = {lang: json.loads((V3 / f"i18n/{lang}.json").read_text("utf-8")) for lang in ("zh", "en")}
        self.assertEqual(cats["zh"].keys(), cats["en"].keys())
        hashes = {"zh": "b3ab8f725f509756a57eeb360e04ee1a55fe50da3a439cf8d2a2897d705335c0",
                  "en": "6485763645144eeecfea2d2b0cc8ee8b28a033af0451cec845615311c4aa0d28"}
        def fields(value):
            return sorted((f, spec, conv or "") for _, f, spec, conv in string.Formatter().parse(value) if f is not None)
        for key in cats["zh"]:
            if key.startswith(("settings.", "probe.", "dashboard.")):
                self.assertEqual(fields(cats["zh"][key]), fields(cats["en"][key]), key)
        for lang, cat in cats.items():
            # Later analysis-output additions have their own bilingual regression.
            original = {k: v for k, v in cat.items()
                        if not k.startswith(("settings.", "probe.", "dashboard.", "visual_review.", "chart_evidence."))
                        and k != "analysis.insight.notes_language_fallback"}
            self.assertEqual(digest(canonical(original)), hashes[lang])
        for name in ("infra/settings_schema.py", "infra/settings_http.py", "infra/model_probe.py", "infra/local_dashboard.py"):
            source = (V3 / name).read_text("utf-8")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "t" and isinstance(node.args[0], ast.Constant):
                    self.assertIn(node.args[0].value, cats[LANG])


if __name__ == "__main__":
    try:
        with patch("socket.socketpair", self_pipe), patch("socket.socket.connect", no_network), \
             patch("socket.create_connection", side_effect=AssertionError("T15 attempted a network connection")):
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(OfflineCase)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(not result.wasSuccessful())
    finally:
        _TMP.cleanup()
