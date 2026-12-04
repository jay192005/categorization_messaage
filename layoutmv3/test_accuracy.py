import torch
import os
from PIL import Image
from transformers import LayoutLMv3Processor

# 1. Paths matching your working directory
PROCESSOR_DIR = "./my-custom-layoutlmv3"
MODEL_PATH = "./my-custom-layoutlmv3-optimized.pt"

print("Loading Processor and Optimized INT8 Model...")
# The processor was not compressed, so it loads from the original folder
processor = LayoutLMv3Processor.from_pretrained(PROCESSOR_DIR, apply_ocr=False)

# Load the entirely optimized model into CPU RAM (Bypass PyTorch 2.6 security check)
model = torch.load(MODEL_PATH, weights_only=False)
model.eval() # Lock the weights for inference

# 2. Create a simulated test document
print("\nProcessing Test Poster...")
test_image = Image.new("RGB", (800, 1200), (255, 255, 255))
test_words = ["Placement", "Drive", "TCS", "CTC"]
test_boxes = [[100, 100, 300, 150], [310, 100, 500, 150], [100, 160, 300, 200], [310, 160, 500, 200]]

# 3. Tokenize input
encoding = processor(
    test_image, 
    test_words, 
    boxes=test_boxes, 
    return_tensors="pt", 
    truncation=True, 
    padding="max_length", 
    max_length=512
)

# 4. Run Inference
with torch.no_grad():
    outputs = model(**encoding)

# Convert raw logits to percentage probabilities
probs = torch.nn.functional.softmax(outputs.logits.squeeze(), dim=0)

print("\n📊 --- MODEL CONFIDENCE SCORES ---")
for i, prob in enumerate(probs):
    category = model.config.id2label[i]
    confidence = prob.item() * 100
    print(f"{category.ljust(18)}: {confidence:.2f}%")