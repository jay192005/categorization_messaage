"""
models.py
---------
SQLAlchemy ORM — mirrors the LIVE 4-table production schema exactly.
(No migrations: the live MySQL tables already exist; create_all is a
no-op for existing tables and only bootstraps fresh installs.)
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, Column, Computed, DateTime, ForeignKey, Index,
    Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.mysql import (
    DECIMAL, ENUM as MySQLEnum, INTEGER, JSON, TIMESTAMP, VARCHAR,
)
from sqlalchemy.orm import relationship

from database import Base

VALID_MESSAGE_TYPES = (
    "TEXT", "IMAGE", "DOCUMENT", "VIDEO", "AUDIO", "POLL", "MIXED", "OTHER",
)
VALID_MODEL_USED = (
    "SEMANTIC_TEXT", "OCR_PIPELINE", "HYBRID", "BYPASSED",
    "SVM_TEXT", "VISION_LAYOUTLM", "OCR_FALLBACK",   # legacy values still valid
)


# ---------------------------------------------------------------------------
# 1. Category  (static lookup — 6 ML labels, seeded in live DB)
# ---------------------------------------------------------------------------
class Category(Base):
    __tablename__ = "categories"

    id          = Column(INTEGER(unsigned=True), primary_key=True, autoincrement=True)
    name        = Column(VARCHAR(50),  nullable=False, unique=True)
    description = Column(VARCHAR(255), nullable=False)
    is_active   = Column(Boolean,      nullable=False, default=True)
    created_at  = Column(TIMESTAMP,    nullable=False, default=datetime.utcnow)

    notice_links = relationship("NoticeCategory", back_populates="category")

    def __repr__(self):
        return f"<Category id={self.id} name={self.name}>"


# ---------------------------------------------------------------------------
# 2. Notice  (core multi-modal ingestion, routing, edit/review state)
# ---------------------------------------------------------------------------
class Notice(Base):
    __tablename__ = "notices"

    id = Column(INTEGER(unsigned=True), primary_key=True, autoincrement=True)

    # WhatsApp metadata
    whatsapp_message_id = Column(VARCHAR(255),  nullable=False, unique=True)
    source_group_id     = Column(VARCHAR(128),  nullable=True)   # exact WA group JID
    source_group        = Column(VARCHAR(255),  nullable=True)   # human-readable name
    sender_name         = Column(VARCHAR(255),  nullable=False)
    whatsapp_timestamp  = Column(BigInteger,    nullable=False)
    received_at         = Column(DateTime,      nullable=False)

    # Multi-modal content
    message_type    = Column(MySQLEnum(*VALID_MESSAGE_TYPES), nullable=False, default="TEXT")
    raw_text        = Column(Text,         nullable=True)
    quoted_text     = Column(Text,         nullable=True)   # parent message text when replying
    extracted_text  = Column(Text,         nullable=True)
    media_filename  = Column(VARCHAR(255), nullable=True)   # original attachment name
    media_mime_type = Column(VARCHAR(100), nullable=True)
    media_size_bytes = Column(INTEGER(unsigned=True), nullable=True)
    media_path      = Column(VARCHAR(512), nullable=True)   # relative disk path, never Base64

    # AI router output
    model_used = Column(MySQLEnum(*VALID_MODEL_USED), nullable=False, default="SEMANTIC_TEXT")
    top_confidence      = Column(DECIMAL(5, 2), nullable=False, default=0.0)
    routing_action      = Column(
        MySQLEnum("AUTO_PUBLISH", "AUTO_PUBLISH_DUAL", "SEND_TO_ADMIN_QUEUE"),
        nullable=False,
    )
    model_probabilities = Column(JSON,         nullable=True)  # NULL when BYPASSED
    routing_reason      = Column(VARCHAR(500), nullable=True)

    # Urgency-aware SLA auto-publish lifecycle
    is_urgent            = Column(Boolean,    nullable=False, default=False)
    review_status        = Column(VARCHAR(20), nullable=False, default="PENDING")
    pending_verification = Column(Boolean,    nullable=False, default=False)
    verification_reason  = Column(VARCHAR(500), nullable=True)
    queued_at            = Column(DateTime,   nullable=True)
    auto_published_at    = Column(DateTime,   nullable=True)

    # Dashboard state
    status      = Column(MySQLEnum("PUBLISHED", "PENDING_REVIEW", "REJECTED", "ARCHIVED"),
                         nullable=False, default="PENDING_REVIEW")
    is_edited   = Column(Boolean,   nullable=False, default=False)
    edited_at   = Column(DateTime,  nullable=True)
    reviewed_by = Column(VARCHAR(100), nullable=True)
    reviewed_at = Column(DateTime,     nullable=True)

    # Audit
    created_at = Column(TIMESTAMP, nullable=False, default=datetime.utcnow)
    updated_at = Column(TIMESTAMP, nullable=False, default=datetime.utcnow,
                        onupdate=datetime.utcnow)

    category_links = relationship(
        "NoticeCategory", back_populates="notice",
        cascade="all, delete-orphan", lazy="selectin",
    )

    __table_args__ = (
        Index("idx_dashboard_feed",     "status",         "received_at"),
        Index("idx_routing_queue",      "routing_action", "status"),
        Index("idx_whatsapp_timestamp", "whatsapp_timestamp"),
        Index("idx_message_type",       "message_type"),
        Index("idx_source_group",       "source_group_id"),
        Index("idx_notices_sla",        "review_status", "queued_at"),
    )

    def __repr__(self):
        return (f"<Notice id={self.id} type={self.message_type} "
                f"model={self.model_used} status={self.status}>")


# ---------------------------------------------------------------------------
# 3. NoticeCategory  (junction — dual-routing + active learning)
# ---------------------------------------------------------------------------
class NoticeCategory(Base):
    __tablename__ = "notice_categories"

    notice_id        = Column(INTEGER(unsigned=True),
                              ForeignKey("notices.id",    ondelete="CASCADE"),
                              primary_key=True)
    category_id      = Column(INTEGER(unsigned=True),
                              ForeignKey("categories.id", ondelete="RESTRICT"),
                              primary_key=True)
    confidence_score = Column(DECIMAL(5, 2), nullable=False, default=0.0)
    is_primary       = Column(Boolean,       nullable=False, default=False)
    assigned_by      = Column(MySQLEnum("AI_MODEL", "ADMIN"),
                              nullable=False, default="AI_MODEL")
    assigned_at      = Column(TIMESTAMP, nullable=False,
                              default=datetime.utcnow, onupdate=datetime.utcnow)

    notice   = relationship("Notice",   back_populates="category_links")
    # selectin: async SQLAlchemy cannot lazy-load — category must load eagerly
    category = relationship("Category", back_populates="notice_links", lazy="selectin")

    __table_args__ = (
        Index("idx_category_lookup",  "category_id", "notice_id"),
        Index("idx_active_learning",  "assigned_by", "assigned_at"),
    )

    def __repr__(self):
        return (f"<NoticeCategory notice={self.notice_id} cat={self.category_id} "
                f"by={self.assigned_by}>")


# ---------------------------------------------------------------------------
# 4. UserNoticeState  (per-user unseen badges & bookmarks)
# ---------------------------------------------------------------------------
class UserNoticeState(Base):
    __tablename__ = "user_notice_states"

    user_id       = Column(VARCHAR(100), nullable=False, primary_key=True)
    notice_id     = Column(INTEGER(unsigned=True),
                           ForeignKey("notices.id", ondelete="CASCADE"),
                           primary_key=True)
    is_read       = Column(Boolean,  nullable=False, default=False)
    read_at       = Column(DateTime, nullable=True)
    is_bookmarked = Column(Boolean,  nullable=False, default=False)
    updated_at    = Column(TIMESTAMP, nullable=False,
                           default=datetime.utcnow, onupdate=datetime.utcnow)

    notice = relationship("Notice")

    __table_args__ = (
        Index("idx_user_bookmarks", "user_id", "is_bookmarked"),
        Index("idx_user_read",      "user_id", "is_read"),
    )

    def __repr__(self):
        return f"<UserNoticeState user={self.user_id} notice={self.notice_id} read={self.is_read}>"


# ---------------------------------------------------------------------------
# 5. WhatsAppGroup  (registered groups: JID → human name + join code)
# ---------------------------------------------------------------------------
class WhatsAppGroup(Base):
    __tablename__ = "whatsapp_groups"

    id              = Column(INTEGER(unsigned=True), primary_key=True, autoincrement=True)
    source_group_id = Column(VARCHAR(128), nullable=False, unique=True)  # WA JID
    group_name      = Column(VARCHAR(255), nullable=False)
    department      = Column(VARCHAR(100), nullable=True)
    join_code       = Column(VARCHAR(24),  nullable=False, unique=True)
    is_active       = Column(Boolean,    nullable=False, default=True)
    created_at      = Column(TIMESTAMP,  nullable=False, default=datetime.utcnow)

    users = relationship("User", back_populates="group", lazy="selectin")

    def __repr__(self):
        return f"<WhatsAppGroup id={self.id} {self.group_name} ({self.source_group_id})>"


# ---------------------------------------------------------------------------
# 6. User  (1 ADMIN + many STUDENTs per group, enforced in MySQL)
# ---------------------------------------------------------------------------
class User(Base):
    __tablename__ = "users"

    id            = Column(INTEGER(unsigned=True), primary_key=True, autoincrement=True)
    group_id      = Column(INTEGER(unsigned=True),
                           ForeignKey("whatsapp_groups.id"), nullable=False)
    role          = Column(MySQLEnum("ADMIN", "STUDENT"), nullable=False, default="STUDENT")

    # Login credentials
    email         = Column(VARCHAR(255), nullable=False, unique=True)
    password_hash = Column(VARCHAR(255), nullable=False)   # bcrypt

    # Profile (shown in Admin's student directory)
    full_name     = Column(VARCHAR(150), nullable=False)
    roll_number   = Column(VARCHAR(50),  nullable=True)
    academic_year = Column(VARCHAR(30),  nullable=True)
    division      = Column(VARCHAR(20),  nullable=True)
    phone         = Column(VARCHAR(20),  nullable=True)

    # Status & audit
    is_active     = Column(Boolean,   nullable=False, default=True)
    last_login_at = Column(DateTime,  nullable=True)
    created_at    = Column(TIMESTAMP, nullable=False, default=datetime.utcnow)
    updated_at    = Column(TIMESTAMP, nullable=False, default=datetime.utcnow,
                           onupdate=datetime.utcnow)

    # DB-level one-admin-per-group lock (generated, never inserted manually)
    admin_group_lock = Column(
        INTEGER(unsigned=True),
        Computed("CASE WHEN role = 'ADMIN' THEN group_id ELSE NULL END", persisted=True),
    )

    group = relationship("WhatsAppGroup", back_populates="users", lazy="selectin")

    __table_args__ = (
        UniqueConstraint("admin_group_lock", name="uq_one_admin_per_group"),
        UniqueConstraint("group_id", "roll_number", name="uq_group_roll_number"),
        Index("idx_group_role", "group_id", "role", "is_active"),
    )

    def __repr__(self):
        return f"<User id={self.id} {self.email} role={self.role}>"
