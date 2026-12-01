# Deployment Guide (Railway Backend + MySQL, Vercel Frontend)

No application source files were modified for this setup. All deployment configuration lives in:
- `Dockerfile`, `.dockerignore`, `railway.toml`, and `requirements.txt` (Railway backend)
- `frontend/vercel.json` (Vercel frontend)

---

## 1. Deploy Backend + Database on Railway

1. **Create a Railway project** and add a **MySQL** database service.
2. **Add your backend service** from this repository (or deploy directly via Railway CLI with `railway up` so Git LFS `.pkl` model files under `app/ml/models/` are uploaded cleanly).
   - Railway will detect `railway.toml` and build using `Dockerfile`.
   - `Dockerfile` automatically converts `mysql://...` (or `MYSQL_URL`) to `mysql+pymysql://...` and binds Uvicorn to Railway's `$PORT`.
3. **Set Environment Variables** on the Railway backend service:
   - **Required:**
     - `DATABASE_URL` = `${{MySQL.MYSQL_URL}}` (or your `mysql+pymysql://user:password@host:port/dbname` connection string)
     - `JWT_SECRET_KEY` = a strong random secret string
   - **Recommended / Optional (depending on features used):**
     - `ENVIRONMENT=production`
     - `DEBUG=False`
     - `OPENWEATHER_API_KEY`, `WINDY_API_KEY`, `WINDY_POINT_KEY`, `WINDY_WEBCAM_KEY`, `WINDY_MAP_KEY`, `GNEWS_API_KEY`, `NEWSDATA_API_KEY`, `IMD_API_KEY`
     - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL` (for Email OTPs)
     - `REDIS_HOST`, `REDIS_PORT` (optional — the backend automatically falls back to in-memory/disk cache if Redis is not attached)
4. **Generate a Public Domain** for the backend service in Railway (Settings -> Networking -> Generate Domain), e.g.:
   `https://your-backend.up.railway.app`
5. Verify `/health` returns `{"status": "healthy", ...}` (note: first startup takes ~10-15 seconds while ML models load).

---

## 2. Deploy Frontend on Vercel

1. Before deploying (or before redeploying), update `frontend/vercel.json` by replacing `https://YOUR-RAILWAY-BACKEND.up.railway.app` with your actual Railway backend public URL.
2. In Vercel, import the repository and set **Root Directory** to `frontend`.
3. Leave **Framework Preset** as `Other` and **Build Command** empty (static HTML/CSS/JS).
4. Deploy.
   - `/` automatically serves `/home.html`.
   - `/api/*`, `/uploads/*`, `/health`, `/docs`, and `/openapi.json` are transparently proxied by Vercel to your Railway backend, so no changes to `frontend/api.js` or HTML files are needed.
