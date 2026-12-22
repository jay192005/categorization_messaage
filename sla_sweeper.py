"""
sla_sweeper.py — Urgency-Aware SLA Auto-Publish
------------------------------------------------
Every SLA_POLL_MINUTES the sweeper looks at notices sitting in the review
queue (review_status='PENDING'):

  * URGENT rows older than SLA_URGENT_MINUTES  → auto-published immediately,
    flagged pending_verification=1 so the admin sees an amber
    "Auto-posted • Awaiting Admin Verification" badge; a URGENT_ACTION
    category row is attached as a fallback so low-confidence / non-English
    urgent notices still surface in the Urgent box.
  * Normal rows older than SLA_NORMAL_MINUTES   → same auto-publish path.
  * Ultra-short / OTHER noise rows (like "Okay mam") are skipped so casual
    chatter never leaks onto the student board.

Admins later Confirm / Recategorize / Remove those items from the queue.
Recategorisations are logged to sla_feedback_log.csv for retraining.

All blocking DB work runs via asyncio.to_thread on a dedicated synchronous
engine (mysql+pymysql); the FastAPI event loop is never blocked.
"""

import asyncio
import csv
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text as sql_text

# ---------------------------------------------------------------------------
# Configuration (env-driven; docker-compose + .env provide the values)
# ---------------------------------------------------------------------------
def _flag(key: str, default: str = "true") -> bool:
    return os.getenv(key, default).strip().lower() in ("1", "true", "yes")

SLA_ENABLED        = _flag("SLA_AUTO_PUBLISH_ENABLED", "true")
SLA_URGENT_MINUTES = int(os.getenv("SLA_URGENT_MINUTES", "15"))
SLA_NORMAL_MINUTES = int(os.getenv("SLA_NORMAL_MINUTES", "240"))
SLA_POLL_MINUTES   = int(os.getenv("SLA_POLL_MINUTES", "2"))

# ---------------------------------------------------------------------------
# Synchronous engine (PyMySQL driver) — distinct from the async aiomysql
# engine used by the request path, so sweeps never contend for its pool.
# ---------------------------------------------------------------------------
from database import DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER
from urllib.parse import quote_plus

_SYNC_URL = (f"mysql+pymysql://{DB_USER}:{quote_plus(DB_PASSWORD)}"
             f"@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset=utf8mb4")
_sync_engine = create_engine(_SYNC_URL, pool_pre_ping=True, future=True)

# ---------------------------------------------------------------------------
# Feedback log (recategorisation audit for future retraining)
# ---------------------------------------------------------------------------
_FEEDBACK_LOG = Path(os.path.dirname(__file__)) / "sla_feedback_log.csv"
_FEEDBACK_HEADERS = [
    "timestamp_utc", "notice_id", "raw_text_preview",
    "old_category", "new_category", "action", "admin_email",
]

def _ensure_feedback_log():
    if not _FEEDBACK_LOG.exists():
        with _FEEDBACK_LOG.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(_FEEDBACK_HEADERS)

def append_feedback_log(notice_id: int, raw_text: Optional[str],
                         old_cat: str, new_cat: str,
                         action: str, admin_email: str = "sla_sweeper"):
    """Thread-safe CSV append (called from sync context only)."""
    _ensure_feedback_log()
    with _FEEDBACK_LOG.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([
            datetime.utcnow().isoformat(timespec="seconds"),
            notice_id,
            (raw_text or "").replace("\n", " ")[:80],
            old_cat, new_cat, action, admin_email,
        ])

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
_ROUTING_REASON_MAX = 497   # VARCHAR(500) with 3 chars spare for the appended tag

def _trim_routing_reason(existing: Optional[str], tag: str = " | sla_timeout_auto_publish") -> str:
    """Append tag to routing_reason without overflowing VARCHAR(500)."""
    base = (existing or "").rstrip()
    if tag in base:
        return base          # already tagged (idempotent)
    available = _ROUTING_REASON_MAX - len(tag)
    return base[:available] + tag


def format_verification_reason(routing_reason: Optional[str],
                                top_confidence: float,
                                is_urgent: bool,
                                waited_minutes: int) -> str:
    """Human-readable amber pill reason shown to the admin.

    Priority:
      1. non_english_script → Marathi/Hindi notice
      2. low confidence     → Low AI confidence — X%
      3. fallback           → Unreviewed timeout
    """
    rr = (routing_reason or "").lower()
    if "non_english" in rr:
        return "Marathi/Hindi notice — awaiting verification"
    if top_confidence < 40.0:
        return f"Low AI confidence — {top_confidence:.0f}%"
    sla = SLA_URGENT_MINUTES if is_urgent else SLA_NORMAL_MINUTES
    return (f"Unreviewed timeout — waited {waited_minutes} min "
            f"(SLA {sla} min, {'urgent' if is_urgent else 'normal'} path)")


def _pick_fallback_category(routing_reason: Optional[str],
                             top_confidence: float,
                             is_urgent: bool,
                             suggested_category: Optional[str]) -> str:
    """Category to assign to a notice that has none.

    Urgent with non-English routing or low confidence → URGENT_ACTION so it
    surfaces in the Urgent box immediately.
    Otherwise use the classifier's top suggestion, defaulting to OTHER.
    """
    rr = (routing_reason or "").lower()
    if is_urgent and ("non_english" in rr or top_confidence < 40.0):
        return "URGENT_ACTION"
    return (suggested_category or "OTHER").upper()


_NOISE_TEXTS = {
    "okay", "ok", "k", "kk", "noted", "thanks", "thank you", "tq", "ty",
    "yes", "no", "yep", "nope", "yup", "good morning", "gm", "gn",
    "good night", "noted sir", "okay sir", "okay mam", "noted mam",
    "ok sir", "ok mam", "thank you sir", "thank you mam",
}
_NOISE_MIN_CHARS = 20   # messages shorter than this are noise candidates


def _is_noise_row(raw_text: Optional[str],
                  suggested_category: Optional[str],
                  is_urgent: bool) -> bool:
    """True for ultra-short chatter that should NOT auto-publish."""
    if is_urgent:
        return False
    text = (raw_text or "").strip().lower()
    if not text:
        return True
    if len(text) < _NOISE_MIN_CHARS:
        return True
    if text in _NOISE_TEXTS:
        return True
    if (suggested_category or "").upper() == "OTHER" and len(text) < _NOISE_MIN_CHARS:
        return True
    return False


def _sweep_sync() -> int:
    """Blocking sweep — returns the number of notices auto-published."""
    published = 0
    with _sync_engine.begin() as conn:
        rows = conn.execute(sql_text("""
            SELECT n.id, n.is_urgent, n.source_group_id,
                   TIMESTAMPDIFF(MINUTE, n.queued_at, NOW()) AS waited,
                   n.routing_reason, n.top_confidence, n.raw_text,
                   (SELECT c.name FROM notice_categories nc
                    JOIN categories c ON c.id = nc.category_id
                    WHERE nc.notice_id = n.id AND nc.is_primary = 1
                    LIMIT 1) AS suggested_category
            FROM notices n
            WHERE n.review_status = 'PENDING'
              AND n.queued_at IS NOT NULL
              AND ( (n.is_urgent = 1 AND n.queued_at <= NOW() - INTERVAL :urgent_min MINUTE)
                 OR (n.is_urgent = 0 AND n.queued_at <= NOW() - INTERVAL :normal_min MINUTE) )
            ORDER BY n.is_urgent DESC, n.queued_at ASC
            LIMIT 50
        """), {"urgent_min": SLA_URGENT_MINUTES, "normal_min": SLA_NORMAL_MINUTES}).fetchall()

        now_sql = conn.execute(sql_text("SELECT NOW()")).scalar()
        print(f"  [SLA] sweep NOW={now_sql} urgent={SLA_URGENT_MINUTES}m "
              f"normal={SLA_NORMAL_MINUTES}m found={len(rows)} rows")

        for row in rows:
            (notice_id, is_urgent, sgid, waited,
             routing_reason, top_confidence, raw_text, suggested_category) = row

            is_urgent_bool  = bool(is_urgent)
            top_conf_float  = float(top_confidence or 0.0)
            waited_int      = int(waited or 0)

            # ── Noise guard: skip ultra-short chatter ──────────────────────
            if _is_noise_row(raw_text, suggested_category, is_urgent_bool):
                print(f"  [SLA] skip noise notice id={notice_id} text={repr((raw_text or '')[:40])}")
                continue

            verification_reason = format_verification_reason(
                routing_reason, top_conf_float, is_urgent_bool, waited_int)
            new_routing_reason  = _trim_routing_reason(routing_reason)

            # ── Conditional publish (concurrent admin win if rowcount=0) ───
            result = conn.execute(sql_text("""
                UPDATE notices
                SET status               = 'PUBLISHED',
                    routing_action       = 'AUTO_PUBLISH',
                    review_status        = 'AUTO_PUBLISHED',
                    pending_verification = 1,
                    auto_published_at    = NOW(),
                    verification_reason  = :vr,
                    routing_reason       = :rr
                WHERE id = :nid AND review_status = 'PENDING'
            """), {"vr": verification_reason, "rr": new_routing_reason, "nid": notice_id})

            if result.rowcount == 0:
                continue  # admin acted first — leave untouched

            # ── Urgent fallback category ────────────────────────────────────
            if is_urgent_bool:
                conn.execute(sql_text("""
                    INSERT INTO notice_categories
                        (notice_id, category_id, confidence_score, is_primary, assigned_by)
                    SELECT :nid, c.id, 100.00, 0, 'AI_MODEL'
                    FROM categories c
                    WHERE c.name = 'URGENT_ACTION'
                      AND NOT EXISTS (
                          SELECT 1 FROM notice_categories nc2
                          JOIN categories c2 ON c2.id = nc2.category_id
                          WHERE nc2.notice_id = :nid AND c2.name = 'URGENT_ACTION')
                    LIMIT 1
                """), {"nid": notice_id})

                has_primary = conn.execute(sql_text("""
                    SELECT 1 FROM notice_categories WHERE notice_id = :nid AND is_primary = 1 LIMIT 1
                """), {"nid": notice_id}).scalar()
                if not has_primary:
                    conn.execute(sql_text("""
                        UPDATE notice_categories nc
                        JOIN categories c ON c.id = nc.category_id AND c.name = 'URGENT_ACTION'
                        SET nc.is_primary = 1
                        WHERE nc.notice_id = :nid
                    """), {"nid": notice_id})

            # ── Feedback log for the auto-publish event ─────────────────────
            fallback = _pick_fallback_category(
                routing_reason, top_conf_float, is_urgent_bool, suggested_category)
            append_feedback_log(
                notice_id, raw_text,
                old_cat=suggested_category or "NONE",
                new_cat=fallback if is_urgent_bool else (suggested_category or "OTHER"),
                action="SLA_AUTO_PUBLISH",
            )

            published += 1
            print(f"⏱  SLA auto-published id={notice_id} "
                  f"(urgent={'yes' if is_urgent_bool else 'no'}, waited={waited_int}m, "
                  f"vr='{verification_reason[:55]}…')")
    return published


async def sweep_once() -> int:
    """Async entry point — the blocking sweep runs in a worker thread."""
    if not SLA_ENABLED:
        return 0
    return await asyncio.to_thread(_sweep_sync)


# ---------------------------------------------------------------------------
# Scheduler lifecycle — started once from main.py startup.
# ---------------------------------------------------------------------------
_scheduler = None


def start_scheduler() -> None:
    global _scheduler
    if not SLA_ENABLED:
        print("⏱  SLA auto-publish disabled (SLA_AUTO_PUBLISH_ENABLED != true)")
        return
    if _scheduler is not None:
        return
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    async def _job() -> None:
        try:
            await sweep_once()
        except Exception as e:               # never kill the scheduler
            print(f"⚠️  SLA sweep error: {e}")

    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.add_job(
        _job, "interval",
        minutes=max(1, SLA_POLL_MINUTES),
        id="sla_sweeper", replace_existing=True,
        max_instances=1, coalesce=True, misfire_grace_time=30,
    )
    _scheduler.start()
    print(f"⏱  SLA sweeper started (urgent={SLA_URGENT_MINUTES}m, "
          f"normal={SLA_NORMAL_MINUTES}m, poll={SLA_POLL_MINUTES}m)")
