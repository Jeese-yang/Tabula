"""多模型训练验证（10-21，docs_开发日志/10.21多模型训练设计.md）—— 不调 LLM、不建沙箱。

  M0 目录搬迁：skills/ml/ 下按名字能找到、ANN 行为不变、写基座的代码不借别人的根目录
  M1 model_select：点名 / 规则推荐 / 不合理点名照用户来 / 不支持的模型 / 图里接线
运行：PYTHONUTF8=1 ./.venv/Scripts/python.exe -m v3.tests.ann_agents.verify_models
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

_passed, _failed = 0, 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1; print(f"  PASS  {name}")
    else:
        _failed += 1; print(f"  FAIL  {name}  {detail}")


# ==================== M0 ====================
print("== M0 目录搬迁 ==")
from v3.agents.skill_loader import builtin_skill_path, load_skill_from_md, SKILL_DIR

for name, sub in [("ml_preprocessing", "_shared"), ("ann_classification", "ann"),
                  ("ann_regression", "ann"), ("ml_optimization", "ann")]:
    p = builtin_skill_path(name)
    check(f"{name} 在 skills/ml/{sub}/", p is not None and p.parent.name == sub, str(p))
    check(f"{name} 能按名字加载且有代码块", "```python" in load_skill_from_md(name)
          or name == "ml_optimization")
    check(f"{name} 顶层不再有副本（避免两份各改各的）", not (SKILL_DIR / f"{name}.md").exists())
check("viz 基座仍按平铺找到", builtin_skill_path("viz_trend") == SKILL_DIR / "viz_trend.md")
check("不存在的 skill 返回 None", builtin_skill_path("no_such_skill_xyz") is None)

from v3.ann_agents import ml_models as MM
MM.reload()
check("ANN 元数据可读", "ann" in MM.model_kinds())
ann = MM.get_model_meta("ann")
check("ANN tasks 映射与改造前一致", ann["tasks"] == {"binary_cls": "ann_classification",
                                               "multi_cls": "ann_classification",
                                               "regression": "ann_regression"})
from v3.ann_agents.agents.optimize_dispatch import _PLAN_ACTIONS
check("ANN plan_actions = optimize_dispatch._PLAN_ACTIONS", set(ann["plan_actions"]) == _PLAN_ACTIONS)
check("未知 kind 退回 ANN", MM.get_model_meta("xgb")["kind"] == "ann")
check("缺省 kind = ANN", MM.get_model_meta(None)["kind"] == "ann")
check("未知 task_type 按分类（原缺省）", MM.train_skill_for(None, "weird") == "ann_classification")
check("root_skill 去变体后缀", MM.root_skill("ann_classification_v3") == "ann_classification")
check("变体也认作训练 skill", MM.is_train_skill("ann_regression_v2"))
check("预处理 / 优化 skill 不算训练 skill",
      not MM.is_train_skill("ml_preprocessing") and not MM.is_train_skill("ml_optimization"))
check("pick_train_skill 优先 selected 里的变体",
      MM.pick_train_skill(["ml_preprocessing", "ann_regression_v2", "ml_optimization"], "ann", "regression")
      == "ann_regression_v2")
check("pick_train_skill 没有就给根名", MM.pick_train_skill([], None, "regression") == "ann_regression")

from v3.ann_agents.agents.skill_select import select_ml_skills
check("skill_select 输出与改造前一致（分类+预处理）",
      select_ml_skills({"task_type": "multi_cls", "needs_preprocessing": True})
      == ["ml_preprocessing", "ann_classification", "ml_optimization"])
check("skill_select 输出与改造前一致（回归）",
      select_ml_skills({"task_type": "regression"}) == ["ann_regression", "ml_optimization"])

# 坏 yaml 不拖垮：临时 skills 目录里放一个坏文件
from v3.ann_agents import ml_models as _mm_mod
_tmp = Path(tempfile.mkdtemp(prefix="mlmeta_"))
try:
    (_tmp / "ml" / "ann").mkdir(parents=True)
    shutil.copy(SKILL_DIR / "ml" / "ann" / "model.yaml", _tmp / "ml" / "ann" / "model.yaml")
    (_tmp / "ml" / "broken").mkdir()
    (_tmp / "ml" / "broken" / "model.yaml").write_text("kind: broken\ntasks: [oops", encoding="utf-8")
    (_tmp / "ml" / "notasks").mkdir()
    (_tmp / "ml" / "notasks" / "model.yaml").write_text("kind: notasks\n", encoding="utf-8")
    _orig = _mm_mod.get_base_dir
    _mm_mod.get_base_dir = lambda: _tmp
    MM.reload()
    check("坏 yaml / 缺 tasks 被跳过，ANN 照常", MM.model_kinds() == ["ann"], MM.model_kinds())
finally:
    _mm_mod.get_base_dir = _orig
    MM.reload()
    shutil.rmtree(_tmp, ignore_errors=True)

# ★ 写基座的代码必须以自己的 SKILLS_DIR 为根（10-21 真出过事：借了 skill_loader 的根，verify 写进了生产基座）
from v3.tools import skill_merge as SM
_tmp = Path(tempfile.mkdtemp(prefix="merge_root_"))
_o = SM.SKILLS_DIR
try:
    SM.SKILLS_DIR = _tmp
    check("skill_merge 基座路径跟着 SKILLS_DIR 走（viz）",
          SM._base_path("viz_category").parent == _tmp)
    (_tmp / "ml" / "ann").mkdir(parents=True)
    (_tmp / "ml" / "ann" / "ann_regression.md").write_text("x", encoding="utf-8")
    check("skill_merge 基座路径能找到 ml/ 子目录（跟着 SKILLS_DIR）",
          SM._base_path("ann_regression") == _tmp / "ml" / "ann" / "ann_regression.md")
    check("快照和基座同目录", SM.snapshot_path("ann_regression").parent == _tmp / "ml" / "ann")
finally:
    SM.SKILLS_DIR = _o
    shutil.rmtree(_tmp, ignore_errors=True)


# ==================== M1 ====================
print("\n== M1 model_select ==")
from v3.ann_agents.agents.model_select import decide, ann_min_rows, create_model_select_node

ALL = ["ann", "linear", "random_forest"]
os.environ.pop("MODEL_ANN_MIN_ROWS", None)
check("MODEL_ANN_MIN_ROWS 默认 5000", ann_min_rows() == 5000)

d = decide("帮我训练个模型预测销售额", 800, "regression", ALL)
check("没点名 + 小数据 → 随机森林", d["model_kind"] == "random_forest" and not d["named_by_user"], d)
d = decide("帮我训练个模型预测销售额", 20000, "regression", ALL)
check("没点名 + 大数据 → ANN", d["model_kind"] == "ann", d)
d = decide("想知道哪些因素影响销售额多大", 20000, "regression", ALL)
check("说了'哪些因素/影响多大' → 线性", d["model_kind"] == "linear", d)
d = decide("训练模型", 800, "regression", ["ann"])
check("推荐的随机森林没上线 → 退回 ANN", d["model_kind"] == "ann", d)

d = decide("用随机森林预测是否流失", 30000, "binary_cls", ALL)
check("点名随机森林 → 照用", d["model_kind"] == "random_forest" and d["named_by_user"], d)
check("点名与推荐不同 → 说明里带推荐", "推荐" in d["note"] and "按你的选择" in d["note"], d["note"])
d = decide("用神经网络预测", 300, "regression", ALL)
check("小数据点名 ANN → 不做闸，照用 ANN", d["model_kind"] == "ann", d)
check("…并说明推荐随机森林", "随机森林" in d["note"], d["note"])
d = decide("用线性回归判断客户会不会流失", 3000, "binary_cls", ALL)
check("线性回归做分类 → linear 家族（训练时按任务对上逻辑回归）", d["model_kind"] == "linear", d)
check("…说明改用逻辑回归", "逻辑回归" in d["note"], d["note"])
d = decide("用逻辑回归预测房价", 3000, "regression", ALL)
check("逻辑回归做回归 → 说明改用线性回归", d["model_kind"] == "linear" and "线性回归" in d["note"], d["note"])
d = decide("用随机森林", 800, "regression", ["ann"])
check("点名的模型还没上线 → 说明后用推荐的", d["model_kind"] == "ann" and "还没上线" in d["note"], d)
d = decide("用xgboost训练", 800, "regression", ALL)
check("不支持的模型 → 说明后按推荐", d["model_kind"] == "random_forest" and "暂不支持" in d["note"], d)
check("英文缩写整词匹配（perf 不命中 rf）", decide("performance 预测", 800, "regression", ALL)["named_by_user"] is False)
check("RF 大写紧邻汉字也认", decide("用RF预测", 20000, "regression", ALL)["model_kind"] == "random_forest"
      and decide("用RF预测", 20000, "regression", ALL)["named_by_user"] is True)
check("ANN 紧邻汉字也认", decide("用ANN预测", 500, "binary_cls", ALL)["model_kind"] == "ann"
      and decide("用ANN预测", 500, "binary_cls", ALL)["named_by_user"] is True)
check("每种结果都有说明文字", all(decide(m, r, "regression", ALL)["note"]
                              for m in ("", "用ann", "用xgboost") for r in (10, 10**6)))

# 节点：发 think + model_kind_selected，写 model_kind
events = []
import v3.ann_agents.agents.model_select as _ms
_ms.safe_stream_writer = lambda: events.append
import v3.infra.streaming as _st
_st.random.uniform = lambda *_a: 0.0      # 打字机不等
node = create_model_select_node()
out = asyncio.run(node({"user_raw": "用随机森林预测", "data_profile": {"row_count": 100},
                        "mining_insight": {"task_type": "regression"}}))
_mk_now = set(MM.model_kinds())
_expect = "random_forest" if "random_forest" in _mk_now else "ann"
check("节点写 model_kind", out.get("model_kind") == _expect, out)
check("节点发 model_kind_selected", any(e.get("type") == "model_kind_selected" for e in events))
check("训练侧不发预测侧的 model_selected（同名不同字段）",
      not any(e.get("type") == "model_selected" for e in events))
check("节点发 think(stage=model_select)", any(e.get("type") == "think" and e.get("stage") == "model_select"
                                              for e in events))

# 图接线
from v3.ann_agents.graph import create_ann_trainer_agent
g = create_ann_trainer_agent(base_url="http://fake", api_key="fake", daytona_api_key="fake").get_graph()
edges = {(e.source, e.target) for e in g.edges}
check("confirm_target → model_select", ("confirm_target", "model_select") in edges)
check("model_select → mining_planning", ("model_select", "mining_planning") in edges)
check("confirm_target 不再直连 mining_planning", ("confirm_target", "mining_planning") not in edges)

import v3.main as _main  # noqa: E402  只为读白名单
check("model_kind_selected 进 SSE 白名单", "model_kind_selected" in _main._MINING_SSE_EVENTS)
from v3.infra.settings_schema import SETTINGS  # noqa: E402
check("MODEL_ANN_MIN_ROWS 进配置中心清单", any(getattr(s, "key", None) == "MODEL_ANN_MIN_ROWS"
                                             or (isinstance(s, dict) and s.get("key") == "MODEL_ANN_MIN_ROWS")
                                             for s in SETTINGS))

check("model_select 清掉上次的 sandbox_dead", out.get("sandbox_dead") is False)


# ==================== 10-22 真机问题：沙箱卡死 / 大模型文件取不回 ====================
print("\n== 沙箱卡死 / 大文件取回 ==")
from v3.ann_agents.agents import sandbox_train as STN
from v3.infra.sandbox import CodeResult


class _FakeMgr:
    """模拟 10-22 真机：stdout 中转大文件超时后，解释器对后续 run_code 一律无输出。"""
    def __init__(self, files: dict, stuck=False, has_fs=True):
        self.files, self.stuck, self.calls = files, stuck, []
        if not has_fs:
            self.download_file = None

    def download_file(self, path, timeout=300):
        self.calls.append(("fs", path))
        return self.files.get(path)

    def run_code(self, code, timeout=60, truncate_stdout=True):
        self.calls.append(("run", code[:30]))
        if self.stuck:
            return CodeResult(stdout="", stderr="执行超时（60秒），可能存在死循环", success=False)
        if "import sklearn" in code or "import torch" in code:
            return CodeResult(stdout="DEPS_OK", stderr="", success=True)
        return CodeResult(stdout="", stderr="", success=True)


big = b"x" * (40 * 1024 * 1024)
m = _FakeMgr({"/m/model.joblib": big})
check("大文件走文件接口取回（不经过解释器 stdout）",
      STN._fetch_file_b64(m, "/m/model.joblib") == big and m.calls == [("fs", "/m/model.joblib")])
check("文件不存在 → None", STN._fetch_file_b64(m, "/m/nope") is None)

try:
    STN._ensure_torch(_FakeMgr({}, stuck=True))
    check("解释器无输出 → 报'沙箱没响应'（不当成缺依赖去 pip）", False)
except STN.SandboxUnresponsive:
    check("解释器无输出 → 报'沙箱没响应'（不当成缺依赖去 pip）", True)
check("依赖正常 → True", STN._ensure_torch(_FakeMgr({})) is True)

# 节点：卡死 → sandbox_dead，不加 code_retry（不进代码重试）
node = STN.create_sandbox_train_node(_FakeMgr({}, stuck=True))
STN.get_stream_writer = lambda: (lambda *_a, **_k: None)
out = node({"thread_id": "t_dead", "model_kind": "random_forest", "code_retry": 0,
            "training_plan": {"task_type": "regression", "model_kind": "random_forest"},
            "mining_insight": {}, "training_code": "x=1"})
check("沙箱卡死 → sandbox_dead=True 且不计 code_retry",
      out.get("sandbox_dead") is True and "code_retry" not in out, str(out))

# 路由：sandbox_dead → 直接交付（memory），不回 codegen、不修 skill
g = create_ann_trainer_agent(base_url="http://fake", api_key="fake", daytona_api_key="fake").get_graph()
edges = {(e.source, e.target) for e in g.edges}
check("sandbox_train → memory（沙箱不可用时直接交付）", ("sandbox_train", "memory") in edges)
from v3.ann_agents.graph import trainer_graph as TG
import inspect
src = inspect.getsource(TG.create_ann_trainer_agent)
_tr = src[src.index("def after_train_router"):src.index("def after_outer_review_router")]
check("after_train_router 先判 sandbox_dead 再判 code_retry",
      0 <= _tr.find('state.get("sandbox_dead")') < _tr.find("max_code_retry"))

# 训练成功但模型文件取不回 → sandbox_dead（不能带着"有指标没模型"进评审）
import json as _json
_files = {f"{STN._SANDBOX_MODEL_DIR}/metrics.json": _json.dumps({"r2": 0.8, "val_metric_final": 0.8}).encode()}
# 节点把产物写到 output/<thread_id>/model（相对仓库根），测完删掉；不 chdir（日志也用相对路径）
_tmpd = os.path.join("output", "t_nomodel_verify")
try:
    node2 = STN.create_sandbox_train_node(_FakeMgr(_files))
    out2 = node2({"thread_id": "t_nomodel_verify", "model_kind": "random_forest", "code_retry": 0,
                  "training_plan": {"task_type": "regression", "model_kind": "random_forest"},
                  "mining_insight": {}, "training_code": "x=1"})
finally:
    shutil.rmtree(_tmpd, ignore_errors=True)
check("metrics 有、模型文件没取回 → sandbox_dead", out2.get("sandbox_dead") is True, str(out2)[:200])

# 随机森林 skill 压缩落盘；内评审不因注释里提到 torch 误报
from v3.agents.skill_loader import load_skill_from_md
check("随机森林 skill 用 compress 落盘",
      all("compress=3" in load_skill_from_md(n) for n in ("rf_regression", "rf_classification")))
from v3.ann_agents.sk_models import check_sklearn_training
_code = load_skill_from_md("rf_regression").split("```python\n")[1].split("```")[0]
check("注释里提到 torch 不误报", not check_sklearn_training(
    _code + "\n# 注意：这里不用 torch\n", {"model_kind": "random_forest", "task_type": "regression"}))
check("真 import torch 仍报", any("torch" in i for i in check_sklearn_training(
    "import torch\n" + _code, {"model_kind": "random_forest", "task_type": "regression"})))

# 报告标题不再写死 ANN
from v3.ann_agents.agents.mining_memory import _title_label
check("报告标题：随机森林", _title_label({"model_kind": "random_forest"}) == "随机森林")
check("报告标题：ANN 照旧", _title_label({}) == "ANN ")

# ==================== 10-24 真机：生成代码重定义配置头常量 → plan 覆写不生效 ====================
print("\n== 配置头常量不许被生成代码覆盖 ==")
from v3.ann_agents.agents.inner_review import (create_inner_review_node, header_const_names,
                                               _check_header_reassign)
from v3.ann_agents.agents.train_codegen import config_header_for
from v3.ann_agents.sk_models import apply_sklearn_directive, build_sklearn_plan

_ins = {"task_type": "binary_cls", "target_column": "是否流失", "n_samples": 360,
        "numeric_features": ["年龄"], "categorical_features": ["学历"]}
_p0 = build_sklearn_plan("random_forest", _ins)
_st_rf = {"model_kind": "random_forest", "training_plan": _p0, "mining_insight": _ins}
_names = header_const_names(config_header_for(_st_rf, "d", "o"))
check("常量名取自配置头（含 RF 超参）", {"MIN_SAMPLES_LEAF", "MAX_DEPTH", "N_ESTIMATORS"} <= _names, str(_names))

# 真机那种写法：模块级抄一遍旧值
_bad = "import numpy as np\nMAX_DEPTH = None\nMIN_SAMPLES_LEAF = 2\nX = 1\n"
_iss = _check_header_reassign(_bad, _names)
check("模块级重赋值被拦", _iss and "MIN_SAMPLES_LEAF" in _iss[0] and "MAX_DEPTH" in _iss[0], str(_iss))
check("if 块里、元组解包也拦",
      _check_header_reassign("if True:\n    C, ALPHA = 1.0, 0.0\n", {"C", "ALPHA"}) != [])
check("增量赋值也拦", _check_header_reassign("N_ESTIMATORS += 100\n", _names) != [])
check("函数体内的同名局部变量不拦",
      _check_header_reassign("def f():\n    MAX_DEPTH = 3\n    return MAX_DEPTH\n", _names) == [])
check("只引用不拦", _check_header_reassign("m = dict(max_depth=MAX_DEPTH, n=N_ESTIMATORS)\n", _names) == [])
check("小写同名不拦", _check_header_reassign("max_depth = MAX_DEPTH\n", _names) == [])
check("语法错不在这里报（交给 check_code）", _check_header_reassign("x = (\n", _names) == [])

# 所有 skill 参考代码本身不能触发（否则正常生成的代码也会被打回）
_HDR_ALL = header_const_names(config_header_for(_st_rf, "d", "o")) | header_const_names(
    config_header_for({"training_plan": {"task_type": "binary_cls", "hidden_layers": [8], "activation": "relu",
                                         "loss_function": "cross_entropy", "optimizer": "adam",
                                         "learning_rate": 1e-3, "batch_size": 32, "num_epochs": 1,
                                         "weight_init": "kaiming"}, "mining_insight": _ins}, "d", "o"))
for _sk in ("ml_preprocessing", "ann_classification", "ann_regression", "rf_classification",
            "rf_regression", "linear_classification", "linear_regression"):
    _md = load_skill_from_md(_sk)
    _blocks = [b.split("```")[0] for b in _md.split("```python\n")[1:]]
    check(f"{_sk} 参考代码不重赋值配置头常量",
          all(_check_header_reassign(b, _HDR_ALL) == [] for b in _blocks))

# 节点级：预处理里抄旧值 → 打回且标 [预处理代码]（路由据此回 preprocessing_codegen 重生成）
_p1 = apply_sklearn_directive(_p0, ["add_regularization", "reduce_capacity"])
_rf_code = load_skill_from_md("rf_classification").split("```python\n")[1].split("```")[0]
_out = create_inner_review_node()({
    **_st_rf, "training_plan": _p1,
    "preprocessing_code": "X_train = X_val = X_test = y_train = y_val = y_test = None\nMIN_SAMPLES_LEAF = 2\n",
    "training_code": _rf_code, "data_profile": {}, "code_retry": 0})
check("内评审：预处理抄旧超参被打回", _out["inner_review_passed"] is False)
check("内评审：问题带 [预处理代码] 前缀",
      any(i.startswith("[预处理代码]") and "MIN_SAMPLES_LEAF" in i for i in _out["inner_review_issues"]),
      str(_out["inner_review_issues"]))

# ==================== 10-25 真机小问题 ====================
# 线性回归报告不列分类专用的 C；逻辑回归不列回归专用的 alpha；随机森林照旧
from v3.ann_agents.agents.mining_memory import _config_lines
_lr = "".join(_config_lines(build_sklearn_plan("linear", {"task_type": "regression", "n_samples": 500})))
check("线性回归报告：有 alpha 无 C", "alpha=" in _lr and "C=" not in _lr, _lr)
_lc = "".join(_config_lines(build_sklearn_plan("linear", {"task_type": "binary_cls", "n_samples": 500})))
check("逻辑回归报告：有 C 无 alpha", "C=" in _lc and "alpha=" not in _lc, _lc)
_rfl = "".join(_config_lines(_p0))
check("随机森林报告参数不变", "n_estimators=200" in _rfl and "min_samples_leaf=" in _rfl, _rfl)

# 未达标教训：方向按诊断给（欠拟合不能再写"更强正则"）
import inspect
from v3.ann_agents.agents import mining_memory as _MMEM
_src_mm = inspect.getsource(_MMEM)
import ast as _ast
from v3.infra.i18n import t as _translate
_next_node = next(n.value for n in _ast.walk(_ast.parse(_src_mm))
                  if isinstance(n, _ast.Assign)
                  and any(isinstance(target, _ast.Name) and target.id == "_NEXT" for target in n.targets))
_next_directions = {_ast.literal_eval(key): _translate(_ast.literal_eval(value.args[0]))
                    for key, value in zip(_next_node.keys, _next_node.values)}
check("未达标教训：欠拟合不再建议加正则",
      _next_directions["underfit"] == "下次可优先尝试增加容量或做特征工程，不要再加正则"
      and "下次可优先尝试更强正则/调整容量" not in _next_directions.values())

# 没有可用动作直接升级：日志 / 播报说清是"没有可调动作"而不是"停滞"
from v3.ann_agents.agents.optimize_dispatch import create_optimize_dispatch_node as _mk_od
_ev: list = []
import v3.ann_agents.agents.optimize_dispatch as _OD
_orig_w = _OD.safe_stream_writer
_OD.safe_stream_writer = lambda: _ev.append
try:
    _lp = build_sklearn_plan("linear", {"task_type": "regression", "n_samples": 500})
    _o = _mk_od()({"training_plan": _lp, "model_kind": "linear", "optimize_iteration": 0, "global_iteration": 0,
                   "train_metrics": {"val_metric_final": 0.34, "train_metric_final": 0.44, "r2": 0.34,
                                     "task_type": "regression"},
                   "optimize_directive": {"recommended_actions": ["add_capacity"]}, "model_artifacts": {}})
finally:
    _OD.safe_stream_writer = _orig_w
check("线性欠拟合仍直接升级特征工程（流程不变）", _o.get("retrain_target") == "preprocessing_codegen")
check("播报说的是'没有可调的超参'而非'优化到顶'",
      any("没有可调的超参" in str(e.get("message", "")) for e in _ev)
      and not any("优化到顶" in str(e.get("message", "")) for e in _ev), str(_ev))

# ==================== 10-26 真机：极度不平衡（是否退货 482:18）sklearn 诊断不出 ====================
print("\n== sklearn 不平衡诊断 ==")
from v3.ann_agents.sk_models import imbalance_signal, rule_diagnose as _sk_diag
_m_real = {"confusion_matrix": [[97, 0], [4, 0]], "train_metric_final": 1.0, "val_metric_final": 0.4899}
_d = _sk_diag(_m_real, "random_forest", {"class_weight": None})
check("真机混淆矩阵 → imbalance + balance_data", _d[0] == "imbalance" and _d[2] == ["balance_data"], str(_d))
check("线性同样判出", _sk_diag(_m_real, "linear", {"class_weight": None})[0] == "imbalance")
check("已开 balanced 不再给 balance_data（不空转）",
      "balance_data" not in _sk_diag(_m_real, "random_forest", {"class_weight": "balanced"})[2])
check("已开 balanced 且过拟合 → 正则方向",
      _sk_diag(_m_real, "random_forest", {"class_weight": "balanced"})[2] == ["add_regularization", "reduce_capacity"])
check("平衡数据照旧按 train/val 判（不误报）",
      _sk_diag({"confusion_matrix": [[20, 19], [15, 19]], "train_metric_final": 1.0, "val_metric_final": 0.53},
               "random_forest")[0] == "overfit")
check("不平衡但少数类认得出不报", imbalance_signal({"confusion_matrix": [[90, 7], [1, 3]]}) is None)
check("回归没有混淆矩阵不报", imbalance_signal({"r2": 0.3}) is None)
check("坏数据不崩", imbalance_signal({"confusion_matrix": [[0, 0], [0, 0]]}) is None
      and imbalance_signal({"confusion_matrix": "x"}) is None)
check("多分类：某小类全错也判", imbalance_signal({"confusion_matrix": [[50, 1, 0], [2, 40, 0], [3, 2, 0]]}) is not None)
check("动作在 RF / 线性白名单里（不会被过滤成空直接升级）",
      all("balance_data" in MM.get_model_meta(k)["plan_actions"] for k in ("random_forest", "linear")))

# 优化分派真的把 class_weight 打开
_od_out = _mk_od()({"training_plan": dict(_p0), "model_kind": "random_forest", "optimize_iteration": 0,
                    "global_iteration": 0, "train_metrics": {**_m_real, "f1_macro": 0.4899, "task_type": "binary_cls"},
                    "optimize_directive": {"recommended_actions": ["balance_data"]}, "model_artifacts": {}})
check("优化分派：class_weight None→balanced", _od_out["training_plan"].get("class_weight") == "balanced",
      str(_od_out.get("training_plan")))

# 报告建议：不平衡时说数据问题，不再建议换模型；其它不可用情况照旧推荐换模型
from v3.ann_agents.agents.mining_memory import _fallback_suggestion
_s_imb = _fallback_suggestion(_p0, "unusable", _m_real)
check("不可用 + 不平衡：建议补数据、不建议换模型", "补充" in _s_imb and "重新训练" not in _s_imb, _s_imb)
_s_other = _fallback_suggestion(_p0, "unusable", {"confusion_matrix": [[20, 19], [15, 19]]})
check("不可用 + 平衡：照旧推荐换模型", "重新训练" in _s_other, _s_other)
check("不传 metrics 照旧（ANN 老调用不受影响）", "重新训练" in _fallback_suggestion(_p0, "unusable"))

# ANN 不走这条：outer_review 只在 is_sklearn 分支调用 sk 的 rule_diagnose
_src_or = inspect.getsource(__import__("v3.ann_agents.agents.outer_review", fromlist=["x"]))
check("ANN 诊断路径未改（sk 诊断只在 is_sklearn 分支）",
      'if is_sklearn(state.get("model_kind")) or state.get("model_kind") == "catboost":' in _src_or
      and "_diagnose(\n                vision_llm" in _src_or)

# 兜底：强制放行时，沙箱脚本里训练代码之前要再放一遍本轮配置头 → 执行到训练时取到的是新值
import inspect
from v3.ann_agents.agents import sandbox_train as _ST
_src = inspect.getsource(_ST)
check("沙箱拼接：训练代码前重放配置头", "prep_code, (\"\\n\" + config_header" in _src)
_hdr1 = config_header_for({**_st_rf, "training_plan": _p1}, "d", "o")
_ns: dict = {}
exec(_hdr1.split("\n", 2)[2] + "\n" + "MIN_SAMPLES_LEAF = 2\n" + "\n" + _hdr1.split("\n", 2)[2], _ns)
check("重放后取到本轮 plan 的值", _ns["MIN_SAMPLES_LEAF"] == _p1["min_samples_leaf"] != 2,
      f"{_ns['MIN_SAMPLES_LEAF']} vs {_p1['min_samples_leaf']}")

# ==================== 11-08 真机：文件接口超时 + 文件 >4MB → 分块中转 ====================
print("\n== 大文件分块中转 ==")
import contextlib as _cl
import io as _io
import os as _os
import tempfile as _tf


class _ExecMgr:
    """文件接口恒超时；run_code 在本机真的执行（/tmp/ 映射到临时目录），模拟沙箱解释器。"""
    def __init__(self, tmpdir, corrupt=False):
        self.tmp, self.corrupt, self.runs = tmpdir.replace("\\", "/") + "/", corrupt, 0

    def download_file(self, path, timeout=300):
        raise TimeoutError(f"下载 {path} 超时（{timeout}s）")

    def run_code(self, code, timeout=60, truncate_stdout=True):
        self.runs += 1
        buf = _io.StringIO()
        with _cl.redirect_stdout(buf):
            exec(code.replace("/tmp/", self.tmp), {})
        out = buf.getvalue()
        if self.corrupt and out.startswith("GZ"):
            out = out.rsplit(" ", 1)[0] + " 0" * 1 + "\n"   # 篡改 md5 → 校验必须拦下
        return CodeResult(stdout=out, stderr="", success=True)


_td = _tf.mkdtemp(prefix="vm_chunk_")
try:
    _big = _os.urandom(3 * 1024 * 1024) + b"\0" * (5 * 1024 * 1024)   # 8 MB，> 4 MB 上限
    _src = _os.path.join(_td, "model.joblib").replace("\\", "/")
    open(_src, "wb").write(_big)
    _m = _ExecMgr(_td)
    _got = STN._fetch_file_b64(_m, _src)
    check("★ 文件接口超时 + >4MB → 分块中转取回，字节完全一致", _got == _big,
          f"{None if _got is None else len(_got)}")
    check("分块：每次 run_code 只传 ≤1MB 原始字节（多次调用）", _m.runs >= 3, f"runs={_m.runs}")
    check("校验不一致 → None（不交付坏模型）", STN._fetch_file_b64(_ExecMgr(_td, corrupt=True), _src) is None)
    _small = _os.path.join(_td, "m.json").replace("\\", "/")
    open(_small, "wb").write(b'{"a": 1}')
    check("小文件仍走单次 stdout 中转", STN._fetch_file_b64(_ExecMgr(_td), _small) == b'{"a": 1}')
    check("不存在 → None", STN._fetch_file_b64(_ExecMgr(_td), _td.replace("\\", "/") + "/nope") is None)
finally:
    import shutil as _sh
    _sh.rmtree(_td, ignore_errors=True)

print("=" * 40)
print(f"结果: {_passed} PASS / {_failed} FAIL")
raise SystemExit(1 if _failed else 0)
