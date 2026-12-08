"""应用入口：只做组装，初始化统一放在 lifespan，import 本模块不产生副作用。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.infra import get_settings, init_db, init_logger, logger
from app.router import conv_router, metadata_router, task_router
from app.worker import reaper_loop, worker_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # 配置缺失时启动即失败
    init_logger()
    logger.info("starting jp-ai agent api, model=%s", settings.AGENT_MODEL)
    init_db()
    worker = asyncio.create_task(worker_loop())
    reaper = asyncio.create_task(reaper_loop())
    try:
        yield
    finally:
        for task in (worker, reaper):
            task.cancel()
        for task in (worker, reaper):
            try:
                await task
            except asyncio.CancelledError:
                pass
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
