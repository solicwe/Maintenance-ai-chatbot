# Deployment Guide

Reference target: Windows Server with an IIS reverse proxy forwarding
`https://<host>/AI_CHATBOT` to `localhost:8777`. The application runs as a single Python process
(FastAPI/uvicorn); IIS terminates HTTPS and forwards requests to it. Any other reverse proxy works
the same way — only `ROOT_PATH` and the rewrite rule change.

---

## 1. First-time setup

**System software to install by hand first** (NOT in `requirements.txt` — pip installs
Python *libraries*, not Python itself or a Windows driver):
- **Python 3.12+** — from python.org, tick "Add Python to PATH".
- **ODBC Driver for SQL Server (17 or 18)** — Microsoft download. The installed version MUST match
  `config.json` → `sources.mssql.driver` (currently `ODBC Driver 17 for SQL Server`). Only for the SQL mirror sync.

Everything else (fastapi, uvicorn, pyodbc, openai, …) is in `requirements.txt` and is
installed automatically by `setup.bat`.

```bat
setup.bat                  REM creates venv + installs requirements.txt
copy .env.example .env      REM then edit .env  (see section 2)
```

Run it:
```bat
run_web.bat                 REM starts uvicorn on MTNBOT_PORT (default 8777)
```
Open `http://localhost:8777/` to smoke-test before putting IIS in front.

### Run as an always-on Windows service (NSSM)

`run_web.bat` runs in a console window (closes if you log out). For production, install
it as a service with [NSSM](https://nssm.cc) so it auto-starts on boot and restarts on
crash:
```bat
nssm install HozenjungAI "%CD%\.venv\Scripts\python.exe" "run_web.py"
nssm set HozenjungAI AppDirectory "%CD%"
nssm start HozenjungAI
```
After editing `.env` or `config.json`, restart the service (`nssm restart HozenjungAI`)
— see section 3 (config is read once at startup).

---

## 2. Production `.env` (the go-live checklist)

Every line below is verified by the app at startup. `.env` is auto-loaded; real OS/IIS
env vars override it. **`.env` is gitignored — never commit it.**

- [ ] `MTNBOT_LOCAL_BASE_URL` / `MTNBOT_LOCAL_API_KEY` — set (the local AI server; chat/embed/vision
      all fail without it). The AI server must serve chat + embed + vision models, plus SearxNG for web search.
- [ ] `MTNBOT_ADMIN_PASSWORD` / `MTNBOT_USER_PASSWORD` — set to real secrets
      (there are **no built-in defaults**; an account with no password is disabled)
- [ ] `MTNBOT_ENV=production` — the master switch. Flips security to fail-closed:
      refuses to start on weak config, makes the session cookie Secure, warns if
      CSRF origins are unset
- [ ] `ROOT_PATH=/AI_CHATBOT` — must match the IIS rewrite path exactly
- [ ] `MTNBOT_HTTPS_ONLY=1` — Secure cookie (only when served over HTTPS via IIS)
- [ ] `MTNBOT_ALLOWED_ORIGINS=https://<host>,https://<host>/AI_CHATBOT` — strict CSRF
- [ ] `MTNBOT_SECRET_KEY` — optional; if unset the app auto-generates & persists
      `data/.secret_key`. Set a fixed value only if you run multiple machines that
      must share sessions. **`data/.secret_key` is included in the backup** (section 4)
- [ ] `MTNBOT_MSSQL_PASSWORD` — only if using the SQL mirror (read-only login)

The startup banner prints a **PRODUCTION CHECKLIST** warning for anything still on an
insecure default — read it on first boot and clear every line.

---

## 3. ⚠️ Config is read ONCE at startup — RESTART after editing

`config.json` and `.env` are loaded into memory when the app starts and are **never
re-read while running**. So after you edit `config.json` (e.g. change the embedding
model, AI mode, data-source provider) **or** `.env`, you **must restart the app** for
the change to take effect.

Symptom if you forget: the Settings page keeps showing the OLD value even though the
file on disk is correct.

> Do NOT click "Save" in the Settings UI to "fix" a stale value first — the page is
> showing the old in-memory value, and saving writes that old value back over your
> edit. **Restart first, then verify in Settings.**

---

## 4. Backups (daily)

`backup_data.ps1` snapshots the small, hand-edited, hard-to-recreate state to
`backups/data_<timestamp>/` and keeps the newest 14 (configurable: `-Keep N`).

**What it backs up (~10 MB):** all of `data/` (error DB, feedback, custom prompts,
Part↔YA map, mc lists, the error Excel, `.secret_key`, …) + `config.json` +
`Documents/catalog.json`.

**What it deliberately skips (regenerable, ~400 MB):**
- `data/mirror/` — re-sync from SQL: `run_sync.bat` (or `python sync_sources.py`)
- `data/breakdown*` — derived from the mirror
- `db_local/` ChromaDB vectors — rebuild from Settings → Embedding/RAG → Rebuild
- `Documents/**/*.pdf` — the source PDFs. **Large but NOT regenerable — back these up
  separately** (a one-off / weekly copy of `Documents/` to network storage).

Run manually:
```bat
backup_data.bat
```
Schedule daily (Task Scheduler): action = `backup_data.bat`, "Start in" = project folder,
run as a user with read access, daily at e.g. 02:00.

**Restore:** stop the app, copy the files from a `backups/data_<timestamp>/` folder back
over `data/` + `config.json` + `Documents/catalog.json`, then start the app. Re-sync the
mirror (`run_sync.bat`) and Rebuild the vector DB if needed.

---

## 5. IIS reverse proxy

Use URL Rewrite + ARR to forward `https://<host>/AI_CHATBOT/*` to `http://localhost:8777/*`.

The app sets `root_path` from `ROOT_PATH` on the **FastAPI app only** (not on uvicorn),
so it works whether or not IIS strips the `/AI_CHATBOT` prefix — but `ROOT_PATH` must
match the rewrite path. (A past bug double-prepended the prefix and caused a `/login`
redirect loop; that's fixed, but keep `ROOT_PATH` and the rewrite in sync.)

**Verify after wiring IIS:**
- [ ] `https://<host>/AI_CHATBOT/login` loads (no redirect loop)
- [ ] login works and lands on the home page (cookie accepted over HTTPS)
- [ ] static assets load (CSS/JS 200, not 404) — they carry `?v=` cache-busting
- [ ] a chat question returns an answer with source images
- [ ] `python verify_embeddings.py` prints **RESULT: live and consistent** — the
      embedding backend is up AND its vector dim matches the store the chat reads
      (catches the silent "switched embed model but never rebuilt" failure; vital
      for **Local mode**, where a wrong/missing server makes RAG return nothing)
- [ ] (as admin) `GET /api/health/detail` → the `metrics` block shows requests
      flowing and a low `error_rate` — your live ops view (volume, errors, p50/95/99)

---

## 6. Daily SQL mirror sync (optional, if `sources.provider=mssql`)

`run_sync.bat` pulls 6 read-only tables into `data/mirror/*.json`. SELECT-only +
`ApplicationIntent=ReadOnly` — it can never modify the source DB. Schedule it daily in
Task Scheduler (before the chat sees the day's new repair history). Password in
`MTNBOT_MSSQL_PASSWORD`.

---

## 7. Direct HTTPS without IIS (optional)

For a box with no reverse proxy, the app can terminate TLS itself: set
`MTNBOT_SSL_CERT` + `MTNBOT_SSL_KEY` (PEM) and `MTNBOT_HTTPS_ONLY=1`. Self-signed cert:
```bat
REM requires openssl on PATH
openssl req -x509 -newkey rsa:2048 -nodes -keyout certs\mtnbot.key -out certs\mtnbot.crt -days 365 -subj "/CN=localhost"
```
Then leave `ROOT_PATH` unset (the app serves at `/`).
