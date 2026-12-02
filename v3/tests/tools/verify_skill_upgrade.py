"""确定性验证 skill 升级路径（upgrade 模式）—— 不依赖真机评审恰好判不合格。

【为什么需要这个工具（2026-08-21）】
"教训 → skill 重写 → 落盘登记"这条回路，五轮整机真机里**只走通过 1 次**
（8067dba3，而那次被校验器自身的 bug 挡死）。其余各轮评审分别判了
ui_design / analysis / 直接通过 —— 都是**正确的**判断，不该为了验收去硬改路由：
  · 硬路由会掩盖真实缺陷（如某轮真问题是"报告漏了对 chart_04 的分析"，
    硬转 skill 就永远修不到它）；
  · 硬路由跑出的"升级成功"也证明不了正常链路能走到那里，验收会变成假的。
所以改用直接调子图的方式：一两次 LLM 调用，确定性地把这四件事验完 ——
  ① SkillGenState 的 _plan 是否真进了 gen_node（P0-2 的真机验证）
  ② 生成的 .md 能否通过 _validate_skill_md（校验器修复的真机验证）
  ③ skills/generated/<日期>_<thread>/ 下是否真的落盘
  ④ _registry.json 是否登记、且带 upgraded_from 血缘
失败时把 LLM 实际写出的草稿存到 generated/_verify_rejected/ ——
子图 give_up 分支不落盘，没有这个就只能靠猜。

用法：
    python -m v3.tests.tools.verify_skill_upgrade                 # 默认升级 viz_trend
    python -m v3.tests.tools.verify_skill_upgrade viz_category    # 指定基座
⚠ 会产生真实 LLM 调用费用；会向 skills/generated/ 与 _registry.json 写入。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

_PASS = 0
_FAIL = 0


def _ck(name: str, ok: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  — {detail}" if detail else ""))
    if ok:
        _PASS += 1
    else:
        _FAIL += 1


def main() -> int:
    base_skill = sys.argv[1] if len(sys.argv) > 1 else "viz_trend"
    base_url = os.getenv("BASE_URL", "")
    api_key = os.getenv("API_KEY", "")
    model = os.getenv("MODEL_NAME", "")
    if not (base_url and api_key and model):
        print("缺少 BASE_URL / API_KEY / MODEL_NAME（.env），无法跑真实调用")
        return 2

    from v3.agents.skill_gen_agent import (
        GENERATED_DIR,
        REGISTRY_FILE,
        SkillGenState,
        _validate_skill_md,
        create_skill_gen_subgraph,
    )

    print(f"=== 验证 skill 升级路径：{base_skill} → {base_skill}_vN ===")
    print(f"    model={model}\n")

    # 前置：_plan 必须在 schema 里（P0-2）。不在的话后面全白跑 —— 先断言再花钱。
    _ck("P0-2 前置：SkillGenState 声明了 _plan",
        "_plan" in SkillGenState.__annotations__)

    # 前置：基座自己要能过校验（否则 upgrade 产出必然也过不了，见元测试）
    _base_md = Path(__file__).resolve().parents[2] / "skills" / f"{base_skill}.md"
    if not _base_md.exists():
        _ck(f"基座 {base_skill}.md 存在", False, str(_base_md))
        return 1
    _ck("前置：基座自身通过 _validate_skill_md",
        not _validate_skill_md(_base_md.read_text(encoding="utf-8"), base_skill))

    # 记录调用前的注册表与目录状态，用于事后 diff
    _before_skills = set()
    if REGISTRY_FILE.exists():
        _before_skills = set(json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
                             .get("skills", {}).keys())

    # 真实评审意见（取自真机日志，不自己编 —— 手编的意见与真实分布有差异）
    suggestion = (
        "chart_05 和 chart_06 因极端异常值导致可视化效果极差（数据分布被压缩至不可见），"
        "应在参考案例中加入对极端值的分位裁剪或对数轴处理，并在约束条件里写明"
        "遇到长尾分布时的处理方式。"
    )

    subgraph = create_skill_gen_subgraph(base_url, api_key, model)
    thread_id = "verifyupg"
    try:
        result = subgraph.invoke({
            "trigger_source": "upgrade",
            "chart_spec": None,
            "data_profile": {"columns": [
                {"name": "订单日期", "dtype": "datetime64[ns]", "null_rate": 0.0},
                {"name": "销售额", "dtype": "float64", "null_rate": 0.0},
                {"name": "利润", "dtype": "float64", "null_rate": 0.0},
            ]},
            "existing_skills": [],
            "memory_context": [],
            "thread_id": thread_id,
            "base_skill": base_skill,
            "upgrade_suggestion": suggestion,
            "retry_count": 0,
        })
    except Exception as e:  # noqa: BLE001
        _ck("子图调用未抛异常", False, repr(e)[:200])
        return 1

    skill_name = result.get("skill_name", "")
    draft = result.get("skill_draft", "") or result.get("skill_content", "")
    registered = result.get("registered", False)

    _ck("① 产出了变体名（_vN 递增）",
        bool(skill_name) and skill_name != base_skill and "_v" in skill_name,
        f"skill_name={skill_name!r}")
    _ck("② LLM 真的生成了内容", len(draft) > 500, f"{len(draft)} 字符")

    errs = _validate_skill_md(draft, skill_name) if draft else ["无草稿"]
    _ck("③ 生成的 .md 通过校验器（校验器修复的真机验证）",
        not errs, "通过" if not errs else f"{errs}")

    # 校验没过：把草稿存下来，否则 give_up 分支不落盘、无从排查
    if errs and draft:
        rej_dir = GENERATED_DIR / "_verify_rejected"
        rej_dir.mkdir(parents=True, exist_ok=True)
        rej = rej_dir / f"{skill_name or base_skill}.md"
        rej.write_text(draft, encoding="utf-8")
        print(f"    ↳ 未通过的草稿已存到 {rej}（子图 give_up 不落盘，故此处补存）")

    _ck("④ registered=True（落盘 + 注册成功）", bool(registered),
        f"registered={registered}")

    # 落盘文件与注册表血缘
    hits = list(GENERATED_DIR.glob(f"*{thread_id[:8]}*/{skill_name}.md")) if skill_name else []
    _ck("⑤ generated/ 下确实有文件", bool(hits),
        str(hits[0]) if hits else "未找到")

    if REGISTRY_FILE.exists():
        reg = json.loads(REGISTRY_FILE.read_text(encoding="utf-8")).get("skills", {})
        entry = reg.get(skill_name, {})
        _ck("⑥ _registry.json 已登记该变体", bool(entry),
            f"keys={list(entry.keys())}" if entry else f"新增={set(reg) - _before_skills}")
        _ck("⑦ 血缘 upgraded_from 指向基座",
            entry.get("upgraded_from") == base_skill,
            f"upgraded_from={entry.get('upgraded_from')!r}")
    else:
        _ck("⑥ _registry.json 存在", False)

    print(f"\n结果: {_PASS} PASS / {_FAIL} FAIL")
    if _FAIL:
        print("提示：③ 失败时看上面存下的草稿；② 失败多为上游 LLM 故障，重试即可。")
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
