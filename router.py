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
import re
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
# Devanagari detection — fired before the English classifier.
# When a message is predominantly Devanagari script it goes straight to the
# Admin Queue with routing_reason="non_english_script" so the classifier
# (trained on English) never sees it and doesn't hallucinate a category.
# ---------------------------------------------------------------------------
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def is_devanagari(text: str, min_chars: int = 6, min_ratio: float = 0.20) -> bool:
    """True when ≥ min_chars Devanagari codepoints AND ≥ min_ratio of all chars."""
    if not text:
        return False
    deva_chars = [c for c in text if _DEVANAGARI_RE.match(c)]
    return len(deva_chars) >= min_chars and len(deva_chars) / max(len(text), 1) >= min_ratio

# ---------------------------------------------------------------------------
# Urgency detection — module-level compiled once.
# English cues use \b word boundaries; Devanagari deliberately does NOT
# (\b is ASCII-centric and misbehaves around Devanagari codepoints).
# ---------------------------------------------------------------------------
_URGENT_RE = re.compile(
    r"\b(urgent(ly)?|asap|immediately|final call|last (date|chance|reminder)|"
    r"deadline (is )?today|today (before|by)|before \d{1,2}\s?(am|pm|o'?clock)|"
    r"strict(ly)? (action|before)|without delay|do it today|mandatory today)\b"
    r"|आजच|तात्काळ|तात्कालीन|अत्यंत कठीण|घाई|अंतिम तारीख|अंतिम संधी|कालपेक्षा|"
    r"लगेच|जास्त वेळ नाही|कडून तातडीचा|तातडीशी",
    re.IGNORECASE,
)

# Probability cue: URGENT_ACTION share at/above this also flags urgency.
_URGENT_PROB_THRESHOLD = 25.0


def detect_urgency(combined_text: str, probs: Optional[Dict[str, Any]]) -> bool:
    """True when either the wording or the classifier mass signals urgency."""
    if combined_text and _URGENT_RE.search(combined_text):
        return True
    if probs:
        try:
            return float(probs.get("URGENT_ACTION", 0.0)) >= _URGENT_PROB_THRESHOLD
        except (TypeError, ValueError):
            return False
    return False

# Caption-first shortcut constants (module-level so regex is compiled once)
_CAPTION_SKIP_LEN  = 60    # chars — "PFA" / "check this" won't trigger
_CAPTION_SKIP_CONF = 70.0  # % confidence threshold
_CAPTION_SKIP_GAP  = 15.0  # min gap between top-1 and top-2 probability
_BOILERPLATE       = re.compile(
    r"\b(attached|attachment|find\s+the|see\s+below|pfa|refer\s+to|"
    r"check\s+this|please\s+find|as\s+attached|refer\s+attached)\b",
    re.IGNORECASE,
)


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
            "is_urgent":      False,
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
    routing["is_urgent"] = detect_urgency(text, res["probabilities"])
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


def _clean_filename(fname: Optional[str]) -> str:
    """
    Converts a filename into classifier-friendly words.
    MahaDBT_Scholarship_Circular_2026.pdf → MahaDBT Scholarship Circular 2026
    Returns empty string for generic/missing filenames.
    """
    if not fname or _is_generic_filename(fname):
        return ""
    stem = os.path.splitext(fname)[0]
    # Replace separators with spaces
    stem = re.sub(r"[_\-.]", " ", stem)
    # Insert space between CamelCase boundaries
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)
    # Insert space between letters and digits
    stem = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", stem)
    return re.sub(r"\s+", " ", stem).strip()


def _fuse(*parts: Optional[str]) -> str:
    """
    Combines caption + filename + extracted_text into a single classifier input.
    Skips None/empty parts, deduplicates repeated content.
    """
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        s = (p or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return " ".join(out).strip()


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
    bypass_reason:    Optional[str],
    loop_executor,
) -> RouterResult:
    """
    Full router matrix.

    Classifier input is always built by fusing three pieces:
      1. WhatsApp caption (raw_text) + quoted_text
      2. Cleaned filename  (MahaDBT_Scholarship_2026.pdf → MahaDBT Scholarship 2026)
      3. Extracted content (PyMuPDF / RapidOCR / Office parser)

    All three are combined via _fuse() before the semantic vector is computed.
    """
    import asyncio

    cap    = clean_plain_text(caption or "")
    quoted = clean_plain_text(quoted_text or "")
    # context = caption + quoted reply
    context  = f"{quoted} {cap}".strip() if quoted else cap
    fname    = _clean_filename(media_filename)   # cleaned filename words

    has_text  = bool(context)
    has_media = bool(media_path and os.path.exists(media_path))
    mime      = (media_mime_type or "").lower().split(";")[0].strip()
    wa_lower  = (wa_type or "").lower()

    msg_type = _effective_msg_type(wa_type, mime, has_media, has_text)

    # ── Node.js firewall bypassed (audio / oversized / blocked ext) ──────
    if bypass_reason:
        combined = _fuse(context, fname)
        if combined:
            r = _classify(combined, msg_type)
            r["routing"]["reason"] = bypass_reason + " | " + r["routing"]["reason"]
            return r
        return _bypass(msg_type, bypass_reason)

    # ── Audio / Voice notes ───────────────────────────────────────────────
    if msg_type == "AUDIO" or wa_lower in ("audio", "ptt") or mime.startswith("audio/"):
        return _bypass("AUDIO", "Audio/voice note — no readable content")

    # ── Empty ─────────────────────────────────────────────────────────────
    if not has_text and not has_media:
        return _bypass("TEXT", "Empty message — no text or media")

    # ── Devanagari / non-English script guard ─────────────────────────────
    # Bypass the English classifier when the caption is predominantly Devanagari
    # (Marathi, Hindi). The classifier was trained on English and would assign a
    # random English category. The Admin Queue admin then reviews these manually.
    # is_urgent is still detected via _URGENT_RE (Devanagari patterns included).
    if has_text and is_devanagari(context):
        r = _bypass(msg_type, "non_english_script")
        r["routing"]["is_urgent"] = detect_urgency(context, None)
        return r

    # ── POLL / Scheduled Event ────────────────────────────────────────────
    if msg_type == "POLL" or wa_lower in ("poll_creation", "poll", "scheduled_event_creation"):
        combined = _fuse(context, fname)
        if not combined:
            return _bypass("POLL", "Poll with no readable title or options")
        return _classify(combined, "POLL")

    # ── Video with caption ────────────────────────────────────────────────
    if wa_lower == "video" or (msg_type == "VIDEO" and not context):
        combined = _fuse(context, fname)
        if combined:
            return _classify(combined, "MIXED", model_used="SEMANTIC_TEXT")
        return _bypass("VIDEO", "Video without caption — no text to classify")

    # ── Contact / Location ────────────────────────────────────────────────
    if wa_lower in ("vcard", "multi_vcard", "location"):
        combined = _fuse(context, fname)
        if combined:
            return _classify(combined, "OTHER", model_used="SEMANTIC_TEXT")
        return _bypass("OTHER", "Contact/location without meaningful text")

    # ── TEXT only (no media) ──────────────────────────────────────────────
    if has_text and not has_media:
        return _classify(context, "TEXT")

    # ── MEDIA paths below ─────────────────────────────────────────────────

    # Code files — never extract syntax; use caption + filename only
    if _is_code(media_path, mime):
        combined = _fuse(context, fname)
        if not combined:
            return _bypass("DOCUMENT", "Code file without meaningful caption or filename")
        final_type = "MIXED" if context else "DOCUMENT"
        return _classify(combined, final_type, model_used="SEMANTIC_TEXT")

    # Archive files — safe namelist only, never extract to disk
    if _is_archive(media_path, mime):
        ext_result    = await asyncio.get_event_loop().run_in_executor(
            loop_executor, extract_media_text, media_path, mime)
        archive_clues = ext_result["extracted_text"]
        combined      = _fuse(context, fname, archive_clues)
        if not combined:
            return _bypass("DOCUMENT", "Archive with no caption or meaningful filenames")
        final_type = "MIXED" if context else "DOCUMENT"
        return _classify(combined, final_type, model_used="SEMANTIC_TEXT")

    # All other media: full extraction
    # ── Caption-first shortcut for images ────────────────────────────────
    # If the image has a substantial caption (≥ 60 chars), is not a vague
    # redirect phrase, and the classifier is already confident (≥ 70%),
    # skip OCR entirely — saves ~4-15 seconds per image.
    if has_text and has_media and mime.startswith("image/"):
        cap_clean = context.strip()
        is_boilerplate = bool(_BOILERPLATE.search(cap_clean))
        if len(cap_clean) >= _CAPTION_SKIP_LEN and not is_boilerplate:
            quick     = _classify(_fuse(cap_clean, fname), msg_type)
            top_conf  = quick["routing"]["top_confidence"]
            # Also check the probability gap — a narrow margin means the image
            # may resolve the ambiguity, so don't skip OCR in that case.
            probs_sorted = sorted(quick["probs"].values(), reverse=True)
            gap = probs_sorted[0] - probs_sorted[1] if len(probs_sorted) > 1 else top_conf
            if top_conf >= _CAPTION_SKIP_CONF and gap >= _CAPTION_SKIP_GAP:
                quick["routing"]["reason"] = (
                    f"Caption-first shortcut — OCR skipped "
                    f"(conf={top_conf}% ≥ {_CAPTION_SKIP_CONF}%, gap={gap:.1f}% ≥ {_CAPTION_SKIP_GAP}%) | "
                    + quick["routing"]["reason"]
                )
                quick["ocr_ran"] = False
                print(f"  [Router] caption shortcut — skipped OCR "
                      f"(conf={top_conf}%, gap={gap:.1f}%)")
                return quick

    try:
        ext_result = await asyncio.get_event_loop().run_in_executor(
            loop_executor, extract_media_text, media_path, mime)
    except Exception as e:
        print(f"⚠️  Extraction exception: {e}")
        combined = _fuse(context, fname)
        if combined:
            r = _classify(combined, "DOCUMENT")
            r["routing"]["reason"] = f"Encrypted or unreadable attachment | {r['routing']['reason']}"
            return r
        return _bypass("DOCUMENT", "Encrypted or unreadable attachment")

    extracted = ext_result["extracted_text"]
    engine    = ext_result["engine"]
    readable  = ext_result["readable"]

    # ── IMAGE only (no caption) ───────────────────────────────────────────
    if msg_type == "IMAGE" and not has_text:
        if not readable:
            return _bypass("IMAGE", "Unreadable or text-free image")
        combined = _fuse(fname, extracted)
        return _classify(combined, "IMAGE",
                         extracted_text=extracted,
                         model_used="OCR_PIPELINE")

    # ── IMAGE + Caption (MIXED) ───────────────────────────────────────────
    if msg_type in ("IMAGE", "MIXED") and has_text:
        if readable:
            combined = _fuse(context, fname, extracted)
            return _classify(combined, "MIXED",
                             extracted_text=extracted,
                             model_used="HYBRID")
        # OCR failed — classify caption + filename only
        combined = _fuse(context, fname)
        r = _classify(combined, "MIXED", model_used="HYBRID")
        r["extracted_text"] = None
        return r

    # ── DOCUMENT (PDF / Office / text / etc.) ────────────────────────────
    if readable:
        combined   = _fuse(context, fname, extracted)
        used       = "HYBRID" if context else "SEMANTIC_TEXT"
        final_type = "MIXED" if context else "DOCUMENT"
        return _classify(combined, final_type,
                         extracted_text=extracted,
                         model_used=used)

    # Document unreadable — fall back to caption + filename
    combined = _fuse(context, fname)
    if combined:
        r = _classify(combined, "DOCUMENT")
        r["routing"]["reason"] = (
            f"Could not extract text from {engine or 'attachment'} | "
            + r["routing"]["reason"]
        )
        return r

    return _bypass("DOCUMENT", f"Unreadable {engine or 'attachment'} with no caption")
