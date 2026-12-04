"""
models.py
---------
SQLAlchemy ORM — mirrors the notices table exactly.
"""

from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Text, Float,
    DateTime, Boolean, BigInteger, JSON
)
from sqlalchemy.dialects.mysql import LONGTEXT, ENUM as MySQLEnum, DECIMAL
from database import Base


class Notice(Base):
    __tablename__ = "notices"

    id                   = Column(Integer, primary_key=True, autoincrement=True, index=True)

    # Identity
    whatsapp_message_id  = Column(String(255), unique=True, nullable=False, index=True)
    sender               = Column(String(255), nullable=False)

    # Timestamps
    whatsapp_timestamp   = Column(BigInteger, nullable=False)
    received_at          = Column(DateTime,   nullable=False)

    # Message content
    raw_text             = Column(Text,     nullable=True)   # original WhatsApp caption
    ocr_text             = Column(Text,     nullable=True)   # Tesseract output from image
    has_image            = Column(Boolean,  default=False)
    image_reference      = Column(LONGTEXT, nullable=True)   # Base64 of the image (4GB cap)

    # AI routing output
    confidence_score     = Column(DECIMAL(5, 2), nullable=False)
    routing_action       = Column(
                               MySQLEnum('AUTO_PUBLISH', 'AUTO_PUBLISH_DUAL', 'SEND_TO_ADMIN_QUEUE'),
                               nullable=False
                           )
    categories           = Column(JSON, nullable=False)      # e.g. ["PLACEMENT"] or ["PLACEMENT","INTERNSHIP"]
    routing_reason       = Column(Text,        nullable=True)

    # Dashboard state
    status               = Column(
                               MySQLEnum('PUBLISHED', 'PENDING_REVIEW', 'REJECTED'),
                               default='PENDING_REVIEW',
                               nullable=False,
                               index=True
                           )

    # Audit
    created_at           = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at           = Column(DateTime, default=datetime.utcnow,
                                  onupdate=datetime.utcnow, nullable=False)

    def __repr__(self):
        return (
            f"<Notice id={self.id} action={self.routing_action} "
            f"categories={self.categories} status={self.status}>"
        )
