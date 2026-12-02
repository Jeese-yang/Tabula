"""流式输出工具 —— 跨子系统复用的"思考气泡"打字机。

放在 infra（共享层）：graph/、agents/、ann_agents/agents/ 都能 import，
不引入跨业务模块的循环依赖。
"""
from __future__ import annotations

import asyncio
import random


async def stream_think(writer, text: str, stage: str) -> None:
    """把一段已生成好的文字（如结构化输出的 reasoning/notes）伪装成打字机逐段流式发出。

    真实内容来自可靠的结构化输出（不牺牲 function_calling），这里只做"逐字吐"的观感：
    让前端看到"模型在思考"的过程，而非机械地等一个结果蹦出来。
    async + asyncio.sleep：sleep 时让出事件循环，不阻塞同进程其他请求
    （所以调用此函数的图节点必须是 async def）。
    事件走 custom（type=think / think_done），前端按 type 追加到"思考气泡"，
    按 stage 区分是哪个环节的思考（route / insight / mining_insight ...）。
    """
    text = (text or "").strip()
    if not text:
        return
    i, n = 0, len(text)
    while i < n:
        step = random.randint(2, 5)          # 每段随机 2~5 字，模拟自然打字节奏
        chunk = text[i:i + step]
        writer({"type": "think", "stage": stage, "content": chunk})
        i += step
        await asyncio.sleep(random.uniform(0.05, 0.1))
    writer({"type": "think_done", "stage": stage})
