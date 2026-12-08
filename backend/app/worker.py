"""任务 worker：提交任务、领取任务、异步执行并驱动状态流转。"""

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta

from app import agent, repository
from app.infra import logger
from app.repository import AgentTask
from app.task_state import STALL_SECONDS, TaskEvent, TransitionContext, transition

WORKER_POLL_INTERVAL = 0.5


class TaskAlreadyActive(Exception):
    """同一 thread 已有 pending/running 任务时抛出，阻止并发执行。"""


async def submit(task_id: str, thread_id: str, dedupe_key: str, user_content: str, model: str) -> str:
    """提交一次执行：幂等命中返回原 task_id；同 thread 有活跃任务则抛 TaskAlreadyActive。"""
    existing = await repository.task_get_by_id(task_id)
    if existing:
        return existing.task_id
    if await repository.task_has_active(thread_id):
        raise TaskAlreadyActive(thread_id)
    return await repository.task_create(task_id, thread_id, dedupe_key, user_content, model)


async def _run_exec(task: AgentTask) -> list[dict]:
    """按 super-step 消费 astream：chunk 写缓存，每个 step 结束触发落库。"""
    task_id = task.task_id
    chunks = []
    async for chunk in agent.astream(task.user_content, task.thread_id, task.model):
        for event in chunk.events:
            data = asdict(event)
            data["type"] = event.type.value
            chunks.append(data)
            await transition(task_id, TaskEvent.STEP, TransitionContext(chunk=data))
        if chunk.step_end:
            await transition(task_id, TaskEvent.STEP_END)
    return chunks


async def _execute(task: AgentTask) -> None:
    """执行单个任务：chunk 走 STEP，成功走 FINISH，异常走 ERROR。"""
    task_id = task.task_id
    try:
        chunks = await _run_exec(task)
        await transition(task_id, TaskEvent.FINISH, TransitionContext(result={"chunks": chunks}))
    except Exception as exc:
        logger.exception("task %s execution failed", task_id)
        await transition(task_id, TaskEvent.ERROR, TransitionContext(error=str(exc)))


async def run_once() -> int:
    """领取一批任务并执行，返回本次领取数量。"""
    tasks = repository.task_claim_pending(limit=10)
    for task in tasks:
        await _execute(task)
    return len(tasks)


async def worker_loop() -> None:
    """常驻循环：不断领取并执行 pending 任务。"""
    logger.info("worker started")
    while True:
        try:
            count = await run_once()
            if count == 0:
                await asyncio.sleep(WORKER_POLL_INTERVAL)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("worker iteration failed")
            await asyncio.sleep(WORKER_POLL_INTERVAL)


async def reap_once() -> int:
    """扫描无进展的 running 任务，走 TIMEOUT 转换（兜底落库 + 重置 pending）。"""
    tasks = repository.task_list_stalled(datetime.now() - timedelta(seconds=STALL_SECONDS))
    for task in tasks:
        try:
            await transition(task.task_id, TaskEvent.TIMEOUT)
            logger.info("task %s reaped (attempt -> %s)", task.task_id, task.attempt + 1)
        except Exception:
            logger.exception("reap task %s failed", task.task_id)
    return len(tasks)


async def reaper_loop() -> None:
    """常驻循环：定期回收卡死任务。"""
    logger.info("reaper started")
    while True:
        try:
            await reap_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reaper iteration failed")
        await asyncio.sleep(WORKER_POLL_INTERVAL)
