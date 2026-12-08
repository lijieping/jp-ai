"""对话记忆（checkpoint）持久化。

Redis 缓存层负责热读，MySQL 负责落库；读取时先查缓存、
未命中再回源 MySQL 并回填，写入时两边都写。
"""

import random
import threading
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver
from langgraph.checkpoint.redis import RedisSaver

from app.infra import get_engine, get_redis_client


def build_cache_saver() -> BaseCheckpointSaver:
    """构造 Redis 缓存层。"""
    saver = RedisSaver(
        redis_client=get_redis_client(),
        ttl={"default_ttl": 120, "refresh_on_read": True},
    )
    saver.setup()  # 首次运行建索引
    return saver


class HybridCheckpointSaver(BaseCheckpointSaver):
    """缓存 + MySQL 的两级 checkpointer。"""

    def __init__(self) -> None:
        super().__init__()
        self._cache_saver = build_cache_saver()
        # 初始化时执行一次 setup，确保表已创建
        _db_saver = self._new_db_saver()
        _db_saver.setup()

    @staticmethod
    def _new_db_saver() -> PyMySQLSaver:
        # 每次从连接池取新连接，避免跨线程复用
        return PyMySQLSaver(conn=get_engine().pool.connect())

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        tup = self._cache_saver.get_tuple(config)
        if tup is not None:
            return tup
        tup = self._new_db_saver().get_tuple(config)
        if tup is None:
            return None
        self._cache_saver.put(tup.config, tup.checkpoint, tup.metadata, {})
        return tup

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        return self._new_db_saver().list(config, filter=filter, before=before, limit=limit)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self._new_db_saver().put(config, checkpoint, metadata, new_versions)
        return self._cache_saver.put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._new_db_saver().put_writes(config, writes, task_id, task_path)
        self._cache_saver.put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id: str) -> None:
        self._new_db_saver().delete_thread(thread_id)
        self._cache_saver.delete_thread(thread_id)

    def get_next_version(self, current: str | None, channel: None) -> str:
        current_v = 0 if current is None else int(current.split(".")[0])
        return f"{current_v + 1:032}.{random.random():016}"


# 全局单例（惰性创建）
_saver: HybridCheckpointSaver | None = None
_saver_lock = threading.Lock()


def get_hybrid_checkpoint_saver() -> HybridCheckpointSaver:
    global _saver
    if _saver is not None:
        return _saver
    with _saver_lock:
        if _saver is None:
            _saver = HybridCheckpointSaver()
        return _saver
