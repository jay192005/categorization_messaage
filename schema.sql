-- ============================================================================
-- NoticeFlow — CANONICAL MySQL Schema (MySQL 8.0+, utf8mb4/utf8mb4_0900_ai_ci)
-- Database: whatsapp_notices — SIX tables:
--   core : categories, notices, notice_categories, user_notice_states
--   auth : whatsapp_groups, users
--
-- SAFETY: fully idempotent (CREATE TABLE IF NOT EXISTS + INSERT IGNORE) —
-- safe to execute against the live database at any time; it changes nothing
-- that already exists (a rotated join_code is never overwritten by the seed).
--
-- Semantics encoded here:
--   * users.role is set ONLY by backend routes (setup-key admin register /
--     join-code student signup) — never accepted from clients.
--   * admin_group_lock (generated column) + uq_one_admin_per_group enforce
--     exactly ONE ADMIN per group; STUDENT rows are unlimited (NULL ignored).
--   * notices.whatsapp_message_id UNIQUE makes HTTP retry-after-timeout safe:
--     MySQL rejects the duplicate, FastAPI answers {"duplicate": true}.
--   * user_notice_states.user_id stores str(users.id) from the JWT
--     (VARCHAR(100) kept deliberately for backward compatibility).
--   * received_at is naive UTC — for IST in queries use:
--     DATE_ADD(n.received_at, INTERVAL 330 MINUTE)
--
-- CLEAN REBUILD: uncomment the DROP block (reverse dependency order).
-- Executing those drops destroys live data.
-- ============================================================================

CREATE DATABASE IF NOT EXISTS whatsapp_notices
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_0900_ai_ci;
USE whatsapp_notices;

-- DROP TABLE IF EXISTS user_notice_states;
-- DROP TABLE IF EXISTS notice_categories;
-- DROP TABLE IF EXISTS notices;
-- DROP TABLE IF EXISTS users;
-- DROP TABLE IF EXISTS whatsapp_groups;
-- DROP TABLE IF EXISTS categories;

-- ============================================================================
-- 1. categories — static lookup, the 6 ML classifier labels
-- ============================================================================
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

-- ============================================================================
-- 2. whatsapp_groups — auth registry: WhatsApp JID → group name + join code
--    join_code rotates via POST /api/admin/group/rotate-code
-- ============================================================================
CREATE TABLE IF NOT EXISTS whatsapp_groups (
    id              INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source_group_id VARCHAR(128) NOT NULL UNIQUE,   -- e.g. '120363412868566160@g.us'
    group_name      VARCHAR(255) NOT NULL,
    department      VARCHAR(100) NULL,
    join_code       VARCHAR(24)  NOT NULL UNIQUE,   -- e.g. 'BEAIDS-2027'
    is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Seed the targeted group (INSERT IGNORE preserves any rotated join code)
INSERT IGNORE INTO whatsapp_groups (source_group_id, group_name, department, join_code)
VALUES ('120363412868566160@g.us', 'BE AI & DS Official', 'AI & DS', 'BEAIDS-2027');

-- ============================================================================
-- 3. users — auth: 1 ADMIN + many STUDENTs per group
-- ============================================================================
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

    -- group_id for ADMINs, NULL for STUDENTs (UNIQUE ignores NULLs)
    admin_group_lock INT UNSIGNED
        GENERATED ALWAYS AS (CASE WHEN role = 'ADMIN' THEN group_id ELSE NULL END)
        STORED,

    UNIQUE KEY uq_one_admin_per_group (admin_group_lock),
    UNIQUE KEY uq_group_roll_number (group_id, roll_number),
    INDEX idx_group_role (group_id, role, is_active),

    CONSTRAINT fk_users_group
        FOREIGN KEY (group_id) REFERENCES whatsapp_groups(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ============================================================================
-- 4. notices — core multi-modal ingestion & AI routing
--    populated by POST /api/classify_payload | /api/classify_multipart
-- ============================================================================
CREATE TABLE IF NOT EXISTS notices (
    id                  INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,

    whatsapp_message_id VARCHAR(255)    NOT NULL UNIQUE,   -- retry-dedup guard
    source_group_id     VARCHAR(128)    NULL,              -- join key → whatsapp_groups
    source_group        VARCHAR(255)    NULL,
    sender_name         VARCHAR(255)    NOT NULL,
    whatsapp_timestamp  BIGINT UNSIGNED NOT NULL,          -- WhatsApp epoch seconds
    received_at         DATETIME        NOT NULL,          -- naive UTC (add 330 min for IST)

    message_type        ENUM('TEXT','IMAGE','DOCUMENT','VIDEO','AUDIO','POLL','MIXED','OTHER')
                                         NOT NULL DEFAULT 'TEXT',
    raw_text            TEXT            NULL,              -- WhatsApp caption
    quoted_text         TEXT            NULL,              -- replied-to message text
    extracted_text      TEXT            NULL,              -- PyMuPDF / RapidOCR / Office parser
    media_filename      VARCHAR(255)    NULL,
    media_mime_type     VARCHAR(100)    NULL,
    media_size_bytes    INT UNSIGNED    NULL,
    media_path          VARCHAR(512)    NULL,              -- disk path only, never Base64

    model_used          ENUM('SEMANTIC_TEXT','OCR_PIPELINE','HYBRID','BYPASSED',
                              'SVM_TEXT','VISION_LAYOUTLM','OCR_FALLBACK')
                                         NOT NULL DEFAULT 'SEMANTIC_TEXT',
    top_confidence      DECIMAL(5,2)    NOT NULL DEFAULT 0.00
                              CHECK (top_confidence BETWEEN 0.00 AND 100.00),
    routing_action      ENUM('AUTO_PUBLISH','AUTO_PUBLISH_DUAL','SEND_TO_ADMIN_QUEUE')
                                         NOT NULL,
    model_probabilities JSON            NULL,              -- NULL when BYPASSED
    routing_reason      VARCHAR(500)    NULL,

    status              ENUM('PUBLISHED','PENDING_REVIEW','REJECTED','ARCHIVED')
                                         NOT NULL DEFAULT 'PENDING_REVIEW',
    is_edited           BOOLEAN         NOT NULL DEFAULT FALSE,
    edited_at           DATETIME        NULL,
    reviewed_by         VARCHAR(100)   NULL,
    reviewed_at         DATETIME        NULL,

    created_at          TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP
                                         ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_dashboard_feed     (status, received_at DESC),
    INDEX idx_routing_queue      (routing_action, status),
    INDEX idx_whatsapp_timestamp (whatsapp_timestamp),
    INDEX idx_message_type       (message_type),
    INDEX idx_source_group       (source_group_id),
    FULLTEXT INDEX ft_notice_search (raw_text, extracted_text, sender_name, source_group)

) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ============================================================================
-- 5. notice_categories — dual-routing junction + active-learning audit
--    AI_MODEL rows on auto/pending publish; ADMIN rows on review override
-- ============================================================================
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

-- ============================================================================
-- 6. user_notice_states — per-user unseen badges & bookmarks
-- ============================================================================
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

-- ============================================================================
-- VERIFICATION QUERIES (read-only — safe any time)
-- ============================================================================

SELECT COUNT(*) AS notice_count FROM notices;
SHOW TABLES;                                            -- all six expected

SELECT id, name FROM categories ORDER BY id;            -- six ML labels
SELECT group_name, join_code, is_active FROM whatsapp_groups;
SELECT id, email, role, group_id, is_active FROM users ORDER BY id;

-- One-admin-per-group overview
SELECT g.id AS group_id, g.group_name, g.source_group_id, g.join_code,
       u.id AS admin_id, u.full_name AS admin_name, u.email AS admin_email,
       u.is_active AS admin_active, u.last_login_at
FROM whatsapp_groups g
LEFT JOIN users u ON u.group_id = g.id AND u.role = 'ADMIN'
ORDER BY g.id;

-- Latest 20 notices from the targeted group (received_ist = true IST)
SELECT n.id, n.sender_name, n.message_type, n.raw_text, n.status,
       n.model_used, n.top_confidence, n.routing_action,
       DATE_ADD(n.received_at, INTERVAL 330 MINUTE) AS received_ist,
       GROUP_CONCAT(c.name ORDER BY nc.is_primary DESC) AS categories
FROM notices n
LEFT JOIN notice_categories nc ON nc.notice_id = n.id
LEFT JOIN categories c ON c.id = nc.category_id
WHERE n.source_group_id = '120363412868566160@g.us'
GROUP BY n.id
ORDER BY n.received_at DESC
LIMIT 20;

-- Admin-review queue contents
SELECT id, message_type, model_used, top_confidence, routing_reason,
       DATE_ADD(received_at, INTERVAL 330 MINUTE) AS received_ist
FROM notices
WHERE status = 'PENDING_REVIEW'
ORDER BY received_at DESC;

-- ============================================================================
-- PASSWORD RESET (destructive — uncomment and paste a FRESH bcrypt hash).
-- Generate one with:
--   .venv\Scripts\python.exe -c "import bcrypt; print(bcrypt.hashpw(b'NewPassword@123', bcrypt.gensalt()).decode())"
-- ============================================================================
-- UPDATE users
-- SET password_hash = '$2b$12$PASTE_YOUR_HASH_HERE'
-- WHERE email = 'admin@beaids.edu';
