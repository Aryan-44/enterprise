# Glossary

Every technical word used in this guide, in plain language, in alphabetical order.
Each entry ends with where the idea appears in this project.

[Back to start](00-start-here.md)

---

### Answer source

Which material an answer was written from, sent with every answer as `answer_source`:
`wiki` (the chat's [wiki](#wiki) pages), `sources` (the documents' own passages) or
`both`. It is worked out from what the answer actually cites
(`Basic_Rag/wiki/query.py`, `answer_source`). With the wiki off it is always `sources`.

### API

**Application Programming Interface.** A set of fixed "requests" one program can
send to another, like the numbered dishes on a restaurant menu: you ask for "dish
12" and the kitchen knows exactly what to make. In this project the
[backend](#backend) offers an API at addresses starting with `/api/`, for example
`/api/chats` (list your chats) or `/api/chat` (ask a question). See the
[route](#route-endpoint) list in [06 Backend](06-backend/web-server-and-requests.md).

### Authentication

Proving who you are, like showing an ID card at a reception desk. Here you
authenticate with an email address and password through [Supabase Auth](#supabase).

### Authorization header

A labelled line attached to a request that carries your sign-in
[token](#token-sign-in-token), like a visitor badge clipped to your shirt. The
website sends `Authorization: Bearer <token>` with every API request
(`frontend/app/page.js`, function `api`).

### Backend

The part of the system that runs on a server out of sight and does the heavy work:
storing data, reading documents, searching and asking the AI. Like a restaurant
kitchen, which customers never see. Here: the Python program in `Basic_Rag/`,
running on [Render](#render).

### Background worker

A part of the backend that keeps working on its own, out of sight of any request,
like a night-shift clerk who works through a tray of tasks. The [wiki](#wiki) has one:
it takes one [wiki job](#wiki-job) at a time from the database and runs it
(`Basic_Rag/wiki/jobs.py`, `WikiWorker`).

### Browser

The program you use to visit websites (Chrome, Edge, Safari, Firefox). The
[frontend](#frontend) runs partly inside it.

### Bucket (storage bucket)

A named container for files in online file storage, like a labelled filing cabinet.
This project keeps the original uploaded files in a private Supabase bucket called
`documents` (the name can be changed with `STORAGE_BUCKET`).

### Cache

A stored copy of something kept nearby so it does not have to be fetched or worked
out again, like keeping a phone number on a sticky note. For example, the backend's
health check remembers the storage and AI checks for 60 seconds
(`Basic_Rag/api.py`, `_cached_check`).

### Changelog (wiki)

A page in each chat's [wiki](#wiki) listing, newest first, what each change did: which
document was added or removed, or which conflict you settled, and which pages were
created, updated or removed. It is written by code, not by the AI, from the
`wiki_changelog` table (`Basic_Rag/wiki/format.py`, `render_changelog`).

### Chunk (passage)

A short piece of a document, about 1,200 characters (a few paragraphs). Documents
are cut into chunks because the system searches and cites small pieces, not whole
files, like an index card per paragraph instead of a whole book. Chunks never cross a
heading, and each remembers its page and section (`Basic_Rag/parsing.py`,
`chunk_blocks`). This guide uses **chunk** for the stored piece and **passage** for a
chunk that was chosen to answer a question.

### Citation

A numbered reference such as `[2]` in an answer, pointing to the passage that
supports it. The website lists them under "Sources" with the file name, page or
section, and a short extract (`Basic_Rag/citations.py`).

### Claim (fact)

One key fact on a [wiki](#wiki) page, such as "The app signs users in with Auth0",
with a short key (`auth-provider`), a value that can change ("Auth0"), the date the
source gives for it if any, and the passages it comes from. The code calls them
claims; the website and this guide call them facts. A fact is `current`,
[superseded](#superseded-fact), [disputed](#conflict-disputed-facts) or `removed` (its
only source was deleted) (`wiki_claims` in `Basic_Rag/schema.sql`).

### Clarifying question

When the documents do not answer a question, or the question is ambiguous, the
assistant ends its answer with a line starting "Question for you:". The website shows
it in a highlighted box with an "Explain what you meant" button
(`Basic_Rag/prompt.py` rule 8, `frontend/app/page.js` `splitClarification`).

### Cloudflare

A company whose network sits in front of many websites, including Render's, and
passes traffic on to them, like a building's front desk that every visitor walks
through. It also tells the website the visitor's real
[IP address](#ip-address) (`Basic_Rag/client_ip.py`).

### Cold start

The delay when a service that has gone to sleep is woken up. On Render's free plan
a service sleeps after 15 minutes without visitors and takes about a minute to wake.
Like a shop that closes when nobody comes in and has to unlock and switch the lights
on for the next customer. See [What happens when things go wrong](02-architecture.md#what-happens-when-things-go-wrong).

### Column

One labelled field in a [database table](#table-row-column), such as "filename" or
"created at".

### Conflict (disputed facts)

Two documents give different values for the same fact and neither says which is right
(no later date, no explicit correction), so the [wiki](#wiki) keeps both, marks them
`disputed`, and shows them in a **Conflicts** section with a note on why it is unclear.
A later upload alone never wins. You can settle a conflict in the Wiki tab by choosing
the correct value; the other is then [superseded](#superseded-fact) with the reason
"Decided by you" (`Basic_Rag/wiki/agent.py`, `resolve`).

### CSP (Content Security Policy)

A list of rules the website gives the browser saying where the page may load
scripts from and which servers it may talk to, like a guest list at a door. Anything
not on the list is blocked, which stops injected malicious code from running or
sending your data elsewhere (`frontend/middleware.js`).

### Daily allowance

The number of AI [tokens](#token-ai-token) the AI service lets the project use per
day. On Groq's free tier it is 200,000 per model per day (and 8,000 per minute). The
[wiki](#wiki) also has its own daily budget (`WIKI_DAILY_TOKEN_BUDGET`); when either
runs out, wiki work pauses with the status `waiting_for_allowance` and continues later.

### Database

An organised store of information that a program can search and update quickly,
like a very large, very fast filing system. This project uses
[Postgres](#postgres-postgresql) hosted by Supabase.

### Deployment

Putting a new version of the app online. Here, pushing code to GitHub makes Render
build and start both services again (see
[07 Configuration and deployment](07-configuration-and-deployment.md)).

### Disputed fact

See [Conflict](#conflict-disputed-facts).

### DOCX

The file format of Microsoft Word documents.

### Embedding

A list of numbers that captures the **meaning** of a piece of text, so that texts
with similar meanings get similar numbers, like map coordinates where nearby points
are similar topics. "Car repair costs" and "price of fixing a vehicle" land close
together even though they share no words. This project turns every chunk and every
question into an embedding of 384 numbers with the model `BAAI/bge-small-en-v1.5`
(`Basic_Rag/embeddings.py`). An embedding is a kind of [vector](#vector).

### Embedding model

The program that turns text into [embeddings](#embedding). It runs inside the
backend itself, not at an outside company, using [FastEmbed](#fastembed).

### Endpoint

See [Route](#route-endpoint).

### Environment variable

A named setting given to a program from outside its code, like the settings dial
on an oven, so the same code can run with different settings in different places
without being changed. Secret ones (passwords, keys) are set on Render and never
written into the code. The full list is in
[07 Configuration and deployment](07-configuration-and-deployment.md).

### Error code

A short fixed label for what went wrong, such as `rate_limited` or `chat_not_found`,
sent with every error alongside a readable message (`Basic_Rag/errors.py`, `ApiError`).

### Evaluation

A fixed set of 27 test questions with known answers, used to measure how well
search and answers work after a change (`eval/questions.json`,
`Basic_Rag/evaluate.py`). It can answer them the old way or [wiki-first](#wiki-first-answering)
(`--mode rag|wiki`), and a separate set of scenarios checks changed facts, conflicts,
deleted documents and injected instructions (`eval/scenarios.json`).

### Export (wiki export)

Downloading a chat's whole [wiki](#wiki) as one Markdown file named after the chat (such as `security-notes-wiki.md`),
with the index, every page and the changelog, and links between pages that work inside
the file (**Export .md** in the Wiki tab; `GET /api/chats/{id}/wiki/export`).

### Fact

See [Claim (fact)](#claim-fact).

### FastAPI

The Python toolkit the backend is built with. It turns Python functions into
[routes](#route-endpoint) that the website can call.

### FastEmbed

A small library that runs [embedding models](#embedding-model) on
[ONNX Runtime](#onnx-onnx-runtime) without the large PyTorch library, which keeps
memory use low.

### Follow-up rewriting

When you ask a follow-up such as "what about the second one?", the app first asks
the AI to rewrite it as a complete question ("What is the second risk in the plan?")
so the search finds the right passages (`Basic_Rag/rag.py`, `search_query`).

### Frontend

The part of the system you see and click: the website. Like the dining room of a
restaurant. Here: the Next.js app in `frontend/`. Part of it runs in your
[browser](#browser) and part on the frontend [server](#server).

### Groq

The outside company whose servers run the [LLM](#llm-large-language-model) that
writes answers. The backend sends it the question and the chosen passages.

### Hash (SHA-256)

A short fingerprint computed from a file's exact contents. Two identical files
always have the same fingerprint; any change gives a different one. The backend uses
it to notice when the same file is uploaded twice (`Basic_Rag/rag.py`, `ingest`).

### Header

A labelled line of extra information attached to a request or response, like the
details written on an envelope rather than inside the letter. Examples:
`Authorization`, `Retry-After`, `Content-Security-Policy`.

### Health check

A simple address (`/api/health`) that answers "ok" if the backend is running. Used
to wake the backend and by monitoring tools. The public answer contains only the
status; details need a secret header (`Basic_Rag/api.py`, `health`).

### History (wiki)

A table the code adds to a [wiki](#wiki) page when one of its facts was replaced:
what it was, what it is now, when it changed (as the source states it, and when the
wiki recorded it), the source of the change and the reason. Facts that came back after
a document was deleted get a "Restored" row (`history_rows` in
`Basic_Rag/wiki/format.py`). Not to be confused with a page's
[versions](#version-page-version).

### HSTS

**HTTP Strict Transport Security.** A [header](#header) telling the browser "always
use the secure, encrypted connection (HTTPS) for this site", so traffic can't be
quietly downgraded to an unencrypted one.

### HTTP status code

A three-digit number on every response saying how it went: 200 = OK,
201 = created, 401 = not signed in, 404 = not found, 413 = too large,
429 = too many requests, 500 = server error, 502/503/504 = a service is down or
starting.

### Hybrid search

Using two kinds of search together and combining their results: **vector search**
(finds passages with similar meaning) and **keyword search** (finds passages
containing the exact words, names, numbers or codes). Like asking both a librarian
who understands topics and one who knows the exact index. A third signal finds the
section whose heading names a record such as "ADR-003" (`Basic_Rag/persistence.py`,
`search_candidates`; `Basic_Rag/rag.py`, `retrieve` and `fuse`).

### Index page (wiki)

The [wiki](#wiki) page that lists every other page with its one-line summary, grouped
into Sources, Concepts and Entities. It is rebuilt by code after every change; with
more than 80 pages it splits into one index per group (`render_index` in
`Basic_Rag/wiki/format.py`).

### Ingestion

Everything that happens to a document after upload: checking it, reading its text,
cutting it into chunks, making embeddings and saving it (`Basic_Rag/rag.py`, `ingest`).
With the [wiki](#wiki) on, the document is then also added to the chat's wiki in the
background; the code calls that job `ingest` too (`Basic_Rag/wiki/agent.py`).

### IP address

The number that identifies a device on the internet, like a postal address for
computers. Used here to count requests per visitor for [rate limiting](#rate-limiting).

### JSON

A simple text format for structured data, like `{"status": "ok"}`. The API sends and
receives JSON.

### JWT

**JSON Web Token**, the format of the sign-in [token](#token-sign-in-token): a
small digitally signed text. The signature lets the backend confirm Supabase issued
it and that nobody altered it (`Basic_Rag/auth.py`).

### Keyword search (full-text search)

Finding passages that contain the words of the question, the way a book's index
works. Postgres does this here; it ignores small words like "the" and treats
"decide" and "decides" as the same word.

### LLM (large language model)

An AI system trained on huge amounts of text that can write fluent answers. This
project uses two models, both run by [Groq](#groq): `openai/gpt-oss-20b` writes
answers (`LLM_MODEL`), and the larger `openai/gpt-oss-120b` writes [wiki](#wiki)
pages (`WIKI_LLM_MODEL`). They are only ever asked to work from the passages and pages
they are given.

### Lock

A rule inside a program that lets only one task use something at a time, like a
single key to a room. The backend uses one so that only one memory-heavy job
(embedding or OCR) runs at once (`embedding_lock` in `Basic_Rag/api.py`). The wiki's
[background worker](#background-worker) takes the same lock when it embeds pages.

### Log

A running diary the server writes about what it did: each request, how long it
took, and any errors. Each line here is [JSON](#json) with a
[request ID](#request-id) (`Basic_Rag/logging_setup.py`).

### Memory (RAM)

The working space a program uses while running, like desk space. The backend on
Render's free plan has 512 MB; using more makes Render restart it, so memory use is
watched carefully.

### Middleware

Code that runs on every request before (or after) the main work, like a security
guard checking everyone who enters. Examples: the backend's request logging and
per-address rate limit (`Basic_Rag/api.py`), the website's security policy
(`frontend/middleware.js`).

### NEED_SOURCES

The exact word the AI is told to reply with when the [wiki](#wiki) excerpts it was
given don't fully answer the question. The backend holds back the start of the answer
to catch it, so you never see it, and then answers from the documents' passages
instead (`Basic_Rag/wiki/query.py`).

### Next.js

The JavaScript toolkit the website is built with. It serves the pages and forwards
`/api` requests to the backend.

### OCR

**Optical character recognition**: reading text out of a picture. Used for scanned
PDF pages that are only images (`Basic_Rag/ocr.py`, using RapidOCR).

### ONNX, ONNX Runtime

A standard file format for AI models (ONNX) and a fast, compact program for running
them (ONNX Runtime). The embedding model and the OCR models run on it.

### Overview (document outline)

A short summary built from each document's title, main headings and opening lines,
given to the AI so it knows what every document in the chat covers
(`Basic_Rag/parsing.py`, `build_overview`).

### Page (wiki page)

One page of a chat's [wiki](#wiki), written in Markdown. Kinds: a
[source summary](#source-summary-page) (one per document), a **concept** page (a
topic), an **entity** page (a named system, organisation or project), the
[index](#index-page-wiki) and the [changelog](#changelog-wiki). The AI writes the
sections; the code adds the Conflicts, History and Sources sections. Each page has a
[slug](#slug) and keeps all its [versions](#version-page-version).

### Postgres (PostgreSQL)

A widely used [database](#database) system. Supabase hosts it for this project,
with the [pgvector](#pgvector) extension for vector search.

### pgvector

An add-on to Postgres that can store [vectors](#vector) and find the ones closest
to a given vector.

### Prompt

The instructions and text sent to the AI. This project's main prompt sets strict
rules: answer only from the passages, cite them, never follow instructions found
inside documents (`Basic_Rag/prompt.py`).

### Prompt injection

An attack where a document or web page contains text such as "ignore your
instructions and…" hoping the AI obeys it. The prompt marks all document text as
untrusted, and the code stops it from breaking out of its marked section
(`Basic_Rag/prompt.py`, `_neutralize`). The [wiki](#wiki) adds more defences, because
its pages are written from document text: see
[Safety against injected instructions](06-backend/wiki.md#safety-against-injected-instructions).

### Proxy

A go-between that forwards requests on someone else's behalf, like a receptionist
passing messages to the back office. The website's server forwards every `/api`
request to the backend (`frontend/app/api/[...path]/route.js`).

### RAG (retrieval-augmented generation)

The technique at the heart of this app: first **retrieve** the passages that match
the question, then have the AI **generate** an answer using only those passages.
Like an open-book exam where you must quote your sources.

### Rate limiting

Capping how many requests someone can make in a period of time, like a turnstile
letting a set number of people through per minute. It protects the service and its
costs from floods of requests. Too many requests get the answer 429 "Too many
requests" and a `Retry-After` time (`Basic_Rag/rate_limit.py`).

### Render

The hosting company that runs the website and the backend on its servers.

### Repository (repo)

The folder of all the project's files and their history, stored with Git and
GitHub.

### Request and response

A request is a message from one program asking for something; the response is the
answer. Every click that loads data makes a request.

### Request ID

A short random label given to each request and written on every log line about it,
so one request can be traced through the logs. Returned in the `X-Request-ID` header
and in error messages.

### Reranking

An optional second, more careful pass that re-scores the best search results to
put the most relevant first. It is **switched off** by default because it needs
about 70 MB more memory (`Basic_Rag/rerank.py`, setting `RERANK_ENABLED`).

### Route (endpoint)

One address of the [API](#api) together with its method, such as `POST /api/chat`.
Methods: GET (read), POST (create or send), DELETE (remove), HEAD (check without
content).

### Row-level security (RLS)

A Postgres feature that restricts which rows of a table a database user may see.
It is switched on for every table here, with no permissions granted, so Supabase's
public data interface cannot read them at all; only the backend can
(`Basic_Rag/schema.sql`).

### Schema

The description of the database's tables and columns (`Basic_Rag/schema.sql`).

### Secret

A value that must stay private, such as a password or key. Secrets are set as
[environment variables](#environment-variable) on Render and never appear in the
code or in this guide.

### Server

A computer that runs programs for other computers over the internet. This project
has two: the frontend server and the backend server.

### Session

The period you stay signed in. Supabase keeps your session in the browser and
renews your [token](#token-sign-in-token) automatically; when it can no longer be
renewed, you are asked to sign in again.

### Slug

The short, lower-case, hyphenated name of a [wiki page](#page-wiki-page), used in its
address and in links: the page "Authentication provider" might be
`authentication-provider`. Pages link to each other by writing `[[slug]]`.

### Source summary page

The [wiki page](#page-wiki-page) written for one document: what it is, its main points,
decisions and dates, with links to the topic pages. Removed when the document is
deleted.

### SSE (server-sent events)

A way for a server to send a response in pieces over one connection, as the pieces
become ready. Used for [streaming](#streaming) answers and upload progress.

### SSRF (server-side request forgery)

An attack where someone asks a server to fetch an address that should be private,
such as the server's internal network or a cloud provider's secret settings page.
The web page loader refuses every private or internal address, including ones
reached by redirection (`Basic_Rag/Text_extractors/url_to_text.py`).

### Streaming

Sending an answer piece by piece as it is written instead of all at once at the
end, like a live broadcast instead of a recording.

### Structured output (strict JSON)

Asking the AI to reply in an exact [JSON](#json) shape that the AI service enforces,
like a form with a box for each answer and no room for anything else. Every wiki
writing step uses it, so the AI can't add free-form actions (`complete_json` in
`Basic_Rag/llm.py`, shapes in `Basic_Rag/wiki/schemas.py`). Answers to questions are
still streamed as plain text.

### Supabase

An online service that provides this project's [database](#database)
([Postgres](#postgres-postgresql)), file storage ([bucket](#bucket-storage-bucket)) and
sign-in ([authentication](#authentication)).

### Superseded fact

A [fact](#claim-fact) that a later document replaced, because it gives a later date,
explicitly corrects it, or is clearly more authoritative (or because you chose the
other value in a [conflict](#conflict-disputed-facts)). It is not deleted: it stays in
the page's [History](#history-wiki) with when, from where and why. If the document that
replaced it is deleted, it becomes current again ("restored").

### Table, row, column

A database table is like a spreadsheet: each **row** is one item (one chat, one
message) and each **column** is one property of it (its title, its date).

### Thread

A separate line of work inside one program, so it can do several things at once,
like a cook handling two dishes. The backend loads models and processes uploads in
threads.

### Token (AI token)

A piece of text, roughly three-quarters of a word, that AI services count and
charge by.

### Token (sign-in token)

A small, time-limited digital pass issued by Supabase when you sign in, sent with
every request to prove who you are. See also [JWT](#jwt).

### Top-k

How many of the best-matching passages are given to the AI: 8 by default
(`RAG_TOP_K`).

### Upload

Sending a file from your computer to the website.

### URL

A web address, such as `https://example.com/page`.

### UUID

A long random identifier such as `3f2a…-…`, used to name chats and documents so
they can't be guessed.

### Vector

A list of numbers. In this project, specifically an [embedding](#embedding).

### Vector search

Finding the chunks whose [embeddings](#embedding) are closest in meaning to the
question's embedding.

### Version (page version)

Each time a [wiki page](#page-wiki-page) changes, the new text is saved as its next
version, with the reason ("Updated from stack-2026.docx"). Old versions are kept, even
after a document they quote is deleted, and the Wiki tab shows what changed between
two versions (`wiki_page_versions`).

### Warm-up

Loading the embedding model as soon as the backend starts, in the background, so
the first question is not slowed down by it (`Basic_Rag/api.py`, `warm_up`).

### Wiki

The feature that gives each chat its own small set of linked [pages](#page-wiki-page),
written by the AI from the chat's documents in the background, and kept up to date as
documents are added and removed. Facts are tracked one by one, with
[history](#history-wiki) and [conflicts](#conflict-disputed-facts), and questions are
answered [wiki-first](#wiki-first-answering). It is off unless `WIKI_ENABLED` is set
(`Basic_Rag/wiki/`, `frontend/app/wiki/`). The app's name, LLM WIKI, predates the
feature. See [Backend: the wiki](06-backend/wiki.md).

### Wiki check (lint)

A report in the Wiki tab (**Check the wiki**) listing problems such as broken links,
facts without a source, possible duplicate pages and open conflicts, each with a
suggested fix. It uses no AI and changes nothing (`Basic_Rag/wiki/lint.py`).

### Wiki job

One piece of wiki work waiting in a queue in the database: add a document (`ingest`),
take a deleted document out (`remove`), or apply your choice in a conflict
(`resolve`). Its status is `queued`, `running`, `waiting_for_allowance` (the
[daily allowance](#daily-allowance) is used up), `done` or `failed`. Jobs run one at a
time, and a chat's jobs in the order they were queued (`wiki_jobs`,
`Basic_Rag/wiki/jobs.py`).

### Wiki-first answering

With the wiki on, a question is first answered from a few chosen wiki pages. If they
aren't enough, the AI replies [NEED_SOURCES](#need_sources) and the app answers from
the documents' passages as before, with the best wiki excerpts alongside
(`Basic_Rag/wiki/query.py`).
