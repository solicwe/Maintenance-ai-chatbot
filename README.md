# Maintenance AI Chatbot

A retrieval-augmented assistant for factory maintenance technicians. A technician enters an error
code or describes a fault, and the system searches the equipment manuals for that machine and
returns the corrective procedure in Thai, with citations to the manual pages it used.

**[View the live demo](https://solicwe.github.io/Maintenance-ai-chatbot/)**: a static preview of
the full interface, running on sample data. No server or API key required.

<p>
  <img src="assets/screenshots/01-chat.jpg" width="32%" alt="Chat: an error code returns the corrective steps" />
  <img src="assets/screenshots/02-machines.jpg" width="32%" alt="Machine list with controllers and QR codes" />
  <img src="assets/screenshots/03-documents.jpg" width="32%" alt="Manual and data management" />
</p>

<sub>Screenshots are from the static demo, which runs on made-up sample data. The repository contains no company data.</sub>

## How it works

Each question triggers a parallel lookup across several sources. The results are combined into a
single prompt, and the model composes one answer from them.

| Source | Contribution |
|---|---|
| Equipment manuals (PDF) | Chunked, embedded, and stored in ChromaDB, then retrieved by semantic similarity rather than keyword match |
| Error-code database | Code meanings, causes, and corrective actions extracted from manual tables |
| Machine data | Specifications, spare parts, stock levels, and repair history, read from SQL in read-only mode when configured |

Answers stream token by token. Technicians can rate each answer, and that feedback is retrieved
for similar questions later to steer subsequent responses.

The model layer targets an OpenAI-compatible API, so the same code runs against a hosted provider
(OpenAI, OpenRouter, Groq) or a self-hosted server (vLLM, Ollama, LM Studio) with no code changes.

## Getting started

```bash
pip install -r requirements.txt
cp .env.example .env      # add your API key and set passwords
python run_web.py
```

Open <http://localhost:8777> and sign in. On Windows, `run_web.bat` performs the same steps and
creates the virtual environment on first run.

The system starts empty. Open the **Documents** page, upload the manuals for the equipment you
maintain, select the manufacturer and model, and run Process. The system extracts error codes and
builds the search index, after which the chat becomes usable.

## Configuration

Credentials are read from `.env` only. They are never stored in configuration files and are never
returned by the web interface.

```bash
MTNBOT_LOCAL_BASE_URL=https://api.openai.com/v1   # OpenAI-compatible endpoint
MTNBOT_LOCAL_API_KEY=sk-...                       # your API key
MTNBOT_ADMIN_PASSWORD=...                         # unset disables the admin account
MTNBOT_USER_PASSWORD=...                          # unset disables the user account
```

Everything else (model names, temperature, retrieval depth, web search, and the system prompts)
is editable from the **Settings** page or directly in `config.json`. Copy `config.example.json` as
a starting point; if the file is absent the application writes defaults on first run.

See [`.env.example`](.env.example) for the complete set of variables with inline documentation.

## Interface

| Page | Purpose |
|---|---|
| Chat | Question and answer, with selectable answer depth and optional image input for HMI screenshots |
| Machines | Maps machines to their controllers and generates QR codes. Scanning one opens a chat scoped to that machine's manuals |
| Documents | Manual upload, categorisation, processing status, and error-database management |
| Data Sources | Displays SQL mirror contents and triggers re-synchronisation |
| Settings | Model selection, generation parameters, and prompt editing |
| Feedback | Review of technician ratings and comments |

## Documentation

| File | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | System structure and request flow |
| [DEVELOPER.md](DEVELOPER.md) | Development workflow, extension points, and known pitfalls |
| [DEPLOY.md](DEPLOY.md) | Production deployment, security checklist, and backup procedure |

## Notes

This repository ships as an empty template. It contains no manuals and no plant data; manufacturer
documentation is copyrighted and must be supplied by the operator.

Run the test suite with `python -m pytest`. Rebuild the static demo with
`python tools/build_demo.py`.
