# TODO

按优先级和依赖关系排列，想到新的再补。

## 可靠性

- [ ] 断点重连：解决不可逆操作的幂等问题（重试时避免重复执行已产生副作用的操作）

## 当前 change 遗留（从 add-task-lifecycle 移出）

- [ ] 后续可考虑用 asyncmy 连接池替代 checkpoint"每次执行一条连接"
- [ ] step 落库粒度：当前每个 token 一行 `agent_task_step`，且 `_flush_entries` 逐行 commit（假批量）；改为按 super-step 聚合 + 真批量 INSERT
- [ ] 断线补拉接口 `GET /task/{id}/steps?after_seq=N`：当前靠 Stream TTL + DB 历史，暂不需要；如有多客户端/长断线场景再加

## Agent 能力

- [ ] agent 支持 workflow 调用 llm 和自主规划两种执行模式
- [ ] 升级为 deep agent（Deep Agents / harness：规划、文件系统、subagent、上下文管理）
- [ ] 上下文压缩优化：当前实现（SummarizationMiddleware + 滑动窗口）过于简单，需要更完善的策略（分层摘要、工具输出 offload、按重要性保留等）
- [ ] 场景化配置：将系统提示词 / model type 选择 / tool 选择等聚合成"场景"配置；agent 层不再关注这些，由上层入参传入"场景"。**须在接入多模态剪辑场景之前完成**，做完后可顺滑接入
  - 升级绑定 Langflow 流程：助手支持自主规划 Langflow 流程和场景所需内容；支持用户将自主规划过的流程沉淀为固定场景
  - agent 接到 task 后的决策链：① 用户传了固定场景 → 直接用；② 用户没传但能匹配到某个固定场景 → 直接用；③ 都不行 → 反问让用户补充信息；④ 信息齐全 → 直接开始规划并执行

## 代码结构

- [ ] worker / task_state / agent 三者职责不清晰，常出现跨层混入职责（如 worker 里塞了执行链细节、task_state 里塞了缓存副作用、agent 里混了模型注册表与中间件）。后续需重新划清边界

## 基础设施

- [ ] 选型配置中心（ZooKeeper / Nacos / etcd），学习分布式算法；后期接管本地 env 配置，并将 model-types 元数据放到配置中心

## 模型与知识

- [ ] 学 LLM 的训练与推理原理、API 调用与返回格式，以及 JSON Schema 等常见问题
- [ ] 模型思考模式调研与部署：搞清 reasoning / 非 reasoning 两种模式的 API 返回差异（`reasoning_content` vs `content`、流式 delta 结构、多轮时思考是否回传、带工具时的规则），对比通义（ChatTongyi）与 DeepSeek V4 Pro 的支持情况
- [ ] 产品决策：助手是否两种模式都支持（用户可切换思考开关），还是固定一种；据此决定 `astream` 是否需要分流 reasoning / answer 两通道，以及前端是否做灰色折叠思考区

## 产品能力

- [ ] 助手支持多模态输入与输出（依赖：先完成"场景化配置"，否则接入不顺畅）

## 前端 task 展示约定（已确认）

- user / ai 是 UI 层抽象：user bubble 取 `kind == "user"` 的 step（提交任务时与 task 一起写入，`payload.content` 即 user_content）；assistant bubble 由 steps 聚合
- step 的 `kind` 有 `user` / `assistant` / `tool`（`done` 只写 Redis Stream 不落库）；正文/推理靠 `payload.node` + `payload.type` 区分
- AI 正文判定：每轮取最后一个 `payload.node == "model"` 的 step（`updates` 模式 model 节点的 content 是完整回复；多轮 tool 调用时取最后一个）
- 推理节点：`kind == "tool"` / `payload.type == "node_update"`（以及 Stream 里 `messages` 模式的逐字 token），灰色、带 node 标题、可折叠
- `messages`（逐字 token，只进 Stream）与 `updates`（model 完整回复，只进 DB）是不同内容，不做去重
- 历史走 `GET /task/steps?thread_id=`（含 user step；按 `created_at` 排序、`seq` 兜底），流式走 `GET /task/{id}/stream`；按 `seq` 去重，`done` 收尾后刷新详情

## 前端待办

- [ ] 流式断线重连：目前 onerror 直接关闭，未用 `last_id` 续传
- [ ] 历史分页：`/task/steps` 一次返回整条会话，长会话需加分页或按需加载
