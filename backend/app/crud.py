"""
crud.py — All SQL read/write operations against the 4-table MySQL schema.

Uses PyMySQL DictCursor throughout.  Every function accepts an open
pymysql.Connection (already inside a transaction; caller commits/rolls back).

media_url helper: turns a disk path like /app/uploads/abc.jpg → /uploads/abc.jpg
so the frontend can fetch it through the Nginx reverse proxy.
"""

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pymysql
import pymysql.cursors

from .config import settings


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _media_url(media_path: Optional[str]) -> Optional[str]:
    """Convert absolute disk path → /uploads/<filename> URL segment."""
    if not media_path:
        return None
    fname = os.path.basename(media_path)
    return f"/uploads/{fname}"


def _row_to_notice(row: dict, cats: List[dict], user_state: Optional[dict] = None) -> dict:
    """Merge a notices row + category list + optional user state into a response dict."""
    notice = dict(row)
    # Datetimes come back as datetime objects from DictCursor; keep them.
    notice["media_url"]    = _media_url(notice.get("media_path"))
    notice["categories"]   = cats
    notice["is_read"]      = user_state["is_read"]       if user_state else None
    notice["is_bookmarked"] = user_state["is_bookmarked"] if user_state else None
    # JSON field — PyMySQL returns it as a Python dict already when stored properly,
    # but may return a string on older servers; normalise.
    mp = notice.get("model_probabilities")
    if isinstance(mp, str):
        try:
            notice["model_probabilities"] = json.loads(mp)
        except Exception:
            notice["model_probabilities"] = None
    return notice


def _fetch_categories_for_notices(cur: pymysql.cursors.DictCursor, notice_ids: List[int]) -> Dict[int, List[dict]]:
    if not notice_ids:
        return {}
    placeholders = ",".join(["%s"] * len(notice_ids))
    cur.execute(f"""
        SELECT nc.notice_id, c.name, nc.confidence_score, nc.is_primary,
               nc.assigned_by, nc.assigned_at
        FROM notice_categories nc
        JOIN categories c ON c.id = nc.category_id
        WHERE nc.notice_id IN ({placeholders})
        ORDER BY nc.is_primary DESC, nc.confidence_score DESC
    """, notice_ids)
    result: Dict[int, List[dict]] = {}
    for r in cur.fetchall():
        nid = r["notice_id"]
        result.setdefault(nid, []).append({
            "name":             r["name"],
            "confidence_score": float(r["confidence_score"] or 0),
            "is_primary":       bool(r["is_primary"]),
            "assigned_by":      r["assigned_by"],
            "assigned_at":      r["assigned_at"],
        })
    return result


def _fetch_user_states(cur: pymysql.cursors.DictCursor, user_id: str, notice_ids: List[int]) -> Dict[int, dict]:
    if not user_id or not notice_ids:
        return {}
    placeholders = ",".join(["%s"] * len(notice_ids))
    cur.execute(f"""
        SELECT notice_id, is_read, is_bookmarked
        FROM user_notice_states
        WHERE user_id = %s AND notice_id IN ({placeholders})
    """, [user_id, *notice_ids])
    return {r["notice_id"]: {"is_read": bool(r["is_read"]), "is_bookmarked": bool(r["is_bookmarked"])}
            for r in cur.fetchall()}


# ---------------------------------------------------------------------------
# Category cache (populated once at startup)
# ---------------------------------------------------------------------------
_cat_id_cache: Dict[str, int] = {}


def load_category_cache(conn: pymysql.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM categories WHERE is_active = 1")
        for row in cur.fetchall():
            _cat_id_cache[row["name"]] = row["id"]


def get_cat_id(conn: pymysql.Connection, name: str) -> int:
    if name in _cat_id_cache:
        return _cat_id_cache[name]
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM categories WHERE name = %s", (name,))
        row = cur.fetchone()
    if not row:
        raise ValueError(f"Unknown category: {name!r}")
    _cat_id_cache[name] = row["id"]
    return row["id"]


# ---------------------------------------------------------------------------
# Notice insert (atomic: notices + notice_categories)
# ---------------------------------------------------------------------------

def insert_notice(conn: pymysql.Connection, fields: dict, route_result: dict) -> dict:
    """
    Atomically inserts a notice + its categories.
    Returns:
      {"status": "success", "notice_id": int, "routing": {...}}  on success
      {"duplicate": True, "message_id": str}                      on 1062
    """
    routing   = route_result["routing"]
    is_bypass = route_result["model_used"] == "BYPASSED"

    probs_json: Optional[str] = None
    if not is_bypass and route_result.get("probs"):
        probs_json = json.dumps(route_result["probs"])

    received = datetime.utcfromtimestamp(fields["timestamp"])

    sql = """
        INSERT INTO notices (
            whatsapp_message_id, source_group_id, source_group,
            sender_name, whatsapp_timestamp, received_at,
            message_type, raw_text, quoted_text, extracted_text,
            media_filename, media_mime_type, media_size_bytes, media_path,
            model_used, top_confidence, routing_action,
            model_probabilities, routing_reason, status
        ) VALUES (
            %(message_id)s,  %(source_group_id)s, %(source_group)s,
            %(sender_name)s, %(timestamp)s,       %(received_at)s,
            %(message_type)s, %(raw_text)s,       %(quoted_text)s,  %(extracted_text)s,
            %(media_filename)s, %(media_mime_type)s, %(media_size_bytes)s, %(media_path)s,
            %(model_used)s,  %(top_confidence)s,  %(routing_action)s,
            %(model_probabilities)s, %(routing_reason)s, %(status)s
        )
    """
    params = {
        "message_id":        fields["message_id"],
        "source_group_id":   fields.get("source_group_id"),
        "source_group":      fields.get("source_group"),
        "sender_name":       fields["sender_name"],
        "timestamp":         fields["timestamp"],
        "received_at":       received,
        "message_type":      route_result["message_type"],
        "raw_text":          fields.get("text") or None,
        "quoted_text":       fields.get("quoted_text") or None,
        "extracted_text":    route_result.get("extracted_text"),
        "media_filename":    fields.get("media_filename"),
        "media_mime_type":   fields.get("media_mime_type"),
        "media_size_bytes":  fields.get("media_size_bytes"),
        "media_path":        fields.get("media_path"),
        "model_used":        route_result["model_used"],
        "top_confidence":    0.0 if is_bypass else routing["top_confidence"],
        "routing_action":    routing["action"],
        "model_probabilities": probs_json,
        "routing_reason":    routing["reason"],
        "status":            routing["status"],
    }

    with conn.cursor() as cur:
        try:
            cur.execute(sql, params)
            notice_id = cur.lastrowid
        except pymysql.IntegrityError as e:
            if e.args[0] == 1062:
                conn.rollback()
                return {"duplicate": True, "message_id": fields["message_id"]}
            raise

        # Insert categories
        if not is_bypass:
            for name, score, is_primary in routing.get("categories", []):
                cat_id = get_cat_id(conn, name)
                cur.execute("""
                    INSERT INTO notice_categories
                        (notice_id, category_id, confidence_score, is_primary, assigned_by)
                    VALUES (%s, %s, %s, %s, 'AI_MODEL')
                """, (notice_id, cat_id, round(score, 2), is_primary))

    conn.commit()

    # ── Classification result log ────────────────────────────────────────
    cats       = [c[0] for c in routing.get("categories", [])]
    conf       = routing["top_confidence"]
    model      = route_result["model_used"]
    status_out = routing["status"]
    msg_type   = route_result["message_type"]
    snippet    = (fields.get("text") or "")[:60].replace("\n", " ")

    if is_bypass:
        icon = "⚡"
        cat_str = "BYPASSED"
        conf_str = ""
    elif status_out == "PUBLISHED" and len(cats) >= 2:
        icon = "✅"
        cat_str = f"{cats[0]}  +  {cats[1]}"
        conf_str = f"  {conf:.1f}%"
    elif status_out == "PUBLISHED":
        icon = "✅"
        cat_str = cats[0] if cats else "?"
        conf_str = f"  {conf:.1f}%"
    else:
        icon = "🕐"
        cat_str = cats[0] if cats else "?"
        conf_str = f"  {conf:.1f}%  → admin queue"

    print(
        f"\n{icon}  NEW NOTICE  #{notice_id}"
        f"\n   Category  : {cat_str}{conf_str}"
        f"\n   Model     : {model}  |  Type: {msg_type}"
        f"\n   From      : {fields.get('sender_name', '?')}  ({fields.get('source_group', '?')})"
        + (f"\n   Text      : \"{snippet}\"" if snippet else "")
    )
    # ────────────────────────────────────────────────────────────────────

    return {
        "status":     "success",
        "notice_id":  notice_id,
        "message_id": fields["message_id"],
        "routing": {
            "action":         routing["action"],
            "categories":     cats,
            "top_confidence": routing["top_confidence"],
            "status":         routing["status"],
            "reason":         routing["reason"],
            "model_used":     route_result["model_used"],
            "probabilities":  route_result.get("probs"),
        },
    }


# ---------------------------------------------------------------------------
# GET /api/categories/summary
# ---------------------------------------------------------------------------

def get_categories_summary(conn: pymysql.Connection, user_id: str) -> List[dict]:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT c.id, c.name, c.description,
                   COUNT(DISTINCT n.id) AS total_published,
                   COALESCE(SUM(CASE
                       WHEN NOT EXISTS (
                           SELECT 1 FROM user_notice_states s
                           WHERE s.user_id = %s AND s.notice_id = n.id AND s.is_read = 1
                       ) THEN 1 ELSE 0 END
                   ), 0) AS unseen_count
            FROM categories c
            LEFT JOIN notice_categories nc ON nc.category_id = c.id
            LEFT JOIN notices n ON n.id = nc.notice_id AND n.status = 'PUBLISHED'
            WHERE c.is_active = 1
            GROUP BY c.id, c.name, c.description
            ORDER BY c.id
        """, (user_id,))
        rows = cur.fetchall()

    # Fetch latest 3 preview notices per category
    result = []
    for r in rows:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT n.id, n.raw_text, n.received_at, n.message_type, n.media_filename,
                       n.media_path
                FROM notices n
                JOIN notice_categories nc ON nc.notice_id = n.id AND nc.category_id = %s
                WHERE n.status = 'PUBLISHED'
                ORDER BY n.received_at DESC
                LIMIT 3
            """, (r["id"],))
            previews = cur.fetchall()

        result.append({
            "id":              r["id"],
            "name":            r["name"],
            "description":     r["description"],
            "total_published": int(r["total_published"] or 0),
            "unseen_count":    int(r["unseen_count"] or 0),
            "preview_notices": [
                {
                    "id":           p["id"],
                    "raw_text":     p["raw_text"],
                    "received_at":  p["received_at"],
                    "message_type": p["message_type"],
                    "media_url":    _media_url(p.get("media_path")),
                }
                for p in previews
            ],
        })
    return result


# ---------------------------------------------------------------------------
# GET /api/notices
# ---------------------------------------------------------------------------

def get_notices(
    conn: pymysql.Connection,
    *,
    category:        Optional[str]  = None,
    message_type:    Optional[str]  = None,
    status:          Optional[str]  = None,
    unread_only:     bool           = False,
    bookmarked_only: bool           = False,
    dual_only:       bool           = False,
    sort:            str            = "newest",
    user_id:         Optional[str]  = None,
    limit:           int            = 50,
    offset:          int            = 0,
) -> Tuple[int, List[dict]]:
    where: List[str] = []
    params: List[Any] = []

    if status:
        where.append("n.status = %s")
        params.append(status)
    else:
        where.append("n.status = 'PUBLISHED'")

    if message_type:
        where.append("n.message_type = %s")
        params.append(message_type.upper())

    if category:
        cat_id = get_cat_id(conn, category.upper())
        where.append("""
            EXISTS (
                SELECT 1 FROM notice_categories nc2
                WHERE nc2.notice_id = n.id AND nc2.category_id = %s
            )
        """)
        params.append(cat_id)

    if dual_only:
        where.append("""
            (SELECT COUNT(*) FROM notice_categories nc3
             WHERE nc3.notice_id = n.id) >= 2
        """)

    if user_id and unread_only:
        where.append("""
            NOT EXISTS (
                SELECT 1 FROM user_notice_states s
                WHERE s.user_id = %s AND s.notice_id = n.id AND s.is_read = 1
            )
        """)
        params.append(user_id)

    if user_id and bookmarked_only:
        where.append("""
            EXISTS (
                SELECT 1 FROM user_notice_states s
                WHERE s.user_id = %s AND s.notice_id = n.id AND s.is_bookmarked = 1
            )
        """)
        params.append(user_id)

    where_sql = "WHERE " + " AND ".join(where) if where else ""
    order_sql  = "ORDER BY n.top_confidence DESC, n.received_at DESC" if sort == "confidence" else "ORDER BY n.received_at DESC"

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS cnt FROM notices n {where_sql}", params)
        total = cur.fetchone()["cnt"]

        cur.execute(f"SELECT n.* FROM notices n {where_sql} {order_sql} LIMIT %s OFFSET %s",
                    params + [limit, offset])
        rows = cur.fetchall()

    if not rows:
        return total, []

    ids = [r["id"] for r in rows]
    with conn.cursor() as cur:
        cats_map    = _fetch_categories_for_notices(cur, ids)
        states_map  = _fetch_user_states(cur, user_id or "", ids) if user_id else {}

    return total, [_row_to_notice(r, cats_map.get(r["id"], []), states_map.get(r["id"])) for r in rows]


# ---------------------------------------------------------------------------
# GET /api/notices/{notice_id}
# ---------------------------------------------------------------------------

def get_notice_by_id(conn: pymysql.Connection, notice_id: int, user_id: Optional[str] = None) -> Optional[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM notices WHERE id = %s", (notice_id,))
        row = cur.fetchone()
    if not row:
        return None
    with conn.cursor() as cur:
        cats_map   = _fetch_categories_for_notices(cur, [notice_id])
        states_map = _fetch_user_states(cur, user_id or "", [notice_id]) if user_id else {}
    return _row_to_notice(row, cats_map.get(notice_id, []), states_map.get(notice_id))


# ---------------------------------------------------------------------------
# GET /api/notices/search
# ---------------------------------------------------------------------------

def search_notices(
    conn: pymysql.Connection,
    q: str,
    user_id: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[int, List[dict]]:
    if len(q) >= 3:
        count_sql = """SELECT COUNT(*) AS cnt FROM notices
                       WHERE MATCH(raw_text, extracted_text, sender_name, source_group)
                             AGAINST (%s IN NATURAL LANGUAGE MODE)"""
        rows_sql  = """SELECT * FROM notices
                       WHERE MATCH(raw_text, extracted_text, sender_name, source_group)
                             AGAINST (%s IN NATURAL LANGUAGE MODE)
                       ORDER BY received_at DESC LIMIT %s OFFSET %s"""
        c_params  = (q,)
        r_params  = (q, limit, offset)
    else:
        p = f"%{q}%"
        count_sql = """SELECT COUNT(*) AS cnt FROM notices
                       WHERE raw_text LIKE %s OR extracted_text LIKE %s
                          OR sender_name LIKE %s OR source_group LIKE %s"""
        rows_sql  = """SELECT * FROM notices
                       WHERE raw_text LIKE %s OR extracted_text LIKE %s
                          OR sender_name LIKE %s OR source_group LIKE %s
                       ORDER BY received_at DESC LIMIT %s OFFSET %s"""
        c_params  = (p, p, p, p)
        r_params  = (p, p, p, p, limit, offset)

    with conn.cursor() as cur:
        cur.execute(count_sql, c_params)
        total = cur.fetchone()["cnt"]
        cur.execute(rows_sql, r_params)
        rows = cur.fetchall()

    if not rows:
        return total, []

    ids = [r["id"] for r in rows]
    with conn.cursor() as cur:
        cats_map   = _fetch_categories_for_notices(cur, ids)
        states_map = _fetch_user_states(cur, user_id or "", ids) if user_id else {}

    return total, [_row_to_notice(r, cats_map.get(r["id"], []), states_map.get(r["id"])) for r in rows]


# ---------------------------------------------------------------------------
# POST /api/notices/{id}/read
# ---------------------------------------------------------------------------

def upsert_read_state(conn: pymysql.Connection, notice_id: int, user_id: str, is_read: bool) -> None:
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO user_notice_states (user_id, notice_id, is_read, read_at, is_bookmarked)
            VALUES (%s, %s, %s, %s, FALSE)
            ON DUPLICATE KEY UPDATE
                is_read   = VALUES(is_read),
                read_at   = IF(VALUES(is_read) = 1, NOW(), read_at),
                updated_at = NOW()
        """, (user_id, notice_id, is_read, datetime.utcnow() if is_read else None))
    conn.commit()


# ---------------------------------------------------------------------------
# POST /api/notices/mark-all-read
# ---------------------------------------------------------------------------

def mark_all_read(conn: pymysql.Connection, user_id: str, category: Optional[str] = None) -> int:
    if category:
        cat_id = get_cat_id(conn, category.upper())
        sql = """
            INSERT INTO user_notice_states (user_id, notice_id, is_read, read_at, is_bookmarked)
            SELECT %s, n.id, 1, NOW(), FALSE
            FROM notices n
            JOIN notice_categories nc ON nc.notice_id = n.id AND nc.category_id = %s
            WHERE n.status = 'PUBLISHED'
            ON DUPLICATE KEY UPDATE is_read = 1, read_at = NOW(), updated_at = NOW()
        """
        p = (user_id, cat_id)
    else:
        sql = """
            INSERT INTO user_notice_states (user_id, notice_id, is_read, read_at, is_bookmarked)
            SELECT %s, id, 1, NOW(), FALSE FROM notices WHERE status = 'PUBLISHED'
            ON DUPLICATE KEY UPDATE is_read = 1, read_at = NOW(), updated_at = NOW()
        """
        p = (user_id,)

    with conn.cursor() as cur:
        cur.execute(sql, p)
        affected = cur.rowcount
    conn.commit()
    return affected


# ---------------------------------------------------------------------------
# POST /api/notices/{id}/bookmark
# ---------------------------------------------------------------------------

def toggle_bookmark(conn: pymysql.Connection, notice_id: int, user_id: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT is_bookmarked FROM user_notice_states
            WHERE user_id = %s AND notice_id = %s
        """, (user_id, notice_id))
        existing = cur.fetchone()

        if existing and existing["is_bookmarked"]:
            cur.execute("""
                UPDATE user_notice_states
                SET is_bookmarked = 0, updated_at = NOW()
                WHERE user_id = %s AND notice_id = %s
            """, (user_id, notice_id))
            new_state = False
        else:
            cur.execute("""
                INSERT INTO user_notice_states (user_id, notice_id, is_read, is_bookmarked)
                VALUES (%s, %s, FALSE, TRUE)
                ON DUPLICATE KEY UPDATE is_bookmarked = 1, updated_at = NOW()
            """, (user_id, notice_id))
            new_state = True
    conn.commit()
    return new_state


# ---------------------------------------------------------------------------
# PATCH /api/notices/revoke
# ---------------------------------------------------------------------------

def revoke_notice(conn: pymysql.Connection, wa_id: str) -> Optional[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM notices WHERE whatsapp_message_id = %s", (wa_id,))
        row = cur.fetchone()
        if not row:
            return None
        cur.execute("""
            UPDATE notices SET status = 'ARCHIVED',
                routing_reason = 'Revoked by sender on WhatsApp',
                updated_at = NOW()
            WHERE id = %s
        """, (row["id"],))
    conn.commit()
    return {"notice_id": row["id"], "whatsapp_message_id": wa_id}


def delete_notice(conn: pymysql.Connection, notice_id: int) -> Optional[dict]:
    """Permanently remove a notice and its dependent rows."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, whatsapp_message_id, media_path FROM notices WHERE id = %s",
            (notice_id,),
        )
        row = cur.fetchone()
        if not row:
            return None

        cur.execute("DELETE FROM user_notice_states WHERE notice_id = %s", (notice_id,))
        cur.execute("DELETE FROM notice_categories WHERE notice_id = %s", (notice_id,))
        cur.execute("DELETE FROM notices WHERE id = %s", (notice_id,))

    conn.commit()
    return {
        "notice_id": row["id"],
        "whatsapp_message_id": row["whatsapp_message_id"],
        "media_path": row["media_path"],
    }


# ---------------------------------------------------------------------------
# PATCH /api/notices/edit
# ---------------------------------------------------------------------------

def edit_notice(
    conn: pymysql.Connection,
    wa_id: str,
    new_text: str,
    new_routing: Optional[dict] = None,
) -> Optional[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, status FROM notices WHERE whatsapp_message_id = %s", (wa_id,))
        row = cur.fetchone()
        if not row:
            return None
        notice_id = row["id"]

        if new_routing:
            probs_json = json.dumps(new_routing["probs"]) if new_routing.get("probs") else None
            cur.execute("""
                UPDATE notices SET
                    raw_text          = %s,
                    is_edited         = 1,
                    edited_at         = NOW(),
                    model_used        = %s,
                    top_confidence    = %s,
                    routing_action    = %s,
                    model_probabilities = %s,
                    routing_reason    = %s,
                    updated_at        = NOW()
                WHERE id = %s
            """, (
                new_text or None,
                new_routing["model_used"],
                new_routing["routing"]["top_confidence"],
                new_routing["routing"]["action"],
                probs_json,
                new_routing["routing"]["reason"],
                notice_id,
            ))
            # Check if any ADMIN category assignment exists
            cur.execute("""
                SELECT COUNT(*) AS cnt FROM notice_categories
                WHERE notice_id = %s AND assigned_by = 'ADMIN'
            """, (notice_id,))
            has_admin = cur.fetchone()["cnt"] > 0

            if not has_admin:
                cur.execute("DELETE FROM notice_categories WHERE notice_id = %s", (notice_id,))
                for name, score, is_primary in new_routing["routing"].get("categories", []):
                    cat_id = get_cat_id(conn, name)
                    cur.execute("""
                        INSERT INTO notice_categories
                            (notice_id, category_id, confidence_score, is_primary, assigned_by)
                        VALUES (%s, %s, %s, %s, 'AI_MODEL')
                    """, (notice_id, cat_id, round(score, 2), is_primary))
        else:
            cur.execute("""
                UPDATE notices SET raw_text = %s, is_edited = 1, edited_at = NOW(), updated_at = NOW()
                WHERE id = %s
            """, (new_text or None, notice_id))

    conn.commit()
    return {"notice_id": notice_id, "is_edited": True, "edited_at": datetime.utcnow().isoformat()}


# ---------------------------------------------------------------------------
# GET /api/admin/queue
# ---------------------------------------------------------------------------

def get_admin_queue(conn: pymysql.Connection, limit: int = 50, offset: int = 0) -> Tuple[int, List[dict]]:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM notices WHERE status = 'PENDING_REVIEW'")
        total = cur.fetchone()["cnt"]
        cur.execute("""
            SELECT * FROM notices WHERE status = 'PENDING_REVIEW'
            ORDER BY received_at DESC LIMIT %s OFFSET %s
        """, (limit, offset))
        rows = cur.fetchall()

    if not rows:
        return total, []

    ids = [r["id"] for r in rows]
    with conn.cursor() as cur:
        cats_map = _fetch_categories_for_notices(cur, ids)

    return total, [_row_to_notice(r, cats_map.get(r["id"], [])) for r in rows]


# ---------------------------------------------------------------------------
# PATCH /api/admin/notices/{id}/review
# ---------------------------------------------------------------------------

def admin_review_notice(
    conn: pymysql.Connection,
    notice_id: int,
    action: str,
    reviewed_by: str,
    categories: Optional[List[str]] = None,
) -> Optional[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, status FROM notices WHERE id = %s", (notice_id,))
        row = cur.fetchone()
        if not row:
            return None

        status_map = {"approve": "PUBLISHED", "reject": "REJECTED", "archive": "ARCHIVED"}
        new_status = status_map[action]

        # Validate: primary != secondary
        if categories and len(categories) >= 2:
            if categories[0].upper() == categories[1].upper():
                raise ValueError("Primary and secondary categories must differ")

        cur.execute("""
            UPDATE notices SET
                status      = %s,
                reviewed_by = %s,
                reviewed_at = NOW(),
                updated_at  = NOW()
            WHERE id = %s
        """, (new_status, reviewed_by, notice_id))

        if categories:
            cur.execute("DELETE FROM notice_categories WHERE notice_id = %s", (notice_id,))
            for i, name in enumerate(categories):
                cat_id = get_cat_id(conn, name.upper())
                cur.execute("""
                    INSERT INTO notice_categories
                        (notice_id, category_id, confidence_score, is_primary, assigned_by)
                    VALUES (%s, %s, 100.0, %s, 'ADMIN')
                """, (notice_id, cat_id, i == 0))

    conn.commit()
    return {
        "notice_id":   notice_id,
        "status":      new_status,
        "reviewed_by": reviewed_by,
        "categories":  categories,
    }


# ---------------------------------------------------------------------------
# GET /api/admin/notices  (rejected + archived tab)
# ---------------------------------------------------------------------------

def get_admin_notices(
    conn: pymysql.Connection,
    statuses: List[str],
    limit: int = 50,
    offset: int = 0,
) -> Tuple[int, List[dict]]:
    if not statuses:
        statuses = ["REJECTED", "ARCHIVED"]
    placeholders = ",".join(["%s"] * len(statuses))
    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS cnt FROM notices WHERE status IN ({placeholders})", statuses)
        total = cur.fetchone()["cnt"]
        cur.execute(f"""
            SELECT * FROM notices WHERE status IN ({placeholders})
            ORDER BY updated_at DESC LIMIT %s OFFSET %s
        """, statuses + [limit, offset])
        rows = cur.fetchall()

    if not rows:
        return total, []

    ids = [r["id"] for r in rows]
    with conn.cursor() as cur:
        cats_map = _fetch_categories_for_notices(cur, ids)

    return total, [_row_to_notice(r, cats_map.get(r["id"], [])) for r in rows]


# ---------------------------------------------------------------------------
# GET /api/admin/analytics
# ---------------------------------------------------------------------------

def get_analytics(conn: pymysql.Connection) -> dict:
    with conn.cursor() as cur:
        # Per-category published counts
        cur.execute("""
            SELECT c.name, COUNT(DISTINCT n.id) AS cnt
            FROM categories c
            LEFT JOIN notice_categories nc ON nc.category_id = c.id
            LEFT JOIN notices n ON n.id = nc.notice_id AND n.status = 'PUBLISHED'
            GROUP BY c.id, c.name ORDER BY c.id
        """)
        by_category = {r["name"]: int(r["cnt"] or 0) for r in cur.fetchall()}

        # Per-pipeline counts (all statuses)
        cur.execute("""
            SELECT model_used, COUNT(*) AS cnt
            FROM notices
            GROUP BY model_used
        """)
        by_pipeline = {r["model_used"]: int(r["cnt"]) for r in cur.fetchall()}

        # Auto vs admin-reviewed counts
        cur.execute("""
            SELECT
                SUM(reviewed_by IS NULL AND status = 'PUBLISHED')  AS auto_published,
                SUM(reviewed_by IS NOT NULL AND status = 'PUBLISHED') AS admin_reviewed,
                COUNT(*) AS total
            FROM notices
        """)
        ratio_row = cur.fetchone()

        # Published today
        cur.execute("""
            SELECT COUNT(*) AS cnt FROM notices
            WHERE status = 'PUBLISHED' AND DATE(received_at) = CURDATE()
        """)
        today = cur.fetchone()["cnt"]

    return {
        "by_category":     by_category,
        "by_pipeline":     by_pipeline,
        "auto_published":  int(ratio_row["auto_published"] or 0),
        "admin_reviewed":  int(ratio_row["admin_reviewed"] or 0),
        "total_notices":   int(ratio_row["total"] or 0),
        "published_today": int(today or 0),
    }
