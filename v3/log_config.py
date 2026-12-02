"""全局日志捕获配置 — main.py 启动时调用 setup_logging() 即可。

两个 sink：
- Sink 1: 全量日志按天轮转写文件（保留 30 天）
- Sink 2: WARNING+ERROR 写结构化 JSONL，供 memory_agent 消费
"""
import json
import os
from pathlib import Path

from loguru import logger

# 日志目录（相对于项目根目录）
LOG_DIR = Path("logs")
STRUCTURED_LOG_DIR = LOG_DIR / "structured"


def setup_logging(log_dir: str | Path | None = None):
    """配置全局 loguru sink，一次调用全局生效。

    Args:
        log_dir: 日志根目录，默认为项目根 logs/
    """
    base = Path(log_dir) if log_dir else LOG_DIR
    structured = base / "structured"
    os.makedirs(structured, exist_ok=True)

    # 移除默认 stderr sink（避免重复输出）
    # 注意：如果 test_agent.py 已经 remove 过，这里再 remove 一次也无害
    logger.remove()

    # 恢复 stderr 输出（保持开发时能在控制台看到日志）
    logger.add(
        sink=__import__("sys").stderr,
        level="INFO",
        format="<green>{time:HH:mm:ss}</green> | <level>{level:<7}</level> | "
               "<cyan>{module}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
               "<level>{message}</level>",
    )

    # Sink 1: 全量日志，按天轮转，保留 30 天
    logger.add(
        str(base / "agent_{time:YYYY-MM-DD}.log"),
        rotation="1 day",
        retention="30 days",
        level="INFO",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level:<7} | {module}:{function}:{line} | {message}",
        encoding="utf-8",
    )

    # Sink 2: 结构化 JSONL（仅 WARNING + ERROR），供 memory_agent 读取
    logger.add(
        _structured_sink_factory(structured),
        level="WARNING",
    )

    logger.info("全局日志系统已初始化")


def _structured_sink_factory(structured_dir: Path):
    """返回一个 sink 函数，将 WARNING/ERROR 写入按日期分割的 .jsonl 文件。

    使用工厂模式闭包捕获 structured_dir，避免全局变量。
    """
    def _sink(message):
        r = message.record
        entry = {
            "timestamp": r["time"].isoformat(),
            "level": r["level"].name,
            "module": r["module"],
            "function": r["function"],
            "line": r["line"],
            "message": r["message"],
            "thread_id": r["extra"].get("thread_id", "unknown"),
            "stage": r["extra"].get("stage", ""),
        }
        date_str = r["time"].strftime("%Y-%m-%d")
        fp = structured_dir / f"errors_{date_str}.jsonl"
        with open(fp, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return _sink


def get_structured_log_dir() -> Path:
    """返回结构化日志目录路径（供 memory_agent 读取时使用）"""
    return STRUCTURED_LOG_DIR


def read_thread_errors(thread_id: str, date_str: str | None = None) -> list[dict]:
    """读取指定 thread_id 的 WARNING/ERROR 日志条目。

    Args:
        thread_id: 要筛选的会话 ID
        date_str: 指定日期（YYYY-MM-DD），None 则读今天的

    Returns:
        匹配 thread_id 的日志条目列表
    """
    if date_str is None:
        from datetime import datetime
        date_str = datetime.now().strftime("%Y-%m-%d")

    fp = STRUCTURED_LOG_DIR / f"errors_{date_str}.jsonl"
    if not fp.exists():
        return []

    entries = []
    with open(fp, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                if entry.get("thread_id") == thread_id:
                    entries.append(entry)
            except json.JSONDecodeError:
                continue

    return entries
