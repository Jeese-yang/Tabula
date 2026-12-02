"""把平铺的 `memory/lessons/*.json` 迁进 `lessons/<intent>/<schema_fp>.jsonl`。

用法：
    python -m v3.tools.migrate_lessons --dry-run     # 只看会怎么搬，不动文件
    python -m v3.tools.migrate_lessons               # 真搬（旧文件移进 _migrated/）

【为什么要迁而不是"新旧并存就算了"】
读侧（`lesson_meta.iter_lesson_records`）**两种格式都读**，所以不迁也不会丢教训。
但不迁的话判重永远不生效：旧记录没有 `dedupe_key`，新写的同一个坑会另起一行，
于是"同一个坑踩过几次"这个权重信号从 0 开始重新数。

【为什么旧文件是移走而不是删】
迁移会重算 `schema_fingerprint`（老记录里没这个字段）。万一分桶算错，
原始记录还在 `_migrated/` 里可以重来 —— 教训是**攒出来的、不可重建**的资产，
删掉就没了。确认没问题后手工删 `_migrated/` 即可。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .lesson_meta import dedupe_key, lesson_file_for


def migrate(lessons_dir: Path, *, dry_run: bool) -> int:
    flat = sorted(p for p in lessons_dir.glob("*.json") if p.is_file())
    if not flat:
        print(f"没有平铺的 .json 需要迁移（{lessons_dir}）")
        return 0

    archive = lessons_dir / "_migrated"
    moved = 0
    for src in flat:
        try:
            rec = json.loads(src.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            print(f"  跳过（读不出来）{src.name}: {e}")
            continue
        if not isinstance(rec, dict):
            print(f"  跳过（不是 dict）{src.name}")
            continue

        # 老记录没有 schema_fingerprint，而且**补不出来**：
        # `table_shape` 只存了列名（{"rows","cols","columns"}），没存 dtype。
        # ⇒ 刻意不猜 dtype：猜错会让同一份表的新旧教训分到两个桶，
        #   那比"老记录落在 _noschema 兜底桶"更难查（后者一眼能看出来）。
        #   现存只有 2 条老记录，让它们落兜底桶、count 从 1 重数，代价可接受。
        rec.setdefault("schema_fingerprint", "")

        dst = lesson_file_for(lessons_dir, rec)
        rec.setdefault("dedupe_key", dedupe_key(rec))
        rec.setdefault("count", 1)
        rec.setdefault("first_seen", rec.get("created_at") or rec.get("at") or "")
        rec.setdefault("last_seen", rec["first_seen"])
        rec.pop("_source", None)

        print(f"  {src.name}  →  {dst.relative_to(lessons_dir)}"
              f"  key={rec['dedupe_key'][:40]}")
        if dry_run:
            continue

        # 判重：同 key 已在目标文件里 → 只累加 count，不追加
        dst.parent.mkdir(parents=True, exist_ok=True)
        lines: list[dict] = []
        if dst.exists():
            with open(dst, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            lines.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
        hit = next((r for r in lines if r.get("dedupe_key") == rec["dedupe_key"]), None)
        if hit is not None:
            hit["count"] = int(hit.get("count", 1) or 1) + int(rec.get("count", 1) or 1)
            hit["last_seen"] = max(str(hit.get("last_seen") or ""),
                                   str(rec.get("last_seen") or ""))
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                for r in lines:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            tmp.replace(dst)
            print(f"      ↳ 判重命中，count={hit['count']}")
        else:
            with open(dst, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        archive.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(archive / src.name))
        moved += 1

    print(f"\n{'（dry-run，未改动）' if dry_run else f'已迁移 {moved} 条'}"
          f"{'' if dry_run else f'，原文件在 {archive}'}")
    return moved


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不动文件")
    ap.add_argument("--dir", default="", help="lessons 目录（默认取 memory_agent.LESSONS_DIR）")
    args = ap.parse_args()

    if args.dir:
        d = Path(args.dir)
    else:
        from ..agents.memory_agent import LESSONS_DIR
        d = LESSONS_DIR
    if not d.exists():
        print(f"目录不存在：{d}（冷启动时正常，无需迁移）")
        return 0
    print(f"lessons 目录：{d.resolve()}")
    migrate(d, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
