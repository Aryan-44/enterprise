# Backend: maintenance scripts and the command-line version

Files in `Basic_Rag/` that the website never calls while it runs. Some are tools a
developer runs by hand (measure quality, re-process documents, move old data); two
are the project's original command-line chat, of which `main.py` is still partly used
by the website.

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[search and answers](search-and-answers.md) · [evaluation data](eval.md)

---

## evaluate.py

**Location:** `Basic_Rag/evaluate.py` (628 lines)

**In one sentence:** measures how well search and answers work by running the 27
test questions in `eval/questions.json` through the real pipeline and scoring the
results, either the old way or [wiki-first](../01-glossary.md#wiki-first-answering),
and runs the wiki's change scenarios (`eval/scenarios.json`).

**Analogy:** a mock exam with a marking scheme, sat again after every change to see
whether the score went up or down.

**Why it exists:** without it, changes to search or prompts would be judged by
feel. It produced the numbers in `eval/model-comparison.md`.

**Receives:** the questions or scenarios file, settings and command-line options.
**Gives back:** a printed summary and a JSON results file in `eval/results/`, with
tokens, time and an estimated paid-plan cost per question and per document added to
the wiki.

**Talks to:**

```mermaid
flowchart LR
    ev[evaluate.py] --> q[eval/questions.json]
    ev --> sc[eval/scenarios.json + eval/fixtures/]
    ev --> rag[rag.py ingest, retrieve, answer_question]
    ev --> wiki[wiki/ agent, jobs, query]
    ev --> pers[persistence.py]
    ev --> llm[llm.py → Groq]
    ev --> out[eval/results/*.json]
```

**Data:** creates and then deletes a chat and documents for a fixed evaluation user
in whatever database `DATABASE_URL` points to; files go to a temporary folder; calls
Groq (answers with `LLM_MODEL`; in wiki mode, wiki writing with `WIKI_LLM_MODEL`).

### For developers

| Part | What it does |
| --- | --- |
| `score_turn` | Per question: whether a correct passage was retrieved and how high (reciprocal rank); share of expected facts found; forbidden statements; whether it cited the right page; for unanswerable questions, whether it declined |
| `summarize` | Hit rate, MRR, fact recall, fully-correct rate, follow-up scores, citation rates, time and tokens per answer, missed facts, mean cost per question; for scenarios their fact recall, violations, time and cost; the wiki-page check's violations; the share of answers from `wiki`, `sources` and `both` |
| `summarize_ingestion` | For wiki mode: documents added to the wiki, how many failed, and mean tokens, cost and seconds per document |
| `PRICES`, `cost` | Groq's published prices per million tokens (October 2026): 20b $0.075 in / $0.30 out, 120b $0.15 / $0.60; an estimate of what a run would cost on a paid plan |
| `WikiRunner` | In wiki mode, runs the chat's wiki jobs straight away after each document (as the worker would, with the same `run_job`), recording status, tokens, cost and time; stops the run if a job can't finish (for example the daily limit) |
| `run(retrieval_only, delay, only, ids, mode)` | Deletes old evaluation data, ingests the two sample documents (and in wiki mode adds each to the wiki), runs each conversation (with history for follow-ups) through `rag` or `wiki.query`, and stops early on an AI error, keeping partial results. Wiki citations are scored through to the documents behind them |
| `run_scenarios(mode, delay)` | Follows `eval/scenarios.json` step by step: add a fixture, ask a question, delete a document, check the wiki pages for forbidden text |
| `rescore(path)` | Re-scores saved answers against the current questions without calling the AI |
| Options | `--mode rag` or `--mode wiki` (default `rag`), `--scenarios`, `--retrieval-only`, `--label`, `--compare FILE`, `--rescore FILE`, `--delay`, `--only follow-ups,unanswerable`, `--ids a,b` |

Examples:

```
python -m Basic_Rag.evaluate --mode rag --label rag
python -m Basic_Rag.evaluate --mode wiki --label wiki --compare eval/results/<rag run>.json
python -m Basic_Rag.evaluate --scenarios --mode wiki --label scenarios-wiki
```

In wiki mode the evaluation turns `WIKI_ENABLED` on for the run itself and off again at
the end; it doesn't need the setting in `.env`.

Cautions (from the file's docstring): a full run uses roughly 70,000–100,000 Groq
tokens, from the same free daily allowance as the live site, so prefer
`--retrieval-only` while iterating. Wiki mode also spends the wiki model's allowance
on writing the wiki first (the design estimated 250,000–300,000 tokens for a full
comparison, about two days on the free tier). It writes to `DATABASE_URL`'s database,
so point it at a local database rather than the live one.

---

## reindex.py

**Location:** `Basic_Rag/reindex.py` (63 lines)

**In one sentence:** re-processes every stored document with the current reading
and chunking code, replacing its chunks.

**Analogy:** re-filing the whole archive after the filing system changed.

**Why it exists:** after improving how documents are read, existing documents would
otherwise keep their old chunks.

**Receives:** nothing (run by hand). **Gives back:** a line per document and a
summary; exit code 1 if any failed.

**Talks to:**

```mermaid
flowchart LR
    ri[reindex.py] --> st[storage.py download]
    ri --> main[main.py load_chunks]
    ri --> emb[embeddings.py]
    ri --> pers[persistence.py replace_chunks]
```

**Data:** reads every document (of **every** user) and its stored file; replaces
`chunks` and the document's `chunk_count` and `overview`. Chats and messages are not
touched.

### For developers

Run with `python -m Basic_Rag.reindex`. Each document is downloaded to a temporary
folder, parsed, embedded and swapped in one transaction (`replace_chunks`), so it
stays searchable throughout. Failures are reported and skipped.

Fragile: it calls `load_chunks(path)` **without OCR**, so a scanned PDF produces no
text and is reported as failed (its old chunks are kept, not lost). It also runs
embedding outside any lock, so it shouldn't run on the live instance while it serves
users. It doesn't touch the wiki: re-chunking gives chunks new numbers, so wiki
citations to the old chunks then point to missing passages (the wiki's
[check](wiki.md#the-wiki-check) reports them as "Citations to missing passages").

---

## migrate_sqlite.py

**Location:** `Basic_Rag/migrate_sqlite.py` (144 lines)

**In one sentence:** a one-off tool that copied chats, messages and documents from
the project's earlier local SQLite database into Postgres and file storage.

**Analogy:** moving house: boxing up the old filing cabinet and unpacking it into
the new office.

**Why it exists:** the app first stored everything locally (`data/rag.sqlite3`,
`data/uploads/`); this moved it to Supabase. Safe to run again: anything already
copied is skipped.

**Receives:** the data folder (default `data/`). **Gives back:** a count of what was
migrated.

**Talks to:**

```mermaid
flowchart LR
    mig[migrate_sqlite.py] --> sqlite[(data/rag.sqlite3)]
    mig --> main[main.py load_chunks]
    mig --> emb[embeddings.py]
    mig --> pers[persistence.py + db.py]
    mig --> st[storage.py]
```

**Data:** reads the old SQLite database and files; writes all four tables and
storage. Migrated chats have no owner until `assign_chats.py` gives them one.

### For developers

Keeps the original timestamps (SQLite times are UTC), re-embeds each document,
looks for missing files in `data/uploads/` by name, and restores each chat's
`updated_at` afterwards so the chat order is kept.

---

## assign_chats.py

**Location:** `Basic_Rag/assign_chats.py` (55 lines)

**In one sentence:** gives every chat that has no owner (data from before sign-in
existed) to one user account, found by email.

**Analogy:** writing the owner's name on unlabelled boxes found in the store room.

**Why it exists:** chats without an owner match no user, so they are invisible in
the app until assigned.

**Receives:** an email address (`python -m Basic_Rag.assign_chats you@example.com`).
**Gives back:** how many chats were assigned.

**Talks to:**

```mermaid
flowchart LR
    ac[assign_chats.py] -->|admin user list, service key| sa[Supabase Auth]
    ac --> pers[persistence.py assign_unowned]
```

**Data:** reads Supabase's user list with the secret service key; sets `user_id` on
ownerless chats and their documents and chunks.

---

## main.py

**Location:** `Basic_Rag/main.py` (106 lines)

**In one sentence:** two things in one file: the **document loader** the website
uses (`load_blocks`, `load_chunks`), and the project's original **terminal chat**,
which answers questions about one sample document.

**Analogy:** an old workshop that still houses one machine the factory relies on.

**Why it exists:** the terminal chat is the project's starting point. The loader
functions are used by `rag.py`, `reindex.py` and `migrate_sqlite.py`.

**Receives:** a file path (loader); typed questions (terminal chat).
**Gives back:** blocks and chunks (loader); printed answers (terminal chat).

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> main[main.py load_chunks]
    main --> parsing[parsing.py]
    main --> fb[Text_extractors fallbacks]
    main --> vs[vector_storage.py<br/>terminal chat only]
    main --> groq[Groq<br/>terminal chat only]
```

**Data:** the terminal chat reads one sample document and keeps everything in
memory; the loader reads the file it is given.

### For developers

| Part | What it does |
| --- | --- |
| `load_blocks(path, ocr)` | PDF → `parse_pdf` (falls back to plain text from `document_to_text.py` if it crashes, but lets `ApiError`s such as "too many scanned pages" through); DOCX → `parse_docx` (fallback `docx_to_text.py`); `.txt` → `parse_markdown`; anything else is an error |
| `load_chunks(path, ocr)` | `chunk_blocks(load_blocks(...))` |
| `main()` | Terminal chat over `Pantheose — Problem Statement.docx`, with in-memory search (`vector_storage.py`) and a hard-coded model name |

Fragile: the web service's loader lives in the terminal-chat module, so importing it
also imports the Groq client and `vector_storage`. The terminal chat reads only the
lower-case `groq_api_key` setting, unlike `config.py`.

---

## vector_storage.py

**Location:** `Basic_Rag/vector_storage.py` (35 lines)

**In one sentence:** a tiny in-memory search used only by the terminal chat in
`main.py`.

**Analogy:** a pocket notebook version of the main archive's index.

**Why it exists:** the terminal chat has no database. The website searches Postgres
instead (`persistence.search_candidates`).

**Receives:** embeddings and a question's embedding. **Gives back:** the closest
chunks above a similarity threshold.

**Talks to:**

```mermaid
flowchart LR
    main[main.py terminal chat] --> vs[vector_storage.py]
```

**Data:** none stored.

`build_index` normalises the embeddings; `search` ranks by cosine similarity and
keeps the top 8 above 0.25.

---

## \_\_init\_\_.py

`Basic_Rag/__init__.py` is empty. It marks the folder as a Python package so modules
can import each other (`from . import config`).
