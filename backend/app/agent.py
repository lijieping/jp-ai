"""Agent 核心执行层：整个应用只有一个 agent 实例。"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import SummarizationMiddleware, before_model
from langchain_community.chat_models import ChatTongyi
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime

from app.checkpoint import get_hybrid_checkpoint_saver
from app.infra import get_settings


class AgentEventType(StrEnum):
    """归一化后的事件类型：token 来自 messages 模式，node_update 来自 updates 模式。"""

    TOKEN = "token"
    NODE_UPDATE = "node_update"


@dataclass
class AgentEvent:
    """stream 事件的归一化形式，前端按 type 渲染。"""

    type: AgentEventType
    node: str
    content: str
    msg_id: str | None = None


@dataclass
class AgentChunk:
    """astream 的一次产出：一批事件 + 是否为 step 边界（触发落库）。"""

    events: list[AgentEvent]
    step_end: bool = False


@before_model
def trim_messages(state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
    """Keep only the last few messages to fit context window."""
    settings = get_settings()
    messages = state["messages"]
    to_keep = settings.AGENT_MSG_TRIM_TO_KEEP
    if len(messages) <= to_keep:
        return None  # No changes needed
    first_msg = messages[0]
    recent_messages = messages[-to_keep:] if len(messages) % 2 == 0 else messages[-to_keep + 1 :]
    new_messages = [first_msg] + recent_messages
    return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *new_messages]}


class ModelType(StrEnum):
    QWEN_MAX = "qwen-max"


MODEL_BUILDERS: dict[ModelType, Callable[[str], BaseChatModel]] = {
    ModelType.QWEN_MAX: lambda model: ChatTongyi(model=model),
}


def init_main_model(model: str) -> BaseChatModel:
    builder = MODEL_BUILDERS.get(model)
    if builder is None:
        raise ValueError(f"暂不支持模型: {model}，当前仅支持: {', '.join(m.value for m in MODEL_BUILDERS)}")
    return builder(model)


def init_sys_prompt() -> str:
    return "你是一个乐于助人的助手。"


def init_memory_pattern_middlewares(model: str) -> list:
    """先汇总，再滑动窗口。摘要模型由调用方按模型名传入。"""
    settings = get_settings()
    summarization_middleware = SummarizationMiddleware(
        model=init_main_model(model),
        max_tokens_before_summary=settings.AGENT_MSG_SUMMARY_MAX_BEFORE,
        messages_to_keep=settings.AGENT_MSG_SUMMARY_TO_KEEP,
    )
    return [summarization_middleware, trim_messages]


async def astream(question: str, thread_id: str, model: str) -> AsyncIterator[AgentChunk]:
    """逐 token 立即产出写缓存；updates 到达时标记 step 边界触发落库。"""
    agent = create_agent(
        model=init_main_model(model),
        name="core_assistant",
        tools=[],
        middleware=init_memory_pattern_middlewares(model),
        system_prompt=init_sys_prompt(),
        checkpointer=get_hybrid_checkpoint_saver(),
    )

    async for mode, data in agent.astream(
        {"messages": [HumanMessage(content=question)]},
        config=RunnableConfig(configurable={"thread_id": thread_id}),
        stream_mode=["messages", "updates"],
    ):
        if mode == "messages":
            message, meta = data
            if message.content:
                yield AgentChunk(
                    events=[
                        AgentEvent(
                            type=AgentEventType.TOKEN,
                            node=meta.get("langgraph_node", ""),
                            content=message.content,
                            msg_id=message.id,
                        )
                    ]
                )
        elif mode == "updates":
            events: list[AgentEvent] = []
            for node, delta in data.items():
                if node == "model":  # model 节点的消息已由 token 逐字给出，跳过避免重复
                    continue
                for msg in delta.get("messages", []):
                    events.append(
                        AgentEvent(
                            type=AgentEventType.NODE_UPDATE,
                            node=node,
                            content=str(msg.content),
                            msg_id=msg.id,
                        )
                    )
            yield AgentChunk(events=events, step_end=True)


async def ainvoke(model: str, question: str) -> str:
    """异步单次调用模型（如生成会话标题），模型名由调用方传入。"""
    ai_msg = await init_main_model(model).ainvoke(question)
    return ai_msg.content
