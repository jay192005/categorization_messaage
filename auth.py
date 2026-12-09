"""
auth.py — bcrypt password hashing, JWT issue/verify, and role guards.

Token payload (HS256):
    { "sub": str(user.id), "role": "ADMIN"|"STUDENT",
      "group_id": int, "source_group_id": "@g.us JID", "exp": epoch }

Guards:
    optional_user  — Bearer token → User, or None when absent (backward-compat)
    require_admin  — Bearer ADMIN token → User, else 403
                     (transitional X-Admin-Key fallback when ADMIN_KEY is set)
"""

import os
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import User, WhatsAppGroup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
JWT_SECRET   = os.getenv("JWT_SECRET", "dev-insecure-secret-change-me")
JWT_ALG      = "HS256"
JWT_EXP_MIN  = int(os.getenv("JWT_EXPIRE_MINUTES", "1440"))
ADMIN_KEY    = os.getenv("ADMIN_KEY")          # optional transitional static key
_bearer      = HTTPBearer(auto_error=False)


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------
def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Join code generator  (e.g. "AIDS-7K9P")
# ---------------------------------------------------------------------------
def generate_join_code(prefix: str = "GRP") -> str:
    clean = "".join(ch for ch in prefix.upper() if ch.isalpha())[:4] or "GRP"
    alphabet = string.ascii_uppercase + string.digits
    suffix = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"{clean}-{suffix}"


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------
def create_token(user: User, group: WhatsAppGroup) -> str:
    payload = {
        "sub":             str(user.id),
        "role":            user.role,
        "group_id":        user.group_id,
        "source_group_id": group.source_group_id,
        "exp":             datetime.now(timezone.utc) + timedelta(minutes=JWT_EXP_MIN),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def _decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired — log in again")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------
async def optional_user(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    """Returns the authenticated User, or None when no Bearer header is sent.
    Raises 401 for an invalid/expired token (never silently ignores a bad one)."""
    if creds is None:
        return None
    payload = _decode_token(creds.credentials)
    try:
        uid = int(payload.get("sub", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid token subject")
    user = await db.get(User, uid)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account not found or disabled")
    return user


async def require_admin(
    x_admin_key: Optional[str] = Header(default=None),
    current_user: Optional[User] = Depends(optional_user),
) -> Optional[User]:
    """ADMIN JWT → User (group-scoped). Transitional: a matching X-Admin-Key
    (only when ADMIN_KEY is configured) returns None = unscoped legacy access."""
    if current_user is not None and current_user.role == "ADMIN":
        return current_user
    if ADMIN_KEY and x_admin_key and secrets.compare_digest(x_admin_key, ADMIN_KEY):
        return None
    raise HTTPException(status_code=403, detail="Admin privileges required")
