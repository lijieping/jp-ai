"""进程级基础设施：配置与日志。数据库访问见 repository，Redis 操作见 redis。"""

import logging
from functools import lru_cache
from logging.config import dictConfig

from pydantic import BaseModel
from pydantic_settings import (
    BaseSettings,
    JsonConfigSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    # ---------------- 通用 ----------------
    LOG_LEVEL: str = "INFO"
    MYSQL_ASYNC_URL: str

    REDIS_URL: str


@lru_cache
def get_settings() -> Settings:
    """读取并校验系统配置；缺少必填项时启动阶段就会失败。"""
    return Settings()


class LLMConfig(BaseModel):
    """单个模型的 OpenAI 兼容接入配置（name 由字典 key 承担）。"""

    openai_api_url: str
    openai_api_key: str


class Config(BaseSettings):
    """业务配置：从 .config（JSON）读取，环境变量可覆盖。"""

    model_config = SettingsConfigDict(json_file=".config", extra="ignore")

    AGENT_MODEL: str = "qwen-max"
    AGENT_MSG_SUMMARY_MAX_BEFORE: int = 4000
    AGENT_MSG_SUMMARY_TO_KEEP: int = 15
    AGENT_MSG_TRIM_TO_KEEP: int = 15
    llms: dict[str, LLMConfig] = {}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, env_settings, JsonConfigSettingsSource(settings_cls))


@lru_cache
def get_config() -> Config:
    """读取业务配置；.config 不存在时使用默认值。"""
    return Config()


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
