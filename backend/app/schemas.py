"""
schemas.py — Pydantic v2 request/response models.
Every field maps 1-to-1 onto the live 4-table MySQL schema.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

VALID_MESSAGE_TYPES = [
    "TEXT", "IMAGE", "DOCUMENT", "VIDEO", "AUDIO", "POLL", "MIXED", "OTHER",
]


# ---------------------------------------------------------------------------
# Inbound payload  (Node.js → FastAPI  POST /api/categorize  JSON branch)
# ---------------------------------------------------------------------------
class MessagePayload(BaseModel):
    message_id:       str
    sender_name:      str
    source_group_id:  Optional[str] = None
    source_group:     Optional[str] = None
    timestamp:        int
    text:             Optional[str] = ""
    quoted_text:      Optional[str] = None
    media_path:       Optional[str] = None
    media_mime_type:  Optional[str] = None
    media_filename:   Optional[str] = None
    media_size_bytes: Optional[int] = None
    message_type:     Optional[str] = None
    bypass_reason:    Optional[str] = None


# ---------------------------------------------------------------------------
# Standalone semantic text test  (POST /api/categorize  text-only)
# ---------------------------------------------------------------------------
class TextPayload(BaseModel):
    text: str


# ---------------------------------------------------------------------------
# Admin review  (PATCH /api/admin/notices/{id}/review)
# ---------------------------------------------------------------------------
class ReviewRequest(BaseModel):
    action:      str = Field(..., pattern="^(approve|reject|archive)$")
    reviewed_by: str = Field(default="admin", min_length=1, max_length=100)
    categories:  Optional[List[str]] = None


# ---------------------------------------------------------------------------
# PATCH /api/notices/edit
# ---------------------------------------------------------------------------
class EditRequest(BaseModel):
    whatsapp_message_id: str
    new_text:            str = ""


# ---------------------------------------------------------------------------
# PATCH /api/notices/revoke
# ---------------------------------------------------------------------------
class RevokeRequest(BaseModel):
    whatsapp_message_id: str


# ---------------------------------------------------------------------------
# POST /api/notices/{id}/read
# ---------------------------------------------------------------------------
class ReadRequest(BaseModel):
    user_id:  str
    is_read:  bool = True


# ---------------------------------------------------------------------------
# POST /api/notices/mark-all-read
# ---------------------------------------------------------------------------
class MarkAllReadRequest(BaseModel):
    user_id:  str
    category: Optional[str] = None


# ---------------------------------------------------------------------------
# POST /api/notices/{id}/bookmark
# ---------------------------------------------------------------------------
class BookmarkRequest(BaseModel):
    user_id: str


# ---------------------------------------------------------------------------
# Single category tag inside a notice response
# ---------------------------------------------------------------------------
class CategoryTagOut(BaseModel):
    name:             str
    confidence_score: float
    is_primary:       bool
    assigned_by:      str
    assigned_at:      Optional[datetime] = None


# ---------------------------------------------------------------------------
# Category summary row  (GET /api/categories/summary)
# ---------------------------------------------------------------------------
class CategorySummaryOut(BaseModel):
    id:              int
    name:            str
    description:     str
    total_published: int
    unseen_count:    int
    preview_notices: List[Dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Single notice (list + detail)
# ---------------------------------------------------------------------------
class NoticeResponse(BaseModel):
    id:                  int
    whatsapp_message_id: str
    source_group_id:     Optional[str] = None
    source_group:        Optional[str] = None
    sender_name:         str
    received_at:         datetime

    message_type:        str
    raw_text:            Optional[str] = None
    quoted_text:         Optional[str] = None
    extracted_text:      Optional[str] = None
    media_filename:      Optional[str] = None
    media_mime_type:     Optional[str] = None
    media_size_bytes:    Optional[int] = None
    media_path:          Optional[str] = None
    media_url:           Optional[str] = None   # /uploads/<filename>

    model_used:          str
    top_confidence:      float
    routing_action:      str
    model_probabilities: Optional[Dict[str, Any]] = None
    routing_reason:      Optional[str] = None

    status:              str
    is_edited:           bool = False
    edited_at:           Optional[datetime] = None
    reviewed_by:         Optional[str] = None
    reviewed_at:         Optional[datetime] = None
    created_at:          datetime

    categories:    List[CategoryTagOut] = Field(default_factory=list)
    is_read:       Optional[bool] = None
    is_bookmarked: Optional[bool] = None


# ---------------------------------------------------------------------------
# Paginated list wrapper
# ---------------------------------------------------------------------------
class NoticeListResponse(BaseModel):
    total:   int
    limit:   int
    offset:  int
    notices: List[NoticeResponse]
