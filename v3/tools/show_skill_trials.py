"""巡检 Skill 试用账本与合并资格。**只读，不改任何东西。**

    python -m v3.tools.show_skill_trials              # 全部
    python -m v3.tools.show_skill_trials viz_trend_v2 # 单个变体的判定详情

为什么要有这个：第 5 步的合并门槛全是算术，但"为什么这个变体还不够格"
需要能一眼看到（合格 fingerprint 数 / 哪份数据上变差 / 哪份缺基线）。
没有它就只能去翻 _trials.json 手算，那等于把确定性判据又变回感觉。
"""
import sys

from ..config import retry_config
from .skill_trials import (_load_trials, _root_of, eligible_variants,
                           merge_eligibility)


def _print_one(name: str) -> None:
    v = merge_eligibility(name)
    mark = "✅ 够格合并" if v["eligible"] else "⛔ 不够格"
    print(f"\n{mark}  {name}  (基座: {v['base']}，门槛 N={v['min_fingerprints']})")
    print(f"  理由: {v['reason']}")
    if v["qualified"]:
        print(f"  合格 fingerprint ({len(v['qualified'])}): "
              f"{', '.join(fp[:12] for fp in v['qualified'])}")
    if v["regressed"]:
        print(f"  ⚠ 变差 fingerprint: {', '.join(fp[:12] for fp in v['regressed'])}")
    if v["no_baseline"]:
        print(f"  缺基座基线（无从比较，不计入也不否决）: "
              f"{', '.join(fp[:12] for fp in v['no_baseline'])}")
    for fp, details in v["details"].items():
        if details:
            print(f"  读数变化 @{fp[:12]}: {', '.join(details)}")


def main() -> int:
    trials = _load_trials()["trials"]
    if len(sys.argv) > 1:
        _print_one(sys.argv[1])
        return 0

    if not trials:
        print("账本为空（还没有任何 skill 跑完并记账）。")
        print("产生记录的路径：跑一次分析，review_expert 会为每个用到的 viz skill 记一条。")
        return 0

    print(f"账本：{len(trials)} 个 skill，门槛 N={retry_config.merge_min_fingerprints}")
    for name in sorted(trials):
        recs = trials[name]
        fps = {r.get("fingerprint", "") for r in recs}
        ok = sum(1 for r in recs if r.get("passed"))
        tag = "基座" if _root_of(name) == name else "变体"
        print(f"  [{tag}] {name}: {len(recs)} 条试用 / {len(fps)} 份不同数据 / "
              f"{ok} 次通过终审")

    variants = [n for n in trials if _root_of(n) != n]
    if not variants:
        print("\n（暂无变体 —— 合并资格无从判断。变体由 skill_gen 的 upgrade 模式产生）")
        return 0

    for name in sorted(variants):
        _print_one(name)

    elig = eligible_variants()
    print(f"\n合计够格合并: {len(elig)} 个"
          f"{'：' + ', '.join(e['variant'] for e in elig) if elig else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
