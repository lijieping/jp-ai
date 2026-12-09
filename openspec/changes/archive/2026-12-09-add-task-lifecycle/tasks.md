# Tasks

## 1. 建表

- [x] 1.1 新增 `backend/sql/agent_task.sql`，定义 agent_task 与 agent_task_step 两表；agent_task 含 `dedupe_key` 唯一索引及 `(status, updated_at)`、`(thread_id, created_at)` 索引，agent_task_step 含 `(task_id, attempt, seq)` 唯一索引；执行建表命令确认结构生效

## 2. 数据访问层

- [x] 2.1 在 `repository.py` 增加 agent_task 与 agent_task_step 的 ORM 模型及 CRUD，并通过脚本验证建任务、按 thread 查询、按任务查询步骤均可执行
- [x] 2.2 为 finish、fail、cancel、retry 实现带条件的更新，并通过脚本验证终态不会被回退

## 3. 状态机框架

- [x] 3.1 定义 `TaskStatus` 枚举（pending / running / succeeded / failed / cancelled）与 `TaskEvent` 枚举（step / finish / error / timeout / cancel / retry）
- [x] 3.2 定义 `TransitionContext`：按事件携带数据（step→chunk，finish→result，error→error，cancel→reason，retry→reason）
- [x] 3.3 实现单一入口 `transition(task_id, event, ctx) -> status`：查转移表 → 守卫（条件 UPDATE + rowcount 校验）→ 动作 → 返回新状态；非法转换抛错

## 4. 任务分发与流式缓存

按依赖顺序：缓存基础设施（被依赖）先做，再做 worker 与流式推送。

### 4.1 Redis 基础设施（被依赖，先做）

- [x] 4.1.1 在 infra.py 常驻初始化 Redis 客户端（供流式缓存使用），通过连接测试验证 Redis 可用
- [x] 4.1.2 实现 per-task Redis Stream 缓存（key 含 task_id，chunk 用 `XADD` 追加、`MAXLEN ~` 有界），通过单元测试验证按 task 隔离、seq 有序

### 4.2 worker 执行

- [x] 4.2.1 实现 `submit(thread_id, dedupe_key, user_content, model)`：写 agent_task(pending)（含 dedupe_key 唯一约束）并返回 task_id
- [x] 4.2.2 实现 worker 领取 `claim_pending(limit)`：用 `SELECT ... FOR UPDATE SKIP LOCKED` 批量领取 pending 并置 running
- [x] 4.2.3 worker 领取后以原生 async `astream` 消费，产出 chunk 写入 Redis Stream 缓存（接 4.1.2），成功走 FINISH、异常走 ERROR

### 4.3 SSE 推送与落库

- [x] 4.3.1 实现 SSE pump 任务：每个 SSE 连接起一个 pump，用 `XREAD BLOCK` 按 cursor 增量拉取新 chunk 推给前端，通过一次对话验证步骤实时可见
- [x] 4.3.2 实现批量落库：每个执行步结束后把缓存批量写 agent_task_step，成功后清缓存，验证落库后缓存清空
- [x] 4.3.3 实现兜底落库：失败/取消由 worker、超时由 reaper，把已缓存步骤落库并清缓存，验证失败任务步骤可查

## 5. 崩溃恢复

- [x] 5.1 实现 reaper 后台协程，扫描 updated_at 超时无进展的 running 任务，先把缓存未落库步骤落库再重置为 pending 重试，通过模拟 worker 崩溃验证任务回到 pending、attempt 加一、崩溃前产出已落库

## 6. 查询、取消与重试 API

- [x] 6.1 增加任务详情与按会话分页查询接口，验证状态与步骤明细可查
- [x] 6.2 增加取消接口并验证仅 pending/running 可取消，且取消后不被 reaper 重试
- [x] 6.3 增加重试接口并验证 failed 任务重置为 pending 且 attempt+1，attempt 达上限时拒绝
- [x] 6.4 提交接口（submit）加应用层校验：同 thread 已有 pending/running 任务时拒绝；配合前端执行中禁用输入框 + 取消按钮。已知竞态可接受，真发生后升级为 DB 约束（见 design Risks）

## 7. 前端切换与清理

- [ ] 7.1 前端提交改为获取 task_id 并轮询/订阅状态，通过一次完整对话验证展示与执行结果一致
- [x] 7.2 迁移历史 message：库中本无 message 表（无数据可迁），SQL/ORM 定义已删；标题生成改为读 agent_task_step 最后一条 user 步骤；历史消息接口移到 /task/steps；conversation 表保留
