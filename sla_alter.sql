-- ============================================================================
-- Urgency-Aware SLA Auto-Publish — standalone MySQL 8.0 migration
-- Run ONCE against whatsapp_notices (plain ADD COLUMN — no IF NOT EXISTS).
-- Idempotence is NOT provided by design: re-running errors on duplicate column.
-- ============================================================================
USE whatsapp_notices;

ALTER TABLE notices
    ADD COLUMN is_urgent            BOOLEAN       NOT NULL DEFAULT FALSE           AFTER routing_reason,
    ADD COLUMN review_status        VARCHAR(20)   NOT NULL DEFAULT 'PENDING'      AFTER is_urgent,
    ADD COLUMN pending_verification BOOLEAN       NOT NULL DEFAULT FALSE          AFTER review_status,
    ADD COLUMN verification_reason  VARCHAR(500)  NULL                             AFTER pending_verification,
    ADD COLUMN queued_at            DATETIME      NULL                             AFTER verification_reason,
    ADD COLUMN auto_published_at    DATETIME      NULL                             AFTER queued_at,
    ADD INDEX idx_notices_sla (review_status, queued_at);

-- Backfill: every existing row adopts the SLA lifecycle state that matches
-- its current review/publish state; queued_at falls back to received_at.
UPDATE notices SET queued_at = received_at WHERE queued_at IS NULL;

UPDATE notices SET review_status = 'PENDING'
WHERE status = 'PENDING_REVIEW';

UPDATE notices SET review_status = 'VERIFIED', pending_verification = FALSE
WHERE status IN ('PUBLISHED', 'REJECTED', 'ARCHIVED');

-- Backfill is_urgent for historic rows: any notice ever routed into the
-- URGENT_ACTION category (primary or secondary) counts as urgent.
UPDATE notices n
JOIN notice_categories nc ON nc.notice_id = n.id
JOIN categories c ON c.id = nc.category_id AND c.name = 'URGENT_ACTION'
SET n.is_urgent = TRUE;
