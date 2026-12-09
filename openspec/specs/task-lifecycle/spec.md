# task-lifecycle Specification

## Purpose

让一次 agent execute 成为有身份、可追踪、可恢复的服务级任务，前端提交后立即获得 task_id，后台执行并把状态变化持久化，使崩溃与重试不会留下永久卡住的任务。

## Requirements

### Requirement: 任务提交与幂等
系统 SHALL 在提交时创建 task 记录并立即返回 task_id，完整输入 MUST 在提交阶段即持久化，重复提交同一幂等键 MUST NOT 产生第二条任务。

#### Scenario: 新任务提交
- **WHEN** 提交者携带新的幂等键提交一次 execute
- **THEN** 系统创建状态为 pending 的 task 行并立即返回 task_id

#### Scenario: 重复提交
- **WHEN** 提交者再次使用已存在的幂等键提交
- **THEN** 系统返回原 task_id，不创建新任务

### Requirement: 状态流转受守卫约束
系统 SHALL 只在合法转换上改写 task 状态，领取与终态写回 MUST 使用数据库层的原子操作，防止状态被非法覆盖。

#### Scenario: 并发领取
- **WHEN** 多个 worker 同时批量领取 pending 任务
- **THEN** 行锁保证每个任务只被一个 worker 领取成功

#### Scenario: 终态不可回退
- **WHEN** 某任务已处于 succeeded 或 failed 或 cancelled 状态
- **THEN** 任何将其改回 running 的更新都被拒绝

### Requirement: 崩溃恢复
reaper SHALL 周期性扫描长时间无进展的 running 任务，先把缓存中未落库的步骤落库，再重置为 pending 供再次领取；超过最大重试次数的任务 MUST 被标记为 failed 并写入错误原因。

#### Scenario: worker 执行中崩溃
- **WHEN** worker 执行任务后崩溃且 updated_at 超过无进展阈值
- **THEN** reaper 把缓存中未落库步骤落库，将任务重置为 pending 并把 attempt 加一，使其可再次被领取

#### Scenario: 重试次数耗尽
- **WHEN** 某任务的 attempt 已达到最大重试次数后再次失败
- **THEN** 系统将其标记为 failed 并记录错误原因，不再重试

### Requirement: 取消与失败语义分离
系统 SHALL 把 cancelled 与 failed 作为不同的终态；取消 MUST 只对 pending 或 running 状态生效，且不被自动重试。

#### Scenario: 取消执行中的任务
- **WHEN** 提交者对 running 状态的任务发起取消
- **THEN** 任务变为 cancelled，记录取消原因，且不被 reaper 重试

#### Scenario: 取消已完成的任务
- **WHEN** 提交者尝试取消 succeeded 状态的任务
- **THEN** 系统拒绝该请求并保持状态不变

### Requirement: 失败任务重试
系统 SHALL 允许提交者显式对 failed 或 cancelled 任务发起重试，重试将任务重置为 pending 并使 attempt 加一，达到上限时 MUST 拒绝。

#### Scenario: 重试失败任务
- **WHEN** 提交者对 failed 任务发起重试
- **THEN** 任务重置为 pending，attempt 加一

#### Scenario: 重试达到上限
- **WHEN** 任务的 attempt 已达到上限仍发起重试
- **THEN** 系统拒绝重试并保持任务为 failed
