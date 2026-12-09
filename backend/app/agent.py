"""Agent 核心执行层：整个应用只有一个 agent 实例。"""

from collections.abc import AsyncIterator
from typing import Any

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import SummarizationMiddleware, before_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.mysql.asyncmy import AsyncMySaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime

from app.infra import get_config, get_settings


@before_model
def trim_messages(state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
    """Keep only the last few messages to fit context window."""
    config = get_config()
    messages = state["messages"]
    to_keep = config.AGENT_MSG_TRIM_TO_KEEP
    if len(messages) <= to_keep:
        return None  # No changes needed
    first_msg = messages[0]
    recent_messages = messages[-to_keep:] if len(messages) % 2 == 0 else messages[-to_keep + 1 :]
    new_messages = [first_msg] + recent_messages
    return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *new_messages]}


def get_llms() -> list[str]:
    """返回业务配置中已接入的模型名。"""
    return list(get_config().llms.keys())


def get_llm_connection(name: str) -> tuple[str, str]:
    """按模型名返回 OpenAI 兼容的 base_url 与 api_key。"""
    llm = get_config().llms.get(name)
    if llm is None:
        raise ValueError(f"暂不支持模型: {name}，当前仅支持: {', '.join(get_llms())}")
    return llm.openai_api_url, llm.openai_api_key


def init_main_model(model: str) -> BaseChatModel:
    base_url, api_key = get_llm_connection(model)
    return ChatOpenAI(model=model, base_url=base_url, api_key=api_key)


def init_sys_prompt() -> str:
    return "你是一个乐于助人的助手。"


def init_memory_pattern_middlewares(model: str) -> list:
    """先汇总，再滑动窗口。摘要模型由调用方按模型名传入。"""
    config = get_config()
    summarization_middleware = SummarizationMiddleware(
        model=init_main_model(model),
        max_tokens_before_summary=config.AGENT_MSG_SUMMARY_MAX_BEFORE,
        messages_to_keep=config.AGENT_MSG_SUMMARY_TO_KEEP,
    )
    return [summarization_middleware, trim_messages]


async def astream(
    question: str, thread_id: str, model: str, stream_mode: str | list[str]
) -> AsyncIterator[tuple[str, Any]]:
    """透传 LangGraph 原生流；每次执行独立一条 MySQL checkpoint 连接，结束后释放。"""
    async with AsyncMySaver.from_conn_string(get_settings().MYSQL_ASYNC_URL) as checkpointer:
        agent = create_agent(
            model=init_main_model(model),
            name="core_assistant",
            tools=[],
            middleware=init_memory_pattern_middlewares(model),
            system_prompt=init_sys_prompt(),
            checkpointer=checkpointer,
        )

        async for mode, data in agent.astream(
            {"messages": [HumanMessage(content=question)]},
            config=RunnableConfig(configurable={"thread_id": thread_id}),
            stream_mode=stream_mode,
        ):
            yield mode, data


async def ainvoke(model: str, question: str) -> str:
    """异步单次调用模型（如生成会话标题），模型名由调用方传入。"""
    ai_msg = await init_main_model(model).ainvoke(question)
    return ai_msg.content
