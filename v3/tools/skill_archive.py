"""把停用的 Skill 变体条目归档出主注册表（9.1 文档 B3）。

问题：`active=false` 的条目永远留在 `_registry.json` 里（为保血缘），但没有任何
清理/归档策略。真机现状 11 条里 10 条是 `ann_*` 变体（classification 一路到 v9、
regression 到 v3），全部 active=false。多几条只是浪费一点解析，
**真正的代价是血缘链越来越难读** —— "ann_classification 到 v9，谁比谁好？"
（账本里根本没有 ann_* 的记录，见 B4）。

★ 归档不是删除。`upgraded_from` 是排查"这条规则哪来的"**唯一线索**，
  删掉就再也回答不了"基座里这句话是哪一代加进来的"。所以：
  · 条目移到 `_registry_archive.json`，**原样保留全部字段** + 一条 archived_at
  · `.md` 文件**一个都不动**（`load_skill_from_md` 有 generated/ 递归兜底，
    万一还有人按名字加载，照样读得到）
  · 可 `--restore` 移回

★ 什么**不归档**（判据比"归档什么"更重要）：
  · active=true 的条目 —— 还在用
  · **已合并回基座的变体** —— 它的血缘正在解释基座当前的内容，
    是最该留在眼前的那几条（`<base>.md` 里有 `merged-from: <变体>` 标记）
  · 账本里还有试用记录、且够格合并的 —— 那是待办不是垃圾
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from loguru import logger

from .._paths import get_skills_dir, lang_base

SKILLS_DIR = get_skills_dir()
REGISTRY_FILE = SKILLS_DIR / "_registry.json"
ARCHIVE_FILE = SKILLS_DIR / "_registry_archive.json"


def _load(path) -> dict:
    if not path.exists():
        return {"version": 1, "skills": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "skills" not in data:
            return {"version": 1, "skills": {}}
        return data
    except (json.JSONDecodeError, IOError):
        # 坏文件不能让归档把好条目冲掉：按空处理会**丢掉整个注册表** ——
        # 所以这里抛，让调用方停下来看，而不是"容错"成灾难。
        raise RuntimeError(f"{path.name} 读取失败，拒绝在坏文件上做归档")


def _save(path, data: dict) -> None:
    os.makedirs(path.parent, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)     # 原子替换：写一半的注册表比不归档糟得多


def _merged_variants() -> set[str]:
    """从基座文件的 `merged-from:` 标记里反查"已合并过的变体名"。

    ★ 读的是**基座文件本身**而不是账本或 registry 字段：合并动作留下的唯一
      权威痕迹就在那儿（`skill_merge._with_merge_note` 写的）。
      问账本"谁够格"和问基座"谁真的进来了"是两个不同的问题。
    """
    import re
    out: set[str] = set()
    for md in lang_base(SKILLS_DIR).glob("*.md"):
        try:
            text = md.read_text(encoding="utf-8")
        except (IOError, UnicodeDecodeError):
            continue
        out.update(re.findall(r"merged-from:\s*(\S+)", text))
    return out


def stale_entries() -> list[dict]:
    """列出可归档的条目（只读，不写任何东西）。

    Returns: [{"name","reason","entry"}...]，按名字排序。
    """
    reg = _load(REGISTRY_FILE)
    merged = _merged_variants()
    try:
        from .skill_trials import eligible_variants
        pending = {v["variant"] for v in eligible_variants()}
    except Exception as e:  # noqa: BLE001
        # 账本读不出来就**保守处理**：宁可少归档，不能把待合并的条目扫走
        logger.warning(f"skill_archive: 账本读取失败，本轮不归档任何变体: {e}")
        return []

    out = []
    for name, entry in sorted((reg.get("skills") or {}).items()):
        entry = entry or {}
        if entry.get("active", True):
            continue                      # 还在用
        if name in merged:
            continue                      # 血缘正在解释基座内容，留在眼前
        if name in pending:
            continue                      # 够格待合并 = 待办不是垃圾
        why = entry.get("deactivated_reason") or "active=false"
        out.append({"name": name, "reason": str(why)[:120], "entry": entry})
    return out


def archive(names: list[str] | None = None, *, dry: bool = False) -> dict:
    """把停用条目移入归档文件。

    Args:
        names: 指定条目名；None = 全部可归档的（由 stale_entries 判定）
        dry:   只报告不落盘

    Returns: {"archived": [...], "skipped": [...], "dry": bool}
    """
    cands = {c["name"]: c for c in stale_entries()}
    if names:
        targets, skipped = [], []
        for n in names:
            (targets if n in cands else skipped).append(n)
    else:
        targets, skipped = sorted(cands), []

    out = {"archived": targets, "skipped": skipped, "dry": dry}
    if dry or not targets:
        return out

    reg = _load(REGISTRY_FILE)
    arc = _load(ARCHIVE_FILE)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for n in targets:
        entry = dict((reg.get("skills") or {}).pop(n, {}) or {})
        entry["archived_at"] = stamp      # 原样保留其余字段，只加这一条
        arc.setdefault("skills", {})[n] = entry
    _save(ARCHIVE_FILE, arc)
    _save(REGISTRY_FILE, reg)             # ★ 先写归档再写主表：中途崩了是"两处都有"
    logger.info(f"skill_archive: 已归档 {len(targets)} 条 → {ARCHIVE_FILE.name}: {targets}")
    return out                            #    （可重复归档，幂等），不是"两处都没有"


def restore(names: list[str]) -> dict:
    """把归档条目移回主注册表（判断失误时的逃生口）。"""
    arc = _load(ARCHIVE_FILE)
    reg = _load(REGISTRY_FILE)
    restored, missing = [], []
    for n in names:
        entry = (arc.get("skills") or {}).pop(n, None)
        if entry is None:
            missing.append(n)
            continue
        entry = dict(entry)
        entry.pop("archived_at", None)
        reg.setdefault("skills", {})[n] = entry
        restored.append(n)
    if restored:
        _save(REGISTRY_FILE, reg)
        _save(ARCHIVE_FILE, arc)
        logger.info(f"skill_archive: 已恢复 {restored}")
    return {"restored": restored, "missing": missing}


_USAGE = """巡检/归档停用的 Skill 变体条目（9.1 文档 B3）

    python -m v3.tools.skill_archive                 # 只看：谁可归档、为什么
    python -m v3.tools.skill_archive --dry           # 同上（显式）
    python -m v3.tools.skill_archive --apply         # 归档全部可归档条目
    python -m v3.tools.skill_archive --apply <名字>… # 只归档指定条目
    python -m v3.tools.skill_archive --restore <名字>…  # 移回主注册表

★ 默认只读。归档不删 .md、不删血缘字段，可 --restore 还原。
★ 不归档：active=true / 已合并回基座（血缘正在解释基座内容）/ 够格待合并。
"""


def main() -> int:
    import sys
    args = sys.argv[1:]

    if args and args[0] == "--restore":
        if len(args) < 2:
            print("用法: --restore <名字>...")
            return 2
        r = restore(args[1:])
        print(f"已恢复: {r['restored'] or '无'}")
        if r["missing"]:
            print(f"⛔ 归档里没有: {r['missing']}")
        return 0 if r["restored"] else 1

    if args and args[0] not in ("--dry", "--apply"):
        print(_USAGE)
        return 2

    apply_ = bool(args) and args[0] == "--apply"
    names = args[1:] if apply_ else []

    cands = stale_entries()
    if not cands:
        print("没有可归档的条目。")
        print("（active=true 的仍在用；已合并回基座的与够格待合并的都刻意保留）")
        return 0

    print(f"可归档 {len(cands)} 条：")
    for c in cands:
        e = c["entry"]
        print(f"  {c['name']:28s} ← {e.get('upgraded_from', '?')}"
              f"  停用于 {e.get('deactivated_at', '?')}")
        print(f"       {c['reason']}")

    if not apply_:
        print("\n只读模式。加 --apply 执行（.md 不动、血缘字段原样保留、可 --restore）。")
        return 0

    r = archive(names or None)
    print(f"\n✅ 已归档 {len(r['archived'])} 条 → {ARCHIVE_FILE.name}")
    if r["skipped"]:
        print(f"⛔ 跳过（不在可归档清单里）: {r['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
