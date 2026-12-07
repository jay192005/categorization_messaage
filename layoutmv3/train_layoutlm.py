"""
train_layoutlm.py
-----------------
Fine-tunes microsoft/layoutlmv3-base on notice poster images.

Before running:
  1. Create layoutmv3/dataset_images/ and add your poster JPEGs.
  2. Create layoutmv3/training_data.json with this structure:
       [
         {
           "image_path": "C:/Projects/.../dataset_images/poster1.jpg",
           "words":  ["Placement", "Drive", "2026"],
           "boxes":  [[x0,y0,x1,y1], ...],   <- normalised 0-1000
           "label":  1                        <- see CATEGORIES index below
         },
         ...
       ]
  3. Run:  python layoutmv3/train_layoutlm.py
  4. Then: python layoutmv3/optimize_model.py
"""

import json
import os

import torch
from datasets import Dataset
from PIL import Image
from transformers import (
    LayoutLMv3ForSequenceClassification,
    LayoutLMv3Processor,
    Trainer,
    TrainingArguments,
)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR   = r"C:\Projects\messge_categorization\layoutmv3"
DATA_FILE  = os.path.join(BASE_DIR, "training_data.json")
OUTPUT_DIR = os.path.join(BASE_DIR, "my-custom-layoutlmv3")

# ---------------------------------------------------------------------------
# Category schema  (must match ML label set in main.py)
# ---------------------------------------------------------------------------
CATEGORIES = ["ACADEMICS", "CAREERS", "EVENTS", "ADMINISTRATION", "URGENT_ACTION", "OTHER"]
id2label   = {i: label for i, label in enumerate(CATEGORIES)}
label2id   = {label: i for i, label in enumerate(CATEGORIES)}

# ---------------------------------------------------------------------------
# Load dataset
# ---------------------------------------------------------------------------
if not os.path.exists(DATA_FILE):
    raise FileNotFoundError(
        f"{DATA_FILE} not found.\n"
        "Create training_data.json with real labelled notice images before training.\n"
        "See the docstring at the top of this file for the required format."
    )

print("Loading dataset...")
with open(DATA_FILE, "r") as f:
    raw_data = json.load(f)

for item in raw_data:
    item["image"] = Image.open(item["image_path"]).convert("RGB")

dataset = Dataset.from_list(raw_data)
print(f"  {len(dataset)} training samples loaded.")

# ---------------------------------------------------------------------------
# Model & processor
# ---------------------------------------------------------------------------
print("Loading LayoutLMv3 base model...")
processor = LayoutLMv3Processor.from_pretrained("microsoft/layoutlmv3-base", apply_ocr=False)
model = LayoutLMv3ForSequenceClassification.from_pretrained(
    "microsoft/layoutlmv3-base",
    num_labels=len(CATEGORIES),
    id2label=id2label,
    label2id=label2id,
)

# ---------------------------------------------------------------------------
# Tokenisation
# ---------------------------------------------------------------------------
def prepare_examples(examples):
    encoding = processor(
        examples["image"],
        examples["words"],
        boxes=examples["boxes"],
        truncation=True,
        padding="max_length",
        max_length=512,
    )
    encoding["labels"] = examples["label"]
    return encoding

print("Tokenising...")
encoded_dataset = dataset.map(
    prepare_examples,
    batched=True,
    remove_columns=dataset.column_names,
)

# ---------------------------------------------------------------------------
# Training  (tuned for RTX 2050 — 4 GB VRAM)
# ---------------------------------------------------------------------------
training_args = TrainingArguments(
    output_dir=OUTPUT_DIR,
    max_steps=500,
    per_device_train_batch_size=2,
    gradient_accumulation_steps=2,
    learning_rate=1e-5,
    save_steps=100,
    fp16=True,
    logging_steps=10,
    remove_unused_columns=False,
)

trainer = Trainer(
    model=model,
    args=training_args,
    train_dataset=encoded_dataset,
)

print("Starting training...")
trainer.train()

# ---------------------------------------------------------------------------
# Save
# ---------------------------------------------------------------------------
model.save_pretrained(OUTPUT_DIR)
processor.save_pretrained(OUTPUT_DIR)
print(f"Model saved to {OUTPUT_DIR}")
print("Next step: python layoutmv3/optimize_model.py")
