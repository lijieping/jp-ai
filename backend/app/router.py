"""API 路由与出入参模型：任务（task_router）、会话（conv_router）、元数据（metadata_router）。"""

import json
from datetime import UTC, datetime
from typing import Generic, List, TypeVar

from fastapi import APIRouter
from pydantic import BaseModel, Field, TypeAdapter, field_serializer
from sse_starlette import EventSourceResponse
from sse_starlette.sse import ServerSentEvent

from app import agent, repository, worker
from app import redis as redis_ops
from app.infra import get_config
from app.task_state import InvalidTransition, TaskEvent, TransitionContext, transition


def is_empty_string(s):
    """判断字符串是否为 None、空字符串或全是空格。"""
    if s is None or s.strip() == "":
        return True
    return False


def _utc(value: datetime) -> datetime:
    """数据库存的是 naive UTC；已带时区的则转换到 UTC。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


T = TypeVar("T")


class R(BaseModel, Generic[T]):
    """统一响应包装"""

    code: int = Field(..., description="业务错误码；200=成功")
    msg: str = Field(..., description="人类可读信息")
    data: T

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
        return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_config = {"from_attributes": True}


class TaskCreate(BaseModel):
    task_id: str
    thread_id: str
    content: str
    model: str

    model_config = {"from_attributes": True}


class TaskStepOut(BaseModel):
    id: str
    task_id: str
    seq: int
    kind: str
    payload: dict
    tokens: dict | None = None
    error: str | None = None
    created_at: datetime

    @field_serializer("created_at")
    def serialize_dt(self, value: datetime) -> str:
        return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")

    model_config = {"from_attributes": True}


class TaskOut(BaseModel):
    task_id: str
    thread_id: str
    status: str
    attempt: int
    user_content: str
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
        return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None

    model_config = {"from_attributes": True}


# 任务：独立于会话，无 /conversation 前缀
task_router = APIRouter(tags=["task"])


@task_router.post("/task", summary="提交执行任务")
async def task_create(body: TaskCreate):
    """提交一次任务：返回 task_id 供前端查询/订阅。"""
    try:
        task_id = await worker.submit(body.task_id, body.thread_id, body.task_id, body.content, body.model)
    except worker.TaskAlreadyActive:
        return R.fail(code=409000, msg="该会话已有任务在执行", data=None)
    return R.ok({"task_id": task_id})


@task_router.post("/task/{task_id}/title", summary="生成会话标题")
async def task_generate_title(task_id: str):
    """非流式：从 task 的输入生成会话标题；已有标题则直接返回。"""
    task = await repository.task_get_by_id(task_id)
    if task is None:
        return R.fail(code=404000, msg="任务不存在", data=None)
    conv = await repository.conv_get_by_id(task.thread_id)
    if conv is None:
        return R.fail(code=404000, msg="会话不存在", data=None)
    if conv.title not in (None, "", "无标题对话"):
        return R.ok(conv.title)
    question = "请根据以下提问内容生成一个不超过十个字的提问标题：" + task.user_content
    title = await agent.ainvoke(get_config().AGENT_MODEL, question)
    await repository.conv_update(conv_id=task.thread_id, title=title)
    return R.ok(title)


@task_router.get("/task/{task_id}/stream", summary="订阅任务流式输出")
async def task_stream(task_id: str, last_id: str = "0-0"):
    """SSE pump：按 cursor 增量读取该任务的 Stream，遇到 done 标记结束。"""
    key = f"task:steps:{task_id}"

    async def generate():
        cursor = last_id
        while True:
            result = await redis_ops.read_stream(key, cursor)
            if not result:
                continue
            for _stream, entries in result:
                for entry_id, fields in entries:
                    cursor = entry_id
                    payload = json.loads(fields["payload"])
                    if fields["kind"] == "done":
                        yield ServerSentEvent(event="done", data=json.dumps(payload, ensure_ascii=False))
                        return
                    chunk = {"id": entry_id, "seq": int(fields["seq"]), "kind": fields["kind"], "payload": payload}
                    yield ServerSentEvent(event="chunk", data=json.dumps(chunk, ensure_ascii=False))

    return EventSourceResponse(generate(), media_type="text/event-stream")


async def _task_out(task) -> TaskOut:
    steps = [TaskStepOut.model_validate(s) for s in await repository.task_step_list_by_task(task.task_id)]
    return TaskOut.model_validate(task).model_copy(update={"steps": steps})


@task_router.get("/task/{task_id}/detail", summary="查询任务状态与步骤明细")
async def task_detail(task_id: str):
    task = await repository.task_get_by_id(task_id)
    if task is None:
        return R.fail(code=404000, msg="任务不存在", data=None)
    return R.ok(await _task_out(task))


@task_router.post("/task/{task_id}/cancel", summary="取消任务")
async def task_cancel(task_id: str, reason: str = ""):
    try:
        status = await transition(task_id, TaskEvent.CANCEL, TransitionContext(reason=reason))
    except InvalidTransition as exc:
        return R.fail(code=409000, msg=f"无法取消: {exc}", data=None)
    return R.ok({"task_id": task_id, "status": status})


@task_router.post("/task/{task_id}/retry", summary="重试任务")
async def task_retry(task_id: str):
    try:
        status = await transition(task_id, TaskEvent.RETRY)
    except InvalidTransition as exc:
        return R.fail(code=409000, msg=f"无法重试: {exc}", data=None)
    return R.ok({"task_id": task_id, "status": status})


@task_router.get("/task/page", summary="按会话分页查询任务")
async def task_page(thread_id: str, cur_page: int = 1, page_size: int = 5):
    offset = (cur_page - 1) * page_size
    tasks = await repository.task_list_by_thread(thread_id, offset=offset, limit=page_size)
    total = await repository.task_count_by_thread(thread_id)
    out = [await _task_out(t) for t in tasks]
    return R.ok(Page(total=total, cur_page=cur_page, page_size=page_size, list=out))


@task_router.get("/task/steps", summary="查询会话的历史步骤")
async def task_steps(thread_id: str):
    steps = await repository.task_step_list_by_thread(thread_id)
    return R.ok([TaskStepOut.model_validate(s) for s in steps])


# 会话管理
conv_router = APIRouter(prefix="/conv", tags=["conversation"])


@conv_router.post("", summary="创建对话")
async def conversation_create():
    return R.ok(await repository.conv_create(meta={}))


@conv_router.put("/{conv_id}", summary="修改对话")
async def conversation_update(conv_id: str, body: ConvIn):
    await repository.conv_update(conv_id=conv_id, title=body.title)
    return R.ok("success")


@conv_router.get("/page", summary="查询对话列表")
async def conversation_page(cur_page: int = 1, page_size: int = 5):
    offset = (cur_page - 1) * page_size
    items = await repository.conv_list_all(offset=offset, limit=page_size)
    total = await repository.conv_count_all()
    return R.ok(
        Page(
            total=total,
            cur_page=cur_page,
            page_size=page_size,
            list=TypeAdapter(list[ConvOut]).validate_python(items),
        )
    )


@conv_router.get("/{conv_id}", summary="查询单个对话")
async def conversation_get(conv_id: str):
    conv = await repository.conv_get_by_id(conv_id)
    if conv is None:
        return R.fail(code=404000, msg="会话不存在", data=None)
    return R.ok(TypeAdapter(ConvOut).validate_python(conv))


@conv_router.delete("/{conv_ids}", summary="删除对话")
async def conversation_delete(conv_ids: str):
    if conv_ids.strip():
        id_list = [s.strip() for s in conv_ids.split(",") if s.strip()]
        if id_list:
            await repository.conv_delete(id_list)
    return R.ok("success")


# 元数据
metadata_router = APIRouter(prefix="/metadata", tags=["metadata"])


@metadata_router.get("/model-types", summary="获取模型类型列表")
def model_type_list():
    return R.ok(agent.get_llms())
