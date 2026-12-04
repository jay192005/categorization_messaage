"""
schemas.py
----------
Pydantic response models for GET /api/notices.
"""

from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel


class NoticeResponse(BaseModel):
    id:                  int
    whatsapp_message_id: str
    sender:              str
    received_at:         datetime
    raw_text:            Optional[str]
    ocr_text:            Optional[str]
    has_image:           bool
    routing_action:      str
    categories:          List[str]       # e.g. ["PLACEMENT"] or ["PLACEMENT","INTERNSHIP"]
    confidence_score:    float
    routing_reason:      Optional[str]
    status:              str             # PUBLISHED | PENDING_REVIEW | REJECTED
    created_at:          datetime

    # image_reference excluded from list endpoint — fetch via /api/notices/{id}/image

    model_config = {"from_attributes": True}


class NoticeListResponse(BaseModel):
    total:   int
    page:    int
    limit:   int
    notices: List[NoticeResponse]
