"""
router.py  —  Stage 2 Smart Router Matrix
------------------------------------------
Implements the full router matrix from the spec:
  Plain text, polls, images, image-as-document, digital/scanned PDFs,
  Office docs, plain text files, code files, archives, encrypted files,
  video+caption, video-only, audio, contacts/locations, oversized/blocked.

Returns a RouterResult dict consumed by classify_payload / classify_multipart.
No DB access here — all persistence is in main.py.

100% CPU-only. Never imports torch, CUDA, or GPU libraries.
"""

import os
from typing import Any, Dict, Optional

from classifier import classifier, evaluate_routing
from extractor import clean_plain_text, extract_media_text

# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------
RouterResult = Dict[str, Any]
# {
#   "message_type":   str (DB ENUM value),
#   "model_used":     str (DB ENUM value),
#   "extracted_text": str | None,
#   "probs":          dict | None  (None for BYPASSED),
#   "routing": {
#       "action":         str,
#       "status":         str,
#       "top_confidence": float,
#       "categories":     list[tuple],
#       "reason":         str,
#   }
# }

# ---------------------------------------------------------------------------
# Valid DB ENUM values
# ---------------------------------------------------------------------------
_VALID_MSG_TYPES = {
    "TEXT", "IMAGE", "DOCUMENT", "VIDEO", "AUDIO", "POLL", "MIXED", "OTHER",
}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"}


# ---------------------------------------------------------------------------
# Helper: BYPASSED result
# ---------------------------------------------------------------------------
def _bypass(msg_type: str, reason: str) -> RouterResult:
    return {
        "message_type":   msg_type,
        "model_used":     "BYPASSED",
        "extracted_text": None,
        "probs":          None,
        "routing": {
            "action":         "SEND_TO_ADMIN_QUEUE",
            "status":         "PENDING_REVIEW",
            "top_confidence": 0.0,
            "categories":     [],
            "reason":         reason,
        },
    }


# ---------------------------------------------------------------------------
# Helper: classify text and return RouterResult
# ---------------------------------------------------------------------------
def _classify(
    text:           str,
    msg_type:       str,
    extracted_text: Optional[str]  = None,
    model_used:     Optional[str]  = None,
) -> RouterResult:
    res     = classifier.classify(text)
    routing = evaluate_routing(res["probabilities"])
    used    = model_used or ("HYBRID" if res["boost_applied"] else "SEMANTIC_TEXT")
    return {
        "message_type":   msg_type,
        "model_used":     used,
        "extracted_text": extracted_text,
        "probs":          res["probabilities"],
        "routing":        routing,
    }


# ---------------------------------------------------------------------------
# Helper: determine effective message type (image-as-document fix)
# ---------------------------------------------------------------------------
def _effective_msg_type(
    wa_type:    Optional[str],
    mime:       Optional[str],
    has_media:  bool,
    has_text:   bool,
) -> str:
    t = (wa_type or "").upper()
    # Map WA-specific subtypes to DB ENUM values
    if t in ("PTT",):
        t = "AUDIO"
    elif t in ("POLL_CREATION", "SCHEDULED_EVENT_CREATION"):
        t = "POLL"
    elif t in ("VCARD", "MULTI_VCARD", "LOCATION"):
        t = "OTHER"

    if t not in _VALID_MSG_TYPES:
        t = "IMAGE" if has_media else "TEXT"

    # Image sent as Document: trust mime over WA type
    if t == "DOCUMENT" and (mime or "").startswith("image/"):
        t = "IMAGE"

    # Promote to MIXED when both caption and media are present
    if has_text and has_media and t in ("IMAGE", "DOCUMENT"):
        t = "MIXED"

    return t


# ---------------------------------------------------------------------------
# Helper: is this a code or archive file?
# ---------------------------------------------------------------------------
_CODE_EXTS = frozenset([
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".hpp",
    ".ipynb", ".json", ".xml", ".yml", ".yaml", ".html", ".htm",
    ".css", ".sql", ".rb", ".go", ".rs", ".php", ".swift", ".kt",
    ".r", ".m", ".sh", ".bash", ".ps1",
])
_ARCHIVE_EXTS = frozenset([".zip", ".tar", ".gz", ".tgz", ".rar", ".7z"])
_CODE_MIMES   = {"application/json", "application/javascript",
                 "text/javascript", "application/xml", "text/html"}


def _is_code(path: Optional[str], mime: Optional[str]) -> bool:
    if not path:
        return False
    ext  = os.path.splitext(path)[1].lower()
    mime = (mime or "").lower().split(";")[0].strip()
    return ext in _CODE_EXTS or mime in _CODE_MIMES


def _is_archive(path: Optional[str], mime: Optional[str]) -> bool:
    if not path:
        return False
    ext  = os.path.splitext(path)[1].lower()
    mime = (mime or "").lower().split(";")[0].strip()
    return ext in _ARCHIVE_EXTS or mime in (
        "application/zip", "application/x-tar",
        "application/x-rar-compressed", "application/x-7z-compressed",
    )


def _is_generic_filename(fname: Optional[str]) -> bool:
    """True when the filename carries no semantic information."""
    if not fname:
        return True
    stem = os.path.splitext(fname)[0].lower().strip()
    return stem in {"file", "document", "attachment", "unnamed", "untitled",
                    "download", "new document", "unknown"}


# ---------------------------------------------------------------------------
# Main async router entry point
# ---------------------------------------------------------------------------
async def route(
    *,
    caption:          str,
    quoted_text:      Optional[str],
    wa_type:          Optional[str],
    media_path:       Optional[str],
    media_mime_type:  Optional[str],
    media_filename:   Optional[str],
    media_size_bytes: Optional[int],
    bypass_reason:    Optional[str],     # set by Node.js firewall (R2/R5)
    loop_executor,                        # asyncio executor for blocking work
) -> RouterResult:
    """
    Full router matrix — synchronously dispatches extraction + classification
    via the loop executor so the event loop is never blocked.
    """
    import asyncio

    cap    = clean_plain_text(caption or "")
    quoted = clean_plain_text(quoted_text or "")
    context = f"{quoted} {cap}".strip() if quoted else cap

    has_text  = bool(context)
    has_media = bool(media_path and os.path.exists(media_path))
    mime      = (media_mime_type or "").lower().split(";")[0].strip()
    wa_lower  = (wa_type or "").lower()   # canonical lowercase for type checks

    msg_type  = _effective_msg_type(wa_type, mime, has_media, has_text)

    # ── Node.js firewall already bypassed this ────────────────────────────
    if bypass_reason:
        if context:
            r = _classify(context, msg_type)
            r["routing"]["reason"] = bypass_reason + " | " + r["routing"]["reason"]
            return r
        return _bypass(msg_type, bypass_reason)

    # ── Audio / Voice notes (before empty guard — may have no media_path) ─
    if msg_type == "AUDIO" or wa_lower in ("audio", "ptt") or mime.startswith("audio/"):
        return _bypass("AUDIO", "Audio/voice note — no readable content")

    # ── Empty: nothing to process ─────────────────────────────────────────
    if not has_text and not has_media:
        return _bypass("TEXT", "Empty message — no text or media")

    # ── POLL / Scheduled Event ────────────────────────────────────────────
    if msg_type == "POLL" or wa_lower in ("poll_creation", "poll", "scheduled_event_creation"):
        if not context:
            return _bypass("POLL", "Poll with no readable title or options")
        return _classify(context, "POLL")

    # ── Video with caption ────────────────────────────────────────────────
    if wa_lower in ("video",) or (msg_type == "VIDEO" and not context):
        if context:
            return _classify(context, "MIXED", model_used="SEMANTIC_TEXT")
        return _bypass("VIDEO", "Video without caption — no text to classify")

    # ── Audio / Voice notes (also checked early above — this handles MIXED audio)
    # This block is now only reached if bypass_reason was set for audio

    # ── Contact / Location ────────────────────────────────────────────────
    if wa_lower in ("vcard", "multi_vcard", "location"):
        if context:
            return _classify(context, "OTHER", model_used="SEMANTIC_TEXT")
        return _bypass("OTHER", "Contact/location without meaningful text")

    # ── TEXT only ─────────────────────────────────────────────────────────
    if has_text and not has_media:
        return _classify(context, "TEXT")

    # ── MEDIA only or MIXED (most cases below) ────────────────────────────

    # Code files — NEVER extract syntax
    if _is_code(media_path, mime):
        # Build classification context from caption + cleaned filename only
        fname_text = ""
        if media_filename:
            fname_text = os.path.splitext(media_filename)[0].replace("_", " ").replace("-", " ")
        clue = f"{context} {fname_text}".strip()

        if not clue or _is_generic_filename(media_filename):
            return _bypass("DOCUMENT", "Code file without meaningful caption or filename")
        return _classify(clue, "DOCUMENT" if not context else "MIXED",
                         model_used="SEMANTIC_TEXT")

    # Archive files — safe namelist only
    if _is_archive(media_path, mime):
        # Extraction uses zip.namelist() / tarfile — no disk extraction
        ext_result = await asyncio.get_event_loop().run_in_executor(
            loop_executor, extract_media_text, media_path, mime)
        archive_clues = ext_result["extracted_text"]
        clue = f"{context} {archive_clues}".strip()

        if not clue or _is_generic_filename(media_filename):
            return _bypass("DOCUMENT", "Archive with no caption or meaningful filenames")
        return _classify(clue, "DOCUMENT" if not context else "MIXED",
                         model_used="SEMANTIC_TEXT")

    # All other media: run full extraction
    try:
        ext_result = await asyncio.get_event_loop().run_in_executor(
            loop_executor, extract_media_text, media_path, mime)
    except Exception as e:
        # Encrypted / corrupted file — catch gracefully, never HTTP 500
        print(f"⚠️  Extraction exception: {e}")
        if context:
            r = _classify(context, "DOCUMENT")
            r["routing"]["reason"] = f"Encrypted or unreadable attachment | {r['routing']['reason']}"
            return r
        return _bypass("DOCUMENT", "Encrypted or unreadable attachment")

    extracted = ext_result["extracted_text"]
    engine    = ext_result["engine"]
    readable  = ext_result["readable"]

    # ── IMAGE only ────────────────────────────────────────────────────────
    if msg_type == "IMAGE" and not has_text:
        if not readable:
            return _bypass("IMAGE", "Unreadable or text-free image")
        return _classify(extracted, "IMAGE",
                         extracted_text=extracted,
                         model_used="OCR_PIPELINE")

    # ── IMAGE + Caption (MIXED) ───────────────────────────────────────────
    if msg_type in ("IMAGE", "MIXED") and has_text:
        if readable:
            fused = f"{context} {extracted}".strip()
            return _classify(fused, "MIXED",
                             extracted_text=extracted,
                             model_used="HYBRID")
        # OCR failed — classify caption only
        r = _classify(context, "MIXED", model_used="HYBRID")
        r["extracted_text"] = None
        return r

    # ── DOCUMENT (PDF / Office / text / etc.) ────────────────────────────
    if readable:
        fused     = f"{context} {extracted}".strip() if context else extracted
        used      = "HYBRID" if context else "SEMANTIC_TEXT"
        final_type = "MIXED" if context else "DOCUMENT"
        return _classify(fused, final_type,
                         extracted_text=extracted,
                         model_used=used)

    # Document unreadable — fall back to caption if available
    if context:
        r = _classify(context, "DOCUMENT")
        r["routing"]["reason"] = (
            f"Could not extract text from {engine or 'attachment'} | "
            + r["routing"]["reason"]
        )
        return r

    return _bypass("DOCUMENT", f"Unreadable {engine or 'attachment'} with no caption")
