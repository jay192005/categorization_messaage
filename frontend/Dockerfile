# =============================================================================
# Frontend Dockerfile — multi-stage: pnpm build → nginx:1.27-alpine
# Build context: frontend/
# =============================================================================

# ── Stage 1: build ────────────────────────────────────────────────────────────
FROM node:20-alpine AS builder

# pnpm version pinned to match .mise.toml
RUN corepack enable && corepack prepare pnpm@10.34.3 --activate

WORKDIR /app

# Install dependencies (layer-cached until lock file changes)
COPY pnpm-lock.yaml package.json ./
RUN pnpm install --frozen-lockfile

# Copy full source (vite.config.ts, tailwind, src/, public/, index.html, etc.)
COPY . .

# Production build — VITE_API_BASE_URL left empty so Nginx proxy handles /api
RUN pnpm build

# ── Stage 2: serve ────────────────────────────────────────────────────────────
FROM nginx:1.27-alpine

# Remove default Nginx config
RUN rm /etc/nginx/conf.d/default.conf

COPY --from=builder /app/dist  /usr/share/nginx/html
COPY nginx.conf                /etc/nginx/conf.d/default.conf

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
