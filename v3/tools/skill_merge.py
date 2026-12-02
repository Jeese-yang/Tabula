"""把够格的 Skill 变体合并回基座（第 5 步 5b）。**写共享基座，判错代价最大的一步。**

前置：合并资格由 `skill_trials.merge_eligibility` 判定（纯算术，见那里）。
本模块只负责"够格之后怎么安全地写"，不重新判要不要合并。

三道闸，任何一道不过就不写：
  ① 资格（skill_trials）：≥N 个不同 fingerprint 上读数不变差且有改善
  ② 结构不漂移：变体的章节集合必须**覆盖**基座的 —— 真机 viz_trend_v2 把
     `## 重要说明` 写成了 `## 输出要求`（文档第七节记的漂移），
     整文件替换会让基座**逐代丢章节**，而这类漂移没有任何机制会报警。
  ③ dry_run：合并后的内容必须能真实渲染（复用 5b① 的 skill_dry_run）
     —— 注意 `_validate_skill_md` 已含 dry_run，这里再跑一次是因为
     合并写的是**基座文件**，比生成一个新变体严重得多，值得重复一次。

写之前存快照，可回滚。照 ANN 先例：`shutil.copy2(src, src + ".best")`
（`optimize_dispatch.py:95` / `_deliver_selftest.py:89`）—— 同一套约定，
不另发明命名，出问题时两个子系统的回滚手法一致。

★ 全程零 LLM。文档第四节的铁律："不要新增 LLM 评审节点判合并" ——
  review_expert 现在的病就是"LLM 打分驱动 LLM 重写、全程无可比较的数"，
  而合并是写共享基座，判错代价远大于污染一次会话。
"""
import re
import shutil
from datetime import datetime
from pathlib import Path

from loguru import logger

from .._paths import get_skills_dir, lang_base
from ..infra.skill_contracts import sections, section_id, localize_headings

SKILLS_DIR = get_skills_dir()
SNAPSHOT_SUFFIX = ".pre_merge"     # 与 ANN 的 .best 并列的语义：合并前的冻结副本



def _sections_of(content: str) -> list[str]:
    """取二级章节标题，去掉括号后缀（`## 参考案例（桑基图）` → `## 参考案例`）。

    ★ 剥括号的理由与 `_validate_skill_md` 的前缀匹配一致：
      基座里 `## 参考案例` 有 6 种带括号的变体，按全名比会误报漂移。
      判据只写一次、两边同源，不各自实现。
    """
    out = []
    for raw in (s.title for s in sections(content or "") if s.level == 2):
        name = re.sub(r"[（(][^）)]*[）)]\s*$", "", raw).strip()
        if name and name not in out:
            out.append(name)
    return out


def check_structure(base_content: str, variant_content: str) -> tuple[bool, list[str]]:
    """变体是否保住了基座的全部章节。

    Returns: (ok, missing) —— missing 是变体**丢掉**的基座章节。
    ★ 只要求"覆盖"不要求"相同"：变体多写章节是可以的（它可能确实需要
      新增一节讲长尾处理），丢章节不行。真机 viz_trend_v2 丢了 `## 重要说明`
      同时多出 `## 输出要求`，正是这条要拦的形态。
    """
    base_secs = _sections_of(base_content)
    var_secs = {section_id(s) for s in _sections_of(variant_content)}
    missing = [s for s in base_secs if section_id(s) not in var_secs]
    return (not missing), missing


def _base_path(base_skill: str) -> Path:
    """基座文件路径：基座目录/{name}.md，其次 基座目录/ml/**/{name}.md（训练类基座，10-21）。
    基座目录 = 当前语言子目录（zh 时就是 SKILLS_DIR 本身）。

    ★ 必须以本模块的 SKILLS_DIR 为根，不能借 skill_loader 的路径：verify 把 SKILLS_DIR
      换成临时目录来"绝不碰生产基座"，借别人的根就会把合并写进真的 v3/skills/
      （10-21 实际发生过一次：viz_category.md 被写进两段测试章节 + 两条 merged-from）。
    """
    root = lang_base(SKILLS_DIR)
    flat = root / f"{base_skill}.md"
    if flat.exists():
        return flat
    hits = sorted((root / "ml").rglob(f"{base_skill}.md")) if (root / "ml").is_dir() else []
    return hits[0] if hits else flat


def snapshot_path(base_skill: str) -> Path:
    # 快照和基座放同一目录
    return _base_path(base_skill).with_name(f"{base_skill}.md{SNAPSHOT_SUFFIX}")


def merge_variant(variant: str, *, min_fingerprints: int | None = None,
                  dry: bool = False) -> dict:
    """把变体合并回基座。**默认真写**；`dry=True` 只做全部检查不落盘。

    Returns:
        {"merged": bool, "reason": str, "base": str, "variant": str,
         "snapshot": str|"", "checks": {...}}

    ★ 顺序有意义：先资格 → 再结构 → 再 dry_run → 最后才写。
      每一步失败都**不留下任何痕迹**（快照也不建）—— 半成品状态比不合并更糟。
    """
    from .skill_trials import merge_eligibility
    from .skill_dry_run import dry_run_skill_code

    out = {"merged": False, "reason": "", "base": "", "variant": variant,
           "snapshot": "", "checks": {}}

    # ---- 闸① 合并资格（纯算术，不重判）----
    verdict = merge_eligibility(variant, min_fingerprints=min_fingerprints)
    out["base"] = verdict["base"]
    out["checks"]["eligibility"] = verdict
    if not verdict["eligible"]:
        out["reason"] = f"不够格合并：{verdict['reason']}"
        return out

    base_skill = verdict["base"]
    base_path = _base_path(base_skill)
    if not base_path.exists():
        out["reason"] = f"基座文件不存在: {base_path.name}"
        return out

    var_path = _find_variant_file(variant)
    if var_path is None:
        out["reason"] = f"找不到变体文件 {variant}.md（registry 与 generated/ 都没有）"
        return out

    base_content = base_path.read_text(encoding="utf-8")
    var_content = var_path.read_text(encoding="utf-8")

    # ---- 闸② 结构不漂移 ----
    struct_ok, missing = check_structure(base_content, var_content)
    out["checks"]["structure"] = {"ok": struct_ok, "missing": missing}
    if not struct_ok:
        out["reason"] = (f"结构漂移：变体丢了基座章节 {missing} —— "
                         f"整文件替换会让基座逐代丢章节，拒绝合并")
        return out

    # ---- 闸③ 合并后内容能真实渲染 ----
    code = "\n".join(re.findall(r"```python\n(.*?)```", var_content, re.DOTALL))
    run_ok, run_err = dry_run_skill_code(code, base_skill) if code else (False, "无代码块")
    out["checks"]["dry_run"] = {"ok": run_ok, "error": run_err[:300]}
    if not run_ok:
        out["reason"] = f"合并后无法真实渲染，拒绝写基座: {run_err[:200]}"
        return out

    if dry:
        out["reason"] = ("三道闸全过（资格/结构/dry_run），dry=True 未落盘")
        return out

    # ---- 落盘：先快照再覆写 ----
    snap = snapshot_path(base_skill)
    try:
        shutil.copy2(base_path, snap)          # 照 ANN .best 先例
        out["snapshot"] = str(snap)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        merged = _with_merge_note(localize_headings(var_content), variant, stamp)
        base_path.write_text(merged, encoding="utf-8")
        out["merged"] = True
        out["reason"] = (f"已合并 {variant} → {base_skill}"
                         f"（{len(verdict['qualified'])} 份数据佐证），"
                         f"快照 {snap.name}")
        logger.info(f"skill_merge: {out['reason']}")
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"写基座失败: {e}"
        logger.warning(f"skill_merge: {out['reason']}")
    return out


def _with_merge_note(content: str, variant: str, stamp: str) -> str:
    """在文件末尾追加一行来源标记 —— 事后要能看出基座被谁改过。

    ★ 不放在文件头：`_validate_skill_md` 的第 1 项按章节匹配，
      头部插内容有可能影响首个章节的定位。放末尾最安全。
    """
    note = (f"\n<!-- merged-from: {variant} at {stamp} "
            f"(skill_merge，三道闸：资格/结构/dry_run) -->\n")
    return content.rstrip("\n") + "\n" + note


def _find_variant_file(variant: str) -> Path | None:
    """按 registry 的 path 找，找不到再扫 generated/。"""
    import json
    reg = SKILLS_DIR / "_registry.json"
    if reg.exists():
        try:
            entry = (json.loads(reg.read_text(encoding="utf-8"))
                     .get("skills", {}).get(variant) or {})
            p = entry.get("path")
            if p and (SKILLS_DIR / p).exists():
                return SKILLS_DIR / p
        except (json.JSONDecodeError, IOError):
            pass
    hits = sorted((SKILLS_DIR / "generated").rglob(f"{variant}.md"))
    return hits[-1] if hits else None


def rollback(base_skill: str) -> dict:
    """从快照回滚基座。合并出问题时的逃生口。"""
    snap = snapshot_path(base_skill)
    base_path = _base_path(base_skill)
    if not snap.exists():
        return {"ok": False, "reason": f"没有快照 {snap.name}"}
    try:
        shutil.copy2(snap, base_path)
        logger.info(f"skill_merge: 已从 {snap.name} 回滚 {base_skill}")
        return {"ok": True, "reason": f"已回滚 {base_skill}（来源 {snap.name}）"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"回滚失败: {e}"}
