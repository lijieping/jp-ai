# AGENTS.md

## 项目定位

这个项目**用于学习 Agent 开发，也用于复习面试 AI Agent 开发岗位**。当前代码规模虽小、
只保留纯粹的 Agent 对话 API，但**追求技术先进性与复杂度**：讨论方案时要主动对标中大型团队的
生产环境，把一致性、并发、可观测性、安全和成本纳入考虑，而不是停留在玩具实现。

RAG / 知识库、用户管理、鉴权等功能都已刻意移除，不要重新引入。

## 技术演进方向（中长期）

后续会逐步扩展，讨论方案时主动把这些方向纳入考量：

- **多模型选择**：模型名 → 模型类型 → `BaseChatModel` 的两层映射，逐步接入更多 SDK。
- **多 Agent 实现切换**：用 `AgentType` 注册表按类型取 agent 实现（目前仅 langchain），
  后续引入 crewai 等多份实现。
- **多 Agent 架构**：探索多 agent 协作、DeepAgent、harness 等形态。
- **生产安全护栏**：人工审批（human-in-the-loop）、LLM 结果检查、越权与注入防护。
- **可靠性与成本**：幂等、失败重试与异常处理、token 消耗优化、可观测性。

可勾选的落地清单见根目录 `TODO.md`（执行完一项勾一项，想到新项再补）；本节只保留方向性描述。

## 与 AI 协作的方式（重要）

- **不要大跨度生成**：不要一次性大改多个模块、不要直接铺开完整功能。把任务拆成小步，
  每步只做一件事，做完即停。
- **引导理解优先**：遇到实现方案时，先讲清概念、原理、取舍与业界通用做法（例如 LangGraph 的
  `thread_id` / checkpoint、SSE 流式协议、幂等键与事务边界、中间件的作用），再动手改。
  目标是让用户学会并能举一反三，而不是替用户写完。
- **主动暴露生产问题**：即使当前是简化实现，也要指出生产环境会遇到的坑（失败重试、幂等、
  长事务、客户端断开、token 成本、安全护栏等），说明当前为何可接受、以后如何补。
- **先确认再动手**：当需求存在多种实现路径、或改动会跨越多个文件时，先列出选项并征求用户意见。
- **保持最小干扰**：只改当前任务涉及的文件；不要顺手重构、不要加抽象层、不要补无关功能。
- **不引入被删掉的复杂度**：不要再添加 RAG、向量库、OCR、用户体系、JWT/鉴权或访客限流。
  上面"技术演进方向"列出的能力不在此列。
- **验证要到位**：每次改动后运行相关检查（见下方命令），确认通过后再报告。

## 设计文档（OpenSpec / spec-first）

- 跨文件的新特性或架构调整用 OpenSpec 管理。实现前先读 `openspec/specs/` 中相关 capability 的当前 spec，
  再读 `openspec/changes/` 中对应 change 的 proposal / specs / design / tasks，不要凭对话记忆动手。
- 流程：`openspec new change <name>` → proposal → specs → design → tasks → 实施 → `openspec archive <name>`。
  archive 会把 delta 合并进 `openspec/specs/`，并把 change 移入 `openspec/changes/archive/`。
- spec 只写 what（可观测行为、验收场景），how（表结构 / 类名 / 库版本）放 design.md，实施清单放 tasks.md。
- 结构校验：`openspec validate <name> --strict`。spec 是意图记录，**不保证代码一致性**；一致性靠测试和 CI 验证。
- 小改动、bug 修复、一次性脚本不必建 change。

## 固定话术

每次**执行完任务**后，最后一句必须说：

> 我搞完了大哥！

（用户后续会补充要加入本文件的其他约定，收到后直接更新本文件。）

## 项目结构速览

- `backend/app/` 为扁平结构，按职责分文件：
  - `agent.py`（Agent 组装与中间件）、`checkpoint.py`（记忆持久化）
  - `router.py`（对话 API + 出入参模型 + 统一响应/分页）、`repository.py`（ORM 模型 + 数据访问）
  - `infra.py`（配置、日志、MySQL / Redis）
  - `main.py`：FastAPI 入口与 lifespan
- `backend/sql/`：对话域建表语句（`conversation.sql`）
- `openspec/`：spec-first 工作区（`specs/` 当前真相、`changes/` 在途变更、`archive/` 已归档）；
  opencode 通过 skill 加载，可用 `@openspec` 或自然语言触发

## 常用命令

```bash
cd backend
uv sync
uv run --env-file .env uvicorn app.main:app --reload --port 9000
uv run ruff check app
uv run ruff format --check app
# 手动建表（应用启动不再自动建表，需先执行）
docker exec -i mysql mysql -uroot -ppassword123 ai_agent < sql/conversation.sql
```

## 配置

配置分两层：

- **系统配置（`Settings`）**：`MYSQL_ASYNC_URL` / `REDIS_URL` / `LOG_LEVEL`，
  由启动命令 `--env-file .env` 注入，模板见 `backend/.env.example`
- **业务配置（`Config`）**：`AGENT_MODEL` / `AGENT_MSG_*` / `llms`（模型接入字典，key 为模型名，value 含 openai_api_url / openai_api_key），
  由 `Config` 从 `backend/.config`（JSON）自动读取，模板见 `backend/.config.example`；环境变量可覆盖文件值

两者均通过 `lru_cache` 的 getter 获取，改动需重启生效。
