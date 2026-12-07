# Project Architecture — WhatsApp Message Categorization

## Targeted WhatsApp Group
- **Group ID:** `120363412868566160@g.us`
- This is the only group the bot listens to (set in `ALLOWED_GROUP_IDS` in `.env`)

## End-to-End Data Flow

```
WhatsApp Group (120363412868566160@g.us)
        │
        │  whatsapp-web.js (Puppeteer)
        ▼
  index.js  ──  Stage 1 Gatekeeper
        │   - prefilter.js: drops noise, enforces group allowlist, fromMe guard
        │   - inspectMediaHeaders: size/extension firewall
        │   - downloadMedia: 3-method fallback (decrypt → puppeteer → built-in)
        │   - saves media files to /uploads/
        │
        │  HTTP POST multipart → /api/categorize
        ▼
  main.py  ──  FastAPI Backend
        │
        ▼
  router.py  ──  Message Router
        │   - decides which ML model to use based on message_type
        │   - TEXT → text_message_model
        │   - IMAGE/MIXED → vision/layout model (layoutmv3)
        │   - routes to classifier.py + extractor.py
        │
        ▼
  classifier.py + extractor.py
        │   - classifies into categories (exam, holiday, assignment, etc.)
        │   - extracts structured fields (dates, venues, etc.)
        │
        ▼
  MySQL Database  ──  whatsapp_notices (MySQL Workbench)
        │   - host: localhost:3306
        │   - schema defined in schema.sql
        │   - models in models.py, schemas in schemas.py
        │
        │  HTTP GET /api/* (every 15s poll)
        ▼
  frontend/  ──  React + Vite + Tailwind CSS v4
        │   - src/App.tsx: main UI
        │   - src/api/client.ts: API calls
        │   - src/hooks/: useHealth, useNotices, useCategoriesSummary, etc.
        │   - runs on http://localhost:5173 (pnpm dev)
        ▼
  User sees categorized notices on the dashboard
```

## Key Files
| File | Role |
|---|---|
| `index.js` | WhatsApp bot entry point |
| `src/prefilter.js` | Message noise filter + group allowlist |
| `src/uploader.js` | HTTP uploader to FastAPI, size firewall, dedup |
| `mediaDecryptor.js` | WhatsApp CDN media decrypt (HKDF + AES-256-CBC) |
| `main.py` | FastAPI app, all `/api/*` endpoints |
| `router.py` | Decides which model classifies each message |
| `classifier.py` | ML classification logic |
| `extractor.py` | Structured field extraction |
| `models.py` | SQLAlchemy ORM models |
| `schemas.py` | Pydantic request/response schemas |
| `schema.sql` | MySQL table definitions |
| `frontend/src/App.tsx` | Main React dashboard UI |
| `frontend/src/api/client.ts` | Frontend API client |

## Database
- **Engine:** MySQL
- **Database name:** `whatsapp_notices`
- **Host:** localhost:3306
- **User:** root

## Media Storage
- Downloaded media saved to: `c:\Projects\messge_categorization\uploads\`
- Supported: images (jpg/png/webp), documents (pdf), mixed (image + caption)
- Blocked: video without caption, audio/voice notes, executables

## Running the Stack
1. **Database:** MySQL running on localhost:3306
2. **Backend:** `python main.py` (FastAPI on port 8000)
3. **Bot:** `node index.js` (WhatsApp bot)
4. **Frontend:** `pnpm dev` inside `frontend/` (Vite on port 5173)
