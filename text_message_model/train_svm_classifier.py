import os
import pandas as pd
import pickle
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.svm import SVC
from sklearn.pipeline import make_pipeline
from sklearn.model_selection import train_test_split
from sklearn.metrics import classification_report

# 1. Paths
BASE_DIR     = r"C:\Projects\messge_categorization\text_message_model"
CSV_FILE     = os.path.join(BASE_DIR, "final_merged_dataset.csv")
AUGMENT_FILE = os.path.join(BASE_DIR, "augmented_samples.csv")
MODEL_OUTPUT = os.path.join(BASE_DIR, "whatsapp_svm_model.pkl")

# 2. Load base dataset + augmented common-phrase samples
print(f"Loading dataset from {CSV_FILE}...")
df = pd.read_csv(CSV_FILE)
base_count = len(df)

if os.path.exists(AUGMENT_FILE):
    print(f"Loading augmented samples from {AUGMENT_FILE}...")
    aug = pd.read_csv(AUGMENT_FILE)
    # Drop augmented rows whose text already exists in the base set (avoid duplicates)
    aug = aug[~aug["text"].isin(df["text"])]
    df = pd.concat([df, aug], ignore_index=True)
    print(f"  Base samples    : {base_count}")
    print(f"  Added samples   : {len(aug)}")
    print(f"  Total samples   : {len(df)}")

print(f"\nLabel distribution:\n{df['label'].value_counts().to_string()}\n")

# 3. Split into training and testing (stratified so every class is represented)
X_train, X_test, y_train, y_test = train_test_split(
    df['text'], df['label'], test_size=0.1, random_state=42, stratify=df['label']
)

# 4. Build the ultra-lightweight pipeline
# TF-IDF with bigrams captures phrases like "placement drive", "last date".
print("Training Support Vector Machine (SVM)...")
pipeline = make_pipeline(
    TfidfVectorizer(
        stop_words='english',
        max_features=8000,
        ngram_range=(1, 2),      # unigrams + bigrams
        sublinear_tf=True,       # log-scale term frequency — better on short messages
        min_df=1,
    ),
    SVC(kernel='linear', probability=True)
)

# 5. Train the model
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
