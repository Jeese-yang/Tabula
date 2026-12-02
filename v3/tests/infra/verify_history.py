"""/history 四个接口自测（9.27 第二节）。临时目录，不碰真实 history/。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.infra.verify_history
"""
import json
import os
import shutil
import sys
import tempfile
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v3.infra import history_store
from v3.infra.history_store import HistoryStore, history_router

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail and not ok else ""))


def rec(tid: str, **kw) -> dict:
    base = {"threadId": tid, "sessionId": "s1", "intent": "analysis", "question": "q",
            "createdAt": 1000, "status": "unfinished",
            "messages": [{"role": "user", "content": "你好"}]}
    base.update(kw)
    return base


def main() -> int:
    root = tempfile.mkdtemp(prefix="history_verify_")
    old_store = history_store._store
    history_store._store = HistoryStore(root)
    app = FastAPI()
    app.include_router(history_router)
    c = TestClient(app)
    try:
        t1, t2, t3 = (str(uuid.uuid4()) for _ in range(3))

        r = c.put(f"/history/{t1}", json=rec(t1))
        check("PUT 新建 200", r.status_code == 200 and r.json()["status"] == "unfinished", r.text)
        r = c.put(f"/history/{t1}", json=rec(t1, status="done", extra={"任意": [1, 2]}))
        check("PUT 覆盖", r.status_code == 200 and r.json()["status"] == "done")
        r = c.get(f"/history/{t1}")
        check("GET 整条原样返回（含未知字段、中文）",
              r.status_code == 200 and r.json()["extra"] == {"任意": [1, 2]}
              and r.json()["messages"][0]["content"] == "你好", r.text[:200])

        # sessionId 缺失不报错
        r = c.put(f"/history/{t2}", json={k: v for k, v in rec(t2, createdAt=3000).items()
                                          if k != "sessionId"})
        check("缺 sessionId 仍可写入", r.status_code == 200 and r.json()["sessionId"] is None, r.text)
        c.put(f"/history/{t3}", json=rec(t3, sessionId="s2", createdAt=2000))

        items = c.get("/history").json()["items"]
        check("列表按 createdAt 倒序", [i["threadId"] for i in items] == [t2, t3, t1],
              str([i["threadId"] for i in items]))
        check("列表不带 messages", all("messages" not in i for i in items))
        items = c.get("/history", params={"session_id": "s1"}).json()["items"]
        check("按 session_id 过滤", [i["threadId"] for i in items] == [t1], str(items))

        # 路径穿越 / 非 uuid
        check("非 uuid tid → 400", c.put("/history/abc", json={}).status_code == 400)
        check("编码的穿越 → 400/404",
              c.get("/history/..%2F..%2Fetc").status_code in (400, 404))
        check("GET 非法 tid → 400", c.get("/history/not-a-uuid").status_code == 400)

        # 格式
        check("非 JSON → 400", c.put(f"/history/{uuid.uuid4()}", content=b"{bad").status_code == 400)
        check("JSON 数组 → 400", c.put(f"/history/{uuid.uuid4()}", json=[1]).status_code == 400)
        t_mis = str(uuid.uuid4())
        check("body threadId 与路径不一致 → 400",
              c.put(f"/history/{t_mis}", json=rec(str(uuid.uuid4()))).status_code == 400)

        # 大小上限
        os.environ["HISTORY_MAX_MB"] = "0.01"   # ~10KB
        big = rec(str(uuid.uuid4()))
        t_big = big["threadId"]
        big["messages"] = [{"content": "x" * 20000}]
        r = c.put(f"/history/{t_big}", json=big)
        check("超过大小上限 → 413 且不落盘", r.status_code == 413
              and not os.path.exists(os.path.join(root, f"{t_big}.json")), str(r.status_code))
        os.environ.pop("HISTORY_MAX_MB")

        # 坏文件不拖垮列表
        with open(os.path.join(root, f"{uuid.uuid4()}.json"), "w", encoding="utf-8") as f:
            f.write("{半截")
        r = c.get("/history")
        check("坏文件跳过、列表照常", r.status_code == 200 and len(r.json()["items"]) == 3)

        # 删除只删历史
        check("DELETE 200", c.delete(f"/history/{t1}").status_code == 200)
        check("DELETE 后 GET 404", c.get(f"/history/{t1}").status_code == 404)
        check("重复 DELETE 404", c.delete(f"/history/{t1}").status_code == 404)
        check("DELETE 后列表不再有", t1 not in [i["threadId"] for i in c.get("/history").json()["items"]])
        check("没有残留临时文件", not [f for f in os.listdir(root) if f.endswith(".tmp")])

        # 大写 uuid 与小写指向同一条
        c.put(f"/history/{t3.upper()}", json=rec(t3, sessionId="s2", status="failed"))
        check("大小写 uuid 指向同一条", c.get(f"/history/{t3}").json()["status"] == "failed")

        # 真实 main.py 上已挂载（只看路由表，不起服务）
        from v3.main import app as real_app
        paths = {(getattr(r, "path", ""), m) for r in real_app.routes for m in getattr(r, "methods", [])}
        check("main.py 挂上了四个 /history 接口",
              {("/history", "GET"), ("/history/{thread_id}", "GET"),
               ("/history/{thread_id}", "PUT"), ("/history/{thread_id}", "DELETE")} <= paths)
    finally:
        history_store._store = old_store
        shutil.rmtree(root, ignore_errors=True)
        os.environ.pop("HISTORY_MAX_MB", None)

    n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"\n{len(RESULTS) - n_fail} PASS / {n_fail} FAIL")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
