"""
main.py  —  WhatsApp Notice Classifier  (Production Backend, 100% CPU-only)
---------------------------------------------------------------------------
Endpoints
  POST  /classify_payload               JSON text/metadata → router → MySQL
  POST  /classify_multipart             Multipart binary upload → router → MySQL
  POST  /categorize                     Standalone semantic text test (no DB)
  GET   /health                         MySQL + tables + loaded models
  GET   /categories/summary             Per-category published/unseen counts (JWT-scoped)
  GET   /notices                        Filterable paginated feed (JWT-scoped)
  GET   /notices/search                 FULLTEXT search (JWT-scoped)
  POST  /notices/{id}/read              Upsert user_notice_states.is_read
  POST  /notices/mark-all-read          Mark all PUBLISHED read for a user
  POST  /notices/{id}/bookmark          Toggle bookmark
  PATCH /notices/revoke                 Archive by whatsapp_message_id (revoke)
  PATCH /notices/edit                   Update raw_text, re-classify, is_edited=True
  GET   /admin/queue                    PENDING_REVIEW notices (admin JWT, group-scoped)
  GET   /admin/students                 Student list with search/filter (admin JWT)
  PATCH /admin/students/{id}/status     Enable / disable a student account
  POST  /admin/group/rotate-code        Generate a new join_code
  PATCH /admin/notices/{id}/review      Approve / Reject / Archive + category override
  POST  /auth/admin/register            One-time admin setup (X-Registration-Key)
  POST  /auth/student/signup            Public student self-registration (join_code)
  POST  /auth/login                     Email+password → JWT
  GET   /auth/me                        Current user profile from JWT

model_used DB ENUM values:
  SEMANTIC_TEXT  — text classified by FastEmbed+LogReg
  OCR_PIPELINE   — image/scanned-PDF extraction → classifier
  HYBRID         — caption + extracted text combined, or boost triggered
  BYPASSED       — video-only / audio / unreadable / blocked binary
  (legacy: SVM_TEXT, VISION_LAYOUTLM, OCR_FALLBACK — still accepted)
"""

import asyncio
import os
import secrets
import shutil
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import (
    Depends, FastAPI, File, Form, Header, HTTPException, Query, Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute, compile_path
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, exists, func, or_, select, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth import (
    create_token, generate_join_code, hash_password,
    optional_user, require_admin, verify_password,
)
from classifier import classifier, evaluate_routing
from database import AsyncSessionLocal, Base, engine, get_db
from extractor import clean_plain_text, warm_ocr_engine
from models import (
    VALID_MESSAGE_TYPES, Category, Notice, NoticeCategory, UserNoticeState,
    User, WhatsAppGroup,
)
from router import route as router_route
from sla_sweeper import start_scheduler, append_feedback_log
from schemas import (
    AdminRegisterIn, CategorySummaryOut, CategoryTagOut, LoginIn,
    MessagePayload, NoticeListResponse, NoticeResponse, RecategorizeIn,
    ReviewRequest,
    RotateCodeOut, StudentListResponse, StudentRegisterIn, StudentStatusPatch,
    TextPayload, TokenOut, UserOut,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
UPLOADS_DIR = r"C:\Projects\messge_categorization\uploads"
os.makedirs(UPLOADS_DIR, exist_ok=True)

_extract_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="extract_worker")
_VALID_MSG_SET    = set(VALID_MESSAGE_TYPES)

# Optional admin key (X-Admin-Key header). Unset = open access.
ADMIN_KEY = os.getenv("ADMIN_KEY")
# One-time key guarding the Admin Setup route (X-Registration-Key header).
ADMIN_REG_KEY = os.getenv("ADMIN_REGISTRATION_KEY", "")

# In-memory bot heartbeat store (POST /api/bot/heartbeat)
_bot_heartbeat: Dict[str, Any] = {"ts": None, "payload": {}}
_BOT_ONLINE_WINDOW = 120  # seconds

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(title="WhatsApp Notice Classifier — AIDS Workspace")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000", "http://localhost:5173",
        "http://127.0.0.1:3000", "http://127.0.0.1:5173",
        "http://localhost:8443", "http://127.0.0.1:8443",
    ],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

# Serve uploaded media (images/PDFs) under /uploads — the frontend's
# media_url points here.
os.makedirs(UPLOADS_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOADS_DIR), name="uploads")


def _utcnow_naive() -> datetime:
    """Return current UTC as a naive datetime — matches MySQL DATETIME column."""
    from datetime import timezone as _tz
    return datetime.now(_tz.utc).replace(tzinfo=None)




@app.on_event("startup")
async def startup_event():
    global _cat_id_cache

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("✅ DB tables ready.")

    async with AsyncSessionLocal() as s:
        cats = (await s.execute(
            select(Category).where(Category.is_active == True)  # noqa: E712
        )).scalars().all()
        _cat_id_cache = {c.name: c.id for c in cats}
    print(f"✅ Category cache: {_cat_id_cache}")

    classifier.load()   # FastEmbed ONNX + LogisticRegression — CPU singleton
    warm_ocr_engine()   # RapidOCR — pre-load ONNX sessions at startup
    start_scheduler()   # SLA auto-publish sweeper (AsyncIOScheduler, once)


# ===========================================================================
# CRUD helpers
# ===========================================================================
async def _get_cat_id(name: str, db: AsyncSession) -> int:
    if name in _cat_id_cache:
        return _cat_id_cache[name]
    cat = (await db.execute(
        select(Category).where(Category.name == name))).scalar_one_or_none()
    if cat is None:
        raise ValueError(f"Unknown category: {name!r}")
    _cat_id_cache[name] = cat.id
    return cat.id


async def _insert_categories(notice_id: int, cats: List[tuple], db: AsyncSession):
    """Insert AI_MODEL-assigned category rows. cats = [(name, score, is_primary)]"""
    for name, score, is_primary in cats:
        db.add(NoticeCategory(
            notice_id=notice_id, category_id=await _get_cat_id(name, db),
            confidence_score=round(score, 2), is_primary=is_primary,
            assigned_by="AI_MODEL",
        ))


async def _persist_notice(payload_fields: dict, route_result: dict,
                           db: AsyncSession) -> dict:
    """
    Atomic insert of Notice + NoticeCategory rows.
    Returns the HTTP response dict.
    """
    routing    = route_result["routing"]
    is_bypass  = route_result["model_used"] == "BYPASSED"

    notice = Notice(
        whatsapp_message_id = payload_fields["message_id"],
        source_group_id     = payload_fields.get("source_group_id"),
        source_group        = payload_fields.get("source_group"),
        sender_name         = payload_fields["sender_name"],
        whatsapp_timestamp  = payload_fields["timestamp"],
        received_at         = datetime.fromtimestamp(
                                payload_fields["timestamp"],
                                tz=timezone.utc).replace(tzinfo=None),
        message_type        = route_result["message_type"],
        raw_text            = payload_fields.get("text") or None,
        quoted_text         = payload_fields.get("quoted_text") or None,
        extracted_text      = route_result["extracted_text"],
        media_filename      = payload_fields.get("media_filename"),
        media_mime_type     = payload_fields.get("media_mime_type"),
        media_size_bytes    = payload_fields.get("media_size_bytes"),
        media_path          = payload_fields.get("media_path"),
        model_used          = route_result["model_used"],
        top_confidence      = 0.0 if is_bypass else routing["top_confidence"],
        routing_action      = routing["action"],
        model_probabilities = None if is_bypass else route_result["probs"],
        routing_reason      = routing["reason"],
        status              = routing["status"],
        # Urgency-aware SLA lifecycle (all naive UTC)
        is_urgent            = bool(routing.get("is_urgent", False)),
        review_status        = "PENDING"    if routing["status"] == "PENDING_REVIEW" else "PUBLISHED",
        pending_verification = False,
        verification_reason  = None,
        queued_at            = _utcnow_naive() if routing["status"] == "PENDING_REVIEW" else None,
        auto_published_at    = None,    )
    db.add(notice)

    try:
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        if e.orig and e.orig.args and e.orig.args[0] == 1062:
            return {"duplicate": True, "message_id": payload_fields["message_id"]}
        raise

    if not is_bypass:
        await _insert_categories(notice.id, routing.get("categories", []), db)
        await db.flush()

    await db.commit()

    print(f"\n✅ SAVED id={notice.id}  model={route_result['model_used']}  "
          f"cats={[c[0] for c in routing.get('categories', [])]}  "
          f"conf={routing['top_confidence']}%  status={routing['status']}")

    return {
        "status":     "success",
        "message_id": payload_fields["message_id"],
        "routing": {
            "action":         routing["action"],
            "categories":     [c[0] for c in routing.get("categories", [])],
            "top_confidence": routing["top_confidence"],
            "status":         routing["status"],
            "reason":         routing["reason"],
            "model_used":     route_result["model_used"],
            "probabilities":  route_result["probs"],
        },
    }


# ===========================================================================
# POST /classify_payload — JSON text / metadata (no binary)
# ===========================================================================
@app.post("/classify_payload")
async def classify_payload(payload: MessagePayload, db: AsyncSession = Depends(get_db)):
    try:
        route_result = await router_route(
            caption          = payload.text or "",
            quoted_text      = payload.quoted_text,
            wa_type          = payload.message_type,
            media_path       = payload.media_path,
            media_mime_type  = payload.media_mime_type,
            media_filename   = payload.media_filename,
            media_size_bytes = payload.media_size_bytes,
            bypass_reason    = getattr(payload, "bypass_reason", None),
            loop_executor    = _extract_executor,
        )
        return await _persist_notice(payload.model_dump(), route_result, db)

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


# ===========================================================================
# POST /classify_multipart — binary file upload via multipart/form-data
# ===========================================================================
@app.post("/classify_multipart")
async def classify_multipart(
    db:               AsyncSession = Depends(get_db),
    message_id:       str           = Form(...),
    sender_name:      str           = Form(...),
    timestamp:        int           = Form(...),
    message_type:     str           = Form(default="TEXT"),
    source_group_id:  Optional[str] = Form(default=None),
    source_group:     Optional[str] = Form(default=None),
    text:             str           = Form(default=""),
    quoted_text:      Optional[str] = Form(default=None),
    media_filename:   Optional[str] = Form(default=None),
    media_mime_type:  Optional[str] = Form(default=None),
    media_size_bytes: Optional[int] = Form(default=None),
    bypass_reason:    Optional[str] = Form(default=None),
    file:             Optional[UploadFile] = File(default=None),
):
    """
    Receives binary files streamed as multipart/form-data from Node.js uploader.
    Saves the file to uploads/ with its original name (or message_id fallback),
    then passes the disk path through the router matrix.
    Never stores Base64 in the DB.
    """
    saved_path: Optional[str] = None
    tmp_path:   Optional[str] = None

    try:
        # ── Save uploaded binary to uploads/ ─────────────────────────────
        if file and file.filename:
            safe_name = "".join(
                c if c.isalnum() or c in "._-" else "_"
                for c in (media_filename or file.filename or message_id)
            )
            saved_path = os.path.join(UPLOADS_DIR, f"{message_id}_{safe_name}")

            # Stream to temp file first; rename only on success (atomic)
            with tempfile.NamedTemporaryFile(
                    dir=UPLOADS_DIR, delete=False, suffix=os.path.splitext(safe_name)[1]
            ) as tmp:
                tmp_path = tmp.name
                while chunk := await file.read(256 * 1024):   # 256 KB chunks
                    tmp.write(chunk)
            shutil.move(tmp_path, saved_path)
            tmp_path = None   # successfully moved

        payload_fields = {
            "message_id":       message_id,
            "sender_name":      sender_name,
            "source_group_id":  source_group_id,
            "source_group":     source_group,
            "timestamp":        timestamp,
            "text":             text,
            "quoted_text":      quoted_text,
            "media_filename":   media_filename or (file.filename if file else None),
            "media_mime_type":  media_mime_type or (file.content_type if file else None),
            "media_size_bytes": media_size_bytes,
            "media_path":       saved_path,
            "bypass_reason":    bypass_reason,
        }

        route_result = await router_route(
            caption          = text or "",
            quoted_text      = quoted_text,
            wa_type          = message_type,
            media_path       = saved_path,
            media_mime_type  = media_mime_type or (file.content_type if file else None),
            media_filename   = payload_fields["media_filename"],
            media_size_bytes = media_size_bytes,
            bypass_reason    = bypass_reason,
            loop_executor    = _extract_executor,
        )
        return await _persist_notice(payload_fields, route_result, db)

    except HTTPException:
        raise
    except Exception as e:
        await db.rollback()
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        # Clean up temp file if move failed
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ===========================================================================
# POST /categorize — standalone test (no DB write)
# ===========================================================================
@app.post("/categorize")
def categorize(payload: TextPayload):
    msg = clean_plain_text(payload.text)
    if not msg:
        raise HTTPException(status_code=400, detail="text cannot be empty.")
    res     = classifier.classify(msg)
    routing = evaluate_routing(res["probabilities"])
    return {
        "message":               msg,
        "predicted_category":    res["top_category"],
        "confidence_percentage": res["top_score"],
        "all_probabilities":     res["probabilities"],
        "boost_applied":         res["boost_applied"],
        "routing": {
            "action":     routing["action"],
            "categories": [c[0] for c in routing["categories"]],
            "status":     routing["status"],
        },
    }


# ===========================================================================
# GET /health
# ===========================================================================
@app.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        mysql_ok = True
    except Exception:
        raise HTTPException(status_code=503, detail="MySQL unreachable")

    rows   = (await db.execute(text(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE()"))).fetchall()
    tables = {r[0] for r in rows}

    # last synced = most recent notice received_at
    last_synced = (await db.execute(
        select(func.max(Notice.received_at)))).scalar_one()

    # bot online = heartbeat within the window
    bot_online = False
    if _bot_heartbeat["ts"] is not None:
        age = (datetime.utcnow() - _bot_heartbeat["ts"]).total_seconds()
        bot_online = age <= _BOT_ONLINE_WINDOW

    return {
        "status":         "ok" if mysql_ok else "degraded",
        "mysql":          "ok",
        "bot_online":     bot_online,
        "last_synced_at": last_synced.isoformat() if last_synced else None,
        "database":       os.getenv("DB_NAME", "whatsapp_notices"),
        "tables": {
            t: (t in tables) for t in
            ["categories", "notices", "notice_categories", "user_notice_states"]
        },
        "models": {
            "semantic_classifier": classifier._ready,
            "embed_model":  (classifier._meta or {}).get("embed_model"),
            "ocr_engine":   "rapidocr-onnxruntime (CPU)",
            "pdf_engine":   "pymupdf",
            "device":       "CPU",
        },
    }


# ===========================================================================
# GET /categories/summary
# ===========================================================================
@app.get("/categories/summary")
async def categories_summary(
    user_id: Optional[str] = Query(default=None, max_length=100),
    current_user: Optional[User] = Depends(optional_user),
    db: AsyncSession = Depends(get_db),
):
    # JWT user: user_id from token, scope to their group
    sgid = None
    if current_user is not None:
        user_id = str(current_user.id)
        sgid = current_user.group.source_group_id
    if not user_id:
        raise HTTPException(status_code=400,
                            detail="user_id required (or authenticate with Bearer token)")

    scope  = "AND n.source_group_id = :sgid" if sgid else ""
    params = {"uid": user_id}
    if sgid:
        params["sgid"] = sgid

    sql = text(f"""
        SELECT c.id, c.name, c.description,
               COUNT(n.id) AS total_published,
               COALESCE(SUM(CASE
                   WHEN n.id IS NOT NULL AND NOT EXISTS (
                       SELECT 1 FROM user_notice_states s
                       WHERE s.user_id = :uid AND s.notice_id = n.id AND s.is_read = 1
                   ) THEN 1 ELSE 0 END), 0) AS unseen_count
        FROM categories c
        LEFT JOIN notice_categories nc ON nc.category_id = c.id
        LEFT JOIN notices n ON n.id = nc.notice_id AND n.status = 'PUBLISHED' {scope}
        WHERE c.is_active = 1
        GROUP BY c.id, c.name, c.description
        ORDER BY c.id
    """)
    rows = (await db.execute(sql, params)).fetchall()

    # previews: 3 latest published notices per category
    previews_sql = text(f"""
        SELECT nc.category_id AS cid, n.id, n.raw_text, n.received_at,
               n.message_type, n.media_path
        FROM notice_categories nc
        JOIN notices n ON n.id = nc.notice_id
        WHERE n.status = 'PUBLISHED' {scope}
        ORDER BY n.received_at DESC
    """)
    preview_rows = (await db.execute(previews_sql, params)).fetchall()
    by_cat: Dict[int, list] = {}
    for r in preview_rows:
        cid, nid, raw, recv, mtype, mpath = r
        by_cat.setdefault(cid, []).append({
            "id":           nid,
            "raw_text":     raw,
            "received_at":  recv.isoformat() if recv else None,
            "message_type": mtype,
            "media_url":    f"/uploads/{os.path.basename(mpath)}" if mpath else None,
        })

    return [CategorySummaryOut(
        id=r[0], name=r[1], description=r[2],
        total_published=int(r[3]), unseen_count=int(r[4]),
        preview_notices=by_cat.get(r[0], [])[:3],
    ) for r in rows]


# ===========================================================================
# GET /notices
# ===========================================================================
@app.get("/notices", response_model=NoticeListResponse)
async def get_notices(
    db:              AsyncSession   = Depends(get_db),
    current_user:    Optional[User] = Depends(optional_user),
    category:        Optional[str]  = Query(default=None),
    message_type:    Optional[str]  = Query(default=None),
    status:          Optional[str]  = Query(default=None,
                        pattern="^(PUBLISHED|PENDING_REVIEW|REJECTED|ARCHIVED)$"),
    unread_only:     bool           = Query(default=False),
    bookmarked_only: bool           = Query(default=False),
    dual_only:       bool           = Query(default=False),
    sort:            str            = Query(default="newest",
                        pattern="^(newest|confidence)$"),
    user_id:         Optional[str]  = Query(default=None, max_length=100),
    limit:           int            = Query(default=50, ge=1, le=200),
    offset:          int            = Query(default=0, ge=0),
):
    # JWT user: user_id comes from the token, not the query string
    if current_user is not None:
        user_id = str(current_user.id)

    stmt = select(Notice)
    if status:
        stmt = stmt.where(Notice.status == status)
    else:
        # default feed: published notices only (pending lives in the admin queue)
        stmt = stmt.where(Notice.status == "PUBLISHED")
    # Group scoping — JWT users only see their own group's notices
    if current_user is not None:
        stmt = stmt.where(Notice.source_group_id == current_user.group.source_group_id)
    if message_type:
        mt = message_type.upper()
        if mt not in _VALID_MSG_SET:
            raise HTTPException(400, f"Invalid message_type: {message_type}")
        stmt = stmt.where(Notice.message_type == mt)
    if dual_only:
        stmt = stmt.where(Notice.routing_action == "AUTO_PUBLISH_DUAL")
    if category:
        cat_id = await _get_cat_id(category.upper(), db)
        stmt = stmt.where(exists(select(1).where(
            (NoticeCategory.notice_id  == Notice.id)
            & (NoticeCategory.category_id == cat_id))))
    if user_id and unread_only:
        stmt = stmt.where(~exists(select(1).where(
            (UserNoticeState.notice_id == Notice.id)
            & (UserNoticeState.user_id  == user_id)
            & (UserNoticeState.is_read  == True))))       # noqa: E712
    if user_id and bookmarked_only:
        stmt = stmt.where(exists(select(1).where(
            (UserNoticeState.notice_id    == Notice.id)
            & (UserNoticeState.user_id    == user_id)
            & (UserNoticeState.is_bookmarked == True))))  # noqa: E712

    order = (Notice.top_confidence.desc() if sort == "confidence"
             else Notice.received_at.desc())
    total = (await db.execute(
        select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows  = (await db.execute(
        stmt.order_by(order).offset(offset).limit(limit)
    )).scalars().all()

    user_states: Dict[int, dict] = {}
    if user_id and rows:
        ids = [n.id for n in rows]
        st  = (await db.execute(select(UserNoticeState).where(
            UserNoticeState.user_id == user_id,
            UserNoticeState.notice_id.in_(ids)))).scalars().all()
        user_states = {s.notice_id: {"is_read": s.is_read,
                                      "is_bookmarked": s.is_bookmarked} for s in st}

    return NoticeListResponse(total=total, limit=limit, offset=offset,
                              notices=[_to_response(n, user_states.get(n.id)) for n in rows])


# ===========================================================================
# GET /notices/search — FULLTEXT
# ===========================================================================
@app.get("/notices/search", response_model=NoticeListResponse)
async def search_notices(
    q:       str            = Query(..., min_length=1, max_length=255),
    current_user: Optional[User] = Depends(optional_user),
    user_id: Optional[str]  = Query(default=None, max_length=100),
    limit:   int             = Query(default=50, ge=1, le=200),
    offset:  int             = Query(default=0, ge=0),
    db:      AsyncSession    = Depends(get_db),
):
    q = q.strip()
    if not q:
        raise HTTPException(400, "Query cannot be empty.")

    # JWT user: user_id from token, scope to their group
    scope = ""
    if current_user is not None:
        user_id = str(current_user.id)
        scope = "AND source_group_id = :sgid"

    if len(q) >= 3:
        msql = text(f"""SELECT id FROM notices
                       WHERE MATCH(raw_text, extracted_text, sender_name, source_group)
                             AGAINST (:q IN NATURAL LANGUAGE MODE) {scope}
                       ORDER BY received_at DESC LIMIT :lim OFFSET :off""")
        csql = text(f"""SELECT COUNT(*) FROM notices
                       WHERE MATCH(raw_text, extracted_text, sender_name, source_group)
                             AGAINST (:q IN NATURAL LANGUAGE MODE) {scope}""")
        params = {"q": q, "lim": limit, "off": offset}
    else:
        msql = text(f"""SELECT id FROM notices
                       WHERE raw_text LIKE :p OR extracted_text LIKE :p
                          OR sender_name LIKE :p OR source_group LIKE :p {scope}
                       ORDER BY received_at DESC LIMIT :lim OFFSET :off""")
        csql = text(f"""SELECT COUNT(*) FROM notices
                       WHERE raw_text LIKE :p OR extracted_text LIKE :p
                          OR sender_name LIKE :p OR source_group LIKE :p {scope}""")
        params = {"p": f"%{q}%", "lim": limit, "off": offset}
    if current_user is not None:
        params["sgid"] = current_user.group.source_group_id

    total = (await db.execute(csql, params)).scalar_one()
    ids   = [r[0] for r in (await db.execute(msql, params)).fetchall()]
    if not ids:
        return NoticeListResponse(total=total, limit=limit, offset=offset, notices=[])

    rows = (await db.execute(
        select(Notice).where(Notice.id.in_(ids)).order_by(Notice.received_at.desc())
    )).scalars().all()

    user_states: Dict[int, dict] = {}
    if user_id:
        st = (await db.execute(select(UserNoticeState).where(
            UserNoticeState.user_id == user_id,
            UserNoticeState.notice_id.in_(ids)))).scalars().all()
        user_states = {s.notice_id: {"is_read": s.is_read,
                                      "is_bookmarked": s.is_bookmarked} for s in st}

    return NoticeListResponse(total=total, limit=limit, offset=offset,
                              notices=[_to_response(n, user_states.get(n.id)) for n in rows])


# ===========================================================================
# GET /notices/{notice_id} — single notice (with optional user state)
# ===========================================================================
@app.get("/notices/{notice_id}", response_model=NoticeResponse)
async def get_notice(
    notice_id: int,
    user_id:    Optional[str] = Query(default=None, max_length=100),
    db:         AsyncSession  = Depends(get_db),
):
    n = (await db.execute(
        select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")

    user_state = None
    if user_id:
        s = (await db.execute(select(UserNoticeState).where(
            UserNoticeState.user_id == user_id,
            UserNoticeState.notice_id == notice_id))).scalar_one_or_none()
        if s:
            user_state = {"is_read": s.is_read, "is_bookmarked": s.is_bookmarked}
    return _to_response(n, user_state)


# ===========================================================================
# POST /notices/{id}/read
# ===========================================================================
@app.post("/notices/{notice_id}/read")
async def mark_read(notice_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    body = await _json_body(request, required_user=True)
    is_read = bool(body.get("is_read", True))

    n = (await db.execute(select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")
    stmt = mysql_insert(UserNoticeState).values(
        user_id=body["user_id"], notice_id=notice_id,
        is_read=is_read,
        read_at=datetime.utcnow() if is_read else None)
    stmt = stmt.on_duplicate_key_update(
        is_read=is_read,
        read_at=datetime.utcnow() if is_read else None,
        updated_at=datetime.utcnow())
    await db.execute(stmt)
    await db.commit()
    return {"status": "read" if is_read else "unread", "notice_id": notice_id}


# ===========================================================================
# POST /notices/mark-all-read
# ===========================================================================
@app.post("/notices/mark-all-read")
async def mark_all_read(request: Request, db: AsyncSession = Depends(get_db)):
    body     = await _json_body(request, required_user=True)
    category = body.get("category")

    where = "status = 'PUBLISHED'"
    if category:
        where += (" AND id IN (SELECT notice_id FROM notice_categories nc "
                  "JOIN categories c ON c.id = nc.category_id "
                  "WHERE c.name = :cat)")

    sql = text(f"""
        INSERT INTO user_notice_states
            (user_id, notice_id, is_read, read_at, is_bookmarked, updated_at)
        SELECT :uid, id, 1, NOW(), 0, NOW() FROM notices WHERE {where}
        ON DUPLICATE KEY UPDATE is_read = 1, read_at = NOW(), updated_at = NOW()
    """)
    params = {"uid": body["user_id"]}
    if category:
        params["cat"] = str(category).upper()
    result = await db.execute(sql, params)
    await db.commit()
    return {"status": "all_read", "rows_affected": result.rowcount}


# ===========================================================================
# POST /notices/{id}/bookmark
# ===========================================================================
@app.post("/notices/{notice_id}/bookmark")
async def toggle_bookmark(notice_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    body = await _json_body(request, required_user=True)
    uid  = body["user_id"]
    n = (await db.execute(select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")

    existing = (await db.execute(select(UserNoticeState).where(
        UserNoticeState.user_id == uid,
        UserNoticeState.notice_id == notice_id))).scalar_one_or_none()

    if existing and existing.is_bookmarked:
        await db.execute(text(
            "UPDATE user_notice_states SET is_bookmarked=0, updated_at=NOW() "
            "WHERE user_id=:uid AND notice_id=:nid"),
            {"uid": uid, "nid": notice_id})
        state = False
    else:
        stmt = mysql_insert(UserNoticeState).values(
            user_id=uid, notice_id=notice_id, is_bookmarked=True)
        stmt = stmt.on_duplicate_key_update(
            is_bookmarked=True, updated_at=datetime.utcnow())
        await db.execute(stmt)
        state = True

    await db.commit()
    return {"status": "bookmarked" if state else "unbookmarked",
            "is_bookmarked": state}


# ===========================================================================
# PATCH /notices/revoke  — archive a revoked message
# ===========================================================================
@app.patch("/notices/revoke")
async def revoke_notice(request: Request, db: AsyncSession = Depends(get_db)):
    body = await _json_body(request)
    wa_id = body.get("whatsapp_message_id")
    if not wa_id:
        raise HTTPException(400, "whatsapp_message_id required")

    n = (await db.execute(select(Notice).where(
        Notice.whatsapp_message_id == wa_id))).scalar_one_or_none()
    if not n:
        return {"status": "not_found", "whatsapp_message_id": wa_id}

    n.status         = "ARCHIVED"
    n.routing_reason = "Revoked by sender on WhatsApp"
    await db.commit()
    return {"status": "archived", "notice_id": n.id, "whatsapp_message_id": wa_id}


# ===========================================================================
# PATCH /notices/edit  — re-classify edited message
# ===========================================================================
@app.patch("/notices/edit")
async def edit_notice(request: Request, db: AsyncSession = Depends(get_db)):
    body    = await _json_body(request)
    wa_id   = body.get("whatsapp_message_id")
    new_text = body.get("new_text", "")
    if not wa_id:
        raise HTTPException(400, "whatsapp_message_id required")

    n = (await db.execute(select(Notice).where(
        Notice.whatsapp_message_id == wa_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, f"Notice {wa_id!r} not found")

    # Update text fields
    n.raw_text  = new_text
    n.is_edited = True
    n.edited_at = datetime.utcnow()

    # Re-run classifier on the new text
    context = clean_plain_text(new_text or "")
    if context:
        from classifier import classifier as _clf, evaluate_routing as _er
        res     = _clf.classify(context)
        routing = _er(res["probabilities"])

        n.top_confidence      = routing["top_confidence"]
        n.routing_action      = routing["action"]
        n.model_probabilities = res["probabilities"]
        n.routing_reason      = routing["reason"]
        n.model_used          = "HYBRID" if res["boost_applied"] else "SEMANTIC_TEXT"

        # Update notice_categories — ONLY if all current rows are AI_MODEL
        existing_cats = (await db.execute(select(NoticeCategory).where(
            NoticeCategory.notice_id == n.id))).scalars().all()
        has_admin_cats = any(c.assigned_by == "ADMIN" for c in existing_cats)

        if not has_admin_cats:
            # Safe to overwrite — no manual admin overrides exist
            await db.execute(
                NoticeCategory.__table__.delete().where(
                    NoticeCategory.notice_id == n.id))
            await _insert_categories(n.id, routing.get("categories", []), db)

        # Update status to match new routing result
        if routing["status"] == "PUBLISHED" and n.status == "PENDING_REVIEW":
            n.status = "PUBLISHED"

    await db.commit()
    return {
        "status":        "edited",
        "notice_id":     n.id,
        "is_edited":     True,
        "edited_at":     n.edited_at.isoformat(),
        "new_routing":   routing if context else None,
    }


@app.get("/admin/students", response_model=StudentListResponse)
async def list_students(
    db:            AsyncSession = Depends(get_db),
    current_admin: Optional[User] = Depends(require_admin),
    search:        Optional[str] = Query(default=None, max_length=100,
                                         description="Filter by name, email or roll number"),
    academic_year: Optional[str] = Query(default=None, max_length=30),
    division:      Optional[str] = Query(default=None, max_length=20),
    is_active:     Optional[bool] = Query(default=None),
):
    """Admin-only: list students in the admin's group with optional filters."""
    if current_admin is None:
        raise HTTPException(status_code=403, detail="Admin JWT required for student directory")
    stmt = select(User).where(
        User.group_id == current_admin.group_id,
        User.role     == "STUDENT",
    )
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            or_(User.full_name.ilike(like),
                User.email.ilike(like),
                User.roll_number.ilike(like))
        )
    if academic_year:
        stmt = stmt.where(User.academic_year == academic_year)
    if division:
        stmt = stmt.where(User.division == division)
    if is_active is not None:
        stmt = stmt.where(User.is_active == is_active)
    stmt = stmt.order_by(User.full_name)
    rows = (await db.execute(stmt)).scalars().all()
    from schemas import StudentOut, StudentListResponse
    return StudentListResponse(
        total=len(rows),
        students=[StudentOut.model_validate(u) for u in rows],
    )


@app.patch("/admin/students/{student_id}/status")
async def update_student_status(
    student_id:    int,
    body:          StudentStatusPatch,
    db:            AsyncSession = Depends(get_db),
    current_admin: Optional[User] = Depends(require_admin),
):
    """Admin-only: enable or disable a student account in the admin's group."""
    if current_admin is None:
        raise HTTPException(status_code=403, detail="Admin JWT required")
    student = (await db.execute(
        select(User).where(User.id == student_id, User.role == "STUDENT")
    )).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    if student.group_id != current_admin.group_id:
        raise HTTPException(status_code=403, detail="Student belongs to a different group")
    student.is_active = body.is_active
    await db.commit()
    action = "enabled" if body.is_active else "disabled"
    print(f"{'✅' if body.is_active else '🔒'} STUDENT {action}  "
          f"id={student.id} email={student.email} by admin={current_admin.email}")
    return {"status": action, "student_id": student_id, "is_active": body.is_active}


@app.post("/admin/group/rotate-code", response_model=RotateCodeOut)
async def rotate_join_code(
    db:            AsyncSession = Depends(get_db),
    current_admin: Optional[User] = Depends(require_admin),
):
    """Admin-only: generate a new join_code for the group, invalidating the old one."""
    if current_admin is None:
        raise HTTPException(status_code=403, detail="Admin JWT required")
    group = current_admin.group
    for _ in range(5):
        new_code = generate_join_code(group.department or group.group_name)
        if new_code == group.join_code:
            continue
        group.join_code = new_code
        try:
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            new_code = None
    else:
        raise HTTPException(status_code=500, detail="Could not generate a unique join code")
    await db.commit()
    print(f"🔄 JOIN CODE ROTATED  group={group.group_name} new_code={group.join_code}"
          f" by admin={current_admin.email}")
    from schemas import RotateCodeOut
    return RotateCodeOut(join_code=group.join_code, group_name=group.group_name)


# ===========================================================================
# GET /admin/queue
# ===========================================================================
@app.get("/admin/queue", response_model=NoticeListResponse)
async def admin_queue(
    db:     AsyncSession = Depends(get_db),
    admin:  Optional[User] = Depends(require_admin),
    limit:  int          = Query(default=50, ge=1, le=200),
    offset: int          = Query(default=0, ge=0),
):
    # Group scoping: a JWT admin only sees their own group's pending notices
    sgid = admin.group.source_group_id if admin is not None else None
    # Queue = classic PENDING_REVIEW rows PLUS overdue SLA auto-published rows
    # still awaiting admin verification (pending_verification = TRUE).
    stmt = select(Notice).where(or_(
        Notice.status == "PENDING_REVIEW",
        Notice.pending_verification.is_(True),
    )).order_by(Notice.is_urgent.desc(), Notice.received_at.asc())
    if sgid:
        stmt = stmt.where(Notice.source_group_id == sgid)
    total = (await db.execute(
        select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows  = (await db.execute(stmt.offset(offset).limit(limit))).scalars().all()
    return NoticeListResponse(total=total, limit=limit, offset=offset,
                              notices=[_to_response(n) for n in rows])


# ===========================================================================
# PATCH /admin/notices/{id}/review
# ===========================================================================
def _assert_notice_ownership(n: Notice, admin: Optional[User]):
    """Group scoping shared by review + delete endpoints.
    Normalised JID compare; a NULL/blank notice group id counts as a legacy
    row that any admin of this deployment may manage (never blocked)."""
    if admin is None:
        return
    notice_gid = (n.source_group_id or "").strip().lower()
    admin_gid  = (admin.group.source_group_id or "").strip().lower()
    if notice_gid and notice_gid != admin_gid:
        raise HTTPException(status_code=403,
                            detail="This notice belongs to a different group")


@app.patch("/admin/notices/{notice_id}/review")
async def admin_review(
    notice_id: int, body: ReviewRequest, db: AsyncSession = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
):
    n = (await db.execute(select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")

    _assert_notice_ownership(n, admin)

    n.reviewed_by = (admin.full_name if admin is not None else None) or body.reviewed_by
    n.reviewed_at = datetime.utcnow()
    if   body.action == "approve": n.status = "PUBLISHED"
    elif body.action == "reject":  n.status = "REJECTED"
    elif body.action == "archive": n.status = "ARCHIVED"

    if body.categories:
        await db.execute(
            NoticeCategory.__table__.delete().where(NoticeCategory.notice_id == notice_id))
        for i, name in enumerate(body.categories):
            cat_id = await _get_cat_id(name.upper(), db)
            db.add(NoticeCategory(
                notice_id=notice_id, category_id=cat_id,
                confidence_score=100.0, is_primary=(i == 0), assigned_by="ADMIN",
            ))

    await db.commit()
    return {"status": body.action, "notice_id": notice_id,
            "reviewed_by": body.reviewed_by, "categories": body.categories}


@app.delete("/admin/notices/{notice_id}")
async def admin_delete_notice(
    notice_id: int,
    db: AsyncSession = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
):
    notice = (await db.execute(
        select(Notice).where(Notice.id == notice_id)
    )).scalar_one_or_none()
    if notice is None:
        raise HTTPException(404, "Notice not found")
    _assert_notice_ownership(notice, admin)

    media_path = notice.media_path
    await db.execute(delete(UserNoticeState).where(UserNoticeState.notice_id == notice_id))
    await db.delete(notice)
    await db.commit()

    media_deleted = True
    if media_path:
        upload_root = os.path.realpath(UPLOADS_DIR)
        resolved_media = os.path.realpath(media_path)
        try:
            is_upload = os.path.commonpath((upload_root, resolved_media)) == upload_root
        except ValueError:
            is_upload = False

        if is_upload:
            try:
                os.remove(resolved_media)
            except FileNotFoundError:
                pass
            except OSError as e:
                media_deleted = False
                print(f"⚠️  Deleted notice {notice_id}, but could not remove media: {e}")
        else:
            media_deleted = False
            print(f"⚠️  Deleted notice {notice_id}, but media path is outside uploads: {media_path}")

    return {"status": "deleted", "notice_id": notice_id, "media_deleted": media_deleted}


# ===========================================================================
# PATCH /admin/notices/{id}/verify — one-click Confirm for SLA auto-published
# ===========================================================================
@app.patch("/admin/notices/{notice_id}/verify")
async def admin_verify_notice(
    notice_id: int,
    db: AsyncSession = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
):
    if admin is None:
        raise HTTPException(status_code=403, detail="Admin JWT required")
    n = (await db.execute(select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")
    _assert_notice_ownership(n, admin)

    if not n.pending_verification:
        raise HTTPException(status_code=409,
                            detail="Notice is not awaiting verification")

    n.review_status        = "VERIFIED"
    n.pending_verification = False
    n.verification_reason  = (
        f"Verified by {admin.full_name}"
        f"{' — ' + n.verification_reason.split(' — ')[0] if n.verification_reason else ''}"
    )
    n.reviewed_by = admin.full_name
    n.reviewed_at = datetime.utcnow()
    await db.commit()
    print(f"✅ SLA notice id={notice_id} verified by {admin.email}")
    return {"status": "verified", "notice_id": notice_id,
            "pending_verification": False}


# ===========================================================================
# PATCH /admin/notices/{id}/recategorize — re-route an auto-published notice
# ===========================================================================
@app.patch("/admin/notices/{notice_id}/recategorize")
async def admin_recategorize_notice(
    notice_id: int,
    body: RecategorizeIn,
    db: AsyncSession = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
):
    if admin is None:
        raise HTTPException(status_code=403, detail="Admin JWT required")
    n = (await db.execute(select(Notice).where(Notice.id == notice_id))).scalar_one_or_none()
    if not n:
        raise HTTPException(404, "Notice not found")
    _assert_notice_ownership(n, admin)

    await db.execute(
        NoticeCategory.__table__.delete().where(NoticeCategory.notice_id == notice_id))
    for i, name in enumerate(body.categories):
        cat_id = await _get_cat_id(name.upper(), db)
        db.add(NoticeCategory(
            notice_id=notice_id, category_id=cat_id,
            confidence_score=100.0, is_primary=(i == 0), assigned_by="ADMIN",
        ))

    # Recategorizing also clears the verification flag — the admin has acted.
    n.review_status        = "VERIFIED"
    n.pending_verification = False
    n.verification_reason  = f"Recategorized to {', '.join(body.categories)} by {admin.full_name}"
    n.reviewed_by = admin.full_name
    n.reviewed_at = datetime.utcnow()
    await db.commit()

    # Log recategorisation for future retraining
    old_cats = [lnk.category.name for lnk in (n.category_links or []) if lnk.category]
    old_cat  = old_cats[0] if old_cats else "NONE"
    append_feedback_log(
        notice_id=notice_id, raw_text=n.raw_text,
        old_cat=old_cat, new_cat=body.categories[0],
        action="ADMIN_RECATEGORIZE", admin_email=admin.email,
    )

    print(f"✅ SLA notice id={notice_id} recategorized to {body.categories} by {admin.email}")
    return {"status": "recategorized", "notice_id": notice_id,
            "categories": body.categories, "pending_verification": False}


# ===========================================================================
# GET /api/admin/notices — multi-status list (REJECTED,ARCHIVED etc.)
# ===========================================================================
@app.get("/api/admin/notices", response_model=NoticeListResponse)
async def admin_notices(
    db:     AsyncSession = Depends(get_db),
    admin:  Optional[User] = Depends(require_admin),
    status: str          = Query(default="REJECTED,ARCHIVED"),
    limit:  int          = Query(default=50, ge=1, le=200),
    offset: int         = Query(default=0, ge=0),
):
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
    valid    = {"PUBLISHED", "PENDING_REVIEW", "REJECTED", "ARCHIVED"}
    bad      = [s for s in statuses if s not in valid]
    if bad:
        raise HTTPException(400, f"Invalid status values: {bad}")

    stmt = (select(Notice)
            .where(Notice.status.in_(statuses))
            .order_by(Notice.received_at.desc()))
    # Group scoping — admin only sees their own group's archive
    if admin is not None:
        stmt = stmt.where(Notice.source_group_id == admin.group.source_group_id)
    total = (await db.execute(
        select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows  = (await db.execute(stmt.offset(offset).limit(limit))).scalars().all()
    return NoticeListResponse(total=total, limit=limit, offset=offset,
                              notices=[_to_response(n) for n in rows])


# ===========================================================================
# GET /api/admin/analytics — routing pipeline metrics
# ===========================================================================
@app.get("/api/admin/analytics")
async def admin_analytics(
    db: AsyncSession = Depends(get_db),
    admin: Optional[User] = Depends(require_admin),
):
    # Group scoping — admin sees only their own group's metrics
    scope = []
    if admin is not None:
        sgid = admin.group.source_group_id
        scope = [Notice.source_group_id == sgid]

    # total
    total = (await db.execute(
        select(func.count()).select_from(Notice).where(*scope))).scalar_one()

    # by category (published)
    cat_scope = "AND n.source_group_id = :sgid" if scope else ""
    cat_params = {"sgid": sgid} if scope else {}
    by_cat = dict((await db.execute(text(f"""
        SELECT c.name, COUNT(nc.notice_id) AS cnt
        FROM categories c
        LEFT JOIN notice_categories nc ON nc.category_id = c.id
        LEFT JOIN notices n ON n.id = nc.notice_id AND n.status = 'PUBLISHED' {cat_scope}
        WHERE c.is_active = 1
        GROUP BY c.name
    """), cat_params)).fetchall())

    # by model pipeline
    q = select(Notice.model_used, func.count()).group_by(Notice.model_used)
    if scope:
        q = q.where(*scope)
    by_pipe_rows = (await db.execute(q)).fetchall()
    by_pipeline = {str(k): int(v) for k, v in by_pipe_rows}

    # auto-published (AI routing decided)
    q = (select(func.count()).select_from(Notice).where(
        Notice.status == "PUBLISHED",
        Notice.routing_action.in_(["AUTO_PUBLISH", "AUTO_PUBLISH_DUAL"]),
        *scope))
    auto_pub = (await db.execute(q)).scalar_one()

    # admin reviewed
    q = select(func.count()).select_from(Notice).where(
        Notice.reviewed_by.isnot(None), *scope)
    admin_rev = (await db.execute(q)).scalar_one()

    # published today
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    q = (select(func.count()).select_from(Notice).where(
        Notice.status == "PUBLISHED",
        Notice.received_at >= today_start,
        *scope))
    pub_today = (await db.execute(q)).scalar_one()

    return {
        "by_category":     {k: int(v) for k, v in by_cat.items()},
        "by_pipeline":     by_pipeline,
        "auto_published":  int(auto_pub),
        "admin_reviewed":  int(admin_rev),
        "total_notices":   int(total),
        "published_today": int(pub_today),
    }


# ===========================================================================
# POST /api/bot/heartbeat — whatsapp-bot liveness ping
# ===========================================================================
@app.post("/api/bot/heartbeat")
async def bot_heartbeat(request: Request):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    _bot_heartbeat["ts"]      = datetime.utcnow()
    _bot_heartbeat["payload"] = payload
    return {"status": "ok", "received_at": _bot_heartbeat["ts"].isoformat()}


# ===========================================================================
# AUTH — admin setup, student signup, login, me, student directory
# ===========================================================================
def _user_out(u: User, include_join_code: bool = False) -> UserOut:
    g = u.group
    return UserOut(
        id=u.id, email=u.email, full_name=u.full_name, role=u.role,
        group_id=u.group_id, group_name=g.group_name if g else None,
        source_group_id=g.source_group_id if g else None,
        department=g.department if g else None,
        join_code=g.join_code if (g and include_join_code) else None,
        roll_number=u.roll_number, academic_year=u.academic_year,
        division=u.division, phone=u.phone,
    )


@app.post("/auth/admin/register", response_model=TokenOut)
async def admin_register(
    payload: AdminRegisterIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """One-time Admin Setup — protected by X-Registration-Key.
    Creates the whatsapp_groups row (with a generated join code) and the
    group's single ADMIN account. A second admin for the same group is
    rejected by MySQL's uq_one_admin_per_group."""
    key = request.headers.get("x-registration-key", "")
    if not ADMIN_REG_KEY or not secrets.compare_digest(key, ADMIN_REG_KEY):
        raise HTTPException(status_code=401,
                            detail="Invalid or missing X-Registration-Key")

    existing = (await db.execute(select(WhatsAppGroup).where(
        WhatsAppGroup.source_group_id == payload.source_group_id
    ))).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409,
                            detail=f"Group already registered (join code {existing.join_code})")

    prefix = payload.department or payload.group_name
    group = None
    for _ in range(5):                      # retry on join-code collision
        group = WhatsAppGroup(
            source_group_id=payload.source_group_id,
            group_name=payload.group_name,
            department=payload.department,
            join_code=generate_join_code(prefix),
        )
        db.add(group)
        try:
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            group = None
    if group is None:
        raise HTTPException(status_code=500, detail="Could not allocate a join code")

    admin = User(
        group_id=group.id, role="ADMIN",
        email=payload.email, password_hash=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(admin)
    try:
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        if e.orig and e.orig.args and e.orig.args[0] == 1062:
            raise HTTPException(status_code=409,
                                detail="This group already has an admin, or the email is taken")
        raise

    await db.commit()
    print(f"✅ ADMIN REGISTERED  group={group.group_name} ({group.source_group_id}) "
          f"join_code={group.join_code} admin={admin.email}")
    return TokenOut(access_token=create_token(admin, group),
                     user=_user_out(admin, include_join_code=True))


@app.post("/auth/student/signup", response_model=TokenOut)
async def student_register(payload: StudentRegisterIn, db: AsyncSession = Depends(get_db)):
    """Student self-signup with the group's join code shared by the Admin."""
    group = (await db.execute(select(WhatsAppGroup).where(
        WhatsAppGroup.join_code == payload.join_code.strip().upper()
    ))).scalar_one_or_none()
    if group is None or not group.is_active:
        raise HTTPException(status_code=404, detail="Invalid or inactive join code")

    dup = (await db.execute(select(User).where(User.email == payload.email))).scalar_one_or_none()
    if dup:
        raise HTTPException(status_code=409, detail="Email already registered — log in instead")

    student = User(
        group_id=group.id, role="STUDENT",
        email=payload.email, password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        roll_number=payload.roll_number, academic_year=payload.academic_year,
        division=payload.division, phone=payload.phone,
    )
    db.add(student)
    try:
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        if e.orig and e.orig.args and e.orig.args[0] == 1062:
            raise HTTPException(status_code=409,
                                detail="Roll number already registered in this group")
        raise

    await db.commit()
    print(f"✅ STUDENT REGISTERED  {student.email} → group {group.group_name}")
    return TokenOut(access_token=create_token(student, group),
                     user=_user_out(student))


@app.post("/auth/login", response_model=TokenOut)
async def login(payload: LoginIn, db: AsyncSession = Depends(get_db)):
    user = (await db.execute(select(User).where(
        User.email == payload.email))).scalar_one_or_none()
    if (user is None or not user.is_active
            or not verify_password(payload.password, user.password_hash)):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    user.last_login_at = datetime.utcnow()
    await db.commit()
    return TokenOut(access_token=create_token(user, user.group),
                    user=_user_out(user, include_join_code=(user.role == "ADMIN")))


@app.get("/auth/me", response_model=UserOut)
async def me(current_user: Optional[User] = Depends(optional_user)):
    if current_user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return _user_out(current_user, include_join_code=(current_user.role == "ADMIN"))


# ---------------------------------------------------------------------------
# /api prefix aliases — the frontend contract is /api/* for every route.
# Every non-/api APIRoute is cloned with an /api-prefixed path so both the
# bot (unprefixed /classify_payload) and the frontend (/api/notices) work.
# ---------------------------------------------------------------------------
def _register_api_aliases():
    for r in list(app.router.routes):
        if not isinstance(r, APIRoute):
            continue
        if r.path.startswith(("/api", "/docs", "/openapi", "/redoc", "/uploads")):
            continue
        clone = type(r)(
            path="/api" + r.path,
            endpoint=r.endpoint,
            methods=r.methods,
            name=r.name + "_api",
            dependencies=r.dependencies,
        )
        # recompile the path regex for the new prefix
        clone.path_regex, clone.path_format, clone.param_convertors = \
            compile_path("/api" + r.path)
        clone.path = "/api" + r.path
        app.router.routes.append(clone)


_register_api_aliases()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
async def _json_body(request: Request, required_user: bool = False) -> dict:
    try:
        body = await request.json()
    except Exception:
        body = {}
    if required_user and not body.get("user_id"):
        raise HTTPException(400, "user_id required in JSON body")
    return body


def _to_response(n: Notice, user_state: Optional[dict] = None) -> NoticeResponse:
    cats = [
        CategoryTagOut(
            name             = lnk.category.name if lnk.category else "UNKNOWN",
            confidence_score = float(lnk.confidence_score),
            is_primary       = lnk.is_primary,
            assigned_by      = lnk.assigned_by,
            assigned_at      = lnk.assigned_at,
        )
        for lnk in (n.category_links or [])
    ]
    return NoticeResponse(
        id=n.id, whatsapp_message_id=n.whatsapp_message_id,
        source_group_id=n.source_group_id, source_group=n.source_group,
        sender_name=n.sender_name, received_at=n.received_at,
        message_type=n.message_type, raw_text=n.raw_text, quoted_text=n.quoted_text,
        extracted_text=n.extracted_text, media_filename=n.media_filename,
        media_mime_type=n.media_mime_type, media_size_bytes=n.media_size_bytes,
        media_path=n.media_path,
        media_url=(f"/uploads/{os.path.basename(n.media_path)}"
                   if n.media_path else None), model_used=n.model_used,
        top_confidence=float(n.top_confidence or 0.0),
        routing_action=n.routing_action, model_probabilities=n.model_probabilities,
        routing_reason=n.routing_reason, status=n.status,
        is_urgent=bool(n.is_urgent) if n.is_urgent is not None else False,
        review_status=n.review_status or "PUBLISHED",
        is_edited=bool(n.is_edited), edited_at=n.edited_at,
        reviewed_by=n.reviewed_by, reviewed_at=n.reviewed_at, created_at=n.created_at,
        pending_verification=bool(n.pending_verification) if n.pending_verification is not None else False,
        verification_reason=n.verification_reason,
        categories=cats,
        **({"is_read": user_state["is_read"],
            "is_bookmarked": user_state["is_bookmarked"]} if user_state else {}),
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False, workers=1)
