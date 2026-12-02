"""视觉评审智能体 — 使用多模态 LLM 分析截图质量并提供修复指令"""

import json
import re
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from .i18n import t
from .prompts import load_prompt


def create_visual_reviewer(
    vision_base_url: str,
    vision_api_key: str,
    vision_model: str,
) -> ChatOpenAI:
    """创建视觉评审 LLM 实例（需支持 vision/多模态）"""
    # ★ 不设 max_tokens（2026-09-26）：输出上限交给模型服务商自己的默认值。
    #   2026-08-20 曾因 max_tokens=1000 把 qwen3.6-flash 的思考预算吃光
    #   （reasoning_tokens=1000, text_tokens=1, content=''），于是抬到 4000。
    #   但这个数是我们自己封的，不是官网限制；推理模型的思考和正文共用这一笔，
    #   2026-09-25 viz_chart_06 又在 4000 上被截成空串（reasoning_tokens=4000,
    #   text_tokens=1, finish_reason=length）。再抬一个数只是换个位置再截一次。
    #   langchain 的 max_tokens 默认 None，不传就不进请求体，由百炼按模型默认上限放行。
    return ChatOpenAI(
        base_url=vision_base_url,
        api_key=vision_api_key,
        model=vision_model,
        temperature=0.1,
        timeout=180,
    )


def static_chart_precheck(streamlit_code: dict, expected_count: int = 4) -> dict | None:
    """零成本静态预检：统计所有 viz_* 段中 st.plotly_chart 出现次数。

    缺图直接返回 fail 结果，调用方据此跳过多模态 LLM。
    返回 None 表示通过静态层、需要继续走多模态评审。
    """
    pattern = re.compile(r"st\.plotly_chart\s*\(")
    chart_count = 0
    missing_stages = []
    for stage, code in streamlit_code.items():
        if not stage.startswith("viz_"):
            continue
        n = len(pattern.findall(code or ""))
        if n == 0:
            missing_stages.append(stage)
        chart_count += n

    if chart_count < expected_count:
        fix = t("visual_review.precheck_fix", count=chart_count, expected=expected_count,
                stages=missing_stages or t("visual_review.all_missing"))
        logger.warning(f"视觉静态预检未通过: 图数={chart_count}, 缺图段={missing_stages}")
        return {
            "passed": False,
            "score": 1,
            "chart_count": chart_count,
            "chart_types": [],
            "issues": [t("visual_review.too_few", count=chart_count, expected=expected_count)],
            "suggestions": [t("visual_review.one_per_stage")],
            "fix_instructions": fix,
            "_static_precheck": True,
        }

    logger.info(f"视觉静态预检通过: 图数={chart_count}, 走多模态评审")
    return None


def review_screenshot(
    llm: ChatOpenAI,
    screenshot_b64: str,
    stage: str,
    current_code: str,
    data_summary: str,
    expected_chart_count: int = 4,
) -> dict:
    """
    审查截图并返回结构化结果。

    Returns:
        dict: {"passed": bool, "score": int, "chart_count": int, "chart_types": list,
               "issues": list, "suggestions": list, "fix_instructions": str}
    """
    # infra may be imported before main loads .env; select language at call time.
    prompt = load_prompt("visual_review", "user").rstrip("\n").format(
        stage=stage,
        data_summary=data_summary,
        current_code=current_code[:3000],  # 截断过长代码
        expected_chart_count=expected_chart_count,
    )

    system_prompt = load_prompt("visual_review", "system").rstrip("\n").format(expected_chart_count=expected_chart_count)

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=[
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{screenshot_b64}",
                    "detail": "high"
                }
            }
        ])
    ]

    response = None
    try:
        response = llm.invoke(messages)
        result_text = (response.content or "").strip()

        # ★ 空响应要单独报（2026-08-20 真机）：content 是空串时落到 json.loads
        #   会报"JSON 解析失败"，把"没内容"和"格式坏"混成一件事。
        #   finish_reason / token 用量一起打出来，下次能分清是服务端截断、
        #   还是模型拒绝、还是网关吞了正文。
        #   ⚠ 不要把原因写成"max_tokens 不足"：那是 2026-08-20 我们自己封过上限时
        #   的猜测。上限已于 2026-09-26 交给服务商默认值，空内容的原因以日志里的
        #   finish_reason 为准，不再替用户下结论。
        if not result_text:
            _md = getattr(response, "response_metadata", {}) or {}
            _usage = _md.get("token_usage", {}) or {}
            _detail = (_usage.get("completion_tokens_details") or {})
            logger.error(
                f"视觉评审返回空内容（不是格式问题）: finish_reason={_md.get('finish_reason')}, "
                f"completion_tokens={_usage.get('completion_tokens')}, "
                f"reasoning_tokens={_detail.get('reasoning_tokens')}, "
                f"text_tokens={_detail.get('text_tokens')}"
            )
            return _default_pass(t("visual_review.empty_response"))

        # 处理可能的 markdown 包裹
        if result_text.startswith("```json"):
            result_text = result_text[7:]
        if result_text.startswith("```"):
            result_text = result_text[3:]
        if result_text.endswith("```"):
            result_text = result_text[:-3]

        result = json.loads(result_text.strip())
        # Application-owned status: never infer execution state from translated prose.
        result["review_status"] = "completed"

        # 数量硬约束兜底（防 LLM 漏判）
        if result.get("chart_count", expected_chart_count) < expected_chart_count:
            result["passed"] = False
            if result.get("score", 10) > 1:
                result["score"] = 1

        logger.info(
            f"视觉评审结果: score={result.get('score')}, passed={result.get('passed')}, "
            f"chart_count={result.get('chart_count')}, types={result.get('chart_types')}"
        )
        return result

    except json.JSONDecodeError as e:
        # response 可能为 None（invoke 本身就抛了），不能无条件取 .content —— 那会
        # 在异常处理里再抛一次 AttributeError，把真实原因彻底埋掉。
        _raw = (getattr(response, "content", "") or "") if response is not None else ""
        logger.error(f"视觉评审 JSON 解析失败: {e}, 原始响应: {_raw[:200]!r}")
        return _default_pass(t("visual_review.invalid_json"))
    except Exception as e:
        logger.error(f"视觉评审调用失败: {e}")
        return _default_pass(str(e))


def _default_pass(reason: str) -> dict:
    """评审失败时默认通过，避免阻塞流程"""
    return {
        "passed": True,
        "score": 0,
        "chart_count": 0,
        "chart_types": [],
        "issues": [t("visual_review.unavailable", reason=reason)],
        "review_status": "unavailable",
        "suggestions": [],
        "fix_instructions": ""
    }
