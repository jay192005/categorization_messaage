# =============================================================================
# WhatsApp Bot Dockerfile — node:20-bookworm-slim + system Chromium
# Build context: whatsapp-bot/
# =============================================================================
FROM node:20-bookworm-slim

# ── System packages ───────────────────────────────────────────────────────────
# chromium           : Puppeteer browser (skip bundled download)
# fonts-noto-color-emoji : emoji rendering in QR terminal output
# ca-certificates    : HTTPS trust store
# dumb-init          : proper PID-1 signal handling (graceful shutdown)
RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium \
        fonts-noto-color-emoji \
        ca-certificates \
        dumb-init \
    && rm -rf /var/lib/apt/lists/*

# Tell Puppeteer where system Chromium lives; skip its own download
ENV PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true \
    PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium \
    NODE_ENV=production

WORKDIR /app

# ── Node dependencies ─────────────────────────────────────────────────────────
COPY package.json ./
# npm ci is deterministic and skips devDependencies in production
RUN npm ci --omit=dev

# ── Application source ────────────────────────────────────────────────────────
COPY src/      ./src/
COPY mediaDecryptor.js ./

# ── Runtime directories ───────────────────────────────────────────────────────
# .wwebjs_auth is bind-mounted as a named volume (QR session persists restarts)
RUN mkdir -p uploads .wwebjs_auth .wwebjs_cache

EXPOSE 3001

# dumb-init as PID 1 → proper SIGTERM propagation to Node
ENTRYPOINT ["/usr/bin/dumb-init", "--"]
CMD ["node", "src/index.js"]
