-- 对话域表结构，与 app/repository.py 中的 ORM 定义保持一致。
-- 执行方式（MySQL 容器）：
--   docker exec -i mysql mysql -uroot -ppassword123 ai_agent < backend/sql/conversation.sql

CREATE TABLE IF NOT EXISTS conversation (
    conv_id    VARCHAR(26)  NOT NULL COMMENT '会话 ID（ULID）',
    title      VARCHAR(255) NOT NULL DEFAULT '无标题对话' COMMENT '会话标题',
    status     SMALLINT     DEFAULT 1 COMMENT '1=正常，0=已删除（软删除）',
    created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    meta       JSON         NULL COMMENT '会话扩展信息',
    PRIMARY KEY (conv_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='会话表';
