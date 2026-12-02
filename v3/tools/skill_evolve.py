"""第 5 步 5b 的**图内**自动合并入口（2026-09-02）。

5b 原本只有 `merge_skills.py` 这个人工 CLI 入口，于是"系统会随使用变好"
永远差最后一步、且用户完全感知不到（9.1 文档 B0）。本模块把那一步搬进图里。

★ 三道闸完全不变（资格/结构不漂移/dry_run 都在 skill_merge.merge_variant 里）。
  这里只做两件事：**挑一个**候选、把结果整理成能播报的形状。

── 为什么自动化需要额外的保险 ──────────────────────────────
`merge_skills.py` 的模块头写着"不提供自动合并所有够格变体 —— 那会让一次判据
缺陷批量污染基座"。那句话仍然成立，**但它防的是"批量"不是"自动"**：
人工 CLI 事实上还兼任了一道闸（有人在看）。自动化后那道闸没了，所以：

  ① **每轮最多合并 1 个**（本模块的核心约束）—— 一次判据缺陷最多污染一个基座
  ② 挑选必须**确定性**：同一份账两次调用必须挑出同一个，否则"这轮合并了谁"
     变成随机事件，出问题时无法复现
  ③ 快照与"失败不留痕迹"照旧（在 skill_merge 里，本模块不碰）
  ④ 调用点放在 memory 之后/交付前 —— 见 graph/analysis_subagent.skill_evolve_node
  ⑤ `.env` 的 `SKILL_AUTO_MERGE=false` 一键退回人工

★ 全程零 LLM，同 skill_merge / skill_trials 的理由（写共享基座，判错代价最大）。
"""
from __future__ import annotations

from loguru import logger

from ..config import retry_config
from .skill_merge import merge_variant
from .skill_trials import eligible_variants


def pick_candidate(min_fingerprints: int | None = None) -> dict | None:
    """从账本里挑**一个**最该合并的够格变体。挑不出返回 None。

    排序（全是算术，无随机、无时间依赖）：
      1) 佐证的 fingerprint 数**多**的优先 —— 证据更足
      2) 同分则按变体名字典序 —— 只为**可复现**，没有别的含义

    ★ 刻意不按"版本号最新"挑：v3 不必然比 v3 好，账本才是判据。
      也刻意不"把同一基座的多个变体合起来" —— 那是第二次合并，
      下一轮再挑（每轮 1 个的约束就是为了这个）。
    """
    cands = eligible_variants(min_fingerprints=min_fingerprints)
    if not cands:
        return None
    cands.sort(key=lambda v: (-len(v.get("qualified") or []), v.get("variant", "")))
    return cands[0]


def auto_merge_once(*, enabled: bool | None = None,
                    min_fingerprints: int | None = None) -> dict:
    """交付前跑一次自动合并。**至多合并一个变体。**

    Returns:
        {"attempted": bool,      # 是否真的走了合并（有候选且开关打开）
         "merged": bool,         # 是否落盘成功
         "base": str, "variant": str, "fingerprints": int,
         "candidates": int,      # 本轮够格的候选总数（>1 说明还有下轮的活）
         "reason": str,          # 面向日志的原因（含闸门细节）
         "snapshot": str}

    ★ 全程不抛异常：合并是**旁路**，无论成败都不能影响交付
      （同 record_trial 的约定）。
    """
    out = {"attempted": False, "merged": False, "base": "", "variant": "",
           "fingerprints": 0, "candidates": 0, "reason": "", "snapshot": ""}
    try:
        if enabled is None:
            enabled = retry_config.skill_auto_merge
        if not enabled:
            out["reason"] = "SKILL_AUTO_MERGE=false，自动合并已关闭（仍可用 merge_skills 人工合并）"
            logger.info(f"skill_evolve: {out['reason']}")
            return out

        cand = pick_candidate(min_fingerprints)
        if cand is None:
            out["reason"] = "账本里没有够格合并的变体（本轮不动基座）"
            logger.info(f"skill_evolve: {out['reason']}")
            return out

        # candidates 只用于"还有几个等着"的日志，不影响本轮只合一个的约束
        out["candidates"] = len(eligible_variants(min_fingerprints=min_fingerprints))
        variant = cand["variant"]
        out["attempted"] = True
        out["variant"] = variant
        out["base"] = cand.get("base", "")
        out["fingerprints"] = len(cand.get("qualified") or [])

        r = merge_variant(variant, min_fingerprints=min_fingerprints)
        out["merged"] = bool(r.get("merged"))
        out["reason"] = r.get("reason", "")
        out["snapshot"] = r.get("snapshot", "")
        out["base"] = r.get("base") or out["base"]

        if out["merged"]:
            logger.info(f"skill_evolve: 自动合并成功 {variant} → {out['base']}"
                        f"（{out['fingerprints']} 份数据佐证）"
                        + (f"，另有 {out['candidates'] - 1} 个候选留待下轮"
                           if out["candidates"] > 1 else ""))
        else:
            # 资格已经过了才走到这，所以这里失败一定是结构闸/dry_run/写盘 ——
            # 那是**变体的问题**，值得 WARNING（不是"没候选"那种正常情况）。
            logger.warning(f"skill_evolve: 候选 {variant} 未能合并: {out['reason']}")
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"自动合并入口异常（不影响交付）: {e}"
        logger.warning(f"skill_evolve: {out['reason']}")
    return out
