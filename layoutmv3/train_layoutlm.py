import os
import json
import torch
from PIL import Image
from transformers import LayoutLMv3ForSequenceClassification, LayoutLMv3Processor, TrainingArguments, Trainer
from datasets import Dataset

# 1. Absolute Paths Configuration
BASE_DIR = r"C:\Projects\messge_categorization\layoutmv3"
DATA_FILE = os.path.join(BASE_DIR, "training_data.json")
OUTPUT_DIR = os.path.join(BASE_DIR, "my-custom-layoutlmv3")
IMAGES_DIR = os.path.join(BASE_DIR, "dataset_images")

os.makedirs(IMAGES_DIR, exist_ok=True)

# 2. Strict Category Schema
CATEGORIES = [
    "ACADEMICS", 
    "CAREERS", 
    "EVENTS", 
    "ADMINISTRATION", 
    "URGENT_ACTION", 
    "OTHER"
]
id2label = {i: label for i, label in enumerate(CATEGORIES)}
label2id = {label: i for i, label in enumerate(CATEGORIES)}

# 3. Dummy Data Generator (Runs only if you haven't created training_data.json yet)
if not os.path.exists(DATA_FILE):
    print("⚠️ training_data.json not found. Generating dummy data to test GPU pipeline...")
    dummy_image_path = os.path.join(IMAGES_DIR, "dummy_poster.jpg")
    Image.new('RGB', (800, 1200), color=(255, 255, 255)).save(dummy_image_path)
    
    dummy_data = [
        {
            "image_path": dummy_image_path,
            "words": ["Placement", "Drive", "2026"],
            "boxes": [[100, 100, 300, 150], [310, 100, 500, 150], [510, 100, 700, 150]],
            "label": label2id["CAREERS"]
        },
        {
            "image_path": dummy_image_path,
            "words": ["In-sem", "Exam", "Timetable"],
            "boxes": [[100, 200, 300, 250], [310, 200, 500, 250], [510, 200, 700, 250]],
            "label": label2id["ACADEMICS"]
        }
    ]
    with open(DATA_FILE, "w") as f:
        json.dump(dummy_data, f, indent=4)
    print("✅ Dummy data created. Replace this with your actual extracted OCR data later.\n")

# 4. Load Dataset
print("Loading dataset...")
with open(DATA_FILE, "r") as f:
    raw_data = json.load(f)

# Convert image paths to actual PIL Image objects in memory
for item in raw_data:
    item["image"] = Image.open(item["image_path"]).convert("RGB")

dataset = Dataset.from_list(raw_data)

# 5. Initialize Model & Processor
print("Downloading/Loading LayoutLMv3 Base Model...")
processor = LayoutLMv3Processor.from_pretrained("microsoft/layoutlmv3-base", apply_ocr=False)
model = LayoutLMv3ForSequenceClassification.from_pretrained(
    "microsoft/layoutlmv3-base",
    num_labels=len(CATEGORIES),
    id2label=id2label,
    label2id=label2id
)

# 6. Tokenization Mapping
def prepare_examples(examples):
    encoding = processor(
        examples["image"], 
        examples["words"], 
        boxes=examples["boxes"], 
        truncation=True, 
        padding="max_length", 
        max_length=512
    )
    encoding["labels"] = examples["label"]
    return encoding

print("Tokenizing dataset...")
encoded_dataset = dataset.map(prepare_examples, batched=True, remove_columns=dataset.column_names)

# 7. Training Configuration for RTX 2050
training_args = TrainingArguments(
    output_dir=OUTPUT_DIR,
    max_steps=500,                  # Adjust based on dataset size (epochs vs steps)
    per_device_train_batch_size=2,  # Strictly 2 to avoid Out-Of-Memory on 4GB VRAM
    gradient_accumulation_steps=2,  # Simulates a batch size of 4
    learning_rate=1e-5,
    save_steps=100,
    fp16=True,                      # Hardware acceleration for RTX GPUs
    logging_steps=10,
    remove_unused_columns=False     # Critical for LayoutLMv3
)

trainer = Trainer(
    model=model,
    args=training_args,
    train_dataset=encoded_dataset,
)

# 8. Execute Training
print("🚀 Starting GPU Training...")
trainer.train()

# 9. Save Custom Model
print(f"💾 Saving trained model to {OUTPUT_DIR}...")
model.save_pretrained(OUTPUT_DIR)
processor.save_pretrained(OUTPUT_DIR)
print("✅ Training Complete! You can now run optimize_model.py.")