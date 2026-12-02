"""输入校验节点 —— 新数据能不能喂给选中的模型。

设计依据：README.md §三、设计文档 1.3。

hard 问题 → interrupt(kind=invalid_input) 让用户决定：
  retry：换个文件（终止本次）
  force：强行继续（附后果说明，force_predict=True 透传给下游并写进结果备注）

warn 问题不中断，累积进结果文件的备注列。

★ 为什么"强行继续"这个选项值得留：用户可能明知未见类别多（如新开了几个城市）
但仍想看个大致结果。堵死不如说清后果让人自己判断 —— 但必须在结果里留痕。
"""
from __future__ import annotations

from v3.infra.i18n import t

import os
import pickle

from langgraph.types import interrupt
from loguru import logger

from .._util import safe_stream_writer
from ..validate import summarize, validate_input


def create_validate_node():
    """校验节点工厂。

    读：file_path、selected_model
    写：validation、force_predict、predict_error（用户选 retry 时）
    """
    def validate_node(state: dict) -> dict:
        writer = safe_stream_writer()
        writer({"type": "progress", "message": t('predict.validate_input.validating_the_new_data')})

        record = state.get("selected_model") or {}
        path = state.get("file_path", "")
        try:
            import pandas as pd
            if record.get("model_kind") == "catboost":
                from ...ann_agents.catboost_input import read_workbook
                df = read_workbook(path)
            else:
                df = pd.read_excel(path)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"validate_node: 读取文件失败: {e}")
            return {"predict_error": t('predict.run_predict.failed_to_read_the_data_file', v1=e)}

        scaler = _load_scaler(record)
        result = validate_input(df, record, scaler=scaler)
        writer({"type": "input_validated",
                "ok": result["ok"], "n_rows": result["n_rows"],
                "hard_count": result["hard_count"],
                "warn_count": result["warn_count"],
                "issues": [{"level": i["level"], "code": i["code"],
                            "message": i["message"]} for i in result["issues"]]})

        if result["ok"]:
            return {"validation": result, "force_predict": False}

        answer = interrupt({
            "kind": "invalid_input",
            "question": t('predict.validate_input.this_dataset_has_issues_that_affect_prediction') + summarize(result)
                        + t('predict.validate_input.you_can_use_another_dataset_or_continue'),
            "options": [
                {"value": "retry", "label": t('predict.validate_input.use_another_dataset')},
                {"value": "force", "label": t('predict.validate_input.continue_prediction_anyway')},
            ],
            "issues": [{"level": i["level"], "code": i["code"],
                        "message": i["message"]} for i in result["issues"]],
        })

        action = ""
        if isinstance(answer, dict):
            action = (answer.get("action") or answer.get("value") or "").strip()
        elif isinstance(answer, str):
            action = answer.strip()

        if action == "force":
            logger.info("validate_node: 用户选择强行继续预测")
            return {"validation": result, "force_predict": True}
        # 默认（含无法识别的答复）走 retry —— 保守选择，不给出可能误导的结果
        return {"validation": result, "force_predict": False,
                "predict_error": t('predict.validate_input.prediction_canceled_try_again_with_another_dataset')}

    return validate_node


def _load_scaler(record: dict):
    """加载 scaler 供分布漂移检测（拿不到就跳过该项检查，不阻断）。"""
    d = record.get("artifacts_dir", "")
    path = os.path.join(d, "scaler.pkl") if d else ""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            return pickle.load(f)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"validate_node: 读取 scaler 失败: {e}")
        return None
