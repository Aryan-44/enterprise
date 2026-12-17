# LLM WIKI

A Next.js chat frontend for a document RAG assistant, with a FastAPI backend. Chats,
messages, documents, chunks and embeddings are stored in Postgres with pgvector;
uploaded files are stored in Supabase Storage.

## Setup

1. Install the Python requirements:

   ```powershell
   .venv\Scripts\python.exe -m pip install -r Basic_Rag\requirements.txt
   ```

2. Create a project-root `.env` file (it is gitignored):

   ```env
   groq_api_key=your-groq-api-key
   DATABASE_URL=postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=<service_role key>
   ```

   In Supabase, use the **Session pooler** connection string (the direct connection
   is IPv6-only on the free plan), enable the `vector` extension, and create a
   private Storage bucket named `documents`. The tables are created automatically
   when the API starts (`Basic_Rag/schema.sql`).

   Without `SUPABASE_URL`, files are stored in `data/uploads` on local disk, which is
   fine for development but is wiped on Render.

3. Install the frontend dependencies and create `frontend/.env.local` (gitignored):

   ```powershell
   cd frontend
   npm install
   ```

   ```env
   NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
   NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=<publishable key, sb_publishable_...>
   ```

## Sign-in

Accounts are invite-only, with email and password:

- In Supabase, turn off **Authentication → Sign In / Providers → Allow new users to sign up**.
- Add each person under **Authentication → Users → Add user → Create new user**, with
  **Auto Confirm User** ticked. Without your own email provider, Supabase cannot send
  confirmation or password-reset emails to people outside your team, so reset
  passwords from the same screen.

The browser signs in with Supabase and sends the access token to the API, which
verifies it against the project's public signing keys. Every chat, document,
chunk and search is filtered by the signed-in user; another user's chat answers
"not found". Row-level security is on for all tables, so Supabase's public REST
API cannot read them.

Chats created before sign-in existed have no owner and are hidden. Give them to
an account with:

```powershell
.venv\Scripts\python.exe -m Basic_Rag.assign_chats you@example.com
```

## Limits

- Uploads: PDF or DOCX, 10 MB, checked by content rather than extension. PDFs
  with a password and Word files with macros are rejected, as are PDFs over
  `MAX_PDF_PAGES` pages (60 by default) and documents over `MAX_CHUNKS_PER_DOCUMENT` chunks.
- Scanned PDFs: pages that are only an image (next to no text layer) are read with
  OCR (RapidOCR on ONNX Runtime), one page at a time, and the OCR engine is freed
  after each document. A PDF with more than `MAX_OCR_PAGES` scanned pages (10 by
  default) is refused with a reason, because OCR takes tens of seconds a page on a
  small instance. English text uses PaddleOCR's English model, kept in `Basic_Rag/models/`
  (7.6 MB, see the README there); without it, RapidOCR's bundled model is used.
- Rate limits per user: questions (`RATE_LIMIT_CHAT_PER_MINUTE`,
  `RATE_LIMIT_CHAT_PER_DAY`) and uploads plus web pages
  (`RATE_LIMIT_UPLOADS_PER_HOUR`, `RATE_LIMIT_UPLOADS_PER_DAY`). Counts are kept in
  memory, so they reset when the backend restarts.
- Document text is passed to the model as untrusted data, in delimited blocks the
  model is told never to take instructions from.

### Local Postgres instead of Supabase

```powershell
docker run -d --name pan-rag-pg -e POSTGRES_PASSWORD=localdev -e POSTGRES_DB=pan_rag -p 127.0.0.1:54329:5432 pgvector/pgvector:pg16
```

Then set `DATABASE_URL=postgresql://postgres:localdev@127.0.0.1:54329/pan_rag`.

## How answers are produced

1. **Parsing.** PDFs (pdfplumber), DOCX (python-docx) and web pages are turned into
   headings, paragraphs and Markdown tables. PDF headings are recognised by font size;
   repeated page headers and footers are dropped.
2. **Chunking.** About 1,200 characters with 200 overlapping, never across a heading.
   Tables are split by rows with their header repeated. Each chunk stores its page,
   section path and source URL, and the section path is embedded with it.
3. **Follow-ups.** When a chat has history, a quick low-effort model call rewrites the
   question into a standalone search query ("what about its scoring?" becomes "How does
   the evaluation plan score systems?"). The answer prompt gets the last 6 exchanges.
4. **Search.** Vector search (pgvector) and keyword search (Postgres full-text) each
   return `RAG_CANDIDATES` chunks. When the question names a record ID such as
   ADR-003 or INC-212, the chunks of the section whose own heading names it are added
   as a third, double-weighted signal, because pages that only mention an ID can
   outnumber the section that defines it. They are merged by reciprocal rank fusion and the
   best `RAG_TOP_K` are used, with at least `RAG_MIN_PER_DOCUMENT` from each document
   in the chat so a short document is not crowded out by a long one. `RERANK_ENABLED=true` re-scores the top
   `RERANK_CANDIDATES` with a cross-encoder first (about 70 MB of memory and a few
   seconds per question on a small instance).
5. **Answering.** The model also gets an outline of every document in the chat (title,
   main sections, opening lines), built when the document is added, so it can answer
   questions about the documents themselves, such as how two of them relate. Passages
   are given as numbered, untrusted `<passage>` blocks. It answers only from them, says "I couldn't find this in the attached
   documents" when they don't answer the question, and cites passages as `[n]`. If
   nothing is retrieved, the model is not called.
6. **Citations.** `/api/chat` returns `{answer, citations: [{index, document_id,
   filename, page_or_section, snippet}]}`; citations are saved with each answer and
   shown under it.
7. **Streaming.** With `Accept: text/event-stream`, `/api/chat` streams server-sent
   events instead: `token` events with pieces of the answer, then `done` with the
   final answer and citations (or `error`). Without that header it returns the JSON
   above. Comment lines (`: thinking`) keep the connection open while the model reasons.

The embedding model loads in the background when the server starts. The detailed
`/api/health` response (see Run) reports whether it is loaded and the process's
memory (`rss_mb`, `peak_mb`).

Uploading a file that is already in the chat is refused; the same file in another of
your chats reuses its chunks and embeddings instead of computing them again.

With `Accept: text/event-stream`, `/api/documents` and `/api/urls` report progress
as server-sent events: a `stage` event as each step starts (`fetching` for web pages,
then `parsing`, `embedding`, `saving`), then `done` with the usual
`{document_id, filename}` body, or `error` with a readable `detail`. The website shows
each document's stage and keeps a failed one on screen with its reason. Without that
header both routes return JSON as before.

After changing parsing or chunking, re-process stored documents with:

```powershell
.venv\Scripts\python.exe -m Basic_Rag.reindex
```

## Evaluation

`eval/questions.json` holds 25 questions about the two sample documents in
`Basic_Rag/`, with the facts each answer must contain and the pages (or sections)
where the supporting passage is. Run it against the local database:

```powershell
$env:DATABASE_URL = "postgresql://postgres:localdev@127.0.0.1:54329/pan_rag"
.venv\Scripts\python.exe -m Basic_Rag.evaluate --retrieval-only     # cheap: retrieval only
.venv\Scripts\python.exe -m Basic_Rag.evaluate --label my-change    # full: answers too
.venv\Scripts\python.exe -m Basic_Rag.evaluate --compare eval\results\<earlier>.json
```

It reports retrieval hit rate and MRR, the share of expected facts found in answers,
fully correct answers, follow-up quality, whether unanswerable questions are declined,
and how often answers cite the right page. Results are saved in `eval/results/`.

A full run uses roughly 70,000-100,000 Groq tokens. The free tier allows 200,000 per
day for the whole account, shared with the live site, so prefer `--retrieval-only`
while iterating. `--only follow-ups,unanswerable` runs just those conversations
with the real model (about a quarter of a full run), and `--ids a,b` adds the
conversations with those question IDs. Each answer's token use is reported too.
`eval/model-comparison.md` compares embedding and answer models. `--rescore <file>` re-scores
saved answers after editing the questions, without calling the model.

## Run

Start the API from the project root:

```powershell
.venv\Scripts\python.exe -m uvicorn Basic_Rag.api:app --reload
```

In a second terminal, start Next.js:

```powershell
cd frontend
npm run dev
```

Open http://localhost:3000. The frontend proxies `/api` requests to the API at
`http://127.0.0.1:8000` by default (`frontend/app/api/[...path]/route.js`). Set
`RAG_API_URL` in the frontend environment to use a different API address.

While the backend is asleep or starting on Render, the proxy answers with HTTP 503
and `{"error_code": "backend_starting"}` instead of Render's HTML 502 page. The app
then shows "Starting the document service" and retries; it also pings the backend
directly, because only a request from a browser wakes a sleeping Render service.

`GET /api/health` is public and returns only `{"status": "ok"}`,
`{"status": "degraded"}` (something other than the database is failing) or
`{"status": "unavailable"}` with HTTP 503 (the database is unreachable). `HEAD` gets
the same status code without a body, for uptime monitors. Set
`HEALTH_CHECK_TOKEN` on the backend and send it in an `X-Health-Token` header to also
get each dependency's status, the models and memory use:

```powershell
curl.exe -H "X-Health-Token: <your token>" https://llm-wiki-iub2.onrender.com/api/health
```

The frontend sends security headers on every response (HSTS, `X-Frame-Options: DENY`,
`nosniff`, `Referrer-Policy`) and a Content-Security-Policy with a fresh nonce on each
page (`frontend/middleware.js`), allowing scripts only from the app itself and
connections only to the app, Supabase and the backend.

## Wiki (in progress)

Each chat is becoming a topic wiki: when a document is added, the AI will write and
update linked pages for the chat, and questions will be answered from the wiki first,
with the passage search above as the fallback. Changed facts are kept as superseded,
with when, why and from which source. The design is in
[`docs/design/llm-wiki.md`](docs/design/llm-wiki.md).

Done so far:
- **Phases 1 and 2:** the wiki tables in `Basic_Rag/schema.sql`, the page format and
  its checks in `Basic_Rag/wiki/format.py`, and the scoped queries in
  `Basic_Rag/wiki/store.py`.
- **Phase 3, the wiki agent** (`Basic_Rag/wiki/agent.py`, `jobs.py`, `prompts.py`,
  `schemas.py`). It is off unless `WIKI_ENABLED=true`. When on, every saved document
  queues a wiki job in the same transaction. A background worker runs the jobs one at
  a time, so each chat's documents are added in order, and jobs survive restarts. For
  each document the agent:
  - reads it in parts and takes notes, saved so a retry doesn't read it again
  - plans which pages it changes
  - writes its summary page and each planned page as structured JSON
  - checks every page (links resolve, every statement cites a real chunk) and retries
    a failing page once with the problems listed
  - saves everything in one transaction, or nothing if a page still fails

  Changed facts are superseded or flagged as conflicts, never overwritten. Calls pace
  themselves under `WIKI_TOKENS_PER_MINUTE` and stop for the day at
  `WIKI_DAILY_TOKEN_BUDGET`.
- **Phase 4, deleting a document.** If the wiki used the document, its deletion queues a
  removal job in the same transaction; the job runs whenever the wiki is on. The job:
  - removes the facts only that document supported, and keeps facts that have other
    sources
  - makes facts it replaced or disputed current again, with a "Restored" row in History
  - removes its summary page and any page built only from it
  - has the model rewrite pages that cited it (checked the same way as new pages)
  - turns links to removed pages into plain text
  - deletes its saved notes, and logs the change in the changelog

  Old page versions are kept.
- **Phase 5, answering from the wiki** (`Basic_Rag/wiki/query.py`). With the wiki on and
  pages in the chat, `/api/chat` works in four steps:
  1. A quick model call reads the wiki index and the matching sections, and picks up to
     `WIKI_ANSWER_PAGES` pages. If that call fails, the wiki's own search picks them.
  2. Their sections become the evidence, plus linked pages that also match. For
     questions about change, the History, Conflicts and latest changelog entries come
     first.
  3. If the wiki is not enough, the model replies `NEED_SOURCES`. That word is never
     shown to the user.
  4. In that case the existing passage search answers, with the wiki excerpts alongside.

  Answers carry `answer_source` (`"wiki"`, `"sources"` or `"both"`) and `wiki_pages`, and
  each citation has `kind` (`"wiki"` or `"source"`). A wiki citation also has `wiki_slug`
  and the documents behind it (`sources`). With the wiki off, answers are as before, plus
  `answer_source: "sources"` and `wiki_pages: []`.
- **Phase 6, the Wiki tab** (`frontend/app/wiki/`). When the server has the wiki on
  (`/api/limits` returns `wiki_enabled`), each chat gets Chat and Wiki tabs. The Wiki tab
  shows:
  - the index, grouped by type, with conflict badges
  - pages with working `[[links]]` and "Linked from" lists
  - each page's version history, with the line-by-line changes in each version
  - the changelog and a list of open conflicts
  - an "Add to the wiki" button for documents from before the wiki

  Each document in the chat shows where it is in the wiki ("Updating wiki: writing pages
  2 of 6…", "In wiki", "Wiki update failed" with Retry), refreshed every 10 seconds while
  work is in progress. Answers and wiki pages are rendered as Markdown with
  `react-markdown` and `remark-gfm`; raw HTML, web links and images are shown as plain
  text. A wiki citation under an answer lists the documents behind it and opens its
  page.

- **Phase 7, maintenance and conflicts** (`Basic_Rag/wiki/lint.py`). **Check the wiki** in
  the Wiki tab lists the following, each with a suggested fix:
  - open conflicts
  - broken links
  - facts without a source
  - citations to missing passages
  - pages missing from the index
  - pages nothing links to
  - possible duplicate pages

  The check uses no AI calls and changes nothing. In **Conflicts**, you can choose which
  value is correct, with an optional reason. A background job then makes the chosen fact
  current on every page with the same conflict, and keeps the other in History as "Decided
  by you". It rewrites the pages' text and logs the choice in the changelog.

The wiki routes:

| Route | Returns |
| --- | --- |
| `GET /api/chats/{id}/wiki` | Live pages (slug, title, type, summary, version, open conflicts) and wiki jobs |
| `GET /api/chats/{id}/wiki/pages/{slug}` | A page's Markdown, links, backlinks, key facts (current, superseded, disputed) and versions |
| `GET /api/chats/{id}/wiki/pages/{slug}/versions/{n}?diff_from={m}` | One version, and with `diff_from` a unified diff from version m |
| `GET /api/chats/{id}/wiki/changelog` | What changed in the wiki, newest first |
| `POST /api/chats/{id}/wiki/build` | Queues the chat's documents that have no wiki job yet (chats from before the wiki); returns `{"queued": n}` |
| `POST /api/documents/{id}/wiki/retry` | Queues a failed wiki update (adding or removing the document) again |
| `GET /api/chats/{id}/wiki/lint` | The maintenance report: counts and findings with suggested fixes |
| `POST /api/chats/{id}/wiki/conflicts/resolve` | `{"keep": <fact id>, "note": "..."}`: settles a conflict with the user's choice (in the background) |

With the wiki on, upload responses (and the streamed `done` event) also carry
`"wiki_status": "queued"`.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `groq_api_key` or `GROQ_API_KEY` | | Groq API key |
| `DATABASE_URL` | | Postgres connection string |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | | Supabase Storage for uploaded files |
| `STORAGE_BUCKET` | `documents` | Storage bucket name |
| `HEALTH_CHECK_TOKEN` | | Secret that unlocks the detailed `/api/health` response |
| `RATE_LIMIT_IP_PER_MINUTE` | `30` | Requests per client address per minute, signed in or not, checked before sign-in (0 turns it off) |
| `FRONTEND_PROXY_SECRET` | | Same value on both services; lets the backend count website visitors by their own address |
| `ENV` | `production` on Render, else `development` | `production` turns off `/docs`, `/redoc` and `/openapi.json` |
| `MAX_DOCUMENTS_PER_CHAT` | `5` | Documents and web pages per chat |
| `MAX_UPLOAD_MB` | `10` | Largest upload. Above 10, set it on the frontend service too |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | For comparisons only; another model needs a matching vector column and a re-index |
| `LLM_MODEL` | `openai/gpt-oss-20b` | Groq model |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | `60`, `3` | AI service timeout and retries |
| `LLM_MAX_COMPLETION_TOKENS` | `8192` | Output budget, including the model's reasoning |
| `LLM_REASONING_EFFORT` | model default | `low`, `medium` or `high` |
| `RAG_TOP_K`, `RAG_MIN_SIMILARITY` | `8`, `0.25` | Chunks sent to the model, and the similarity cut-off |
| `RAG_CANDIDATES` | `20` | Candidates from each of vector and keyword search |
| `RAG_MIN_PER_DOCUMENT` | `2` | Passages reserved for each document in a chat |
| `RERANK_ENABLED`, `RERANK_CANDIDATES`, `RERANK_MODEL` | `false`, `12`, `Xenova/ms-marco-MiniLM-L-6-v2` | Cross-encoder reranking |
| `MAX_PDF_PAGES`, `MAX_CHUNKS_PER_DOCUMENT` | `60`, `400` | Upload size limits |
| `MAX_OCR_PAGES` | `10` | Scanned pages read with OCR per PDF |
| `WIKI_ENABLED` | `false` | Turns on the wiki agent; off = no wiki work is queued or run |
| `WIKI_LLM_MODEL` | `openai/gpt-oss-120b` | Model that writes wiki pages (answers keep using `LLM_MODEL`); see `eval/wiki-model-comparison.md` |
| `WIKI_TOKENS_PER_MINUTE`, `WIKI_DAILY_TOKEN_BUDGET` | `4000`, `120000` | Pacing of wiki work, kept below the provider's limits so questions keep working |
| `WIKI_MAX_PAGES_PER_SOURCE` | `6` | Pages created or updated per document, besides its summary page |
| `WIKI_PART_TOKENS` | `3000` | Size of the parts a document is read in |
| `WIKI_JOB_ATTEMPTS` | `3` | Tries before an interrupted or failing wiki job is marked failed |
| `WIKI_PAGE_SELECTION` | `model` | How answers choose wiki pages: `model` (reads the index) or `search` (the wiki's search alone, no extra model call) |
| `WIKI_ANSWER_PAGES`, `WIKI_CONTEXT_TOKENS`, `WIKI_LINK_HOPS` | `4`, `2500`, `1` | Pages an answer reads, how much of their text, and how many links it follows |
| `WIKI_MAX_PAGE_WORDS` | `1200` | Wiki pages longer than this are split into sub-pages |
| `WIKI_INDEX_MAX_ENTRIES` | `80` | With more pages, the wiki index becomes one index per page type |
| `RATE_LIMIT_*` | see Limits | Per-user rate limits |
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | | Frontend sign-in (public values) |
| `LOG_LEVEL` | `INFO` | Logs are JSON lines with a request ID per request |

## Tests

Database tests need a throwaway Postgres database (it is wiped between tests):

```powershell
docker exec pan-rag-pg psql -U postgres -c "CREATE DATABASE pan_rag_test;"
$env:TEST_DATABASE_URL = "postgresql://postgres:localdev@127.0.0.1:54329/pan_rag_test"
.venv\Scripts\python.exe -m pytest tests
```

Without `TEST_DATABASE_URL`, the database and API tests are skipped.

What the tests cover, besides parsing, prompts and citations:

| Area | Where |
| --- | --- |
| Follow-ups ("what about the second one?") searched as a standalone question | `test_api.py`, `test_rag.py` |
| Hybrid search, record-ID sections, reranking on/off, `RAG_TOP_K` | `test_rag.py`, `test_persistence.py`, `test_api.py` |
| Web pages: internal addresses, redirects to them, redirect loops, timeouts, slow drips, size limits, compression bombs (against a real local server) | `test_url_fetching.py`, `test_url_validation.py` |
| Rate limits on `/api/chat`, `/api/documents` and `/api/urls`, per minute, hour and day | `test_api.py`, `test_rate_limit.py` |
| Cross-user isolation with guessed, malformed and real IDs of another user | `test_api.py`, `test_persistence.py` |
| "Not in the documents" answers, with and without streaming | `test_api.py`, `test_rag.py` |

What the real model says is checked by the evaluation above, not by the tests.

## Migrating data from the old SQLite storage

```powershell
.venv\Scripts\python.exe -m Basic_Rag.migrate_sqlite
```

Copies chats, messages and documents from `data/rag.sqlite3` and `data/uploads`
into `DATABASE_URL` and file storage, re-embedding each document. It is safe to
re-run.

## Terminal chat

```powershell
.venv\Scripts\python.exe -m Basic_Rag.main
```

Uses the default document set as `DEFAULT_DOCUMENT_PATH` in `Basic_Rag/main.py`.
