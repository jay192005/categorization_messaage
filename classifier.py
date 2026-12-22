"""
classifier.py
-------------
Unified CPU-only semantic classification engine.

Pipeline:  text → BAAI/bge-small-en-v1.5 (ONNX) → LogisticRegression
           + conservative domain keyword boost → routing decision

Used by FastAPI as a singleton — load() once at startup, then call
classify(text) per request (thread-safe, pure inference).

The `model_used` value returned maps to the live MySQL ENUM
('SVM_TEXT', 'VISION_LAYOUTLM', 'OCR_FALLBACK', 'HYBRID'):
  - semantic only            → 'SVM_TEXT'
  - semantic + keyword boost → 'HYBRID' (boost contributed)
  - OCR/PDF-extracted text   → 'OCR_FALLBACK'  (set by router, not here)
"""

import os
import pickle
import re
import threading
from typing import Dict, List, Optional

MODEL_DIR    = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "text_message_model")
CLF_PATH     = os.path.join(MODEL_DIR, "semantic_notice_clf.pkl")
# Respect FASTEMBED_CACHE_PATH env var (set in Docker) so the model cache
# lands on the persistent model_cache volume; fall back to the baked-in path.
CACHE_DIR    = os.environ.get("FASTEMBED_CACHE_PATH") or os.path.join(MODEL_DIR, "fastembed_cache")

# bge-small query/passage convention: prepend "Represent this sentence for
# searching relevant passages: " improves retrieval-style similarity.
_BGE_PREFIX = "Represent this sentence for searching relevant passages: "

# ---------------------------------------------------------------------------
# Domain keyword boost (conservative — phrase must actually appear)
# ---------------------------------------------------------------------------
ADMIN_PATTERNS = re.compile(
    r"scholarship|mahadbt|freeship|bonafide|"
    r"tuition fee|exam fee|fee receipt|fees? (payment|structure)|"
    r"\bebc\b|\bid card\b|identity card|leaving certificate|\blc\b|"
    r"no dues|office circular|eligibility form",
    re.IGNORECASE,
)
URGENT_PATTERNS = re.compile(
    r"\burgent(ly)?\b|immediately|final call|strictly before|today before|"
    r"last chance|mandatory today|report immediately|without delay|"
    r"last date|asap|right now|strict action|do it today",
    re.IGNORECASE,
)
CAREERS_PATTERNS = re.compile(
    r"\binternship\b|\bstipend\b|\bctc\b|\blpa\b|placement drive|campus drive|"
    r"recruiter|hiring|shortlisted|interview|offer letter|pre-?placement|tpo",
    re.IGNORECASE,
)
ACADEMIC_PATTERNS = re.compile(
    r"exam(?:s|inations?|s)?\b|exam timetable|timetable|in-?sem|end-?sem|"
    r"lecture|practical(?: exam)?|assignment|syllabus|attendance|tutorial|"
    r"unit test|lab batch|\bsppu\b|reschedul|hall ticket",
    re.IGNORECASE,
)
EVENT_PATTERNS = re.compile(
    r"\bhackathon\b|cultural fest|tech fest|workshop|symposium|audition|"
    r"sports day|tournament|cultural event|club activity",
    re.IGNORECASE,
)

# NOTE:
# - Distinctive admin terms (scholarship/mahadbt/freeship/bonafide) match as
#   substrings — safe, and keeps the boost working on OCR-glued text.
# - "hall ticket" is an ACADEMICS signal (exam context), not admin.
BOOSTS = {
    "ADMINISTRATION": (ADMIN_PATTERNS, 0.14),
    "URGENT_ACTION":  (URGENT_PATTERNS, 0.10),
    "CAREERS":        (CAREERS_PATTERNS, 0.06),
    "ACADEMICS":      (ACADEMIC_PATTERNS, 0.16),
    "EVENTS":         (EVENT_PATTERNS, 0.05),
}

# Urgency-coupling: when an urgent phrase lands on a message whose subject is
# another matched category (scholarship deadline, fee deadline), attach the
# urgency to the subject too — this is the dual-routing signal.
_URGENT_SUBJECT_COUPLING = 0.05   # extra for the subject category
_URGENT_SELF_COUPLING    = 0.06   # extra for URGENT_ACTION itself

# Total boost cap — prevents keyword matches from overriding a strong
# semantic winner (e.g. "carry ID card for the fest" stays EVENTS).
MAX_TOTAL_BOOST = 0.32


class SemanticClassifier:
    """Singleton wrapper: embedder + logistic regression + keyword boost."""

    def __init__(self):
        self._embedder = None
        self._clf      = None
        self._meta     = None
        self._classes: List[str] = []
        self._lock     = threading.Lock()
        self._ready    = False

    # ── lifecycle ────────────────────────────────────────────────────────
    def load(self):
        """Loads the embedding model and classifier. Call once at startup."""
        from fastembed import TextEmbedding

        if self._ready:
            return
        with self._lock:
            if self._ready:
                return

            if not os.path.exists(CLF_PATH):
                raise FileNotFoundError(
                    f"Classifier not found at {CLF_PATH}. "
                    "Run text_message_model/train_semantic_model.py first."
                )
            with open(CLF_PATH, "rb") as f:
                self._meta = pickle.load(f)

            self._clf     = self._meta["classifier"]
            self._classes = list(self._clf.classes_)

            os.makedirs(CACHE_DIR, exist_ok=True)
            _local_only = os.environ.get("FASTEMBED_LOCAL_ONLY", "false").strip().lower() in ("1", "true", "yes")
            self._embedder = TextEmbedding(
                model_name=self._meta["embed_model"],
                cache_dir=CACHE_DIR,
                threads=1,                        # 1 intra-op thread — prevents core saturation
                enable_cpu_mem_arena=False,        # releases peak RAM after long OCR texts
                local_files_only=_local_only,      # True in Docker once model volume is seeded
            )
            self._ready = True
            print(f"✅ Semantic classifier ready "
                  f"({self._meta['embed_model']}, trained {self._meta.get('trained_at','?')[:19]}, "
                  f"holdout acc {self._meta.get('holdout_accuracy',0)*100:.1f}%)")

    # ── inference ────────────────────────────────────────────────────────
    # Maximum characters fed to the embedder.
    # College notice titles, dates, and action items appear in the first
    # ~500 chars. 1,200 chars covers even verbose PDF extracts while keeping
    # encoding time flat regardless of OCR output length.
    _EMBED_MAX_CHARS = 1_200

    def _embed(self, text: str):
        # Truncate before embedding so long OCR output stays fast.
        # Slice at the last space inside the limit so a word isn't cut in half.
        if len(text) > self._EMBED_MAX_CHARS:
            cut = text[: self._EMBED_MAX_CHARS].rfind(" ")
            text = text[: cut if cut > 0 else self._EMBED_MAX_CHARS]
        vecs = list(self._embedder.embed([_BGE_PREFIX + text]))
        return vecs[0]

    def classify(self, text: str) -> Dict[str, object]:
        """
        Classify one text.
        Returns:
            {
              "probabilities": {category: pct_float},   # sums to 100
              "top_category":  str,
              "top_score":      float,                   # 0-100
              "boost_applied":  bool,
              "boosted":        {category: boost_pct},   # diagnostics
            }
        """
        if not self._ready:
            self.load()

        import numpy as np
        vec = np.array([self._embed(text)])
        probs = self._clf.predict_proba(vec)[0]
        base  = {c: float(p) for c, p in zip(self._classes, probs)}

        # ── conservative keyword boost ──────────────────────────────────
        boosted = {}
        applied = 0.0
        for cat, (pat, boost) in BOOSTS.items():
            if cat in base and pat.search(text):
                take = min(boost, MAX_TOTAL_BOOST - applied)
                if take > 0:
                    boosted[cat] = take
                    applied += take

        # ── urgency coupling (dual-routing signal) ──────────────────────
        # "Final call: submit scholarship form today" → the subject
        # (ADMINISTRATION) carries the deadline, so BOTH categories rise.
        if "URGENT_ACTION" in boosted and len(boosted) > 1:
            # attach urgency to the strongest non-urgent matched subject
            subject = max(
                (c for c in boosted if c != "URGENT_ACTION"),
                key=lambda c: base.get(c, 0.0),
            )
            room = MAX_TOTAL_BOOST - applied
            subj_take = min(_URGENT_SUBJECT_COUPLING, room)
            if subj_take > 0:
                boosted[subject] += subj_take
                applied += subj_take
            room = MAX_TOTAL_BOOST - applied
            urg_take = min(_URGENT_SELF_COUPLING, room)
            if urg_take > 0:
                boosted["URGENT_ACTION"] += urg_take
                applied += urg_take

        if boosted:
            # add boost mass, then renormalise to sum to 1
            for cat, add in boosted.items():
                base[cat] = base[cat] + add
            total = sum(base.values())
            base  = {c: v / total for c, v in base.items()}

        top_cat = max(base, key=base.get)
        return {
            "probabilities": {c: round(v * 100, 2) for c, v in base.items()},
            "top_category":  top_cat,
            "top_score":      round(base[top_cat] * 100, 2),
            "boost_applied":  bool(boosted),
            "boosted":        {c: round(v * 100, 2) for c, v in boosted.items()},
        }


# module-level singleton
classifier = SemanticClassifier()


# ---------------------------------------------------------------------------
# Routing evaluation — matches the production rules exactly
# ---------------------------------------------------------------------------
def evaluate_routing(probs: Dict[str, float]) -> Dict[str, object]:
    """
    Routing rules:
      ML Bypassed (probs=None)      → SEND_TO_ADMIN_QUEUE  / PENDING_REVIEW
      top < 40%                     → SEND_TO_ADMIN_QUEUE  / PENDING_REVIEW
      top >= 40% AND 2nd >= 25%     → AUTO_PUBLISH_DUAL    / PUBLISHED
      top >= 40% AND 2nd < 25%      → AUTO_PUBLISH         / PUBLISHED
    """
    s = sorted(probs.items(), key=lambda x: x[1], reverse=True)
    top_cat,    top    = s[0]
    second_cat, second = s[1] if len(s) > 1 else (None, 0.0)

    # Rule 1: top < 40% → admin queue
    if top < 40.0:
        return {
            "action":         "SEND_TO_ADMIN_QUEUE",
            "status":         "PENDING_REVIEW",
            "top_confidence": round(top, 2),
            "categories":     [(top_cat, round(top, 2), True)],
            "reason":         f"Low confidence ({top:.1f}%) — held for manual approval",
        }

    # Rule 2: top >= 40% AND 2nd >= 25% → dual publish
    if (second_cat is not None
            and top_cat != "OTHER" and second_cat != "OTHER"
            and second >= 25.0):
        return {
            "action":         "AUTO_PUBLISH_DUAL",
            "status":         "PUBLISHED",
            "top_confidence": round(top, 2),
            "categories":     [
                (top_cat,    round(top, 2),    True),
                (second_cat, round(second, 2), False),
            ],
            "reason": (f"Dual intent: '{top_cat}' {top:.1f}% + "
                       f"'{second_cat}' {second:.1f}% — published to both categories"),
        }

    # Rule 3: top >= 40% AND 2nd < 25% → single publish
    return {
        "action":         "AUTO_PUBLISH",
        "status":         "PUBLISHED",
        "top_confidence": round(top, 2),
        "categories":     [(top_cat, round(top, 2), True)],
        "reason":         f"'{top_cat}' {top:.1f}% — auto published to one category",
    }
