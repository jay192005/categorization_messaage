"""
main.py — WhatsApp Notice Classifier  (Production Backend, 100% CPU-only)
--------------------------------------------------------------------------
All routes are prefixed /api.  Media is served at /uploads.

Startup sequence (FastAPI lifespan):
  1. Init PyMySQL connection pool
  2. Load category ID cache from DB
  3. Load FastEmbed ONNX + LogisticRegression classifier (singleton)
  4. Warm up RapidOCR (lazy in extractor.py but referenced here)

Auth (enforced only when env vars are non-empty):
  - X-Bot-Token  → bot endpoints
  - X-Admin-Key  → /api/admin/* endpoints
"""

import asyncio
import os
import shutil
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Relative imports — this module lives inside backend/app/
from .config import settings
from .crud import (
    admin_review_notice, delete_notice, edit_notice, get_admin_notices, get_admin_queue,
    get_analytics, get_categories_summary, get_notice_by_id, get_notices,
    insert_notice, load_category_cache, mark_all_read, revoke_notice,
    search_notices, toggle_bookmark, upsert_read_state,
)
from .database import db_ping, get_db, init_pool
from .schemas import (
    BookmarkRequest, CategorySummaryOut, EditRequest, MarkAllReadRequest,
    MessagePayload, NoticeListResponse, NoticeResponse, ReadRequest,
    ReviewRequest, RevokeRequest, TextPayload,
)

# Lazy imports from sibling modules at the project root (sys.path set by Dockerfile)
# These are imported inside functions to avoid circular-import issues.


# ---------------------------------------------------------------------------
# Global singletons (populated during lifespan startup)
# ---------------------------------------------------------------------------
_classifier     = None
_evaluate_routing = None
_bot_last_seen: Optional[datetime] = None
_extract_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="extract_worker")


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def _require_bot_token(x_bot_token: str = Header(default="")):
    if settings.bot_token and x_bot_token != settings.bot_token:
        raise HTTPException(status_code=401, detail="Invalid X-Bot-Token")


def _require_admin_key(x_admin_key: str = Header(default="")):
    if settings.admin_key and x_admin_key != settings.admin_key:
        raise HTTPException(status_code=401, detail="Invalid X-Admin-Key")


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global _classifier, _evaluate_routing

    # 1. DB pool
    init_pool()
    print("✅ DB connection pool ready")

    # 2. Category cache
    with get_db() as conn:
        load_category_cache(conn)
    print("✅ Category cache loaded")

    # 3. ML models — run blocking load in executor so we don't freeze the loop
    def _load_models():
        from classifier import classifier as clf, evaluate_routing as er
        clf.load()
        return clf, er

    clf, er = await asyncio.get_event_loop().run_in_executor(None, _load_models)
    _classifier       = clf
    _evaluate_routing = er
    print("✅ ML classifier loaded")

    yield  # app is running

    _extract_executor.shutdown(wait=False)
    print("👋 Executor shut down")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(
    title="WhatsApp Notice Classifier",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins    = settings.cors_origins or ["*"],
    allow_credentials= True,
    allow_methods    = ["*"],
    allow_headers    = ["*"],
)

# Serve uploads at /uploads (StaticFiles supports Range for video/audio 206)
os.makedirs(settings.upload_dir_abs, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.upload_dir_abs), name="uploads")


# ===========================================================================
# Shared internal helpers
# ===========================================================================

def _run_route(*, caption, quoted_text, wa_type, media_path, media_mime_type,
               media_filename, media_size_bytes, bypass_reason):
    """Synchronous wrapper for the router (called from executor)."""
    import asyncio as _aio
    from router import route as _route

    return _aio.run(_route(
        caption=caption, quoted_text=quoted_text, wa_type=wa_type,
        media_path=media_path, media_mime_type=media_mime_type,
        media_filename=media_filename, media_size_bytes=media_size_bytes,
        bypass_reason=bypass_reason, loop_executor=_extract_executor,
    ))


async def _route_async(**kwargs):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_extract_executor, lambda: _run_route(**kwargs))


def _build_media_url(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return f"/uploads/{os.path.basename(path)}"


# ===========================================================================
# GET /api/health
# ===========================================================================
@app.get("/api/health")
def health():
    global _bot_last_seen
    db_ok = db_ping()
    model_ready = _classifier._ready if _classifier else False
    return {
        "status":        "ok" if db_ok and model_ready else "degraded",
        "mysql":         "ok" if db_ok else "error",
        "models": {
            "semantic_classifier": model_ready,
            "embed_model":  (_classifier._meta or {}).get("embed_model") if _classifier else None,
            "ocr_engine":   "rapidocr-onnxruntime (CPU)",
            "pdf_engine":   "pymupdf",
            "device":       "CPU",
        },
        "bot_online":    _bot_last_seen is not None and
                         (datetime.utcnow() - _bot_last_seen).total_seconds() < 90,
        "last_synced_at": _bot_last_seen.isoformat() if _bot_last_seen else None,
    }


# ===========================================================================
# POST /api/bot/heartbeat
# ===========================================================================
@app.post("/api/bot/heartbeat", dependencies=[Depends(_require_bot_token)])
def bot_heartbeat():
    global _bot_last_seen
    _bot_last_seen = datetime.utcnow()
    return {"status": "ok", "received_at": _bot_last_seen.isoformat()}


# ===========================================================================
# POST /api/categorize  (multipart binary OR JSON text)
# ===========================================================================
@app.post("/api/categorize", dependencies=[Depends(_require_bot_token)])
async def categorize(
    # Multipart fields (all optional — JSON path uses Request body below)
    message_id:       Optional[str] = Form(default=None),
    sender_name:      Optional[str] = Form(default=None),
    timestamp:        Optional[int] = Form(default=None),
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
    request:          Request = None,
):
    # ── If no form fields arrive, try JSON body ───────────────────────────
    if message_id is None:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "message_id is required")
        payload = MessagePayload(**body)
        message_id      = payload.message_id
        sender_name     = payload.sender_name
        timestamp       = payload.timestamp
        message_type    = payload.message_type or "TEXT"
        source_group_id = payload.source_group_id
        source_group    = payload.source_group
        text            = payload.text or ""
        quoted_text     = payload.quoted_text
        media_filename  = payload.media_filename
        media_mime_type = payload.media_mime_type
        media_size_bytes= payload.media_size_bytes
        bypass_reason   = payload.bypass_reason

    if not sender_name or timestamp is None:
        raise HTTPException(400, "sender_name and timestamp are required")

    # ── Save uploaded binary to uploads/ ─────────────────────────────────
    saved_path: Optional[str] = None
    tmp_path:   Optional[str] = None
    try:
        if file and file.filename:
            safe_name = "".join(
                c if c.isalnum() or c in "._-" else "_"
                for c in (media_filename or file.filename or message_id)
            )
            saved_path = os.path.join(settings.upload_dir_abs, f"{message_id}_{safe_name}")
            with tempfile.NamedTemporaryFile(
                dir=settings.upload_dir_abs, delete=False,
                suffix=os.path.splitext(safe_name)[1],
            ) as tmp:
                tmp_path = tmp.name
                while chunk := await file.read(256 * 1024):
                    tmp.write(chunk)
            shutil.move(tmp_path, saved_path)
            tmp_path = None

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

        route_result = await _route_async(
            caption=text or "", quoted_text=quoted_text, wa_type=message_type,
            media_path=saved_path,
            media_mime_type=media_mime_type or (file.content_type if file else None),
            media_filename=payload_fields["media_filename"],
            media_size_bytes=media_size_bytes,
            bypass_reason=bypass_reason,
        )

        with get_db() as conn:
            return insert_notice(conn, payload_fields, route_result)

    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(500, str(e))
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


# Keep the old bot-compatible paths alive (redirect semantics via alias)
@app.post("/classify_payload", dependencies=[Depends(_require_bot_token)])
async def classify_payload_compat(request: Request):
    return await categorize(request=request)


@app.post("/classify_multipart", dependencies=[Depends(_require_bot_token)])
async def classify_multipart_compat(
    message_id: str = Form(...), sender_name: str = Form(...), timestamp: int = Form(...),
    message_type: str = Form(default="TEXT"), source_group_id: Optional[str] = Form(default=None),
    source_group: Optional[str] = Form(default=None), text: str = Form(default=""),
    quoted_text: Optional[str] = Form(default=None), media_filename: Optional[str] = Form(default=None),
    media_mime_type: Optional[str] = Form(default=None), media_size_bytes: Optional[int] = Form(default=None),
    bypass_reason: Optional[str] = Form(default=None), file: Optional[UploadFile] = File(default=None),
    request: Request = None,
):
    return await categorize(
        message_id=message_id, sender_name=sender_name, timestamp=timestamp,
        message_type=message_type, source_group_id=source_group_id,
        source_group=source_group, text=text, quoted_text=quoted_text,
        media_filename=media_filename, media_mime_type=media_mime_type,
        media_size_bytes=media_size_bytes, bypass_reason=bypass_reason,
        file=file, request=request,
    )


# ===========================================================================
# PATCH /api/notices/edit
# ===========================================================================
@app.patch("/api/notices/edit")
async def api_edit_notice(body: EditRequest):
    new_routing = None
    if body.new_text.strip() and _classifier:
        from extractor import clean_plain_text
        ctx = clean_plain_text(body.new_text)
        if ctx:
            res         = _classifier.classify(ctx)
            routing_out = _evaluate_routing(res["probabilities"])
            new_routing = {
                "model_used": "HYBRID" if res["boost_applied"] else "SEMANTIC_TEXT",
                "probs":      res["probabilities"],
                "routing":    routing_out,
            }

    with get_db() as conn:
        result = edit_notice(conn, body.whatsapp_message_id, body.new_text, new_routing)
    if not result:
        raise HTTPException(404, f"Notice {body.whatsapp_message_id!r} not found")
    return {"status": "edited", **result}


# ===========================================================================
# PATCH /api/notices/revoke
# ===========================================================================
@app.patch("/api/notices/revoke")
def api_revoke_notice(body: RevokeRequest):
    with get_db() as conn:
        result = revoke_notice(conn, body.whatsapp_message_id)
    if not result:
        return {"status": "not_found", "whatsapp_message_id": body.whatsapp_message_id}
    return {"status": "archived", **result}


# ===========================================================================
# GET /api/categories/summary
# ===========================================================================
@app.get("/api/categories/summary")
def api_categories_summary(user_id: str = Query(..., max_length=100)):
    with get_db() as conn:
        return get_categories_summary(conn, user_id)


# ===========================================================================
# GET /api/notices/search  — must come BEFORE /api/notices/{notice_id}
# ===========================================================================
@app.get("/api/notices/search", response_model=NoticeListResponse)
def api_search_notices(
    q:       str           = Query(..., min_length=1, max_length=255),
    user_id: Optional[str] = Query(default=None, max_length=100),
    limit:   int           = Query(default=50, ge=1, le=200),
    offset:  int           = Query(default=0, ge=0),
):
    with get_db() as conn:
        total, notices = search_notices(conn, q.strip(), user_id, limit, offset)
    return NoticeListResponse(total=total, limit=limit, offset=offset, notices=notices)


# ===========================================================================
# POST /api/notices/mark-all-read
# ===========================================================================
@app.post("/api/notices/mark-all-read")
def api_mark_all_read(body: MarkAllReadRequest):
    with get_db() as conn:
        affected = mark_all_read(conn, body.user_id, body.category)
    return {"status": "all_read", "rows_affected": affected}


# ===========================================================================
# GET /api/notices
# ===========================================================================
@app.get("/api/notices", response_model=NoticeListResponse)
def api_get_notices(
    category:        Optional[str]  = Query(default=None),
    message_type:    Optional[str]  = Query(default=None),
    status:          Optional[str]  = Query(default=None),
    unread_only:     bool           = Query(default=False),
    bookmarked_only: bool           = Query(default=False),
    dual_only:       bool           = Query(default=False),
    sort:            str            = Query(default="newest", pattern="^(newest|confidence)$"),
    user_id:         Optional[str]  = Query(default=None, max_length=100),
    limit:           int            = Query(default=50, ge=1, le=200),
    offset:          int            = Query(default=0, ge=0),
):
    with get_db() as conn:
        total, notices = get_notices(
            conn, category=category, message_type=message_type,
            status=status, unread_only=unread_only,
            bookmarked_only=bookmarked_only, dual_only=dual_only,
            sort=sort, user_id=user_id, limit=limit, offset=offset,
        )
    return NoticeListResponse(total=total, limit=limit, offset=offset, notices=notices)


# ===========================================================================
# GET /api/notices/{notice_id}
# ===========================================================================
@app.get("/api/notices/{notice_id}", response_model=NoticeResponse)
def api_get_notice(
    notice_id: int,
    user_id:   Optional[str] = Query(default=None, max_length=100),
):
    with get_db() as conn:
        result = get_notice_by_id(conn, notice_id, user_id)
    if not result:
        raise HTTPException(404, "Notice not found")
    return result


# ===========================================================================
# POST /api/notices/{notice_id}/read
# ===========================================================================
@app.post("/api/notices/{notice_id}/read")
def api_mark_read(notice_id: int, body: ReadRequest):
    with get_db() as conn:
        # Verify notice exists
        n = get_notice_by_id(conn, notice_id)
        if not n:
            raise HTTPException(404, "Notice not found")
        upsert_read_state(conn, notice_id, body.user_id, body.is_read)
    return {"status": "read" if body.is_read else "unread", "notice_id": notice_id}


# ===========================================================================
# POST /api/notices/{notice_id}/bookmark
# ===========================================================================
@app.post("/api/notices/{notice_id}/bookmark")
def api_toggle_bookmark(notice_id: int, body: BookmarkRequest):
    with get_db() as conn:
        n = get_notice_by_id(conn, notice_id)
        if not n:
            raise HTTPException(404, "Notice not found")
        new_state = toggle_bookmark(conn, notice_id, body.user_id)
    return {
        "status":        "bookmarked" if new_state else "unbookmarked",
        "is_bookmarked": new_state,
    }


# ===========================================================================
# GET /api/admin/queue
# ===========================================================================
@app.get("/api/admin/queue", response_model=NoticeListResponse,
         dependencies=[Depends(_require_admin_key)])
def api_admin_queue(
    limit:  int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    with get_db() as conn:
        total, notices = get_admin_queue(conn, limit, offset)
    return NoticeListResponse(total=total, limit=limit, offset=offset, notices=notices)


# ===========================================================================
# PATCH /api/admin/notices/{notice_id}/review
# ===========================================================================
@app.patch("/api/admin/notices/{notice_id}/review",
           dependencies=[Depends(_require_admin_key)])
def api_admin_review(notice_id: int, body: ReviewRequest):
    try:
        with get_db() as conn:
            result = admin_review_notice(
                conn, notice_id, body.action, body.reviewed_by, body.categories
            )
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not result:
        raise HTTPException(404, "Notice not found")
    return result


@app.delete("/api/admin/notices/{notice_id}", dependencies=[Depends(_require_admin_key)])
def api_admin_delete_notice(notice_id: int):
    with get_db() as conn:
        result = delete_notice(conn, notice_id)
    if not result:
        raise HTTPException(404, "Notice not found")

    media_deleted = True
    media_path = result.pop("media_path")
    if media_path:
        upload_root = os.path.realpath(settings.upload_dir_abs)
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

    return {"status": "deleted", "media_deleted": media_deleted, **result}


# ===========================================================================
# GET /api/admin/notices  (rejected + archived tab)
# ===========================================================================
@app.get("/api/admin/notices", response_model=NoticeListResponse,
         dependencies=[Depends(_require_admin_key)])
def api_admin_notices(
    status: str  = Query(default="REJECTED,ARCHIVED"),
    limit:  int  = Query(default=50, ge=1, le=200),
    offset: int  = Query(default=0, ge=0),
):
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
    with get_db() as conn:
        total, notices = get_admin_notices(conn, statuses, limit, offset)
    return NoticeListResponse(total=total, limit=limit, offset=offset, notices=notices)


# ===========================================================================
# GET /api/admin/analytics
# ===========================================================================
@app.get("/api/admin/analytics", dependencies=[Depends(_require_admin_key)])
def api_admin_analytics():
    with get_db() as conn:
        return get_analytics(conn)


# ===========================================================================
# Legacy /categorize  (standalone text test, no DB)
# ===========================================================================
@app.post("/categorize")
def categorize_text(payload: TextPayload):
    if not _classifier:
        raise HTTPException(503, "Classifier not ready")
    from extractor import clean_plain_text
    msg = clean_plain_text(payload.text)
    if not msg:
        raise HTTPException(400, "text cannot be empty")
    res     = _classifier.classify(msg)
    routing = _evaluate_routing(res["probabilities"])
    return {
        "message":               msg,
        "predicted_category":    res["top_category"],
        "confidence_percentage": res["top_score"],
        "all_probabilities":     res["probabilities"],
        "boost_applied":         res["boost_applied"],
        "routing":               routing,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=8000, reload=True)
