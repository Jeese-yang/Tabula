"""/changelog 自测。临时目录，不碰真实 v3/changelog/（最后单独读一遍真实目录确认样例能解析）。

运行：PYTHONUTF8=1 .venv/Scripts/python.exe -m v3.tests.infra.verify_changelog
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v3.infra.changelog import changelog_router, list_entries, parse_version

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail and not ok else ""))


def main() -> int:
    # 排序键
    check("1.10 > 1.9", parse_version("v1.10.0") > parse_version("1.9.0"))
    check("正式版 > 同号预发布", parse_version("1.0.0") > parse_version("1.0.0-beta"))
    check("1.2 与 1.2.0 同序", parse_version("1.2") == parse_version("v1.2.0"))
    check("非版本号 → None", parse_version("README") is None and parse_version("草稿") is None)

    root = Path(tempfile.mkdtemp(prefix="changelog_verify_"))
    old = os.environ.get("CHANGELOG_DIR")
    os.environ["CHANGELOG_DIR"] = str(root)
    try:
        (root / "v0.9.0.md").write_text("# 老版本\n\n- 修了点东西\n\n2026/9/1\n", encoding="utf-8")
        (root / "v0.10.0.md").write_text("- 没标题\n- 第二行\n\n2026-10-26\n\n\n", encoding="utf-8")
        (root / "1.0.0-beta.md").write_text("# 测试版\n正文\n", encoding="utf-8")       # 没日期
        (root / "v0.8.0.md").write_bytes("﻿# 带BOM\r\n正文\r\n2026.08.01\r\n".encode("utf-8"))
        (root / "README.md").write_text("不是版本号", encoding="utf-8")
        (root / "v0.7.0.txt").write_text("不是 md", encoding="utf-8")

        items = list_entries()
        check("版本号倒序 + 跳过非版本号 / 非 md",
              [e["version"] for e in items] == ["1.0.0-beta", "0.10.0", "0.9.0", "0.8.0"],
              str([e["version"] for e in items]))
        by = {e["version"]: e for e in items}
        check("日期 2026/9/1 规范化并从正文去掉",
              by["0.9.0"]["date"] == "2026-09-01" and "2026" not in by["0.9.0"]["content"], str(by["0.9.0"]))
        check("标题取 # 行且不留在正文", by["0.9.0"]["title"] == "老版本" and "#" not in by["0.9.0"]["content"])
        check("没标题 → v版本号；尾部空行不影响日期",
              by["0.10.0"]["title"] == "v0.10.0" and by["0.10.0"]["date"] == "2026-10-26")
        check("没日期 → null，正文保留", by["1.0.0-beta"]["date"] is None and by["1.0.0-beta"]["content"] == "正文")
        check("BOM + CRLF", by["0.8.0"]["title"] == "带BOM" and by["0.8.0"]["date"] == "2026-08-01"
              and by["0.8.0"]["content"] == "正文", str(by["0.8.0"]))

        app = FastAPI()
        app.include_router(changelog_router)
        c = TestClient(app)
        r = c.get("/changelog")
        check("GET /changelog latest", r.status_code == 200 and r.json()["latest"] == "1.0.0-beta", r.text[:200])
        check("返回体不带内部排序键", "_key" not in r.json()["items"][0])
        r = c.get("/changelog/0.9.0")
        check("GET 单条（不带 v）", r.status_code == 200 and r.json()["title"] == "老版本", r.text[:200])
        check("GET 单条（带 v）", c.get("/changelog/v0.9.0").status_code == 200)
        check("不存在 → 404", c.get("/changelog/9.9.9").status_code == 404)
        check("格式不对 → 400", c.get("/changelog/abc").status_code == 400)

        shutil.rmtree(root)
        r = c.get("/changelog")
        check("目录不存在 → 空列表", r.status_code == 200 and r.json() == {"latest": None, "items": []}, r.text)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        if old is None:
            os.environ.pop("CHANGELOG_DIR", None)
        else:
            os.environ["CHANGELOG_DIR"] = old

    real = list_entries(Path(__file__).resolve().parents[2] / "changelog")
    check("仓库自带样例都能解析且有日期", len(real) >= 2 and all(e["date"] for e in real),
          str([(e["version"], e["date"]) for e in real]))

    bad = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
