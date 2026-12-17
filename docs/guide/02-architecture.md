# Architecture

How the parts of LLM WIKI fit together, how it is kept secure, and what happens when
something goes wrong. Terms are explained in the [glossary](01-glossary.md).

[Back to start](00-start-here.md)

---

## The big picture

LLM WIKI is made of two programs of our own plus a few outside services.

- The **website** (the [frontend](01-glossary.md#frontend)) is what you see. It runs
  partly in your browser and partly on a small server at Render.
- The **document service** (the [backend](01-glossary.md#backend)) does the real
  work: it stores chats, reads documents, searches them and asks the AI. It also runs
  at Render.
- **Supabase** keeps the data and handles sign-in.
- **Groq** runs the AI models: a smaller one that writes answers and, when the wiki is
  on, a larger one that writes wiki pages.

When the [wiki](01-glossary.md#wiki) is switched on, the document service also runs a
**background worker** that adds each new document to its chat's wiki, one job at a
time, without making anyone wait (see [The wiki layer](#the-wiki-layer)).

Think of a restaurant: the website is the dining room and waiter, the document
service is the kitchen, Supabase is the pantry and the door staff checking
reservations, and Groq is a specialist chef the kitchen calls on for one dish. The
wiki worker is a prep cook who works through a list of tasks in the back while
service goes on.

```mermaid
flowchart LR
    B([Your browser]) --> FE[Website server<br/>Next.js on Render]
    B -->|sign in| AUTH[Supabase Auth]
    FE -->|forwards /api requests| BE[Document service<br/>FastAPI on Render]
    B -.->|wake-up ping only| BE
    BE -->|checks sign-in keys| AUTH
    BE --> DB[(Supabase Postgres<br/>chats, messages, chunks)]
    BE --> ST[(Supabase Storage<br/>original files)]
    BE -->|question + passages<br/>or wiki excerpts| LLM[Groq<br/>gpt-oss-20b: answers]
    BE --> EMB[Embedding model<br/>inside the backend]
    BE --> OCR[OCR engine<br/>inside the backend]
    BE --> WK[Wiki worker<br/>background thread<br/>inside the backend]
    WK -->|document parts, pages| LLM2[Groq<br/>gpt-oss-120b: wiki pages]
    WK --> DB
```

Two things in this picture are easy to miss:

- The **embedding model** and the **OCR engine** are not outside services. They run
  inside the document service itself, so document text is not sent anywhere to be
  turned into embeddings or read from scans.
- The browser talks to the document service directly for exactly one thing: a
  "wake-up" ping (explained under [cold starts](#cold-starts-the-service-was-asleep)).
  Everything else goes through the website server.

### For developers

| Component | Code | Runs on |
| --- | --- | --- |
| Website pages | `frontend/app/page.js`, `layout.js`, `globals.css` | Browser (React) and Next.js server |
| `/api` forwarder | `frontend/app/api/[...path]/route.js` | Next.js server (route handler) |
| Security policy | `frontend/middleware.js` | Next.js server (middleware) |
| Document service | `Basic_Rag/api.py` and the modules it imports | FastAPI on uvicorn, Render web service |
| Sign-in | Supabase Auth, called from the browser with `@supabase/supabase-js` | Supabase |
| Database | Postgres with the pgvector extension, schema in `Basic_Rag/schema.sql` | Supabase |
| File storage | Supabase Storage REST API, `Basic_Rag/storage.py` | Supabase |
| AI answers | Groq chat completions, `Basic_Rag/llm.py`, `LLM_MODEL` (`openai/gpt-oss-20b`) | Groq |
| Embeddings | FastEmbed, `BAAI/bge-small-en-v1.5`, `Basic_Rag/embeddings.py` | In the backend process |
| OCR | RapidOCR on ONNX Runtime, `Basic_Rag/ocr.py` | In the backend process |
| Reranking (off by default) | FastEmbed cross-encoder, `Basic_Rag/rerank.py` | In the backend process |
| Wiki worker (off unless `WIKI_ENABLED`) | `WikiWorker` thread, `Basic_Rag/wiki/jobs.py` and `agent.py`, started in `lifespan` | In the backend process |
| Wiki writing | Groq strict-JSON completions (`LlmClient.complete_json`), `WIKI_LLM_MODEL` (`openai/gpt-oss-120b`) | Groq |
| Wiki answers and data | `Basic_Rag/wiki/query.py`, `store.py`, nine `wiki_*` tables | Backend process + Supabase Postgres |
| Wiki tab | `frontend/app/wiki/` (`react-markdown`, `remark-gfm`) | Browser |

---

## How a request travels

When you click something that needs data, for example opening your chats, the
request makes several stops. It is like posting a letter: it goes to the post office
(the website server), which checks it's addressed properly and forwards it to the
right department (the document service), whose front desk checks your ID before
anyone works on it.

```mermaid
flowchart TB
    A([Browser]) -->|1. GET /api/chats<br/>with sign-in token| B[Cloudflare<br/>Render's front door]
    B --> C[Website server<br/>route.js]
    C -->|2. adds visitor address<br/>+ shared secret| D[Cloudflare]
    D --> E[Backend: per-address<br/>rate limit]
    E --> F[Backend: request log<br/>+ security headers]
    F --> G[Backend: sign-in check<br/>auth.py]
    G --> H[Backend: the route<br/>api.py]
    H --> I[(Database / storage / AI)]
```

1. The browser sends the request to the website's own address (`/api/...`), with your
   sign-in [token](01-glossary.md#token-sign-in-token) attached.
2. The website server (`route.js`) forwards it to the document service. It passes on
   only a short list of headers and adds your real address, vouched for with a shared
   secret, so the rate limit counts you and not the website server.
3. The document service first checks the per-address [rate limit](01-glossary.md#rate-limiting),
   then logs the request, then checks your sign-in, then does the work.
4. The answer travels back the same way. Streamed answers flow back piece by piece
   without waiting for the end.

### For developers

- Forwarding: `forward()` in `frontend/app/api/[...path]/route.js` sends the request
  with `fetch` (`duplex: "half"` streams upload bodies) to `NEXT_PUBLIC_RAG_API_URL`,
  copying only `accept`, `authorization`, `content-type`, `x-health-token` and
  `x-request-id`. It adds `x-client-ip` and `x-frontend-proxy-secret` when
  `FRONTEND_PROXY_SECRET` is set.
- Backend order (`Basic_Rag/api.py`): Starlette runs the most recently added
  middleware first, so `log_requests` (added second) wraps `limit_by_address` (added
  first). Then FastAPI resolves the `current_user` dependency (`Basic_Rag/auth.py`)
  and runs the route.
- Every backend error is JSON: `{"detail", "error_code", "request_id"}`
  (`error_response` in `api.py`).

---

## Layers: what runs where

```mermaid
flowchart TB
    subgraph L1[In your browser]
      P[Chat screen<br/>page.js] --- SB[Supabase sign-in<br/>supabase-client.js]
      P --- WT[Wiki tab<br/>wiki/WikiPanel.js]
    end
    subgraph L2[On the website server]
      MW[Security policy<br/>middleware.js] --- RT["/api forwarder<br/>route.js"]
    end
    subgraph L3[On the backend server]
      API[Routes and checks<br/>api.py, auth.py] --- PIPE[Documents and answers<br/>rag.py, parsing.py, ocr.py]
      PIPE --- MOD[Embedding model]
      API --- WIKI[Wiki: answers, worker, agent<br/>wiki/*.py]
    end
    subgraph L4[Outside services]
      SUPA[(Supabase:<br/>database, files, sign-in)] --- GROQ[Groq AI]
    end
    L1 --> L2 --> L3 --> L4
    L1 -->|sign-in only| L4
```

| Layer | Runs | Holds |
| --- | --- | --- |
| Browser | The chat screen, sign-in form, upload progress, the answer as it streams, the Wiki tab | Your session (sign-in token) in browser storage, the chats and wiki overview loaded on screen |
| Website server | The security policy for pages, the `/api` forwarder | Nothing permanent |
| Backend server | Checks, document reading, search, answer requests, the wiki worker | Models in memory, rate-limit counters in memory (wiki jobs are kept in the database, not in memory) |
| Outside services | Database, file storage, sign-in, the AI model | All permanent data |

---

## Map of the code

The main folders and how the important files depend on each other. An arrow means
"uses".

```mermaid
flowchart LR
    subgraph frontend
      page[app/page.js] --> sc[app/supabase-client.js]
      page --> wui[app/wiki/*.js]
      route["app/api/[...path]/route.js"]
      mw[middleware.js]
    end
    subgraph Basic_Rag
      api[api.py] --> rag[rag.py]
      api --> auth[auth.py]
      api --> wiki[wiki/ query, store,<br/>jobs, agent, lint, format]
      rag --> parsing[parsing.py]
      rag --> persistence[persistence.py]
      rag --> llm[llm.py + prompt.py]
      parsing --> ocr[ocr.py]
      persistence --> db[db.py + schema.sql]
      persistence -->|queue wiki jobs| wiki
      wiki --> llm
      wiki --> db
    end
    page -->|/api requests| route --> api
    wui -->|/api requests| route
```

The backend in more detail, split by job:

```mermaid
flowchart TB
    api[api.py<br/>routes] --> checks[auth.py · client_ip.py<br/>rate_limit.py · validation.py]
    api --> rag[rag.py<br/>the pipeline]
    rag --> read[parsing.py · ocr.py · main.py<br/>url_to_text.py]
    rag --> search[embeddings.py · rerank.py]
    rag --> answer[llm.py · prompt.py · citations.py]
    rag --> store[persistence.py · storage.py · db.py]
    api --> support[config.py · errors.py<br/>logging_setup.py · metrics.py]
    api --> wiki[wiki/query.py · lint.py · store.py]
    wiki --> worker[wiki/jobs.py → agent.py<br/>prompts.py · schemas.py · format.py]
```

The per-file explanations are in [05 Frontend](05-frontend/app.md) and
[06 Backend](06-backend/web-server-and-requests.md); the wiki has its own pages,
[Backend: the wiki](06-backend/wiki.md) and [Frontend: the Wiki tab](05-frontend/wiki.md).

---

## The wiki layer

The wiki sits on top of the document pipeline without changing it: documents are
still stored, read, chunked and embedded exactly as before, and with `WIKI_ENABLED`
off nothing else happens. With it on, three things are added:

1. **Queueing.** When a document is saved, a [wiki job](01-glossary.md#wiki-job) is
   written in the **same database step**, so a saved document always has one. Deleting
   a document queues a job to take it out of the wiki the same way.
2. **The background worker.** One thread inside the document service takes the
   oldest job whose chat has nothing older still pending, and runs it. Because there is
   one worker, wiki work runs one job at a time across all chats; a chat's documents
   are always added in upload order. Jobs are stored in the database, so a restart or
   the free plan's sleep loses at most the current step.
3. **Wiki-first answers.** Questions in a chat that has wiki pages are answered from a
   few chosen pages first, and from the passages when the pages aren't enough.

```mermaid
sequenceDiagram
    participant Up as Upload request
    participant DB as Database
    participant W as Wiki worker (thread)
    participant AI as Groq gpt-oss-120b
    participant E as Embedding model
    Up->>DB: save document + chunks + wiki job (one transaction)
    Up-->>W: notify (wake up now)
    W->>DB: claim the next job (status running)
    loop each part, then the plan, then each page
        W->>AI: strict-JSON request (paced to WIKI_TOKENS_PER_MINUTE)
        AI-->>W: notes / plan / page sections + fact changes
        W->>W: check the reply (retry once with the problems)
    end
    W->>E: embed changed sections (embedding lock)
    W->>DB: write pages, versions, facts, links, changelog (one transaction)
    W->>DB: job done (or failed / waiting_for_allowance)
```

Two AI models are involved. Wiki pages are written by `openai/gpt-oss-120b`
(`WIKI_LLM_MODEL`), which made far fewer mistakes than the 20b model in trials,
especially in deciding whether a newer document replaces a fact or contradicts it
(`eval/wiki-model-comparison.md`). Answers, including the small call that chooses wiki
pages, stay on `openai/gpt-oss-20b` (`LLM_MODEL`). On Groq's free tier each model has
its own per-minute and per-day allowance.

**For developers:** `start_wiki_worker` and `notify_wiki` in `Basic_Rag/api.py`;
`enqueue_job` / `enqueue_removal` called from `persistence.add_document` and
`delete_document`; `claim_next_job` (`FOR UPDATE SKIP LOCKED`, per-chat order) in
`Basic_Rag/wiki/store.py`; the pacer in `Basic_Rag/wiki/agent.py`. Details in
[Backend: the wiki](06-backend/wiki.md).

---

## Security in plain language

### Signing in

You sign in with your email and password **directly with Supabase**: the sign-in
form in your browser sends them to Supabase, and they never reach LLM WIKI's servers. Supabase gives your
browser a [token](01-glossary.md#token-sign-in-token): a signed, time-limited pass.
Every request to the document service carries it, and the service checks the
signature, the expiry date and who it was issued for before doing anything.

*Protects against:* anyone using the service without an account, and forged or
expired passes.

**For developers:** `verify_token` in `Basic_Rag/auth.py` fetches Supabase's public
keys from `{SUPABASE_URL}/auth/v1/.well-known/jwks.json` (cached for an hour), accepts
only ES256 or RS256 signatures, and requires `exp`, `sub`, `aud` = `authenticated`,
`iss` = `{SUPABASE_URL}/auth/v1` and `role` = `authenticated`, with 30 seconds of
clock leeway. Sign-ups are invite-only: the site has no sign-up form, and new
accounts are created in the Supabase dashboard. **Not certain:** whether public
sign-ups are switched off in the Supabase project; that is a dashboard setting the
code cannot show.

### Keeping users separate

Every chat, document and chunk is stamped with its owner, and every database query
includes "and it belongs to this user". If you ask for someone else's chat, the
service answers "Chat not found", exactly as if it did not exist, so it doesn't even
reveal that it exists. Like a hotel key card that only opens your own room.

*Protects against:* seeing, changing or deleting another user's data, even by
guessing its ID.

**For developers:** every function in `Basic_Rag/persistence.py` takes `user_id` and
filters on it (the comment at the top of the file states the rule). Messages have no
`user_id` column; they are reached through their chat (`get_messages` joins `chats`).
IDs are random UUIDs, and malformed IDs return 404 (`parse_id`). Row-level security
is enabled on all tables with no policies (`schema.sql`), so Supabase's public REST
interface cannot read them; the backend connects as the table owner and bypasses it.
Files are stored under `{user_id}/{chat_id}/{document_id}.ext` in a private bucket.
The nine wiki tables follow the same rule more strictly: every row carries both
`chat_id` and `user_id`, and every function in `Basic_Rag/wiki/store.py` filters on
both; a wiki citation can only point to a chunk of the same chat (`chunk_sources`,
`add_claim_sources`). Wiki answers never read another user's wiki
(`tests/test_wiki_answers.py`).

### Rate limiting

There are two kinds of limit, both counted inside the document service:

- **Per address, for everyone, before sign-in:** 30 requests a minute from one
  internet address. This stops floods of requests, even from people who are not
  signed in.
- **Per user, for signed-in work:** 10 questions a minute and 200 a day; uploads plus
  web pages share 20 an hour and 50 a day. Wiki requests that start AI work ("Add to
  the wiki" and choosing a value in a conflict) count towards the upload limit too.

Over a limit, you get the message "Too many requests… Please try again in N
seconds", HTTP code 429, and a `Retry-After` header.

*Protects against:* someone overloading the service, running up AI costs, or using
up the free AI allowance.

**For developers:** `limit_by_address` middleware and `_limit` in `api.py`,
`RateLimiter` in `Basic_Rag/rate_limit.py` (sliding windows in memory, reset on
restart, idle keys pruned every 1,000 hits). The client address comes from
`client_ip()` in `Basic_Rag/client_ip.py`: a vouched-for `X-Client-IP` from the
website, else Cloudflare's `CF-Connecting-IP` / `True-Client-IP`, else the right-most
public `X-Forwarded-For` entry. Health checks from internal addresses are exempt.

### Security headers

The website and the document service attach instructions to every response that
tell the browser how to protect you:

| Header | In plain language | Protects against |
| --- | --- | --- |
| Content-Security-Policy | Only run scripts from this site, and only talk to this site, Supabase and the document service | Injected malicious scripts, data being sent elsewhere |
| Strict-Transport-Security | Always use the encrypted connection | Eavesdropping on an unencrypted connection |
| X-Frame-Options: DENY (and `frame-ancestors 'none'`) | Never show this site inside another site's frame | "Clickjacking": tricking you into clicking hidden buttons |
| X-Content-Type-Options: nosniff | Treat files only as the type they claim to be | Files disguised as scripts |
| Referrer-Policy | Tell other sites only our domain, not the full page address | Leaking page addresses |
| Permissions-Policy (website only) | No camera, microphone or location | Misuse of device features |

**For developers:** pages get a fresh-nonce CSP from `frontend/middleware.js`
(`script-src 'self' 'nonce-…' 'strict-dynamic'`); the other headers come from
`next.config.mjs` `headers()` for all website responses and `SECURITY_HEADERS` in
`Basic_Rag/api.py` for backend responses (which reach the browser through the
forwarder). `poweredByHeader` is off, and the API docs (`/docs`, `/redoc`,
`/openapi.json`) are disabled in production (`_docs_settings`).

### Checking uploads and web pages

- Files are checked by their **contents**, not their name: a "PDF" must really be a
  PDF. Password-protected PDFs, Word files with macros and "zip bombs" (tiny files that
  unpack to huge sizes) are refused (`Basic_Rag/validation.py`).
- Web page addresses that point inside private networks are refused before any
  connection is made, including through redirects (`Basic_Rag/Text_extractors/url_to_text.py`).
  *Protects against:* [SSRF](01-glossary.md#ssrf-server-side-request-forgery).
- Text from documents is marked as untrusted when it is given to the AI, and cannot
  escape its marked section. *Protects against:* [prompt injection](01-glossary.md#prompt-injection).
- Wiki pages are written from document text, so they get extra protection: the AI
  must reply in a fixed JSON shape, pages may not contain web addresses, links, images
  or HTML, known injection phrases make a page fail its checks, and the website shows
  any link or image in AI-written text as plain text. *Protects against:* a document
  planting instructions in the wiki, or a page making your browser contact an outside
  address. See [Safety against injected instructions](06-backend/wiki.md#safety-against-injected-instructions).

### Secrets

Passwords and keys live only in [environment variables](01-glossary.md#environment-variable)
on Render and in a local `.env` file that is never committed (`.gitignore`). The
public health check shows only "ok" or a problem status; details need a secret header.

---

## What happens when things go wrong

### Cold starts (the service was asleep)

On Render's free plan, each service goes to sleep after 15 minutes without visitors
and takes about a minute to wake up. While the document service is waking:

1. The website pings the document service directly, because only a request from a
   browser wakes it (requests forwarded by the website server do not).
2. The `/api` forwarder turns Render's "502 Bad Gateway" page into a clear JSON
   message, `backend_starting`.
3. The website shows "Starting the document service. This can take a few
   minutes..." and retries every 5 seconds for up to 5 minutes.

The first page load can also be slow because the website server itself was asleep;
Render shows its own loading page meanwhile.

**For developers:** `wakeBackend`, `backendIsStarting` and `fetchApiWhileWaking` in
`frontend/app/page.js`; the JSON 503 in `route.js`. Retrying is safe even for
uploads because a sleeping backend never received the request. Network errors are
retried only for GET requests.

### A service is down or slow

| Problem | What you see | Where |
| --- | --- | --- |
| Database unreachable | "The database is not reachable right now. Please try again in a moment." | `Basic_Rag/db.py` |
| File storage unreachable | "File storage is not reachable right now…" (after up to 3 attempts) | `Basic_Rag/storage.py` |
| AI service busy / down / slow | "The AI service is receiving too many requests…", "Could not reach the AI service…", "…took too long…" | `Basic_Rag/llm.py`, `_api_error` |
| Sign-in keys can't be fetched | "Sign-in could not be checked right now…" | `Basic_Rag/auth.py` |
| Unexpected bug | "Something went wrong on the server. Please try again." plus a request ID | `log_requests` in `api.py` |

The AI service is retried up to 3 times by its own library before an error is shown
(`LLM_MAX_RETRIES`).

### A failed upload

Each document shows its own progress. If a step fails, that document stays on screen
marked **Failed:** with the reason (for example "The document could not be read." or
"This PDF has 14 scanned pages; at most 10 can be read."), and the other documents
carry on. Nothing is half-saved: the database records for a document are written in
one step, and if saving fails, the uploaded file is deleted again
(`store_document` in `Basic_Rag/rag.py`).

If your connection drops during an upload, the document service **finishes the work
anyway**; the document appears after you reload.

### A wiki update fails or pauses

Adding a document to the wiki happens after the upload has finished, so a problem
there never affects the document itself: it stays attached and can be asked about.

| Problem | What you see | What happens |
| --- | --- | --- |
| A page the AI wrote fails its checks twice | "Wiki update failed" next to the document, with **Retry**; the reason in the Wiki tab | Nothing from that update is saved; the wiki stays exactly as it was |
| The AI service is down or the database drops | Nothing at first | The job is tried again, up to 3 attempts, then marked failed |
| The daily AI allowance is used up | "Wiki: paused until the daily AI limit resets"; a "Paused" note in the Wiki tab | The job waits, is tried again every 30 minutes, and doesn't count as a failed attempt. Questions keep working |
| The service restarts or falls asleep mid-job | Nothing | At start-up the job is queued again; the notes already taken are reused |
| Taking a deleted document out of the wiki fails | A note in the Wiki tab with **Retry**; its pages still show | Nothing from that removal is saved |

**For developers:** `run_job` in `Basic_Rag/wiki/jobs.py`, `recover_jobs` and
`claim_next_job` in `Basic_Rag/wiki/store.py`; see
[the job queue](06-backend/wiki.md#the-job-queue).

### An interrupted answer

If the answer stream breaks part-way, the half-written answer disappears from the
screen and you see "The answer was interrupted. Please try again." Neither your
question nor the partial answer is saved, so the chat history stays clean: a question
and its answer are only saved together, once the answer is complete
(`add_exchange` in `Basic_Rag/persistence.py`, `receiveStreamedAnswer` in `page.js`).

### Running out of memory

The document service has 512 MB of memory on the free plan. Heavy jobs (embedding,
reading scanned pages) run one at a time, PDF pages are freed as soon as they are
read, and the embedding model is unloaded while OCR runs. The wiki worker loads no
models of its own (it uses the same embedding model, under the same lock). If memory
still ran out,
Render would restart the service, and requests during the restart would see the
cold-start behaviour above.

### Your session expires

If your sign-in can no longer be renewed, the next request is refused with "not
signed in", and the website signs you out and shows "Your session has expired.
Please sign in again." (See [journey 9](03-user-journeys.md#9-session-expiring).)
