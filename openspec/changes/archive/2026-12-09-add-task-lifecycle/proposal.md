# Proposal

## Why

当前每次 agent execute 同步挂在 HTTP 请求上，执行没有身份、没有生命周期记录；进程崩溃或客户端断开后既无法追踪也无法恢复。在接入 workflow 之前，需要先把"任务"从"一次请求"中剥离出来，形成可提交、可观测、可恢复的服务级边界；本次不涉及 workflow 本身。

## What Changes

- 重复提交同一请求返回原任务，不产生重复执行。
- 执行过程中的每一步（含推理、工具调用）逐步持久化，供实时推送与事后回放；原有的消息存储被新的逐步明细取代。
- 任务具备可追踪的生命周期：完成、失败、取消均为终态，失败或已取消任务可显式重试；执行中断的任务能被自动恢复，不会永久卡死。
- 新增任务查询、取消与重试 API。
- **BREAKING**: 对话接口从同步等待改为提交即返回 task_id、后台异步执行，前端改为轮询/订阅获取进度与结果。

## Capabilities

### New Capabilities

- `task-lifecycle`: 任务提交、幂等、状态流转、取消、重试与崩溃恢复的可观测生命周期
- `execution-trace`: 执行步骤明细的缓存、批量落库、去重、流式推送与按任务/上下文查询

### Modified Capabilities

## Impact

- 数据与表：`conversation` 保留为上下文容器（checkpointer 的 `thread_id`），`message` 由新的逐步明细表替代
- 后端：`router.py`（提交/查询/取消/重试 API）、`agent.py`（执行入口经 `to_thread` 接入）、`repository.py`（ORM 与 DAO）、`backend/sql/`（新增建表脚本）
- 前端：`web/src/api/chat/` 与 `web/src/pages/chat/`，从同步流改为 task_id 轮询或订阅
- 基础设施：不引入用户体系、鉴权或 RAG

