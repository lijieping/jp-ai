"""对话域的数据模型与数据库访问（会话 / 消息 / Agent 任务）。"""

from typing import Any

import ulid
from sqlalchemy import (
    JSON,
    Column,
    ColumnElement,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

from app import redis as redis_ops
from app.infra import get_settings

Base = declarative_base()

_async_engine = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_db() -> None:
    global _async_engine, _async_session_factory
    if _async_engine is not None:
        return
    async_engine = create_async_engine(get_settings().MYSQL_ASYNC_URL, pool_recycle=300)
    _async_session_factory = async_sessionmaker(bind=async_engine, autoflush=True, expire_on_commit=False)
    _async_engine = async_engine


def get_async_session() -> AsyncSession:
    if _async_session_factory is None:
        init_db()
    return _async_session_factory()


class Conversation(Base):
    __tablename__ = "conversation"
    conv_id = Column(String(26), primary_key=True)
    title = Column(String(255), nullable=False, default="无标题对话", server_default="无标题对话")
    status = Column(SmallInteger, default=1)
    created_at = Column(DateTime(), server_default=func.now())
    updated_at = Column(DateTime(), server_default=func.now(), onupdate=func.now())
    meta = Column(JSON, default=dict)


async def conv_create(meta: dict) -> str:
    async with get_async_session() as db:
        cid = str(ulid.ULID())
        db.add(Conversation(conv_id=cid, meta=meta))
        await db.commit()
    return cid


async def conv_update(conv_id: str, title: str) -> int:
    async with get_async_session() as db:
        stmt = (
            update(Conversation)
            .where(Conversation.conv_id == conv_id)
            .values(title=title)
            .execution_options(synchronize_session="fetch")
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount


async def conv_list_all(offset: int, limit: int):
    async with get_async_session() as db:
        stmt = (
            select(Conversation)
            .where(Conversation.status == 1)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return (await db.execute(stmt)).scalars().all()


async def conv_count_all() -> Any:
    async with get_async_session() as db:
        return await db.scalar(select(func.count(Conversation.conv_id)).where(Conversation.status == 1))


async def conv_delete(conv_ids: list[str]) -> None:
    async with get_async_session() as db:
        stmt = (
            update(Conversation)
            .where(Conversation.conv_id.in_(conv_ids))
            .values(status=0)
            .execution_options(synchronize_session="fetch")
        )
        await db.execute(stmt)
        await db.commit()


async def conv_get_by_id(conv_id: str):
    async with get_async_session() as db:
        stmt = select(Conversation).where(Conversation.conv_id == conv_id).limit(1)
        return (await db.execute(stmt)).scalars().first()


class AgentTask(Base):
    __tablename__ = "agent_task"
    task_id = Column(String(64), primary_key=True)
    thread_id = Column(String(26), nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    attempt = Column(Integer, nullable=False, default=0)
    dedupe_key = Column(String(64), nullable=False, unique=True)
    user_content = Column(Text, nullable=False)
    model = Column(String(64), nullable=False, default="")
    result = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    cancel_reason = Column(String(64), nullable=True)
    created_at = Column(DateTime(), server_default=func.now())
    started_at = Column(DateTime(), nullable=True)
    finished_at = Column(DateTime(), nullable=True)
    updated_at = Column(DateTime(), server_default=func.now(), onupdate=func.now())
    __table_args__ = (
        Index("idx_agent_task_status_updated", "status", "updated_at"),
        Index("idx_agent_task_thread_created", "thread_id", "created_at"),
    )


class AgentTaskStep(Base):
    __tablename__ = "agent_task_step"
    id = Column(String(26), primary_key=True)
    task_id = Column(String(64), nullable=False)
    thread_id = Column(String(26), nullable=False)
    attempt = Column(Integer, nullable=False)
    seq = Column(Integer, nullable=False)
    kind = Column(String(32), nullable=False)
    payload = Column(JSON, nullable=False)
    tokens = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(), server_default=func.now())
    __table_args__ = (
        Index("uk_agent_task_step_task_attempt_seq", "task_id", "attempt", "seq", unique=True),
        Index("idx_agent_task_step_thread_seq", "thread_id", "seq"),
    )


async def task_create(task_id: str, thread_id: str, dedupe_key: str, user_content: str, model: str) -> str:
    """创建任务；task_id 由前端提供，重复提交返回原 task_id。"""
    async with get_async_session() as db:
        existing = await db.scalar(select(AgentTask).where(AgentTask.task_id == task_id))
        if existing:
            return existing.task_id
        db.add(
            AgentTask(
                task_id=task_id,
                thread_id=thread_id,
                dedupe_key=dedupe_key,
                user_content=user_content,
                model=model,
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = await db.scalar(select(AgentTask).where(AgentTask.task_id == task_id))
            if existing:
                return existing.task_id
            raise
        return task_id


async def task_create_with_user_step(
    task_id: str,
    thread_id: str,
    dedupe_key: str,
    user_content: str,
    model: str,
    seq: int,
) -> str:
    """同一事务内创建任务及其 user step；seq 由上层分配后传入，重复提交返回原 task_id。"""
    async with get_async_session() as db:
        existing = await db.scalar(select(AgentTask).where(AgentTask.task_id == task_id))
        if existing:
            return existing.task_id
        db.add(
            AgentTask(
                task_id=task_id,
                thread_id=thread_id,
                dedupe_key=dedupe_key,
                user_content=user_content,
                model=model,
            )
        )
        db.add(
            AgentTaskStep(
                id=str(ulid.ULID()),
                task_id=task_id,
                thread_id=thread_id,
                attempt=0,
                seq=seq,
                kind="user",
                payload={"type": "user", "content": user_content},
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = await db.scalar(select(AgentTask).where(AgentTask.task_id == task_id))
            if existing:
                return existing.task_id
            raise
        return task_id


async def task_has_active(thread_id: str) -> bool:
    """该 thread 是否已有 pending/running 任务（提交接口用它阻止并发执行）。"""
    async with get_async_session() as db:
        stmt = select(func.count(AgentTask.task_id)).where(
            AgentTask.thread_id == thread_id,
            AgentTask.status.in_(("pending", "running")),
        )
        return bool(await db.scalar(stmt))


async def task_get_by_id(task_id: str):
    async with get_async_session() as db:
        return await db.scalar(select(AgentTask).where(AgentTask.task_id == task_id))


async def task_list_by_thread(thread_id: str, offset: int, limit: int):
    async with get_async_session() as db:
        stmt = (
            select(AgentTask)
            .where(AgentTask.thread_id == thread_id)
            .order_by(AgentTask.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return (await db.execute(stmt)).scalars().all()


async def task_count_by_thread(thread_id: str) -> int:
    async with get_async_session() as db:
        return await db.scalar(select(func.count(AgentTask.task_id)).where(AgentTask.thread_id == thread_id))


async def task_claim_pending(limit: int) -> list[AgentTask]:
    """领取 pending 任务：全局 Redis 锁串行化决策，同 thread 已有 running 时跳过。"""
    token = str(ulid.ULID())
    if not await redis_ops.acquire_claim_lock(token):
        return []
    try:
        async with get_async_session() as db:
            stmt = (
                select(AgentTask)
                .where(AgentTask.status == "pending")
                .order_by(AgentTask.created_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            candidates = list((await db.execute(stmt)).scalars().all())
            claimed = []
            for task in candidates:
                active = await db.scalar(
                    select(func.count(AgentTask.task_id)).where(
                        AgentTask.thread_id == task.thread_id,
                        AgentTask.status == "running",
                    )
                )
                if active:
                    continue
                task.status, task.started_at = "running", func.now()
                claimed.append(task)
            await db.commit()
            return claimed
    finally:
        await redis_ops.release_claim_lock(token)


async def task_list_stalled(stall_seconds: int) -> list[AgentTask]:
    """列出 running 且 updated_at 早于阈值的任务；用数据库时间判断，避免进程与 DB 时区不一致。"""
    async with get_async_session() as db:
        stmt = select(AgentTask).where(
            AgentTask.status == "running",
            AgentTask.updated_at < func.now() - text(f"INTERVAL {int(stall_seconds)} SECOND"),
        )
        return list((await db.execute(stmt)).scalars().all())


async def task_update_status(
    task_id: str,
    from_status: str | tuple[str, ...],
    to_status: str,
    extra_where: ColumnElement[bool] | None = None,
    **fields,
) -> bool:
    """带守卫的状态更新：只有当前状态匹配 from_status 且满足 extra_where 才生效。"""
    statuses = (from_status,) if isinstance(from_status, str) else from_status
    async with get_async_session() as db:
        stmt = (
            update(AgentTask)
            .where(AgentTask.task_id == task_id, AgentTask.status.in_(statuses))
            .values(status=to_status, **fields)
            .execution_options(synchronize_session="fetch")
        )
        if extra_where is not None:
            stmt = stmt.where(extra_where)
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount == 1


async def task_step_add(
    task_id: str,
    thread_id: str,
    attempt: int,
    seq: int,
    kind: str,
    payload: dict,
    tokens: dict | None = None,
    error: str | None = None,
) -> str:
    async with get_async_session() as db:
        sid = str(ulid.ULID())
        db.add(
            AgentTaskStep(
                id=sid,
                task_id=task_id,
                thread_id=thread_id,
                attempt=attempt,
                seq=seq,
                kind=kind,
                payload=payload,
                tokens=tokens,
                error=error,
            )
        )
        await db.commit()
        return sid


async def task_step_list_by_task(task_id: str):
    async with get_async_session() as db:
        stmt = (
            select(AgentTaskStep)
            .where(AgentTaskStep.task_id == task_id)
            .order_by(AgentTaskStep.attempt, AgentTaskStep.seq)
        )
        return (await db.execute(stmt)).scalars().all()


async def task_step_list_by_thread(thread_id: str):
    """按上下文查询展示用的步骤序列。"""
    async with get_async_session() as db:
        stmt = select(AgentTaskStep).where(AgentTaskStep.thread_id == thread_id).order_by(AgentTaskStep.seq)
        return (await db.execute(stmt)).scalars().all()
