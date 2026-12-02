"""经验出口适配；原文不回写。保护可识别的字面量，无法验证的转换跳过。

缓存仅保存经过校验的遮罩正文；不保存凭证或原始参数值。语言识别是保守启发式，
不是语义证明。未标记、也无元数据的自然语言列名无法可靠区别于叙述，见 T14。
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from loguru import logger

from ..infra.i18n import get_lang

VERSION = "lesson-output-v1"
MAX_ITEMS, MAX_CHARS, MAX_TEXT = 20, 24000, 8000
MAX_CACHE = 512
TIMEOUT = 18.0
_LOCK = threading.Lock()
_WORKER = threading.BoundedSemaphore(1)
_TOKEN = re.compile(r"__LO_\d+__")
_CJK = re.compile(r"[\u3400-\u9fff]")
_WORDS = re.compile(r"[A-Za-z]{2,}")
_LITERALS = re.compile(
    r"```[\s\S]*?```|`[^`\n]+`|\"(?:\\.|[^\"\\])*\"|(?<!\w)'(?:\\.|[^'\\\n])*'(?!\w)|"
    r"「[^」]+」|“[^”]+”|"
    r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_.]*(?:\([^()\n]*\)|\[[^\[\]\n]*\])|"
    r"(?:[A-Za-z0-9_\u3400-\u9fff.-]+[\\/])+[^\s,，;；。)）\]}>\"']+|"
    r"(?:[A-Za-z]:[\\/]|(?:\.{0,2}|~)/)[^\s,，;；。)）\]}>\"']+|"
    r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*\s*=\s*[A-Za-z0-9_.+-]+|"
    r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*(?:[_.][A-Za-z_][A-Za-z0-9_]*)+|"
    r"(?<![A-Za-z0-9_])[a-z]+[A-Z][A-Za-z]*|"
    r"(?<![A-Za-z0-9_])[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?|\{[A-Z_]+\}")


def protect(text: str, terms=()) -> tuple[str, list[str]]:
    """先找完整 JSON/代码/引号/路径，再合并元数据标识的区间；逐字恢复。"""
    if _TOKEN.search(text):
        raise ValueError("reserved_token")
    # 成功参数必须是完整 JSON；残损参数不能当作普通叙述交给模型猜。
    marker = "；成功时的参数："
    if marker in text:
        obj = json.loads(text.split(marker, 1)[1])
        if not isinstance(obj, dict):
            raise ValueError("invalid_success_arguments")
    spans = [(m.start(), m.end()) for m in _LITERALS.finditer(text)]
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            obj, n = decoder.raw_decode(text[m.start():])
            if isinstance(obj, (dict, list)):
                spans.append((m.start(), m.start() + n))
        except ValueError:
            pass
    for term in sorted({str(x) for x in terms if x}, key=len, reverse=True):
        # ASCII 单词不匹配其他词内部；中文标识依赖上游元数据。
        pattern = re.escape(term)
        if term.isascii() and term.isidentifier():
            pattern = rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
        spans.extend((m.start(), m.end()) for m in re.finditer(pattern, text))
    merged = []
    for a, b in sorted(spans):
        if merged and a < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    parts, literals, end = [], [], 0
    for a, b in merged:
        parts.extend((text[end:a], f"__LO_{len(literals)}__"))
        literals.append(text[a:b])
        end = b
    return "".join([*parts, text[end:]]), literals


def language(text: str) -> str | None:
    narrative = _TOKEN.sub("", text)
    if _CJK.search(narrative):
        if re.search(r"\b[A-Za-z]{2,}(?:[ \t]+[A-Za-z]{2,}){3,}\b", narrative):
            return "mixed"
        return "zh"
    return "en" if _WORDS.search(narrative) else None


def valid(source: str, result: str, target: str) -> bool:
    if not isinstance(result, str) or not result.strip() or len(result) > MAX_TEXT:
        return False
    if Counter(_TOKEN.findall(source)) != Counter(_TOKEN.findall(result)):
        return False
    # 禁止模型另造数字或代码/路径；已有字面量只能经占位符恢复。
    rest = _TOKEN.sub("", result)
    if _LITERALS.search(rest) or language(result) != target:
        return False
    return True


def _restore(masked: str, literals: list[str]) -> str:
    return _TOKEN.sub(lambda m: literals[int(m.group()[5:-2])], masked)


def _model_id() -> str:
    # 凭证轮换不影响内容；端点/模型/协议/提示词变化均使缓存失效。
    from ..agents.prompts import load_prompt
    data = [VERSION, os.getenv("BASE_URL", ""), os.getenv("MODEL_NAME", "") or "gpt-4.1",
            load_prompt("lesson_output")]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def default_writer():
    if not os.getenv("API_KEY", "").strip():
        return None
    from langchain_openai import ChatOpenAI
    from pydantic import BaseModel

    class Translation(BaseModel):
        items: list[str]

    llm = ChatOpenAI(base_url=os.getenv("BASE_URL", "") or None,
                     api_key=os.environ["API_KEY"], model=os.getenv("MODEL_NAME") or "gpt-4.1",
                     temperature=0, timeout=15, max_retries=0, max_tokens=6000).with_structured_output(
                         Translation, method="function_calling", tool_choice="auto")

    def call(items, target):
        from langchain_core.messages import HumanMessage, SystemMessage
        from ..agents.prompts import load_prompt
        result = llm.invoke([SystemMessage(content=load_prompt("lesson_output")),
                             HumanMessage(content=json.dumps({"target": target, "items": items},
                                                             ensure_ascii=False))])
        return result.items if isinstance(result, Translation) else None
    return call


def _call(writer, items, target):
    # SDK timeout 不是总截止时间；守卫线程保证主任务等待有界，挂住时不累积线程。
    if not _WORKER.acquire(blocking=False):
        raise TimeoutError("worker_busy")
    done, box = threading.Event(), []

    def run():
        try:
            box.append(writer(items, target))
        except Exception:
            box.append(None)  # 不把可能含凭证/正文的供应商异常写入日志
        finally:
            _WORKER.release()
            done.set()
    try:
        threading.Thread(target=run, daemon=True, name="lesson-output").start()
    except Exception:
        _WORKER.release()
        raise
    if not done.wait(TIMEOUT):
        raise TimeoutError("translation_deadline")
    return box[0]


def _cache_path() -> Path:
    from .store import default_db_path
    return default_db_path().with_name("lesson_output_cache.db")


def adapt_texts(texts: list[str], *, protected=None, cache_path=None, writer=None,
                model_id: str | None = None) -> list[str | None]:
    """与输入等长；None 表示不可注入。一次调用至多一个有界批次，无自动重试。"""
    target = get_lang()
    out = [None] * len(texts)
    pending = []
    size = 0
    for i, text in enumerate(texts):
        try:
            if not text or len(text) > MAX_TEXT:
                raise ValueError("empty_or_oversize")
            masked, literals = protect(text, (protected or {}).get(i, ()))
            detected = language(masked)
            if detected is None or detected == target:
                out[i] = text
                continue
            if len(pending) >= MAX_ITEMS or size + len(masked) > MAX_CHARS:
                raise ValueError("batch_budget")
            pending.append((i, text, masked, literals))
            size += len(masked)
        except Exception as exc:
            logger.warning("lesson_output: item={} skipped reason={}", i, type(exc).__name__)
    if not pending:
        return out
    if not _LOCK.acquire(timeout=TIMEOUT + 2):
        logger.warning("lesson_output: skipped reason=queue_deadline")
        return out
    conn = None
    try:
        cfg = model_id or _model_id()
        path = Path(cache_path) if cache_path is not None else _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=1)
        conn.execute("PRAGMA auto_vacuum=FULL")
        conn.execute("CREATE TABLE IF NOT EXISTS translations (key TEXT PRIMARY KEY, text TEXT, at REAL)")
        todo = []
        for i, text, masked, literals in pending:
            key = hashlib.sha256(json.dumps([VERSION, cfg, target, text, masked, literals],
                                           ensure_ascii=False).encode()).hexdigest()
            row = conn.execute("SELECT text FROM translations WHERE key=?", (key,)).fetchone()
            if row and valid(masked, row[0], target):
                out[i] = _restore(row[0], literals)
            else:
                todo.append((i, masked, literals, key))
        if not todo:
            return out
        call = writer if writer is not None else default_writer()
        if call is None:
            logger.warning("lesson_output: skipped items={} reason=no_model", [x[0] for x in todo])
            return out
        results = _call(call, [x[1] for x in todo], target)
        if not isinstance(results, list) or len(results) != len(todo):
            logger.warning("lesson_output: skipped items={} reason=invalid_batch", [x[0] for x in todo])
            return out
        for (i, masked, literals, key), result in zip(todo, results):
            if not valid(masked, result, target):
                logger.warning("lesson_output: item={} key={} skipped reason=validation", i, key[:12])
                continue
            out[i] = _restore(result, literals)
            conn.execute("INSERT OR REPLACE INTO translations VALUES (?,?,?)", (key, result, time.time()))
        conn.execute("DELETE FROM translations WHERE key NOT IN "
                     "(SELECT key FROM translations ORDER BY at DESC, key LIMIT ?)", (MAX_CACHE,))
        conn.commit()
    except Exception as exc:
        logger.warning("lesson_output: skipped pending items={} reason={}",
                       [x[0] for x in pending if out[x[0]] is None], type(exc).__name__)
    finally:
        if conn is not None:
            conn.close()
        _LOCK.release()
    return out
