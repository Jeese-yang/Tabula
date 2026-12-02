"""全量重建 L2 模式库：`python -m v3.lesson_wiki.rebuild [--dir memory/lessons] [--db 路径]`。

清空模式库后按时间顺序重放全部 L1 事件，打印签名去重率（事件数 / 模式数）。
只写派生库，不碰 JSONL。
"""
from __future__ import annotations

import argparse
import json


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从 memory/lessons 全量重建教训模式库")
    ap.add_argument("--dir", default="", help="lessons 目录（默认 memory_agent.LESSONS_DIR）")
    ap.add_argument("--db", default="", help="模式库路径（默认与 lessons 同级的 lessons_wiki.db）")
    args = ap.parse_args(argv)

    from .compiler import rebuild
    stat = rebuild(lesson_dir=args.dir or None, db_path=args.db or None)
    print(json.dumps(stat, ensure_ascii=False, indent=2))
    ratio = stat.get("dedupe_ratio")
    print(f"事件 {stat['compiled']} 条 → 模式 {stat['patterns']} 个"
          + (f"，去重率 {ratio}（事件/模式）" if ratio else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
