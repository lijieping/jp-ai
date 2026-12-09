-- Agent 任务域表结构，与 app/repository.py 中的 ORM 定义保持一致。
-- 执行方式（MySQL 容器）：
--   docker exec -i mysql mysql -uroot -ppassword123 ai_agent < backend/sql/agent_task.sql

CREATE TABLE IF NOT EXISTS agent_task (
    task_id       VARCHAR(64)  NOT NULL COMMENT '任务 ID（ULID/UUID）',
    thread_id     VARCHAR(26)  NOT NULL COMMENT '上下文容器 ID（= conversation_id，checkpointer thread_id）',
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending' COMMENT 'pending/running/succeeded/failed/cancelled',
    attempt       INT          NOT NULL DEFAULT 0 COMMENT '重试次数',
    dedupe_key    VARCHAR(64)  NOT NULL COMMENT '客户端生成的幂等键',
    user_content  TEXT         NOT NULL COMMENT '完整输入',
    model         VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '本次执行使用的模型名',
    result        JSON         NULL COMMENT '结果摘要',
    error         TEXT         NULL COMMENT '失败信息',
    cancel_reason VARCHAR(64)  NULL COMMENT '取消原因',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at    DATETIME     NULL COMMENT '开始执行时间',
    finished_at   DATETIME     NULL COMMENT '终态时间',
    updated_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (task_id),
    UNIQUE KEY uk_agent_task_dedupe_key (dedupe_key),
    KEY idx_agent_task_status_updated (status, updated_at),
    KEY idx_agent_task_thread_created (thread_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 执行任务表';

CREATE TABLE IF NOT EXISTS agent_task_step (
    id         VARCHAR(26)  NOT NULL COMMENT '步骤 ID（ULID）',
    task_id    VARCHAR(64)  NOT NULL COMMENT '所属任务 ID',
    thread_id  VARCHAR(26)  NOT NULL COMMENT '上下文容器 ID（冗余，便于按 thread 展示）',
    attempt    INT          NOT NULL COMMENT '产生该步骤的尝试',
    seq        INT          NOT NULL COMMENT '尝试内序号，单调递增',
    kind       VARCHAR(32)  NOT NULL COMMENT 'user/assistant/system/tool/reasoning',
    payload    JSON         NOT NULL COMMENT '结构化内容（content/thinking/tool_calls）',
    tokens     JSON         NULL COMMENT 'token 用量',
    error      TEXT         NULL COMMENT '该步骤失败信息',
    created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_agent_task_step_task_attempt_seq (task_id, attempt, seq),
    KEY idx_agent_task_step_thread_seq (thread_id, seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='Agent 执行步骤明细表';
