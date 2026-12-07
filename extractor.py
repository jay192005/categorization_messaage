"""
extractor.py  —  CPU-only text extraction layer
------------------------------------------------
Extracts readable text from every media type the router handles.
No PyTorch, no CUDA, no GPU.

Bounded extraction caps (rule R6):
  - PDFs:          pages 1-3 (digital); pages 1-2 at 150 DPI (scanned)
  - Images:        full page, standard RapidOCR defaults
  - .txt/.md/.json read first 8 KB (UTF-8 with latin-1 fallback)
  - .zip/.tar.gz:  inspect max 30 filenames (never extract to disk)
  - .xlsx:         up to 4000 chars per sheet, stop early
  - .docx:         pure stdlib XML strip (no lxml)
  - .pptx:         title + first body paragraph per slide (up to 20 slides)
  - .csv:          first 100 rows, 4 columns max
  - Code files:    never feed syntax to classifier

All extraction functions return {"extracted_text": str, "engine": str, "readable": bool}
"readable" = extracted_text has at least 10 non-whitespace characters.
"""

import csv
import io
import os
import re
import tarfile
import zipfile
from typing import Dict, Optional

from PIL import Image

# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------
_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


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
def _ocr_pil(img: Image.Image) -> str:
    """Run RapidOCR on a PIL Image (RGB). Returns joined text."""
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    import numpy as np
    result, _ = _get_ocr()(np.array(img))
    if not result:
        return ""
    return " ".join(item[1] for item in result).strip()


def extract_image_text(path: str) -> str:
    return deglue_ocr_text(_ocr_pil(Image.open(path)))


# ---------------------------------------------------------------------------
# PDF  (PyMuPDF text layer → scanned fallback at 150 DPI)
# ---------------------------------------------------------------------------
_PDF_SCANNED_THRESHOLD = 15   # chars from digital layer → try OCR below this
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
            return text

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

        return deglue_ocr_text(re.sub(r"\s+", " ", " ".join(parts)).strip())
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# DOCX  (pure stdlib zip+XML — no lxml, no python-docx needed)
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
# ---------------------------------------------------------------------------
_XLSX_CHAR_CAP = 4000


def extract_xlsx_text(path: str) -> str:
    try:
        from openpyxl import load_workbook
        wb   = load_workbook(path, read_only=True, data_only=True)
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
# ---------------------------------------------------------------------------
_TEXT_READ_BYTES = 8 * 1024


def extract_text_file(path: str) -> str:
    for enc in ("utf-8", "latin-1"):
        try:
            with open(path, encoding=enc, errors="replace") as f:
                raw = f.read(_TEXT_READ_BYTES)
            # strip JSON structure noise — keep string values
            raw = re.sub(r'[{}\[\]"\\:,]', " ", raw)
            return re.sub(r"\s+", " ", raw).strip()
        except Exception:
            pass
    return ""


# ---------------------------------------------------------------------------
# ZIP  (safe namelist only, max 30 entries — never extract)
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
# TAR / TAR.GZ  (safe namelist only, max 30 entries — never extract)
# ---------------------------------------------------------------------------
def extract_tar_clues(path: str) -> str:
    try:
        with tarfile.open(path) as t:
            names = [m.name for m in t.getmembers()[:_ZIP_MAX_NAMES]]
        return re.sub(r"[/_.\-]", " ", " ".join(names)).strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Extension sets
# ---------------------------------------------------------------------------
CODE_EXTS = frozenset([
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".hpp",
    ".ipynb", ".json", ".xml", ".yml", ".yaml", ".html", ".htm",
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
    Returns {"extracted_text": str, "engine": str, "readable": bool}

    Never raises — all exceptions are caught and reported as unreadable.
    """
    if not path or not os.path.exists(path):
        return {"extracted_text": "", "engine": "none", "readable": False}

    ext  = os.path.splitext(path)[1].lower()
    mime = (mime or "").lower().split(";")[0].strip()

    # Helper to build result
    def result(text: str, engine: str) -> _RESULT:
        return {"extracted_text": text, "engine": engine, "readable": _readable(text)}

    try:
        # ── Image (regardless of WA-reported type, trust mime/ext) ────────
        if ext in IMAGE_EXTS or mime.startswith("image/"):
            return result(extract_image_text(path), "rapidocr")

        # ── PDF ──────────────────────────────────────────────────────────
        if ext == ".pdf" or mime == "application/pdf":
            return result(extract_pdf_text(path), "pymupdf")

        # ── DOCX ─────────────────────────────────────────────────────────
        if ext == ".docx" or "wordprocessingml" in mime:
            return result(extract_docx_text(path), "docx-xml")

        # ── XLSX ─────────────────────────────────────────────────────────
        if ext == ".xlsx" or "spreadsheetml" in mime:
            return result(extract_xlsx_text(path), "openpyxl")

        # ── PPTX ─────────────────────────────────────────────────────────
        if ext == ".pptx" or "presentationml" in mime:
            return result(extract_pptx_text(path), "pptx")

        # ── CSV ───────────────────────────────────────────────────────────
        if ext == ".csv" or mime == "text/csv":
            return result(extract_csv_text(path), "csv")

        # ── Plain text / Markdown / JSON ──────────────────────────────────
        if ext in TEXT_EXTS or mime.startswith("text/plain"):
            return result(extract_text_file(path), "text-read")

        if ext == ".json" or mime == "application/json":
            return result(extract_text_file(path), "json-read")

        # ── Code files — NEVER feed syntax to classifier ──────────────────
        if ext in CODE_EXTS or "javascript" in mime:
            return {"extracted_text": "", "engine": "code-skip", "readable": False}

        # ── ZIP ───────────────────────────────────────────────────────────
        if ext == ".zip" or mime in ("application/zip", "application/x-zip-compressed"):
            return result(extract_zip_clues(path), "zip-namelist")

        # ── TAR / TAR.GZ ──────────────────────────────────────────────────
        if ext in (".tar", ".gz", ".tgz") or mime == "application/x-tar":
            return result(extract_tar_clues(path), "tar-namelist")

        # ── Anything else (video, audio, RAR, 7z, …) ─────────────────────
        return {"extracted_text": "", "engine": "none", "readable": False}

    except Exception as exc:
        print(f"⚠️  extractor failed [{ext}]: {exc}")
        return {"extracted_text": "", "engine": "error", "readable": False}
