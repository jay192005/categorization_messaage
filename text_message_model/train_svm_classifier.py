import os
import pandas as pd
import pickle
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.svm import SVC
from sklearn.pipeline import make_pipeline
from sklearn.model_selection import train_test_split
from sklearn.metrics import classification_report

# 1. Paths
BASE_DIR = r"C:\Projects\messge_categorization\text_message_model"
CSV_FILE = os.path.join(BASE_DIR, "final_merged_dataset.csv")
MODEL_OUTPUT = os.path.join(BASE_DIR, "whatsapp_svm_model.pkl")

# 2. Load the Pristine Deduplicated Dataset
print(f"Loading dataset from {CSV_FILE}...")
df = pd.read_csv(CSV_FILE)

# 3. Split into training and testing
X_train, X_test, y_train, y_test = train_test_split(
    df['text'], df['label'], test_size=0.1, random_state=42
)

# 4. Build the ultra-lightweight pipeline
# TF-IDF converts text to word-frequency numbers.
# SVC (Support Vector Classifier) draws mathematical boundaries between categories.
print("Training Support Vector Machine (SVM)...")
pipeline = make_pipeline(
    TfidfVectorizer(stop_words='english', max_features=5000),
    SVC(kernel='linear', probability=True)
)

# 5. Train the model (Takes < 1 second)
pipeline.fit(X_train, y_train)

# 6. Evaluate Accuracy
print("\n--- Model Accuracy on Test Data ---")
predictions = pipeline.predict(X_test)
print(classification_report(y_test, predictions))

# 7. Save the tiny model file
with open(MODEL_OUTPUT, 'wb') as f:
    pickle.dump(pipeline, f)

size_mb = os.path.getsize(MODEL_OUTPUT) / (1024 * 1024)
print(f"\n✅ Training Complete!")
print(f"🎯 Final Model Size: {size_mb:.2f} MB (Zero GPU Required)")
