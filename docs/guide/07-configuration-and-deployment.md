# Configuration and deployment

Which settings exist, what each is for, and how the app is put online with Render and
Supabase. Setting **names and purposes only**: values, and especially secrets, are
never written here (the one exception is the wiki's settings, whose code defaults are
given because they decide cost and pace; none of them is secret). Terms are in the
[glossary](01-glossary.md).

[Back to start](00-start-here.md)

---

## In plain language

The code is the same everywhere; **settings** decide where it connects and how it
behaves. They are given to each program as
[environment variables](01-glossary.md#environment-variable), like the dials on an
appliance set by whoever installs it. Locally they come from files that are never
uploaded to GitHub (`.env`, `frontend/.env.local`). On Render they are typed into
each service's **Environment** page.

Some settings are **secrets** (passwords and keys). Anyone who had them could read or
change all the data, or run up AI costs, so they must stay private. Others are
**public by design** (they end up in the web page anyway), and the rest are ordinary
limits and tuning knobs.

---

## Configuration files

| File | What it is for |
| --- | --- |
| `.env.example` | A template listing the settings, with comments and empty values. Copy it to `.env` and fill it in locally |
| `.env` (not committed) | Your local backend settings, including secrets |
| `frontend/.env.local` (not committed) | Your local website settings (the public Supabase values) |
| `.gitignore` | Tells Git never to upload `.env`, `.env*.local`, `.venv/`, `node_modules/`, `.next/`, `data/`, `eval/results/` and Python caches |
| `Basic_Rag/requirements.txt` | The Python libraries the backend needs, some with minimum versions and a comment saying why (e.g. `urllib3>=2.3`, `pdfplumber>=0.11`, `rapidocr==3.10.0`) |
| `frontend/package.json`, `package-lock.json` | The website's libraries and run commands ([details](05-frontend/frontend-root.md#configuration-files-brief)) |
| `frontend/next.config.mjs`, `frontend/eslint.config.mjs` | Next.js settings and code-check rules ([details](05-frontend/frontend-root.md#configuration-files-brief)) |
| `README.md` | Setup instructions, how answers are produced, the settings table, tests and maintenance commands |

---

## Environment variables: document service (backend)

All read in `Basic_Rag/config.py` unless noted. 🔒 = secret.

### Connections

| Name | Purpose |
| --- | --- |
| `GROQ_API_KEY` (or `groq_api_key`) 🔒 | Key for the Groq AI service |
| `DATABASE_URL` 🔒 | Address and password of the Postgres database (Supabase) |
| `SUPABASE_URL` | The Supabase project's address: file storage, and where sign-in keys come from. Without it, files go to local disk |
| `SUPABASE_SERVICE_ROLE_KEY` 🔒 | Supabase's all-powerful server key, used for file storage (and by `assign_chats.py`). Never put it in the website |
| `STORAGE_BUCKET` | Name of the storage bucket (default `documents`) |
| `FRONTEND_PROXY_SECRET` 🔒 | Shared with the website so the backend can trust the visitor address it passes on. Must be identical on both services |
| `HEALTH_CHECK_TOKEN` 🔒 | Unlocks the detailed `/api/health` answer. Unset = details never shown |

### Behaviour

| Name | Purpose |
| --- | --- |
| `ENV` | `production` turns off the interactive API docs. Render sets `RENDER` automatically, which also counts as production |
| `LOG_LEVEL` | How much the logs say (default `INFO`) |
| `LLM_MODEL` | Which Groq model writes answers (default `openai/gpt-oss-20b`) |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | How long to wait for the AI, and how many times to retry |
| `LLM_MAX_COMPLETION_TOKENS`, `LLM_REASONING_EFFORT` | The AI's output budget (including its "thinking"), and how hard it thinks |
| `EMBEDDING_MODEL` | For model comparisons only; the database is built for the default model |
| `RERANK_ENABLED`, `RERANK_CANDIDATES`, `RERANK_MODEL` | The optional reranking step (off by default) |
| `RAG_TOP_K`, `RAG_MIN_SIMILARITY`, `RAG_CANDIDATES`, `RAG_MIN_PER_DOCUMENT` | How many passages go to the AI, the weakest match allowed, how many candidates each search returns, and how many are reserved per document |
| `DATABASE_POOL_SIZE` | Maximum open database connections |

### Limits

| Name | Purpose |
| --- | --- |
| `MAX_DOCUMENTS_PER_CHAT`, `MAX_UPLOAD_MB` | Documents per chat and largest upload; the website reads them from `/api/limits` |
| `MAX_PDF_PAGES`, `MAX_OCR_PAGES`, `MAX_CHUNKS_PER_DOCUMENT`, `MAX_DOCX_UNCOMPRESSED_BYTES` | Size and safety limits for documents |
| `RATE_LIMIT_IP_PER_MINUTE` | Requests per visitor address per minute, before sign-in (0 turns it off) |
| `RATE_LIMIT_CHAT_PER_MINUTE`, `RATE_LIMIT_CHAT_PER_DAY`, `RATE_LIMIT_UPLOADS_PER_HOUR`, `RATE_LIMIT_UPLOADS_PER_DAY` | Per-user limits |

### The wiki

None of these is secret, and there are no new keys: the wiki uses the same
`GROQ_API_KEY`. The defaults below are the values in `Basic_Rag/config.py` (also listed,
commented out, in `.env.example`); they are settings, not secrets.

| Name | Default | Purpose |
| --- | --- | --- |
| `WIKI_ENABLED` | `false` | Turns the wiki on. Off means no wiki work is queued or run, the website shows no wiki, and answers come from the passages exactly as before |
| `WIKI_LLM_MODEL` | `openai/gpt-oss-120b` | The Groq model that writes wiki pages (answers keep using `LLM_MODEL`) |
| `WIKI_TOKENS_PER_MINUTE` | `4000` | Pace of wiki work, kept below Groq's free 8,000 a minute so questions keep working |
| `WIKI_DAILY_TOKEN_BUDGET` | `120000` | Wiki tokens per rolling 24 hours, for all users together; beyond it, jobs wait (`waiting_for_allowance`) |
| `WIKI_REQUEST_TOKEN_LIMIT` | `8000` | The largest single wiki request Groq accepts; page retries are kept under it |
| `WIKI_MAX_PAGES_PER_SOURCE` | `6` | Pages one document may create or update, besides its summary page |
| `WIKI_PART_TOKENS` | `3000` | Size of the parts a document is read in |
| `WIKI_JOB_ATTEMPTS` | `3` | Attempts before an interrupted or erroring job is marked failed |
| `WIKI_PAGE_SELECTION` | `model` | How pages are chosen for an answer: `model` (the AI reads the index) or `search` (the wiki's search only, no extra AI call) |
| `WIKI_ANSWER_PAGES` | `4` | Pages opened per answer |
| `WIKI_CONTEXT_TOKENS` | `2500` | Wiki text given to the AI per answer |
| `WIKI_LINK_HOPS` | `1` | Whether to follow links from the chosen pages (0 = no) |
| `WIKI_MAX_PAGE_WORDS` | `1200` | A page longer than this is split into sub-pages |
| `WIKI_INDEX_MAX_ENTRIES` | `80` | With more pages, the index becomes one index page per type |

### Set by others

| Name | Purpose |
| --- | --- |
| `RENDER` | Set by Render on its services; read by `config.py` to detect production |
| `TEST_DATABASE_URL` 🔒 | Tests only: a throwaway database (`tests/conftest.py`) |

## Environment variables: website (frontend)

| Name | Where read | Purpose |
| --- | --- | --- |
| `NEXT_PUBLIC_SUPABASE_URL` | `app/supabase-client.js`, `middleware.js` | The Supabase project address, for sign-in. Public |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | `app/supabase-client.js` | Supabase's public "publishable" key. Public by design, never the secret key |
| `RAG_API_URL` | `next.config.mjs` | The document service's address. If unset: the live address in production, `http://127.0.0.1:8000` locally. Published to the page as `NEXT_PUBLIC_RAG_API_URL` |
| `FRONTEND_PROXY_SECRET` 🔒 | `app/api/[...path]/route.js` | Same value as on the backend |
| `NODE_ENV` | `next.config.mjs`, `middleware.js` | Set by Next.js: `development` or `production` |

`NEXT_PUBLIC_…` values are built into the page when the site is built, so changing
them on Render needs a new build.

---

## How the app is deployed

```mermaid
flowchart LR
    dev([Developer]) -->|git push| gh[GitHub repository]
    gh -->|automatic build| rfe[Render: website service]
    gh -->|automatic build| rbe[Render: document service]
    rfe --> rbe
    rbe --> supa[(Supabase:<br/>database, storage, sign-in)]
    rbe --> groq[Groq<br/>gpt-oss-20b answers,<br/>gpt-oss-120b wiki pages]
```

In plain language:

1. The code lives in a GitHub repository.
2. Render watches the repository. When new code is pushed, it builds and restarts
   **both** services: the website and the document service.
3. The document service connects to Supabase (database, files, sign-in keys) and to
   Groq, using the secrets set on Render.
4. When the document service starts, it creates or updates the database tables by
   itself (`schema.sql`) and loads the embedding model in the background. With
   `WIKI_ENABLED=true` it also starts the wiki worker, which picks up any wiki jobs left
   unfinished by the previous run.

### Render (hosting)

- **Two web services:** the website (Node.js, `npm run start`, which runs
  `next start -H 0.0.0.0`) and the document service (Python, FastAPI app
  `Basic_Rag.api:app`).
- **Not certain:** the exact build and start commands, the Python version and the
  instance type are set in Render's dashboard, not in this repository (there is no
  `render.yaml`). The code's comments assume the **free** plan: 512 MB of memory and
  sleeping after 15 minutes without traffic.
- Render serves both through Cloudflare, which supplies the visitor's real address
  (`client_ip.py`).
- The document service's address is also written into `next.config.mjs` as the
  production default.

### Supabase (data and sign-in)

From the README and the code:

- **Database:** Postgres with the `vector` extension enabled. The connection string
  is the **Session pooler** one (the README notes the direct connection is IPv6-only
  on the free plan). Tables are created automatically.
- **Storage:** a **private** bucket (default name `documents`).
- **Sign-in:** email and password. New sign-ups are turned off, and users are added
  by the administrator under Authentication → Users (README, "Sign-in"). Password
  resets are done by the administrator in the same place, because no email provider
  is set up.
- **Security:** row-level security is enabled on all tables with no policies, so
  only the backend (which connects as the owner) can read them.

### Turning the wiki on (Render)

The wiki is off by default. To switch it on for the live site:

1. In Render, open the **document service** → **Environment**, add `WIKI_ENABLED` with
   the value `true`, and save. Render restarts the service. (No website change is
   needed: the website asks `/api/limits` and shows the tabs when `wiki_enabled` is
   true.)
2. On start-up the service creates the nine wiki tables if they don't exist yet
   (`schema.sql`) and starts the wiki worker; the log says "wiki worker started" with
   the model name.
3. New documents are added to the wiki automatically. Chats that already have
   documents show "N documents are not in the wiki yet" in their Wiki tab, with an
   **Add to the wiki** button; nothing is spent until someone clicks it.
4. Optional: lower `WIKI_DAILY_TOKEN_BUDGET` or `WIKI_TOKENS_PER_MINUTE` to spend less,
   or set `WIKI_PAGE_SELECTION=search` to save the page-choosing call on every question.

To switch it off again, set `WIKI_ENABLED=false` (or remove it). The wiki tables and
pages stay in the database; the website hides them, answers come from the passages,
and queued jobs wait until it is switched on again. Documents added while it is off
get no wiki job; when it is back on, their chat's Wiki tab offers **Add to the wiki**.

**Not certain:** whether the free Groq tier is enough for real use. On it, the wiki
pauses when the daily allowance runs out (about one large or several small documents a
day); the design recommends deciding on a paid Groq plan before relying on it
(`docs/design/llm-wiki.md`, decision 1).

### Checking a deployment

- `GET https://<document service>/api/health` answers `{"status": "ok"}` when the
  service is up (`HEAD` works too, for uptime monitors).
- With the `X-Health-Token` header, it also shows each dependency, the models and
  memory use.
- A new website build changes the build ID in the page source; a change to
  `page.js` also changes the page script's file name.

### Maintenance commands (run by hand)

| Command | When |
| --- | --- |
| `python -m Basic_Rag.reindex` | After changing how documents are read or chunked |
| `python -m Basic_Rag.evaluate --retrieval-only` | After changing search; point `DATABASE_URL` at a local database |
| `python -m Basic_Rag.evaluate --mode wiki` / `--scenarios` | After changing the wiki: answers wiki-first, or runs the change scenarios; spends the free daily allowance of both models, so use a local database and expect it to take a day or two |
| `python -m Basic_Rag.assign_chats you@example.com` | To give old ownerless chats to an account |
| `python -m Basic_Rag.migrate_sqlite` | One-off move from the old local SQLite data |
| `python -m pytest tests` | Before every deployment |
