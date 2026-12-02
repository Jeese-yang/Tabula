"""决策点查阅模式库（T07 起；T10 analysis / script 复用）。

    consult(intent, decision_point, state, *, node, writer, inject) -> (texts, injected)

· classic 模式：什么都不做，返回 ("", [])，**不发事件、不查库** —— 节点 prompt 与改动前逐字节一致。
· wiki 模式：search_patterns → format_patterns；**0 条也发** `lessons_consulted`（带 decision_point）。
· inject=False：节点没有 LLM prompt（确定性规则节点），只查阅、发事件、记日志，
  **不计入 injected**（没进 prompt 的模式谈不上"被采纳"，计 hit 会虚高）。
· 任何异常 → 返回 ("", [])，告警，主流程照常。

injected 元素：{"pattern_id", "signature", "kind", "decision_point", "node"}，
节点把它追加进 state["lesson_injected"]，任务结束时由 feedback 模块写 hit / relapse。
"""
from __future__ import annotations

from typing import Callable

from loguru import logger
from ..infra.i18n import t

INJECTED_KEY = "lesson_injected"

_HEADER = {role: t(f"wiki.header.{role}") for role in ("plan", "codegen", "review")}


def consult(intent: str, decision_point: str, state: dict, *, node: str,
            writer: Callable[[dict], None] | None = None, inject: bool = True,
            limit: int | None = None) -> tuple[str, list[dict]]:
    from ..config import lesson_config
    if lesson_config.engine != "wiki":
        return "", []
    try:
        from .retrieval import role_for, wiki_lessons_with_hits
        n = limit or lesson_config.per_decision_limit
        role = role_for(decision_point)
        # ★ T10：hits 只留"文字真正进了 texts"的那些。原先直接用 search_patterns 的全部命中，
        #   review 角色下被过滤掉的非 pitfall 也记成 injected → hit 计数虚高（T07 outer_review 同病）。
        texts, hits = wiki_lessons_with_hits(intent, decision_point, state=state, limit=n, role=role,
                                           **({"adapt": False} if not inject else {}))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"lesson_wiki.consult: {node} 查阅 {intent}/{decision_point} 失败（主流程照常）: "
                       f"{type(e).__name__}: {e}")
        return "", []

    logger.info(f"lesson_wiki.consult: {node} 查阅 {intent}/{decision_point} → {len(texts)} 条"
                + ("" if inject else "（本节点无 LLM prompt，只查阅不注入）")
                + (f"，结构命中段数 {[h['match'] for h in hits]}" if hits else ""))
    if writer is not None:
        try:
            writer({"type": "lessons_consulted", "decision_point": decision_point,
                    "node": node, "total": len(texts), "injected": bool(inject and texts),
                    "message": (t("wiki.consulted", dp=decision_point, n=len(texts))
                                if texts else t("wiki.no_similar"))})
        except Exception:  # noqa: BLE001
            pass
    if not texts or not inject:
        return "", []
    injected = [{"pattern_id": h["pattern"]["id"], "signature": h["pattern"]["signature"],
                 "kind": h["pattern"]["kind"], "decision_point": decision_point, "node": node}
                for h in hits]
    block = _HEADER.get(role, _HEADER["plan"]) + "\n".join(f"- {t}" for t in texts)
    return block, injected


BLOCK_KEY = "_lesson_block"


def _writer():
    try:
        from langgraph.config import get_stream_writer
        return get_stream_writer()
    except Exception:  # noqa: BLE001  图外（单测直接调节点）
        return None


def with_lessons(core, *, intent: str, decision_point: str, node: str,
                 gate: Callable[[dict], bool] | None = None):
    """（T10）给节点包一层：查阅 → 把经验块塞进传给 core 的 state[BLOCK_KEY] → 合并 lesson_injected。

    节点里只需一行：`if state.get(BLOCK_KEY): user_prompt += "\\n\\n" + state[BLOCK_KEY]`。
    ★ classic / gate 为假 / 0 条：传给 core 的就是原 state（不加键），prompt 逐字节不变。
    ★ BLOCK_KEY 只在调用 core 的这一次 dict 里，不进 LangGraph state（不需要声明）。
    同步、异步节点都能包（core 返回 awaitable 则包装也是 async）。
    """
    import inspect

    def _prep(state: dict):
        # gate(state) 为假 → 不查、不注入（例：评审清单开关关闭 / 节点这次会早退不拼 prompt）
        if gate is not None and not gate(state):
            return state, []
        text, injected = consult(intent, decision_point, state, node=node, writer=_writer())
        return ({**state, BLOCK_KEY: text} if text else state), injected

    def _merge(state: dict, out, injected: list) -> dict:
        out = out if isinstance(out, dict) else (out or {})
        return {**out, **merged_injected(state, injected)} if injected else out

    if inspect.iscoroutinefunction(core):
        async def wrapped_async(state: dict):
            st, inj = _prep(state)
            return _merge(state, await core(st), inj)
        wrapped_async.__qualname__ = f"with_lessons.<{node}>"
        return wrapped_async

    def wrapped(state: dict):
        st, inj = _prep(state)
        return _merge(state, core(st), inj)
    wrapped.__qualname__ = f"with_lessons.<{node}>"
    return wrapped


def append_block(prompt: str, state: dict) -> str:
    """节点用：有经验块就接在 prompt 末尾，没有原样返回。"""
    block = state.get(BLOCK_KEY) if isinstance(state, dict) else None
    return f"{prompt}\n\n{block}" if block else prompt


def merged_injected(state: dict, new: list[dict]) -> dict:
    """节点返回值用：{INJECTED_KEY: 旧列表 + 新增}；没有新增返回 {}（不写这个键）。"""
    if not new:
        return {}
    return {INJECTED_KEY: list(state.get(INJECTED_KEY) or []) + list(new)}
