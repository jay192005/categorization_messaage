# WhatsApp Notice Classifier — BE AI&DS

AI-powered pipeline that monitors a WhatsApp group, classifies notices using a TF-IDF SVM (text) and LayoutLMv3 (images), and stores results in MySQL with an approve/reject workflow API.

## Stack
- **Node.js** — WhatsApp client (`whatsapp-web.js`), media decryption, ingestion
- **Python FastAPI** — Smart Router, SVM + LayoutLMv3 inference, REST API
- **MySQL 8.0+** — `notices`, `notice_categories`, `categories` tables
- **Scikit-learn SVM** — 0.16 MB text classifier (6 categories)
- **LayoutLMv3** — Multimodal OCR + vision classifier for image notices

## Categories
`ACADEMICS` · `CAREERS` · `EVENTS` · `ADMINISTRATION` · `URGENT_ACTION` · `OTHER`

## Quick Start

```bash
# 1. Apply database schema
mysql -u root -p < schema.sql

# 2. Start FastAPI server
python main.py

# 3. Start WhatsApp listener (separate terminal)
node index.js
# Scan QR code on first run — session saved to .wwebjs_auth/
```

## Retrain SVM
```bash
python text_message_model/train_svm_classifier.py
```

## Retrain LayoutLMv3
```bash
cd layoutmv3
python train_layoutlm.py      # fine-tune
python optimize_model.py      # INT8 quantize
python test_accuracy.py       # verify
```
# NoticeFlow
