# Deploying NoticeFlow on a CPU-only Linux Server

Tested target: Ubuntu 22.04 LTS, 4 vCPU, 8 GB RAM, Docker 25+, Docker Compose v2.

---

## 1. Prerequisites

```bash
# Install Docker + Compose plugin (Debian/Ubuntu)
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER   # log out and back in
docker compose version          # must show v2.x
```

---

## 2. Clone and configure

```bash
git clone https://github.com/your-org/messge_categorization.git
cd messge_categorization

cp .env.example .env
nano .env   # set DB_PASSWORD (required), BOT_TOKEN, ADMIN_KEY, ALLOWED_GROUP_IDS, APP_PORT
```

**Minimum required change** — set a strong `DB_PASSWORD`:
```
DB_PASSWORD=s0m3-str0ng-p@ssw0rd
```

---

## 3. Build and start all services

```bash
docker compose up -d --build
```

The first build pulls ~1.5 GB of base images and compiles the React app.  
Subsequent rebuilds are fast thanks to Docker layer caching.

Watch startup progress:
```bash
docker compose logs -f backend        # wait for "✅ ML classifier loaded"
docker compose logs -f whatsapp-bot   # QR code appears here on first run
```

---

## 4. Scan the WhatsApp QR code

On **first run only**, the bot prints a QR code to its logs:
```bash
docker compose logs -f whatsapp-bot
```
Scan it with the WhatsApp app on your phone (**Settings → Linked Devices → Link a device**).  
The session is saved to the `wwebjs_auth` Docker volume and survives restarts.

---

## 5. Set allowed WhatsApp groups

After scanning, run with `LOG_GROUP_IDS=true` to list all joined groups:
```bash
# In .env:
LOG_GROUP_IDS=true
docker compose restart whatsapp-bot
docker compose logs whatsapp-bot | grep "@g.us"
```

Copy the JIDs you want, then update `.env`:
```
LOG_GROUP_IDS=false
ALLOWED_GROUP_IDS=120363412868566160@g.us,120363999888777666@g.us
```
```bash
docker compose restart whatsapp-bot
```

---

## 6. Access the dashboard

| URL | Service |
|-----|---------|
| `http://<server-ip>` | NoticeFlow React frontend |
| `http://<server-ip>/api/health` | Backend health check |

To expose HTTPS, place the stack behind Nginx or Caddy as a reverse proxy on the host.

---

## 7. Useful operational commands

```bash
# View all service status
docker compose ps

# Tail all logs
docker compose logs -f

# Restart a single service (e.g. after editing .env)
docker compose restart backend

# Stop everything (keeps volumes)
docker compose down

# Stop and delete all volumes (WARNING: destroys DB + uploads)
docker compose down -v
```

---

## 8. Backups

### MySQL database
```bash
docker compose exec mysql \
  mysqldump -u root -p"${DB_PASSWORD}" whatsapp_notices \
  > backup_$(date +%Y%m%d_%H%M%S).sql
```

### Uploaded media
```bash
# Copy the uploads volume to a local directory
docker run --rm \
  -v messge_categorization_uploads_data:/src:ro \
  -v $(pwd)/backups:/dst \
  busybox tar czf /dst/uploads_$(date +%Y%m%d).tar.gz -C /src .
```

Schedule both with a nightly cron job:
```cron
0 2 * * * cd /path/to/messge_categorization && bash backup.sh >> /var/log/noticeflow-backup.log 2>&1
```

---

## 9. Memory budget (4 vCPU / 8 GB)

| Service | `mem_limit` | Notes |
|---------|------------|-------|
| mysql | 1 GB | InnoDB buffer pool |
| backend | 2.5 GB | FastEmbed ONNX + RapidOCR |
| whatsapp-bot | 1.5 GB | Chromium headless |
| frontend | 256 MB | Static Nginx |
| **Total** | **~5.3 GB** | ~2.7 GB headroom for OS |

---

## 10. Troubleshooting

| Symptom | Fix |
|---------|-----|
| Backend exits with `DB connection failed` | Check `DB_PASSWORD` matches in `.env`; wait for MySQL healthcheck to pass |
| `FileNotFoundError: Classifier not found` | Ensure `text_message_model/semantic_notice_clf.pkl` is committed (not in `.gitignore`) |
| Bot shows `ECONNREFUSED` | Backend is still loading; it retries automatically |
| QR code re-appears after restart | `wwebjs_auth` volume was deleted; re-scan once |
| Frontend returns 502 on `/api/` | Backend not healthy yet; check `docker compose logs backend` |
