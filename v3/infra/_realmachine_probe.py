"""真机测试连接：用当前 .env 里的模型实测“测试连接”两个按钮背后的探针。

运行：./.venv/Scripts/python.exe -m v3.infra._realmachine_probe
会真的调用 BASE_URL / VISION_BASE_URL 各 2-3 次（很少的 token）。不打印密钥。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from dotenv import load_dotenv

from v3.infra.env_file import env_path
from v3.infra.model_probe import probe


def _show(title: str, res: dict) -> None:
    print(f"\n== {title}：{'通过' if res['ok'] else '未通过'} —— {res['message']}")
    for s in res["steps"]:
        mark = {True: "✓", False: "✗", None: "-"}[s["ok"]]
        print(f"  {mark} {s['label']:<6} {s['elapsed_ms']:>6}ms  {s['code'] or ''} {s['message']}")
        if s["detail"]:
            print(f"      {json.dumps(s['detail'], ensure_ascii=False)}")


async def main() -> int:
    load_dotenv(env_path())
    llm = await probe(os.getenv("BASE_URL", ""), os.getenv("API_KEY", ""),
                      os.getenv("MODEL_NAME", ""))
    _show(f"对话模型 {os.getenv('MODEL_NAME')}", llm)
    vis = await probe(os.getenv("VISION_BASE_URL", ""), os.getenv("VISION_API_KEY", ""),
                      os.getenv("VISION_MODEL_NAME", ""), vision=True)
    _show(f"视觉模型 {os.getenv('VISION_MODEL_NAME')}", vis)
    # 对照：拿对话模型测看图。★ 2026-09-29 实测 deepseek-v4-flash 三轮随机图全答对，
    #   它本身就是多模态的 —— 这一项只打印、不计入退出码。
    neg = await probe(os.getenv("BASE_URL", ""), os.getenv("API_KEY", ""),
                      os.getenv("MODEL_NAME", ""), vision=True)
    _show(f"对照：拿对话模型 {os.getenv('MODEL_NAME')} 测看图", neg)
    bad = await probe(os.getenv("BASE_URL", ""), "sk-definitely-wrong-000", os.getenv("MODEL_NAME", ""))
    _show("反例：错误的 Key", bad)
    return 0 if llm["ok"] and vis["ok"] and not bad["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main()))
