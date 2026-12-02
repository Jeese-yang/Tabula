"""巡检/执行 Skill 变体合并（第 5 步 5b 的人工入口）。

    python -m v3.tools.merge_skills                  # 只看：谁够格、为什么不够格
    python -m v3.tools.merge_skills --dry viz_trend_v2   # 跑三道闸但不落盘
    python -m v3.tools.merge_skills --apply viz_trend_v2 # 真写基座（有快照可回滚）
    python -m v3.tools.merge_skills --rollback viz_trend # 从快照还原基座

★ 默认只读。合并是**写共享基座**，判错代价远大于污染一次会话，
  所以不提供"自动合并**所有**够格变体"的开关 —— 那会让一次判据缺陷批量污染基座。
  真要批量，先 --dry 逐个看过再 --apply。

⚠ 2026-09-02：图内也有一个自动入口了（`tools/skill_evolve.py`，交付前跑一次，
  受 `.env` 的 `SKILL_AUTO_MERGE` 控制）。上面那句仍然成立 ——
  **它防的是"批量"不是"自动"**：skill_evolve 每轮最多合并 1 个，三道闸不变。
  本 CLI 保留为巡检与止血入口（`--rollback` / 关掉开关后的人工合并）。
"""
import sys

from ..config import retry_config
from .skill_merge import merge_variant, rollback, snapshot_path
from .skill_trials import _load_trials, _root_of, merge_eligibility


def _show_all() -> int:
    trials = _load_trials()["trials"]
    variants = [n for n in sorted(trials) if _root_of(n) != n]
    print(f"门槛 N={retry_config.merge_min_fingerprints}"
          f"（MERGE_MIN_FINGERPRINTS，改 .env）")
    if not variants:
        print("\n账本里没有变体 —— 合并资格无从判断。")
        print("变体由 skill_gen 的 upgrade 模式产生（评审判 target=skill 时），")
        print("也可用 `python -m v3.tools.verify_skill_upgrade <基座>` 现造一个。")
        return 0
    for name in variants:
        v = merge_eligibility(name)
        print(f"\n{'✅ 够格' if v['eligible'] else '⛔ 不够格'}  {name} → {v['base']}")
        print(f"   {v['reason']}")
        snap = snapshot_path(v["base"])
        if snap.exists():
            print(f"   ⚠ 基座已有合并快照 {snap.name}（上次合并留下，可 --rollback）")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if not args:
        return _show_all()

    if args[0] == "--rollback":
        if len(args) < 2:
            print("用法: --rollback <基座名>")
            return 2
        r = rollback(args[1])
        print(("✅ " if r["ok"] else "⛔ ") + r["reason"])
        return 0 if r["ok"] else 1

    dry = args[0] == "--dry"
    apply_ = args[0] == "--apply"
    if not (dry or apply_) or len(args) < 2:
        print(__doc__)
        return 2

    variant = args[1]
    r = merge_variant(variant, dry=dry)
    # ★ dry 模式下"三闸全过"与"某闸拦住"都不落盘，但**结论相反** ——
    #   第一版写成 `if (r["merged"] or dry)`，于是不够格也显示 ✅，
    #   正是"用一个标志顶替真实结论"的老毛病。dry 的通过标志是 reason 里的"全过"。
    _passed = r["merged"] or (dry and "全过" in r["reason"])
    print(("✅ " if _passed else "⛔ ") + r["reason"])
    for gate, detail in (r.get("checks") or {}).items():
        if gate == "eligibility":
            print(f"   资格: qualified={len(detail.get('qualified') or [])} "
                  f"regressed={detail.get('regressed')} "
                  f"no_baseline={len(detail.get('no_baseline') or [])}")
        elif gate == "structure":
            print(f"   结构: ok={detail.get('ok')} 丢章节={detail.get('missing')}")
        elif gate == "dry_run":
            print(f"   渲染: ok={detail.get('ok')} {detail.get('error', '')[:80]}")
    if r["merged"]:
        print(f"   快照: {r['snapshot']}（出问题用 --rollback {r['base']} 还原）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
