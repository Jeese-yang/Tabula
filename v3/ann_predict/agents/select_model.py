"""选模型节点 —— 从注册表里挑出适合这份新数据的已训练模型。

设计依据：README.md §五、设计文档 1.2。

三条出路：
1. 自动选定（唯一高分候选）→ 进校验
2. 分不清 / 全都低分 → interrupt(kind=pick_model) 让用户挑
3. 注册表为空 / 全都缺必需列 → no_model=True，终止并建议先训练

打分是确定性的（registry.match_models），LLM 完全不参与 —— "哪个模型的列更匹配"
是算术题，不是判断题。
"""
from __future__ import annotations

from v3.infra.i18n import t

from langgraph.types import interrupt
from loguru import logger

from .._util import safe_stream_writer
from ..registry import get_model, match_models, pick_best


def create_select_model_node():
    """选模型节点工厂。

    读：file_path/data_profile（新数据列）、mentioned_target、model_id（用户显式指定）
    写：candidates/selected_model/select_reason/no_model/block_reason
    """
    def select_model_node(state: dict) -> dict:
        writer = safe_stream_writer()
        writer({"type": "progress", "message": t('predict.select_model.finding_trained_models_available_for_prediction')})

        new_columns = _new_columns(state)
        if not new_columns:
            return {"no_model": True,
                    "block_reason": t('predict.select_model.cannot_read_column_information_from_the_new')}

        # 用户显式指定了 model_id（如从前端模型列表里选的）→ 直接用，不再打分
        explicit = (state.get("model_id") or "").strip()
        if explicit:
            rec = get_model(explicit)
            if rec is None:
                return {"no_model": True,
                        "block_reason": t('predict.select_model.cannot_find_specified_model_it_may_have', v1=explicit)}
            logger.info(f"select_model: 用户指定模型 {explicit}")
            # 字段与另两处发出点保持一致 —— 前端按固定字段读，缺字段会取到
            # undefined（如 data.metrics.f1_macro 直接抛错）。显式指定时没算过
            # 匹配分，column_overlap 给 None 表示"未计算"，而不是省略该键。
            writer({"type": "model_selected", "model_id": explicit,
                    "target_column": rec.get("target_column", ""),
                    "metrics": rec.get("metrics", {}),
                    "column_overlap": None,
                    "reason": t('predict.select_model.specified_by_user')})
            return {"selected_model": rec, "select_reason": t('predict.select_model.specified_by_user'),
                    "candidates": []}

        mentioned = (state.get("mentioned_target") or "").strip()
        candidates = match_models(new_columns, mentioned_target=mentioned)
        if not candidates:
            return {"no_model": True, "candidates": [],
                    "block_reason": t('predict.select_model.no_trained_models_are_available_for_prediction')}

        best, why = pick_best(candidates)
        if best is not None:
            rec = best["record"]
            logger.info(f"select_model: 自动选定 {rec['model_id']}（{why}）")
            writer({"type": "model_selected", "model_id": rec["model_id"],
                    "target_column": rec.get("target_column", ""),
                    "metrics": rec.get("metrics", {}),
                    "column_overlap": best["column_overlap"],
                    "reason": best["reason"]})
            return {"selected_model": rec, "select_reason": why,
                    "candidates": candidates}

        # 分不清 → 让用户挑。只把「不缺列」的候选给用户，缺列的选了也没用。
        usable = [c for c in candidates if not c["missing_columns"]]
        if not usable:
            miss = candidates[0]["missing_columns"][:6]
            return {"no_model": True, "candidates": candidates,
                    "block_reason": t('predict.select_model.all_existing_models_require_columns_absent_from', v1=miss)}

        options = [{
            "value": c["record"]["model_id"],
            "label": t('predict.select_model.predicts', v1=c['record']['model_id'], v2=c['record'].get('target_column', '')),
            "detail": c["reason"],
            "score": c["score"],
        } for c in usable[:5]]
        answer = interrupt({
            "kind": "pick_model",
            "question": t('predict.select_model.select_a_model_for_prediction', v1=why),
            "options": options,
        })

        picked = ""
        if isinstance(answer, dict):
            picked = (answer.get("model_id") or answer.get("value") or "").strip()
        elif isinstance(answer, str):
            picked = answer.strip()

        chosen = next((c for c in usable if c["record"]["model_id"] == picked), None)
        if chosen is None:
            # 答复无法识别 → 用分最高的那个（已确保不缺列，是安全兜底）
            chosen = next((c for c in usable if c["record"].get("usability") != "unusable"), None)
            if chosen is None:
                return {"no_model": True, "candidates": candidates, "block_reason": why}
            logger.warning(f"select_model: 无法识别用户选择 {picked!r}，"
                           f"回退最高分 {chosen['record']['model_id']}")
        rec = chosen["record"]
        writer({"type": "model_selected", "model_id": rec["model_id"],
                "target_column": rec.get("target_column", ""),
                "metrics": rec.get("metrics", {}),
                "column_overlap": chosen["column_overlap"],
                "reason": t('predict.select_model.user_selection')})
        return {"selected_model": rec, "select_reason": t('predict.select_model.user_selection'),
                "candidates": candidates}

    return select_model_node


def _new_columns(state: dict) -> list[str]:
    """取新数据的原始列名。优先 data_profile（父图已 profile 过），否则读文件表头。"""
    profile = state.get("data_profile") or {}
    cols = [c.get("name") for c in (profile.get("columns") or []) if c.get("name")]
    if cols:
        return cols

    path = state.get("file_path", "")
    if not path:
        return []
    try:
        import pandas as pd
        # 只读表头：nrows=0 足够拿列名，几十 MB 的表也是毫秒级
        df = pd.read_excel(path, nrows=0)
        return list(df.columns)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"select_model: 读取列名失败: {e}")
        return []
