"""
main.py  —  WhatsApp Notice Classifier  (Core Engine)
------------------------------------------------------
POST  /classify_payload        — Receive from Node.js → OCR → Classify → Save to MySQL
GET   /api/notices             — Paginated feed for future React frontend
GET   /api/notices/{id}/image  — Retrieve stored Base64 image
PATCH /api/notices/{id}/approve
PATCH /api/notices/{id}/reject
"""

import asyncio
import base64
import io
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Dict, Any

import pytesseract
from PIL import Image
from fastapi import FastAPI, HTTPException, Depends, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from database import engine, Base, get_db
from models import Notice
from schemas import NoticeResponse, NoticeListResponse

# ---------------------------------------------------------------------------
# Tesseract binary path (Windows)
# ---------------------------------------------------------------------------
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

# Thread pool for running blocking OCR without freezing the async event loop
_ocr_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ocr_worker")

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(title="WhatsApp Notice Classifier — AIDS Workspace")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup_event():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("✅ Database tables verified / created.")
    print("✅ OCR thread pool ready (2 workers).")


# ===========================================================================
# 1. Categories
# ===========================================================================
class NoticeCategory(str, Enum):
    PLACEMENT     = "PLACEMENT"
    INTERNSHIP    = "INTERNSHIP"
    URGENT_NOTICE = "URGENT_NOTICE"
    NOTICE        = "NOTICE"
    OTHER         = "OTHER"


# ===========================================================================
# 2. Inbound payload from Node.js
# ===========================================================================
class MessagePayload(BaseModel):
    message_id:   str
    sender:       str
    timestamp:    int
    text:         Optional[str] = ""
    has_image:    bool = False
    image_base64: Optional[str] = None


# ===========================================================================
# 3. OCR Engine  (blocking — runs in thread pool via run_in_executor)
# ===========================================================================
def _run_ocr_sync(image_b64: str) -> Dict[str, Any]:
    """
    Synchronous OCR — runs in a thread pool so it never blocks the event loop.
    Returns raw_text (for classification) and char_count.
    """
    image_bytes = base64.b64decode(image_b64)
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    width, height = image.size

    if width == 0 or height == 0:
        raise ValueError("Image has zero dimensions — possibly corrupt data")

    ocr_data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)

    tokens = []
    for i in range(len(ocr_data["text"])):
        word = ocr_data["text"][i].strip()
        if word:
            tokens.append(word)

    raw_text = " ".join(tokens)
    return {
        "raw_text":   raw_text,
        "tokens":     tokens,
        "char_count": len(raw_text),
    }


async def run_ocr_async(image_b64: str) -> Dict[str, Any]:
    """Runs OCR in a thread pool — non-blocking wrapper for async endpoints."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_ocr_executor, _run_ocr_sync, image_b64)


# ===========================================================================
# 4. Hybrid 3-Tier Routing Manager
# ===========================================================================
class RoutingManager:
    MIN_CONFIDENCE = 0.60

    @classmethod
    def evaluate(cls, predictions: Dict[NoticeCategory, float]) -> Dict[str, Any]:
        sorted_preds               = sorted(predictions.items(), key=lambda x: x[1], reverse=True)
        top_cat,    top_score      = sorted_preds[0]
        second_cat, second_score   = sorted_preds[1]

        # Tier 1 — Auto-publish, clear winner
        if top_score >= cls.MIN_CONFIDENCE and top_cat != NoticeCategory.OTHER:
            return {
                "action":     "AUTO_PUBLISH",
                "categories": [top_cat.value],
                "confidence": round(top_score, 2),
                "status":     "PUBLISHED",
                "reason":     f"Single category '{top_cat.value}' met >= 60% threshold",
            }

        # Tier 2 — Dual category, both strong signals
        if (
            top_score    >= 0.45
            and second_score >= 0.45
            and top_cat    != NoticeCategory.OTHER
            and second_cat != NoticeCategory.OTHER
        ):
            return {
                "action":     "AUTO_PUBLISH_DUAL",
                "categories": [top_cat.value, second_cat.value],
                "confidence": round((top_score + second_score) / 2, 2),
                "status":     "PUBLISHED",
                "reason":     f"Dual categories '{top_cat.value}' & '{second_cat.value}' both >= 45%",
            }

        # Tier 3 — Low confidence, needs human review
        return {
            "action":     "SEND_TO_ADMIN_QUEUE",
            "categories": [top_cat.value],
            "confidence": round(top_score, 2),
            "status":     "PENDING_REVIEW",
            "reason":     f"Low confidence ({round(top_score*100)}%) — sent to admin queue",
        }


# ===========================================================================
# 5. Keyword classifier  (baseline — no ML model needed)
# ===========================================================================
def predict_text_baseline(text: str) -> Dict[NoticeCategory, float]:
    t = text.lower()

    if any(k in t for k in ["interview", "package", "ctc", "drive", "shortlist", "tpo", "placement", "recruit", "job offer", "offer letter"]):
        return {NoticeCategory.PLACEMENT: 0.88, NoticeCategory.NOTICE: 0.05, NoticeCategory.INTERNSHIP: 0.04, NoticeCategory.URGENT_NOTICE: 0.02, NoticeCategory.OTHER: 0.01}

    elif any(k in t for k in ["intern", "internship", "stipend", "summer training", "industrial training"]):
        return {NoticeCategory.INTERNSHIP: 0.82, NoticeCategory.PLACEMENT: 0.08, NoticeCategory.NOTICE: 0.05, NoticeCategory.URGENT_NOTICE: 0.03, NoticeCategory.OTHER: 0.02}

    elif any(k in t for k in ["urgent", "today itself", "immediately", "deadline", "last date", "hurry", "asap"]):
        return {NoticeCategory.URGENT_NOTICE: 0.79, NoticeCategory.NOTICE: 0.12, NoticeCategory.PLACEMENT: 0.04, NoticeCategory.INTERNSHIP: 0.03, NoticeCategory.OTHER: 0.02}

    elif any(k in t for k in ["submission", "hall ticket", "exam", "timetable", "class", "attendance", "lecture", "fees", "semester"]):
        return {NoticeCategory.NOTICE: 0.74, NoticeCategory.URGENT_NOTICE: 0.15, NoticeCategory.OTHER: 0.05, NoticeCategory.PLACEMENT: 0.03, NoticeCategory.INTERNSHIP: 0.03}

    else:
        # Flat split → Tier 3 admin queue
        return {NoticeCategory.OTHER: 0.35, NoticeCategory.NOTICE: 0.33, NoticeCategory.URGENT_NOTICE: 0.32, NoticeCategory.PLACEMENT: 0.0, NoticeCategory.INTERNSHIP: 0.0}


# ===========================================================================
# 6. POST /classify_payload  — Core webhook endpoint
# ===========================================================================
@app.post("/classify_payload")
async def handle_message_webhook(
    payload: MessagePayload,
    db: AsyncSession = Depends(get_db),
):
    """
    Full pipeline:
    1. Receive JSON from Node.js ingestion service
    2. If image → run Tesseract OCR async (non-blocking thread)
    3. Combine caption + OCR text → keyword classifier → routing decision
    4. Save everything to MySQL (image, ocr_text, categories, status)
    5. Return routing result to Node.js
    """
    try:
        combined_text = payload.text or ""
        ocr_text: Optional[str] = None
        ocr_char_count: int = 0

        # ── Branch B: Image present ──────────────────────────────────────────
        if payload.has_image:
            if not payload.image_base64:
                # Image flag set but no data — treat as text-only
                print("⚠️  has_image=True but image_base64 is empty — processing as text only")
            else:
                print(f"🔍 Running OCR on image (base64 length: {len(payload.image_base64)} chars)...")
                try:
                    ocr_result     = await run_ocr_async(payload.image_base64)
                    ocr_text       = ocr_result["raw_text"]
                    ocr_char_count = ocr_result["char_count"]
                    print(f"   OCR complete — {len(ocr_result['tokens'])} tokens, {ocr_char_count} chars")
                    print(f"   OCR preview: '{ocr_text[:120]}...'")
                except Exception as ocr_err:
                    # OCR failure must NOT crash the whole pipeline
                    # Save the image but classify by caption text only
                    print(f"⚠️  OCR failed: {ocr_err} — saving image, classifying by caption only")
                    ocr_text = None

        # ── Build classification context ─────────────────────────────────────
        # Fuse: WhatsApp caption + OCR extracted text
        full_context = f"{combined_text} {ocr_text or ''}".strip()

        if not full_context:
            # Nothing to classify — skip
            return {"status": "ignored", "action": "NOOP", "reason": "No text content in message or image"}

        # ── Classify ─────────────────────────────────────────────────────────
        predictions = predict_text_baseline(full_context)
        routing     = RoutingManager.evaluate(predictions)

        # ── Convert Unix epoch → UTC datetime ────────────────────────────────
        received_at = datetime.fromtimestamp(payload.timestamp, tz=timezone.utc).replace(tzinfo=None)

        # ── Duplicate guard ───────────────────────────────────────────────────
        existing = await db.execute(
            select(Notice).where(Notice.whatsapp_message_id == payload.message_id)
        )
        if existing.scalar_one_or_none() is not None:
            print(f"⏭️  Duplicate skipped: {payload.message_id}")
            return {
                "status":     "duplicate_skipped",
                "message_id": payload.message_id,
                "routing":    routing,
            }

        # ── Persist to MySQL ──────────────────────────────────────────────────
        notice_row = Notice(
            whatsapp_message_id = payload.message_id,
            sender              = payload.sender,
            whatsapp_timestamp  = payload.timestamp,
            received_at         = received_at,
            raw_text            = payload.text or None,
            ocr_text            = ocr_text,                   # Tesseract output
            has_image           = payload.has_image,
            image_reference     = payload.image_base64,       # Full Base64 stored
            confidence_score    = routing["confidence"],
            routing_action      = routing["action"],
            categories          = routing["categories"],       # ✅ now persisted
            routing_reason      = routing["reason"],
            status              = routing["status"],
        )
        db.add(notice_row)
        # Commit handled automatically by get_db() on response

        print(
            f"\n✅ SAVED TO DB"
            f"\n   message_id : {payload.message_id}"
            f"\n   has_image  : {payload.has_image} | ocr_chars: {ocr_char_count}"
            f"\n   categories : {routing['categories']}"
            f"\n   action     : {routing['action']}"
            f"\n   confidence : {routing['confidence']}"
            f"\n   status     : {routing['status']}"
        )

        return {
            "status":     "success",
            "message_id": payload.message_id,
            "sender":     payload.sender,
            "routing":    routing,
            "ocr_chars":  ocr_char_count,
            "db_status":  "saved",
        }

    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


# ===========================================================================
# 7. GET /api/notices  — Paginated feed (ready for React frontend)
# ===========================================================================
@app.get("/api/notices", response_model=NoticeListResponse)
async def get_notices(
    db:     AsyncSession  = Depends(get_db),
    page:   int           = Query(default=1,  ge=1),
    limit:  int           = Query(default=20, ge=1, le=100),
    status: Optional[str] = Query(default=None, description="PUBLISHED | PENDING_REVIEW | REJECTED"),
    search: Optional[str] = Query(default=None, description="Search in raw_text and ocr_text"),
):
    stmt = select(Notice).order_by(Notice.received_at.desc())

    if status:
        stmt = stmt.where(Notice.status == status.upper())

    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                Notice.raw_text.ilike(pattern),
                Notice.ocr_text.ilike(pattern),
            )
        )

    count_result = await db.execute(select(func.count()).select_from(stmt.subquery()))
    total        = count_result.scalar_one()

    result  = await db.execute(stmt.offset((page - 1) * limit).limit(limit))
    notices = result.scalars().all()

    return NoticeListResponse(total=total, page=page, limit=limit, notices=notices)


# ===========================================================================
# 8. GET /api/notices/{id}/image
# ===========================================================================
@app.get("/api/notices/{notice_id}/image")
async def get_notice_image(notice_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Notice).where(Notice.id == notice_id))
    notice = result.scalar_one_or_none()

    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    if not notice.has_image or not notice.image_reference:
        raise HTTPException(status_code=404, detail="No image stored for this notice")

    return {
        "notice_id":    notice_id,
        "image_base64": notice.image_reference,
        "ocr_text":     notice.ocr_text,
        "categories":   notice.categories,
    }


# ===========================================================================
# 9. PATCH /api/notices/{id}/approve
# ===========================================================================
@app.patch("/api/notices/{notice_id}/approve")
async def approve_notice(notice_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Notice).where(Notice.id == notice_id))
    notice = result.scalar_one_or_none()
    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    notice.status = "PUBLISHED"
    return {"status": "approved", "notice_id": notice_id}


# ===========================================================================
# 10. PATCH /api/notices/{id}/reject
# ===========================================================================
@app.patch("/api/notices/{notice_id}/reject")
async def reject_notice(notice_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Notice).where(Notice.id == notice_id))
    notice = result.scalar_one_or_none()
    if not notice:
        raise HTTPException(status_code=404, detail="Notice not found")
    notice.status = "REJECTED"
    return {"status": "rejected", "notice_id": notice_id}


# ===========================================================================
# Entrypoint
# ===========================================================================
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
