# Design

## Context

当前 `message_post`（router.py:19）与 `exec`（agent.py:89）均为同步实现并直接挂在 HTTP 请求上；checkpointer 以 `thread_id` 索引，而 `thread_id` 当前等同于 `conversation_id`。

## Goals / Non-Goals

**Goals:**
- 把 execute 变成有身份、可观测、可恢复的服务级任务
- 任务分发以 `agent_task` 表为唯一任务源，worker 扫表领取执行

**Non-Goals:**
- 不引入用户体系、鉴权或 RAG
- 不把现有同步 `exec` 改写成 async（保持同步，经 `to_thread` 接入）
- 不实现 workflow 接入与节点级重试

## Decisions

1. **任务状态机：五态模型，迁移受条件更新守卫**
   - 状态：`pending`、`running`（过渡态）；`succeeded`、`failed`、`cancelled`（终态）。`timeout` 不是状态，是事件。
   - 迁移表：

     | 当前状态 | 事件 | 守卫 | 动作 | 下一状态 |
     |---|---|---|---|---|
     | — | submit | 幂等键不存在 | 写 `agent_task(pending)` | pending |
     | pending | claim | `FOR UPDATE SKIP LOCKED` 锁住批量行 | 置 running、`updated_at=now()` | running |
     | running | step | `status='running'` | chunk 写入缓存 | running |
     | running | finish | `status='running'` | 缓存批量落库，写结果 | succeeded |
     | running | error | `status='running'` | 缓存兜底落库，写错误 | failed |
     | running | timeout | `updated_at < now() - N` | 缓存兜底落库，attempt+1，重置为 pending | pending |
     | pending / running | cancel | 非终态 | 缓存兜底落库，记取消原因 | cancelled |
     | failed / cancelled | retry（显式） | `attempt < max`，非自动触发 | attempt+1，重置为 pending | pending |

   - 不可逆点：首次批量落库（部分结果已存在，靠 `(task_id, attempt, seq)` 唯一键去重）；LLM 调用完成并计费（重试前确认该 attempt 是否已计费）。
   - 备选：仅保留 succeeded / failed 两个终态、取消并入 failed。放弃——取消是外部主动中止（不自动重试，用户可显式重试），失败是执行出错（可重试），合并会让指标与重试策略失真。

2. **任务分发不经队列：agent_task 表即任务源，行锁批量领取**
   - submitter 直接写表，worker 用 `SELECT ... FOR UPDATE SKIP LOCKED` 批量领取 pending 并置 running。
   - 备选：引入 Redis Stream 任务队列。放弃——单进程、峰值百级任务，抢任务不是瓶颈，队列只增加双写与消息丢失复杂度，吞吐收益为零。

3. **流式缓存：per-task Redis Stream，SSE 推送由独立 pump 任务游标增量拉取**
   - 结构：每个 task 一条 Redis Stream，key 含 task_id；chunk 作为 entry 用 `XADD` 追加，seq 存为 entry 字段，ID 单调递增。
   - worker 只写缓存（`XADD ... MAXLEN ~ N` 有界丢最旧）；SSE 推送与落库各自独立消费。
   - SSE 推送：每个 SSE 连接一个 pump 任务，用 `XREAD BLOCK 0 STREAMS key {cursor}` 只取 cursor 之后的新增 entry 推给前端，推完推进 cursor，不依赖写缓存动作触发。
   - 落库：每个执行步结束用 `XRANGE` 批量读缓存写 `agent_task_step`，成功后清缓存（见 Decision 5）。
   - 生命周期：worker 领取时创建，终态（成功 / 失败 / 取消 / 超时）落库清空后删除 key。
   - 前端 seq 不连续或重连时，从缓存（未落库）+ `agent_task_step`（已落库）按 `after_seq` 补齐。

4. **终态写回使用带条件的 UPDATE**
   - 一行 `WHERE status=...` 防止状态被覆盖即可，不引入额外并发机制。

5. **步骤缓存缓冲 + 批量落库**
   - 流式阶段 chunk 只进缓存（同时推 SSE），每个执行步结束后把该步缓存批量写 `agent_task_step`，成功后清缓存。
   - 兜底落库：失败、取消由 worker 把已缓存步骤落库再清缓存；超时由 reaper 落库。让用户看到失败前的产出。
   - `(task_id, attempt, seq)` 唯一键兜底重复 flush；先落库成功再清缓存，避免清而未落。

6. **reaper 扫描 updated_at 超时的 running 任务**
   - 不引入显式租约与心跳；超过阈值视为 worker 卡死或崩溃。
   - 超时时先把缓存中未落库步骤落库，再重置为 pending；timeout 是事件而非状态，worker 崩溃属于暂时故障，应重试而不是标记 failed。多 worker 高并发时再加显式租约。

7. **混合式执行：asyncio.to_thread 调用现有同步 exec**
   - 先完成解耦，再单独做 async 化，避免一次改动同时跨越 agent、DB driver 与 API 层。

8. **幂等键由客户端生成，agent_task 上唯一约束**
   - submitter 携带客户端生成的幂等键（UUID），`agent_task.dedupe_key` 建唯一索引；重复提交返回原 task_id。
   - 备选：服务端按 conv_id + 内容 hash 派生。放弃——同一内容重复发送是合法场景，客户端显式幂等键更准确。

## 数据模型

### agent_task

| 字段 | 类型 | 说明 |
|---|---|---|
| task_id | VARCHAR(26) | 主键，ULID |
| thread_id | VARCHAR(26) | 上下文容器（= conversation_id，checkpointer 的 thread_id） |
| status | VARCHAR(16) | pending / running / succeeded / failed / cancelled |
| attempt | INT | 重试次数 |
| dedupe_key | VARCHAR(64) | 幂等键，唯一 |
| user_content | TEXT | 完整输入 |
| result | JSON | 结果摘要 |
| error | TEXT | 失败信息 |
| cancel_reason | VARCHAR(64) | 取消原因 |
| created_at / started_at / finished_at / updated_at | DATETIME | 时间戳；updated_at 供 reaper 无进展检测 |

索引：`dedupe_key` 唯一；`(status, updated_at)`；`(thread_id, created_at)`。

### agent_task_step

| 字段 | 类型 | 说明 |
|---|---|---|
| id | VARCHAR(26) | 主键，ULID |
| task_id | VARCHAR(26) | 所属任务 |
| thread_id | VARCHAR(26) | 冗余，便于按上下文展示 |
| attempt | INT | 产生该步骤的尝试 |
| seq | INT | 尝试内序号，单调递增 |
| kind | VARCHAR(32) | user / assistant / system / tool / reasoning |
| payload | JSON | 结构化内容（content / thinking / tool_calls） |
| tokens | JSON | 可选，token 用量 |
| error | TEXT | 可选，该步骤失败信息 |
| created_at | DATETIME | 产生时间 |

唯一键 `(task_id, attempt, seq)`；索引 `(thread_id, seq)`。

## Risks / Trade-offs

- **进程重启** → pending 任务仍在 agent_task 表，worker 重启后继续领取；running 无进展的由 reaper 重置为 pending。
- **重试导致 agent_task_step 重复** → `(task_id, attempt, seq)` 唯一键兜底。
- **客户端断开但任务继续烧 token** → 提供独立 cancel 接口，并要求真正终止 LLM 调用。
- **pending 堆积** → agent_task 表自然排队；必要时在 submitter 限制并发数，不做任务淘汰。
- **STEP 每 chunk 查库**：当前每个 chunk 的 `transition(STEP)` 都查一次 task 状态做守卫，规模小可接受。待前端取消链路（SSE pump 断连 + cancel API）落地时统一优化：改为 worker 线程内内存标志（跨进程/多副本时用 Redis Pub/Sub 广播取消），DB 只在终态写。优化时机与 tasks 4.3 / 6.2 对齐，避免只顾做推送而遗漏。
- **同 thread 并发提交**：提交接口在应用层校验该 thread 是否已有 pending/running 任务，有则拒绝。B 端规模下"两人同时对同一会话发送"概率极低，应用层校验足够；已知竞态（两请求同时通过检查）会导致同 thread 两份 checkpoint 互相覆盖，后果可接受且概率极低，真发生后升级为 DB 约束（generated column + 唯一索引）不迟。前端同时禁用输入框 + 取消按钮做 UX 层配合。

## Migration Plan

1. 新增 `backend/sql/agent_task.sql`，不改动旧表。
2. 在 `repository.py` 增加 agent_task / agent_task_step 的 ORM 与 DAO。
3. 接入 worker（行锁批量领取）与 reaper，保持现有同步 exec 不变。
4. 接入 reaper 与查询/取消 API。
5. 前端切换到 task_id 轮询或订阅后，迁移历史 `message`：按 conversation 生成一个 synthetic task（status=succeeded），该会话的历史消息按 created_at 顺序转成 step（kind=user/assistant，seq 递增）；`conversation` 标题生成改为读 `agent_task_step` 的最后一条 user 步骤。确认后删除 `message` 表，`conversation` 保留为上下文容器。

## Open Questions

- `conversation` 是否重命名为 `thread`？本次先以 `thread_id` 作为字段名，表名延后统一修改。
