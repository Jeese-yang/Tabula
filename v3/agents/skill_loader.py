"""Skill 系统 — 动态发现 + 加载 Skill .md 文件。

加载优先级：
1. 内置 Skill：skills/{name}.md（8 个静态模板）
2. 已注册的生成 Skill：skills/_registry.json 里记录的路径
3. 递归扫描 skills/generated/**/{name}.md（兜底发现未注册但存在的文件）

向后兼容：AVAILABLE_SKILLS 保留为模块加载时快照（8 个内置），
但 get_skill_content() 不再白名单硬拒绝——只要文件存在就能加载。
"""
import json
import os
from pathlib import Path
from loguru import logger


# 目录布局（冻结态锚定到 exe 同级 skills/，见 v3/_paths.py）
from .._paths import get_base_dir, get_skills_dir

SKILL_DIR = get_skills_dir()          # 根：注册表 / 账本 / 清单 / generated / previews
BASE_DIR = get_base_dir()             # 基座：当前语言的 .md 与 ml/ general/ mcp/
GENERATED_DIR = SKILL_DIR / "generated"
REGISTRY_FILE = SKILL_DIR / "_registry.json"

# 非 viz 内置（不热插拔）。viz 段读 skills/_viz_bases.yaml。
_NON_VIZ_BUILTIN = [
    "data_loading",
    "data_cleaning",
    "statistical_analysis",
    "dashboard_layout",
]


def get_builtin_skills() -> list[str]:
    """内置 Skill = 非 viz 硬编码 ∪ 清单里的 viz 基座（保序、去重）。"""
    from .viz_bases import viz_base_names
    skills = list(_NON_VIZ_BUILTIN)
    for name in viz_base_names():
        if name not in skills:
            skills.append(name)
    return skills


# 向后兼容快照。新代码请用 get_builtin_skills()——清单改了这份不会跟着变。
BUILTIN_SKILLS = get_builtin_skills()
AVAILABLE_SKILLS = list(BUILTIN_SKILLS)


def _load_registry() -> dict:
    """读取 _registry.json，容错返回空结构。"""
    if not REGISTRY_FILE.exists():
        return {"version": 1, "skills": {}}
    try:
        with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {"version": 1, "skills": {}}


def get_available_skills() -> list[str]:
    """动态发现所有可用 Skill（内置 + 已注册且 active 的生成 Skill）。

    返回去重保序列表。供 UI 设计子智能体的 prompt 使用（告知可选 Skill 枚举）。

    ★ `active` 字段现在真的生效了（2026-08-28）：
      在此之前 `skill_gen_agent` 写入 `"active": True`，但**全项目没有一处读它**
      —— 于是"置 active=false 停用一个变体"是无效操作，唯一的下架手段是删条目
      （2026-08-24 清理 viz_trend_v2 时确认过这个现象，当时把它当成了既定行为）。
      写了却没人读的字段比没有这个字段更糟：它让人以为有一个能用的开关。
      这里补上读取，下架变体不必再删条目（删条目会连血缘 upgraded_from 一起丢掉，
      而第 5 步要靠血缘统计"同一变更在几个 fingerprint 上通过过"）。

      缺省为 True：历史条目都没显式写过 false，缺省 False 会把它们全部下架。
    """
    skills = get_builtin_skills()
    registry = _load_registry()
    for name, entry in registry.get("skills", {}).items():
        if not (entry or {}).get("active", True):
            continue
        if name not in skills:
            skills.append(name)
    return skills


# 训练类 skill 按模型分目录放（10-21，见 docs_开发日志/10.21多模型训练设计.md 第一节）：
#   skills/ml/_shared/ml_preprocessing.md、skills/ml/ann/ann_classification.md …
# skill 名仍全局唯一、扁平，目录只管存放 —— 所以按名字找文件，调用方不用知道目录。
ML_DIR = BASE_DIR / "ml"


def builtin_skill_path(skill_name: str) -> Path | None:
    """内置 skill 的文件路径：基座目录/{name}.md，其次 基座目录/ml/**/{name}.md。找不到返回 None。

    ★ 写基座的代码（skill_merge 等）也要用它找路径，不能自己拼 SKILL_DIR/{name}.md
      —— 文件搬进 ml/ 后自己拼的路径会"基座不存在"。
    """
    flat = BASE_DIR / f"{skill_name}.md"
    if flat.exists():
        return flat
    if ML_DIR.is_dir():
        hits = sorted(ML_DIR.rglob(f"{skill_name}.md"))
        if len(hits) > 1:
            logger.warning(f"skill_loader: {skill_name}.md 在 ml/ 下有 {len(hits)} 份，用 {hits[0]}")
        if hits:
            return hits[0]
    return None


def load_skill_from_md(skill_name: str) -> str:
    """从 .md 文件加载 Skill 内容。

    查找顺序：
    1. 内置：基座目录/{skill_name}.md，其次 基座目录/ml/**/{skill_name}.md
    2. _registry.json 中记录的路径
    3. skills/generated/**/{skill_name}.md（递归扫描兜底）
    """
    # 1. 内置
    builtin_file = builtin_skill_path(skill_name)
    if builtin_file is not None:
        return _read(builtin_file, skill_name)
    builtin_file = BASE_DIR / f"{skill_name}.md"

    # 2. 注册表
    registry = _load_registry()
    reg_entry = registry.get("skills", {}).get(skill_name)
    if reg_entry:
        reg_path = SKILL_DIR / reg_entry.get("path", "")
        if reg_path.exists():
            return _read(reg_path, skill_name)

    # 3. 递归扫描 generated/
    if GENERATED_DIR.exists():
        for md_file in GENERATED_DIR.rglob(f"{skill_name}.md"):
            return _read(md_file, skill_name)

    raise FileNotFoundError(
        f"Skill '{skill_name}' 未找到。已搜索: "
        f"内置({builtin_file}), 注册表, generated/**/{skill_name}.md"
    )


def _read(path: Path, skill_name: str) -> str:
    """读取 .md 文件内容。"""
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    logger.debug(f"加载 Skill: {skill_name} ({len(content)} 字符) from {path}")
    return content


def format_skill_with_schema(skill_content: str, data_schema: dict) -> str:
    """将 Skill 内容与真实数据结构结合"""
    columns = [col["name"] for col in data_schema.get("columns", [])]
    dtypes = {col["name"]: col["dtype"] for col in data_schema.get("columns", [])}

    enhanced_content = f"""
{skill_content}

---

## 真实数据结构

**列名**: {columns}

**数据类型**:
{chr(10).join(f"- {name}: {dtype}" for name, dtype in dtypes.items())}

**重要提醒**:
- 上面的参考案例中的列名（如 '员工编号'、'姓名' 等）仅供参考
- 你必须使用上面列出的真实列名
- 生成代码前，先检查列名是否存在
- 不要猜测或编造列名
"""
    return enhanced_content


def get_skill_content(skill_name: str, data_schema: dict = None) -> str:
    """获取 Skill 内容（可选注入数据结构）。

    不再做白名单硬拒绝 —— 只要 load_skill_from_md 能找到文件就能加载。
    这允许动态生成的 Skill 被 analysis_subgraph 直接使用。
    """
    skill_content = load_skill_from_md(skill_name)

    if data_schema:
        return format_skill_with_schema(skill_content, data_schema)

    return skill_content
