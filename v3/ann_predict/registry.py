"""模型注册表 —— 记录可用于预测的已训练模型 + 按新数据匹配打分。

设计依据：README.md §五。

两个职责：
1. 写：训练交付时（mining_memory）追加一条记录。通过推理验证即入表，保留指标供用户选择。
2. 读+打分：预测时按新数据的原始列匹配候选模型，供 select_model 决策或让用户挑。

★ 匹配用 raw_input_columns（原始 Excel 列），不是 feature_cols —— 后者是 one-hot
展开后的产物（城市_北京、城市_上海…），拿它匹配用户的原始新数据毫无意义。

纯确定性（无 LLM、无 torch），可独立单测。
"""
from __future__ import annotations

from v3.infra.i18n import t

import json
import os
from datetime import datetime
from pathlib import Path

from loguru import logger

from .config import predict_config

# 与 ann_agents/mining_memory.py 的 MEMORY_DIR 保持同一布局
MEMORY_DIR = Path("memory")
MODELS_DIR = MEMORY_DIR / "models"
REGISTRY_FILE = MODELS_DIR / "registry.json"

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_raw() -> dict:
    """读注册表原始结构，容错返回空表。"""
    if not REGISTRY_FILE.exists():
        return {"version": 1, "models": []}
    try:
        with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            logger.warning("registry: 结构异常，按空表处理")
            return {"version": 1, "models": []}
        return data
    except (json.JSONDecodeError, IOError) as e:
        logger.warning(f"registry: 读取失败({e})，按空表处理")
        return {"version": 1, "models": []}


def _save_raw(data: dict) -> None:
    """写注册表（原子写：先写 .tmp 再 replace，防写一半损坏整表）。"""
    os.makedirs(MODELS_DIR, exist_ok=True)
    tmp = REGISTRY_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REGISTRY_FILE)


# ============================================================
# 读
# ============================================================

def list_models(include_stale: bool = False) -> list[dict]:
    """列出注册表中的模型记录。

    默认过滤 stale —— 即 artifacts_dir 已不存在的悬空引用（thread 目录被清理/手工删过）。
    注册表只存引用不存副本，所以每次加载都必须校验存在性，否则选中一个不存在的模型
    会在加载 bundle 时才崩，报错点离根因很远。
    """
    records = _load_raw().get("models", [])
    if include_stale:
        return records
    alive = []
    for r in records:
        d = r.get("artifacts_dir", "")
        # 存活判据只看 model.pth —— 权重是唯一不可再生的产物。
        # 刻意【不】要求 model_arch.json：load_bundle 缺它时会就地从 state_dict 反演
        # （向后兼容老模型）。判据比实际需求严会把能用的模型误判成 stale。
        # 10-21：线性 / 随机森林的模型文件是 model.joblib，同样算权重
        if d and _has_model_file(d):
            alive.append(r)
        else:
            logger.debug(f"registry: 跳过 stale 记录 {r.get('model_id')}（{d} 权重缺失）")
    return alive


def get_model(model_id: str) -> dict | None:
    """按 model_id 取一条记录（不校验 stale，调用方自行处理）。"""
    for r in _load_raw().get("models", []):
        if r.get("model_id") == model_id:
            return r
    return None


# ============================================================
# 写
# ============================================================

def register_model(
    thread_id: str,
    task_type: str,
    target_column: str,
    raw_numeric: list[str],
    raw_categorical: list[str],
    artifacts_dir: str,
    metrics: dict,
    baseline_metrics: dict,
    usability: str,
    smoke_test_passed: bool,
    feature_cols: list[str] | None = None,
    model_kind: str = "ann",
) -> dict | None:
    """交付时登记一个可预测的模型。返回写入的记录；被拒则返回 None。

    - smoke_test_passed == False → 拒（模型不可推理 / artifacts 不同源）

    同 thread_id 重复登记则覆盖（重跑同一 thread 时不产生重复条目）。
    """
    if not smoke_test_passed:
        logger.warning("registry: 拒绝登记（冒烟测试未通过，模型不可推理或 artifacts 不同源）")
        return None

    # feature_cols（one-hot 后的列）未显式传入时从产物目录读。
    # ★ 必须有：validate.py 靠它反推"训练时每个类别列见过哪些取值"（未见类别检测）
    # 以及定位 scaler.mean_/scale_ 的列位置（分布漂移检测）。缺了这两项检查会
    # 静默失效 —— 不报错、只是永远查不出问题，比报错更危险。
    if feature_cols is None:
        feature_cols = _read_feature_cols(artifacts_dir)

    record = {
        # model_id 前缀沿用 ann_（前端 / 已有条目都按它认，与模型种类无关）；种类看 model_kind
        "model_id": f"ann_{str(thread_id)[:8]}",
        "thread_id": str(thread_id),
        "model_kind": model_kind or "ann",   # 10-21：ann / linear / random_forest；老条目缺省为 ann
        "task_type": task_type,
        "target_column": target_column,
        # ★ 原始 Excel 列 = 匹配依据（不是 one-hot 后的 feature_cols）
        "raw_input_columns": list(raw_numeric) + list(raw_categorical),
        "raw_numeric": list(raw_numeric),
        "raw_categorical": list(raw_categorical),
        # one-hot 后的列顺序（校验与对齐用，非匹配依据）
        "feature_cols": list(feature_cols or []),
        "artifacts_dir": artifacts_dir,
        "metrics": {k: v for k, v in (metrics or {}).items()
                    if isinstance(v, (int, float, str, bool)) or v is None},
        "baseline_metrics": baseline_metrics or {},
        "usability": usability,
        "smoke_test_passed": bool(smoke_test_passed),
        "created_at": _now(),
    }

    data = _load_raw()
    models = [m for m in data.get("models", []) if m.get("thread_id") != str(thread_id)]
    models.append(record)
    # 不再自动裁剪（原先每目标列只留 top3）。取消原因：静默把模型踢出清单、
    # 而磁盘文件留着变孤儿 —— 用户会问"我训的模型去哪了"，且孤儿只能手工翻
    # uuid 目录删。现在改为：全部留在清单里，由用户显式 delete_model 删，
    # 堆积问题交给 find_orphans/purge_orphans 处理。
    data["models"] = models
    _save_raw(data)
    logger.info(f"registry: 已登记 {record['model_id']}（{task_type}, 目标={target_column}）")
    return record


def _has_model_file(d: str) -> bool:
    """有 model.pth（ANN）或 model.joblib（线性 / 随机森林，10-21）。"""
    return any(os.path.isfile(os.path.join(d, n)) for n in ("model.pth", "model.joblib", "model.cbm"))


def _read_feature_cols(artifacts_dir: str) -> list[str]:
    """从产物目录读 feature_cols.json，失败返回空列表（不阻断登记）。"""
    path = os.path.join(artifacts_dir or "", "feature_cols.json")
    if not os.path.isfile(path):
        logger.warning(f"registry: {path} 不存在，未见类别/漂移检测将不可用")
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            cols = json.load(f)
        return list(cols) if isinstance(cols, list) else []
    except (json.JSONDecodeError, IOError) as e:
        logger.warning(f"registry: 读取 feature_cols.json 失败: {e}")
        return []


def delete_model(model_id: str, purge_files: bool = True) -> dict:
    """删除一个模型：移出注册表 +（默认）删掉磁盘产物目录。

    ★ 不可逆。调用方（端点）必须已经跟用户确认过。

    purge_files=True 时删的是 record["artifacts_dir"]（= output/{tid}/model/），
    【只删这一层】，不动 output/{tid}/ 下的 predict/ 等兄弟目录 —— 那些是预测结果，
    与模型是两回事，用户可能还要用。

    返回 {ok, model_id, removed_from_registry, files_deleted, freed_mb, reason}。
    找不到该 model_id 时 ok=False（幂等：重复删不报错，只是 ok=False）。
    """
    data = _load_raw()
    models = data.get("models", [])
    target = next((m for m in models if m.get("model_id") == model_id), None)
    if target is None:
        return {"ok": False, "model_id": model_id, "removed_from_registry": False,
                "files_deleted": False, "freed_mb": 0.0,
                "reason": t('predict.registry.registry_has_no_entry_for_it_may', v1=model_id)}

    data["models"] = [m for m in models if m.get("model_id") != model_id]
    _save_raw(data)

    freed_mb, files_deleted, note = 0.0, False, ""
    if purge_files:
        d = target.get("artifacts_dir", "")
        # 安全护栏：只允许删 output/ 下的 model 目录。防 artifacts_dir 被污染成
        # 别的路径时把无关目录删掉 —— 删文件不可逆，这道检查必须有。
        if not d or not os.path.isdir(d):
            note = t('predict.registry.artifact_directory_does_not_exist_or_was', v1=d)
        elif not _is_safe_model_dir(d):
            note = t('predict.registry.deletion_refused_does_not_look_like_a', v1=d)
            logger.warning(f"registry.delete_model: {note}")
        else:
            freed_mb = _dir_size_mb(d)
            try:
                import shutil
                shutil.rmtree(d)
                files_deleted = True
            except OSError as e:
                note = t('predict.registry.file_deletion_failed', v1=e)
                freed_mb = 0.0
                logger.warning(f"registry.delete_model: {note}")

    logger.info(f"registry: 已删除 {model_id}"
                f"（文件{'已删' if files_deleted else '未删'}，释放 {freed_mb:.1f}MB）")
    return {"ok": True, "model_id": model_id, "removed_from_registry": True,
            "files_deleted": files_deleted, "freed_mb": round(freed_mb, 2),
            "reason": note or t('predict.registry.deleted')}


def _is_safe_model_dir(path: str) -> bool:
    """路径是否形如 <...>/output/<something>/model —— 删文件前的护栏。"""
    p = Path(path).resolve()
    if p.name != "model":
        return False
    # 往上两级里必须出现 output（output/{tid}/model）
    return p.parent.parent.name == "output" or "output" in {q.name for q in p.parents}


def _dir_size_mb(path: str) -> float:
    """目录占用（MB）。用于告诉用户删掉能释放多少。"""
    total = 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                continue
    return total / (1024 * 1024)


# ============================================================
# 孤儿清理：磁盘上有产物、但注册表里没有的模型目录
# ============================================================

def find_orphans(output_root: str = "output") -> list[dict]:
    """扫 output/ 找出【不在注册表里】的模型产物目录。

    孤儿的三个来源：
    - 历史未登记的模型或未通过推理验证的产物
    - 用户删了注册表条目但没删文件（delete_model(purge_files=False)）
    - 历史遗留（取消自动裁剪之前被静默踢出清单的）

    只报告不删，返回按占用降序，让用户挑着删。
    """
    registered = {os.path.normcase(os.path.abspath(m.get("artifacts_dir", "")))
                  for m in _load_raw().get("models", [])}
    orphans: list[dict] = []
    if not os.path.isdir(output_root):
        return orphans

    for tid in os.listdir(output_root):
        d = os.path.join(output_root, tid, "model")
        if not os.path.isdir(d):
            continue
        if os.path.normcase(os.path.abspath(d)) in registered:
            continue
        # 有权重才算"模型目录"（只剩图片/日志的不算，避免误报）
        has_weights = _has_model_file(d)
        orphans.append({
            "thread_id": tid,
            "artifacts_dir": d,
            "size_mb": round(_dir_size_mb(d), 2),
            "has_weights": has_weights,
            "created_at": _mtime(d),
            "reason": t('predict.registry.training_failed_threshold_unmet_and_not_registered')
                      if has_weights else t('predict.registry.residual_files_no_weights_not_a_usable'),
        })
    orphans.sort(key=lambda o: o["size_mb"], reverse=True)
    return orphans


def purge_orphans(output_root: str = "output",
                  thread_ids: list[str] | None = None) -> dict:
    """删除孤儿目录。thread_ids=None 表示全删；给了列表则只删列表里的。

    ★ 不可逆。端点侧要求显式 confirm 才调本函数。
    """
    import shutil

    targets = find_orphans(output_root)
    if thread_ids is not None:
        want = set(thread_ids)
        targets = [o for o in targets if o["thread_id"] in want]

    deleted, failed, freed = [], [], 0.0
    for o in targets:
        d = o["artifacts_dir"]
        if not _is_safe_model_dir(d):
            failed.append({"thread_id": o["thread_id"], "reason": t('predict.registry.unsafe_path_deletion_refused')})
            continue
        try:
            shutil.rmtree(d)
            deleted.append(o["thread_id"])
            freed += o["size_mb"]
        except OSError as e:
            failed.append({"thread_id": o["thread_id"], "reason": str(e)})

    logger.info(f"registry: 清理孤儿 {len(deleted)} 个，释放 {freed:.1f}MB，"
                f"失败 {len(failed)} 个")
    return {"deleted": deleted, "failed": failed,
            "freed_mb": round(freed, 2), "count": len(deleted)}


def _mtime(path: str) -> str:
    """目录修改时间（可读）。孤儿列表里给用户判断"这是什么时候的东西"。"""
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime(
            "%Y-%m-%d %H:%M:%S")
    except OSError:
        return ""


def _primary_metric(record: dict) -> float | None:
    """取一条记录的主指标用于排序。优先 held-out test（无偏），退回 val。

    test 优先是刻意的：优化循环用 val 选模型，跑越多轮 val 越虚高；test 从未参与
    任何选择，是更可信的泛化读数（见 分级优化设计.txt §10 决策A前置校准）。
    """
    m = record.get("metrics", {}) or {}
    for key in ("test_f1_macro", "test_r2", "f1_macro", "r2", "val_metric_final"):
        v = m.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    return None


# ============================================================
# 匹配打分（确定性，不调 LLM）
# ============================================================

def match_models(
    new_columns: list[str],
    mentioned_target: str = "",
) -> list[dict]:
    """按新数据的列匹配候选模型，返回按分数降序的 ModelCandidate 列表。

    打分公式（README §五）：
      score = 0.5 × 原始列重叠率(Jaccard)
            + 0.3 × 目标列是否被用户提及
            + 0.1 × usability 等级
            + 0.1 × 时间新近度

    硬性前提：新数据必须含模型的【全部】必需原始列。缺任何一列 → score 归零，
    因为缺列无法补（不是"匹配度低"而是"根本不能用"），但仍返回该候选并在
    missing_columns 里说明，供 UI 告诉用户"差哪几列"。

    Args:
        new_columns: 新数据的原始列名
        mentioned_target: 用户话里提到的目标列（如"预测客户等级"→"客户等级"）；空则该项不加分
    """
    records = list_models()
    if not records:
        return []

    new_set = set(new_columns)
    # 时间新近度：按 created_at 排序位次归一（最新=1，最旧=0）。避免解析时间格式，
    # 只用相对顺序 —— 注册表条目不多，排序足够表达"新近"。
    order = sorted(records, key=lambda r: r.get("created_at", ""))
    recency = {id(r): (i / max(len(order) - 1, 1)) for i, r in enumerate(order)}

    candidates: list[dict] = []
    for r in records:
        required = set(r.get("raw_input_columns", []))
        missing = sorted(required - new_set)
        extra = sorted(new_set - required - {r.get("target_column", "")})

        # Jaccard 重叠率（对称：既罚缺列也轻罚多余列，衡量"这份数据像不像训练时那份"）
        union = required | new_set
        overlap = len(required & new_set) / len(union) if union else 0.0

        target_hit = bool(mentioned_target) and mentioned_target == r.get("target_column", "")
        usability_score = 1.0 if r.get("usability") == "usable" else 0.5

        if missing:
            score = 0.0   # 缺必需列 = 不可用，不是"分低"
        else:
            score = (0.5 * overlap
                     + 0.3 * (1.0 if target_hit else 0.0)
                     + 0.1 * usability_score
                     + 0.1 * recency[id(r)])

        candidates.append({
            "record": r,
            "score": round(score, 4),
            "column_overlap": round(overlap, 4),
            "missing_columns": missing,
            "extra_columns": extra,
            "reason": _explain(r, overlap, missing, extra, target_hit),
        })

    # 次级排序键 column_overlap 很重要：缺列的候选 score 一律为 0，若只按 score 排，
    # 它们之间的顺序是任意的 —— 于是"缺哪几列"的提示会取自一个毫不相关的模型
    # （用户少传了「高度」，却被告知缺「城市/年龄/月消费」）。按重叠率次级排序后，
    # 最接近可用的那个模型排在前面，提示才是可操作的。
    candidates.sort(key=lambda c: (c["score"], c["column_overlap"]), reverse=True)
    return candidates


def _explain(record: dict, overlap: float, missing: list[str],
             extra: list[str], target_hit: bool) -> str:
    """生成可读的打分理由（给用户看，不是给日志看）。"""
    if missing:
        return t('predict.registry.unavailable_new_data_is_missing_required_columns', v1=missing[:5])
    parts = [t('predict.registry.column_match', v1=overlap)]
    if target_hit:
        parts.append(t('predict.registry.target_column_matches_your_reference_to', v1=record.get('target_column')))
    else:
        parts.append(t('predict.registry.prediction_target_is', v1=record.get('target_column')))
    m = _primary_metric(record)
    if m is not None:
        parts.append(t('predict.registry.historical_metric', v1=m))
    if record.get("usability") == "marginal":
        parts.append(t('predict.registry.note_this_model_did_not_meet_the'))
    if record.get("usability") == "unusable":
        parts.append(t("predict.registry.weak_validation"))
    if extra:
        parts.append(t('predict.registry.new_data_has_extra_columns_prediction_is', v1=len(extra)))
    return "；".join(parts)


def pick_best(candidates: list[dict]) -> tuple[dict | None, str]:
    """从候选里判断能否自动选定。返回 (选中的候选 或 None, 原因)。

    None 的三种情形（都需要问用户，见设计文档 1.2）：
    - 没有候选 → 建议先训练
    - 最高分低于阈值 → 没有足够合适的模型
    - 最高分与次高分差距过小 → 分不清哪个更合适，让用户挑
    """
    usable = [c for c in candidates if not c["missing_columns"]]
    if not usable:
        if candidates:
            return None, t('predict.registry.all_existing_models_are_missing_required_input')
        return None, t('predict.registry.no_trained_models_are_available_for_prediction')

    usable = [c for c in usable if c["record"].get("usability") != "unusable"]
    if not usable:
        return None, t("predict.registry.weak_validation")
    top = usable[0]
    if top["score"] < predict_config.match_threshold:
        return None, (t('predict.registry.the_best_model_match_score_is_below', v1=top['score'], v2=predict_config.match_threshold))
    if len(usable) > 1:
        margin = top["score"] - usable[1]["score"]
        if margin < predict_config.match_margin:
            return None, (t('predict.registry.models_have_similar_match_scores_vs_please', v1=len(usable), v2=top['score'], v3=usable[1]['score']))
    return top, t('predict.registry.automatically_selected', v1=top['reason'])
