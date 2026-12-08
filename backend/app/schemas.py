"""对话域的出入参模型、统一响应与流式消息协议。"""

from datetime import UTC, datetime
from typing import Generic, List, TypeVar

from pydantic import BaseModel, Field, field_serializer


def is_empty_string(s):
    """
    判断字符串是否为None、空字符串或全是空格
    """
    if s is None or s.strip() == "":
        return True
    return False


T = TypeVar("T")


class R(BaseModel, Generic[T]):
    """统一响应包装"""

    code: int = Field(..., description="业务错误码；200=成功")
    msg: str = Field(..., description="人类可读信息")
    data: T

    # ---- 工厂方法 ----
    @staticmethod
    def ok(data: T = None, msg: str = "success") -> "R[T]":
        return R(code=200000, msg=msg, data=data)

    @staticmethod
    def fail(code: int = 500000, msg: str = "system error", data: T = None) -> "R[T]":
        return R(code=code, msg=msg, data=data)


class Page(BaseModel, Generic[T]):
    """分页数据包装类"""

    total: int = Field(..., description="总数")
    cur_page: int = Field(..., description="当前页码")
    page_size: int = Field(..., description="每页大小")
    # 字段名 list 会遮蔽内置类型，只能用 typing.List 规避
    list: List[T] = Field(..., description="数据列表")


# ---------------- 会话 ----------------
class ConvIn(BaseModel):
    title: str | None = None
    conv_id: str

    @field_serializer("title")
    def _title(self, value: str | None) -> str:
        return "无标题对话" if is_empty_string(value) else value

    model_config = {"from_attributes": True}


class ConvOut(ConvIn):
    meta: dict = Field(default_factory=dict)
    created_at: datetime

    @field_serializer("title")
    def _title(self, value: str | None) -> str:
        return "无标题对话" if is_empty_string(value) else value

    @field_serializer("created_at")
    def serialize_dt(self, value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_config = {"from_attributes": True}


# ---------------- 任务提交 ----------------
class TaskCreate(BaseModel):
    task_id: str
    thread_id: str
    content: str
    model: str

    model_config = {"from_attributes": True}


# ---------------- Agent 任务 ----------------
class TaskStepOut(BaseModel):
    seq: int
    kind: str
    payload: dict
    tokens: dict | None = None
    error: str | None = None
    created_at: datetime

    @field_serializer("created_at")
    def serialize_dt(self, value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_config = {"from_attributes": True}


class TaskOut(BaseModel):
    task_id: str
    thread_id: str
    status: str
    attempt: int
    model: str
    result: dict | None = None
    error: str | None = None
    cancel_reason: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    steps: list[TaskStepOut] = []

    @field_serializer("created_at", "started_at", "finished_at")
    def serialize_dt(self, value: datetime | None) -> str | None:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None

    model_config = {"from_attributes": True}
