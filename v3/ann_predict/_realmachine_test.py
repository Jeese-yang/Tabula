"""真机端到端验证 —— 走真实沙箱训练，再用产出的模型做预测。

跑法（仓库根，需 .env 里有 DAYTONA_API_KEY / API_KEY）：
    .venv/Scripts/python.exe -m v3.ann_predict._realmachine_test

与 _e2e_selftest 的区别（这是它验不到的部分）：
  _e2e_selftest 在【本地】exec skill 代码，绕过了沙箱。
  本文件走【真实 Daytona 沙箱】：建箱 → 装 torch → 上传 xlsx → LLM 生成代码 →
  沙箱内执行 → 取回产物 → 交付验证 → 注册 → 本地预测。

所以它专门覆盖本地测不到的三处风险：
  1. split_data.npz / leakage_rank.json 能不能在沙箱里产出并被【取回本地】
     （_ARTIFACT_FILES 的改动只有真机能验）
  2. LLM 生成的代码是否遵守 self.net / ACTIVATION 契约（本地用的是 skill 原文，
     真机是 LLM 按 skill 重写的版本 —— 这才是线上实际跑的代码）
  3. 整条 mining 图的接线（deliver_check 挂在 mining_memory 里是否真被调用）

配置策略：阈值放低、轮数压小，让首轮即达标直奔交付 —— 本测试要验的是【交付链】，
不是优化循环（那已由 verify_m1~m5 覆盖）。

耗时约 3~8 分钟（建箱 + 装 torch 占大头），会产生真实 API 调用与沙箱费用。
"""
from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv

_CLS_DATA = os.path.join("v3", "docs_开发日志", "test_classification.xlsx")
_PASS, _FAIL = [], []


def _check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        _PASS.append(name)
        print(f"  [PASS] {name}", flush=True)
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  [FAIL] {name} — {detail}", flush=True)


async def main() -> int:
    load_dotenv()
    print("=" * 70)
    print("真机端到端验证：真实沙箱训练 → 交付验证 → 注册 → 本地预测")
    print("=" * 70)

    if not os.getenv("DAYTONA_API_KEY"):
        print("[SKIP] 缺 DAYTONA_API_KEY，无法建沙箱")
        return 0
    if not os.path.isfile(_CLS_DATA):
        print(f"[SKIP] 缺测试数据 {_CLS_DATA}")
        return 0

    # ---- 让流程走最短路径：首轮达标即交付 ----
    os.environ["MINING_PASS_THRESHOLD"] = "0.30"   # 放低，首轮必过 → 直奔交付
    os.environ["DEFAULT_NUM_EPOCHS"] = "30"        # 压小轮数，省沙箱时间
    os.environ["MAX_OPTIMIZE_ITERATION"] = "1"     # 万一没过也只优化一轮
    os.environ["TRAIN_TIMEOUT"] = "900"

    from loguru import logger
    logger.remove()
    logger.add(sys.stderr, level="WARNING")        # 只看警告/错误，别被 INFO 淹没

    from langchain_core.messages import HumanMessage
    from v3.graph.ann_subagent import create_ann_trainer_agent
    from v3.infra.data_profiler import profile_excel

    agent = create_ann_trainer_agent(
        base_url=os.getenv("BASE_URL"), api_key=os.getenv("API_KEY"),
        model=os.getenv("MODEL_NAME", "gpt-4.1"),
        daytona_api_key=os.getenv("DAYTONA_API_KEY", ""),
        vision_base_url=os.getenv("VISION_BASE_URL", ""),
        vision_api_key=os.getenv("VISION_API_KEY", ""),
        vision_model_name=os.getenv("VISION_MODEL_NAME", ""),
    )

    tid = "realtest_cls"
    profile = profile_excel(_CLS_DATA)
    init = {
        "messages": [HumanMessage(content="训练一个模型预测是否高价值订单")],
        "file_path": _CLS_DATA, "file_name": os.path.basename(_CLS_DATA),
        "user_intent": "预测是否高价值订单",
        "target_column": "是否高价值订单",
        "target_user_specified": True,      # 跳过 confirm_target 中断（非本测试重点）
        "thread_id": tid, "data_profile": profile, "sandbox_id": "",
    }

    print("\n[1] 真实沙箱训练（建箱+装torch+训练，约 3~8 分钟）")
    config = {"configurable": {"thread_id": tid}}
    milestones: list[str] = []
    try:
        # 必须用 astream：mining_insight 等节点是 async-only（同步 stream 会抛
        # "No synchronous function provided"）。这也是线上 /route 走的那条路。
        async for chunk in agent.astream(init, config=config,
                                        stream_mode=["updates", "custom"]):
            mode, data = chunk[0], chunk[1]
            if mode == "custom" and isinstance(data, dict):
                t = data.get("type", "")
                if t in ("insight_done", "planning_done", "code_done", "train_done",
                         "final_review", "optimize", "memory_done", "blocked",
                         "leakage_guard", "leakage_warning"):
                    milestones.append(t)
                    extra = ""
                    if t == "train_done":
                        m = data.get("metrics", {})
                        extra = f" f1={m.get('f1_macro')} r2={m.get('r2')}"
                    if t == "memory_done":
                        extra = (f" inference_ok={data.get('inference_ok')}"
                                 f" model_id={data.get('model_id')!r}")
                    if t in ("blocked", "leakage_warning"):
                        extra = f" {data.get('message', '')[:80]}"
                    print(f"    · {t}{extra}", flush=True)
                elif t == "error":
                    print(f"    !! error: {data.get('message','')[:200]}", flush=True)
    except Exception as e:  # noqa: BLE001
        _check("训练流程跑通", False, f"{type(e).__name__}: {e}")
        return _report()

    _check("训练流程跑完（有 memory_done）", "memory_done" in milestones,
           f"里程碑={milestones}")

    final = agent.get_state(config).values
    checks = final.get("delivery_checks") or {}
    artifacts = final.get("model_artifacts") or {}

    print("\n[2] 沙箱产物取回（本地测不到的部分）")
    model_dir = os.path.join("output", tid, "model")
    for fn in ("model.pth", "scaler.pkl", "feature_cols.json", "metrics.json",
               "split_data.npz", "model_arch.json"):
        p = os.path.join(model_dir, fn)
        _check(f"取回 {fn}", os.path.isfile(p), f"不存在: {p}")
    _check("split_data.npz 已进 artifacts（备份链依赖它）",
           bool(artifacts.get("split_data_path")), str(sorted(artifacts.keys())))
    _check("model_def_path 不再为空（历史空洞）",
           bool(artifacts.get("model_def_path")),
           f"model_def_path={artifacts.get('model_def_path')!r}")

    print("\n[3] LLM 生成的代码是否遵守契约（真机才验得到）")
    code = final.get("training_code", "")
    _check("生成代码用 self.net = nn.Sequential",
           "self.net" in code and "nn.Sequential" in code,
           "未找到契约写法（会导致交付模型无法本地重建）")
    _check("生成代码引用 ACTIVATION 常量（非写死 ReLU）",
           "ACTIVATION" in code,
           "写死激活会造成 plan 与权重不一致 → 预测静默错误")
    import torch
    sd = torch.load(os.path.join(model_dir, "model.pth"), map_location="cpu",
                    weights_only=True)
    _check("state_dict 键名符合 net.N.* 契约",
           all(k.startswith("net.") for k in sd), str(list(sd.keys())[:4]))

    print("\n[4] 交付前验证（deliver_check 是否真被 mining 图调用）")
    _check("delivery_checks 已写入 state", bool(checks),
           "mining_memory 没调 run_delivery_checks？")
    arch = checks.get("arch")
    _check("arch 已反演", arch is not None, str(checks.get("smoke")))
    smoke = checks.get("smoke") or {}
    _check("冒烟测试通过（本地重算指标==训练记录）", smoke.get("passed") is True,
           smoke.get("reason", ""))
    _check("strict 加载（无需位置重映射）", smoke.get("load_strict") is True,
           f"remapped={smoke.get('remapped')}")
    base = checks.get("baseline") or {}
    _check("基线对比有结果", base.get("linear") is not None, str(base))
    if base.get("note"):
        print(f"    基线结论: {base['note'][:120]}")
    rec = checks.get("registered")
    _check("已登记进注册表", rec is not None,
           f"usability={final.get('usability')} smoke={smoke.get('passed')}")

    print("\n[5] 用真机产出的模型做预测")
    if rec is None:
        _check("预测", False, "模型未登记，跳过")
        return _report()
    import pandas as pd
    from v3.ann_predict.inference import load_bundle, predict
    from v3.ann_predict.registry import list_models, match_models, pick_best
    from v3.ann_predict.validate import validate_input

    _check("注册表能查到它",
           any(m["model_id"] == rec["model_id"] for m in list_models()), "")

    new_df = pd.read_excel(_CLS_DATA).drop(columns=["是否高价值订单"]).head(40)
    cands = match_models(list(new_df.columns), mentioned_target="是否高价值订单")
    best, why = pick_best(cands)
    _check("自动选模型选中了它",
           best is not None and best["record"]["model_id"] == rec["model_id"], why)

    v = validate_input(new_df, rec)
    _check("新数据校验通过", v["ok"],
           str([i["message"] for i in v["issues"] if i["level"] == "hard"]))

    bundle = load_bundle(rec["artifacts_dir"],
                         activation=(arch or {}).get("activation", "relu"),
                         task_type=rec["task_type"])
    result = predict(new_df, bundle, rec)
    _check("预测出结果", len(result["values"]) == 40, f"{len(result['values'])} 行")
    _check("标签已反映射", result["labels"] is not None, "")
    if result["labels"]:
        print(f"    预测样例: {result['labels'][:5]}")
        print(f"    置信度范围: {result['confidence'].min():.3f}~"
              f"{result['confidence'].max():.3f}")

    return _report()


def _report() -> int:
    print("\n" + "=" * 70)
    print(f"结果：{len(_PASS)} PASS / {len(_FAIL)} FAIL")
    if _FAIL:
        print("\n失败项：")
        for f in _FAIL:
            print(f"  - {f}")
    print("=" * 70)
    return 1 if _FAIL else 0


if __name__ == "__main__":
    import asyncio
    raise SystemExit(asyncio.run(main()))
