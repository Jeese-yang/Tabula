"""LLM 文字层（T08）：模式的 title / rule / why / instead 由 LLM 归纳；判据仍全是确定性的。

    abstract_pattern(instances, scene, existing_titles, *, writer=None) -> dict | None   新建
    rewrite_pattern(old, new_instances, *, scene="", writer=None)       -> dict | None   合并改写
    validate_text(new, *, old, forbidden_columns, user_raws, mode)      -> (ok, reason)

【分工】（总览约定 4）LLM 只写文字；effect 数字由 retrieval._effect_note 用代码拼。
所以 prompt 里给"变好 / 变差"的方向词而不给数值，校验也拒绝任何阿拉伯数字。

【校验不过一律回退】（参照 llm_wiki page-merge.ts 的三层保护）
  1. 结构化输出为 None / 必填字段为空
  2. rewrite 时总长 < 旧文本 70%（BODY_SHRINK_THRESHOLD=0.7）—— 防"改写成一句话把旧信息丢了"
  3. 出现实例里的列名、或用户原话片段 —— 模式是跨表的规则，带列名就是把个例写成了规则
  4. 出现数字
调用方（refine.py）负责回退：保留旧文本、只更新确定性字段、记 warning。

【writer】可注入的调用器：writer(messages) -> (parsed | None, usage: dict, model: str)。
测试传桩；默认用 .env 的 BASE_URL / API_KEY / MODEL_NAME 建 ChatOpenAI（function_calling）。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

from loguru import logger
from pydantic import BaseModel, field_validator

BODY_SHRINK_THRESHOLD = 0.7
MIN_RULE_CHARS = 6
USER_RAW_WINDOW = 6          # 原话里连续这么多个字出现在输出里 → 判为照抄原话
TEXT_FIELDS = ("title", "rule", "why", "instead")

Writer = Callable[[list], tuple[Any, dict, str]]


# ============================================================
# 结构化输出 schema（兜 None / list / 数字，同 review_expert._coerce_str_to_list 的思路）
# ============================================================

class PatternTextModel(BaseModel):
    title: str = ""
    rule: str = ""
    why: str = ""
    instead: str = ""

    @field_validator("title", "rule", "why", "instead", mode="before")
    @classmethod
    def _coerce_text(cls, v):
        if v is None:
            return ""
        if isinstance(v, (list, tuple)):
            return "；".join(str(x).strip() for x in v if x is not None and str(x).strip())
        return str(v)


# ============================================================
# 场景描述（给 LLM 的是词，不是档位数字）
# ============================================================

_SEG_LABELS = {
    "task": {"binary_cls": "二分类", "multi_cls": "多分类", "regression": "回归"},
    "n": {"<500": "样本很少", "500-2k": "样本较少", "2k-10k": "样本中等", ">10k": "样本较多"},
    "f": {"<10": "特征很少", "10-50": "特征数中等", ">50": "特征很多"},
    "imb": {"high": "类别严重不均衡", "mid": "类别中度不均衡", "balanced": "类别基本均衡", "na": ""},
    "diag": {"overfit": "诊断为过拟合", "underfit": "诊断为欠拟合", "imbalance": "诊断为类别不均衡",
             "healthy": "诊断正常", "unstable": "诊断为训练不稳定"},
}
_DP_LABELS = {"model_select": "选模型", "planning": "定训练方案", "train_codegen": "写训练代码",
              "optimize": "优化调参", "review": "评审诊断", "ui_design": "设计看板",
              "codegen": "写代码", "intake": "确认需求", "tool_use": "调用工具"}
_KIND_LABELS = {"practice": "有效做法", "anti_pattern": "无效 / 有害做法", "pitfall": "已知陷阱"}


def describe_scene(signature: str) -> str:
    """签名 → 一句场景描述。认不出的段丢掉（宁缺不错）；`_` 段不写。"""
    parts = str(signature or "").split("|")
    words = []
    if len(parts) >= 3:
        words.append(_DP_LABELS.get(parts[1], parts[1]))
        task = _SEG_LABELS["task"].get(parts[2])
        if task:
            words.append(task)
    for p in parts[3:]:
        if ":" not in p:
            continue
        k, v = p.split(":", 1)
        if k == "act" or v == "_":
            continue
        lab = _SEG_LABELS.get(k, {}).get(v)
        if lab:
            words.append(lab)
    return "，".join(w for w in words if w)


def _direction_word(outcome: Any) -> str:
    if not isinstance(outcome, dict):
        return "无读数"
    eff = outcome.get("effective")
    if isinstance(eff, bool):
        return "变好" if eff else "变差"
    b, a = outcome.get("before"), outcome.get("after")
    if isinstance(b, (int, float)) and isinstance(a, (int, float)):
        d = (b - a) if outcome.get("direction") == "lower" else (a - b)
        return "变好" if d > 0 else ("持平" if d == 0 else "变差")
    return "无读数"


def _instance_lines(instances: list[dict], limit: int = 6) -> str:
    lines = []
    for i, p in enumerate(instances[-limit:], 1):
        detail = p.get("detail") or ""
        diag = p.get("diagnosis") or ""
        bits = [f"结果{_direction_word(p.get('outcome'))}"]
        if diag and diag != "_":
            bits.append(f"诊断 {diag}")
        if detail:
            bits.append(f"动作细节 {detail}")
        lines.append(f"{i}. {p.get('lesson', '')}（{'；'.join(bits)}）")
    return "\n".join(lines) or "（无）"


# ============================================================
# prompt
# ============================================================

_SYSTEM = """你在维护一个"经验知识库"。每条经验是从多次任务里归纳出的一条可复用规则，
将来会在相同决策点、相似场景下提示给另一个模型。

写作要求：
- title：一句话标题，不超过二十个字。
- rule：规则本身。先写适用场景（用场景特征描述，例如"样本较少的二分类"），再写该怎么做 / 别怎么做。
- why：原因。只能写实例里体现出的原因；实例没体现就留空，不要编造。
- instead：如果这是无效做法或陷阱，写应该改做什么；实例里没有依据就留空。

硬性约束（违反任何一条，这次输出会被整体丢弃）：
- 不写任何数字（包括百分比、指标值、轮数、行数）。数字由系统另行附上。
- 不出现具体的列名、字段名、表名，不引用用户的原话。规则要对别的表也适用。
- 不写"来源：""现有内容""新材料"这类说明性标注。"""

_ABSTRACT_USER = """决策点与场景：{scene}
这条经验的类型：{kind}
动作类别：{action}

实例（系统自动记录的事件，按时间顺序）：
{instances}

同一决策点已有的经验标题（用语尽量保持一致，避免与它们重复）：
{titles}

请归纳成一条经验。"""

_REWRITE_USER = """决策点与场景：{scene}
这条经验的类型：{kind}

现有经验：
标题：{title}
规则：{rule}
原因：{why}
改为：{instead}

新增实例（带来了现有经验没覆盖的信息）：
{instances}

请把新信息合并进现有经验，输出完整的新版本。现有经验里仍然成立的内容要保留，不要删减；
新实例与现有结论矛盾时，把两种情况都写清楚适用条件。"""


def build_abstract_messages(instances: list[dict], scene: str, existing_titles: list[str], *,
                            kind: str = "", action: str = "") -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    titles = "\n".join(f"- {t}" for t in existing_titles[:20]) or "（暂无）"
    return [SystemMessage(content=_SYSTEM),
            HumanMessage(content=_ABSTRACT_USER.format(
                scene=scene or "（未知）", kind=_KIND_LABELS.get(kind, kind or "未知"),
                action=action or "（未知）", instances=_instance_lines(instances), titles=titles))]


def build_rewrite_messages(old: dict, new_instances: list[dict], scene: str) -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    return [SystemMessage(content=_SYSTEM),
            HumanMessage(content=_REWRITE_USER.format(
                scene=scene or "（未知）", kind=_KIND_LABELS.get(old.get("kind"), old.get("kind") or "未知"),
                title=old.get("title", ""), rule=old.get("rule", ""), why=old.get("why", "") or "（无）",
                instead=old.get("instead", "") or "（无）", instances=_instance_lines(new_instances)))]


# ============================================================
# 调用
# ============================================================

def default_writer() -> Writer | None:
    """用 .env 的 BASE_URL / API_KEY / MODEL_NAME。没配 API_KEY → None（调用方跳过 LLM 层）。"""
    api_key = os.getenv("API_KEY", "")
    if not api_key:
        return None
    from langchain_openai import ChatOpenAI
    model = os.getenv("MODEL_NAME", "") or "gpt-4.1"
    llm = ChatOpenAI(base_url=os.getenv("BASE_URL", "") or None, api_key=api_key, model=model,
                     temperature=0.1, timeout=60, max_retries=1).with_structured_output(
        PatternTextModel, method="function_calling", tool_choice="auto", include_raw=True)

    def call(messages):
        res = llm.invoke(messages)
        parsed = res.get("parsed") if isinstance(res, dict) else None
        raw = res.get("raw") if isinstance(res, dict) else None
        usage = dict(getattr(raw, "usage_metadata", None) or {})
        if parsed is None and isinstance(res, dict):
            fin = (getattr(raw, "response_metadata", None) or {}).get("finish_reason")
            logger.warning(f"lesson_wiki.llm: 结构化输出为空（finish_reason={fin}, "
                           f"parsing_error={res.get('parsing_error')}）")
        return parsed, usage, model

    return call


def _call(writer: Writer, messages: list, *, what: str) -> dict | None:
    t0 = time.perf_counter()
    try:
        parsed, usage, model = writer(messages)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.llm: {what} 调用失败: {type(e).__name__}: {e}")
        from .observe import record_llm
        record_llm(what, None, (time.perf_counter() - t0) * 1000, ok=False)
        return None
    ms = round((time.perf_counter() - t0) * 1000, 1)
    from .observe import record_llm                # T12：调用数 / token 累计
    record_llm(what, usage, ms, ok=parsed is not None)
    logger.info(f"lesson_wiki.llm: {what} 模型={model} 耗时={ms}ms "
                f"tokens(in={usage.get('input_tokens', '?')}, out={usage.get('output_tokens', '?')}, "
                f"total={usage.get('total_tokens', '?')})")
    if parsed is None:
        return None
    if isinstance(parsed, BaseModel):
        parsed = parsed.model_dump()
    if not isinstance(parsed, dict):
        return None
    try:
        out = PatternTextModel.model_validate(parsed).model_dump()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.llm: {what} 输出不合 schema: {e}")
        return None
    out = sanitize_text(out)
    out["_model"] = model
    return out


def abstract_pattern(instances: list[dict], scene: str, existing_titles: list[str], *,
                     writer: Writer | None = None, kind: str = "", action: str = "") -> dict | None:
    writer = writer or default_writer()
    if writer is None:
        return None
    return _call(writer, build_abstract_messages(instances, scene, existing_titles, kind=kind, action=action),
                 what="abstract")


def rewrite_pattern(old: dict, new_instances: list[dict], *, scene: str = "",
                    writer: Writer | None = None) -> dict | None:
    writer = writer or default_writer()
    if writer is None:
        return None
    return _call(writer, build_rewrite_messages(old, new_instances, scene), what="rewrite")


# ============================================================
# 清洗 + 校验
# ============================================================

_LABEL = r"(?:现有|新生成|新|原始|旧|已有)(?:内容|版本|材料|经验|实例)|补充材料|新增实例"
_SCAFFOLD = [
    re.compile(rf"[（(【]\s*(?:来源|source)\s*[:：]\s*(?:{_LABEL})\s*[）)】]", re.I),
    re.compile(rf"[（(【]\s*(?:{_LABEL})\s*[）)】]"),
    re.compile(r"^\s*(?:标题|规则|原因|改为|title|rule|why|instead)\s*[:：]\s*", re.I),
]


def sanitize_text(t: dict) -> dict:
    """清掉 LLM 常加的脚手架文字（同 llm_wiki stripMergeScaffolding）、markdown 粗体、多余空白。"""
    out = dict(t)
    for k in TEXT_FIELDS:
        s = str(out.get(k) or "")
        s = s.replace("**", "")
        for rx in _SCAFFOLD:
            s = rx.sub("", s)
        out[k] = re.sub(r"\s+", " ", s).strip()
    return out


def text_len(t: dict) -> int:
    return sum(len(str(t.get(k) or "")) for k in TEXT_FIELDS)


_DIGIT = re.compile(r"\d")
_PUNCT = re.compile(r"[\s，。、；：！？,.;:!?“”\"'（）()【】\[\]《》<>…—\-]+")


def validate_text(new: dict | None, *, old: dict | None, forbidden_columns: list[str],
                  user_raws: list[str], mode: str) -> tuple[bool, str]:
    """返回 (是否通过, 原因)。mode = abstract | rewrite（只有 rewrite 查 70%）。"""
    if not new:
        return False, "结构化输出为空"
    if not str(new.get("title") or "").strip() or len(str(new.get("rule") or "").strip()) < MIN_RULE_CHARS:
        return False, "title / rule 缺失或过短"
    body = "\n".join(str(new.get(k) or "") for k in TEXT_FIELDS)
    if mode == "rewrite" and old:
        if text_len(new) < BODY_SHRINK_THRESHOLD * text_len(old):
            return False, f"改写后文本过短（{text_len(new)} < {BODY_SHRINK_THRESHOLD}×{text_len(old)}）"
    m = _DIGIT.search(body)
    if m:
        return False, f"含数字（{body[max(0, m.start() - 8):m.end() + 8]!r}）"
    for col in sorted({str(c).strip() for c in forbidden_columns if c}, key=len, reverse=True):
        if len(col) >= 2 and col in body:
            return False, f"含列名 {col!r}"
    flat = _PUNCT.sub("", body)
    for raw in user_raws:
        r = _PUNCT.sub("", str(raw or ""))
        for i in range(0, max(0, len(r) - USER_RAW_WINDOW + 1)):
            frag = r[i:i + USER_RAW_WINDOW]
            if frag in flat:
                return False, f"含用户原话片段 {frag!r}"
    return True, ""


def dumps_change(reason: str, model: str = "", **extra) -> str:
    return json.dumps({"reason": reason, "model": model, **extra}, ensure_ascii=False, sort_keys=True)
