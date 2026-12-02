"""对接文档一致性自测 —— 文档承诺的东西，代码里必须真的有。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_predict._doc_selftest

为什么需要：对接文档是给前端看的【契约】，文档写错比不写更坑 ——
前端照着写 `data.metrics.f1_macro`，代码里没这字段就是运行时报错，
而且这类错误在后端自测里永远不会暴露（后端自己不读自己的文档）。

本文件把文档里的承诺逐条对回代码：
  · 事件名：文档提到 = 代码真的 writer 发出 = main.py 白名单里有
    （白名单漏一个，事件会被降级成 progress，前端收不到原名）
  · interrupt kind：文档提到 = 代码真的 interrupt 发出
  · resume_value 动作串：文档写的 action 值，代码里真的有对应分支
  · 接口返回字段：文档承诺的键，代码 return 里真的有
  · 端点路径：文档写的 URL，FastAPI 真的注册了

改了事件/字段但忘了同步文档时，这里会红。
"""
from __future__ import annotations

import glob
import os
import re

_PASS, _FAIL = [], []

_DOC = os.path.join("v3", "docs_开发日志", "对接文档.txt")


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _predict_src() -> str:
    """ann_predict 下所有 py 源码拼一起（找 writer/interrupt 用）。"""
    return "".join(_read(f) for f in
                   glob.glob(os.path.join("v3", "ann_predict", "**", "*.py"),
                             recursive=True))


def test_events(doc: str, main: str, pred: str) -> None:
    """事件名三方一致：文档 / 代码发出 / main.py 白名单。"""
    print("\n[1] predict 事件名（文档 = 代码发出 = 白名单）")
    for ev in ("model_selected", "input_validated", "predict_done"):
        in_doc = ev in doc
        emitted = f'"type": "{ev}"' in pred
        whitelisted = f'"{ev}"' in main
        _check(f"{ev} 三方一致", in_doc and emitted and whitelisted,
               f"文档={in_doc} 代码发出={emitted} 白名单={whitelisted}"
               + ("（白名单漏了会被降级成 progress，前端收不到原名）"
                  if not whitelisted else ""))


def test_event_fields(doc: str, pred: str) -> None:
    """文档为每个事件承诺的字段，代码 writer 里必须都有。"""
    print("\n[2] 事件字段（文档承诺的键代码必须发）")
    promised = {
        "model_selected": ["model_id", "target_column", "metrics",
                           "column_overlap", "reason"],
        "input_validated": ["ok", "n_rows", "hard_count", "warn_count", "issues"],
        "predict_done": ["n_rows", "result_path", "model_id", "task",
                         "distribution", "warnings", "note"],
    }
    for ev, keys in promised.items():
        # 取该事件所有 writer 块，字段取并集（多处发出点已由 _graph_selftest 验一致性）
        found: set[str] = set()
        for m in re.finditer(rf'"type": "{ev}"', pred):
            seg = pred[m.start():m.start() + 600]
            found |= set(re.findall(r'"(\w+)":', seg))
        missing = [k for k in keys if k not in found]
        _check(f"{ev} 字段齐备", not missing, f"代码里缺 {missing}")


def test_interrupt_kinds(doc: str, pred: str) -> None:
    """interrupt kind 与 resume 动作串。"""
    print("\n[3] interrupt kind 与 resume 动作")
    for kind in ("pick_model", "invalid_input"):
        _check(f"{kind} 文档与代码都有",
               kind in doc and f'"kind": "{kind}"' in pred,
               f"文档={kind in doc} 代码={f'kind: {kind}' in pred}")

    # 文档写的 action 值，predict 侧代码必须真的判断它
    for action in ("pick", "retry", "force"):
        _check(f'resume action="{action}" 代码有对应分支',
               f'"{action}"' in pred, "文档写了但代码不认，用户点了会走兜底")

    # confirm/edit 属 mining 侧的 missing_target，不该在 predict 里
    mining = _read(os.path.join("v3", "ann_agents", "agents",
                                "mining_insight_agent.py"))
    _check('resume action="confirm"/"edit" 在 mining 侧',
           '"confirm"' in mining and '"edit"' in mining, "")


def test_endpoints(doc: str) -> None:
    """文档写的端点，FastAPI 真的注册了。"""
    print("\n[4] 端点注册")
    from v3.main import app
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    for p in ("/models", "/predict", "/route", "/health",
              "/models/orphans", "/models/{model_id}"):
        _check(f"{p} 已注册", p in paths, f"已注册的: {sorted(paths)[:12]}")
    # 文档里写的是 /models/{model_id} 的实例形式，按关键词查
    for kw in ("/models", "/predict", "/route", "/health", "/models/orphans",
               "DELETE /models/"):
        _check(f"文档里有 {kw} 的说明", kw in doc, "")

    # ★ 路由顺序：/models/orphans 必须在 /models/{model_id} 之前注册，
    # 否则请求 /models/orphans 会被后者当成 model_id="orphans" 吞掉。
    order = [r.path for r in app.routes if hasattr(r, "path")]
    if "/models/orphans" in order and "/models/{model_id}" in order:
        _check("路由顺序：orphans 在 {model_id} 之前",
               order.index("/models/orphans") < order.index("/models/{model_id}"),
               "顺序反了 → GET/DELETE /models/orphans 会被当成 model_id 处理")


def test_predict_return_fields(doc: str, main: str) -> None:
    """POST /predict 成功返回的字段，文档承诺的必须都在。"""
    print("\n[5] POST /predict 返回字段")
    i = main.find('"preview": json.loads')
    _check("找到成功返回块", i > 0, "代码结构变了？")
    if i <= 0:
        return
    blk = main[main.rfind("return {", 0, i):i + 200]
    have = set(re.findall(r'"(\w+)":', blk))
    for k in ("thread_id", "model_id", "target_column", "task", "n_rows",
              "result_url", "warnings", "preview"):
        _check(f"返回含 {k}", k in have, f"实际={sorted(have)}")

    # 三种"没成功"的字段
    seg = main[main.find("async def predict_endpoint"):
               main.find('@app.get("/health")')]
    for k in ("need_pick", "candidates", "validation_message"):
        _check(f"错误分支含 {k}", k in seg, "文档写了这个字段但代码不返回")


def test_memory_done_fields(doc: str) -> None:
    """memory_done 的新字段（前端据此判断"能不能拿去预测"）。"""
    print("\n[6] memory_done 新字段")
    mem = _read(os.path.join("v3", "ann_agents", "agents", "mining_memory.py"))
    for k in ("inference_ok", "inference_note", "model_id"):
        _check(f"memory_done 发出 {k}", f'"{k}"' in mem, "")
        _check(f"{k} 在文档里有说明", k in doc, "")


def test_route_intents(doc: str) -> None:
    """文档列的 intent 取值与代码枚举一致。"""
    print("\n[7] intent 枚举")
    from v3.agents.router_agent import ROUTE_INTENTS
    for it in ROUTE_INTENTS:
        _check(f"intent={it} 在文档里出现", it in doc,
               "代码支持但文档没写，前端不知道会收到它")
    _check("predict 在枚举里", "predict" in ROUTE_INTENTS, str(ROUTE_INTENTS))


def main() -> int:
    print("=" * 66)
    print("对接文档一致性自测（文档承诺 vs 代码实际）")
    print("=" * 66)

    if not os.path.isfile(_DOC):
        print(f"[SKIP] 找不到 {_DOC}")
        return 0

    doc = _read(_DOC)
    main_src = _read(os.path.join("v3", "main.py"))
    pred = _predict_src()

    test_events(doc, main_src, pred)
    test_event_fields(doc, pred)
    test_interrupt_kinds(doc, pred)
    test_endpoints(doc)
    test_predict_return_fields(doc, main_src)
    test_memory_done_fields(doc)
    test_route_intents(doc)

    print("\n" + "=" * 66)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 66)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
