# NoticeFlow

NoticeFlow is a WhatsApp-first notice categorization system for a college or department. It connects a WhatsApp bot to a FastAPI backend, extracts text from messages and attachments, assigns one or more notice categories, stores the result in MySQL, and presents an interactive approval and review dashboard.

The deployed classification pipeline is CPU-only. It uses semantic text embeddings plus a Logistic Regression classifier, with OCR used for images and scanned PDFs. The repository also contains older TF-IDF/SVM and LayoutLMv3 experiments; they are **not** the default Docker inference path described below.

> **Important Docker status:** `docker-compose.yml` currently overrides the backend Dockerfile command with `uvicorn main:app`. The Docker image does not copy root `main.py`, so this override is incompatible with the image. Use `backend.app.main:app`, or remove the Compose `command:` override and rely on the Dockerfile command.

---

## Table of contents

1. [What the system does](#what-the-system-does)
2. [Production architecture](#production-architecture)
3. [End-to-end processing flow](#end-to-end-processing-flow)
4. [Categorization model](#categorization-model)
5. [Smart routing matrix](#smart-routing-matrix)
6. [OCR and document extraction](#ocr-and-document-extraction)
7. [Database design](#database-design)
8. [WhatsApp bot](#whatsapp-bot)
9. [REST API](#rest-api)
10. [React dashboard](#react-dashboard)
11. [Docker deployment](#docker-deployment)
12. [Configuration](#configuration)
13. [Local development](#local-development)
14. [Project structure](#project-structure)
15. [Training and testing](#training-and-testing)
16. [Legacy and compatibility code](#legacy-and-compatibility-code)
17. [Troubleshooting](#troubleshooting)

---

## What the system does

For every WhatsApp message, NoticeFlow can:

- accept text, captions, polls, images, PDFs, Office documents, code files, archives, video, and audio metadata;
- ignore own messages, statuses, broadcasts, allowed-group violations, reactions, stickers, filler text, and other noise;
- combine a caption, quoted reply, cleaned filename, and extracted document text;
- classify the final text into one of six categories:
  - `ACADEMICS`
  - `CAREERS`
  - `EVENTS`
  - `ADMINISTRATION`
  - `URGENT_ACTION`
  - `OTHER`
- automatically publish a high-confidence result;
- publish a top and second category when the result indicates dual intent;
- hold low-confidence or unsupported content for manual admin review;
- save uploaded media for dashboard access;
- support read, bookmark, category filtering, search, review, archive, and recategorization workflows.

---

## Production architecture

```text
WhatsApp
   |
   | whatsapp-web.js + Chromium
   v
Node.js perimeter bot
   |  X-Bot-Token
   |  JSON or multipart HTTP
   v
FastAPI backend ----------------> MySQL 8
   |                              |-- categories
   |-- Smart Router               |-- notices
   |-- FastEmbed ONNX embeddings  |-- notice_categories
   |-- LogisticRegression         |-- user_notice_states
   |-- RapidOCR                   |-- whatsapp_groups
   |-- PyMuPDF / Office parsers   +-- users
   |
   | /uploads media
   v
Nginx -> React dashboard
```

The Docker Compose stack contains four services:

| Service | Technology | Responsibility |
|---|---|---|
| `mysql` | MySQL 8.0 | Persistent notices, categories, users, and group state |
| `backend` | Python 3.11, FastAPI, PyMySQL | Classification, routing, extraction, persistence, and API |
| `whatsapp-bot` | Node.js 20, Chromium, `whatsapp-web.js` | WhatsApp listener, media download, filtering, and API upload |
| `frontend` | React 19, Vite, Nginx | Dashboard and static asset/API proxy |

The services share a bridge network. MySQL and FastAPI bind to loopback ports on the host; only the frontend port is normally exposed publicly.

---

## End-to-end processing flow

### 1. Stage 1: Node.js perimeter filter

The bot in `whatsapp-bot/src/prefilter.js` drops work before downloading or uploading:

- status and broadcast messages;
- messages sent by the linked account;
- groups outside `ALLOWED_GROUP_IDS`;
- stickers, reactions, calls, system events, revoked or ephemeral messages;
- GIF stickers;
- pure emoji/punctuation;
- common filler phrases such as `ok`, `thanks`, and `good morning`;
- empty messages with no media.

Quoted messages are not removed merely because their text is short.

### 2. Stage 1: media firewall

`whatsapp-bot/src/uploader.js` checks media metadata before transfer:

- executable and script extensions are blocked;
- video and audio have separate size limits;
- oversized media is skipped, but a meaningful caption can still be classified;
- voice notes and oversized files without usable text are bypassed;
- media below the configured limits is downloaded and sent as multipart/form-data;
- text-only and bypassed messages are sent as JSON.

Default limits are 20 MB for general media, 10 MB for video, and 10 MB for audio.

### 3. Media acquisition

`whatsapp-bot/src/index.js` supports several media retrieval paths:

1. direct decryption from WhatsApp media fields;
2. Puppeteer-accessed WhatsApp Web collections;
3. `whatsapp-web.js` built-in `downloadMedia()`.

Downloaded files are saved under the bot uploads directory and are later copied to the backend upload volume.

### 4. Stage 2: smart router

`router.py` builds the final classifier input from:

1. the WhatsApp caption;
2. quoted/replied text;
3. a cleaned media filename;
4. extracted PDF, OCR, or Office text.

Filename text is cleaned before classification. For example:

```text
MahaDBT_Scholarship_Circular_2026.pdf
        ↓
MahaDBT Scholarship Circular 2026
```

The router also:

- removes WhatsApp formatting noise;
- directs predominantly Devanagari text to the admin queue rather than making a random English-model prediction;
- detects urgent wording in English and Marathi/Hindi cues;
- skips OCR for an image when a substantial caption already has high confidence;
- runs extraction in a bounded worker executor instead of blocking the FastAPI event loop.

### 5. Persistence and dashboard

The backend stores:

- original and extracted text;
- message/media metadata;
- selected model and confidence;
- routing action and reason;
- notice status;
- AI-assigned and admin-assigned category tags.

The React dashboard reads the API directly and polls selected views while the browser tab is visible.

---

## Categorization model

### Training model

The production semantic classifier is trained by `text_message_model/train_semantic_model.py`.

```text
Text
  |
  v
BAAI/bge-small-en-v1.5
ONNX embedding via FastEmbed
  |
  v
384-dimensional sentence/vector representation
  |
  v
scikit-learn LogisticRegression
  |
  v
Six-category probability distribution
```

Training settings:

- embedding model: `BAAI/bge-small-en-v1.5`;
- classifier: `LogisticRegression`;
- `max_iter=1000`;
- `C=2.0`;
- `class_weight="balanced"`;
- stratified 80/20 train/holdout split;
- random seed `42`;
- ONNX CPU execution through FastEmbed.

The saved artifact is `text_message_model/semantic_notice_clf.pkl`. It contains the classifier, embedding model name, class names, training timestamp, row counts, and holdout accuracy.

### Runtime classifier

`classifier.py` loads the artifact once and exposes a thread-safe singleton.

For each classification:

1. the input is limited to approximately 1,200 characters;
2. the text is prefixed with a BGE passage/query convention string;
3. FastEmbed produces a vector;
4. Logistic Regression produces a probability for each class;
5. conservative domain keyword boosts adjust the probabilities;
6. probabilities are renormalized to sum to 100%.

The keyword boost is intentionally limited to avoid letting phrases override strong semantic predictions.

| Category signal | Example signals |
|---|---|
| `ADMINISTRATION` | scholarship, Mahadbt, freeship, fees, bonafide, ID card |
| `URGENT_ACTION` | urgent, ASAP, immediately, final call, last date |
| `CAREERS` | internship, placement, drive, recruiter, interview, stipend |
| `ACADEMICS` | exam, timetable, lecture, assignment, syllabus, hall ticket |
| `EVENTS` | hackathon, fest, workshop, symposium, sports |

Urgency can also double-route a notice to the matched subject category and `URGENT_ACTION`.

### Routing confidence

`classifier.evaluate_routing()` applies these rules:

| Top probability | Rule |
|---|---|
| below 40% | Send to admin queue |
| 40% or above; second is 25% or above; neither category is `OTHER` | Dual publish to both categories |
| 40% or above; second is below 25% | Single category publish |

This output is stored with the notice as `routing_action`, `model_probabilities`, `top_confidence`, and `routing_reason`.

---

## Smart routing matrix

`router.py` distinguishes message and media paths:

| Input | Behavior |
|---|---|
| Plain text | Direct semantic classification |
| Devanagari-dominant text | Send to admin queue; no English classifier guess |
| Poll or scheduled event | Classify readable title/options |
| Video with caption | Semantic classification using caption/filename |
| Video only | Usually bypassed |
| Audio or voice note | Bypassed; no speech-to-text is used |
| Contact or location | Caption/text classification or bypass |
| Image with no caption | RapidOCR, then semantic classification |
| Image with caption | Fuse caption, filename, and OCR where OCR is needed |
| Long, confident image caption | OCR may be skipped by the caption-first shortcut |
| Digital PDF | PyMuPDF text extraction from the first 1-3 pages |
| Scanned PDF | Render the first 1-2 pages and run RapidOCR |
| XLSX | Extract cell text, capped for inference |
| PPTX | Extract slide text |
| DOCX/CSV/text/JSON/Markdown | Format-specific text extraction |
| Code file | Use filename/caption only; do not feed source syntax |
| ZIP/TAR.GZ | Read only a bounded filename list, never extract the archive |
| RAR/7z | No archive extraction; use caption and filename |
| Corrupt/password-protected or unreadable file | Fall back to caption or bypass |

Uploaded message media is never inserted as a Base64 string. The backend stores a filesystem path and serves it through `/uploads`.

---

## OCR and document extraction

OCR and extraction are implemented in `extractor.py`.

### RapidOCR

The OCR engine is `rapidocr-onnxruntime`, using ONNX Runtime on CPU.

Runtime optimization:

- shared OCR singleton loaded lazily on the first extraction;
- optional synthetic warm-up helper exists in `extractor.py`, but `backend/app/main.py` does not currently call it during startup;
- `use_cls=False` to skip orientation handling;
- detector and recognition ONNX thread counts can be capped;
- longest OCR side capped at 1024 pixels;
- normal image processing resizes to 800 pixels;
- EXIF orientation is corrected;
- RGBA images are composited onto a white RGB background;
- OCR text is de-glued to separate fused words such as `MAHADBTSCHOLARSHIP`;
- image files above 5 MB bypass OCR;
- extracted text is cached by a SHA-256 hash for repeated forwards;
- OCR cache is bounded to 512 entries.

RapidOCR is the `OCR_PIPELINE` used for image-only and image/OCR combinations.

### PDF extraction

PyMuPDF is used first:

- reads up to three pages of digital text;
- if less than 15 extracted characters are found, treats the PDF as scanned;
- renders up to two pages at 150 DPI;
- runs RapidOCR on those rendered pages;
- requires at least 10 readable characters before accepting OCR text.

### Office and text formats

- `openpyxl` reads XLSX cell values up to a configured character cap;
- `python-pptx` reads slide text;
- DOCX text is extracted by reading `word/document.xml` directly from the DOCX ZIP package;
- CSV uses the Python CSV reader;
- plain text/JSON/Markdown extracts a bounded prefix;
- code syntax is deliberately not extracted.

### Legacy LayoutLMv3 artifacts

The `layoutmv3/` directory contains fine-tuning and dynamic INT8 optimization code for `microsoft/layoutlmv3-base`.

These files are **not imported** by the Docker backend, and the deployed `classifier.py`/`router.py` path does not load the `.pt` or model directory. The default production behavior is OCR text + the semantic embedding/classifier pipeline.

---

## Database design

The canonical schema is `schema.sql`; Docker initializes an idempotent subset in `db/init.sql`.

### Core tables

| Table | Purpose |
|---|---|
| `categories` | Six classification labels and descriptions |
| `notices` | Source message, media, extracted text, routing, status, and timestamps |
| `notice_categories` | Notice/category junction with primary, confidence, and assignment source |
| `user_notice_states` | Per-user read and bookmark state |
| `whatsapp_groups` | Registered WhatsApp groups and join codes |
| `users` | Admin and student accounts |

### Important notice fields

- `whatsapp_message_id` is unique, making repeated HTTP uploads safe;
- `message_type` identifies text, image, document, video, audio, poll, mixed, or other;
- `model_probabilities` stores the percentage distribution as JSON;
- `model_used` records semantic, OCR, hybrid, bypassed, or legacy pipeline values;
- `routing_action` records auto publish, dual publish, or admin queue routing;
- `status` is `PUBLISHED`, `PENDING_REVIEW`, `REJECTED`, or `ARCHIVED`.

MySQL also has indexes for dashboard feed, routing queue, WhatsApp timestamps, source groups, and message type. The canonical schema includes a full-text index for notice search.

The generated `admin_group_lock` column, combined with a unique constraint, ensures that only one `ADMIN` can exist per WhatsApp group.

`schema.sql` is the canonical six-table schema. `db/init.sql` initializes the Docker database and seeds the core category/group tables. `sla_alter.sql` is a separate migration that adds urgency and SLA lifecycle columns; it is not executed by MySQL's Docker entrypoint, and `backend/app/main.py` does not currently start `sla_sweeper.py`. The urgency keyword therefore affects classification/routing, but the dedicated timeout auto-publish workflow is not active in the default Docker backend.

---

## WhatsApp bot

The bot service is implemented in `whatsapp-bot/src/`:

- `index.js`: WhatsApp client lifecycle, QR login, message handlers, and media acquisition;
- `prefilter.js`: cheap message/firewall rules;
- `uploader.js`: deduplication, HTTP headers, multipart upload, JSON upload, and retries;
- `mediaDecryptor.js`: direct WhatsApp encrypted-media decryption.

Other behavior:

- a maximum of 2,000 WhatsApp message IDs are retained in the local deduplication cache;
- the bot sends a heartbeat every 30 seconds;
- requests use a 30-second timeout and one transient-error retry;
- the WhatsApp LocalAuth session is persisted in a Docker volume;
- Chromium is configured to use the system executable in Docker.

If `BOT_TOKEN` is set, the bot sends `X-Bot-Token` for categorization and heartbeat requests.

---

## REST API

The Docker backend is centered on `/api/*` routes.

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/api/health` | Database/model/bot health |
| `POST` | `/api/bot/heartbeat` | Bot liveness heartbeat |
| `POST` | `/api/categorize` | JSON or multipart notice ingestion |
| `GET` | `/api/categories/summary` | Category counts and previews |
| `GET` | `/api/notices` | Filtered/paginated notices |
| `GET` | `/api/notices/search` | Full-text search |
| `GET` | `/api/notices/{id}` | Notice detail |
| `POST` | `/api/notices/{id}/read` | Mark a notice read/unread |
| `POST` | `/api/notices/mark-all-read` | Mark all or category notices read |
| `POST` | `/api/notices/{id}/bookmark` | Toggle bookmark |
| `GET` | `/api/admin/queue` | Pending review queue |
| `PATCH` | `/api/admin/notices/{id}/review` | Approve, reject, or archive |
| `DELETE` | `/api/admin/notices/{id}` | Permanently delete |
| `GET` | `/api/admin/notices` | Admin list and archive |
| `GET` | `/api/admin/analytics` | Pipeline and category analytics |

There are compatibility aliases for `/classify_payload` and `/classify_multipart`, but new integrations should use `/api/categorize`.

The Docker backend in `backend/app/main.py` does not currently expose `/auth/*` registration/login routes or `/api/admin/verify` and `/api/admin/recategorize` routes that exist in the older root `main.py`. `X-Admin-Key` protects available admin routes, but full JWT/user-account authentication is not part of the active Docker backend entrypoint.

Media is exposed as `/uploads/<stored-file-name>`. Nginx forwards `/api/` and `/uploads/` to FastAPI.

---

## React dashboard

The frontend is a React 19 + TypeScript + Vite + Tailwind application.

It provides:

- dashboard category cards and KPI pills;
- urgent-notice highlighting;
- bot status and backend health;
- searchable, filterable, paginated notice feeds;
- detail drawer with caption, quoted text, OCR text, confidence, and media;
- read and bookmark controls;
- admin review queue;
- category override and approve/reject/archive actions;
- rejected/archived view;
- analytics by category and pipeline;
- optimistic read/bookmark mutations.

API polling pauses in a hidden browser tab. Typical refresh periods are 15 seconds for dashboard lists and 30 seconds for health.

The frontend build uses Nginx with an SPA fallback and hashed static asset caching.

---

## Docker deployment

### Prerequisites

- Docker Engine;
- Docker Compose v2;
- 8 GB RAM is a practical target for the default CPU stack.

### Configure

```bash
cp .env.example .env
```

Set at minimum:

```dotenv
DB_PASSWORD=change-me-to-a-strong-password
DB_NAME=whatsapp_notices
APP_PORT=80
```

Before the first Compose startup, confirm `docker-compose.yml` uses `uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --workers 1 --no-access-log` or remove the `command:` override. Leaving `uvicorn main:app` in the Compose file will fail because the backend image does not include root `main.py`.

Recommended production values:

```dotenv
BOT_TOKEN=<random-secret>
ADMIN_KEY=<random-secret>
ALLOWED_GROUP_IDS=<group-jid>,<another-group-jid>
ALLOWED_ORIGINS=http://localhost,http://your-domain
```

### Build and start

```bash
docker compose up -d --build
docker compose logs -f whatsapp-bot
```

Scan the displayed QR code with the WhatsApp account that will monitor the notices. The session is retained in the `wwebjs_auth` Docker volume.

Useful commands:

```bash
docker compose ps
docker compose logs -f backend
docker compose logs -f whatsapp-bot
docker compose restart backend
docker compose down
```

### Volumes

| Volume | Purpose |
|---|---|
| `mysql_data` | Database files |
| `uploads_data` | Backend uploaded media |
| `model_cache` | FastEmbed model cache |
| `wwebjs_auth` | Persisted WhatsApp login |

### Docker resource controls

The Compose file sets CPU and memory limits for all services and lowers OCR/ONNX thread counts to avoid CPU saturation on a small VPS.

Configured limits are approximately:

| Service | Memory limit | CPU limit |
|---|---:|---:|
| `mysql` | 1 GB | none |
| `backend` | 1536 MB | 1 CPU |
| `whatsapp-bot` | 1500 MB | none |
| `frontend` | 256 MB | none |

---

## Configuration

### Required and recommended environment variables

| Variable | Default/requirement | Purpose |
|---|---|---|
| `DB_PASSWORD` | required | MySQL root password |
| `DB_NAME` | `whatsapp_notices` | Database name |
| `BOT_TOKEN` | empty in development | Protects bot API calls |
| `ADMIN_KEY` | empty in development | Protects selected admin routes |
| `ALLOWED_ORIGINS` | localhost values | FastAPI CORS origins |
| `ALLOWED_GROUP_IDS` | empty = all groups | WhatsApp group JID allowlist |
| `MAX_MEDIA_MB` | `20` | General attachment limit |
| `MAX_VIDEO_MB` | `10` | Video limit |
| `MAX_AUDIO_MB` | `10` | Audio limit |
| `LOG_GROUP_IDS` | `false` | Print joined group JIDs |
| `APP_PORT` | `80` | Host frontend port |
| `FASTEMBED_LOCAL_ONLY` | `false` | Require a cached embedding model |
| `OCR_THREADS` | `1` | RapidOCR ONNX intra-op threads |

`FASTEMBED_CACHE_PATH` is set inside Docker to the persistent model cache volume.

### Security notes

- Do not commit `.env`;
- use strong, unique `DB_PASSWORD`, `BOT_TOKEN`, and `ADMIN_KEY` values;
- put the public dashboard behind HTTPS;
- keep MySQL and FastAPI bound to loopback or private Docker networking;
- restrict `ALLOWED_GROUP_IDS` for a deployment that should accept only selected groups.

---

## Local development

### Backend

Create a Python environment and install `backend/requirements.txt`:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r backend/requirements.txt
```

Start MySQL first and configure `.env`, then use the production backend module:

```bash
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

Apply `schema.sql` or `db/init.sql` to a new MySQL database.

### WhatsApp bot

```bash
cd whatsapp-bot
npm ci
set FASTAPI_URL=http://127.0.0.1:8000
npm start
```

### Frontend

```bash
cd frontend
corepack enable
corepack prepare pnpm@10.34.3 --activate
pnpm install
pnpm dev
```

The Vite development server uses the API configuration in `frontend/src/api/client.ts`. Configure `VITE_API_URL` if it should point somewhere other than the same origin.

---

## Project structure

```text
messge_categorization/
|-- backend/
|   |-- app/
|   |   |-- main.py              # Docker FastAPI entrypoint
|   |   |-- config.py            # Pydantic environment settings
|   |   |-- database.py          # PyMySQL bounded connection pool
|   |   |-- crud.py              # SQL and dashboard operations
|   |   +-- schemas.py           # API request/response models
|   |-- Dockerfile
|   +-- requirements.txt
|-- frontend/
|   |-- src/
|   |   |-- App.tsx              # Dashboard UI
|   |   |-- api/client.ts        # Typed REST client
|   |   +-- hooks/useApi.ts      # Polling and mutations
|   |-- nginx.conf               # API/SPA/static proxy
|   +-- Dockerfile
|-- whatsapp-bot/
|   |-- src/
|   |   |-- index.js             # WhatsApp client
|   |   |-- prefilter.js         # Stage 1 noise/group filter
|   |   +-- uploader.js          # Firewall, dedup, and HTTP transport
|   |-- mediaDecryptor.js
|   +-- Dockerfile
|-- db/
|   +-- init.sql                 # Docker MySQL bootstrap
|-- text_message_model/
|   |-- semantic_notice_clf.pkl  # Production classifier artifact
|   |-- dataset_clean.csv
|   +-- train_semantic_model.py
|-- layoutmv3/                    # Legacy model training/optimization
|-- classifier.py                 # Embedding + LogisticRegression runtime
|-- extractor.py                 # RapidOCR/PDF/Office extraction
|-- router.py                    # Multi-format Smart Router matrix
|-- docker-compose.yml
|-- schema.sql                    # Canonical six-table schema
|-- sla_alter.sql                 # Optional standalone SLA migration
|-- sla_sweeper.py                # Optional legacy/standalone SLA scheduler
|-- test_classifier_quality.py
|-- test_router_full.py
|-- .env.example
|-- DEPLOY.md
+-- README.md
```

---

## Training and testing

### Retrain the production semantic model

```bash
python text_message_model/train_semantic_model.py
```

The script:

- loads `text_message_model/dataset_clean.csv`;
- downloads/caches `BAAI/bge-small-en-v1.5` if needed;
- trains the balanced Logistic Regression model;
- prints classification report and confusion matrix;
- writes `semantic_notice_clf.pkl`.

The legacy TF-IDF/SVM trainer is:

```bash
python text_message_model/train_svm_classifier.py
```

It writes `whatsapp_svm_model.pkl`, but the Docker backend does not load it.

### Quality and router tests

```bash
python test_classifier_quality.py
python test_router_full.py
```

The quality test verifies realistic text, OCR, PDF, and routing cases without database writes. The full router test includes media types and live-MySQL-dependent cleanup paths, so it should only run against a disposable test database.

There is no separate unit-test framework configured in the frontend or npm bot package.

---

## Legacy and compatibility code

This repository contains both the deployed production implementation and older implementation surfaces.

Important distinctions:

- `backend/app/main.py` is the Docker backend entrypoint in `backend/Dockerfile`.
- root `main.py`, `models.py`, and `schemas.py` represent an earlier SQLAlchemy/FastAPI implementation.
- `text_message_model/whatsapp_svm_model.pkl` is a legacy TF-IDF/SVM artifact.
- `layoutmv3/` is a legacy multimodal model experiment.
- `sla_sweeper.py`, `sla_alter.sql`, and the SLA environment variables are an optional separate lifecycle implementation; they are not started by `backend/app/main.py`.
- root `index.js` and root `src/` are older bot copies. Docker builds the bot from `whatsapp-bot/`.
- `/classify_payload` and `/classify_multipart` remain compatibility aliases.

Before a clean Docker deployment, verify the actual backend startup command in `docker-compose.yml` and `backend/Dockerfile`. The Dockerfile starts `backend.app.main:app`, while the Compose file currently overrides it with `uvicorn main:app`; root `main.py` is not copied into the backend image. If Docker startup reports `No module named main`, change the Compose command to use `backend.app.main:app`.

The Docker Compose file passes `SLA_AUTO_PUBLISH_ENABLED` and related environment variables, but the active `backend/app/main.py` entrypoint does not start the SLA scheduler. Treat `sla_sweeper.py` and `sla_alter.sql` as separate code that requires explicit integration and a schema migration.

---

## Troubleshooting

| Symptom | Likely cause | Resolution |
|---|---|---|
| Backend exits or stays degraded | MySQL not ready or credentials differ | Wait for MySQL health; verify `DB_PASSWORD` and `DB_NAME` |
| `Classifier not found` | Missing production `.pkl` artifact | Ensure `text_message_model/semantic_notice_clf.pkl` exists |
| QR code appears again | WhatsApp session volume missing | Preserve `wwebjs_auth`; re-scan only once |
| Bot cannot reach backend | Wrong `FASTAPI_URL` or backend startup failed | Use `http://backend:8000` in Docker |
| Frontend shows API 502 | Backend not healthy or route mismatch | Check backend logs and `/api/health` |
| OCR is slow | First-load cost and CPU thread settings | The first image/PDF request initializes ONNX; reduce OCR thread settings as needed |
| Blank image or PDF goes to admin | OCR did not produce enough readable text | Expected guard behavior; add caption or manually review |
| QR volume not shared | Compose volume deleted | Recreate by scanning again |
| Docker model download waits | FastEmbed cache or network unavailable | Allow first cache download or use `FASTEMBED_LOCAL_ONLY=true` after seeding |
