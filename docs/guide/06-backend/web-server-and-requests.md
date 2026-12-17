# Backend: web server and requests

The files in `Basic_Rag/` that receive requests, check who is asking, limit how
often, and record what happened. Other backend pages:
[reading documents](reading-documents.md) · [search and answers](search-and-answers.md) ·
[the wiki](wiki.md) ·
[storing data](storing-data.md) · [maintenance and CLI](maintenance-and-cli.md) ·
[text extractors](text-extractors.md) · [models](models.md) · [tests](tests.md) ·
[evaluation](eval.md)

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md)

---

## api.py

**Location:** `Basic_Rag/api.py` (683 lines)

**In one sentence:** the document service's front door: it defines every address the
website can call, checks each request, and hands the work to the other modules.

**Analogy:** the front desk of an office. It greets every visitor, checks their pass,
makes sure they haven't come too often, takes their request, sends it to the right
department, and hands back the reply.

**Why it exists:** without it the backend could not be reached at all. Every chat,
upload and question goes through one of its routes.

**Receives:** requests from the website's forwarder (and wake-up pings from
browsers). **Gives back:** JSON replies, or a stream of events for answers and
upload progress, always with security headers and a request ID.

**Talks to:**

```mermaid
flowchart LR
    api[api.py] --> auth[auth.py]
    api --> cip[client_ip.py + rate_limit.py]
    api --> rag[rag.py]
    api --> pers[persistence.py]
    api --> val[validation.py]
    api --> url[url_to_text.py]
    api --> llm[llm.py]
    api --> st[storage.py]
    api --> db[db.py]
    api --> wq[wiki/query.py, lint.py]
    api --> ws[wiki/store.py, format.py]
    api --> wj[wiki/jobs.py WikiWorker]
```

**Data:** reads and changes all database tables (through `persistence.py` and
`wiki/store.py`) and the storage bucket (through `rag.py` and `storage.py`); calls
Groq (through `rag.py`, `wiki/query.py` and `llm.py`; the wiki worker it starts calls
Groq with the wiki model).

### For developers

Routes (`[auth]` = needs a signed-in user):

| Route | Function | What it does |
| --- | --- | --- |
| `GET`, `HEAD /api/health` | `health` | `{"status": "ok"/"degraded"/"unavailable"}`; details only with a valid `X-Health-Token` |
| `GET /api/chats` [auth] | `list_chats` | Your chats with messages and attached documents |
| `POST /api/chats` [auth] | `create_chat` | A new empty chat |
| `DELETE /api/chats/{id}` [auth] | `remove_chat` | Deletes a chat and its files (not used by the website) |
| `GET /api/limits` [auth] | `limits` | `max_documents_per_chat`, `max_upload_mb`, `wiki_enabled` |
| `POST /api/documents` [auth] | `upload_document` | Upload a PDF/DOCX; JSON, or a stage stream with `Accept: text/event-stream`. With the wiki on, the result also has `wiki_status: "queued"` |
| `POST /api/urls` [auth] | `add_url` | Add a web page; JSON or stage stream (same `wiki_status`) |
| `DELETE /api/documents/{id}` [auth] | `remove_document` | Removes a document and its file (and queues its removal from the wiki if the wiki used it) |
| `POST /api/chat` [auth] | `chat` | Ask a question; JSON, or a token stream with `Accept: text/event-stream`. Wiki-first when the chat has a wiki ([below](#how-answers-changed-with-the-wiki)) |

Wiki routes (all [auth], all scoped to your own chats; another user's chat or
document is "not found"):

| Route | Function | What it does |
| --- | --- | --- |
| `GET /api/chats/{id}/wiki` | `wiki_overview` | The chat's live pages (slug, title, type, summary, version, number of open conflicts) and all its wiki jobs (kind, status, stage, progress, error). The website polls it |
| `GET /api/chats/{id}/wiki/pages/{slug}` | `wiki_page` | One page: content, links, backlinks, facts (with IDs, status, sources), version list; removed pages too (`removed: true`). 404 `page_not_found` |
| `GET /api/chats/{id}/wiki/pages/{slug}/versions/{v}?diff_from=` | `wiki_page_version` | One saved version; with `diff_from`, also a line-by-line `diff` (Python `difflib`). 404 `version_not_found` |
| `GET /api/chats/{id}/wiki/changelog` | `wiki_changelog` | Changelog entries, newest first |
| `GET /api/chats/{id}/wiki/lint` | `wiki_lint` | The "Check the wiki" report; changes nothing |
| `GET /api/chats/{id}/wiki/export` | `wiki_export` | The whole wiki as one Markdown download (`text/markdown`, file `<chat-title-slug>-wiki.md`). 404 `wiki_empty` when there are no pages besides the index and changelog ([details](wiki.md#exporting-the-wiki)) |
| `POST /api/chats/{id}/wiki/build` | `build_wiki` | Queues the chat's documents that aren't in the wiki yet (chats from before the wiki); returns `{"queued": n}`. Counts towards the upload limit |
| `POST /api/documents/{id}/wiki/retry` | `retry_wiki` | Queues a failed wiki job (adding or removing that document) again. 404 `wiki_job_not_found` |
| `POST /api/chats/{id}/wiki/conflicts/resolve` | `resolve_conflict` | Body `{"keep": <fact id>, "note": <up to 300 characters>}`: queues applying your choice. 404 `conflict_not_found` if it isn't open. Counts towards the upload limit |

The three `POST` wiki routes answer 409 `wiki_disabled` when `WIKI_ENABLED` is off; the
read routes still answer (with an empty wiki for a chat that never had one).

Other key parts:

| Part | What it does |
| --- | --- |
| `lifespan` | At startup creates the AI client, storage, embedding lock, health cache and two rate limiters, connects to the database (keeps running if that fails), starts `warm_up` in a thread, and, with `WIKI_ENABLED`, starts the wiki worker (stopped again at shutdown) |
| `start_wiki_worker` | Builds the `WikiWorker` with its own AI client (`WIKI_LLM_MODEL`) and embedding functions that take the shared embedding lock |
| `notify_wiki` | Wakes the worker after an upload, a deletion, a build, a retry or a conflict choice, so it doesn't wait for its 30-second check |
| `ANSWER_FIELDS`, `with_answer_fields` | Every answer returns `answer`, `citations`, `needs_clarification`, `answer_source` and `wiki_pages`; passage-only answers get `answer_source: "sources"`, `wiki_pages: []` and `kind: "source"` on each citation |
| `warm_up` | Loads the embedding model (and the reranker if enabled) in the background |
| `_docs_settings` | Turns off `/docs`, `/redoc`, `/openapi.json` when `ENV` is `production` |
| `error_response` + exception handlers | Every error, including unknown routes (404/405) and invalid input (422), becomes `{"detail", "error_code", "request_id"}` |
| `limit_by_address` (middleware) | 30 requests a minute per client address, before sign-in; adds `X-RateLimit-*` headers; exempts health checks from internal addresses |
| `log_requests` (middleware) | Sets the request ID, logs each request with status and duration, adds `X-Request-ID` and `SECURITY_HEADERS`, turns crashes into a 500 JSON error |
| `_limit` | Per-user limits: `chat` (per minute, per day) and `ingest` (per hour, per day) |
| `_require_chat`, `_check_document_limit` | "Chat not found" for chats that aren't yours; the documents-per-chat limit |
| `_stream_ingest` | Runs an upload in its own thread and streams `stage`, then `done` or `error` events, with a `: working` keep-alive every 5 s |
| `_stream_chat` | Searches first (errors there are ordinary JSON), then streams `token` events, `: thinking` keep-alives, and `done` (saving the exchange) or `error`. For a chat with a wiki, the "search first" part is `wiki_query.prepare` (rewrite, choose pages, gather excerpts) |
| `_require_wiki` | 409 `wiki_disabled` for wiki routes that start work while the wiki is off |

### How answers changed with the wiki

`chat` checks `wiki_query.wiki_ready` (the wiki is on and the chat has at least one
summary, concept or entity page). If so, the answer comes from
`Basic_Rag/wiki/query.py` ([answering wiki-first](wiki.md#answering-wiki-first));
otherwise from `rag.py`, exactly as before. The response fields were only **added
to**, never changed: `answer_source` (`wiki`, `sources` or `both`), `wiki_pages`
(`[{slug, title}]` opened), and per citation `kind` (`wiki` or `source`), plus
`wiki_slug` and `sources` (the documents behind the excerpt) for wiki citations. The
same fields are in the stream's `done` event, and the citations are saved with the
message.

Surprising or fragile:

- Middleware order is set by the order of definition. `limit_by_address` is defined
  first, so it runs **inside** `log_requests` (Starlette runs the last-added
  middleware first). The comment above it says so.
- Uploads keep running in a background thread if the browser disconnects; the
  document appears after reload. Answers do not: an interrupted answer is not saved.
- The docstring of `_stream_ingest` lists the stages but not the `ocr` stage that
  `rag.py` also reports.
- `upload_document` reads the whole file into memory (up to `MAX_UPLOAD_MB` + 1 byte).
- The wiki's read routes don't check `WIKI_ENABLED`, so a wiki built while it was on
  can still be read after it is switched off (the website hides it, though).

---

## auth.py

**Location:** `Basic_Rag/auth.py` (89 lines)

**In one sentence:** checks that the sign-in pass sent with a request is genuine,
unexpired and issued by this project's Supabase, and works out which user it belongs
to.

**Analogy:** the security guard who checks an ID card's hologram and expiry date
before letting you in.

**Why it exists:** without it anyone could read or change anyone's data by calling
the API directly.

**Receives:** the `Authorization: Bearer <token>` header. **Gives back:** the user's
ID and email, or a 401/503 error.

**Talks to:**

```mermaid
flowchart LR
    api[api.py routes] --> auth[auth.py]
    auth -->|public keys, cached 1 hour| sa[Supabase Auth]
    auth --> log[logging_setup.py<br/>user ID on log lines]
```

**Data:** none stored; it downloads Supabase's public keys.

### For developers

| Part | What it does |
| --- | --- |
| `User` | `id` (UUID) and `email` |
| `_get_jwks_client` | A `PyJWKClient` for `{SUPABASE_URL}/auth/v1/.well-known/jwks.json`, keys cached for 3,600 s |
| `verify_token` | Accepts only ES256/RS256; requires `exp`, `sub`, `aud`, `iss`; checks audience `authenticated`, issuer, `role == "authenticated"`; 30 s leeway |
| `current_user` | FastAPI dependency: reads the header, runs `verify_token` in the thread pool, records the user ID for logs |

Error codes: `not_signed_in`, `invalid_token`, `session_expired` (401);
`auth_unavailable`, `auth_not_configured` (503).

Fragile: if Supabase changes its signing key, the cached keys are refreshed by the
library when an unknown key ID appears. **Not certain:** exactly when PyJWT refetches;
that is library behaviour, not set in this code.

---

## client_ip.py

**Location:** `Basic_Rag/client_ip.py` (53 lines)

**In one sentence:** works out the real internet address of whoever sent a request,
so rate limits count the right person.

**Analogy:** a receptionist who knows that the courier at the door is not the sender,
and checks the sender's address on a sealed, signed label instead.

**Why it exists:** requests reach the document service through Cloudflare and, for
website visitors, through the website server. The address the service sees directly
is a go-between's, and some address headers can be faked by the sender.

**Receives:** the request's headers, the connecting address and the shared secret.
**Gives back:** one address string.

**Talks to:**

```mermaid
flowchart LR
    route[frontend route.js] -->|x-client-ip + secret| cip[client_ip.py]
    cf[Cloudflare] -->|CF-Connecting-IP| cip
    api[api.py limit_by_address] --> cip
    cip --> url[url_to_text.py<br/>is_public_address]
```

**Data:** none.

### For developers

`client_ip(headers, peer, proxy_secret)` checks, in order:

1. `X-Client-IP`, but only when `X-Frontend-Proxy-Secret` matches
   `FRONTEND_PROXY_SECRET` (constant-time comparison).
2. `CF-Connecting-IP`, then `True-Client-IP`. Cloudflare sets these and refuses or
   overwrites forged ones (verified on the live service).
3. The right-most **public** `X-Forwarded-For` entry (local and other setups).
4. The connecting address, or `"unknown"`.

`is_public(address)` wraps `is_public_address` from `url_to_text.py` and returns
False for anything that isn't a valid public IP. The header shapes seen on Render are
recorded in `tests/test_client_ip.py`.

Fragile: correctness depends on Render staying behind Cloudflare. If that changed,
step 2 could trust headers a client controls.

---

## rate_limit.py

**Location:** `Basic_Rag/rate_limit.py` (72 lines)

**In one sentence:** counts recent requests per person and refuses one when a limit
is reached, saying how long to wait.

**Analogy:** a turnstile with a counter that only lets a set number of people through
per minute.

**Why it exists:** protects the service, its memory and the shared AI allowance
from floods of requests.

**Receives:** a key (an address, or a user plus an action) and a list of
(count, seconds) limits. **Gives back:** how many requests are left, or a 429 error
with `Retry-After`.

**Talks to:**

```mermaid
flowchart LR
    api[api.py] -->|address limit and user limits| rl[rate_limit.py]
    rl --> err[errors.py ApiError 429]
```

**Data:** counts kept only in memory.

### For developers

- `RateLimiter.hit(key, limits, message)`: a sliding window per key. It finds the
  oldest request still inside each window to say exactly when the next one is allowed
  (`Retry-After`); `_describe` turns that into "N seconds/minutes/hours".
- `_prune` removes idle keys every 1,000 hits, so many different addresses can't
  grow memory without bound.
- `reset()` clears everything (used by tests).
- Single-process and in memory: counts reset on restart or sleep and are not shared
  between instances.

---

## errors.py

**Location:** `Basic_Rag/errors.py` (9 lines)

**In one sentence:** defines the one kind of error the service raises on purpose,
carrying a status code, a fixed error code and a message for people.

**Analogy:** a standard complaint form with boxes for "how serious", "what kind" and
"what to tell the customer".

**Why it exists:** gives every error the same shape, so the website can always show
a readable message.

**Receives / gives back:** `ApiError(status_code, error_code, message, headers)`.

**Talks to:**

```mermaid
flowchart LR
    many[auth, db, storage, llm, rag, validation...] -->|raise| err[errors.py ApiError]
    err --> api[api.py turns it into JSON]
```

**Data:** none.

---

## logging_setup.py

**Location:** `Basic_Rag/logging_setup.py` (53 lines)

**In one sentence:** makes every log line a single line of JSON that includes the
request ID and the user ID.

**Analogy:** a logbook with ruled columns, so every entry records who, when and
which visit it belongs to.

**Why it exists:** lets anyone trace one request through the logs on Render.

**Receives:** log messages from every module. **Gives back:** JSON lines on standard
output, which Render collects.

**Talks to:**

```mermaid
flowchart LR
    api[api.py sets request ID] --> ls[logging_setup.py]
    auth[auth.py sets user ID] --> ls
    ls --> out([Render logs])
```

**Data:** writes logs (see [04 Data map, logs](../04-data-map.md#logs)).

### For developers

- `request_id_var`, `user_id_var`: context variables read by every log line.
- `JsonFormatter`: time, level, logger, message, request and user IDs, any `extra`
  fields, and the exception if any.
- `configure_logging(level)`: installs the formatter on the root logger, routes
  uvicorn's loggers through it, disables uvicorn's own access log (the request
  middleware logs requests), and quietens `httpx`, `httpcore` and `urllib3`.
- Fragile: an `extra` field named like a built-in log attribute (for example
  `filename`) crashes logging, which is why the code uses `document_name`.

---

## metrics.py

**Location:** `Basic_Rag/metrics.py` (35 lines)

**In one sentence:** measures how much memory the service is using and hands freed
memory back to the system.

**Analogy:** a gauge on the wall showing how full the store room is, plus a clear-out
after a big delivery.

**Why it exists:** memory is the tightest limit on the free instance (512 MB); the
numbers appear in logs and in the detailed health check, and releasing memory after
OCR keeps the service under the limit.

**Receives / gives back:** `memory_usage()` → `{"rss_mb", "peak_mb"}`;
`release_memory()` → nothing.

**Talks to:**

```mermaid
flowchart LR
    api[api.py health, warm_up] --> m[metrics.py]
    rag[rag.py] --> m
    ocr[ocr.py] --> m
    emb[embeddings.py] --> m
```

**Data:** none.

### For developers

- `memory_usage` reads `VmRSS`/`VmHWM` from `/proc/self/status` on Linux, falls back
  to `psutil` if installed, else returns `None` values.
- `release_memory` runs `gc.collect()` then glibc's `malloc_trim(0)` (Linux only;
  silently skipped elsewhere). The memory measurements behind this are described in
  the comments of `Basic_Rag/ocr.py` and in the OCR commit message.

---

## config.py

**Location:** `Basic_Rag/config.py` (114 lines)

**In one sentence:** reads every setting the document service uses from environment
variables, with sensible defaults.

**Analogy:** the settings panel on an appliance, with each dial labelled and set to a
default position.

**Why it exists:** keeps secrets out of the code and lets the same code run locally,
in tests and on Render.

**Receives:** environment variables (and a local `.env` file if present).
**Gives back:** named settings other modules read, such as `config.RAG_TOP_K`.

**Talks to:** almost every backend module reads it.

```mermaid
flowchart LR
    env([Environment variables / .env]) --> cfg[config.py]
    cfg --> api[api.py]
    cfg --> rag[rag.py]
    cfg --> other[auth, db, storage, llm, ocr, validation...]
```

**Data:** none.

### For developers

- `_int` / `_float` treat an empty value as "use the default".
- `ENV` is `production` when `ENV` says so or when Render sets `RENDER`; otherwise
  `development`.
- `GROQ_API_KEY` also accepts the lower-case name `groq_api_key`.
- The `WIKI_*` settings at the end switch the wiki on (`WIKI_ENABLED`, default off),
  choose its model (`WIKI_LLM_MODEL`, default `openai/gpt-oss-120b`) and set its pace,
  budgets and sizes; see [07, the wiki settings](../07-configuration-and-deployment.md#the-wiki).
- Every setting is listed, with purpose but no values, in
  [07 Configuration and deployment](../07-configuration-and-deployment.md).
- Out-of-date comments: the comments above `MAX_UPLOAD_MB` mention the frontend
  proxy's body-size and 5-minute limits, which applied to the old Next.js rewrite. The
  current forwarder (`route.js`) sets neither. See
  [known gaps](../09-known-gaps-and-risks.md).
