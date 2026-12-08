"""任务状态机：状态/事件枚举、上下文、转移表与唯一入口 transition。

用法：外部 await transition(task_id, event, ctx)。它查转移表、对 task 行做带守卫的
条件更新、跑副作用，返回新状态；非法转换或守卫失败抛 InvalidTransition。
创建与批量领取不属于"（状态, 事件）"模型，分别走 repository 的 create_task / claim_pending。

示例：
    await transition(task_id, TaskEvent.STEP, TransitionContext(chunk={"content": "hi"}))
    await transition(task_id, TaskEvent.FINISH, TransitionContext(result={"content": "done"}))
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement

from app.infra import get_async_redis_client
from app.repository import AgentTask, task_get_by_id, task_step_add, task_update_status

MAX_ATTEMPTS = 3  # 最大重试次数，超过则转 failed
STALL_SECONDS = 300  # 无进展判定阈值，需大于最长执行步时长
STREAM_MAX_LEN = 10000  # 每任务 Stream 有界，满时丢最旧
STREAM_TTL = 300  # 终态后 Stream 保留时长，供断线重连读取 DONE 标记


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
    """完成：写结果摘要与终态时间。"""
    return {"result": ctx.result, "finished_at": datetime.now()}


def _error_fields(ctx: TransitionContext) -> dict[str, Any]:
    """失败：写错误信息与终态时间。"""
    return {"error": ctx.error, "finished_at": datetime.now()}


def _cancel_fields(ctx: TransitionContext) -> dict[str, Any]:
    """取消：写取消原因与终态时间。"""
    return {"cancel_reason": ctx.reason, "finished_at": datetime.now()}


def _inc_attempt(_ctx: TransitionContext) -> dict[str, Any]:
    """重试/超时：在 SQL 中把 attempt 加一。"""
    return {"attempt": AgentTask.attempt + 1}


def _stalled(_ctx: TransitionContext) -> ColumnElement[bool]:
    """超时守卫：updated_at 超过无进展阈值才允许重投。"""
    return AgentTask.updated_at < datetime.now() - timedelta(seconds=STALL_SECONDS)


def _has_retries(_ctx: TransitionContext) -> ColumnElement[bool]:
    """重试守卫：attempt 未达上限才允许重试。"""
    return AgentTask.attempt < MAX_ATTEMPTS


async def _write_chunk(task_id: str, ctx: TransitionContext) -> None:
    """STEP 副作用：chunk 追加到该任务的 Redis Stream，seq 由计数器分配。"""
    client = get_async_redis_client()
    seq = await client.incr(f"task:seq:{task_id}") - 1
    chunk = ctx.chunk or {}
    kind = "tool" if chunk.get("type") == "node_update" else "assistant"
    await client.xadd(
        f"task:steps:{task_id}",
        {"seq": seq, "kind": kind, "payload": json.dumps(chunk, ensure_ascii=False)},
        maxlen=STREAM_MAX_LEN,
        approximate=True,
    )


async def _flush_entries(task_id: str) -> None:
    """把 Stream 里的步骤批量落库；跳过 DONE 标记（它只给 SSE 消费）。"""
    client = get_async_redis_client()
    key = f"task:steps:{task_id}"
    entries = await client.xrange(key)
    if entries:
        task = await task_get_by_id(task_id)
        for _entry_id, fields in entries:
            if fields.get("kind") == "done":
                continue
            await task_step_add(
                task_id=task_id,
                thread_id=task.thread_id,
                attempt=task.attempt,
                seq=int(fields["seq"]),
                kind=fields["kind"],
                payload=json.loads(fields["payload"]),
            )


async def _flush_steps(task_id: str, ctx: TransitionContext) -> None:
    """step 结束副作用：批量落库并删 key，保留 seq 计数器（跨 step 递增）。"""
    await _flush_entries(task_id)
    await get_async_redis_client().delete(f"task:steps:{task_id}")


async def _finalize_cache(task_id: str, ctx: TransitionContext) -> None:
    """终态副作用：先写 DONE 标记供 SSE 收尾，再落库，给 key 设 TTL 供重连，最后删 seq 计数器。"""
    client = get_async_redis_client()
    key = f"task:steps:{task_id}"
    seq = await client.incr(f"task:seq:{task_id}") - 1
    await client.xadd(
        key,
        {"seq": seq, "kind": "done", "payload": "{}"},
        maxlen=STREAM_MAX_LEN,
        approximate=True,
    )
    await _flush_entries(task_id)
    await client.expire(key, STREAM_TTL)
    await client.delete(f"task:seq:{task_id}")


_STEP_END = TransitionRule(TaskStatus.RUNNING, persist=False, side_effect=_flush_steps)
_FINISH = TransitionRule(TaskStatus.SUCCEEDED, fields=_finish_fields, side_effect=_finalize_cache)
_ERROR = TransitionRule(TaskStatus.FAILED, fields=_error_fields, side_effect=_finalize_cache)
_TIMEOUT = TransitionRule(TaskStatus.PENDING, fields=_inc_attempt, guard=_stalled, side_effect=_finalize_cache)
_CANCEL = TransitionRule(TaskStatus.CANCELLED, fields=_cancel_fields, side_effect=_finalize_cache)
_RETRY = TransitionRule(TaskStatus.PENDING, fields=_inc_attempt, guard=_has_retries)

# 转移表：键为 (当前状态, 事件)，值为对应规则；未列出的组合一律非法。
TRANSITIONS: dict[tuple[TaskStatus, TaskEvent], TransitionRule] = {
    (TaskStatus.RUNNING, TaskEvent.STEP): TransitionRule(TaskStatus.RUNNING, persist=False, side_effect=_write_chunk),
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
