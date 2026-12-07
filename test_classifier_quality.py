"""
test_classifier_quality.py — Step 5: end-to-end verification.

Runs the upgraded CPU pipeline on 14 realistic cases WITHOUT writing to
the live MySQL database (pure in-process router + classifier calls).

Covers: MahaDBT scholarship circulars, dual-routing urgent deadlines,
SPPU exam notices, placement drives, hackathons, HOD urgent calls,
greetings, vague messages, and real media extraction (RapidOCR / PyMuPDF).
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from PIL import Image, ImageDraw, ImageFont

from classifier import classifier, evaluate_routing
from extractor import extract_media_text
from main import smart_router

PASS, FAIL = "✅ PASS", "❌ FAIL"
results = []


def record(name, cond, detail=""):
    results.append((name, cond, detail))
    print(f"  {PASS if cond else FAIL}  {name}")
    if detail:
        print(f"        {detail}")


def run_text_case(idx, text, expect_top, expect_action=None, min_conf=None):
    res = classifier.classify(text)
    routing = evaluate_routing(res["probabilities"])
    detail = (f"top={res['top_category']} {res['top_score']}%  "
              f"action={routing['action']}  cats={[c[0] for c in routing['categories']]}  "
              f"status={routing['status']}")
    cond = res["top_category"] == expect_top
    if expect_action:
        cond = cond and routing["action"] == expect_action
    if min_conf is not None:
        cond = cond and res["top_score"] >= min_conf
    record(f"[{idx}] {expect_top}", cond, detail)


def run_dual_case(idx, text, expect_cats, expect_action):
    res = classifier.classify(text)
    routing = evaluate_routing(res["probabilities"])
    cats = [c[0] for c in routing["categories"]]
    detail = (f"top={res['top_category']} {res['top_score']}%  "
              f"action={routing['action']}  cats={cats}")
    cond = (expect_action == routing["action"]
            and all(c in cats for c in expect_cats)
            and len(cats) == len(expect_cats))
    record(f"[{idx}] dual {expect_cats}", cond, detail)


def run_router_case(idx, text, media_path, mime, expect):
    route = asyncio.run(smart_router(text, media_path, mime))
    if route.get("probs"):
        routing = evaluate_routing(route["probs"])
        detail = (f"model={route['model_used']}  top={route['top']} "
                  f"{route['top_score']}%  action={routing['action']}  "
                  f"status={routing['status']}  extracted={bool(route['extracted_text'])}")
        cond = routing["action"] == expect["action"] and route["top"] == expect.get("top")
    else:
        detail = f"model={route['model_used']}  no-probs (guard path)"
        cond = expect["action"] == "SEND_TO_ADMIN_QUEUE"
    record(f"[{idx}] router {expect['action']}", cond, detail)


# ───────────────────────────────────────────────────────────────────────────
# Media fixtures (real files → real RapidOCR/PyMuPDF extraction)
# ───────────────────────────────────────────────────────────────────────────
def make_fixture_image(path, title, lines):
    img = Image.new("RGB", (860, 640), "white")
    d = ImageDraw.Draw(img)
    try:
        big   = ImageFont.truetype("arialbd.ttf", 42)
        small = ImageFont.truetype("arial.ttf", 28)
    except Exception:
        big = small = ImageFont.load_default()
    d.text((50, 50), title, fill="black", font=big)
    y = 150
    for line in lines:
        d.text((50, y), line, fill="black", font=small)
        y += 55
    img.save(path)

def make_fixture_pdf(path, title, lines):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    y = 72
    page.insert_text((72, y), title, fontsize=22, fontname="hebo")
    y = 130
    for line in lines:
        page.insert_text((72, y), line, fontsize=12, fontname="helv")
        y += 26
    doc.save(path)
    doc.close()


os.makedirs("uploads", exist_ok=True)
fixture_img  = os.path.abspath("uploads/tq_scholarship.jpg")
fixture_pdf  = os.path.abspath("uploads/tq_exam_timetable.pdf")
make_fixture_image(fixture_img, "MAHADBT SCHOLARSHIP 2026-27", [
    "Renewal applications are open for all eligible students",
    "EBC and Freeship category students must apply",
    "Last date: 30 November 2026",
    "Contact the college office for bonafide certificates",
])
make_fixture_pdf(fixture_pdf, "SPPU WINTER EXAM TIMETABLE", [
    "The in-semester examinations begin from 18 December 2026",
    "Timetable is displayed on the department notice board",
    "Students must carry hall tickets to every examination",
    "Practical exams of all subjects follow the theory schedule",
])

# ───────────────────────────────────────────────────────────────────────────
print("=" * 78)
print("END-TO-END CLASSIFIER QUALITY TEST  (no DB writes)")
print("=" * 78)

# 1. MahaDBT / EBC scholarship circular → ADMINISTRATION ≥ 60%
run_text_case(1,
    "MahaDBT scholarship portal renewal is open for EBC and freeship students, "
    "submit income certificate at the office",
    "ADMINISTRATION", "AUTO_PUBLISH", 60.0)

# 2. Urgent scholarship deadline → dual ADMINISTRATION + URGENT_ACTION
run_dual_case(2,
    "Final call: submit MahaDBT scholarship form today before 4 PM "
    "otherwise your application will be rejected",
    ["ADMINISTRATION", "URGENT_ACTION"], "AUTO_PUBLISH_DUAL")

# 3. SPPU exam timetable / lab reschedule → ACADEMICS
run_text_case(3,
    "SPPU has released the in-sem exam timetable, check the department notice board",
    "ACADEMICS", "AUTO_PUBLISH")

run_text_case(4,
    "The OOP lab is rescheduled to Thursday 2pm due to the seminar",
    "ACADEMICS")

# 5. TCS / Deloitte internship or placement drive → CAREERS
run_text_case(5,
    "TCS and Deloitte campus placement drive for final year students next week",
    "CAREERS", "AUTO_PUBLISH")

run_text_case(6,
    "Internship opportunity with stipend at Infosys, aptitude test on Sunday",
    "CAREERS")

# 7. Hackathon / workshop flyer → EVENTS
run_text_case(7,
    "Smart India Hackathon internal selection on 22nd, register your team of six",
    "EVENTS", "AUTO_PUBLISH")

# 8. Urgent HOD reporting notice → URGENT_ACTION
run_text_case(8,
    "Students listed below report to the HOD office immediately, strict action will be taken",
    "URGENT_ACTION", "AUTO_PUBLISH")

# 9. Casual greeting → OTHER
run_text_case(9, "Good morning everyone", "OTHER")

# 10. Vague message → below 60%, PENDING_REVIEW
res = classifier.classify("Please check this and let me know by evening")
routing = evaluate_routing(res["probabilities"])
record("[10] vague → PENDING_REVIEW",
       routing["action"] == "SEND_TO_ADMIN_QUEUE" and routing["status"] == "PENDING_REVIEW",
       f"top={res['top_category']} {res['top_score']}%  action={routing['action']}")

# 11. Real fixture image through RapidOCR → ADMINISTRATION
img_ext = extract_media_text(fixture_img, "image/jpeg")
record("[11] RapidOCR extracts image text (≥10 chars)",
       img_ext["readable"] and len(img_ext["extracted_text"]) >= 10,
       f"engine={img_ext['engine']}  chars={len(img_ext['extracted_text'])}  "
       f"preview='{img_ext['extracted_text'][:60]}...'")
run_router_case(11, "", fixture_img, "image/jpeg",
                {"action": "AUTO_PUBLISH", "top": "ADMINISTRATION"})

# 12. Real fixture PDF through PyMuPDF → ACADEMICS
pdf_ext = extract_media_text(fixture_pdf, "application/pdf")
record("[12] PyMuPDF extracts PDF text (≥10 chars)",
       pdf_ext["readable"] and len(pdf_ext["extracted_text"]) >= 10,
       f"engine={pdf_ext['engine']}  chars={len(pdf_ext['extracted_text'])}")
run_router_case(12, "", fixture_pdf, "application/pdf",
                {"action": "AUTO_PUBLISH", "top": "ACADEMICS"})

# 13. Image with no readable text + no caption → admin queue
blank_img = os.path.abspath("uploads/tq_blank.jpg")
Image.new("RGB", (400, 400), (200, 200, 230)).save(blank_img)
run_router_case(13, "", blank_img, "image/jpeg",
                {"action": "SEND_TO_ADMIN_QUEUE"})

# 14. Short pointer caption + poster → fused extraction wins
run_router_case(14, "see attached poster", fixture_img, "image/jpeg",
                {"action": "AUTO_PUBLISH", "top": "ADMINISTRATION"})

# ── summary ────────────────────────────────────────────────────────────────
print()
print("=" * 78)
n_pass = sum(1 for _, r_ok, _ in results if r_ok)
print(f"RESULT: {n_pass}/{len(results)} passed")
for r_name, r_ok, _ in results:
    if not r_ok:
        print(f"  FAILED: {r_name}")
print("=" * 78)

# cleanup fixtures
for f in (fixture_img, fixture_pdf, blank_img):
    try:
        os.remove(f)
    except OSError:
        pass
