# Developer Guide

System structure and request flow are documented in
[`ARCHITECTURE.md`](ARCHITECTURE.md) and should be read first. This guide covers day-to-day
development: running the project, extending it, and the constraints that are easy to violate.

---

## Quick start

```bash
pip install -r requirements.txt -r requirements-dev.txt
python run_web.py          # http://localhost:8777
python -m pytest -q        # test suite; this is the CI gate and must stay green
```

The application boots without a `.env` file, a database, or an API key. Set
`MTNBOT_LOCAL_BASE_URL` and `MTNBOT_LOCAL_API_KEY` to enable chat, embedding, and vision.
Deployment is covered in [`DEPLOY.md`](DEPLOY.md).

---

## The layers (where things live)

```
run_web.py        FastAPI app WIRING: middleware (auth/csrf/security/rate-limit),
                  auth + Jinja PAGE routes, health, manual/asset serving, bootstrap.
                  The /api/chat/stream route is thin; the pipeline is in services/.
services/         chat_pipeline.event_stream: the SSE chat generator (folder-browse,
                  vision, agent retrieval, source/image selection, token streaming).
routers/*.py      All the /api/* JSON endpoints, one file per group. Mounted by
                  routers.register(app). run_web stays small.
engines/*.py      Domain logic: rag, error DB, data sources, document processing,
                  feedback, machine_store (hub CRUD), text_cleanup (Thai/CJK),
                  manual_images (page-image/source selection), faq, llm_client.
agents/           maintenance_agent.run_agent: assembles chat CONTEXT from all engines.
prompts.py        The two system prompts (+ data/custom_prompts.json overrides).
templates/*.html  Jinja pages. Each has an Alpine x-data component.
static/js/*.js    The page components (extracted from the templates). Plain JS, no build.
static/css/       Tailwind, PREBUILT (see "Change styling" below).
tests/            pytest. .github/workflows/ci.yml runs it on every push.
data/             Live state (gitignored). Documents/ PDFs + db_local/ vectors (gitignored).
```

The page pattern: `templates/x.html` loads `static/js/x.js` which defines an Alpine
component `xPage()`; `window.MTNBOT_ROOT` carries the IIS root_path to the JS.

---

## How to add things

### Add manuals (PDFs)
Two ways. **UI:** `/documents` → upload (pick type/brand/model → Kind (Manual/Knowledge) →
per-kind Category, + optional per-file Tag) → "Process".
**Bulk:** drop files into `Documents/<doc_type>/<brand>/<model>/<kind>/[<category>]/*.pdf`
(kind = Manual/Knowledge), then `/documents` → "Scan new files" → "Process pending". Processing embeds the PDF into a
per-manual ChromaDB collection (`db_local`) and extracts error codes. Needs the local embedding
model reachable (`ai.local.embed_model` on the AI server).
The catalog records which store a doc was embedded into (`entry["embedded"]={"local":…}`); the
`/documents` status (processed/pending) and the tree are computed against it. The chat's **"ขอคู่มือ"** folder
browse derives its controller AND category lists live from this catalog (`chat.js` `folderCats`),
so a newly-added category folder shows up automatically, with no hard-coded category list to maintain.

### Add / edit error codes
`/documents` → Data tab (ข้อมูล) → Error Database (CRUD), **or** the API in `routers/knowledge.py`
(`/api/knowledge/errors`). The chat reads them via `engines/error_engine.search_error`.
Note: the **Excel** (`data/error_table_list.xlsx`) is the source of truth for the
error+parts table. Editing a row there (/documents → Data tab → Error Table) writes back to the
xlsx AND re-imports into `error_db.json`.

### Add a new /api endpoint
Put it in the matching `routers/<group>.py` as `@router.<method>(...)`. New group?
Create `routers/foo.py` with `router = APIRouter()`, then add it to `_ROUTERS` in
[`routers/__init__.py`](routers/__init__.py). It's mounted automatically. Mutating
routes are auth-gated by the middleware in `run_web.py` (admin-only by default).

### Add a new page
1. `templates/foo.html` (copy an existing page for the nav/header boilerplate).
2. `static/js/foo.js` defining `fooPage()` (Alpine component).
3. A page route in `run_web.py`: `return templates.TemplateResponse(request=request, name="foo.html")`.
4. Add a link in `templates/_nav.html` (role-aware sidebar).
Reference static assets as `{{ request.scope.root_path }}/static/...?v={{ asset_version }}`
(the `?v=` is cache-busting; keep it on new includes).

### Add a new data source
`engines/data_sources/` (package) uses an adapter behind `BaseAdapter` (machines / parts /
repairs / diagrams). Subclass it (like `LocalAdapter` / `MirrorAdapter`), wire it into
`get_source()` by a `config.sources.provider` value. The chat composes context via
`engines/cross_ref.py`, which reads both real and legacy lowercase column shapes via an alias helper,
so a new adapter just returns rows.

### Change AI behavior / prompts
All prompt text is in `prompts.py` (`PROMPT_DETAILED` / `PROMPT_CONCISE`) with runtime
overrides in `data/custom_prompts.json` (editable at `/settings`). **Never** hardcode
prompt text elsewhere. Provider/model routing is all in `engines/llm_client.py`.

### Change styling
Tailwind is **prebuilt**, so editing classes in a template does nothing until you rebuild:
```bash
npx tailwindcss -i ./static/css/tailwind.src.css -o ./static/css/tailwind.css --minify
```
If a class "doesn't apply", you forgot this step (or it's an arbitrary value like
`max-w-[150px]` that wasn't in the build yet).

---

## Testing & CI
- `python -m pytest -q`: ~310 tests. Keep it green; **CI blocks merges on it.**
- Add a test for every new route/engine behavior (see `tests/test_routes_*.py` for the
  pattern: TestClient + a `_Recorder` fake to assert the handler called the service).
- `.github/workflows/ci.yml` runs compile-check + pytest on every push/PR.

---

## Constraints and common mistakes

1. **Config is read ONCE at startup.** `config.json` / `.env` load into memory on boot
   and are never re-read. Edit them → **restart**. (Symptom: Settings shows the old
   value though the file is correct. Don't "Save" to fix it; that writes the stale
   value back.)
2. **`data/*` is gitignored and is real user data.** Back it up before destructive
   writes (`backup_data.bat`). It's the single source of truth, and git will not save you.
3. **Templates auto-reload; static JS/CSS effectively don't.** Editing a `.html`
   shows on the next request (Jinja `auto_reload=True`). But `static/js|css` files are
   served with `?v={{ asset_version }}`, and `asset_version` (newest mtime under
   `static/`) is computed **once at startup**, so after editing a JS/CSS file, restart
   the app to bump the tag (or hard-refresh), else browsers serve the cached old file.
4. **Embedding vectors are model-specific** (different embed model → different dims).
   The store is `db_local/`; switching the embedding model (`ai.local.embed_model`)
   requires a Rebuild.
5. **File locks, not DB transactions.** JSON/Excel writes are guarded by per-process
   `threading.Lock` + atomic-write (`utils/atomic_io.py`). This is why the app is
   single-process today (see the scaling notes; externalizing this is the first step
   to running multiple workers).
6. **Never put secrets in `config.json`.** API keys/passwords come from env only
   (`MTNBOT_LOCAL_API_KEY`, `MTNBOT_*`). The UI never stores or returns them.

---

## Static demo build (`docs/` → GitHub Pages)

`python tools/build_demo.py` renders the **real** Jinja templates into `docs/` as plain
`.html` files and injects `tools/demo_assets/mock-api.js`, which intercepts `window.fetch`
and answers every `/api/*` call from in-memory fixtures (including a simulated SSE chat
stream). No backend, no API key, no data. It is purely a UI showcase.

```bash
python tools/build_demo.py     # rebuild docs/ after changing templates or fixtures
```

- Publish: **Settings → Pages → Deploy from a branch → `main` / `/docs`**.
- Pages are linked by filename (`/chat` → `chat.html`); `root_path` is rendered as `.` so
  the site works under `https://<user>.github.io/<repo>/` without knowing the repo name.
- Change what the demo shows by editing the fixtures at the top of
  `tools/demo_assets/mock-api.js` (documents, machines, feedback, chat answers).
- The shim is **only** copied into `docs/`: the real app never loads it.
