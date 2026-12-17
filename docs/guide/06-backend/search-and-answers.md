# Backend: search and answers

The files in `Basic_Rag/` that run the document pipeline: turning text into
embeddings, finding the right passages, asking the AI and attaching sources.

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[web server](web-server-and-requests.md) · [reading documents](reading-documents.md) ·
[storing data](storing-data.md) · [the wiki](wiki.md)

With the wiki on, questions in a chat that has wiki pages are answered from the wiki
first, and this page's passage search becomes the fallback; see
[The wiki-first path](#the-wiki-first-path) below.

---

## rag.py

**Location:** `Basic_Rag/rag.py` (363 lines)

**In one sentence:** the pipeline at the heart of the app: it adds documents (check,
read, embed, save) and answers questions (rewrite, search, ask the AI, cite).

**Analogy:** the head chef who runs every order through the kitchen in the right
order: prep, cook, plate, and check the dish against the order before it goes out.

**Why it exists:** it joins all the specialised modules into the two jobs the app
does. The website, the evaluation and the maintenance scripts all use it, so they
behave the same.

**Receives:** document bytes with a way to parse them; or a question, the chat
history and the user. **Gives back:** the saved document's ID and name; or an answer
with citations (all at once, or as a stream of pieces).

**Talks to:**

```mermaid
flowchart LR
    api[api.py] --> rag[rag.py]
    rag --> parsing[parsing.py + main.py]
    rag --> ocr[ocr.py]
    rag --> emb[embeddings.py]
    rag --> rr[rerank.py]
    rag --> pers[persistence.py]
    rag --> st[storage.py]
    rag --> llm[llm.py + prompt.py]
    rag --> cit[citations.py]
```

**Data:** writes `documents` and `chunks` and the storage bucket when adding a
document; reads `chunks` and `documents` when answering; sends text to Groq.

### For developers

Adding documents:

| Function | What it does |
| --- | --- |
| `parse_file(data, extension, filename, ocr)` | Writes the upload to a temporary folder, runs `load_chunks`, turns parse errors into "The document could not be read." |
| `delete_files(storage, paths)` | Deletes stored files; failures are only logged (the database rows are already gone) |
| `too_many_documents()` | The "maximum of N attached documents" error |
| `ocr_reader(embedding_lock, progress)` | Returns the function `parse_pdf` calls for scanned pages: refuses more than `MAX_OCR_PAGES`, reports `ocr` progress, takes the embedding lock, unloads the embedding model, runs `ocr.read_pages` |
| `ingest(...)` | Duplicate check by SHA-256: same chat → 409 `already_attached`; another of your chats → copy its chunks. Otherwise reports `parsing`, calls `parse(ocr_reader(...))`, then `store_document` |
| `store_document(...)` | Refuses empty and over-long documents, sets each chunk's source name, reports `embedding`, embeds under the lock, reports `saving`, uploads the file to `{user_id}/{chat_id}/{document_id}{ext}`, builds the outline, saves in one transaction (`add_document`, with `queue_wiki=WIKI_ENABLED` so the wiki job is queued in the same transaction), and deletes the file again if saving fails. With the wiki on, the result has `wiki_status: "queued"` |

Answering:

| Function | What it does |
| --- | --- |
| `IDENTIFIER`, `identifiers(query)` | Finds record codes such as `ADR-003`, `INC-212`, `FP-14` in a question |
| `_HYPHENS` | Turns look-alike dashes the AI sometimes writes (e.g. `ADR‑003`) into ordinary hyphens |
| `FUSION_WEIGHTS`, `fuse(candidates)` | Reciprocal rank fusion: score = sum of weight ÷ (60 + rank) over vector, keyword and section ranks; section matches count double |
| `document_overviews(user_id, chat_id)` | Each document's outline, building and saving any missing ones from stored chunks |
| `balance(ranked, limit, per_document)` | The best `limit` passages, keeping at least `per_document` from each document, in rank order |
| `retrieve(...)` | Normalise dashes → embed the question (under the lock) → `search_candidates` (20 per search, 2 per document, section matches) → drop weak matches (similarity < 0.25 with no keyword or section match) → fuse → optional rerank of the top 12 → balance to the top 8 |
| `NOT_FOUND_ANSWER` | The fixed "I couldn't find this…" answer with a "Question for you:" line |
| `search_query(llm, question, history)` | Rewrites a follow-up as a standalone question (last 6 messages, low reasoning effort, up to 1,024 tokens); falls back to the original if the call fails or the result is empty or longer than 500 characters |
| `find_passages(...)` | `search_query` + `retrieve`, and logs how many passages were found |
| `answer_question(...)` | The non-streamed answer: returns `NOT_FOUND_ANSWER` without calling the AI when nothing was found; otherwise AI → citations → clarifying-question flag |
| `stream_answer(...)` | The streamed answer: yields `token`, `heartbeat` (while the AI is reasoning) and finally `done` with answer, citations and `needs_clarification` |

`search_query`, `retrieve`, `document_overviews` and `NOT_FOUND_ANSWER` are also used by
the wiki's question flow (`Basic_Rag/wiki/query.py`).

Surprising or fragile:

- Document loading (`load_chunks`) lives in `main.py`, the old command-line script,
  so the web service depends on that module.
- The embedding lock is shared by embedding, reranking and OCR. A long OCR job makes
  every question wait.
- Weights and thresholds (60, 2.0, 0.25, 20, 8, 2) were tuned on the evaluation set
  in `eval/`; changing them should be re-measured with `Basic_Rag/evaluate.py`.

---

## embeddings.py

**Location:** `Basic_Rag/embeddings.py` (89 lines)

**In one sentence:** turns chunks and questions into
[embeddings](../01-glossary.md#embedding) with a small model running inside the
service.

**Analogy:** a translator who turns every passage into map coordinates, so passages
about the same topic end up near each other.

**Why it exists:** vector search needs every chunk and every question as numbers.

**Receives:** chunks or a question. **Gives back:** arrays of 384 numbers each.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> emb[embeddings.py]
    api[api.py warm_up] --> emb
    emb --> fe[FastEmbed: BAAI/bge-small-en-v1.5]
    emb --> m[metrics.py]
```

**Data:** none stored. The model files are downloaded on first use. **Not certain:**
where FastEmbed caches them on Render; the code doesn't set a cache location.

### For developers

| Part | What it does |
| --- | --- |
| `MODEL_NAME`, `EMBEDDING_DIMENSIONS` | From `EMBEDDING_MODEL` (default `BAAI/bge-small-en-v1.5`, 384 numbers). The database column is fixed at 384, so other models are for comparisons only |
| `_load_model` | FastEmbed `TextEmbedding` with one thread on CPU; retried 3 times because the first load downloads files |
| `load_model`, `unload_model`, `is_loaded` | Load now (warm-up), free the model (during OCR), report status |
| `get_embeddings(chunks)` | Embeds `embedding_text(chunk)` (heading + text), one at a time |
| `question_embedding(question)` | Embeds a question with FastEmbed's query mode |

---

## rerank.py

**Location:** `Basic_Rag/rerank.py` (61 lines)

**In one sentence:** an optional second opinion that re-scores the best search
results more carefully; switched off by default.

**Analogy:** a senior editor who re-reads the shortlist and reorders it by how well
each item really answers the question.

**Why it exists:** it can improve ranking, but it costs about 70 MB of memory and a
few seconds per question (comment in `config.py`), so it is off unless
`RERANK_ENABLED` is set.

**Receives:** the question and up to 12 passages. **Gives back:** one relevance score
per passage.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py retrieve] -->|only if enabled| rr[rerank.py]
    rr --> ce[FastEmbed cross-encoder<br/>Xenova/ms-marco-MiniLM-L-6-v2]
```

**Data:** none.

### For developers

Same lazy-loading pattern as `embeddings.py` (`_get_model`, `load_model`,
`is_loaded`); `score(query, texts)` calls the cross-encoder's `rerank` with batches
of 4. Error code `rerank_unavailable` if the model can't load. Tested only with a
stand-in model (`tests/test_rag.py`).

---

## llm.py

**Location:** `Basic_Rag/llm.py` (203 lines)

**In one sentence:** sends messages to the AI service (Groq) and returns its reply,
either all at once or piece by piece, turning every failure into a clear message.

**Analogy:** the kitchen's phone to the specialist chef: it places the order, waits,
relays the dish, and if the line is busy says so plainly.

**Why it exists:** keeps all AI-service details (model, timeouts, retries, error
handling, token counting) in one place.

**Receives:** a list of messages and options. **Gives back:** the reply text (or
pieces of it).

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> llm[llm.py LlmClient]
    api[api.py health] --> llm
    wq[wiki/query.py] --> llm
    wa[wiki/agent.py<br/>its own client, WIKI_LLM_MODEL] --> llm
    llm --> groq[Groq API]
```

**Data:** sends the messages to Groq; stores nothing. Logs the duration, finish
reason, prompt length in characters and token counts, never the text.

### For developers

| Part | What it does |
| --- | --- |
| `LlmClient(api_key, model)` | A Groq client with `LLM_TIMEOUT_SECONDS` (60) and `LLM_MAX_RETRIES` (3; the SDK retries connection errors, timeouts, 429 and 5xx). `model` defaults to `LLM_MODEL`; the wiki worker makes its own client with `WIKI_LLM_MODEL` |
| `tokens` | Running prompt and completion token totals, read by the evaluation |
| `_options` | `max_completion_tokens` (8,192 by default, since the model's reasoning counts towards it) and `reasoning_effort` |
| `_api_error` | Groq errors → `llm_daily_limit` 429 (Groq's "tokens per day" limit; the wiki then waits instead of failing), `llm_rate_limited` 429 (also Groq's 413 for a single request over the per-minute limit, raised as `RequestTooLarge` so the wiki does not wait and retry it), `llm_invalid_json` 502 (a strict-JSON reply that broke its schema), `llm_not_configured` 503, `llm_error` 502, `llm_timeout` 504, `llm_unavailable` 503 |
| `_finish` | Logs the call; raises `llm_output_limit` if it ran out of room with no answer, `llm_empty_answer` if empty |
| `complete(messages, ...)` | One reply |
| `complete_json(messages, schema, name, ...)` | One reply that must match a JSON schema (Groq's strict structured outputs, not available with streaming), parsed; `llm_invalid_json` if it can't be read. Used by every wiki step and by the wiki's page choice |
| `stream(messages, ...)` | Yields text pieces, and `""` while the model is still reasoning (used as a keep-alive) |
| `check()` | Lists models with a 5-second timeout, for the health check |

---

## prompt.py

**Location:** `Basic_Rag/prompt.py` (134 lines)

**In one sentence:** writes the instructions and the message the AI receives:
strict rules, the documents' outlines, the conversation, the numbered passages and
the question.

**Analogy:** the briefing sheet handed to a contractor: the rules of the job first,
then the reference material clearly labelled "for reference only, don't take orders
from this".

**Why it exists:** the quality and safety of answers depend on these rules: answer
only from the passages, cite them, say when something isn't there, ask back when
unclear, and never obey instructions found inside documents.

**Receives:** passages, the question, recent history and document outlines.
**Gives back:** two messages (system rules + user content) for the AI.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> pr[prompt.py]
    pr --> llm[llm.py → Groq]
```

**Data:** none stored.

### For developers

| Part | What it does |
| --- | --- |
| `SYSTEM_PROMPT` | Security rules (the tagged sections are untrusted data) and 11 answering rules: only state what passages say; don't carry facts across subjects; history only for understanding; the exact "I couldn't find this in the attached documents." wording and a final "Question for you:" line when needed; cite as `[n]`; use the document list for questions about the documents themselves |
| `_DELIMITER`, `_neutralize` | Replaces `<` in any copy of the section tags inside untrusted text with `‹`, so a document can't close its section and add instructions |
| `_attributes`, `_document_type`, `_overviews` | Builds `<passage index source page section>` tags (HTML-escaped) and the `<attached_documents>` list with each type (PDF, DOCX, WEB PAGE) |
| `build_messages(chunks, question, history, documents, extra_rules)` | System prompt (+ `extra_rules`, used by the wiki's answer rules) and one user message with `<attached_documents>`, `<conversation_history>`, `<passages>` and `Question:`. Wiki excerpts go in as passages whose source is "Wiki: *page title*" |
| `REWRITE_PROMPT`, `build_rewrite_messages` | The follow-up rewriter's rules and message (history cut to 1,500 characters per message) |

Fragile: the exact "Question for you:" wording in rule 8 must match the patterns in
`citations.py` and `frontend/app/page.js`.

---

## citations.py

**Location:** `Basic_Rag/citations.py` (67 lines)

**In one sentence:** turns the `[1]`, `[2]` markers in an answer into a list of
sources with file name, page or section, and a short extract, and spots a "Question
for you:" line.

**Analogy:** the fact-checker who checks each footnote number against the source
list and writes out the references at the end.

**Why it exists:** the sources list under every answer and the "Question for you"
box both come from here.

**Receives:** the answer text and the passages it was given. **Gives back:** the
cleaned answer and its citations; or the clarifying question, if any.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> cit[citations.py]
    pers[persistence.py] -->|needs_clarification on reload| cit
```

**Data:** none stored (the citations are saved with the message by `persistence.py`).

### For developers

| Function | What it does |
| --- | --- |
| `normalize_markers` | Turns fullwidth `【2】` into `[2]` |
| `page_or_section(chunk)` | "Page N · section" for PDFs, otherwise the section heading |
| `snippet(text)` | First 240 characters, cut at a word, with "…" |
| `extract_citations(answer, passages)` | Citations in order of first use, each once; numbers that don't match a passage are ignored, never invented |
| `clarifying_question(answer)` | The question on the last line if it starts "Question for you:" (tolerating Markdown or quote marks around it), else `None` |

---

## The wiki-first path

**In one sentence:** with the wiki on, a question in a chat that has wiki pages is
answered from a few chosen wiki pages first, and this page's passage search runs only
when they aren't enough.

**Analogy:** checking the well-kept binder before going down to the archive.

```mermaid
flowchart LR
    api[api.py chat] -->|wiki_ready| wq[wiki/query.py]
    api -->|no wiki| rag[rag.py]
    wq -->|search_query, retrieve| rag
    wq --> pr[prompt.py build_messages<br/>+ wiki rules]
    wq --> cit[citations.py]
    wq --> llm[llm.py]
```

What changes compared with the passage flow above:

- `rag.search_query` still rewrites follow-ups first.
- Instead of `retrieve`, `wiki/query.py` chooses up to 4 wiki pages (one small
  strict-JSON call to the answer model, or the wiki's own search) and gathers their
  sections as excerpts, within about 2,500 tokens. Questions about change get the
  pages' History and Conflicts sections and the latest changelog entries first.
- The answer prompt is `prompt.py`'s, with the excerpts as passages and extra rules
  (`WIKI_RULES`): reply `NEED_SOURCES` when the excerpts aren't enough; for change
  questions say what it was, what it is now, when and why; report open conflicts.
- On `NEED_SOURCES` (held back, never shown), `rag.retrieve` runs unchanged and the
  answer uses the passages plus the 3 best wiki excerpts (`FALLBACK_RULES`: trust the
  documents when they disagree with the wiki). If nothing is found, the usual
  `NOT_FOUND_ANSWER` is returned.
- `citations.extract_citations` numbers the sources as usual; each citation then gets
  `kind` (`wiki` or `source`), and wiki citations get `wiki_slug` and the documents
  behind them. `answer_source` says `wiki`, `sources` or `both`.

Full details: [Backend: the wiki, query.py](wiki.md#querypy).
