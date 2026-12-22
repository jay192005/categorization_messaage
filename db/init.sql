-- ============================================================================
-- NoticeFlow — Docker bootstrap schema (MySQL 8.0+ init entrypoint)
-- Idempotent: safe on an empty OR already-initialised data volume.
-- Mirrors the canonical schema.sql (six tables + seeds, no queries).
-- ============================================================================

CREATE DATABASE IF NOT EXISTS whatsapp_notices
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_ai_ci;
USE whatsapp_notices;

-- 1. categories (static lookup — 6 ML labels)
CREATE TABLE IF NOT EXISTS categories (
    id          INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(50)  NOT NULL UNIQUE,
    description VARCHAR(255) NOT NULL,
    is_active   BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO categories (name, description) VALUES
    ('ACADEMICS',      'Exams, timetables, lectures, assignments, and curriculum updates.'),
    ('CAREERS',        'Internships, placement drives, recruiter notices, and aptitude tests.'),
    ('EVENTS',         'Hackathons, cultural fests, workshops, and symposiums.'),
    ('ADMINISTRATION', 'Fees, ID cards, scholarships, and official college documentation.'),
    ('URGENT_ACTION',  'Strict deadlines, immediate reporting requirements, and warnings.'),
    ('OTHER',          'Casual conversation, greetings, and unclassified system messages.');

-- 2. whatsapp_groups (auth registry: JID → group name + join code)
CREATE TABLE IF NOT EXISTS whatsapp_groups (
    id              INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source_group_id VARCHAR(128) NOT NULL UNIQUE,
    group_name      VARCHAR(255) NOT NULL,
    department      VARCHAR(100) NULL,
    join_code       VARCHAR(24)  NOT NULL UNIQUE,
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT IGNORE INTO whatsapp_groups (source_group_id, group_name, department, join_code)
VALUES ('120363412868566160@g.us', 'BE AI & DS Official', 'AI & DS', 'BEAIDS-2027');

-- 3. users (auth: 1 ADMIN + many STUDENTs per group)
CREATE TABLE IF NOT EXISTS users (
    id            INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    group_id      INT UNSIGNED NOT NULL,
    role          ENUM('ADMIN','STUDENT') NOT NULL DEFAULT 'STUDENT',

    email         VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,             -- bcrypt; never plain text

    full_name     VARCHAR(150) NOT NULL,
    roll_number   VARCHAR(50)  NULL,
    academic_year VARCHAR(30)  NULL,
    division      VARCHAR(20)  NULL,
    phone         VARCHAR(20)  NULL,

    is_active     BOOLEAN   NOT NULL DEFAULT TRUE,
    last_login_at DATETIME  NULL,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                            ON UPDATE CURRENT_TIMESTAMP,

    admin_group_lock INT UNSIGNED
        GENERATED ALWAYS AS (CASE WHEN role = 'ADMIN' THEN group_id ELSE NULL END)
        STORED,

    UNIQUE KEY uq_one_admin_per_group (admin_group_lock),
    UNIQUE KEY uq_group_roll_number (group_id, roll_number),
    INDEX idx_group_role (group_id, role, is_active),

    CONSTRAINT fk_users_group
        FOREIGN KEY (group_id) REFERENCES whatsapp_groups(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 4. notices (core multi-modal ingestion & AI routing)
CREATE TABLE IF NOT EXISTS notices (
    id                  INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,

    whatsapp_message_id VARCHAR(255)    NOT NULL UNIQUE,
    source_group_id      VARCHAR(128)    NULL,
    source_group         VARCHAR(255)    NULL,
    sender_name          VARCHAR(255)    NOT NULL,
    whatsapp_timestamp   BIGINT UNSIGNED NOT NULL,
    received_at          DATETIME        NOT NULL,    -- naive UTC

    message_type         ENUM('TEXT','IMAGE','DOCUMENT','VIDEO','AUDIO','POLL','MIXED','OTHER')
                                          NOT NULL DEFAULT 'TEXT',
    raw_text             TEXT            NULL,
    quoted_text          TEXT            NULL,
    extracted_text       TEXT            NULL,
    media_filename       VARCHAR(255)    NULL,
    media_mime_type      VARCHAR(100)    NULL,
    media_size_bytes     INT UNSIGNED    NULL,
    media_path           VARCHAR(512)    NULL,       -- disk path only, never Base64

    model_used           ENUM('SEMANTIC_TEXT','OCR_PIPELINE','HYBRID','BYPASSED',
                               'SVM_TEXT','VISION_LAYOUTLM','OCR_FALLBACK')
                                          NOT NULL DEFAULT 'SEMANTIC_TEXT',
    top_confidence       DECIMAL(5,2)    NOT NULL DEFAULT 0.00
                               CHECK (top_confidence BETWEEN 0.00 AND 100.00),
    routing_action       ENUM('AUTO_PUBLISH','AUTO_PUBLISH_DUAL','SEND_TO_ADMIN_QUEUE')
                                          NOT NULL,
    model_probabilities  JSON            NULL,       -- NULL when BYPASSED
    routing_reason       VARCHAR(500)   NULL,

    status               ENUM('PUBLISHED','PENDING_REVIEW','REJECTED','ARCHIVED')
                                          NOT NULL DEFAULT 'PENDING_REVIEW',
    is_edited            BOOLEAN         NOT NULL DEFAULT FALSE,
    edited_at            DATETIME        NULL,
    reviewed_by          VARCHAR(100)   NULL,
    reviewed_at          DATETIME        NULL,

    created_at           TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP
                                          ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_dashboard_feed     (status, received_at DESC),
    INDEX idx_routing_queue      (routing_action, status),
    INDEX idx_whatsapp_timestamp (whatsapp_timestamp),
    INDEX idx_message_type       (message_type),
    INDEX idx_source_group       (source_group_id),
    FULLTEXT INDEX ft_notice_search (raw_text, extracted_text, sender_name, source_group)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 5. notice_categories (dual-routing junction + active learning)
CREATE TABLE IF NOT EXISTS notice_categories (
    notice_id        INT UNSIGNED NOT NULL,
    category_id      INT UNSIGNED NOT NULL,
    confidence_score DECIMAL(5,2) NOT NULL DEFAULT 0.00
                         CHECK (confidence_score BETWEEN 0.00 AND 100.00),
    is_primary       BOOLEAN      NOT NULL DEFAULT FALSE,
    assigned_by      ENUM('AI_MODEL','ADMIN') NOT NULL DEFAULT 'AI_MODEL',
    assigned_at      TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
                                  ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (notice_id, category_id),
    INDEX idx_category_lookup (category_id, notice_id),
    INDEX idx_active_learning (assigned_by, assigned_at),

    CONSTRAINT fk_nc_notice
        FOREIGN KEY (notice_id)   REFERENCES notices(id)     ON DELETE CASCADE,
    CONSTRAINT fk_nc_category
        FOREIGN KEY (category_id) REFERENCES categories(id)  ON DELETE RESTRICT

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 6. user_notice_states (per-user unseen badges & bookmarks)
CREATE TABLE IF NOT EXISTS user_notice_states (
    user_id        VARCHAR(100) NOT NULL,
    notice_id      INT UNSIGNED NOT NULL,
    is_read        BOOLEAN       NOT NULL DEFAULT FALSE,
    read_at        DATETIME      NULL,
    is_bookmarked  BOOLEAN       NOT NULL DEFAULT FALSE,
    updated_at     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                 ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (user_id, notice_id),
    INDEX idx_user_bookmarks (user_id, is_bookmarked),
    INDEX idx_user_read      (user_id, is_read),

    CONSTRAINT fk_uns_notice
        FOREIGN KEY (notice_id) REFERENCES notices(id) ON DELETE CASCADE

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
