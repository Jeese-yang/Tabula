"""判定一条排除规则是**形态性**还是**业务语义性**（第 5 步 5b③）。

为什么必须判：文档第四节的原话 ——
  · 形态性（"身份证号不能做 X 轴"）与业务无关 → 可跨任务复用 → **可进基座**
  · 业务语义性（"客户编号在这个场景无意义"）**只对这份数据/意图成立** ——
    进基座后，下一个用户分析客户分布时该列被**永久排除**
  · 区分办法：跨多个不同 fingerprint 都出现 = 形态性；
    同一 fingerprint 内反复 = 场景性

★ 这一层的价值在于**拦住第二类**。第一类进基座只是让判据更完整；
  第二类进基座是把一个用户的业务语境固化成全体用户的规则，
  而且**没有任何人会收到通知** —— 下一个用户只会发现某列莫名不出图。
  所以判不准时一律按"场景性"处理（只写教训、不动基座）：
  漏掉一条形态性规则的代价是判据不够全，把场景性规则写进基座的代价是污染共享资产。

★ 判据是算术：数不同 fingerprint 的个数，不问 LLM。
  同 skill_trials 的理由（合并判错代价远大于污染一次会话）。
"""
from pathlib import Path

from loguru import logger

from ..config import retry_config

# 形态性判定所需的最少不同 fingerprint 数。
# 复用 MERGE_MIN_FINGERPRINTS：两者问的是同一件事 ——
# "这个结论在几份互不相同的数据上都成立"。
# 另设一个阈值只会让两处判据各自漂移。


def _lessons_dir() -> Path:
    # 与写入侧（analysis_gen_code_subagent._record_unrealizable_lesson）共用同一常量，
    # 见 memory_agent.LESSONS_DIR 的注释。
    from ..agents.memory_agent import LESSONS_DIR
    return LESSONS_DIR


def collect_rule_evidence(rule_key: str) -> dict:
    """收集某条规则在哪些 fingerprint 上出现过。

    Args:
        rule_key: 规则标识。当前用 "<skill>/<column>" 或裸列名 —— 教训记录里
                  有 skill / x_column / y_column / file_fingerprint 四个字段，
                  足够定位到"某个 skill 上某列不该这么用"。

    Returns:
        {"fingerprints": [...], "occurrences": n, "sources": [文件名...]}

    ★ 只读 `memory/lessons/`（unrealizable 即时沉淀的细粒度教训），
      不读 `memory/entries/` 的 lessons_learned —— 后者是 LLM 写的**散文摘要**，
      按关键词匹配散文等于拿模型的措辞当判据，那正是本项目反复栽的坑
      （第七节⑪：用单个关键词匹配把已写该事的 viz_correlation 判成缺失）。

    ★★ 2026-09-14（9.13 计划第二步）：实现已搬进
      `tools/lesson_retrieval.collect_rule_evidence`，本函数只是**转发**。

      为什么要搬：本函数曾是**唯一绕过读侧统一入口**的地方 —— 自己 `d.glob("*.json")`
      遍历、自己吃扁平字段。教训落盘改成 `lessons/<intent>/<fp>.jsonl` 之后，
      那个 glob 一个都匹配不到：

        证据恒为空 → classify_scope 恒 unknown → can_enter_base=False
                   → 形态性规则永远进不了基座，且**全程不报错**

      这个 bug 9.1 文档 B1 已经修过一次（当时症状："lessons/ 是空目录，
      classify_scope 恒返回 unknown"）。9-13 先把 glob 换成了统一遍历入口，
      但"怎么算相关"仍是**第二份判据**；现在整条判据收进检索层，
      让它不再有第三次复发的路。

    ★ 为什么本函数不与 `retrieve_lessons` 合并：两者查询维度不同 ——
      那边问"这个 skill 有哪些历史教训"（按 skill + 表相似度），
      这边问"这条列级规则在几份**互不相同的数据**上都成立"（按列名 + 指纹去重）。
      合成一个会让两种语义互相将就，而将就的那一方会**静默地**变松或变严。

    ★ 数的是 `file_fingerprint`（含行列数的老指纹），**不是 schema_fingerprint**：
      同一份表多了几行算另一份读数在这里是**对的**。
      换成 schema 指纹会把"同表多几行"也算成一份新证据 = 给形态性判定放水，
      而放水的代价是把某个用户的业务语境固化成全体用户的规则（见模块 docstring）。

    ⚠ 目录仍由本模块的 `_lessons_dir()` 提供并显式传下去：verify 打的桩在这个函数上，
      不传就会变成"打了桩但检索层读的还是生产目录"（假绿）。
    """
    from .lesson_retrieval import collect_rule_evidence as _impl

    return _impl(rule_key, lesson_dir=_lessons_dir())


def fingerprint_threshold(fingerprints, *, min_fingerprints: int | None = None) -> dict:
    """"在几份互不相同的数据上成立"的**唯一判据**（skill_scope 与教训 wiki 的 scope 晋升共用）。

    ★ 2026-11-01 抽出（教训 wiki T05）：模式库晋升 global 要用同一口径，
      不另写第三份门槛。传进来的应是 `file_fingerprint`（含行列数的老指纹），
      理由见 collect_rule_evidence 的注释。空串不计数。

    Returns:
        {"distinct": n, "threshold": N, "passes": n >= N}
    """
    n = (min_fingerprints if min_fingerprints is not None
         else retry_config.merge_min_fingerprints)
    distinct = len({str(f) for f in (fingerprints or []) if f})
    return {"distinct": distinct, "threshold": n, "passes": distinct >= n}


def classify_scope(rule_key: str, *, min_fingerprints: int | None = None) -> dict:
    """判定 scope。

    Returns:
        {"scope": "morphological"|"contextual"|"unknown",
         "can_enter_base": bool, "reason": str,
         "distinct_fingerprints": n, "occurrences": n}

    · morphological（形态性）：≥N 个不同 fingerprint 上都出现 → 可进基座
    · contextual（场景性）：只在 1 个 fingerprint 上出现（哪怕反复多次）
      → **不可进基座**，只写教训
    · unknown：没有任何证据 → 按场景性处理（不可进基座）

    ★ "同一 fingerprint 内反复 10 次"仍然是场景性：
      重复次数说明这份数据里这条规则很稳，**不说明它跨数据成立**。
      把次数当证据会让"用户反复分析同一份表"变成"污染基座的加速器"。
    """
    ev = collect_rule_evidence(rule_key)
    th = fingerprint_threshold(ev["fingerprints"], min_fingerprints=min_fingerprints)
    n, distinct = th["threshold"], th["distinct"]
    out = {"scope": "unknown", "can_enter_base": False, "reason": "",
           "distinct_fingerprints": distinct, "occurrences": ev["occurrences"],
           "rule_key": rule_key, "min_fingerprints": n}

    if ev["occurrences"] == 0:
        out["reason"] = "没有任何教训记录佐证，按场景性处理（不进基座）"
        return out

    if th["passes"]:
        out["scope"] = "morphological"
        out["can_enter_base"] = True
        out["reason"] = (f"在 {distinct} 份互不相同的数据上都出现（门槛 {n}）"
                         f"，判为形态性，可进基座")
    else:
        out["scope"] = "contextual"
        out["reason"] = (f"只在 {distinct} 份数据上出现（共 {ev['occurrences']} 次），"
                         f"判为场景性 —— 同一份数据里反复出现不代表跨数据成立，"
                         f"只写教训、不动基座")
    logger.debug(f"skill_scope: {rule_key} → {out['scope']} ({out['reason']})")
    return out
