# Deployment Guide — WorkFlow Voice

## Production Checklist

1. **Environment Variables**
   Copy `.env.example` to `.env` and set strong values:
   - `APP_ENV=production` (disables prototype password-reset token echo in API responses)
   - `APP_SECRET_KEY=<64-char random secret>`
   - `ALLOWED_ORIGINS=https://your-domain.com`
   - `SESSION_COOKIE_SECURE=true` (requires HTTPS)
   - `SEED_DEMO_DATA=false` (recommended for clean production launch)
   - `VOQALIZE_PUBLISHABLE_KEY=pk_live_...` (optional, origin-restricted)
   - `VOQALIZE_SECRET_KEY=sk_live_...` (optional, server-side only)

2. **Database & Backups**
   - SQLite uses WAL mode (`PRAGMA journal_mode = WAL`) and foreign keys.
   - Persist the `data/` directory on a durable volume.
   - Schedule periodic backups calling `POST /api/businesses/{id}/backups` or running `backend.services.backup.create_database_backup()`.
   - For multi-instance horizontal scaling, migrate `backend/database/connection.py` to PostgreSQL.

3. **Running Behind a Reverse Proxy (Nginx / Caddy)**
   ```bash
   uvicorn backend.main:app --host 0.0.0.0 --port 8000 --workers 2
   ```
   Terminate TLS at Nginx/Caddy and forward `X-Forwarded-Proto` and `Host`.

4. **Content Security Policy (if enabled)**
   If enabling `VOQALIZE_ENABLE_EMBED=true`, ensure your CSP `script-src` allows `https://cdn.voqalize.com`.
