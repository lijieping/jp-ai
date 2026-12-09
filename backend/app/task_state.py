"""任务状态机：状态/事件枚举、上下文、转移表与唯一入口 transition。

用法：外部 await transition(task_id, event, ctx)。它查转移表、对 task 行做带守卫的
条件更新、跑副作用，返回新状态；非法转换或守卫失败抛 InvalidTransition。
创建与批量领取不属于"（状态, 事件）"模型，分别走 repository 的 create_task / claim_pending。

示例：
    await transition(task_id, TaskEvent.STEP, TransitionContext(chunk={"content": "hi"}))
    await transition(task_id, TaskEvent.FINISH, TransitionContext(result={"content": "done"}))
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, func, text

from app import redis as redis_ops
from app.repository import AgentTask, task_get_by_id, task_step_add, task_update_status

MAX_ATTEMPTS = 3  # 最大重试次数，超过则转 failed
STALL_SECONDS = 300  # 无进展判定阈值，需大于最长执行步时长


class TaskStatus(StrEnum):
    """任务的生命周期状态：两个过渡态 + 三个终态。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskEvent(StrEnum):
    """可作用于任务、驱动状态流转的事件。"""

    STEP = "step"
    STEP_END = "step_end"
    FINISH = "finish"
    ERROR = "error"
    TIMEOUT = "timeout"
    CANCEL = "cancel"
    RETRY = "retry"


class InvalidTransition(Exception):
    """非法转换或守卫失败时抛出，调用方据此拒绝操作。"""


@dataclass
class TransitionContext:
    """随事件携带的数据，按事件类型取用不同字段。"""

    chunk: dict[str, Any] | None = None
    chunks: list[dict[str, Any]] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    reason: str | None = None


FieldsBuilder = Callable[[TransitionContext], dict[str, Any]]  # 事件 → 写入 task 行的字段
GuardBuilder = Callable[[TransitionContext], ColumnElement[bool]]  # 事件 → 额外 SQL WHERE 条件
SideEffect = Callable[[str, TransitionContext], Awaitable[None]]  # (task_id, 事件数据) → 异步副作用


@dataclass(frozen=True)
class TransitionRule:
    """转移表里的一行：当前状态接受某事件后，守卫通过则进入 to_status。"""

    to_status: TaskStatus  # 守卫通过后进入的下一状态

    # 是否写库。STEP 是 running→running 的自环，只写缓存不碰 DB，故设 False。
    persist: bool = True

    # 从 context 算出要写进 task 行的额外字段（result / error / cancel_reason / finished_at / attempt+1）。
    # 做成函数而非固定值，因为内容依赖运行时的 ctx，且与状态写在同一条 UPDATE 里保证原子性。
    fields: FieldsBuilder | None = None

    # 返回额外 SQL WHERE 条件（如 updated_at < now-N、attempt < max），下推到条件 UPDATE 原子判断，
    # 避免"先查后写"的竞态。做成函数是因为时间阈值要在调用时才计算 datetime.now()。
    guard: GuardBuilder | None = None

    # 写库成功后执行的副作用：写 chunk 到缓存、或 flush 缓存并清理。目前打桩，第 7 步接 Redis。
    side_effect: SideEffect | None = None


def _finish_fields(ctx: TransitionContext) -> dict[str, Any]:
    """完成：写结果摘要与终态时间（统一用数据库 UTC 时间）。"""
    return {"result": ctx.result, "finished_at": func.now()}


def _error_fields(ctx: TransitionContext) -> dict[str, Any]:
    """失败：写错误信息与终态时间（统一用数据库 UTC 时间）。"""
    return {"error": ctx.error, "finished_at": func.now()}


def _cancel_fields(ctx: TransitionContext) -> dict[str, Any]:
    """取消：写取消原因与终态时间（统一用数据库 UTC 时间）。"""
    return {"cancel_reason": ctx.reason, "finished_at": func.now()}


def _inc_attempt(_ctx: TransitionContext) -> dict[str, Any]:
    """重试/超时：在 SQL 中把 attempt 加一。"""
    return {"attempt": AgentTask.attempt + 1}


def _stalled(_ctx: TransitionContext) -> ColumnElement[bool]:
    """超时守卫：updated_at 超过无进展阈值才允许重投（用 DB 时间，避免时区/时钟不一致）。"""
    return AgentTask.updated_at < func.now() - text(f"INTERVAL {int(STALL_SECONDS)} SECOND")


def _has_retries(_ctx: TransitionContext) -> ColumnElement[bool]:
    """重试守卫：attempt 未达上限才允许重试。"""
    return AgentTask.attempt < MAX_ATTEMPTS


async def _write_chunk(task_id: str, ctx: TransitionContext) -> None:
    """STEP 副作用：分配 seq 并回写 chunk，再追加到该任务的 Stream 供 SSE 消费。"""
    seq = await redis_ops.next_seq(task_id)
    chunk = ctx.chunk or {}
    chunk["seq"] = seq
    chunk["kind"] = "tool" if chunk.get("type") == "node_update" else "assistant"
    await redis_ops.append_chunk(task_id, seq, chunk)


async def _persist_chunks(task_id: str, ctx: TransitionContext) -> None:
    """落库副作用：从 context 的 chunk 入库；攒批数据无 seq/kind 时在此补齐。"""
    if not ctx.chunks:
        return
    task = await task_get_by_id(task_id)
    if task is None:
        return
    for chunk in ctx.chunks:
        if "seq" not in chunk:
            chunk["seq"] = await redis_ops.next_seq(task_id)
        chunk.setdefault("kind", "tool" if chunk.get("type") == "node_update" else "assistant")
        await task_step_add(
            task_id=task_id,
            thread_id=task.thread_id,
            attempt=task.attempt,
            seq=chunk["seq"],
            kind=chunk["kind"],
            payload=chunk,
        )


async def _finalize_cache(task_id: str, ctx: TransitionContext) -> None:
    """终态副作用：写 DONE 标记供 SSE 收尾，设 TTL 留重连窗口，删 seq 计数器。"""
    await redis_ops.append_done(task_id)


_STEP = TransitionRule(TaskStatus.RUNNING, persist=False, side_effect=_write_chunk)
_STEP_END = TransitionRule(TaskStatus.RUNNING, persist=False, side_effect=_persist_chunks)
_FINISH = TransitionRule(TaskStatus.SUCCEEDED, fields=_finish_fields, side_effect=_finalize_cache)
_ERROR = TransitionRule(TaskStatus.FAILED, fields=_error_fields, side_effect=_finalize_cache)
_TIMEOUT = TransitionRule(TaskStatus.PENDING, fields=_inc_attempt, guard=_stalled, side_effect=_finalize_cache)
_CANCEL = TransitionRule(TaskStatus.CANCELLED, fields=_cancel_fields, side_effect=_finalize_cache)
_RETRY = TransitionRule(TaskStatus.PENDING, fields=_inc_attempt, guard=_has_retries)

# 转移表：键为 (当前状态, 事件)，值为对应规则；未列出的组合一律非法。
TRANSITIONS: dict[tuple[TaskStatus, TaskEvent], TransitionRule] = {
    (TaskStatus.RUNNING, TaskEvent.STEP): _STEP,
    (TaskStatus.RUNNING, TaskEvent.STEP_END): _STEP_END,
    (TaskStatus.RUNNING, TaskEvent.FINISH): _FINISH,
    (TaskStatus.RUNNING, TaskEvent.ERROR): _ERROR,
    (TaskStatus.RUNNING, TaskEvent.TIMEOUT): _TIMEOUT,
    (TaskStatus.PENDING, TaskEvent.CANCEL): _CANCEL,
    (TaskStatus.RUNNING, TaskEvent.CANCEL): _CANCEL,
    (TaskStatus.FAILED, TaskEvent.RETRY): _RETRY,
    (TaskStatus.CANCELLED, TaskEvent.RETRY): _RETRY,
}


async def transition(task_id: str, event: TaskEvent, ctx: TransitionContext | None = None) -> TaskStatus:
    """让任务接受一个事件并返回新状态；非法转换或守卫失败时抛 InvalidTransition。"""
    ctx = ctx or TransitionContext()
    task = await task_get_by_id(task_id)
    if task is None:
        raise InvalidTransition(f"task {task_id} not found")
    current = TaskStatus(task.status)
    rule = TRANSITIONS.get((current, event))
    if rule is None:
        raise InvalidTransition(f"{current} does not accept {event}")
    fields = rule.fields(ctx) if rule.fields else {}
    guard = rule.guard(ctx) if rule.guard else None
    if rule.persist and not await task_update_status(task_id, current, rule.to_status, guard, **fields):
        raise InvalidTransition(f"guard failed: {current} --{event}--> {rule.to_status}")
    if rule.side_effect:
        await rule.side_effect(task_id, ctx)
    return rule.to_status
