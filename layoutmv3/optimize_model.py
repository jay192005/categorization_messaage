import torch
import os
from transformers import LayoutLMv3ForSequenceClassification

# 1. Absolute Paths Configuration
BASE_DIR = r"C:\Projects\messge_categorization\layoutmv3"
input_model_path = os.path.join(BASE_DIR, "my-custom-layoutlmv3")
output_model_path = os.path.join(BASE_DIR, "my-custom-layoutlmv3-optimized.pt")

print(f"Loading heavy FP32 model from {input_model_path}...")
model = LayoutLMv3ForSequenceClassification.from_pretrained(input_model_path)
model.to("cpu")

# 2. Configure STRICT Name-Based Quantization for 143MB Target
print("Configuring INT8 Quantization...")
qconfig_spec = {}

for name, module in model.named_modules():
    
    # Target 1: Compress the Neural Network layers
    if isinstance(module, torch.nn.Linear):
        if "rel_pos" in name or "position" in name:
            qconfig_spec[name] = None # Protect layout spatial layers
        else:
            qconfig_spec[name] = torch.quantization.default_dynamic_qconfig
            
    # Target 2: Compress the massive 154 MB Vocabulary Dictionary
    elif isinstance(module, torch.nn.Embedding):
        if "position" in name:
            qconfig_spec[name] = None # Protect layout spatial layers
        else:
            # Embeddings require "weight-only" compression
            qconfig_spec[name] = torch.quantization.float_qparams_weight_only_qconfig

# 3. Apply Compression
print("Compressing Linear & Embedding weights to INT8...")
quantized_model = torch.quantization.quantize_dynamic(
    model, 
    qconfig_spec,  
    dtype=torch.qint8
)

# 4. Save
print(f"Saving optimized model to {output_model_path}...")
torch.save(quantized_model, output_model_path)

size_mb = os.path.getsize(output_model_path) / (1024 * 1024)
print(f"✅ Optimization Complete!")
print(f"🎯 Final Model Size: {size_mb:.2f} MB")