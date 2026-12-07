"""
clean_dataset.py — Step 2: dataset audit & improvement.

Reads   : final_merged_dataset.csv  (raw original, untouched)
        + augmented_samples.csv     (phrase-coverage boost)
Writes  : dataset_clean.csv        (deduped, normalized, relabeled, augmented)

Rules
-----
1. Whitespace normalization + WhatsApp noise stripping.
2. Exact + normalized-text deduplication (prevents train/test leakage).
3. Label validation against the exact 6 categories.
4. Targeted relabel of genuine mislabels (urgent-reporting rows).
5. Class-balance augmentation: realistic Indian engineering-college WhatsApp
   phrasing (MahaDBT/EBC/freeship circulars, SPPU notices, TCS/Deloitte drives,
   hackathons, HOD urgent calls, short Hinglish updates).
"""
import os
import re
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VALID = {"ACADEMICS", "CAREERS", "EVENTS", "ADMINISTRATION", "URGENT_ACTION", "OTHER"}

# ── 1. Load raw sources ────────────────────────────────────────────────────
df = pd.read_csv(os.path.join(BASE_DIR, "final_merged_dataset.csv"))
print(f"Raw base rows            : {len(df)}")

aug = pd.read_csv(os.path.join(BASE_DIR, "augmented_samples.csv"))
print(f"Existing augmented rows  : {len(aug)}")

# ── 2. Normalize whitespace, strip WhatsApp noise (keep URLs/domain clues) ─
NOISE = re.compile(
    r"[\u200e\u200f\u202a-\u202e\ufe0f]|"      # bidi marks + variation selectors
    r"^\s*(urgent|important|note|attention|dear students)[\s:,-]*",  # salutation prefix
    re.IGNORECASE,
)

def clean_text(t: str) -> str:
    t = str(t)
    t = NOISE.sub("", t)                       # keep one leading strip
    t = re.sub(r"\s+", " ", t).strip()
    return t

df["text"] = df["text"].map(clean_text)
aug["text"] = aug["text"].map(clean_text)

# ── 3. Relabel genuine mislabels ───────────────────────────────────────────
# Urgent-reporting rows (roll numbers + respond ASAP) are URGENT_ACTION per
# the schema definition ("immediate reporting requirements"), not ADMINISTRATION.
RELABEL = re.compile(
    r"(respond asap|roll no|come to (the )?(dept|hod|department)|"
    r"meet (me|head of department|hod)|strict action|without delay|right now)",
    re.IGNORECASE,
)
admin_mask = df["label"].eq("ADMINISTRATION")
relabel_mask = admin_mask & df["text"].str.contains(RELABEL, na=False)
print(f"Relabeling ADMINISTRATION → URGENT_ACTION : {relabel_mask.sum()} rows")
df.loc[relabel_mask, "label"] = "URGENT_ACTION"

# ── 4. Class-balance augmentation ─────────────────────────────────────────
# Realistic Indian engineering-college WhatsApp phrasing per category.
NEW_SAMPLES = [
    # ADMINISTRATION — MahaDBT / EBC / freeship / bonafide / fees / ID / LC
    ("MahaDBT scholarship portal is now open for renewal, complete your application before 30th November", "ADMINISTRATION"),
    ("EBC scholarship students must submit income certificate to the office this week", "ADMINISTRATION"),
    ("Freeship form filling session for eligible students on Saturday in the seminar hall", "ADMINISTRATION"),
    ("Students applying for MahaDBT verify your Aadhaar and bank details on the portal", "ADMINISTRATION"),
    ("Bonafide certificate requests will be accepted till Friday at the office counter", "ADMINISTRATION"),
    ("Tuition fee payment for the even semester can be done online from Monday", "ADMINISTRATION"),
    ("Exam fee receipt must be shown at the entry gate during practicals", "ADMINISTRATION"),
    ("Leaving certificate applications are processed once no-dues are cleared", "ADMINISTRATION"),
    ("Collect your new ID card from the office between 10am and 2pm with the old one", "ADMINISTRATION"),
    ("Scholarship eligibility list is displayed on the department notice board", "ADMINISTRATION"),
    ("All scholarship holders must open a bank account linked with Aadhaar", "ADMINISTRATION"),
    ("The office will remain closed tomorrow for maintenance work", "ADMINISTRATION"),
    ("Grievance portal for exam form issues is active until Wednesday", "ADMINISTRATION"),
    ("Bus pass and railway concession forms available in admin office", "ADMINISTRATION"),
    ("Students must update their mobile number in the college portal", "ADMINISTRATION"),
    # ACADEMICS — SPPU exam notices / lab reschedules / curriculum
    ("SPPU has released the theory exam timetable for winter 2026", "ACADEMICS"),
    ("The OOP lab is rescheduled to Thursday 2pm due to a seminar", "ACADEMICS"),
    ("Unit test syllabus covers chapters 1 to 4 of the new curriculum", "ACADEMICS"),
    ("Tomorrow's DA lab batch 2 experiment is swapped with batch 3", "ACADEMICS"),
    ("The in-sem marks are uploaded on the student portal, verify them", "ACADEMICS"),
    ("External oral of CGL will be conducted on 20th at 10am", "ACADEMICS"),
    ("The study material for module 3 is shared in the classroom group", "ACADEMICS"),
    ("Practical journal submission is expected before the next lab session", "ACADEMICS"),
    ("Micro-project topics must be finalized with your guide this week", "ACADEMICS"),
    ("Model question paper for end-sem is available in the library", "ACADEMICS"),
    # CAREERS — TCS / Infosys / Deloitte / internships / aptitude
    ("TCS NQT registration closes on 18th, eligible final year students apply", "CAREERS"),
    ("Deloitte is hiring BE CS and IT graduates, check the eligibility criteria", "CAREERS"),
    ("Infosys off-campus drive for 2026 batch, aptitude test on Sunday", "CAREERS"),
    ("The pre-placement talk by Accenture is tomorrow at 11am in the auditorium", "CAREERS"),
    ("Internship stipend of 15000 per month at a Pune-based startup", "CAREERS"),
    ("Shortlisted students for the Capgemini interview check your slots", "CAREERS"),
    ("Resume building workshop before the placement season starts", "CAREERS"),
    ("Group discussion practice session for placement preparation on Friday", "CAREERS"),
    ("Eligibility for campus drive is 60 percent throughout academics", "CAREERS"),
    ("The offer letter for selected candidates will be mailed this week", "CAREERS"),
    # EVENTS — hackathons / fests / workshops / symposiums
    ("Smart India Hackathon internal selection round on 22nd, register your team", "EVENTS"),
    ("The annual cultural fest auditions begin tomorrow in the auditorium", "EVENTS"),
    ("A two-day AI symposium is organized by the department next month", "EVENTS"),
    ("Robowars event at the tech fest, registration via the college portal", "EVENTS"),
    ("The gaming tournament finals are scheduled this Saturday evening", "EVENTS"),
    ("Free workshop on cloud computing by AWS certified trainers", "EVENTS"),
    ("The department is hosting an inter-college coding marathon", "EVENTS"),
    ("Photography and short-film competition entries open till month end", "EVENTS"),
    ("E-sports tournament registration link shared in the description", "EVENTS"),
    ("Alumni interaction session is arranged on the college foundation day", "EVENTS"),
    # URGENT_ACTION — strict deadlines / immediate reporting / warnings
    ("Final call: submit the scholarship form today before 4 PM or it will be rejected", "URGENT_ACTION"),
    ("All shortlisted students report to the TPO office immediately after this message", "URGENT_ACTION"),
    ("Strictly before 12 today, pending exam forms will not be accepted after that", "URGENT_ACTION"),
    ("Today before 5 PM the registration portal closes, do not miss the deadline", "URGENT_ACTION"),
    ("Last chance to pay the exam fee, portal shuts tonight", "URGENT_ACTION"),
    ("Mandatory today: attendance for the external exam briefing at 9 sharp", "URGENT_ACTION"),
    ("Students whose names appear below must meet the HOD right now", "URGENT_ACTION"),
    ("Immediate reporting to the department office for the absentees of yesterdays practical", "URGENT_ACTION"),
    ("Warning: disciplinary action for students found misusing the lab computers", "URGENT_ACTION"),
    ("Without delay, share your roll numbers for the hall ticket list", "URGENT_ACTION"),
    # OTHER — casual / Hinglish / greetings
    ("Good morning everyone have a nice day", "OTHER"),
    ("K kal se lecture cancel hai kya kisi ko pata hai", "OTHER"),
    ("Done sir, submitted the form", "OTHER"),
    ("Bhai notes bhej de kal exam hai", "OTHER"),
    ("Thank you so much for the update sir", "OTHER"),
    ("All the best to everyone for tomorrow", "OTHER"),
    ("Happy weekend everyone enjoy", "OTHER"),
    ("Any idea when results will come", "OTHER"),
    ("Sir when will we get our journals back", "OTHER"),
    ("Okay mam I will be present tomorrow", "OTHER"),
    ("Best of luck guys for the interview", "OTHER"),
    ("Koi movie plan hai is weekend", "OTHER"),
    # OCR-noise variants — RapidOCR frequently glues ALL-CAPS poster titles,
    # so the classifier must learn these concatenated forms too.
    ("MAHADBTSCHOLARSHIP2026-27 EBC and Freeship category students must apply", "ADMINISTRATION"),
    ("PLACEMENTDRIVE2026 TCS is visiting our campus CTC 6LPA", "CAREERS"),
    ("INSEMEXAMTIMETABLE displayed on the department notice board", "ACADEMICS"),
    ("HACKATHON2027 internal selection round register your team", "EVENTS"),
    ("BONAFIDECERTIFICATE requests accepted at the office counter till Friday", "ADMINISTRATION"),
    ("EXAMFEE receipt must be shown at the entry gate", "ADMINISTRATION"),
    ("SPPU WINTEREXAMTIMETABLE released check the portal", "ACADEMICS"),
    # SPPU exam-timetable phrasing (real circular wording)
    ("SPPU winter exam timetable released, in-semester examinations begin from 18 December", "ACADEMICS"),
    ("The in-sem examination timetable is displayed on the department notice board", "ACADEMICS"),
    ("SPPU exam timetable for winter 2026, practical exams follow the theory schedule", "ACADEMICS"),
    ("Students must carry hall tickets to every examination as per the timetable", "ACADEMICS"),
    ("End-sem theory exam schedule is out, check the SPPU portal for your seat number", "ACADEMICS"),
    ("SPPU has revised the winter examination timetable, new dates on the notice board", "ACADEMICS"),
]

new_df = pd.DataFrame(NEW_SAMPLES, columns=["text", "label"])
print(f"New augmentation rows    : {len(new_df)}")

# ── 5. Merge + deduplicate ────────────────────────────────────────────────
full = pd.concat([df, aug, new_df], ignore_index=True)
full = full.dropna(subset=["text", "label"])
full = full[full["label"].isin(VALID)]
full["_norm"] = full["text"].str.lower().str.strip()
before = len(full)
full = full.drop_duplicates(subset=["_norm"], keep="first").drop(columns=["_norm"])
print(f"Merged rows              : {before}  →  after dedupe: {len(full)}")

# ── 6. Balance check ───────────────────────────────────────────────────────
print("\nFinal class distribution:")
print(full["label"].value_counts().to_string())

out = os.path.join(BASE_DIR, "dataset_clean.csv")
full[["text", "label"]].to_csv(out, index=False)
print(f"\n✅ Wrote {out} ({len(full)} rows)")
