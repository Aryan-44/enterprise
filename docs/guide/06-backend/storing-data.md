# Backend: storing data

The files in `Basic_Rag/` that talk to the database and the file storage. What is
stored where is described in plain language in the [data map](../04-data-map.md).

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[web server](web-server-and-requests.md) · [search and answers](search-and-answers.md) ·
[the wiki](wiki.md)

The wiki's own queries are not here but in `Basic_Rag/wiki/store.py`, described in
[Backend: the wiki](wiki.md#storepy).

---

## schema.sql

**Location:** `Basic_Rag/schema.sql` (280 lines)

**In one sentence:** the blueprint of the database: the four main tables and the nine
wiki tables, their columns, the links between them and the search indexes.

**Analogy:** the architect's plan of a filing room: which cabinets exist, what each
drawer holds, and the index cards for finding things fast.

**Why it exists:** the database must have these tables before anything can be saved.
It is applied automatically every time the service starts.

**Receives / gives back:** nothing at run time; `db.py` runs it against the database.

**Talks to:**

```mermaid
flowchart LR
    db[db.py _apply_schema] -->|runs at startup| schema[schema.sql]
    schema --> pg[(Supabase Postgres)]
```

**Data:** creates and alters the `chats`, `messages`, `documents` and `chunks` tables,
and the wiki tables `wiki_pages`, `wiki_page_versions`, `wiki_links`, `wiki_claims`,
`wiki_claim_sources`, `wiki_changelog`, `wiki_sections`, `wiki_jobs` and
`wiki_source_notes` (explained in the [data map](../04-data-map.md#the-wiki-tables)).

### For developers

- Every statement is safe to run again (`IF NOT EXISTS`). Later columns were added
  with `ALTER TABLE … ADD COLUMN IF NOT EXISTS` (`user_id`, `heading`,
  `search_vector`, `overview`, `citations`), so old databases upgrade in place.
- `ON DELETE CASCADE` links: chat → messages, documents, chunks; document → chunks.
- `chunks.embedding` is `vector(384)`, matching the embedding model. Changing models
  would need a column change and a re-embed.
- `search_vector` is generated from `heading + content` with the `english`
  configuration and has a GIN index; no vector index is used, by design.
- Row-level security is enabled with no policies, which blocks Supabase's public REST
  API. The backend connects as the table owner, which bypasses it.
- The wiki part (after the `LLM WIKI` comment) follows the same rules: every table has
  `chat_id` (cascading from `chats`) and `user_id`; `document_id` columns have no
  foreign key on purpose; `wiki_sections.embedding` is `vector(384)` with a generated
  `search_vector`. Later changes (restored facts, `resolve` jobs, the `user_decision`
  reason and the `conflict_resolved` event) are added with `ADD COLUMN IF NOT EXISTS`
  and by dropping and re-adding `CHECK` constraints, so they too are safe to re-run.

---

## db.py

**Location:** `Basic_Rag/db.py` (103 lines)

**In one sentence:** opens and manages the connections to the database, creating the
tables on first use, and turns database failures into a clear message.

**Analogy:** the switchboard that keeps a few phone lines to the archive open and
checks each line works before passing it to a caller.

**Why it exists:** opening a new database connection for every request would be
slow; this keeps a small, healthy pool.

**Receives:** requests for a connection. **Gives back:** a connection inside a
transaction (committed when the work succeeds).

**Talks to:**

```mermaid
flowchart LR
    pers[persistence.py] --> db[db.py]
    api[api.py lifespan, health] --> db
    db --> schema[schema.sql]
    db --> pg[(Supabase Postgres)]
```

**Data:** all database access goes through it.

### For developers

| Part | What it does |
| --- | --- |
| `_connection_kwargs` | Rows as dictionaries, 10 s connection timeout, no prepared statements (connection poolers in transaction mode don't support them) |
| `_configure` | Registers the vector type and sets a 30 s statement timeout on each connection |
| `get_pool()` | Creates the pool on first use (applying the schema first): 1 to `DATABASE_POOL_SIZE` (5) connections, each checked before use (the database may drop idle connections while the service sleeps), idle ones closed after 300 s. 503 `database_not_configured` or `database_unavailable` on failure |
| `connection()` | A pooled connection in a transaction; connection loss or a query timeout becomes 503 `database_unavailable` |
| `close()`, `check()` | Closes the pool at shutdown; runs `SELECT 1` for the health check |

If the database is unreachable at startup, the service keeps running and tries again
on the next request.

---

## persistence.py

**Location:** `Basic_Rag/persistence.py` (530 lines)

**In one sentence:** every read and write of chats, messages, documents and chunks,
always limited to the signed-in user's own data, plus the search query itself.

**Analogy:** the archivist who files and fetches records, and who only ever opens the
drawers belonging to the person asking. For anyone else's drawer, the answer is "no
such drawer".

**Why it exists:** keeps all database queries, and the rule that every query is
filtered by owner, in one file that can be checked.

**Receives:** IDs, the user's ID, data to save, search inputs. **Gives back:** chats,
messages, documents and search candidates as plain data.

**Talks to:**

```mermaid
flowchart LR
    api[api.py] --> pers[persistence.py]
    rag[rag.py] --> pers
    pers --> db[db.py]
    pers --> cit[citations.py]
    scripts[evaluate, reindex, migrate, assign] --> pers
    pers -->|queue wiki jobs| ws[wiki/store.py]
```

**Data:** reads and changes the four main tables; inserts wiki jobs.

### For developers

The comment at the top of the file states the rule: every function takes the user's
ID and touches only that user's rows; someone else's chat behaves exactly like one
that doesn't exist.

| Function | What it does |
| --- | --- |
| `parse_id` | A valid UUID or `None` (bad IDs become "not found", never an error) |
| `create_chat`, `get_chat`, `chat_exists`, `list_chats` | Chats with their messages and attached documents, newest first |
| `delete_chat` | Reads the stored file paths, then deletes the chat (cascading); returns the paths so the caller can delete the files |
| `get_messages(chat_id, user_id, limit)` | The last *limit* messages, oldest first, joined through `chats` for ownership |
| `add_exchange` | Saves a question and its answer (with citations) together and sets the title if still "New chat" |
| `count_chat_documents`, `find_documents_by_hash` | Document limit check; duplicate detection |
| `add_document(document, chunks, embeddings, max_documents, copy_chunks_from, queue_wiki)` | One transaction: locks the chat row (`FOR UPDATE`) so two uploads can't both pass the limit, inserts the document and its chunks (or copies another document's chunks and outline), sets the title if still "New chat", and with `queue_wiki` queues the document's wiki `ingest` job (`wiki_store.enqueue_job`) |
| `delete_document` | Deletes one document (chunks cascade) and, in the same transaction, queues a wiki `remove` job if the wiki used the document (`wiki_store.enqueue_removal`, which keeps the file name); returns its storage path |
| `document_overviews`, `document_chunks`, `set_overview` | Outlines for the AI, and building missing ones |
| `search_candidates(...)` | One SQL query in three parts: `vector_ranked` (cosine distance) and `keyword_ranked` (`ts_rank` with length normalisation over an OR of the question's words) each keep the top *limit* chat-wide plus the top `per_document` of every document; `section` keeps up to *limit* chunks whose own heading (the last part of the path) names one of the identifiers, in document order. Returns each chunk's similarity and its three ranks |
| `assign_unowned`, `list_all_documents`, `replace_chunks` | For maintenance scripts; `list_all_documents` is deliberately **not** filtered by user |

Surprising or fragile:

- `messages` has no `user_id`; ownership is checked through the chat. Any new message
  query must join `chats`.
- Keyword terms containing quotes or backslashes are skipped, because they would need
  escaping inside a text-search query.
- `get_document` is not used by the application, only by tests.
- `add_document` uses `IS NOT DISTINCT FROM` so the old-data migration (no user) can
  add documents; the API always passes a real user.

---

## storage.py

**Location:** `Basic_Rag/storage.py` (156 lines)

**In one sentence:** uploads, downloads and deletes the original files in Supabase
Storage, or on the local disk during development.

**Analogy:** the clerk who carries files to and from the off-site archive and tries
again if the lorry is late.

**Why it exists:** keeps the originals so documents can be re-processed later
(`reindex.py`), and keeps storage details out of the rest of the code.

**Receives:** a path, file bytes and a content type; or paths to delete.
**Gives back:** nothing (or the file's bytes for downloads); a 503 error if storage
is unreachable.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py] --> st[storage.py]
    api[api.py health] --> st
    reindex[reindex.py] --> st
    st -->|HTTPS + service key| sup[(Supabase Storage)]
    st -.->|development only| disk[(data/uploads/)]
```

**Data:** the storage bucket (or `data/uploads/` locally).

### For developers

| Part | What it does |
| --- | --- |
| `CONTENT_TYPES` | `.pdf`, `.docx`, `.txt` (web pages) |
| `_effective_status` | Supabase Storage often answers HTTP 400 with the real status in the body (e.g. 409 duplicate, 404 missing); this reads it |
| `_retry` | Up to 3 attempts with growing waits for connection errors, timeouts, 429 and 5xx |
| `SupabaseStorage` | REST calls to `/storage/v1/object/{bucket}/...`. The key goes in the `apikey` header, and also as a Bearer token if it is a legacy JWT key. Uploads never overwrite (`x-upsert: false`), and "already exists" is accepted because it can only mean an earlier attempt of the same upload succeeded |
| `LocalStorage` | Files under `data/uploads/`, refusing paths that would escape that folder, removing empty folders after deletes |
| `create_storage()` | Supabase if `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are set, otherwise local disk with a warning |

Fragile: on Render without Supabase settings it would silently use local disk, which
Render wipes on every restart (comment in `config.py`); the health check would show
`backend: local`.
