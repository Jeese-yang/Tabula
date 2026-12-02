"""skill_fix 节点 —— 内评审后的 skill 模板修复（决策B，见 分级优化设计.txt §10）。

【重定位】此节点不再做常规优化（决策A 已把超参/结构优化融进 optimize_dispatch 的 plan
覆写，不重写代码）。它只在【代码反复执行失败、疑似 skill 模板本身有 bug】时触发一次：
- 触发点：after_train_router 里 code_retry 超限（同样的错误重生成多次仍崩），且本次还没
  修过 skill（skill_fixed 标志）。这强烈暗示不是随机的代码生成问题，而是 skill 模板对
  某类数据存在缺陷。
- 输入：train_error（沙箱执行的真实 traceback）——有明确失败信号，对齐分析侧 skill_upgrade
  的哲学（有具体失败才修、带着失败信息修）。
- 动作：拿 traceback 定位并修复 skill 模板的 bug，产【本次专用变体】
  （ann_classification → ann_classification_v2，带 upgraded_from 血缘），不污染共享 skill。
- 频率低=优点：原生 skill 已验证跑通，只有暴露模板级 bug（某类列/数据没处理）才触发。

复用分析侧 skill_gen_agent 的版本命名/注册机制（_next_version_name/_register_skill），
ANN skill 格式与 viz 不同（非 plotly 占位符），故用轻量校验（章节 + ASCII + state_dict）。
"""
from __future__ import annotations

from v3.infra.i18n import t
from v3.infra.skill_contracts import missing_sections, localize_headings
from v3.ann_agents.prompts import load_prompt

import os
from datetime import datetime
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from .._util import safe_stream_writer


_FIX_SYSTEM = load_prompt('skill_rewrite', 'system')

_FIX_USER = load_prompt('skill_rewrite', 'user')


# 会导致 Python SyntaxError: invalid character 的常见非 ASCII 符号（LLM 爱在代码/注释里
# 夹带箭头、破折号）。skill 变体的代码块含这些字符 → 拒绝，让下游 train_codegen 不被污染。
_DANGEROUS_UNICODE = ("→", "⇒", "←", "↔", "⇐", "—", "–", "…", "％", "＝",
                      "、", "，", "。", "；", "：", "（", "）", "《", "》", "「", "」")


# 危险 Unicode → ASCII 直接替换表（箭头/破折号/中文标点）。无条件替换，不看能否解析——
# 这些字符即使在注释/字符串里能被 Python 接受，也会被 train_codegen 复制进真实代码行致崩。
_UNICODE_FIX = {"→": "->", "⇒": "=>", "←": "<-", "↔": "<->", "⇐": "<=",
                "—": "-", "–": "-", "…": "...", "％": "%", "＝": "=",
                "、": ",", "，": ",", "。": ".", "；": ";", "：": ":",
                "（": "(", "）": ")", "《": "<", "》": ">", "「": '"', "」": '"',
                "÷": "/", "×": "*", "≥": ">=", "≤": "<=", "≠": "!=", "≈": "==",
                "∗": "*", "−": "-", "²": "**2", "³": "**3"}


def _sanitize_code_blocks(content: str) -> str:
    """把 ```python 代码块里的危险 Unicode 符号无条件 ASCII 化。

    只动代码块，正文说明里的箭头/破折号不碰（不影响运行）。从源头净化变体，
    避免 train_codegen 引用脏模板后再生成脏训练代码。
    """
    import re

    def _fix(m):
        code = m.group(1)
        for bad, good in _UNICODE_FIX.items():
            code = code.replace(bad, good)
        return "```python\n" + code + "```"

    return re.sub(r"```python\n(.*?)```", _fix, content, flags=re.DOTALL)


# 10-21：线性 / 随机森林的修复提示补充。_FIX_SYSTEM 是按 ANN 写的（torch 训练循环铁律），
# sklearn 模型用它会被要求"保留 zero_grad / backward"，所以按模型换掉那一段。
_SKLEARN_FIX_NOTE = load_prompt('skill_rewrite', 'sklearn')


def _lightweight_validate(content: str, sklearn_model: bool = False) -> list[str]:
    """skill 变体的轻量校验：必要章节 + 有 python 参考案例 + 代码块无危险 Unicode。
    sklearn_model=True（10-21）：查 joblib 落盘、不得用 torch。"""
    import re
    errors = []
    for sec in missing_sections(content, ("description", "examples", "constraints", "output")):
        errors.append(t('analysis.skill_gen.missing_required_section', v1=sec))
    code_blocks = re.findall(r"```python\n(.*?)```", content, flags=re.DOTALL)
    if not code_blocks:
        errors.append(t('mining.skill_rewrite.missing_a_python_reference_example_code_block'))
    else:
        code = "\n".join(code_blocks)
        bad = [c for c in _DANGEROUS_UNICODE if c in code]
        if bad:
            errors.append(t('mining.skill_rewrite.the_reference_code_block_contains_dangerous_non', v1=bad))
        # 拦整体 pickle 保存（torch.save(model,...) → 沙箱 PicklingError），必须 state_dict
        if re.search(r"torch\.save\s*\(\s*(self\.)?model\s*,", code):
            errors.append(t('mining.skill_rewrite.the_reference_example_pickles_the_entire_model'))
        if sklearn_model:
            if "joblib.dump" not in code:
                errors.append(t('mining.skill_rewrite.sklearn_models_must_be_saved_to_model'))
            if re.search(r"^\s*import torch|^\s*from torch", code, flags=re.M):
                errors.append(t('mining.skill_rewrite.sklearn_model_skills_must_not_import_torch'))
    return errors


def create_skill_fix_node(base_url: str, api_key: str, model: str = "gpt-4.1"):
    """返回 skill_fix 节点（决策B：traceback 驱动的 skill 模板修复，产 run-scoped 变体）。

    节点签名：(state: dict) -> dict
    读取：selected_skills / task_type / train_error(traceback) / training_code / thread_id
    写入：selected_skills（把原 ann_* 换成修复变体名）/ skill_fixed=True（防重复修复）/
          清训练态（training_code/code_retry/train_error）让下游用新变体重训
    副作用：写修复变体 .md 到 skills/generated/ + 注册到 _registry.json

    失败兜底：任何环节失败 → 只标 skill_fixed=True（不换 skill），退化为"转外评审兜底"，
    不阻断流程。
    """
    llm = ChatOpenAI(base_url=base_url, api_key=api_key, model=model, temperature=0.2)

    def skill_fix_node(state: dict) -> dict:
        writer = safe_stream_writer()
        skills = list(state.get("selected_skills") or [])
        from ..ml_models import pick_train_skill
        base_skill = pick_train_skill(skills, state.get("model_kind"), state.get("task_type"))

        traceback_txt = (state.get("train_error") or t('mining.skill_rewrite.no_traceback'))[:2000]
        train_code = (state.get("training_code") or "")[:3000]
        thread_id = state.get("thread_id", "unknown")

        writer({"type": "progress",
                "message": t('mining.skill_rewrite.code_repeatedly_failed_attempting_to_fix_the', v1=base_skill)})

        # 无论成败都标记 skill_fixed，防止无限循环（只修一次）
        base_updates = {"skill_fixed": True}
        try:
            from ...agents.skill_gen_agent import _next_version_name, _register_skill, GENERATED_DIR
            from ...agents.skill_loader import load_skill_from_md
            from ...agents.memory_agent import get_lessons_for_stage

            new_name = _next_version_name(base_skill)
            original = load_skill_from_md(base_skill)
            lessons_list = []
            try:
                # profile → "同一份表优先"；intent="mining" 只读训练侧的桶
                # （2026-09-13 治串味：别的子系统/别份数据的教训会被当本份的注入）
                lessons_list = get_lessons_for_stage(
                    base_skill, limit=5,
                    profile=state.get("data_profile") or None, intent="mining",
                    # 用户原话 → 检索层第③级"相似意图"（2026-09-14）
                    # ★ 2026-09-15 改喂 user_raw（原话），理由同 skill_select。
                    user_intent=state.get("user_raw", "") or "",
                    # 教训 wiki T10：wiki 下按 train_codegen 决策点、只取本 skill 的模式；classic 不读
                    decision_point="train_codegen", state=state, scope_skill=True) or []
            except Exception:
                pass
            lessons_text = "\n".join(f"- {l}" for l in lessons_list) or t('analysis.skill_gen.no_past_lessons')

            from ..sk_models import is_sklearn
            _sk = is_sklearn(state.get("model_kind"))
            catboost = state.get("model_kind") == "catboost"
            system = (load_prompt('skill_rewrite', 'catboost') if catboost
                      else _FIX_SYSTEM + (_SKLEARN_FIX_NOTE if _sk else ""))
            resp = llm.invoke([
                SystemMessage(content=system),
                HumanMessage(content=(load_prompt('skill_rewrite', 'catboost_user') if catboost else _FIX_USER).format(
                    base_skill=base_skill, original_content=original[:8000],
                    traceback=traceback_txt, train_code=train_code, lessons=lessons_text,
                )),
            ])
            draft = resp.content.strip()
            for fence in ("```markdown", "```md", "```"):
                if draft.startswith(fence):
                    draft = draft[len(fence):].strip()
            if draft.endswith("```"):
                draft = draft[:-3].strip()

            # 净化代码块危险 Unicode，再校验（同旧逻辑，防脏模板）
            draft = localize_headings(_sanitize_code_blocks(draft))
            errors = _lightweight_validate(draft, sklearn_model=_sk)
            if catboost and not errors:
                import re
                from ..catboost_plan import check_fit_code
                example = re.search(r"```python\n(.*?)```", draft, re.DOTALL).group(1)
                errors.extend(check_fit_code(example, state.get("task_type")))
            if errors:
                logger.warning(f"skill_fix: 修复变体校验失败 {errors[:2]}，转交付评审兜底")
                writer({"type": "progress", "message": t('mining.skill_rewrite.skill_fix_failed_validation_falling_back_to')})
                return base_updates

            date_str = datetime.now().strftime("%Y-%m-%d")
            short_id = str(thread_id)[:8]
            gen_dir = Path(GENERATED_DIR) / f"{date_str}_{short_id}"
            os.makedirs(gen_dir, exist_ok=True)
            file_path = gen_dir / f"{new_name}.md"
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(draft)
            _register_skill(new_name, f"generated/{date_str}_{short_id}/{new_name}.md",
                            base_skill=base_skill)

            new_skills = [new_name if s == base_skill else s for s in skills]
            logger.info(f"skill_fix: {base_skill} → {new_name}（修复变体，基于 traceback）")
            writer({"type": "skill_upgraded", "base": base_skill, "variant": new_name,
                    "message": t('mining.skill_rewrite.training_skill_fixed_as_variant_regenerating_code', v1=new_name)})
            # 换新变体 + 清训练态，让 train_codegen 用修复后的 skill 重新生成
            return {**base_updates, "selected_skills": new_skills,
                    "training_code": "", "code_retry": 0, "train_error": None,
                    "inner_review_issues": []}

        except Exception as e:  # noqa: BLE001 — 修复失败不阻断，转外评审兜底
            logger.warning(f"skill_fix: 失败，转交付评审兜底: {e}")
            writer({"type": "progress", "message": t('mining.skill_rewrite.skill_fix_failed_falling_back_to_outer')})
            return base_updates

    return skill_fix_node
