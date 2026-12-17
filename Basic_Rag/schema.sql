-- Applied at startup; every statement is idempotent.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS chats (
    id uuid PRIMARY KEY,
    title text NOT NULL DEFAULT 'New chat',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_chat_id_id ON messages (chat_id, id);

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    filename text NOT NULL,
    source_type text NOT NULL CHECK (source_type IN ('file', 'url')),
    source_url text,
    storage_path text NOT NULL,
    content_type text,
    size_bytes bigint,
    sha256 text,
    chunk_count integer NOT NULL DEFAULT 0,
    uploaded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS documents_chat_id ON documents (chat_id, uploaded_at);

-- chat_id is copied onto each chunk so searches filter by chat without a join.
-- A chat holds at most 5 documents, so an exact scan of its chunks is fast and
-- no approximate vector index is needed.
CREATE TABLE IF NOT EXISTS chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    chunk_index integer NOT NULL,
    page_number integer,
    content text NOT NULL,
    embedding vector(384) NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_chat_id ON chunks (chat_id);
CREATE INDEX IF NOT EXISTS chunks_document_id ON chunks (document_id);

-- Ownership. Every query filters by user_id; rows without an owner (data from
-- before sign-in existed) match no user until assign_chats gives them one.
ALTER TABLE chats ADD COLUMN IF NOT EXISTS user_id uuid;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS user_id uuid;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS user_id uuid;
CREATE INDEX IF NOT EXISTS chats_user_id ON chats (user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS chunks_chat_user ON chunks (chat_id, user_id);

-- The section path each chunk belongs to, such as "Scoring rubric > Definitions".
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS heading text;

-- Keyword search over each chunk's section path and text, combined with vector
-- search so exact names, numbers and codes are found.
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('english', coalesce(heading, '') || ' ' || content)) STORED;
CREATE INDEX IF NOT EXISTS chunks_search_vector ON chunks USING gin (search_vector);

-- A short outline of each document (title, sections, opening lines), shown to the
-- model so it knows what every document in a chat covers.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS overview text;

-- Citations of the passages an answer used, as returned by /api/chat.
ALTER TABLE messages ADD COLUMN IF NOT EXISTS citations jsonb;

-- The API connects as the table owner, which bypasses row-level security. With
-- RLS on and no policies, Supabase's public REST API cannot read these tables
-- even if access is granted to its roles later.
ALTER TABLE chats ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;

-- ---------------------------------------------------------------------------
-- LLM WIKI: per-chat pages written from the chat's documents (docs/design/llm-wiki.md).
-- Every table carries chat_id and user_id, and every query filters on both.
-- document_id columns have no foreign key on purpose: when a document is deleted,
-- the wiki still has to find what cited it, and its history keeps naming it.

CREATE TABLE IF NOT EXISTS wiki_pages (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    slug text NOT NULL,
    title text NOT NULL,
    page_type text NOT NULL
        CHECK (page_type IN ('source_summary', 'concept', 'entity', 'index', 'changelog')),
    content text NOT NULL DEFAULT '',
    -- The sections the model wrote, with citations as source references, and those
    -- sources' labels: {"sections": [{"heading", "markdown"}], "sources": {...}}.
    body jsonb NOT NULL DEFAULT '{}'::jsonb,
    summary text NOT NULL DEFAULT '',
    source_document_id uuid,
    parent_page_id uuid REFERENCES wiki_pages(id) ON DELETE SET NULL,
    version integer NOT NULL DEFAULT 1,
    content_hash text NOT NULL DEFAULT '',
    -- Removed pages are kept so their history can still be read.
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chat_id, slug)
);
CREATE INDEX IF NOT EXISTS wiki_pages_chat_user ON wiki_pages (chat_id, user_id);

-- Every version of every page, the current one included, each with why it was made.
CREATE TABLE IF NOT EXISTS wiki_page_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    page_id uuid NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    version integer NOT NULL,
    title text NOT NULL,
    summary text NOT NULL,
    content text NOT NULL,
    body jsonb NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now(),
    reason text NOT NULL DEFAULT '',
    source_document_id uuid,
    job_id uuid,
    UNIQUE (page_id, version)
);

-- Rebuilt from page content after each update.
CREATE TABLE IF NOT EXISTS wiki_links (
    from_page_id uuid NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    to_page_id uuid NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    PRIMARY KEY (from_page_id, to_page_id)
);
CREATE INDEX IF NOT EXISTS wiki_links_to_page ON wiki_links (to_page_id);

-- A page's key facts. A changed fact is kept as superseded, with when, why and by what.
CREATE TABLE IF NOT EXISTS wiki_claims (
    id uuid PRIMARY KEY,
    page_id uuid NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    claim_key text NOT NULL,
    statement text NOT NULL,
    value text NOT NULL DEFAULT '',
    -- The date the source gives for the fact ("as of June 2026"), if any.
    effective_date text,
    status text NOT NULL DEFAULT 'current'
        CHECK (status IN ('current', 'superseded', 'disputed', 'removed')),
    superseded_by uuid REFERENCES wiki_claims(id) ON DELETE SET NULL,
    superseded_at timestamptz,
    supersede_reason_type text
        CHECK (supersede_reason_type IN ('newer_effective_date', 'explicit_correction', 'more_authoritative', 'other')),
    supersede_reason text,
    -- For disputed facts: the other version, and why it is unclear which is right.
    conflict_with uuid REFERENCES wiki_claims(id) ON DELETE SET NULL,
    conflict_note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by_job uuid
);
CREATE INDEX IF NOT EXISTS wiki_claims_page ON wiki_claims (page_id, status);
-- One current fact per key on a page; replaced ones keep the key for their history.
CREATE UNIQUE INDEX IF NOT EXISTS wiki_claims_current_key
    ON wiki_claims (page_id, claim_key) WHERE status = 'current';

CREATE TABLE IF NOT EXISTS wiki_claim_sources (
    claim_id uuid NOT NULL REFERENCES wiki_claims(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    document_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    page_number integer,
    section text,
    -- A copy, so the citation stays readable after the document is deleted.
    filename text NOT NULL,
    PRIMARY KEY (claim_id, document_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS wiki_claim_sources_document ON wiki_claim_sources (document_id);

CREATE TABLE IF NOT EXISTS wiki_changelog (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    job_id uuid,
    document_id uuid,
    event text NOT NULL CHECK (event IN ('document_added', 'document_removed', 'lint_fix')),
    created_at timestamptz NOT NULL DEFAULT now(),
    pages_created jsonb NOT NULL DEFAULT '[]'::jsonb,
    pages_updated jsonb NOT NULL DEFAULT '[]'::jsonb,
    pages_removed jsonb NOT NULL DEFAULT '[]'::jsonb,
    claims_superseded jsonb NOT NULL DEFAULT '[]'::jsonb,
    summary text NOT NULL
);
CREATE INDEX IF NOT EXISTS wiki_changelog_chat ON wiki_changelog (chat_id, created_at DESC);
-- Re-running a job for the same document cannot add a second entry.
CREATE UNIQUE INDEX IF NOT EXISTS wiki_changelog_document_event
    ON wiki_changelog (document_id, event) WHERE document_id IS NOT NULL;

-- The wiki's search index: one row per section of each page, replaced when the page changes.
CREATE TABLE IF NOT EXISTS wiki_sections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    page_id uuid NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    section_index integer NOT NULL,
    heading text NOT NULL DEFAULT '',
    content text NOT NULL,
    embedding vector(384) NOT NULL,
    search_vector tsvector
        GENERATED ALWAYS AS (to_tsvector('english', heading || ' ' || content)) STORED
);
CREATE INDEX IF NOT EXISTS wiki_sections_chat_user ON wiki_sections (chat_id, user_id);
CREATE INDEX IF NOT EXISTS wiki_sections_page ON wiki_sections (page_id);
CREATE INDEX IF NOT EXISTS wiki_sections_search_vector ON wiki_sections USING gin (search_vector);

-- Wiki work, processed one job at a time so a chat's updates never overlap.
CREATE TABLE IF NOT EXISTS wiki_jobs (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    document_id uuid,
    kind text NOT NULL CHECK (kind IN ('ingest', 'remove', 'lint')),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'waiting_for_allowance', 'done', 'failed')),
    stage text,
    progress jsonb NOT NULL DEFAULT '{}'::jsonb,
    attempts integer NOT NULL DEFAULT 0,
    error text,
    tokens_prompt integer NOT NULL DEFAULT 0,
    tokens_completion integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    heartbeat_at timestamptz,
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS wiki_jobs_queue ON wiki_jobs (status, created_at);
CREATE INDEX IF NOT EXISTS wiki_jobs_chat ON wiki_jobs (chat_id, user_id, created_at);
-- The same document is never queued twice for the same kind of work.
CREATE UNIQUE INDEX IF NOT EXISTS wiki_jobs_document_kind
    ON wiki_jobs (document_id, kind) WHERE document_id IS NOT NULL;

-- Facts and names extracted from a document, kept so a retried job does not read it again.
CREATE TABLE IF NOT EXISTS wiki_source_notes (
    document_id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    notes jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- A fact that is current again because the source that replaced or contradicted it was
-- deleted: when, why, and the removed fact it was restored from (for its History row).
ALTER TABLE wiki_claims ADD COLUMN IF NOT EXISTS restored_at timestamptz;
ALTER TABLE wiki_claims ADD COLUMN IF NOT EXISTS restore_reason text;
ALTER TABLE wiki_claims ADD COLUMN IF NOT EXISTS restored_from uuid REFERENCES wiki_claims(id) ON DELETE SET NULL;

-- Conflicts the user settles: a "resolve" job rewrites the pages, the fact not chosen is
-- superseded with the reason "user_decision", and the changelog records the choice.
ALTER TABLE wiki_jobs DROP CONSTRAINT IF EXISTS wiki_jobs_kind_check;
ALTER TABLE wiki_jobs ADD CONSTRAINT wiki_jobs_kind_check CHECK (kind IN ('ingest', 'remove', 'lint', 'resolve'));
ALTER TABLE wiki_claims DROP CONSTRAINT IF EXISTS wiki_claims_supersede_reason_type_check;
ALTER TABLE wiki_claims ADD CONSTRAINT wiki_claims_supersede_reason_type_check CHECK (supersede_reason_type IN (
    'newer_effective_date', 'explicit_correction', 'more_authoritative', 'other', 'user_decision'));
ALTER TABLE wiki_changelog DROP CONSTRAINT IF EXISTS wiki_changelog_event_check;
ALTER TABLE wiki_changelog ADD CONSTRAINT wiki_changelog_event_check CHECK (event IN (
    'document_added', 'document_removed', 'lint_fix', 'conflict_resolved'));

ALTER TABLE wiki_pages ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_page_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_claim_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_changelog ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE wiki_source_notes ENABLE ROW LEVEL SECURITY;
