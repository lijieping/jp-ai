# execution-trace Specification

## Purpose

为每次执行提供逐步、只追加的明细记录，使执行中和失败后的每一个环节都可回放、可定位，并支持按任务或按上下文两种查询视图。

## Requirements

### Requirement: 步骤缓存与批量落库
系统 SHALL 在流式执行阶段把步骤写入缓存并实时推送，在每个执行步完成后批量落库；任务失败、取消或超时时，已缓存的步骤 MUST 依然落库。落库成功后 SHALL 清除对应缓存。

#### Scenario: 流式阶段写入缓存
- **WHEN** worker 在处理过程中产生一个步骤
- **THEN** 该步骤进入缓存并实时推送，不立即写库

#### Scenario: 执行步结束批量落库
- **WHEN** 一个执行步完成
- **THEN** 该步缓存的步骤批量写入明细表，成功后清除缓存

#### Scenario: 失败、取消或超时兜底落库
- **WHEN** 任务失败、取消或超时
- **THEN** 已缓存但未落库的步骤依然写入明细表，并清除缓存

### Requirement: 步骤顺序与去重
每条明细 SHALL 以 (task_id, attempt, seq) 唯一标识并按 seq 排序，重试导致的重复写入 MUST NOT 产生重复记录，且每次尝试已落库的步骤 MUST 保留。

#### Scenario: 重试导致重复写入
- **WHEN** 任务重试后 worker 再次写入相同 attempt、相同 seq 的步骤
- **THEN** 唯一键阻止重复记录，原有步骤内容保持不变

#### Scenario: 保留失败尝试的产出
- **WHEN** 任务失败或崩溃后重试
- **THEN** 前一次尝试已落库的步骤保留，可通过 attempt 区分

#### Scenario: 按序查询步骤
- **WHEN** 查询某任务某次尝试的执行明细
- **THEN** 返回结果按 seq 升序排列

### Requirement: 结构化内容格式
明细的 payload SHALL 为结构化 JSON，kind MUST 区分 user、assistant、system、tool 与 reasoning，使不同形态的消息体可以共存。

#### Scenario: 含推理内容的回复
- **WHEN** 模型回复携带 reasoning 内容
- **THEN** payload 保留 reasoning 字段，且该步骤的 kind 标识其类型

#### Scenario: 多模态内容
- **WHEN** 用户输入包含文本与图片引用
- **THEN** payload 以内容块数组保存文本与外部资源引用，不在库中存储二进制

### Requirement: 双视图查询
系统 SHALL 支持按 task_id 查询执行详情，并支持按 thread_id 查询用于展示的序列。

#### Scenario: 定位失败步骤
- **WHEN** 某任务执行中途失败
- **THEN** 按 task_id 可查询到失败步骤的输入、输出与错误明细

#### Scenario: 聊天展示
- **WHEN** 前端需要渲染一个上下文的消息序列
- **THEN** 按 thread_id 查询返回按 seq 排列的可展示步骤

### Requirement: 流式推送与断线补齐
系统 SHALL 在执行过程中将新产生的步骤实时推送给订阅该任务的前端连接；前端检测到 seq 不连续或重连后 SHALL 能按 after_seq 补齐缺失步骤。

#### Scenario: 实时推送
- **WHEN** worker 产生一个新步骤且前端已订阅该任务
- **THEN** 前端在步骤产生后实时收到该步骤

#### Scenario: 断线补齐
- **WHEN** 前端重连且 last_seq 落后于最新步骤
- **THEN** 按 after_seq 查询返回所有缺失步骤，前端可接续展示
