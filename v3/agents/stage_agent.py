"""专用 Agent 创建器 — 使用 deep_agent.create_deep_agent + Skill .md 文件"""
from deepagents import create_deep_agent
from langchain_openai import ChatOpenAI
from .skill_loader import get_skill_content, AVAILABLE_SKILLS


def create_stage_agent(
    skill_name: str,
    data_schema: dict,
    base_url: str,
    api_key: str,
    model: str = "gpt-4.1"
):
    """
    为指定阶段创建专用 Agent

    Args:
        skill_name: Skill 名称（data_loading, data_cleaning, statistical_analysis, visualization）
        data_schema: 数据结构（用于注入真实列名）
        base_url: LLM API base URL
        api_key: LLM API key
        model: LLM 模型名称

    Returns:
        DeepAgent 实例
    """

    # 加载 Skill 内容（.md 文件 + 真实数据结构）
    skill_content = get_skill_content(skill_name, data_schema)

    # 构建 system prompt
    system_prompt = f"""你负责生成数据分析代码。

核心职责：
- 根据给定的 Skill 指南和真实数据结构，生成 Python 代码
- 只生成代码，不执行（代码会由系统自动检查和执行）
- 严格使用真实列名，不要猜测或编造

当前专长：{skill_name}

{skill_content}

输出格式：
- 直接输出 Python 代码
- 不要用 markdown 代码块包裹（不要 ```python）
- 不要输出任何解释性文字
- 代码必须是完整可执行的
"""

    # 创建 LLM
    llm = ChatOpenAI(
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,  # 降低随机性
    )

    # 使用 create_deep_agent 创建 Agent
    # 注意：第一个参数是 model（可以传 ChatOpenAI 实例）
    agent = create_deep_agent(
        model=llm,
        system_prompt=system_prompt,
        tools=[],  # 不绑定执行工具
        name=f"{skill_name}_agent"
    )

    return agent
