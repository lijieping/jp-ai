"""Redis 客户端与任务输出流、领取锁的操作封装。"""

import json

import redis.asyncio as aioredis

from app.infra import get_settings

_async_redis_client: aioredis.Redis | None = None


def get_async_redis_client() -> aioredis.Redis:
    """返回进程内共享的异步 Redis 客户端。"""
    global _async_redis_client
    if _async_redis_client is None:
        _async_redis_client = aioredis.from_url(
            get_settings().REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            max_connections=20,
        )
    return _async_redis_client


STREAM_MAX_LEN = 10000  # 每任务 Stream 有界，满时丢最旧
STREAM_TTL = 300  # 终态后 Stream 保留时长，供断线重连读取 DONE 标记
CLAIM_LOCK_KEY = "lock:task:claim"
CLAIM_LOCK_TTL_MS = 5000
# 校验 token 再删，避免锁过期后被别人持有时误删
_CLAIM_UNLOCK_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


def _stream_key(task_id: str) -> str:
    return f"task:steps:{task_id}"


def _seq_key(task_id: str) -> str:
    return f"task:seq:{task_id}"


async def next_seq(task_id: str) -> int:
    """分配并返回该任务的下一个递增序号。"""
    return await get_async_redis_client().incr(_seq_key(task_id)) - 1


async def append_chunk(task_id: str, seq: int, chunk: dict) -> None:
    """把 chunk 追加到该任务的 Stream 供 SSE 消费；seq/kind 放外层，payload 保持纯净。"""
    payload = {k: v for k, v in chunk.items() if k not in ("seq", "kind")}
    await get_async_redis_client().xadd(
        _stream_key(task_id),
        {"seq": seq, "kind": chunk["kind"], "payload": json.dumps(payload, ensure_ascii=False)},
        maxlen=STREAM_MAX_LEN,
        approximate=True,
    )


async def append_done(task_id: str) -> None:
    """写 DONE 标记供 SSE 收尾，设 TTL 留重连窗口，删 seq 计数器。"""
    client = get_async_redis_client()
    key = _stream_key(task_id)
    seq = await next_seq(task_id)
    await client.xadd(
        key,
        {"seq": seq, "kind": "done", "payload": "{}"},
        maxlen=STREAM_MAX_LEN,
        approximate=True,
    )
    await client.expire(key, STREAM_TTL)
    await client.delete(_seq_key(task_id))


async def acquire_claim_lock(token: str) -> bool:
    """尝试获取全局领取锁。"""
    return bool(await get_async_redis_client().set(CLAIM_LOCK_KEY, token, nx=True, px=CLAIM_LOCK_TTL_MS))


async def release_claim_lock(token: str) -> None:
    """校验 token 后释放领取锁。"""
    await get_async_redis_client().eval(_CLAIM_UNLOCK_SCRIPT, 1, CLAIM_LOCK_KEY, token)


async def read_stream(key: str, cursor: str, block: int = 1000, count: int = 100) -> list:
    """按 cursor 增量读取 Stream，供 SSE 轮询（异步客户端）。"""
    return await get_async_redis_client().xread({key: cursor}, block=block, count=count)
