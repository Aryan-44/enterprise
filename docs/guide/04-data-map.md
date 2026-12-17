# Data map

Where every piece of data is kept, who can see it, and when it is deleted. Terms are
in the [glossary](01-glossary.md).

[Back to start](00-start-here.md)

---

## The database

The [database](01-glossary.md#database) has four main [tables](01-glossary.md#table-row-column),
defined in `Basic_Rag/schema.sql`. Think of them as four linked spreadsheets: one
row per chat, one per message, one per document, and one per chunk of a document.
Nine more tables hold each chat's [wiki](01-glossary.md#wiki); they are described
under [The wiki tables](#the-wiki-tables). They exist even while the wiki is switched
off, and then stay empty.

```mermaid
erDiagram
    CHATS ||--o{ MESSAGES : "contains"
    CHATS ||--o{ DOCUMENTS : "has attached"
    DOCUMENTS ||--o{ CHUNKS : "is cut into"
    CHATS ||--o{ CHUNKS : "searched by"
    CHATS {
        uuid id PK
        uuid user_id
        text title
        timestamptz created_at
        timestamptz updated_at
    }
    MESSAGES {
        bigint id PK
        uuid chat_id FK
        text role
        text content
        jsonb citations
        timestamptz created_at
    }
    DOCUMENTS {
        uuid id PK
        uuid chat_id FK
        uuid user_id
        text filename
        text source_type
        text source_url
        text storage_path
        text overview
        text sha256
    }
    CHUNKS {
        bigint id PK
        uuid document_id FK
        uuid chat_id FK
        uuid user_id
        int chunk_index
        int page_number
        text heading
        text content
        vector embedding
    }
```

The diagram leaves out a few housekeeping columns; the tables below list them all.
Users themselves are **not** in these tables: accounts live in Supabase Auth, and
`user_id` holds the account's ID.

### chats: one row per chat

| Column | Meaning |
| --- | --- |
| `id` | The chat's random ID ([UUID](01-glossary.md#uuid)) |
| `user_id` | Who owns it (the Supabase account ID). Empty only for old data from before sign-in existed |
| `title` | "New chat", then the first document's name or the start of the first question |
| `created_at` | When it was created |
| `updated_at` | When a document or message was last added; the chat list is sorted by this |

### messages: one row per question or answer

| Column | Meaning |
| --- | --- |
| `id` | A counting number; gives the order of messages |
| `chat_id` | Which chat it belongs to |
| `role` | `user` (your question) or `assistant` (the answer) |
| `content` | The full text |
| `citations` | For answers: the list of sources (index, document ID, file name, page or section, 240-character extract). With the wiki, each also says whether it is a document passage or a wiki excerpt (`kind`), and a wiki excerpt names its page (`wiki_slug`) and the documents behind it (`sources`) |
| `created_at` | When it was saved |

Messages have no owner column of their own; they belong to whoever owns the chat.

### documents: one row per attached file or web page

| Column | Meaning |
| --- | --- |
| `id` | The document's random ID |
| `chat_id` | Which chat it is attached to |
| `user_id` | Who owns it |
| `filename` | The original file name, or for web pages the address without `https://` (e.g. `example.com/guide`) |
| `source_type` | `file` or `url` |
| `source_url` | The full web address, for web pages |
| `storage_path` | Where the original is kept in file storage |
| `content_type` | The kind of file (PDF, Word, or text for web pages) |
| `size_bytes` | Its size |
| `sha256` | Its [fingerprint](01-glossary.md#hash-sha-256), used to spot duplicates |
| `chunk_count` | How many chunks it was cut into |
| `overview` | A short outline (title, main sections, opening lines) given to the AI |
| `uploaded_at` | When it was added |

### chunks: one row per piece of a document

| Column | Meaning |
| --- | --- |
| `id` | A counting number |
| `document_id` | Which document it came from |
| `chat_id`, `user_id` | Copied from the document so searches can filter quickly |
| `chunk_index` | Its position in the document (0, 1, 2…) |
| `page_number` | The page it starts on (PDFs) |
| `heading` | Its section path, e.g. "Evaluation Plan > Scoring rubric" |
| `content` | The text of the chunk |
| `embedding` | Its [embedding](01-glossary.md#embedding): 384 numbers capturing its meaning |
| `search_vector` | Worked out automatically from heading + text, for [keyword search](01-glossary.md#keyword-search-full-text-search) |

### For developers

- Foreign keys use `ON DELETE CASCADE`: deleting a chat deletes its messages,
  documents and chunks; deleting a document deletes its chunks.
- `search_vector` is a generated `tsvector` (`english` configuration) with a GIN
  index. There is no approximate vector index: each chat holds at most a few
  documents, so an exact scan of its chunks is fast (comment in `schema.sql`).
- Row-level security is enabled on all thirteen tables with no policies, so
  Supabase's public REST API cannot read them. The backend connects as the owner and
  filters every query by `user_id` itself (`Basic_Rag/persistence.py`,
  `Basic_Rag/wiki/store.py`).
- The schema is applied automatically every time the backend starts
  (`_apply_schema` in `Basic_Rag/db.py`); every statement is written to be safe to
  run again.

---

## The wiki tables

Each chat's wiki is kept in nine tables. In plain terms:

- **Pages** (`wiki_pages`) are the wiki's pages, and **page versions**
  (`wiki_page_versions`) are every version each page has ever had, with the reason.
- **Facts** (`wiki_claims`) are each page's key facts, with their status (current,
  replaced, disputed, removed), and **fact sources** (`wiki_claim_sources`) say which
  passages of which documents support each fact.
- **Links** (`wiki_links`) record which page links to which.
- **Sections** (`wiki_sections`) are the wiki's own search index: one row per page
  section, with an [embedding](01-glossary.md#embedding).
- The **changelog** (`wiki_changelog`) records what each change did.
- **Jobs** (`wiki_jobs`) are the queue of wiki work, and **source notes**
  (`wiki_source_notes`) are the notes taken from each document, kept so a retry doesn't
  read it again.

```mermaid
erDiagram
    CHATS ||--o{ WIKI_PAGES : "has"
    WIKI_PAGES ||--o{ WIKI_PAGE_VERSIONS : "every version"
    WIKI_PAGES ||--o{ WIKI_LINKS : "links from / to"
    WIKI_PAGES ||--o{ WIKI_CLAIMS : "key facts"
    WIKI_CLAIMS ||--o{ WIKI_CLAIM_SOURCES : "cited by"
    WIKI_PAGES ||--o{ WIKI_SECTIONS : "search index"
    CHATS ||--o{ WIKI_CHANGELOG : "has"
    CHATS ||--o{ WIKI_JOBS : "queue"
    CHATS ||--o{ WIKI_SOURCE_NOTES : "notes per document"
    WIKI_PAGES {
        uuid id PK
        uuid chat_id FK
        uuid user_id
        text slug
        text title
        text page_type
        text content
        jsonb body
        int version
        timestamptz deleted_at
    }
    WIKI_CLAIMS {
        uuid id PK
        uuid page_id FK
        text claim_key
        text statement
        text value
        text status
        uuid superseded_by
        uuid conflict_with
    }
    WIKI_CLAIM_SOURCES {
        uuid claim_id FK
        uuid document_id
        int chunk_index
        text filename
    }
    WIKI_JOBS {
        uuid id PK
        uuid chat_id FK
        uuid document_id
        text kind
        text status
        text stage
    }
```

Every wiki table carries `chat_id` and `user_id`. Unlike chunks, the wiki's
`document_id` columns deliberately have **no** link to the `documents` table: when a
document is deleted, the wiki still has to find what cited it, and its history keeps
naming it.

| Table | One row per | Key columns |
| --- | --- | --- |
| `wiki_pages` | Page | `slug` (unique in the chat), `title`, `page_type` (`source_summary`, `concept`, `entity`, `index`, `changelog`), `content` (the rendered Markdown), `body` (the sections the AI wrote, with citations stored as `{{src:document:chunk}}`, and a label for every source so the page still renders after a document is deleted), `summary`, `source_document_id` (summary pages), `parent_page_id` (sub-pages of a split page), `version`, `content_hash`, `deleted_at` (removed pages are kept so their history stays readable) |
| `wiki_page_versions` | Version of a page | `version`, `title`, `summary`, `content`, `body`, `changed_at`, `reason` ("Updated from stack-2026.docx"), `source_document_id`, `job_id` |
| `wiki_links` | Link between two pages | `from_page_id`, `to_page_id`; rebuilt from the page's content after every change |
| `wiki_claims` | Key fact | `claim_key`, `statement`, `value`, `effective_date` (as the source writes it), `status` (`current`, `superseded`, `disputed`, `removed`), `superseded_by`, `superseded_at`, `supersede_reason_type` (`newer_effective_date`, `explicit_correction`, `more_authoritative`, `other`, `user_decision`), `supersede_reason`, `conflict_with`, `conflict_note`, `restored_at`, `restore_reason`, `restored_from` |
| `wiki_claim_sources` | Passage supporting a fact | `document_id`, `chunk_index`, `page_number`, `section`, `filename` (a copy, so the citation stays readable after deletion) |
| `wiki_changelog` | Change | `event` (`document_added`, `document_removed`, `conflict_resolved`; `lint_fix` is allowed but unused), `document_id`, `job_id`, `summary`, `pages_created`, `pages_updated`, `pages_removed`, `claims_superseded` |
| `wiki_sections` | Section of a page | `section_index`, `heading`, `content`, `embedding` (384 numbers), `search_vector` (for keyword search) |
| `wiki_jobs` | Piece of wiki work | `kind` (`ingest`, `remove`, `resolve`), `document_id`, `status` (`queued`, `running`, `waiting_for_allowance`, `done`, `failed`), `stage`, `progress` (also keeps a removed document's file name and a conflict choice), `attempts`, `error`, `tokens_prompt`, `tokens_completion`, timestamps |
| `wiki_source_notes` | Document | `notes`: the facts and topics the AI extracted from it |

### For developers

- **Isolation by `chat_id` + `user_id`.** Every function in `Basic_Rag/wiki/store.py`
  filters on both; another user's chat gives "not found" for every wiki route
  (`tests/test_wiki_store.py`, `tests/test_wiki_api.py`). A fact can only cite a chunk
  of its own chat (`add_claim_sources` raises `UnknownSource` otherwise).
- **Deletion.** Every wiki table refers to `chats` with `ON DELETE CASCADE`, so
  deleting a chat deletes its whole wiki. Versions, links, facts and sections also
  cascade from their page or fact. Deleting a *document* deletes nothing in the wiki
  by itself; the `remove` job does the clean-up
  ([journey 6](03-user-journeys.md#with-the-wiki-on-taking-the-document-out-of-the-wiki)).
- **Uniqueness that makes jobs safe to re-run:** one page per `(chat_id, slug)`; one
  current fact per `(page_id, claim_key)`; one changelog entry per
  `(document_id, event)`; one job per `(document_id, kind)`; a fact source once per
  `(claim_id, document_id, chunk_index)`.
- `wiki_sections` has no approximate vector index, like `chunks`: a chat has tens of
  pages, so an exact scan is fast.

---

## The file storage bucket

The original files are kept in a private Supabase Storage
[bucket](01-glossary.md#bucket-storage-bucket), named `documents` by default.
They're organised like folders inside a filing cabinet, one drawer per user:

```
documents/
  <user-id>/
    <chat-id>/
      <document-id>.pdf    an uploaded PDF
      <document-id>.docx   an uploaded Word file
      <document-id>.txt    a web page's text, saved as Markdown
```

- The file name is the document's random ID, not your original file name (that is
  kept in the database).
- Web pages are not saved as the original page: their extracted text is saved, with
  headings and tables in Markdown (`blocks_to_markdown` in `Basic_Rag/parsing.py`).
- Only the backend can reach the bucket, using the secret service key
  (`Basic_Rag/storage.py`).
- In local development without Supabase settings, files go to `data/uploads/` on the
  computer instead (`LocalStorage`).

The stored originals are kept for safety and for re-processing
(`Basic_Rag/reindex.py`). Answering questions only uses the chunks in the database.

---

## Data sent to outside services

```mermaid
flowchart LR
    B([Your browser]) -->|email, password, at sign-in| AUTH[Supabase Auth]
    B -->|page load| FONTS[Google Fonts]
    BE[Document service] -->|question, history, outlines, 8 passages<br/>or wiki excerpts| GROQ[Groq AI]
    BE -->|wiki on: whole documents in parts,<br/>notes, wiki pages| GROQ
    BE -->|original files| ST[(Supabase Storage)]
    BE -->|everything in the tables above| DB[(Supabase database)]
    BE -->|page request| WEB[Web pages you add]
    BE -->|asks for public keys only| AUTH
```

| Service | What is sent | When |
| --- | --- | --- |
| **Supabase Auth** | Your email and password; later, renewal requests for your session | When you sign in, and automatically while you stay signed in (from your browser) |
| **Supabase Auth** | Nothing about you: the backend only downloads Supabase's public signing keys | At most once an hour (`Basic_Rag/auth.py`) |
| **Groq** (AI) | Your question; up to the last 12 messages of the chat; the outline of every document in the chat; the 8 chosen passages with their file names, pages and sections | Every question that finds passages (`build_messages` in `Basic_Rag/prompt.py`) |
| **Groq** (AI) | Your question and the last 6 messages (each cut to 1,500 characters), to rewrite a follow-up | Every question in a chat that already has messages (`search_query` in `Basic_Rag/rag.py`) |
| **Groq** (AI), wiki on | For wiki answers: the question and the wiki's index (page titles and one-line summaries) and best-matching sections, to choose pages; then up to about 2,500 tokens of wiki excerpts instead of the 8 passages (plus the passages and 3 excerpts if it falls back) | Every question in a chat with wiki pages (`Basic_Rag/wiki/query.py`) |
| **Groq** (AI), wiki on | **The whole text of each added document**, in parts of about 3,000 tokens; the notes taken from it; the existing text and facts of the pages it changes; the wiki's index | Once per added document, in the background; also when a document is deleted (pages that cited it) and when you settle a conflict (pages that discuss it) (`Basic_Rag/wiki/agent.py`, model `WIKI_LLM_MODEL`) |
| **Groq** (AI) | A list-models request with no user data | Only when the health check asks for its details |
| **Supabase Storage** | The original file (or web page text) | When a document is saved |
| **Supabase database** | Everything in the tables above, including the wiki tables | Continuously |
| **The web page you add** | A request for the page, from the document service | When you add a web page |
| **Google Fonts** | A request for the fonts, which shows Google your internet address | Each time the website loads (`frontend/app/globals.css`) |

What is **not** sent anywhere:

- Document text is **not** sent to an outside service to make embeddings or read
  scans. The embedding model and OCR run inside the document service.
- With the wiki **off**, whole documents are not sent to the AI, only the 8 passages
  chosen for each question. With the wiki **on**, each added document is sent to the
  AI in full (in parts) once, so the wiki can be written from it.

**Not certain:** how long Groq keeps the requests it receives, and whether it uses
them for anything. That is set by Groq's own terms and account settings, not by this
code.

---

## Data kept only temporarily

| Data | Where | How long |
| --- | --- | --- |
| Your sign-in session and token | Your browser's storage (managed by the Supabase library) | Until you sign out or it can't be renewed |
| Chats, messages and upload progress shown on screen | Your browser tab's memory | Until you reload or close the tab |
| The chat's wiki overview (pages, job states) and the wiki page you are reading | Your browser tab's memory | Until you reload, close the tab or switch views |
| A wiki update in progress (notes are saved; the pages being written are not) | Document service memory | Saved together at the end of the job, or discarded if it fails |
| An uploaded file while it is processed | Document service memory; written to a temporary folder only while it is read | Deleted as soon as reading finishes (`parse_file` in `rag.py`) |
| Scanned page images during OCR | Document service memory, one page at a time | Freed after each page (`Basic_Rag/ocr.py`) |
| An answer being written | Document service memory | Saved when complete; discarded if interrupted |
| Rate-limit counters | Document service memory | Reset when the service restarts or sleeps |
| Health-check results | Document service memory | 60 seconds |
| Supabase's public signing keys | Document service memory | 1 hour |
| The embedding model (and the OCR model during OCR) | Document service memory | Until the service stops (OCR: until the document is done) |

### Logs

The document service writes a log line for every request
(`Basic_Rag/logging_setup.py`, `log_requests` in `api.py`). Logs contain request IDs,
user IDs, addresses visited (such as `/api/chat`), status codes and timings. Some
log lines add more:

- your internet address, when a rate limit is hit;
- a file's name, when it can't be read;
- storage paths, when a deletion fails.

Logs do **not** contain your questions, answers or document text. Wiki log lines add
job IDs, page slugs, token counts and, when a page fails its checks, the first few
problems found (which can quote a few words of the page, `_excerpt` in
`Basic_Rag/wiki/format.py`).

**Not certain:** how long Render keeps these logs. That is a Render account setting.

---

## Summary: piece of data → where it lives → who can access it → when it's deleted

| Piece of data | Where it lives | Who can access it | When it's deleted |
| --- | --- | --- | --- |
| Your email and password | Supabase Auth | You; the administrator in the Supabase dashboard (passwords are never readable) | When the administrator deletes your account |
| Chats (title, dates) | Database `chats` | Only you, through the app | No delete button in the website; only through the API (see [journey 7](03-user-journeys.md#7-deleting-a-chat)) |
| Questions and answers, with sources | Database `messages` | Only you | When the chat is deleted |
| Original files | Storage bucket | Only the document service (on your behalf) | When you remove the document or the chat is deleted |
| Document details (name, size, outline, fingerprint) | Database `documents` | Only you | When you remove it, or the chat is deleted |
| Chunks and embeddings | Database `chunks` | Only you (used to answer your questions) | With their document |
| Chunks copied from your identical file in another chat | Database `chunks` | Only you | With the copy's own document, independently of the original |
| Wiki pages, facts, links, search index | Database `wiki_pages`, `wiki_claims`, `wiki_claim_sources`, `wiki_links`, `wiki_sections` | Only you | Pages and facts that relied only on a document are removed when you delete it (removed pages are kept, hidden, with their history); everything when the chat is deleted |
| Old versions of wiki pages | Database `wiki_page_versions` | Only you (History in the Wiki tab) | Only when the chat is deleted, **even if they quote a document you deleted** |
| Wiki changelog | Database `wiki_changelog` | Only you | When the chat is deleted |
| Notes taken from a document | Database `wiki_source_notes` | Nobody through the app (used by the wiki worker) | When the document is taken out of the wiki, or the chat is deleted |
| Wiki jobs, with their errors and token counts | Database `wiki_jobs` | Only you (as statuses) | When the chat is deleted |
| Document text and wiki pages sent to Groq for wiki writing | Groq | Groq | Not certain (see above) |
| The question, history and passages sent to Groq | Groq | Groq | Not certain (see above) |
| Rate-limit counts | Document service memory | Nobody outside the service | At restart or sleep |
| Logs | Render | People with access to the Render account | Not certain (Render setting) |
| Everything above, in the database and storage | Supabase | People with access to the Supabase project | As above |

**Gaps to know about** (also in [known gaps and risks](09-known-gaps-and-risks.md)):

- If deleting a stored file fails, the database records are still deleted and the
  file is left in storage. It is logged but never cleaned up automatically.
- Deleting a user account in Supabase does not delete that user's chats, documents
  or files; nothing in the code links the two.
- There is no way in the website to delete a chat.
- With the wiki on, deleting a document does not remove it from older wiki page
  versions: text quoting it stays in each page's History until the chat is deleted.
  This was a deliberate choice, so the wiki can still explain what changed
  (`docs/design/llm-wiki.md`, decision 3).
