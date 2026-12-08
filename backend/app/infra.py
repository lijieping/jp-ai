"""进程级基础设施：配置、日志、数据库与 Redis 连接。

`Base` 在模块级创建，因此 import 模型不会连库；engine / sessionmaker 懒加载，
首次访问时才建立连接。初始化由 main.py 的 lifespan 显式调用。
"""

import logging
import threading
from functools import lru_cache
from logging.config import dictConfig

import redis
import redis.asyncio as aioredis
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    # ---------------- 通用 ----------------
    LOG_LEVEL: str = "INFO"
    MYSQL_URL: str
    MYSQL_ASYNC_URL: str
    # 百炼（通义）API Key，ChatTongyi 从环境变量读取
    DASHSCOPE_API_KEY: str

    # ---------------- Agent ----------------
    AGENT_MODEL: str = "qwen-max"
    # 上下文汇总 / 修剪
    AGENT_MSG_SUMMARY_MAX_BEFORE: int = 4000
    AGENT_MSG_SUMMARY_TO_KEEP: int = 15
    AGENT_MSG_TRIM_TO_KEEP: int = 15
    REDIS_URL: str


@lru_cache
def get_settings() -> Settings:
    """读取并校验配置；缺少必填项时启动阶段就会失败。"""
    return Settings()


_LOG_CONFIG = None


def init_logger():
    global _LOG_CONFIG
    settings = get_settings()

    # 动态构建配置字典
    _LOG_CONFIG = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "default",
                "stream": "ext://sys.stdout",
                "level": settings.LOG_LEVEL.upper(),
            },
        },
        "loggers": {
            "": {
                "handlers": ["console"],
                "level": settings.LOG_LEVEL.upper(),
            },
        },
    }

    dictConfig(_LOG_CONFIG)
    return logging.getLogger(__name__)


logger = logging.getLogger(__name__)

Base = declarative_base()

_engine: Engine | None = None
_session_factory: sessionmaker | None = None
_async_engine = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_db() -> None:
    global _engine, _session_factory, _async_engine, _async_session_factory
    if _engine is not None:
        return
    settings = get_settings()
    engine = create_engine(settings.MYSQL_URL, pool_recycle=300)
    _session_factory = sessionmaker(bind=engine, autoflush=True, expire_on_commit=True)
    _engine = engine
    async_engine = create_async_engine(settings.MYSQL_ASYNC_URL, pool_recycle=300)
    _async_session_factory = async_sessionmaker(bind=async_engine, autoflush=True, expire_on_commit=False)
    _async_engine = async_engine


def get_engine() -> Engine:
    if _engine is None:
        init_db()
    return _engine


def get_session() -> Session:
    if _session_factory is None:
        init_db()
    return _session_factory()


def get_async_session() -> AsyncSession:
    if _async_session_factory is None:
        init_db()
    return _async_session_factory()


_redis_client: redis.Redis | None = None
_async_redis_client: aioredis.Redis | None = None
_redis_lock = threading.Lock()


def get_redis_client() -> redis.Redis:
    """返回进程内共享的同步 Redis 客户端。"""
    global _redis_client
    settings = get_settings()
    if _redis_client is None:
        with _redis_lock:
            if _redis_client is None:
                _redis_client = redis.from_url(
                    settings.REDIS_URL,
                    encoding="utf-8",
                    decode_responses=True,
                    max_connections=20,
                )
    return _redis_client


def get_async_redis_client() -> aioredis.Redis:
    """返回进程内共享的异步 Redis 客户端。"""
    global _async_redis_client
    settings = get_settings()
    if _async_redis_client is None:
        with _redis_lock:
            if _async_redis_client is None:
                _async_redis_client = aioredis.from_url(
                    settings.REDIS_URL,
                    encoding="utf-8",
                    decode_responses=True,
                    max_connections=20,
                )
    return _async_redis_client
