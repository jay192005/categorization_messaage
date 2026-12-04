-- =========================================================
-- WhatsApp Notice Classifier — Production Schema
-- MySQL 8.0+   utf8mb4 / utf8mb4_0900_ai_ci
-- Run this once to initialise or hard-reset the database.
-- WARNING: DROP TABLE statements will erase all existing data.
-- =========================================================

-- 0. DATABASE
-- =========================================================
CREATE DATABASE IF NOT EXISTS whatsapp_notices
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_ai_ci;

USE whatsapp_notices;

-- drop in dependency order
DROP TABLE IF EXISTS notice_categories;
DROP TABLE IF EXISTS notices;
DROP TABLE IF EXISTS categories;

-- =========================================================
-- 1. CATEGORIES  (static lookup — mirrors ML label set)
-- =========================================================
CREATE TABLE categories (
    id          INT UNSIGNED    AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(50)     NOT NULL UNIQUE,
    description VARCHAR(255)    NOT NULL,
    is_active   BOOLEAN         NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO categories (name, description) VALUES
    ('ACADEMICS',      'Exams, timetables, lectures, assignments, and curriculum updates.'),
    ('CAREERS',        'Internships, placement drives, recruiter notices, and aptitude tests.'),
    ('EVENTS',         'Hackathons, cultural fests, workshops, and symposiums.'),
    ('ADMINISTRATION', 'Fees, ID cards, scholarships, and official college documentation.'),
    ('URGENT_ACTION',  'Strict deadlines, immediate reporting requirements, and warnings.'),
    ('OTHER',          'Casual conversation, greetings, and unclassified system messages.');

-- =========================================================
-- 2. NOTICES  (core ingestion + AI routing)
-- =========================================================
CREATE TABLE notices (
    id                      INT UNSIGNED    AUTO_INCREMENT PRIMARY KEY,

    -- WhatsApp metadata
    whatsapp_message_id     VARCHAR(255)    NOT NULL UNIQUE,
    source_group            VARCHAR(255)    NULL,
    sender_name             VARCHAR(255)    NOT NULL,
    whatsapp_timestamp      BIGINT UNSIGNED NOT NULL,
    received_at             DATETIME        NOT NULL,

    -- Multi-modal content
    message_type            ENUM('TEXT','IMAGE','DOCUMENT','MIXED') NOT NULL DEFAULT 'TEXT',
    raw_text                TEXT            NULL,
    extracted_text          TEXT            NULL,
    media_mime_type         VARCHAR(100)    NULL,
    media_path              VARCHAR(512)    NULL,

    -- AI router output
    model_used              ENUM('SVM_TEXT','VISION_LAYOUTLM','OCR_FALLBACK','HYBRID') NOT NULL DEFAULT 'SVM_TEXT',
    top_confidence          DECIMAL(5,2)    NOT NULL
                                CHECK (top_confidence >= 0.00 AND top_confidence <= 100.00),
    routing_action          ENUM('AUTO_PUBLISH','AUTO_PUBLISH_DUAL','SEND_TO_ADMIN_QUEUE') NOT NULL,
    model_probabilities     JSON            NOT NULL,
    routing_reason          VARCHAR(500)    NULL,

    -- Dashboard state
    status                  ENUM('PUBLISHED','PENDING_REVIEW','REJECTED','ARCHIVED')
                                NOT NULL DEFAULT 'PENDING_REVIEW',
    reviewed_by             VARCHAR(100)    NULL,
    reviewed_at             DATETIME        NULL,

    -- Audit
    created_at              TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at              TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP
                                ON UPDATE CURRENT_TIMESTAMP,

    -- Indexes
    INDEX idx_dashboard_feed   (status, received_at DESC),
    INDEX idx_routing_queue    (routing_action, status),
    INDEX idx_whatsapp_timestamp (whatsapp_timestamp),
    INDEX idx_message_type     (message_type)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- =========================================================
-- 3. NOTICE_CATEGORIES  (many-to-many, supports dual-routing)
-- =========================================================
CREATE TABLE notice_categories (
    notice_id        INT UNSIGNED    NOT NULL,
    category_id      INT UNSIGNED    NOT NULL,
    confidence_score DECIMAL(5,2)    NOT NULL
                         CHECK (confidence_score >= 0.00 AND confidence_score <= 100.00),
    is_primary       BOOLEAN         NOT NULL DEFAULT FALSE,
    assigned_by      ENUM('AI_MODEL','ADMIN') NOT NULL DEFAULT 'AI_MODEL',

    PRIMARY KEY (notice_id, category_id),
    INDEX idx_category_lookup (category_id, notice_id),

    CONSTRAINT fk_nc_notice
        FOREIGN KEY (notice_id)   REFERENCES notices(id)     ON DELETE CASCADE,
    CONSTRAINT fk_nc_category
        FOREIGN KEY (category_id) REFERENCES categories(id)  ON DELETE RESTRICT

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
