"""预测子图自测 —— 验证外壳图的路由、interrupt、resume 与结果落盘。

跑法（仓库根）：
    .venv/Scripts/python.exe -m v3.ann_predict._graph_selftest

与另两个自测的分工：
- `_selftest.py`         推理内核（反演/重建/冒烟/校验/注册表打分）
- `agents/_deliver_selftest.py` 训练侧交付链接线
- 本文件                 外壳图：条件边路由、三种 interrupt 的 resume、结果表内容

重点验证 interrupt→resume 这条路 —— 它是 v3 里最容易写错的部分（跨节点暂停恢复），
而且 pick_model/invalid_input 都是新增的 kind。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import numpy as np

_PASS, _FAIL = [], []


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}")


def _setup_model(tmp: str, tid: str, target: str, num_cols: list[str],
                 cat_cols: list[str], metric: float = 0.85,
                 usability: str = "usable") -> dict:
    """造一个已登记的可预测模型（含真实 artifacts + 注册表条目）。"""
    from ._selftest import _make_artifacts
    from .registry import register_model

    d = os.path.join(tmp, "output", tid, "model")
    # 特征维度 = 数值列 + 类别列 one-hot 后的列数（这里每个类别列造 2 个取值）
    in_dim = len(num_cols) + len(cat_cols) * 2
    info = _make_artifacts(d, "multi_cls", [16, 8], True, 0.0, in_dim=in_dim)

    feature_cols = list(num_cols)
    for c in cat_cols:
        feature_cols += [f"{c}_甲", f"{c}_乙"]
    with open(os.path.join(d, "feature_cols.json"), "w", encoding="utf-8") as f:
        json.dump(feature_cols, f, ensure_ascii=False)

    m = json.load(open(os.path.join(d, "metrics.json"), encoding="utf-8"))
    m["val_metric_final"] = metric
    m["f1_macro"] = metric
    with open(os.path.join(d, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(m, f)

    # arch 落盘（模拟交付时 deliver_check 做的事）
    from .inference import derive_arch_from_file
    arch = derive_arch_from_file(os.path.join(d, "model.pth"),
                                activation="relu", task_type="multi_cls")
    with open(os.path.join(d, "model_arch.json"), "w", encoding="utf-8") as f:
        json.dump(arch, f, ensure_ascii=False)

    rec = register_model(
        thread_id=tid, task_type="multi_cls", target_column=target,
        raw_numeric=num_cols, raw_categorical=cat_cols, artifacts_dir=d,
        metrics=m, baseline_metrics={"linear": 0.7}, usability=usability,
        smoke_test_passed=True, feature_cols=feature_cols)
    return {"record": rec, "dir": d, "feature_cols": feature_cols}


def _make_input(path: str, num_cols: list[str], cat_cols: list[str],
                n: int = 12, cat_val: str = "甲",
                drop: str | None = None) -> None:
    """造一份新数据 xlsx（无目标列，模拟真实预测输入）。"""
    import pandas as pd
    rng = np.random.default_rng(7)
    data = {c: rng.normal(size=n) for c in num_cols}
    for c in cat_cols:
        data[c] = [cat_val] * n
    df = pd.DataFrame(data)
    if drop and drop in df.columns:
        df = df.drop(columns=[drop])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_excel(path, index=False)


def _run(agent, init: dict, tid: str):
    """跑子图，收集事件与中断。返回 (events, interrupt_payload, final_state)。"""
    config = {"configurable": {"thread_id": tid}}
    events, intr = [], None
    for chunk in agent.stream(init, config=config,
                              stream_mode=["updates", "custom"]):
        mode, data = chunk[0], chunk[1]
        if mode == "custom":
            events.append(data)
        elif mode == "updates" and isinstance(data, dict) and "__interrupt__" in data:
            t = data["__interrupt__"]
            intr = t[0].value if t else {}
    return events, intr, agent.get_state(config).values


def _resume(agent, value, tid: str):
    """对暂停的子图 resume，返回 (events, final_state)。"""
    from langgraph.types import Command
    config = {"configurable": {"thread_id": tid}}
    events = []
    for chunk in agent.stream(Command(resume=value), config=config,
                              stream_mode=["updates", "custom"]):
        if chunk[0] == "custom":
            events.append(chunk[1])
    return events, agent.get_state(config).values


def test_happy_path(tmp: str, agent) -> None:
    """自动选模型 → 校验通过 → 出结果表（无中断）。"""
    print("\n[1] 顺利路径（自动选模型、无中断）")
    num, cat = ["年龄", "月消费"], ["城市"]
    _setup_model(tmp, "happy1", "客户等级", num, cat)
    inp = os.path.join(tmp, "in_happy.xlsx")
    _make_input(inp, num, cat)

    events, intr, final = _run(agent, {
        "thread_id": "t_happy", "file_path": inp, "file_name": "in_happy.xlsx",
        "user_intent": "预测客户等级", "mentioned_target": "客户等级",
    }, "t_happy")

    _check("无中断", intr is None, str(intr))
    types = [e.get("type") for e in events]
    _check("发出 model_selected 事件", "model_selected" in types, str(types))
    _check("发出 input_validated 事件", "input_validated" in types, str(types))
    _check("发出 predict_done 事件", "predict_done" in types, str(types))
    _check("无错误", not final.get("predict_error"), final.get("predict_error", ""))

    path = final.get("result_path", "")
    _check("结果文件已生成", bool(path) and os.path.isfile(path), path)
    if path and os.path.isfile(path):
        import pandas as pd
        out = pd.read_excel(path)
        _check("结果表含预测列", "预测_客户等级" in out.columns, str(list(out.columns)))
        _check("结果表含置信度列", "预测置信度" in out.columns, str(list(out.columns)))
        _check("结果表行数与输入一致", len(out) == 12, f"{len(out)} 行")
        _check("预测值是中文标签（已反映射）",
               all(str(v).startswith("类别") for v in out["预测_客户等级"]),
               str(out["预测_客户等级"].unique()[:3]))


def test_no_model(tmp: str, agent) -> None:
    """注册表为空 → 终止并建议先训练（不应崩、不应空结果）。"""
    print("\n[2] 无可用模型 → 优雅终止")
    import v3.ann_predict.registry as reg
    saved_dir, saved_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "empty"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"
    try:
        inp = os.path.join(tmp, "in_none.xlsx")
        _make_input(inp, ["a", "b"], [])
        _, intr, final = _run(agent, {
            "thread_id": "t_none", "file_path": inp, "file_name": "in_none.xlsx",
        }, "t_none")
        _check("标记 no_model", final.get("no_model") is True, str(final.get("no_model")))
        _check("给出可操作的原因", "训练" in final.get("block_reason", ""),
               final.get("block_reason", ""))
        _check("未生成结果文件", not final.get("result_path"),
               final.get("result_path", ""))
    finally:
        reg.MODELS_DIR, reg.REGISTRY_FILE = saved_dir, saved_file


def test_pick_model_interrupt(tmp: str, agent) -> None:
    """两个同样匹配的模型 → interrupt 让用户挑 → resume 后用选中的那个。"""
    print("\n[3] 多候选 → pick_model 中断 + resume")
    num, cat = ["身高", "体重"], ["性别"]
    # 两个模型：同样的输入列、同样的目标列、指标接近 → margin 不足，必须问用户
    _setup_model(tmp, "twin1", "体型", num, cat, metric=0.82)
    _setup_model(tmp, "twin2", "体型", num, cat, metric=0.83)
    inp = os.path.join(tmp, "in_twin.xlsx")
    _make_input(inp, num, cat)

    _, intr, _ = _run(agent, {
        "thread_id": "t_twin", "file_path": inp, "file_name": "in_twin.xlsx",
        "mentioned_target": "体型",
    }, "t_twin")

    _check("触发中断", intr is not None, "未中断")
    if intr:
        _check("kind=pick_model", intr.get("kind") == "pick_model", str(intr.get("kind")))
        opts = intr.get("options") or []
        _check("给出多个候选供选择", len(opts) >= 2, str(opts))
        _check("候选带可读说明",
               all(o.get("detail") for o in opts), str(opts))

        target_id = "ann_twin1"   # 故意选【指标较低】的那个，验证真的按用户选择走
        events, final = _resume(agent, {"action": "pick", "model_id": target_id},
                               "t_twin")
        _check("resume 后用了用户选的模型",
               (final.get("selected_model") or {}).get("model_id") == target_id,
               str((final.get("selected_model") or {}).get("model_id")))
        _check("resume 后跑完出结果",
               bool(final.get("result_path"))
               and os.path.isfile(final["result_path"]),
               final.get("result_path", "") or final.get("predict_error", ""))
        _check("resume 后发出 predict_done",
               "predict_done" in [e.get("type") for e in events],
               str([e.get("type") for e in events]))


def test_invalid_input_interrupt(tmp: str, agent) -> None:
    """未见类别 100% → hard → interrupt；分别验 force 与 retry 两条分支。"""
    print("\n[4] 校验硬错误 → invalid_input 中断（force / retry 两分支）")
    num, cat = ["工龄", "绩效"], ["部门"]
    _setup_model(tmp, "badin1", "职级", num, cat)

    # 新数据的类别取值训练时没见过（训练时是 甲/乙）→ 未见类别 100% → hard
    inp = os.path.join(tmp, "in_bad.xlsx")
    _make_input(inp, num, cat, cat_val="丙")

    _, intr, _ = _run(agent, {
        "thread_id": "t_force", "file_path": inp, "file_name": "in_bad.xlsx",
        "mentioned_target": "职级",
    }, "t_force")
    _check("触发中断", intr is not None, "未中断")
    if intr:
        _check("kind=invalid_input", intr.get("kind") == "invalid_input",
               str(intr.get("kind")))
        _check("问题说明里点出未见类别",
               "没见过" in intr.get("question", ""), intr.get("question", "")[:150])

        # ---- 分支 A：强行继续 ----
        events, final = _resume(agent, {"action": "force"}, "t_force")
        _check("force → 仍然产出结果", bool(final.get("result_path")),
               final.get("predict_error", ""))
        _check("force → 标记 force_predict", final.get("force_predict") is True, "")
        if final.get("result_path") and os.path.isfile(final["result_path"]):
            import pandas as pd
            out = pd.read_excel(final["result_path"])
            _check("force → 结果表留痕（备注列写明已知问题仍继续）",
                   "数据校验备注" in out.columns
                   and "仍继续预测" in str(out["数据校验备注"].iloc[0]),
                   str(list(out.columns)))

        # ---- 分支 B：换文件（新 thread 重跑同样场景）----
        _, intr2, _ = _run(agent, {
            "thread_id": "t_retry", "file_path": inp, "file_name": "in_bad.xlsx",
            "mentioned_target": "职级",
        }, "t_retry")
        if intr2:
            _, final2 = _resume(agent, {"action": "retry"}, "t_retry")
            _check("retry → 不产出结果", not final2.get("result_path"),
                   final2.get("result_path", ""))
            _check("retry → 给出取消说明", "取消" in final2.get("predict_error", ""),
                   final2.get("predict_error", ""))


def test_missing_column(tmp: str, agent) -> None:
    """新数据缺必需列 → 该模型 score 归零 → 说明缺哪列，不硬着头皮预测。"""
    print("\n[5] 缺必需列 → 明确告知缺哪列")
    num, cat = ["长度", "宽度", "高度"], []
    _setup_model(tmp, "miss1", "体积等级", num, cat)
    inp = os.path.join(tmp, "in_miss.xlsx")
    _make_input(inp, num, cat, drop="高度")     # 故意少一列

    _, intr, final = _run(agent, {
        "thread_id": "t_miss", "file_path": inp, "file_name": "in_miss.xlsx",
        "mentioned_target": "体积等级",
    }, "t_miss")
    _check("不产出结果", not final.get("result_path"), final.get("result_path", ""))
    reason = final.get("block_reason", "") or final.get("predict_error", "")
    _check("说明里点出缺失的列名", "高度" in reason, reason[:200])


def test_event_contract(tmp: str, agent) -> None:
    """事件字段契约 —— 同名事件在不同代码路径上的字段必须一致。

    前端按固定字段读（`data.metrics.f1_macro`），某条路径少发一个键就会取到
    undefined 并抛错。实测就踩过：model_selected 有三处发出点，"用户显式指定模型"
    那处漏了 metrics/column_overlap。
    这里用两条不同路径（自动选 / 显式指定）各跑一次，比对字段集合。
    """
    print("\n[7] 事件字段契约（同名事件跨路径字段一致）")
    num, cat = ["密度", "硬度"], []
    _setup_model(tmp, "evt1", "等级", num, cat)
    inp = os.path.join(tmp, "in_evt.xlsx")
    _make_input(inp, num, cat)

    # 路径 A：自动选模型
    ev_auto, _, _ = _run(agent, {
        "thread_id": "t_evt_a", "file_path": inp, "file_name": "in_evt.xlsx",
        "mentioned_target": "等级",
    }, "t_evt_a")
    # 路径 B：显式指定 model_id
    ev_exp, _, _ = _run(agent, {
        "thread_id": "t_evt_b", "file_path": inp, "file_name": "in_evt.xlsx",
        "model_id": "ann_evt1",
    }, "t_evt_b")

    def fields(events, etype):
        for e in events:
            if e.get("type") == etype:
                return set(e.keys()) - {"type"}
        return None

    fa, fb = fields(ev_auto, "model_selected"), fields(ev_exp, "model_selected")
    _check("两条路径都发出 model_selected", fa is not None and fb is not None,
           f"auto={fa}, explicit={fb}")
    if fa and fb:
        _check("model_selected 字段跨路径一致", fa == fb,
               f"自动选={sorted(fa)} vs 显式指定={sorted(fb)}，"
               f"差异={sorted(fa ^ fb)}")
        # 文档承诺的字段必须都在（前端按这些读）
        promised = {"model_id", "target_column", "metrics", "column_overlap", "reason"}
        _check("model_selected 含对接文档承诺的全部字段",
               promised <= fa, f"缺 {sorted(promised - fa)}")

    for etype, promised in [
        ("input_validated", {"ok", "n_rows", "hard_count", "warn_count", "issues"}),
        ("predict_done", {"n_rows", "result_path", "model_id", "task",
                          "distribution", "warnings", "note"}),
    ]:
        f = fields(ev_auto, etype)
        _check(f"{etype} 含对接文档承诺的全部字段",
               f is not None and promised <= f,
               f"实际={sorted(f) if f else None}，"
               f"缺={sorted(promised - f) if f else '事件未发出'}")


def test_explicit_model_id(tmp: str, agent) -> None:
    """显式指定 model_id → 跳过打分直接用（供前端模型列表直选 / POST /predict）。"""
    print("\n[6] 显式指定 model_id → 跳过打分")
    num, cat = ["面积", "房龄"], []
    _setup_model(tmp, "exp1", "房价档", num, cat)
    _setup_model(tmp, "exp2", "房价档", num, cat)
    inp = os.path.join(tmp, "in_exp.xlsx")
    _make_input(inp, num, cat)

    _, intr, final = _run(agent, {
        "thread_id": "t_exp", "file_path": inp, "file_name": "in_exp.xlsx",
        "model_id": "ann_exp2",
    }, "t_exp")
    _check("不中断（已显式指定，无需再问）", intr is None, str(intr))
    _check("用的正是指定的模型",
           (final.get("selected_model") or {}).get("model_id") == "ann_exp2",
           str((final.get("selected_model") or {}).get("model_id")))
    _check("产出结果", bool(final.get("result_path")),
           final.get("predict_error", ""))

    # 指定一个不存在的 model_id → 优雅报错
    _, _, final2 = _run(agent, {
        "thread_id": "t_exp_bad", "file_path": inp, "file_name": "in_exp.xlsx",
        "model_id": "ann_nonexistent",
    }, "t_exp_bad")
    _check("指定不存在的模型 → 优雅报错",
           final2.get("no_model") is True and "找不到" in final2.get("block_reason", ""),
           final2.get("block_reason", ""))


def main() -> int:
    print("=" * 66)
    print("预测子图自测（外壳图路由 + interrupt/resume + 结果落盘）")
    print("=" * 66)

    tmp = tempfile.mkdtemp(prefix="predict_graph_selftest_")
    import v3.ann_predict.registry as reg
    saved_dir, saved_file = reg.MODELS_DIR, reg.REGISTRY_FILE
    reg.MODELS_DIR = Path(tmp) / "memory" / "models"
    reg.REGISTRY_FILE = reg.MODELS_DIR / "registry.json"

    # 结果落盘用相对路径 output/{tid}/predict，切 cwd 到 tmp 避免污染真实 output/
    cwd = os.getcwd()
    os.chdir(tmp)
    try:
        from .graph.predict_graph import create_predict_agent
        agent = create_predict_agent()
        test_happy_path(tmp, agent)
        test_no_model(tmp, agent)
        test_pick_model_interrupt(tmp, agent)
        test_invalid_input_interrupt(tmp, agent)
        test_missing_column(tmp, agent)
        test_explicit_model_id(tmp, agent)
        test_event_contract(tmp, agent)
    finally:
        os.chdir(cwd)
        reg.MODELS_DIR, reg.REGISTRY_FILE = saved_dir, saved_file
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 66)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 66)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
