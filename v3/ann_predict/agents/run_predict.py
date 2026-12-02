"""推理执行节点 —— 加载 bundle、跑预测、出结果表。

设计依据：README.md §八、设计文档 1.4。

确定性全程（不调 LLM、不进沙箱），产物：
  output/{tid}/predict/result.xlsx —— 原表 + 预测列 + 置信度列 + 校验备注列

分类额外产出预测分布统计：若预测几乎全落一类而训练集并非如此，是模型退化的强信号，
写进结果说明让用户看见（而不是等他自己发现全表都是同一个值）。
"""
from __future__ import annotations

from v3.infra.i18n import t

from loguru import logger

from .._util import safe_stream_writer
from ..export import read_predict_dataframe, write_predict_result
from ..inference import load_bundle, predict


def create_run_predict_node():
    """推理节点工厂。

    读：file_path、selected_model、validation、force_predict、column_mapping
    写：predict_result、result_path、result_summary、predict_error
    """
    def run_predict_node(state: dict) -> dict:
        writer = safe_stream_writer()
        writer({"type": "progress", "message": t('predict.run_predict.loading_the_model_and_predicting')})

        record = state.get("selected_model") or {}
        artifacts_dir = record.get("artifacts_dir", "")
        thread_id = state.get("thread_id", "unknown")

        try:
            df = read_predict_dataframe(
                state.get("file_path", ""),
                model_kind=record.get("model_kind", ""),
            )
        except Exception as e:  # noqa: BLE001
            return {"predict_error": t('predict.run_predict.failed_to_read_the_data_file', v1=e)}

        # 应用用户确认过的列名映射（新数据列名 → 模型期望列名）
        mapping = state.get("column_mapping") or {}
        if mapping:
            df = df.rename(columns=mapping)
            logger.info(f"run_predict: 应用列映射 {mapping}")

        try:
            bundle = load_bundle(
                artifacts_dir,
                activation=_activation(record),
                task_type=record.get("task_type", ""))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"run_predict: 加载模型失败: {e}")
            return {"predict_error":
                    t('predict.run_predict.failed_to_load_the_model_its_artifact', v1=e)}

        try:
            result = predict(df, bundle, record)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"run_predict: 推理失败: {e}")
            return {"predict_error": t('predict.run_predict.prediction_failed', v1=e)}

        try:
            path, summary = _write_result(df, result, state, record, thread_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"run_predict: 写结果文件失败: {e}")
            return {"predict_result": result,
                    "predict_error": t('predict.run_predict.prediction_completed_but_writing_the_result_file', v1=e)}

        writer({
            "type": "predict_done",
            "n_rows": summary["n_rows"],
            "result_path": path,
            "result_url": summary["result_url"],
            "model_id": record.get("model_id", ""),
            "target_column": record.get("target_column", ""),
            "task": result["task"],
            "sheet_name": summary["sheet_name"],
            "result_sheets": summary["result_sheets"],
            "distribution": summary.get("distribution"),
            "warnings": summary.get("warnings", []),
            "note": summary.get("note", ""),
        })
        logger.info(f"run_predict: 完成 {summary['n_rows']} 行 → {path} (sheet={summary['sheet_name']})")
        return {"predict_result": result, "result_path": path,
                "result_summary": summary}

    return run_predict_node


def _activation(record: dict) -> str:
    """取模型的激活函数。

    arch.json 里已存（load_bundle 会读），这里只在 arch 缺失时给个默认。
    注册表本身不存 activation —— 它属于模型结构，事实源是 model_arch.json。
    """
    return "relu"


def _write_result(df, result: dict, state: dict, record: dict,
                  thread_id: str) -> tuple[str, dict]:
    """写结果 xlsx（带规范 sheet 名），返回 (路径, 摘要)。"""
    path, summary, _ = write_predict_result(
        df,
        result,
        record,
        thread_id,
        validation=state.get("validation") or {},
        force_predict=bool(state.get("force_predict")),
    )
    return path, summary
