"""
export_admin_corrections.py  —  Step 4: active-learning helper.

Queries the live MySQL `whatsapp_notices` database for notices whose
category was corrected/confirmed by an admin
(notice_categories.assigned_by = 'ADMIN' AND is_primary = TRUE) and exports
(raw_text, extracted_text, correct_category) rows to CSV for merging
straight into the next retraining dataset.

Usage:
    python export_admin_corrections.py
    python export_admin_corrections.py --out my_corrections.csv
"""

import argparse
import asyncio
import csv
import os
from datetime import datetime, timezone

from sqlalchemy import select

from database import AsyncSessionLocal
from models import Category, Notice, NoticeCategory


async def fetch_corrections() -> list:
    """Returns [(raw_text, extracted_text, correct_category_name), ...]."""
    rows_out = []
    async with AsyncSessionLocal() as s:
        stmt = (
            select(
                Notice.raw_text,
                Notice.extracted_text,
                Category.name,
            )
            .select_from(NoticeCategory)
            .join(Notice,   NoticeCategory.notice_id   == Notice.id)
            .join(Category, NoticeCategory.category_id == Category.id)
            .where(
                NoticeCategory.assigned_by == "ADMIN",
                NoticeCategory.is_primary  == True,      # noqa: E712
            )
            .order_by(Notice.id.desc())
        )
        result = await s.execute(stmt)
        for raw_text, extracted, cat_name in result.fetchall():
            rows_out.append((raw_text, extracted, cat_name))
    return rows_out


async def main(out_path: str):
    rows = await fetch_corrections()

    if not rows:
        print("No admin-corrected notices found yet.")
        print("Admin corrections appear when PATCH /api/notices/{id}/approve")
        print("is called with an explicit 'override_category'.")
        return

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["text", "label", "source_text_kind", "exported_at"])
        ts = datetime.now(timezone.utc).isoformat()
        for raw_text, extracted, cat_name in rows:
            # Prefer the most content-rich text as the training sample
            text = (extracted or "").strip() or (raw_text or "").strip()
            kind = "extracted" if (extracted or "").strip() else "raw_caption"
            if text:
                w.writerow([text, cat_name, kind, ts])

    print(f"✅ Exported {len(rows)} admin-corrected samples → {out_path}")
    print("   Merge into text_message_model/dataset_clean.csv and rerun")
    print("   train_semantic_model.py to retrain.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    default_out = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "text_message_model",
        f"admin_corrections_{datetime.now():%Y%m%d}.csv",
    )
    ap.add_argument("--out", default=default_out, help="Output CSV path")
    args = ap.parse_args()
    asyncio.run(main(args.out))
