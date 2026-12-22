"""
schemas.py
----------
Pydantic v2 request / response models.
Every field maps 1-to-1 onto the live 4-table MySQL schema.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, EmailStr, Field

VALID_MESSAGE_TYPES = [
    "TEXT", "IMAGE", "DOCUMENT", "VIDEO", "AUDIO", "POLL", "MIXED", "OTHER",
]


# ---------------------------------------------------------------------------
# Inbound payload  (Node.js → FastAPI  POST /classify_payload)
# ---------------------------------------------------------------------------
class MessagePayload(BaseModel):
    message_id:       str
    sender_name:      str
    source_group_id:  Optional[str] = None       # exact WhatsApp group JID
    source_group:     Optional[str] = None       # human-readable group name
    timestamp:        int
    text:             Optional[str] = ""
    quoted_text:      Optional[str] = None      # parent message text when replying
    # media (saved to disk by Node.js; only the path + metadata are sent)
    media_path:       Optional[str] = None
    media_mime_type:  Optional[str] = None
    media_filename:   Optional[str] = None       # original attachment name
    media_size_bytes: Optional[int]  = None
    # Node.js best-knowledge of the WA message type (chat/image/video/…)
    message_type:     Optional[str] = None       # sanitized against the ENUM


# ---------------------------------------------------------------------------
# Standalone semantic text test  (POST /categorize)
# ---------------------------------------------------------------------------
class TextPayload(BaseModel):
    text: str


# ---------------------------------------------------------------------------
# Admin review  (PATCH /admin/notices/{id}/review)
# ---------------------------------------------------------------------------
class ReviewRequest(BaseModel):
    action:      str = Field(..., pattern="^(approve|reject|archive)$")
    reviewed_by:  str = Field(default="admin", min_length=1, max_length=100)
    categories:  Optional[List[str]] = None     # explicit admin category override


# ---------------------------------------------------------------------------
# Single category tag inside a notice response
# ---------------------------------------------------------------------------
class CategoryTagOut(BaseModel):
    name:             str
    confidence_score: float
    is_primary:       bool
    assigned_by:      str
    assigned_at:      Optional[datetime]

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Category summary row  (GET /categories/summary)
# ---------------------------------------------------------------------------
class CategorySummaryOut(BaseModel):
    id:              int
    name:            str
    description:     str
    total_published: int
    unseen_count:    int
    preview_notices: List[Dict[str, Any]] = Field(default_factory=list)

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Single notice (list + detail) with joined categories and user state
# ---------------------------------------------------------------------------
class NoticeResponse(BaseModel):
    id:                  int
    whatsapp_message_id: str
    source_group_id:     Optional[str]
    source_group:        Optional[str]
    sender_name:         str
    received_at:         datetime

    message_type:        str
    raw_text:            Optional[str]
    quoted_text:         Optional[str]
    extracted_text:      Optional[str]
    media_filename:      Optional[str]
    media_mime_type:     Optional[str]
    media_size_bytes:    Optional[int]
    media_path:          Optional[str]
    media_url:           Optional[str] = None      # "/uploads/<file>" served by StaticFiles

    model_used:          str
    top_confidence:      float
    routing_action:      str
    model_probabilities: Optional[Dict[str, Any]]
    routing_reason:      Optional[str]

    status:              str
    is_urgent:           bool = False
    review_status:       str  = "PUBLISHED"
    is_edited:           bool
    edited_at:           Optional[datetime]
    reviewed_by:         Optional[str]
    reviewed_at:         Optional[datetime]

    # SLA auto-publish verification state (present on list + detail)
    pending_verification: Optional[bool] = None
    verification_reason:   Optional[str]  = None
    created_at:          datetime

    categories: List[CategoryTagOut] = Field(default_factory=list)

    # present when ?user_id= was given
    is_read:       Optional[bool] = None
    is_bookmarked: Optional[bool] = None

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Paginated list wrapper
# ---------------------------------------------------------------------------
class NoticeListResponse(BaseModel):
    total:   int
    limit:   int
    offset:  int
    notices: List[NoticeResponse]


# ===========================================================================
# AUTH — request / response models
# ===========================================================================
class AdminRegisterIn(BaseModel):
    source_group_id: str  = Field(..., pattern=r"^\d+@g\.us$",
                                   description="WhatsApp group JID, e.g. 120363412868566160@g.us")
    group_name:      str  = Field(..., min_length=3, max_length=255)
    department:      Optional[str] = Field(default=None, max_length=100)
    email:           EmailStr
    password:        str  = Field(..., min_length=8, max_length=128)
    full_name:       str  = Field(..., min_length=2, max_length=150)


class StudentRegisterIn(BaseModel):
    join_code:       str  = Field(..., min_length=4, max_length=24)
    full_name:       str  = Field(..., min_length=2, max_length=150)
    roll_number:     Optional[str] = Field(default=None, max_length=50)
    academic_year:   Optional[str] = Field(default=None, max_length=30)
    division:        Optional[str] = Field(default=None, max_length=20)
    email:           EmailStr
    phone:           Optional[str] = Field(default=None, max_length=20)
    password:        str  = Field(..., min_length=8, max_length=128)


class LoginIn(BaseModel):
    email:    EmailStr
    password: str = Field(..., min_length=1)


class UserOut(BaseModel):
    id:              int
    email:           str
    full_name:       str
    role:            str
    group_id:        int
    group_name:      Optional[str] = None
    source_group_id: Optional[str] = None
    department:      Optional[str] = None
    join_code:       Optional[str] = None      # only surfaced to ADMINs
    roll_number:     Optional[str] = None
    academic_year:   Optional[str] = None
    division:        Optional[str] = None
    phone:           Optional[str] = None


class TokenOut(BaseModel):
    access_token: str
    token_type:   str = "bearer"
    user:         UserOut


class StudentOut(BaseModel):
    id:            int
    full_name:     str
    roll_number:   Optional[str] = None
    academic_year: Optional[str] = None
    division:      Optional[str] = None
    email:         str
    phone:         Optional[str] = None
    is_active:     bool
    created_at:    Optional[datetime] = None
    last_login_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class StudentListResponse(BaseModel):
    total:    int
    students: List["StudentOut"]


class StudentStatusPatch(BaseModel):
    is_active: bool


class RotateCodeOut(BaseModel):
    join_code:  str
    group_name: str


class RecategorizeIn(BaseModel):
    categories: List[str] = Field(..., min_length=1)
