"""任务 worker：提交任务、领取任务、异步执行并驱动状态流转。"""

import asyncio
from dataclasses import asdict, dataclass
from enum import StrEnum

from app import agent, repository
from app import redis as redis_ops
from app.infra import logger
from app.repository import AgentTask
from app.task_state import MAX_ATTEMPTS, STALL_SECONDS, TaskEvent, TransitionContext, transition

WORKER_POLL_INTERVAL = 0.5
WORKER_STREAM_MODES = ["messages", "updates"]
WORKER_CONCURRENCY = 10

shutdown = asyncio.Event()


def request_shutdown() -> None:
    """通知 worker / reaper 停止领取新任务，等当前批次跑完后自然退出。"""
    shutdown.set()


async def _sleep_or_shutdown() -> None:
    """等待轮询间隔，shutdown 置位时立即返回。"""
    try:
        await asyncio.wait_for(shutdown.wait(), timeout=WORKER_POLL_INTERVAL)
    except TimeoutError:
        pass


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


class TaskAlreadyActive(Exception):
    """同一 thread 已有 pending/running 任务时抛出，阻止并发执行。"""


async def submit(task_id: str, thread_id: str, dedupe_key: str, user_content: str, model: str) -> str:
    """提交一次执行：幂等命中返回原 task_id；同 thread 有活跃任务则抛 TaskAlreadyActive。"""
    existing = await repository.task_get_by_id(task_id)
    if existing:
        return existing.task_id
    if await repository.task_has_active(thread_id):
        raise TaskAlreadyActive(thread_id)
    seq = await redis_ops.next_seq(task_id)
    return await repository.task_create_with_user_step(task_id, thread_id, dedupe_key, user_content, model, seq)


async def _execute(task: AgentTask) -> None:
    """执行单个任务：token 写缓存，model 攒批落库，非流式节点既写缓存也落库。"""
    task_id = task.task_id
    try:
        chunks = []
        async for mode, data in agent.astream(task.user_content, task.thread_id, task.model, WORKER_STREAM_MODES):
            if mode == "messages":
                message, meta = data
                if not message.content:
                    continue
                event = AgentEvent(
                    type=AgentEventType.TOKEN,
                    node=meta.get("langgraph_node", ""),
                    content=message.content,
                    msg_id=message.id,
                )
                payload = asdict(event)
                payload["type"] = event.type.value
                chunks.append(payload)
                await transition(task_id, TaskEvent.STEP, TransitionContext(chunk=payload))
            elif mode == "updates":
                for node, delta in data.items():
                    if not delta:  # before_model 中间件无更新时返回 None
                        continue
                    for msg in delta.get("messages", []):
                        if node == "model":
                            # messages 模式的逐字 token 已在 Redis，攒批只落库、不重复写流
                            event = AgentEvent(
                                type=AgentEventType.TOKEN,
                                node=node,
                                content=str(msg.content),
                                msg_id=msg.id,
                            )
                            payload = asdict(event)
                            payload["type"] = event.type.value
                            chunks.append(payload)
                            await transition(task_id, TaskEvent.STEP_END, TransitionContext(chunks=[payload]))
                        else:
                            # 非流式节点（工具调用等）：发 Redis 并落库
                            event = AgentEvent(
                                type=AgentEventType.NODE_UPDATE,
                                node=node,
                                content=str(msg.content),
                                msg_id=msg.id,
                            )
                            payload = asdict(event)
                            payload["type"] = event.type.value
                            chunks.append(payload)
                            await transition(task_id, TaskEvent.STEP, TransitionContext(chunk=payload))
                            await transition(task_id, TaskEvent.STEP_END, TransitionContext(chunks=[payload]))
        await transition(task_id, TaskEvent.FINISH, TransitionContext(result={"chunks": chunks}))
    except Exception as exc:
        logger.exception("task %s execution failed", task_id)
        await transition(task_id, TaskEvent.ERROR, TransitionContext(error=str(exc)))


async def run_once() -> int:
    """领取一批任务并并发执行，返回本次领取数量。"""
    tasks = await repository.task_claim_pending(limit=WORKER_CONCURRENCY)
    results = await asyncio.gather(*(_execute(task) for task in tasks), return_exceptions=True)
    for task, result in zip(tasks, results, strict=True):
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
            logger.error("task %s unhandled in run_once: %s", task.task_id, result)
    return len(tasks)


async def worker_loop() -> None:
    """常驻循环：领取并执行 pending 任务；shutdown 后等当前批次跑完再退出。"""
    logger.info("worker started")
    while not shutdown.is_set():
        try:
            count = await run_once()
            if count == 0:
                await _sleep_or_shutdown()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("worker iteration failed")
            await _sleep_or_shutdown()
    logger.info("worker stopped")


async def reap_once() -> int:
    """扫描无进展的 running 任务：未超上限则 TIMEOUT 重投，超上限直接转 failed。"""
    tasks = await repository.task_list_stalled(STALL_SECONDS)
    for task in tasks:
        try:
            if task.attempt >= MAX_ATTEMPTS:
                await transition(
                    task.task_id, TaskEvent.ERROR, TransitionContext(error="stalled: max attempts exceeded")
                )
                logger.warning("task %s stalled too many times, marked failed", task.task_id)
            else:
                await transition(task.task_id, TaskEvent.TIMEOUT)
                logger.info("task %s reaped (attempt -> %s)", task.task_id, task.attempt + 1)
        except Exception:
            logger.exception("reap task %s failed", task.task_id)
    return len(tasks)


async def reaper_loop() -> None:
    """常驻循环：定期回收卡死任务；shutdown 后置位即退出。"""
    logger.info("reaper started")
    while not shutdown.is_set():
        try:
            await reap_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reaper iteration failed")
        await _sleep_or_shutdown()
    logger.info("reaper stopped")
