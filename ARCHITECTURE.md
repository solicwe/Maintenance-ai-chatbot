# Architecture

A maintenance assistant for factory technicians covering robot controllers, PLCs, inverters, and
general equipment. Responses are written in Thai with technical terminology retained in English,
matching the vocabulary used on the shop floor.

The substance of the system is context assembly rather than the chat interface. Each question
triggers a parallel lookup across several sources, and the response is composed from the combined
results.

## Model layer

All model calls target a single OpenAI-compatible endpoint. The same code therefore runs against a
hosted provider (OpenAI, OpenRouter, Groq) or a self-hosted server (vLLM, Ollama, LM Studio). Three
models are invoked on demand:

| Role | Config key | Notes |
|------|-----------|-------|
| chat | `ai.local.chat_model` | Composes the response |
| embedding | `ai.local.embed_model` | Builds and queries the `db_local` vector store |
| vision | `ai.local.vision_model` | Optional. Leaving it blank disables image input |

The endpoint and API key are read from the environment only (`MTNBOT_LOCAL_BASE_URL` and
`MTNBOT_LOCAL_API_KEY`). They are never read from `config.json` or the user interface, so they
cannot be exposed through the settings page. Each model may override the shared endpoint with its
own `*_base_url` when the models are distributed across hosts. This resolution logic is contained
in `engines/llm_client.py`; the `openai` and `langchain_openai` SDKs serve only as HTTP transport.
Web search is optional and routed through a self-hosted SearxNG instance, which involves no model
call.

## Request flow

```
User question
   │
   ▼
agents/maintenance_agent.run_agent   ← assembles CONTEXT from all sources (parallel)
   ├─ error_engine        error-code DB lookup (data/error_db.json)
   ├─ graph_engine        knowledge-graph lookup
   ├─ rag_engine          ChromaDB vector search over manual PDFs (filter type/brand/model)
   ├─ troubleshooting     guided multi-step flow (per session)
   ├─ breakdown_db        local repair history  (ONLY when sources.provider != "mssql")
   └─ cross_ref           "=== Machine Info / Parts Inventory / Repair History / Diagrams ==="
                          from the data-source adapter (see Data Sources)
   │
   ▼
run_web.py  → builds prompt (system prompt by answer-style + feedback guidance + context)
            → LLM chat (streaming)  → response
```

Each context block carries an explicit label (`=== Manual Reference ===`,
`=== Spare Parts & Stock ===`, and so on). The system prompt defines what each label means and the
conditions under which the model may draw on it. This labelling is what prevents unrelated material
from entering a response, such as a spare-parts table appearing in an answer that only asked about
a cause.

## Run

```bash
pip install -r requirements.txt
python run_web.py          # web app, port 8777 (or $MTNBOT_PORT)  → http://localhost:8777
python sync_sources.py     # one-off read-only SQL→file sync (optional, see Data Sources)
```
`python run_web.py` boots with **zero env setup** (accounts stay disabled until passwords are set).
For a real deployment set the env vars below or a `.env` file. Behind a reverse proxy set
`ROOT_PATH=/AI_CHATBOT`. **Production deploy: see `DEPLOY.md`.**

## Web pages (templates/)

- `/login` (public) · `/` home (`home.html`) · `/chat` (`index.html`)
- `/machines` machine hub (QR → pick controller → scoped chat) · `/settings` AI settings + prompt
  editor · `/feedback` feedback admin · `/sources` data-source dashboard
- `/documents` (admin) — unified hub: PDF docs (kind/tag/tree) **+ Data tab** (Error DB / Error Table
  Excel / Part-YA)
- Navigation is a shared hamburger **sidebar drawer** (`templates/_nav.html`, global Alpine
  `$store.nav`, role-aware). `routers/data_admin.py` serves ONLY `/api/master-data/*`; the
  `mc_engine` / `breakdown_db` modules remain for the local-provider chat path.

### Page UI notes

- **`/documents`** (2 top tabs — `documents.js` + `knowledge.js`):
  - **เอกสาร (PDF)**: table + **tree** views. Tree is `Brand→Model→Kind(Manual/Knowledge)→Category→files`
    with expand/collapse-all + a Manual↔Knowledge filter. Upload picks Kind → per-kind Category; each
    file carries ONE **Tag** (`Flow Chart/Matrix/Wiring Diagram/Mechanism/Exploded View`, set in the
    row). File/folder **rename** reflects to disk (`POST /api/documents/rename`, path-confined;
    affected docs go back to 'pending' → Process/Rebuild to re-embed). Kinds/categories/tags at
    `GET /api/documents/meta`.
  - **ข้อมูล (Data)**: Error DB / Error Table Excel / Part-YA, `knowledgeApp()` in
    `static/js/knowledge.js`, stats from `/api/knowledge/stats`.
- **`/chat`**: full-width (no sidebar); a small "N เอกสาร" chip in the top bar = `retrievedCount`
  (docs in scope). The **"ขอคู่มือ" folder browse** lists controllers AND categories **live from the
  catalog** (`chat.js` `folderCats` getter), so any newly-uploaded folder appears. The backend resolves
  the category by alias keyword OR a **literal folder-name fallback**
  (`run_web._manual_folder_payload`), so custom category folders filter correctly.

## Authentication (utils/auth.py + auth_guard middleware in run_web.py)

- Two roles, password-based. **No built-in defaults** — passwords come ONLY from env
  (`MTNBOT_ADMIN_PASSWORD` / `MTNBOT_USER_PASSWORD`); an account whose password is unset is
  **DISABLED** (fail-closed, no login possible). `user` → Home + Chat (+ a few read GETs in
  `is_user_allowed`); `admin` → everything.
- Optional named per-user accounts in `data/users.json` (PBKDF2, via `utils/user_store`) layer on top
  of the two env accounts, so each technician can have their own credential + audit trail
  (`verify_login` falls through to them).
- Session = signed cookie (`SessionMiddleware`, 12h). `https_only` is OFF by default (so login works
  over plain http on a LAN) — set `MTNBOT_HTTPS_ONLY=1` only when actually served over HTTPS.

## Prompts (prompts.py + data/custom_prompts.json)

- TWO full prompts, chosen by the chat answer-style button: **`PROMPT_DETAILED`** (ละเอียด/Auto) and
  **`PROMPT_CONCISE`** (ตรงตัว). `run_web.get_system_prompt(style)` picks one.
- `data/custom_prompts.json` `{detailed, concise}` overrides the defaults (editable via /settings).

## Data sources (the cross-reference system)

Domain adapter package `engines/data_sources/`, selected by `config.sources.provider`:
- **`mssql`**: `MirrorAdapter` reads `data/mirror/*.json` — the chat **never** queries SQL live.
- **`local`** (default in the shipped config): `LocalAdapter` — local `mc_engine` machine list +
  breakdown_db + diagrams from `data/diagrams/`.
- **`off`**: no cross-reference.
- `engines/cross_ref.py` composes the context sections; reads both real (`MC_*`/`PART_*`/Daily-Report)
  and legacy lowercase column shapes via an alias helper.

**Read-only SQL mirror** (`engines/source_sync.py`, run via `sync_sources.py` / `run_sync.bat` or
`POST /api/sources/sync`) — optional, only if you have a plant database:
- Pulls tables → `data/mirror/{machines,parts,bom,parts_mc,pm_std,repairs}.json`. Table names are
  placeholders (`[YOUR_DB].[dbo].[…]`) — point them at your own schema.
- **SELECT-only** (guarded) + `ApplicationIntent=ReadOnly` + autocommit + TOP caps — cannot modify the
  DB. Use a **read-only login** (`db_datareader`); password in env `MTNBOT_MSSQL_PASSWORD`.
- Config: `sources.provider="mssql"` + `sources.mssql{driver,server,username,encrypt}`.
- `/sources` dashboard is **server-paginated** (`/api/sources?source=&offset=&limit=&q=`) over the full
  uncapped mirror (`MirrorAdapter.all_rows`). Chat reads the full mirror (never capped).

## Deployment

See **`DEPLOY.md`** — Windows Server + IIS reverse proxy (`/AI_CHATBOT` → `localhost:8777`), `.env`
config (`.env.example`), `run_web.bat` / `run_sync.bat`, daily-sync Task Scheduler, and a go-live
security checklist. The app loads `.env` on startup (python-dotenv), auto-generates a per-install
`data/.secret_key` if `MTNBOT_SECRET_KEY` is unset, and prints a **PRODUCTION CHECKLIST** warning for
anything still on an insecure default.

## Feedback learning loop (engines/feedback_engine.py)

Thumbs up/down + comment on each answer → `data/feedback.json` + a ChromaDB `user_feedback`
collection. Future similar questions retrieve past feedback (`build_feedback_guidance`) and feed it
into the prompt. Admin manage page at `/feedback`.

## Key files

| File | Purpose |
|------|---------|
| `run_web.py` | FastAPI app entrypoint: auth middleware, chat (streaming), health, manual/asset serving, Jinja **page** routes; mounts the JSON-API routers via `routers.register(app)` |
| `routers/` | Extracted `/api/*` JSON routers: `knowledge`, `documents`, `settings`, `feedback`, `sources`, `data_admin` (master-data only), `users` (`/api/admin/users/*`), `machines` (machine-hub CRUD). `__init__.register(app)` mounts them |
| `engines/machine_store.py` · `routers/machines.py` | Machine hub: CRUD over `data/machines.json` (machine→controller mapping) behind `/api/machines*`. `GET` is user-allowed; writes are admin |
| `engines/prompt_store.py` · `utils/uploads.py` · `utils/sessions.py` | Shared helpers used by both run_web and routers (prompt load/save · upload guards · per-browser session id) |
| `prompts.py` | `PROMPT_DETAILED` / `PROMPT_CONCISE` |
| `agents/maintenance_agent.py` | Context assembler / query router (+ cross_ref) |
| `engines/data_sources/` | Adapter layer **package**: `LocalAdapter`, `MirrorAdapter`, `get_source()` (`_base`/`local`/`mirror`/`factory`) |
| `engines/source_sync.py` | Read-only SQL → `data/mirror/*.json` |
| `engines/cross_ref.py` | Builds Machine Info / Parts / Repair History / Diagrams context |
| `engines/rag_engine.py` · `document_processor/` | ChromaDB search · PDF ingest/catalog (a package re-exporting one API) |
| `engines/error_table/` | Excel→error_db import + Part↔YA map (a package re-exporting one API). YA/error sheets are read by header NAME (alias-tolerant) |
| `engines/error_engine.py` · `graph_engine.py` · `knowledge_manager.py` | error DB / graph / CRUD |
| `engines/feedback_engine.py` | Feedback store + retrieval |
| `engines/llm_client.py` | OpenAI-compatible client + embeddings factory (chat/embed/vision, per-model endpoints) |
| `engines/mc_engine.py` · `breakdown_db.py` | Local MC list / breakdown (local provider) |
| `utils/auth.py` · `conversation_memory.py` · `logger.py` | auth · per-session chat memory · logging |

## Data files (data/, gitignored except the seeds)

`error_db.json`, `knowledge_graph.json`, `troubleshooting_rules.json`, `breakdown_history.db`,
`mc_list.json`, `master_data.json`, `machines.json` (machine→controller mappings),
`custom_prompts.json` ({detailed,concise}), `feedback.json`,
`diagrams/*` (`diagrams.json` + SVGs for the `[Diagram:]` feature), `mirror/*` (SQL sync output),
`.secret_key` (auto-generated cookie-signing key). `db_local/` ChromaDB · `Documents/` source PDFs +
`catalog.json` (layout `Documents/<doc_type>/<brand>/<model>/<kind>/<category>/`; old `manual/`
content is parked to `manual_legacy/` on first boot by `utils/doc_migration.py`).

## Environment

Set via real env vars OR a gitignored `.env` file (auto-loaded by python-dotenv; see `.env.example`).
- `MTNBOT_LOCAL_BASE_URL` / `MTNBOT_LOCAL_API_KEY` — the AI endpoint + key (REQUIRED; env-only,
  never in config.json or the UI). Model names live in `config.json` (`ai.local.*`).
- `MTNBOT_ADMIN_PASSWORD` / `MTNBOT_USER_PASSWORD` — login passwords (env-only; unset = disabled)
- `MTNBOT_SECRET_KEY` — cookie signing key. If unset, the app auto-generates & persists a per-install
  random key in `data/.secret_key` (env always wins).
- `MTNBOT_ENV=production` — master switch: flips security defaults to fail-closed (refuse to start on
  built-in passwords, Secure cookie, warns if CSRF origins unset). Individual `MTNBOT_*` overrides
  still win. Logic in `utils/runtime_env.py` (unit-tested).
- `MTNBOT_HTTPS_ONLY=1` — Secure cookie (auto-on under `MTNBOT_ENV=production`)
- `MTNBOT_MSSQL_PASSWORD` — read-only SQL login password (for the mirror sync)
- `MTNBOT_PORT` (or `PORT`) — web app port (default 8777)
- `ROOT_PATH=/AI_CHATBOT` — when behind a reverse proxy
- Python 3.12+. `config.json` and `.env` are gitignored.

## Conventions

- Language: Thai + English technical terms (never CJK; filtered in `_filter_chinese`).
- All prompts live in `prompts.py` / `custom_prompts.json` — never duplicate elsewhere.
- Tailwind CSS is prebuilt: after editing templates run
  `npx tailwindcss -i ./static/css/tailwind.src.css -o ./static/css/tailwind.css --minify`.
- `data/custom_prompts.json`, `data/feedback.json`, `config.json` hold real user data — back up before
  destructive writes.
