"""训练代码生成 —— deepagent 引用 ML skill 生成预处理/训练脚本。

职责（见 docs_开发日志/模型训练智能体.md §6）：
- preprocessing_codegen_node：引用 ml_preprocessing 生成预处理代码。
- train_codegen_node：引用 ann_classification/ann_regression 生成训练脚本。

设计要点：
- **超参不由 LLM 选**：build_config_header 从 TrainingPlan 确定性生成一段配置头
  （所有 UPPER_CASE 常量赋值），prepend 到生成代码前，LLM 只负责按 skill 写
  建网络/训练循环的逻辑，直接引用这些预定义常量。这样 lr/层数等严格来自规划，
  避免 LLM 漂移（对齐"规划锁死超参、codegen 只写逻辑"的分工）。
- 复用 v3/agents/stage_agent.create_stage_agent（deepagent 工厂）+ skill_loader。
- 注入 schema（真实列名）+ 历史教训 + 重试错误反馈（对齐 analysis_subgraph.codegen）。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.ann_agents.prompts import load_prompt

import json

from langchain_core.messages import HumanMessage, AIMessageChunk
from langgraph.config import get_stream_writer
from loguru import logger

from ..config import mining_config
from ..models import TrainingPlan, MiningInsight
from ...tools.code_sanitize import (
    strip_code_fences, fix_fullwidth_punct, fix_line_fullwidth, FULLWIDTH_MAP,
)

# 沙箱内路径（单一事实源）。codegen 与执行必须用同一套路径：脚本最终在沙箱里跑，
# 数据在 /home/daytona/data/input.xlsx，产物落 /home/daytona/data/model。
# 若 codegen 时用本地宿主机路径（file_path / output/{tid}），LLM 内联该路径时
# 会在沙箱里 FileNotFoundError。本地路径只用于 sandbox_train 上传文件（读 state.file_path）。
SANDBOX_DATA_PATH = "/home/daytona/data/input.xlsx"
SANDBOX_MODEL_DIR = "/home/daytona/data/model"


# ============================================================
# 确定性配置头 —— 把 TrainingPlan/insight/路径落成 Python 常量
# ============================================================

def build_config_header(
    plan: TrainingPlan,
    insight: MiningInsight,
    data_path: str,
    output_dir: str,
) -> str:
    """生成注入到脚本顶部的配置头（所有 skill 引用的 UPPER_CASE 常量）。

    skill .md 参考代码里用的占位符（DATA_PATH / HIDDEN_LAYERS / LEARNING_RATE ...）
    在此统一赋值，保证超参严格来自规划、路径/列名来自真实数据。
    """
    lines = [
        "# ===== 沙箱运行时优化 =====",
        "import torch as _torch; _torch.set_num_threads(1)  # 沙箱 CPU 限流,多线程反而慢",
        "# ===== 训练配置（由规划确定性生成，请直接引用这些常量，不要重新定义）=====",
        f"DATA_PATH = {data_path!r}",
        f"OUTPUT_DIR = {output_dir!r}",
        f"TASK_TYPE = {plan['task_type']!r}",
        f"TARGET_COLUMN = {insight.get('target_column', '')!r}",
        f"NUMERIC_FEATURES = {list(insight.get('numeric_features', []))!r}",
        f"CATEGORICAL_FEATURES = {list(insight.get('categorical_features', []))!r}",
        f"VAL_SPLIT = {plan.get('val_split', 0.2)!r}",
        f"TEST_SPLIT = {mining_config.test_split!r}",
        "RANDOM_SEED = 0",
        f"HIDDEN_LAYERS = {list(plan['hidden_layers'])!r}",
        f"ACTIVATION = {plan['activation']!r}",
        f"LOSS_FUNCTION = {plan['loss_function']!r}",
        f"OPTIMIZER = {plan['optimizer']!r}",
        f"LEARNING_RATE = {plan['learning_rate']!r}",
        f"WEIGHT_DECAY = {plan.get('weight_decay', 0.0)!r}",
        f"BATCH_SIZE = {plan['batch_size']!r}",
        f"NUM_EPOCHS = {plan['num_epochs']!r}",
        f"USE_DROPOUT = {plan.get('use_dropout', False)!r}",
        f"DROPOUT_P = {plan['dropout_p'] if plan.get('use_dropout') else 0.0!r}",
        f"USE_BATCHNORM = {plan.get('use_batchnorm', False)!r}",
        f"WEIGHT_INIT = {plan['weight_init']!r}",
        f"LR_SCHEDULER = {plan.get('lr_scheduler', None)!r}",
        f"LR_SCHEDULER_PARAMS = {dict(plan.get('lr_scheduler_params') or {})!r}",
        f"USE_EARLY_STOPPING = {plan.get('use_early_stopping', True)!r}",
        f"EARLY_STOP_PATIENCE = {plan.get('early_stop_patience', mining_config.early_stop_patience)!r}",
        f"USE_CLASS_WEIGHT = {plan.get('use_class_weight', False)!r}",
        f"GRAD_CLIP = {plan.get('grad_clip', None)!r}",
        "# ============================================================",
    ]
    return "\n".join(lines)


def config_header_for(state: dict, data_path: str, output_dir: str) -> str:
    """按 model_kind 选配置头：ANN 用 build_config_header（原样），线性 / 随机森林用 sk_models 的。

    codegen 和 sandbox_train 都必须走这一个函数 —— 两边常量对不上，生成的代码在沙箱里就 NameError。
    """
    from ..sk_models import is_sklearn, build_sklearn_config_header
    plan = state.get("training_plan", {}) or {}
    insight = state.get("mining_insight", {}) or {}
    if state.get("model_kind") == "catboost":
        fields = ("target_column", "task_type", "numeric_features", "categorical_features")
        raw = {k: insight.get(k, []) for k in fields}
        return f"DATA_PATH = {data_path!r}\nOUTPUT_DIR = {output_dir!r}\nINSIGHT = {raw!r}\nPLAN = {plan!r}\n"
    if is_sklearn(state.get("model_kind")):
        return build_sklearn_config_header(plan, insight, data_path, output_dir)
    return build_config_header(plan, insight, data_path, output_dir)


# ============================================================
# 代码净化 —— 实现已提升到 tools/code_sanitize.py（脚本生成子系统共用）
# ============================================================
# 这套"代码块正则提取 + dedent + 非 ASCII 兜底净化"是踩了五轮真机 bug 才稳定的
# （顿号→箭头→除号→markdown 缩进块→说明文字混入），必须单一事实源：复制一份就意味着
# 下次踩坑只修一边。故移到 tools/ 供 ANN 训练侧与脚本生成子系统共用。
# 下面保留下划线别名，train_codegen 内部调用与 verify_m2.py 的 import 均无需改动。
_strip_code_fences = strip_code_fences
_fix_fullwidth_punct = fix_fullwidth_punct
_fix_line_fullwidth = fix_line_fullwidth
_FULLWIDTH_MAP = FULLWIDTH_MAP


def _stream_agent_code(agent, prompt: str, stage_key: str, writer) -> str:
    """流式跑 deepagent 收集生成代码（对齐 analysis_subgraph.codegen 的流式处理）。"""
    code = ""
    for chunk in agent.stream(
        {"messages": [HumanMessage(content=prompt)]},
        stream_mode=["messages"], version="v2",
    ):
        if not isinstance(chunk, dict) or chunk.get("type") != "messages":
            continue
        msg_chunk, _ = chunk["data"]
        if not isinstance(msg_chunk, AIMessageChunk):
            continue
        if msg_chunk.content:
            code += msg_chunk.content
            writer({"type": "code_token", "stage": stage_key, "content": msg_chunk.content})
    writer({"type": "code_done", "stage": stage_key})
    return _strip_code_fences(code)


def _build_codegen_prompt(
    config_header: str,
    skill_lessons: dict,
    skill_name: str,
    extra_directive: str,
    prev_code: str,
    check_errors: list[str],
) -> str:
    """组装 codegen prompt：配置头 + 历史教训 + 指令 + 重试反馈。"""
    parts = [
        load_prompt('train_codegen', 'config'),
        f"```python\n{config_header}\n```",
    ]
    lessons = skill_lessons.get(skill_name) if skill_lessons else None
    if lessons:
        parts.append(
            load_prompt('train_codegen', 'lessons')
            + "\n".join(f"- {l}" for l in lessons)
        )
    if extra_directive:
        parts.append(extra_directive)
    if prev_code and check_errors:
        parts.append(
            load_prompt('train_codegen', 'retry').format(v1=chr(10).join(check_errors))
        )
    parts.append(load_prompt('train_codegen', 'generate'))
    return "\n".join(parts)


# ============================================================
# 预处理代码生成节点
# ============================================================

def create_preprocessing_codegen_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回预处理代码生成节点。

    节点签名：(state: dict) -> dict
    读取：mining_insight / training_plan / data_profile / file_path / thread_id / skill_lessons
    写入：preprocessing_code
    仅当 insight.needs_preprocessing 时被主图调用（否则跳过）。
    """
    from ...agents.stage_agent import create_stage_agent

    def preprocessing_codegen_node(state: dict) -> dict:
        writer = get_stream_writer()
        insight: MiningInsight = state.get("mining_insight", {})
        plan: TrainingPlan = state.get("training_plan", {})
        data_schema = state.get("data_profile", {})

        # tier3 特征工程级回来时带 feature_directive（诊断给的"改什么特征"），注入 prompt
        feature_directive = state.get("feature_directive", "")
        if feature_directive:
            writer({"type": "progress", "message": t('mining.train_codegen.feature_engineering_improving_preprocessing_features_based_on')})
        else:
            writer({"type": "progress", "message": t('mining.train_codegen.generating_data_preprocessing_code')})
        # 用沙箱路径（脚本最终在沙箱执行），与 sandbox_train 重建配置头时一致
        config_header = config_header_for(state, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR)
        # 10-21：特征工程轮注入本模型的特征偏好（model.yaml 的 feature_hints；ANN 没配就为空）
        from ..ml_models import get_model_meta
        _hints = str(get_model_meta(state.get("model_kind")).get("feature_hints") or "").strip()
        if feature_directive and _hints:
            feature_directive = feature_directive + load_prompt('train_codegen', 'model_hints') + _hints
        prompt = _build_codegen_prompt(
            config_header, state.get("skill_lessons", {}), "ml_preprocessing",
            extra_directive=(load_prompt('train_codegen', 'features') + feature_directive) if feature_directive else "",
            prev_code=state.get("preprocessing_code", ""),
            check_errors=state.get("inner_review_issues", []),
        )
        try:
            agent = create_stage_agent("ml_preprocessing", data_schema, base_url, api_key, model)
            code = _stream_agent_code(agent, prompt, "preprocessing", writer)
            logger.info(f"preprocessing_codegen 完成 ({len(code)} 字符)")
            return {"preprocessing_code": code}
        except Exception as e:
            logger.error(f"preprocessing_codegen 失败: {e}")
            return {"preprocessing_code": "", "inner_review_issues": [t('mining.train_codegen.preprocessing_code_generation_failed', v1=e)]}

    return preprocessing_codegen_node


# ============================================================
# 训练代码生成节点
# ============================================================

def create_train_codegen_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回训练脚本生成节点。

    节点签名：(state: dict) -> dict
    读取：mining_insight / training_plan / selected_skills / data_profile /
          file_path / thread_id / skill_lessons / inner_review_issues（重试反馈）
    写入：training_code
    """
    from ...agents.stage_agent import create_stage_agent

    def train_codegen_node(state: dict) -> dict:
        writer = get_stream_writer()
        insight: MiningInsight = state.get("mining_insight", {})
        plan: TrainingPlan = state.get("training_plan", {})
        data_schema = state.get("data_profile", {})

        # 训练 skill = selected_skills 里的训练 skill（或其变体），非预处理 / 优化 skill
        from ..ml_models import pick_train_skill
        train_skill = pick_train_skill(state.get("selected_skills"), state.get("model_kind"),
                                       plan.get("task_type"))
        catboost = state.get("model_kind") == "catboost"
        if (catboost and state.get("model_artifacts") and state.get("training_code")
                and state.get("training_code_skill") == train_skill and not state.get("train_error")
                and not state.get("inner_review_issues")):
            return {"training_code_reused": True}

        writer({"type": "progress", "message": t('mining.train_codegen.generating_the_training_script', v1=train_skill)})
        # 用沙箱路径（脚本最终在沙箱执行），与 sandbox_train 重建配置头时一致
        config_header = config_header_for(state, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR)

        # 若有预处理代码，作为上下文告知训练脚本 X_train 等已就绪
        prep_code = state.get("preprocessing_code", "")
        directive = ""
        if catboost:
            directive = load_prompt('train_codegen', 'catboost')
        elif prep_code:
            directive = (
                load_prompt('train_codegen', 'preprocessed')
            )
        else:
            numeric = list(insight.get("numeric_features", []))
            categorical = list(insight.get("categorical_features", []))
            target = insight.get("target_column", "")
            directive = (
                load_prompt('train_codegen', 'prepare').format(v1=numeric, v2=categorical, v3=target, v4=target)
            )

        # 重试反馈：合并静态检查问题 + 上一轮沙箱运行时 traceback。
        # 训练失败回 codegen 重生成时，必须把运行时错误（train_error，如
        # "ValueError: could not convert string to float"）喂回，否则 codegen
        # 拿到与上次相同的 prompt，只会生成相同的坏代码、反复崩到重试耗尽。
        check_errors = list(state.get("inner_review_issues", []))
        train_error = state.get("train_error")
        if train_error:
            check_errors.append(
                load_prompt('train_codegen', 'runtime_error')
                + str(train_error)[-1500:]
            )

        prompt = _build_codegen_prompt(
            config_header, state.get("skill_lessons", {}), train_skill,
            extra_directive=directive, prev_code=state.get("training_code", ""),
            check_errors=check_errors,
        )
        try:
            agent = create_stage_agent(train_skill, data_schema, base_url, api_key, model)
            code = _stream_agent_code(agent, prompt, "training", writer)
            logger.info(f"train_codegen 完成 ({len(code)} 字符), skill={train_skill}")
            if catboost:
                return {"training_code": code, "training_code_skill": train_skill,
                        "training_code_reused": False, "preprocessing_code": ""}
            return {"training_code": code}
        except Exception as e:
            logger.error(f"train_codegen 失败: {e}")
            return {"training_code": "", "inner_review_issues": [t('mining.train_codegen.training_code_generation_failed', v1=e)]}

    return train_codegen_node
