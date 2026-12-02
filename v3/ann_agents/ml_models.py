"""模型元数据 —— 读 skills/ml/<kind>/model.yaml（10-21，见 docs_开发日志/10.21多模型训练设计.md 第四节）。

一次任务只训练一种模型（state["model_kind"]，缺省 ann）。原来写死在节点里的
"task_type → 训练 skill""根 skill 是谁"等，统一从这里查。

skill 名全局唯一、扁平（ann_classification、rf_regression…），目录只管存放；
run-scoped 变体名 = 根名 + _vN（skill_rewrite / skill_fix 产出）。
"""
from __future__ import annotations

from v3.infra.i18n import t

import re
from functools import lru_cache

from loguru import logger

from .._paths import get_base_dir

DEFAULT_KIND = "ann"
_VARIANT_RE = re.compile(r"_v\d+$")


_MODEL_TEXT_KEYS = {'神经网络（ANN）': 'mining.model_meta.ann.label',
 '线性模型': 'mining.model_meta.linear.label',
 '逻辑回归': 'mining.model_meta.linear.binary_cls',
 '线性回归': 'mining.model_meta.linear.regression',
 '随机森林': 'mining.model_meta.random_forest.label',
 '线性模型只能学直线关系，特征工程是主要提升手段：\n①两个相关数值特征相乘做交互项；②右偏的金额/数量取 np.log1p；③有拐点的数值分箱后 one-hot；\n④日期列拆成年/月/星期/是否周末；⑤比值、差值类衍生特征。\n': 'mining.model_meta.linear.feature_hints',
 '树模型对单调变换不敏感：取对数、标准化基本没用。有用的是：\n①比值、差值（如 利润率 = 利润 / 销售额）；②日期拆成年/月/星期/是否周末；\n③高基数类别列做频次编码（每个取值出现的次数）而不是 one-hot；④去掉明显无关或重复的列。\n': 'mining.model_meta.random_forest.feature_hints'}


def _localize_meta(meta: dict) -> dict:
    """只翻译已知内置显示文本，保留自定义模型的元数据。"""
    def text(value):
        key = _MODEL_TEXT_KEYS.get(value) if isinstance(value, str) else None
        return t(key) if key else value

    result = dict(meta)
    for field in ("label", "feature_hints"):
        if field in result:
            result[field] = text(result[field])
    if isinstance(result.get("labels_by_task"), dict):
        result["labels_by_task"] = {key: text(value) for key, value in result["labels_by_task"].items()}
    return result


@lru_cache(maxsize=1)
def _load_all() -> dict[str, dict]:
    """{kind: meta}。读不到 / 格式不对的文件跳过并告警（不让一个坏文件拖垮训练）。"""
    import yaml
    out: dict[str, dict] = {}
    root = get_base_dir() / "ml"
    for f in sorted(root.glob("*/model.yaml")):
        try:
            meta = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"ml_models: {f} 读取失败，跳过: {e}")
            continue
        kind = str(meta.get("kind") or f.parent.name)
        if not isinstance(meta.get("tasks"), dict) or not meta["tasks"]:
            logger.warning(f"ml_models: {f} 缺 tasks，跳过")
            continue
        meta["kind"] = kind
        out[kind] = _localize_meta(meta)
    return out


def reload() -> None:
    """测试 / 热改 yaml 后清缓存。"""
    _load_all.cache_clear()


def model_kinds() -> list[str]:
    from importlib.util import find_spec
    return [kind for kind in _load_all() if kind != "catboost" or find_spec("catboost") is not None]


def get_model_meta(kind: str | None) -> dict:
    """取模型元数据；kind 未知时退回 ANN（原有行为）。"""
    metas = _load_all()
    kind = kind or DEFAULT_KIND
    if kind in metas:
        return metas[kind]
    if kind != DEFAULT_KIND:
        logger.warning(f"ml_models: 未知 model_kind={kind!r}，按 {DEFAULT_KIND} 处理")
    if DEFAULT_KIND not in metas:
        raise RuntimeError(t('mining.ml_models.skills_ml_model_yaml_is_missing_or', v1=DEFAULT_KIND))
    return metas[DEFAULT_KIND]


def train_skill_for(kind: str | None, task_type: str | None) -> str:
    """该模型在该任务类型下的训练 skill（根名）。未知 task_type 按分类（与原 _TRAIN_SKILL 缺省一致）。"""
    tasks = get_model_meta(kind)["tasks"]
    return tasks.get(task_type or "multi_cls") or tasks.get("multi_cls") or next(iter(tasks.values()))


def root_skill(name: str) -> str:
    """去掉 run-scoped 变体后缀：ann_classification_v2 → ann_classification。"""
    return _VARIANT_RE.sub("", name or "")


def is_train_skill(name: str) -> bool:
    """name（或它的变体）是不是某个模型的训练 skill。"""
    root = root_skill(name)
    return any(root in m["tasks"].values() for m in _load_all().values())


def pick_train_skill(selected: list[str] | None, kind: str | None, task_type: str | None) -> str:
    """从 selected_skills 里取训练 skill（可能是变体）；没有就按模型 + 任务类型给根名。"""
    return next((s for s in (selected or []) if is_train_skill(s)), None) or train_skill_for(kind, task_type)
