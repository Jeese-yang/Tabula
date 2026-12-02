"""内评审节点 —— 代码维度静态检查（不跑训练，快而便宜）。

职责（见 docs_开发日志/模型训练智能体.md §8）：先挡掉低级/致命错误，再进昂贵的沙箱训练。
检查项（按严重度）：
1. 数据泄露（最重要）：scaler 全量 fit / split 前标准化 / 验证集参与 fit
2. 语法 & 危险调用（复用 tools/syntax_checker）
3. 损失↔输出层↔标签 三者配套（day04 核心易错点）
4. 训练逻辑：三件套、train/eval 切换、保留 val 最优权重、落盘
5. 类别特征已编码（无字符串直接 astype float）

纯静态启发式（AST + 正则），不调 LLM。不达标 → 回 codegen 重生成（code_retry）。
"""
from __future__ import annotations

from v3.infra.i18n import t as _t

import re

from langgraph.config import get_stream_writer
from loguru import logger

from ..config import mining_config
from .._util import safe_stream_writer
from ..models import TrainingPlan
from ...tools.syntax_checker import check_code


# ============================================================
# 数据泄露检测（对预处理代码 + 训练代码都查）
# ============================================================

def _check_data_leakage(code: str) -> list[str]:
    """检测 scaler/标准化 的数据泄露。返回问题列表（空=通过）。

    泄露模式：
    - fit_transform 用在 split 之前（训练/验证还没分就 fit）
    - fit / fit_transform 作用于验证集变量（x_val / X_val / x_test）
    - StandardScaler().fit(X)   在全量 X 上 fit
    """
    issues: list[str] = []
    if "StandardScaler" not in code and "fit_transform" not in code:
        return issues  # 没用标准化，无泄露风险

    # 验证集被 fit（fit_transform(X_val) / scaler.fit(x_test) 等）
    if re.search(r"fit_transform\s*\(\s*[Xx]_?(val|valid|test)", code) or \
       re.search(r"\.fit\s*\(\s*[Xx]_?(val|valid|test)", code):
        issues.append(_t('mining.inner_review.data_leakage_validation_test_data_were_used'))

    # split 与 fit 的相对顺序：train_test_split 必须在 fit_transform 之前
    split_pos = -1
    for m in re.finditer(r"train_test_split", code):
        split_pos = m.start(); break
    fit_pos = -1
    for m in re.finditer(r"(fit_transform|\.fit)\s*\(", code):
        fit_pos = m.start(); break
    if fit_pos >= 0 and split_pos >= 0 and fit_pos < split_pos:
        issues.append(_t('mining.inner_review.data_leakage_fit_fit_transform_runs_before'))

    # 用了 StandardScaler 但完全没有 split（除非明确单一训练用途）——弱提示
    if "StandardScaler" in code and "train_test_split" not in code and \
       "X_train" not in code and "x_train" not in code:
        issues.append(_t('mining.inner_review.possible_data_leakage_standardscaler_is_used_but'))

    return issues


# ============================================================
# 损失↔输出层↔标签 配套检测
# ============================================================

def _check_loss_output_match(code: str, plan: TrainingPlan) -> list[str]:
    """按 TrainingPlan 的 loss_function 校验输出层维度/激活/标签类型配套。"""
    issues: list[str] = []
    loss = plan.get("loss_function", "")
    task_type = plan.get("task_type", "")

    # 禁用 BCELoss（统一走 cross_entropy）
    if "BCELoss" in code:
        issues.append(_t('mining.inner_review.bceloss_is_prohibited_use_crossentropyloss_with_two'))

    if task_type in ("binary_cls", "multi_cls"):
        # 分类：必须 CrossEntropyLoss，输出层不加 softmax
        if "CrossEntropyLoss" not in code:
            issues.append(_t('mining.inner_review.classification_tasks_should_use_nn_crossentropyloss'))
        if re.search(r"(torch\.softmax|F\.softmax|nn\.Softmax)", code):
            issues.append(_t('mining.inner_review.do_not_apply_manual_softmax_at_the'))
        # 标签应为 int64 / long
        if not re.search(r"(int64|torch\.long|\.long\(\))", code):
            issues.append(_t('mining.inner_review.classification_labels_should_be_int_class_indices'))
    elif task_type == "regression":
        # 回归：MSE/MAE/SmoothL1 之一，输出维度 1
        if not re.search(r"(MSELoss|L1Loss|SmoothL1Loss)", code):
            issues.append(_t('mining.inner_review.regression_tasks_should_use_mseloss_l_loss'))
        if re.search(r"(CrossEntropyLoss|softmax)", code):
            issues.append(_t('mining.inner_review.regression_tasks_should_not_contain_crossentropyloss_softmax'))

    return issues


# ============================================================
# 训练逻辑完整性
# ============================================================

def _check_training_logic(code: str) -> list[str]:
    """检查训练三件套、train/eval 切换、保留最优权重、落盘。"""
    issues: list[str] = []

    for token, desc in [
        ("zero_grad", _t('mining.inner_review.missing_optimizer_zero_grad')),
        ("backward", _t('mining.inner_review.missing_loss_backward')),
        ("step", _t('mining.inner_review.missing_optimizer_step')),
    ]:
        if token not in code:
            issues.append(_t('mining.inner_review.training_loop', v1=desc))

    if "model.train()" not in code:
        issues.append(_t('mining.inner_review.missing_model_train_to_switch_to_training'))
    if "model.eval()" not in code:
        issues.append(_t('mining.inner_review.missing_model_eval_to_switch_to_validation'))

    # 保留 val 最优权重（best_state + deepcopy + load）
    if "deepcopy" not in code or "load_state_dict" not in code:
        issues.append(_t('mining.inner_review.missing_best_validation_weights_retention_copy_deepcopy'))

    # 落盘模型
    if "torch.save" not in code:
        issues.append(_t('mining.inner_review.missing_torch_save_to_save_the_model'))
    else:
        # 禁止整体 pickle 模型对象：torch.save(model, ...) 会 pickle 类，而模型类定义在
        # 沙箱 <stdin> 的 __main__，反序列化时找不到 → 运行时 PicklingError（静态拦下）。
        # 必须 torch.save(model.state_dict(), ...)。识别第一个位置参数是否为裸 model。
        for m in re.finditer(r"torch\.save\s*\(\s*([^,)]+)", code):
            first_arg = m.group(1).strip()
            # 允许 .state_dict() / best_state / 权重字典变量；拦裸的 model / self.model
            if re.fullmatch(r"(self\.)?model", first_arg):
                issues.append(
                    _t('mining.inner_review.torch_save_must_not_save_the_entire'))
                break

    # 指标应用 sklearn（不手写）
    if "sklearn.metrics" not in code and "from sklearn" not in code:
        issues.append(_t('mining.inner_review.use_sklearn_metrics_to_calculate_metrics_no'))

    issues.extend(_check_net_contract(code))
    return issues


def _check_net_contract(code: str) -> list[str]:
    """检查模型类是否遵守 `self.net = nn.Sequential(...)` 结构契约。

    为什么这是硬约束（见 ann_predict/README.md §四/§七）：模型类只存在于沙箱里那段
    生成脚本中，沙箱销毁后交付到本地的只有 state_dict。本地要靠【键名 net.N.weight
    + 权重形状】反演结构并重建网络才能推理。成员名叫 layers/model/fc 会让键名变成
    layers.0.weight，strict 加载失败（虽有位置重映射兜底，但那是兜底不是正道）。

    只在确实定义了 nn.Module 子类时才查 —— 避免对不含模型定义的预处理代码误报。
    """
    issues: list[str] = []
    if not re.search(r"class\s+\w+\s*\(\s*nn\.Module\s*\)", code):
        return issues     # 没定义模型类（如预处理代码），不适用本契约

    if not re.search(r"self\.net\s*=\s*nn\.Sequential", code):
        # 找出它实际用的成员名，把问题说具体（LLM 据此修得准）
        m = re.search(r"self\.(\w+)\s*=\s*nn\.Sequential", code)
        actual = f"self.{m.group(1)}" if m else _t('mining.inner_review.nn_sequential_was_not_detected')
        issues.append(
            _t('mining.inner_review.architecture_contract_violated_the_network_container_must', v1=actual))
    return issues


def header_const_names(config_header: str) -> set[str]:
    """配置头里定义的全部 UPPER_CASE 常量名（以配置头本身为准，ANN / sklearn 各自一套，不另维护清单）。"""
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)\s*=", config_header, flags=re.M))


def _check_header_reassign(code: str, names: set[str]) -> list[str]:
    """找出生成代码里给配置头常量重新赋值的地方（只看模块级，含 if/for/try 块；函数体内是局部变量，不算）。

    ★ 10-24 真机 adfeb5cf：随机森林 plan 覆写了两轮（max_depth / min_samples_leaf / max_features 都变了），
      指标却和第 0 轮一字不差，stdout 还打印出第 0 轮的 min_samples_leaf=2 —— 拼接顺序是
      配置头 + 预处理 + 训练，生成代码里只要抄一遍旧值，就把配置头的新值盖掉了，plan 覆写全部白做。
    """
    import ast
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []   # 语法错由 check_code 报

    hits: list[str] = []

    def _names_in(target) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            return [n for t in target.elts for n in _names_in(t)]
        if isinstance(target, ast.Starred):
            return _names_in(target.value)
        return []

    def _visit(nodes):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                targets = [node.target]
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                targets = [i.optional_vars for i in node.items if i.optional_vars is not None]
            for t in targets:
                hits.extend(_t('mining.inner_review.line', v1=n, v2=node.lineno) for n in _names_in(t) if n in names)
            for field in ("body", "orelse", "finalbody", "handlers"):
                _visit(getattr(node, field, None) or [])

    _visit(tree.body)
    if not hits:
        return []
    return [_t('mining.inner_review.configuration_header_constants_reassigned_the_system_generates', v1=', '.join(hits))]


def _check_categorical_encoded(code: str, categorical_features: list[str]) -> list[str]:
    """若有类别特征，检查是否做了编码（get_dummies/LabelEncoder/OneHot）。"""
    if not categorical_features:
        return []
    if re.search(r"(get_dummies|LabelEncoder|OneHotEncoder|OrdinalEncoder)", code):
        return []
    return [_t('mining.inner_review.categorical_features_exist_but_no_encoding_get', v1=categorical_features[:3])]


# ============================================================
# 节点工厂
# ============================================================

def create_inner_review_node():
    """返回内评审节点（确定性静态检查，不调 LLM）。

    节点签名：(state: dict) -> dict
    读取：preprocessing_code / training_code / training_plan / mining_insight /
          data_profile / code_retry
    写入：inner_review_passed / inner_review_issues / code_retry
    """
    def inner_review_node(state: dict) -> dict:
        writer = safe_stream_writer()
        plan: TrainingPlan = state.get("training_plan", {})
        insight = state.get("mining_insight", {})
        data_schema = state.get("data_profile", {})
        prep_code = state.get("preprocessing_code", "")
        train_code = state.get("training_code", "")
        code_retry = state.get("code_retry", 0)

        writer({"type": "progress", "message": _t('mining.inner_review.inner_review_checking_code_statically')})

        issues: list[str] = []
        if state.get("model_kind") == "catboost":
            from ..catboost_plan import TRAIN_CODE, check_fit_code
            legacy = train_code == TRAIN_CODE and not state.get("training_code_skill")
            issues = [] if legacy else check_fit_code(train_code, plan.get("task_type"))
            if prep_code:
                issues.append("CatBoost uses its shared feature preparation")
            if not train_code:
                issues = state.get("inner_review_issues") or issues
            return {"inner_review_passed": not issues, "inner_review_issues": issues,
                    "code_retry": code_retry + int(bool(issues))}
        # 合并两段代码整体查泄露/编码（预处理与训练可能分离）
        combined = (prep_code + "\n" + train_code).strip()
        if not combined:
            return {"inner_review_passed": False,
                    "inner_review_issues": [_t('mining.inner_review.no_code_to_review')],
                    "code_retry": code_retry + 1}

        # 1. 语法 + 危险调用（分别查两段）
        for label, c in [(_t('mining.inner_review.preprocessing'), prep_code), (_t('mining.inner_review.training'), train_code)]:
            if c:
                r = check_code(c, data_schema)
                if not r["valid"]:
                    issues.extend(_t('mining.inner_review.code', v1=label, v2=e) for e in r["errors"])

        # 1.5 配置头常量被重新赋值（分别查两段：前缀决定回哪个 codegen 重生成）
        from .train_codegen import config_header_for, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR
        _names = header_const_names(config_header_for(state, SANDBOX_DATA_PATH, SANDBOX_MODEL_DIR))
        for label, c in [(_t('mining.inner_review.preprocessing'), prep_code), (_t('mining.inner_review.training'), train_code)]:
            if c:
                issues.extend(_t('mining.inner_review.code', v1=label, v2=x) for x in _check_header_reassign(c, _names))

        # 2. 数据泄露（合并查）
        issues.extend(_t('mining.inner_review.leakage', v1=x) for x in _check_data_leakage(combined))
        # 3. 类别编码（合并查）
        issues.extend(_t('mining.inner_review.encoding', v1=x) for x in
                      _check_categorical_encoded(combined, insight.get("categorical_features", [])))
        from ..sk_models import is_sklearn, check_sklearn_training
        if is_sklearn(state.get("model_kind")):
            # 10-21：线性 / 随机森林 —— 估计器对不对、joblib 落盘、不在 val/test 上 fit、指标字段
            issues.extend(_t('mining.inner_review.model', v1=x) for x in check_sklearn_training(train_code or combined, plan))
        else:
            # 4. 损失↔输出↔标签（主要看训练代码，缺则看合并）
            issues.extend(_t('mining.inner_review.compatibility', v1=x) for x in _check_loss_output_match(train_code or combined, plan))
            # 5. 训练逻辑（看训练代码）
            issues.extend(_t('mining.inner_review.logic', v1=x) for x in _check_training_logic(train_code or combined))

        if not issues:
            logger.info("inner_review: 代码静态检查通过")
            writer({"type": "progress", "message": _t('mining.inner_review.inner_review_passed_code_check')})
            return {"inner_review_passed": True, "inner_review_issues": []}

        logger.warning(f"inner_review: 发现 {len(issues)} 个问题: {issues[:3]}")
        writer({"type": "error",
                "message": _t('mining.inner_review.inner_review_failed_issues', v1=len(issues), v2=issues[0][:80])})
        return {
            "inner_review_passed": False,
            "inner_review_issues": issues,
            "code_retry": code_retry + 1,
        }

    return inner_review_node
