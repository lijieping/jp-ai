"""应用入口：只做组装，初始化统一放在 lifespan，import 本模块不产生副作用。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.checkpoint.mysql.asyncmy import AsyncMySaver

from app.infra import get_config, get_settings, init_logger, logger
from app.repository import init_db
from app.router import conv_router, metadata_router, task_router
from app.worker import reaper_loop, request_shutdown, worker_loop


async def _setup_checkpoint() -> None:
    """建 checkpoint 表；并把表 collation 对齐到 MySQL8 utf8mb4 默认值。

    langgraph 的 SELECT_SQL 用 `JSON_TABLE(... CHARACTER SET utf8mb4)`，该列取
    utf8mb4 的默认 collation（MySQL8 为 utf8mb4_0900_ai_ci）；若表是
    utf8mb4_unicode_ci，join 会报 Illegal mix of collations，故这里对齐。
    """
    async with AsyncMySaver.from_conn_string(get_settings().MYSQL_ASYNC_URL) as saver:
        await saver.setup()
        cur = saver.conn.cursor()
        try:
            await cur.execute(
                "SELECT COUNT(*) FROM information_schema.COLLATIONS WHERE COLLATION_NAME='utf8mb4_0900_ai_ci'"
            )
            if not (await cur.fetchone())[0]:
                return
            await cur.execute(
                "SELECT TABLE_NAME, TABLE_COLLATION FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN "
                "('checkpoints','checkpoint_blobs','checkpoint_writes')"
            )
            for name, collation in await cur.fetchall():
                if collation != "utf8mb4_0900_ai_ci":
                    await cur.execute(
                        f"ALTER TABLE `{name}` CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
                    )
        finally:
            await cur.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()  # 系统配置缺失时启动即失败
    init_logger()
    logger.info("starting jp-ai agent api, model=%s", get_config().AGENT_MODEL)
    init_db()
    await _setup_checkpoint()
    worker = asyncio.create_task(worker_loop())
    reaper = asyncio.create_task(reaper_loop())
    try:
        yield
    finally:
        request_shutdown()
        await asyncio.gather(worker, reaper)
    logger.info("jp-ai agent api stopped")


def create_app() -> FastAPI:
    app = FastAPI(title="jp-ai agent api", lifespan=lifespan)
    app.include_router(task_router)
    app.include_router(conv_router)
    app.include_router(metadata_router)

    @app.get("/healthz", tags=["ops"])
    def healthz():
        return {"status": "ok"}

    return app


app = create_app()
