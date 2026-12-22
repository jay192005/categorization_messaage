"""
extractor.py  —  CPU-only text extraction layer
------------------------------------------------
Extracts readable text from every media type the router handles.
No PyTorch, no CUDA, no GPU.

Extraction rules:
  Digital PDF          → PyMuPDF pages 1-3 only
  Scanned PDF          → if digital < 15 chars, OCR pages 1-2 at 150 DPI
                         if OCR < 10 chars and no caption → BYPASSED
  Image as Document    → detected via image/* MIME → RapidOCR pipeline
  Office (.docx/pptx/xlsx/csv) → python-docx / python-pptx / openpyxl / csv
  Plain text/JSON/MD   → first 8 KB
  Code files           → NEVER extract syntax, return empty
  ZIP/TAR.GZ           → up to 30 filenames (namelist), never extract to disk
  RAR/7z               → caption + archive filename only (no extraction)
  Password/Corrupted   → catch error, classify caption if exists, else BYPASSED

Returns: {"extracted_text": str, "engine": str, "readable": bool}
"readable" = extracted_text has at least 10 non-whitespace characters.
"""

import csv
import io
import os
import re
import tarfile
import zipfile
from typing import Dict, Optional

from PIL import Image, ImageOps

# ---------------------------------------------------------------------------
# Shared RapidOCR singleton — initialised once at import time (or at FastAPI
# startup via warm_ocr_engine()).
#
# rapidocr-onnxruntime 1.x accepts flat kwargs that override config.yaml:
#   use_cls             – skip the 0°/180° orientation ONNX session (3 → 2 models)
#   max_side_len        – cap longest side before det (2000 → 1024)
#   Det.limit_type      – "max" caps the LONG side (was "min" = short side)
#   Det.limit_side_len  – max long-side resolution sent to det model
#   intra_op_num_threads / inter_op_num_threads – prevent core saturation
# ---------------------------------------------------------------------------
_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        _ocr_engine = _build_ocr()
    return _ocr_engine


def _build_ocr():
    _threads = int(os.getenv("OCR_THREADS", "1"))  # 1 for 2-vCPU VPS; raise for bigger machines
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(
        use_cls=False,                   # skip orientation model → ~33% fewer ONNX ops
        max_side_len=1024,               # was 2000; plenty for notice text
        **{
            "Det.limit_type":    "max",  # cap LONG side (better for tall posters)
            "Det.limit_side_len": 800,   # max long-side px sent to det model
        },
        intra_op_num_threads=_threads,   # env-driven; default 1 for 2-vCPU VPS
        inter_op_num_threads=1,          # sequential inter-op is sufficient
    )


def warm_ocr_engine():
    """Call once at FastAPI startup so the first real request does not pay cold ONNX latency."""
    global _ocr_engine
    if _ocr_engine is None:
        _ocr_engine = _build_ocr()
        # Synthetic warm-up image — a white image with printed text at poster
        # scale forces BOTH det and rec ONNX sessions to load their weights.
        # Must be large enough that det actually finds a text region to pass to rec.
        import numpy as np
        from PIL import ImageDraw
        warmup_img = Image.new("RGB", (640, 120), color=(255, 255, 255))
        draw = ImageDraw.Draw(warmup_img)
        draw.text((10, 10), "NOTICE: Exam scheduled Monday 9AM Hall B", fill=(0, 0, 0))
        draw.text((10, 50), "All students must carry Hall Ticket and ID", fill=(0, 0, 0))
        draw.text((10, 90), "Late entry strictly not allowed after 9:15", fill=(0, 0, 0))
        try:
            _ocr_engine(np.array(warmup_img))
        except Exception:
            pass   # warmup failure is non-fatal
        _threads = int(os.getenv("OCR_THREADS", "1"))
        print(f"✅ RapidOCR engine ready (use_cls=False, max_side=1024, threads={_threads}/1)")


# ---------------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------------
_NOISE = re.compile(
    r"[\u200e\u200f\u202a-\u202e\ufe0f]"   # bidi marks, variation selectors
    r"|[*_~`]{2,}"                           # WhatsApp bold/italic markers
)

_GLUE_WORDS = [
    "SCHOLARSHIP", "MAHADBT", "FREESHIP", "BONAFIDE", "PLACEMENT",
    "INTERNSHIP", "EXAMINATION", "EXAMINATIONS", "TIMETABLE", "TIMETABLES",
    "ADMIT", "HALL", "ADMISSION", "SCHEDULED", "ADMISSIONS", "RECRUITMENT",
    "CAMPUS", "PLACEMENTS", "DRIVE", "WORKSHOP", "HACKATHON", "UPDATES",
    "RESULT", "RESULTS", "NOTICE", "NOTICES", "DEPARTMENT", "PRINCIPAL",
    "DEADLINE", "REGISTRATION", "CERTIFICATE", "CERTIFICATES", "OFFICE",
    "LIBRARY", "LABORATORY", "SEMINAR", "SYMPOSIUM", "CULTURAL", "FEST",
    "HOLIDAY", "ANNOUNCEMENT", "IMPORTANT", "URGENT", "ATTENTION",
]


def deglue_ocr_text(text: str) -> str:
    """
    Restores spaces lost when RapidOCR fuses ALL-CAPS poster titles:
      MAHADBTSCHOLARSHIP2026 → MAHADBT SCHOLARSHIP 2026
    """
    if not text:
        return text
    text = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", text)
    for w in _GLUE_WORDS:
        text = re.sub(re.escape(w), f" {w} ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_plain_text(text: str) -> str:
    if not text:
        return ""
    t = _NOISE.sub("", text)
    return re.sub(r"\s+", " ", t).strip()


def _readable(text: str, threshold: int = 10) -> bool:
    return bool(text) and len(re.sub(r"\s+", "", text)) >= threshold


# ---------------------------------------------------------------------------
# Image  (RapidOCR, RGBA-safe)
# ---------------------------------------------------------------------------

# SHA-256 dedup cache: {hex_digest: extracted_text}
# Forwarded posters sent to multiple groups only pay the OCR cost once.
import hashlib
from functools import lru_cache

_ocr_cache: dict[str, str] = {}
_OCR_CACHE_MAX = 512          # evict oldest when over this size

# Hard file-size gate — images larger than this skip OCR entirely
_OCR_MAX_BYTES = 5 * 1024 * 1024   # 5 MB


def _resize_for_ocr(img: Image.Image, max_side: int = 800) -> Image.Image:
    """
    Downscale so the longest side ≤ max_side.
    Poster headlines and dates stay readable; pixel work drops proportionally.
    """
    if max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    return img


def _ocr_pil(img: Image.Image) -> str:
    """Run RapidOCR on a PIL Image. Returns joined text."""
    # Correct EXIF orientation before any processing — sideways phone shots
    # would otherwise produce garbled or empty OCR output.
    img = ImageOps.exif_transpose(img)

    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg

    # Resize before inference
    img = _resize_for_ocr(img, max_side=800)

    import numpy as np
    result, _ = _get_ocr()(np.array(img))
    if not result:
        return ""
    return " ".join(item[1] for item in result).strip()


def extract_image_text(path: str) -> str:
    """
    RapidOCR on any image file with:
      1. Hard size gate  — files > 5 MB return empty (caption-only fallback)
      2. SHA-256 cache   — forwarded posters run OCR only once
      3. Resize to 800px — before inference
    """
    # 1. Hard size gate — uses os.path.getsize() (no I/O on file content).
    #    Must come before open(path, "rb").read() to protect the 1536 MB container cap.
    try:
        if os.path.getsize(path) > _OCR_MAX_BYTES:
            print(f"  [OCR] skipped — file too large ({os.path.getsize(path)//1024} KB > {_OCR_MAX_BYTES//1024} KB)")
            return ""
    except OSError:
        return ""

    # 2. SHA-256 dedup cache — bytes are read HERE, only after the size gate passes.
    try:
        raw = open(path, "rb").read()
        digest = hashlib.sha256(raw).hexdigest()
        if digest in _ocr_cache:
            print(f"  [OCR] cache hit — skipping inference")
            return _ocr_cache[digest]
    except OSError:
        raw = None
        digest = None

    # 3. Run OCR (with resize inside _ocr_pil)
    result = deglue_ocr_text(_ocr_pil(Image.open(path)))

    # Store in cache (evict oldest entry when full)
    if digest:
        if len(_ocr_cache) >= _OCR_CACHE_MAX:
            _ocr_cache.pop(next(iter(_ocr_cache)))
        _ocr_cache[digest] = result

    return result


# ---------------------------------------------------------------------------
# PDF  (PyMuPDF digital text layer → scanned OCR fallback)
#
# Digital PDF  → PyMuPDF reads pages 1-3 only
# Scanned PDF  → digital layer < 15 chars → render pages 1-2 at 150 DPI + OCR
#                OCR result < 10 chars    → return empty (router sends to Admin Queue)
# ---------------------------------------------------------------------------
_PDF_SCANNED_THRESHOLD = 15   # min chars from digital layer before trying OCR
_PDF_OCR_THRESHOLD     = 10   # min chars from OCR to be considered readable
_PDF_MAX_DIGITAL_PAGES = 3
_PDF_MAX_SCANNED_PAGES = 2
_PDF_SCANNED_DPI       = 150  # low DPI is enough for column classification


def extract_pdf_text(path: str) -> str:
    import pymupdf

    try:
        doc = pymupdf.open(path)
    except Exception as e:
        raise RuntimeError(f"Cannot open PDF: {e}") from e

    try:
        # 1. Digital text layer (pages 1–3)
        text = ""
        for i in range(min(_PDF_MAX_DIGITAL_PAGES, len(doc))):
            text += doc[i].get_text() + "\n"
        text = re.sub(r"\s+", " ", text).strip()

        if _readable(text, _PDF_SCANNED_THRESHOLD):
            return text  # → DOCUMENT / SEMANTIC_TEXT

        # 2. Scanned PDF — render at 150 DPI and OCR (pages 1–2)
        scale  = _PDF_SCANNED_DPI / 72.0
        matrix = pymupdf.Matrix(scale, scale)
        parts  = []
        for i in range(min(_PDF_MAX_SCANNED_PAGES, len(doc))):
            pix      = doc[i].get_pixmap(matrix=matrix)
            img      = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            ocr_text = _ocr_pil(img)
            if ocr_text:
                parts.append(ocr_text)

        ocr_result = deglue_ocr_text(re.sub(r"\s+", " ", " ".join(parts)).strip())

        # If OCR returns < 10 chars, return empty → router will BYPASS to Admin Queue
        if not _readable(ocr_result, _PDF_OCR_THRESHOLD):
            return ""   # → BYPASSED / PENDING_REVIEW (no caption case)

        return ocr_result  # → DOCUMENT or MIXED / OCR_PIPELINE or HYBRID
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# DOCX  (pure stdlib zip+XML — no lxml needed)
# → DOCUMENT or MIXED / SEMANTIC_TEXT
# ---------------------------------------------------------------------------
_XML_TAG = re.compile(r"<[^>]+>")


def extract_docx_text(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
            xml = xml.replace("</w:p>", " ")        # paragraph break → space
            return re.sub(r"\s+", " ", _XML_TAG.sub("", xml)).strip()
    except (zipfile.BadZipFile, KeyError):
        return ""


# ---------------------------------------------------------------------------
# XLSX  (openpyxl, capped to 4000 chars)
# → DOCUMENT or MIXED / SEMANTIC_TEXT
# ---------------------------------------------------------------------------
_XLSX_CHAR_CAP = 4000


def extract_xlsx_text(path: str) -> str:
    try:
        from openpyxl import load_workbook
        wb    = load_workbook(path, read_only=True, data_only=True)
        parts: list[str] = []
        total = 0
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for cell in row:
                    if cell is not None:
                        s = str(cell).strip()
                        if s:
                            parts.append(s)
                            total += len(s)
                if total >= _XLSX_CHAR_CAP:
                    break
            if total >= _XLSX_CHAR_CAP:
                break
        wb.close()
        return re.sub(r"\s+", " ", " ".join(parts)).strip()[:_XLSX_CHAR_CAP]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# PPTX  (python-pptx; title + first body paragraph per slide, max 20 slides)
# → DOCUMENT or MIXED / SEMANTIC_TEXT
# ---------------------------------------------------------------------------
_PPTX_MAX_SLIDES = 20


def extract_pptx_text(path: str) -> str:
    try:
        from pptx import Presentation
        prs   = Presentation(path)
        parts: list[str] = []
        for slide in list(prs.slides)[:_PPTX_MAX_SLIDES]:
            for shape in slide.shapes:
                if not shape.has_text_frame:
                    continue
                for para in shape.text_frame.paragraphs[:2]:  # title + first body
                    t = para.text.strip()
                    if t:
                        parts.append(t)
        return re.sub(r"\s+", " ", " ".join(parts)).strip()
    except ImportError:
        return ""   # python-pptx not installed — skip gracefully
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# CSV  (stdlib, first 100 rows × 4 cols)
# → DOCUMENT or MIXED / SEMANTIC_TEXT
# ---------------------------------------------------------------------------
_CSV_MAX_ROWS = 100
_CSV_MAX_COLS = 4


def extract_csv_text(path: str) -> str:
    parts: list[str] = []
    for enc in ("utf-8", "latin-1"):
        try:
            with open(path, encoding=enc, newline="", errors="replace") as f:
                reader = csv.reader(f)
                for i, row in enumerate(reader):
                    if i >= _CSV_MAX_ROWS:
                        break
                    parts.extend(c.strip() for c in row[:_CSV_MAX_COLS] if c.strip())
            return re.sub(r"\s+", " ", " ".join(parts)).strip()
        except Exception:
            parts = []
    return ""


# ---------------------------------------------------------------------------
# Plain text / Markdown / JSON  (first 8 KB, UTF-8 with fallback)
# → DOCUMENT or MIXED / SEMANTIC_TEXT
# ---------------------------------------------------------------------------
_TEXT_READ_BYTES = 8 * 1024


def extract_text_file(path: str) -> str:
    for enc in ("utf-8", "latin-1"):
        try:
            with open(path, encoding=enc, errors="replace") as f:
                raw = f.read(_TEXT_READ_BYTES)
            # Strip JSON structure noise — keep string values only
            raw = re.sub(r'[{}\[\]"\\:,]', " ", raw)
            return re.sub(r"\s+", " ", raw).strip()
        except Exception:
            pass
    return ""


# ---------------------------------------------------------------------------
# ZIP  (safe namelist only, max 30 entries — NEVER extract to disk)
# Prevents zip bombs and malware execution.
# → DOCUMENT or MIXED / SEMANTIC_TEXT or BYPASSED
# ---------------------------------------------------------------------------
_ZIP_MAX_NAMES = 30


def extract_zip_clues(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()[:_ZIP_MAX_NAMES]
        return re.sub(r"[/_.\-]", " ", " ".join(names)).strip()
    except zipfile.BadZipFile:
        return ""


# ---------------------------------------------------------------------------
# TAR / TAR.GZ  (safe namelist only, max 30 entries — NEVER extract to disk)
# → DOCUMENT or MIXED / SEMANTIC_TEXT or BYPASSED
# ---------------------------------------------------------------------------
def extract_tar_clues(path: str) -> str:
    try:
        with tarfile.open(path) as t:
            names = [m.name for m in t.getmembers()[:_ZIP_MAX_NAMES]]
        return re.sub(r"[/_.\-]", " ", " ".join(names)).strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# RAR / 7z  — no extraction at all (no rarfile/py7zr dependency required)
# Uses caption + archive filename only.
# Returns empty so router falls back to caption-only classification.
# → DOCUMENT or MIXED / SEMANTIC_TEXT or BYPASSED
# ---------------------------------------------------------------------------
def extract_rar_7z_clues() -> str:
    # Never attempt to open RAR/7z — just return empty.
    # The router will use caption + filename as the classification context.
    return ""


# ---------------------------------------------------------------------------
# Extension sets
# ---------------------------------------------------------------------------
CODE_EXTS = frozenset([
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".hpp",
    ".ipynb", ".xml", ".yml", ".yaml", ".html", ".htm",
    ".css", ".sql", ".rb", ".go", ".rs", ".php", ".swift", ".kt",
    ".r", ".m", ".sh", ".bash", ".ps1",
])

IMAGE_EXTS = frozenset([".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"])

TEXT_EXTS  = frozenset([".txt", ".md", ".markdown", ".log"])


# ---------------------------------------------------------------------------
# Master dispatch
# ---------------------------------------------------------------------------
_RESULT = Dict[str, object]


def extract_media_text(path: str, mime: Optional[str] = None) -> _RESULT:
    """
    Master dispatcher — maps file type to correct extractor.

    Returns {"extracted_text": str, "engine": str, "readable": bool}

    Never raises — all exceptions are caught.
    Password-protected / corrupted files return readable=False so the router
    can decide whether to classify caption-only or send to Admin Queue.
    """
    if not path or not os.path.exists(path):
        return {"extracted_text": "", "engine": "none", "readable": False}

    ext  = os.path.splitext(path)[1].lower()
    mime = (mime or "").lower().split(";")[0].strip()

    def result(text: str, engine: str) -> _RESULT:
        return {"extracted_text": text, "engine": engine, "readable": _readable(text)}

    try:
        # ── Image (image/* MIME reroutes into OCR pipeline) ───────────────
        # Covers images sent as Documents (HD flyers sent as .jpg/.png files)
        if ext in IMAGE_EXTS or mime.startswith("image/"):
            return result(extract_image_text(path), "rapidocr")
            # → IMAGE or MIXED / OCR_PIPELINE or HYBRID

        # ── Digital or Scanned PDF ────────────────────────────────────────
        # Digital  → PyMuPDF pages 1-3 → DOCUMENT or MIXED / SEMANTIC_TEXT
        # Scanned  → OCR pages 1-2 at 150 DPI → DOCUMENT or MIXED / OCR_PIPELINE
        # Unreadable scanned (< 10 chars) + no caption → BYPASSED
        if ext == ".pdf" or mime == "application/pdf":
            return result(extract_pdf_text(path), "pymupdf")

        # ── DOCX → DOCUMENT or MIXED / SEMANTIC_TEXT ─────────────────────
        if ext == ".docx" or "wordprocessingml" in mime:
            return result(extract_docx_text(path), "docx-xml")

        # ── XLSX → DOCUMENT or MIXED / SEMANTIC_TEXT ─────────────────────
        if ext == ".xlsx" or "spreadsheetml" in mime:
            return result(extract_xlsx_text(path), "openpyxl")

        # ── PPTX → DOCUMENT or MIXED / SEMANTIC_TEXT ─────────────────────
        if ext == ".pptx" or "presentationml" in mime:
            return result(extract_pptx_text(path), "pptx")

        # ── CSV → DOCUMENT or MIXED / SEMANTIC_TEXT ──────────────────────
        if ext == ".csv" or mime == "text/csv":
            return result(extract_csv_text(path), "csv")

        # ── Plain text / Markdown → DOCUMENT or MIXED / SEMANTIC_TEXT ────
        if ext in TEXT_EXTS or mime.startswith("text/plain"):
            return result(extract_text_file(path), "text-read")

        # ── JSON → DOCUMENT or MIXED / SEMANTIC_TEXT ─────────────────────
        if ext == ".json" or mime == "application/json":
            return result(extract_text_file(path), "json-read")

        # ── Code files → NEVER feed syntax to classifier ──────────────────
        # Router uses caption + cleaned filename only (e.g. Lab4_DBMS.sql → ACADEMICS)
        # Generic filename with no caption → BYPASSED (handled in router.py)
        if ext in CODE_EXTS or "javascript" in mime:
            return {"extracted_text": "", "engine": "code-skip", "readable": False}

        # ── ZIP → safe namelist, max 30 entries, never extract to disk ────
        if ext == ".zip" or mime in ("application/zip", "application/x-zip-compressed"):
            return result(extract_zip_clues(path), "zip-namelist")

        # ── TAR / TAR.GZ → safe namelist, max 30 entries ─────────────────
        if ext in (".tar", ".gz", ".tgz") or mime == "application/x-tar":
            return result(extract_tar_clues(path), "tar-namelist")

        # ── RAR / 7z → caption + archive filename only (no extraction) ───
        if ext in (".rar", ".7z") or mime in (
            "application/x-rar-compressed",
            "application/x-rar",
            "application/x-7z-compressed",
        ):
            return {"extracted_text": extract_rar_7z_clues(), "engine": "rar-7z-skip", "readable": False}

        # ── Anything else (video, audio, unknown) ────────────────────────
        return {"extracted_text": "", "engine": "none", "readable": False}

    except Exception as exc:
        # Password-protected / corrupted file — catches cleanly, no crash.
        # Returns readable=False so router classifies caption-only or BYPASSes.
        print(f"⚠️  extractor failed [{ext}/{mime}]: {exc}")
        return {"extracted_text": "", "engine": "error", "readable": False}
