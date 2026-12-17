"""Wiki tables: every function takes the signed-in user's ID and only touches that
user's rows in that chat, like persistence.py.

Functions that change data take an open connection, so a whole wiki update (pages,
versions, facts, links, changelog) is committed in one transaction or not at all.
Call lock_chat first in that transaction: it checks the chat is the user's and makes
other updates of the same chat wait.
"""
from uuid import uuid4

import numpy as np
from psycopg.types.json import Jsonb

from ..db import connection
from . import format as wiki_format


class WikiStoreError(Exception):
    pass


class NotFound(WikiStoreError):
    pass


class VersionConflict(WikiStoreError):
    """The page changed after it was read; the update must start again from the new version."""


class UnknownSource(WikiStoreError):
    """A cited chunk is not in this chat (or does not exist)."""


def lock_chat(conn, chat_id, user_id):
    """Lock the user's chat row for this transaction. False if the user has no such chat."""
    return conn.execute(
        "SELECT id FROM chats WHERE id = %s AND user_id = %s FOR UPDATE", (chat_id, user_id)
    ).fetchone() is not None


# --- Sources -------------------------------------------------------------------


def chunk_sources(conn, chat_id, user_id, refs):
    """Label data for chunks of this chat's documents, by source key. Unknown refs are left out.

    `refs` are (document_id, chunk_index) pairs.
    """
    refs = list(refs)
    if not refs:
        return {}
    rows = conn.execute(
        """
        SELECT c.document_id, c.chunk_index, c.page_number, c.heading, d.filename
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        JOIN unnest(%s::uuid[], %s::int[]) AS wanted(document_id, chunk_index)
          ON wanted.document_id = c.document_id AND wanted.chunk_index = c.chunk_index
        WHERE c.chat_id = %s AND c.user_id = %s AND d.user_id = %s
        """,
        ([str(doc) for doc, _ in refs], [int(index) for _, index in refs], chat_id, user_id, user_id),
    ).fetchall()
    return {
        wiki_format.source_key(row["document_id"], row["chunk_index"]): {
            "document_id": str(row["document_id"]),
            "chunk_index": row["chunk_index"],
            "filename": row["filename"],
            "page_number": row["page_number"],
            "section": row["heading"],
        }
        for row in rows
    }


# --- Pages ---------------------------------------------------------------------


def _page_row(conn, chat_id, user_id, slug, lock=False):
    return conn.execute(
        "SELECT * FROM wiki_pages WHERE chat_id = %s AND user_id = %s AND slug = %s" + (" FOR UPDATE" if lock else ""),
        (chat_id, user_id, slug),
    ).fetchone()


def _record_version(conn, page, reason, source_document_id, job_id):
    conn.execute(
        """
        INSERT INTO wiki_page_versions (
            page_id, chat_id, user_id, version, title, summary, content, body, reason, source_document_id, job_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            page["id"], page["chat_id"], page["user_id"], page["version"], page["title"], page["summary"],
            page["content"], Jsonb(page["body"]), reason, source_document_id, job_id,
        ),
    )


def save_page(
    conn, chat_id, user_id, *, slug, title, page_type, summary, content, body=None, reason="",
    source_document_id=None, parent_page_id=None, job_id=None, expected_version=None,
):
    """Create a page or write its next version. Returns {"id", "version", "changed"}.

    Nothing is written when the title, summary and content are unchanged. Every new
    version (the first included) is also kept in wiki_page_versions with its reason.
    `expected_version` is the version the update was based on; if the page has moved
    on since, VersionConflict is raised instead of overwriting it. A removed page that
    is saved again is restored.
    """
    if page_type not in wiki_format.PAGE_TYPES:
        raise ValueError(f"unknown page type {page_type}")
    if not wiki_format.is_valid_slug(slug):
        raise ValueError(f"invalid slug {slug!r}")
    body = body if body is not None else {}
    digest = wiki_format.content_hash(title, summary, content)
    current = _page_row(conn, chat_id, user_id, slug, lock=True)
    if current is None:
        if expected_version not in (None, 0):
            raise VersionConflict(slug)
        page = conn.execute(
            """
            INSERT INTO wiki_pages (
                id, chat_id, user_id, slug, title, page_type, content, body, summary,
                source_document_id, parent_page_id, version, content_hash
            )
            SELECT %s, id, user_id, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s
            FROM chats WHERE id = %s AND user_id = %s
            RETURNING *
            """,
            (
                uuid4(), slug, title, page_type, content, Jsonb(body), summary,
                source_document_id, parent_page_id, digest, chat_id, user_id,
            ),
        ).fetchone()
        if page is None:
            raise NotFound("chat not found")
        _record_version(conn, page, reason, source_document_id, job_id)
        return {"id": page["id"], "version": 1, "changed": True}

    if expected_version is not None and current["version"] != expected_version:
        raise VersionConflict(slug)
    if current["content_hash"] == digest and current["deleted_at"] is None and current["body"] == body:
        return {"id": current["id"], "version": current["version"], "changed": False}
    page = conn.execute(
        """
        UPDATE wiki_pages
        SET title = %s, page_type = %s, content = %s, body = %s, summary = %s,
            source_document_id = coalesce(%s, source_document_id), parent_page_id = %s,
            version = version + 1, content_hash = %s, deleted_at = NULL, updated_at = now()
        WHERE id = %s
        RETURNING *
        """,
        (
            title, page_type, content, Jsonb(body), summary, source_document_id,
            parent_page_id, digest, current["id"],
        ),
    ).fetchone()
    _record_version(conn, page, reason, source_document_id, job_id)
    return {"id": page["id"], "version": page["version"], "changed": True}


def remove_page(conn, chat_id, user_id, slug, reason, job_id=None, source_document_id=None):
    """Mark a page removed (its history stays readable) and drop its links and search rows."""
    page = conn.execute(
        """
        UPDATE wiki_pages SET deleted_at = now(), version = version + 1, updated_at = now()
        WHERE chat_id = %s AND user_id = %s AND slug = %s AND deleted_at IS NULL
        RETURNING *
        """,
        (chat_id, user_id, slug),
    ).fetchone()
    if page is None:
        return False
    _record_version(conn, page, reason, source_document_id, job_id)
    conn.execute("DELETE FROM wiki_links WHERE from_page_id = %s OR to_page_id = %s", (page["id"], page["id"]))
    conn.execute("DELETE FROM wiki_sections WHERE page_id = %s", (page["id"],))
    return True


def replace_links(conn, chat_id, user_id, page_id, slugs):
    """Set the pages a page links to. Returns the slugs that are not (live) pages of this chat."""
    conn.execute(
        "DELETE FROM wiki_links WHERE from_page_id = %s AND chat_id = %s AND user_id = %s",
        (page_id, chat_id, user_id),
    )
    slugs = list(dict.fromkeys(slugs))
    source = conn.execute(
        "SELECT slug FROM wiki_pages WHERE id = %s AND chat_id = %s AND user_id = %s", (page_id, chat_id, user_id)
    ).fetchone()
    if source is None:
        raise NotFound("page not found")
    targets = conn.execute(
        """
        SELECT id, slug FROM wiki_pages
        WHERE chat_id = %s AND user_id = %s AND slug = ANY(%s) AND deleted_at IS NULL
        """,
        (chat_id, user_id, slugs),
    ).fetchall()
    found = {row["slug"]: row["id"] for row in targets}
    for slug in slugs:
        if slug in found and found[slug] != page_id:
            conn.execute(
                "INSERT INTO wiki_links (from_page_id, to_page_id, chat_id, user_id) VALUES (%s, %s, %s, %s)",
                (page_id, found[slug], chat_id, user_id),
            )
    return [slug for slug in slugs if slug not in found]


def live_slugs(conn, chat_id, user_id):
    rows = conn.execute(
        "SELECT slug FROM wiki_pages WHERE chat_id = %s AND user_id = %s AND deleted_at IS NULL",
        (chat_id, user_id),
    ).fetchall()
    return {row["slug"] for row in rows}


# --- Facts ---------------------------------------------------------------------


def add_claim_sources(conn, chat_id, user_id, claim_id, sources):
    """Attach chunks as sources of a fact. Raises UnknownSource for a chunk outside this chat."""
    for source in sources:
        inserted = conn.execute(
            """
            INSERT INTO wiki_claim_sources (
                claim_id, chat_id, user_id, document_id, chunk_index, page_number, section, filename
            )
            SELECT claim.id, claim.chat_id, claim.user_id, c.document_id, c.chunk_index, c.page_number, c.heading, d.filename
            FROM wiki_claims claim
            JOIN chunks c ON c.chat_id = claim.chat_id AND c.user_id = claim.user_id
            JOIN documents d ON d.id = c.document_id AND d.user_id = claim.user_id
            WHERE claim.id = %s AND claim.chat_id = %s AND claim.user_id = %s
              AND c.document_id = %s AND c.chunk_index = %s
            ON CONFLICT DO NOTHING
            RETURNING 1
            """,
            (claim_id, chat_id, user_id, str(source["document_id"]), int(source["chunk_index"])),
        ).fetchone()
        if inserted is None and not _has_source(conn, claim_id, source):
            raise UnknownSource(wiki_format.source_key(source["document_id"], source["chunk_index"]))


def _has_source(conn, claim_id, source):
    return conn.execute(
        "SELECT 1 FROM wiki_claim_sources WHERE claim_id = %s AND document_id = %s AND chunk_index = %s",
        (claim_id, str(source["document_id"]), int(source["chunk_index"])),
    ).fetchone() is not None


def add_claim(
    conn, chat_id, user_id, page_id, *, claim_key, statement, sources, value="", effective_date=None,
    job_id=None, status="current", conflict_with=None, conflict_note=None,
):
    """Add a key fact to a page, with at least one source. Returns its ID."""
    if not sources:
        raise UnknownSource("a fact needs at least one source")
    claim = conn.execute(
        """
        INSERT INTO wiki_claims (
            id, page_id, chat_id, user_id, claim_key, statement, value, effective_date, status,
            conflict_with, conflict_note, created_by_job, created_at
        )
        -- clock_timestamp, unlike now(), differs within a transaction, so facts added
        -- in one update keep the order they were added in.
        SELECT %s, id, chat_id, user_id, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp()
        FROM wiki_pages WHERE id = %s AND chat_id = %s AND user_id = %s
        RETURNING id
        """,
        (
            uuid4(), claim_key, statement, value or "", effective_date, status, conflict_with, conflict_note,
            job_id, page_id, chat_id, user_id,
        ),
    ).fetchone()
    if claim is None:
        raise NotFound("page not found")
    add_claim_sources(conn, chat_id, user_id, claim["id"], sources)
    return claim["id"]


def _current_claim(conn, chat_id, user_id, claim_id):
    claim = conn.execute(
        """
        SELECT * FROM wiki_claims
        WHERE id = %s AND chat_id = %s AND user_id = %s AND status = 'current'
        FOR UPDATE
        """,
        (claim_id, chat_id, user_id),
    ).fetchone()
    if claim is None:
        raise NotFound("no current fact with this ID")
    return claim


def supersede_claim(
    conn, chat_id, user_id, claim_id, *, statement, sources, reason_type, reason, value="",
    effective_date=None, job_id=None,
):
    """Replace a current fact with a new one. The old fact is kept as superseded, pointing
    to the new one, with when and why. Returns the new fact's ID."""
    if reason_type not in wiki_format.REASON_LABELS:
        raise ValueError(f"unknown reason type {reason_type}")
    old = _current_claim(conn, chat_id, user_id, claim_id)
    # The old fact stops being current first: a page has one current fact per key.
    conn.execute(
        """
        UPDATE wiki_claims
        SET status = 'superseded', superseded_at = now(), supersede_reason_type = %s, supersede_reason = %s
        WHERE id = %s
        """,
        (reason_type, reason, old["id"]),
    )
    new_id = add_claim(
        conn, chat_id, user_id, old["page_id"], claim_key=old["claim_key"], statement=statement,
        sources=sources, value=value, effective_date=effective_date, job_id=job_id,
    )
    conn.execute("UPDATE wiki_claims SET superseded_by = %s WHERE id = %s", (new_id, old["id"]))
    return new_id


def dispute_claim(
    conn, chat_id, user_id, claim_id, *, statement, sources, note, value="", effective_date=None, job_id=None,
):
    """Record a source that contradicts a current fact when it is unclear which is right.
    Both are kept, marked disputed and pointing at each other. Returns the new fact's ID."""
    old = _current_claim(conn, chat_id, user_id, claim_id)
    conn.execute("UPDATE wiki_claims SET status = 'disputed', conflict_note = %s WHERE id = %s", (note, old["id"]))
    new_id = add_claim(
        conn, chat_id, user_id, old["page_id"], claim_key=old["claim_key"], statement=statement,
        sources=sources, value=value, effective_date=effective_date, job_id=job_id, status="disputed",
        conflict_with=old["id"], conflict_note=note,
    )
    conn.execute("UPDATE wiki_claims SET conflict_with = %s WHERE id = %s", (new_id, old["id"]))
    return new_id


def page_claims(conn, chat_id, user_id, page_id):
    """All of a page's facts, every status, oldest first, each with its sources."""
    claims = conn.execute(
        """
        SELECT * FROM wiki_claims WHERE page_id = %s AND chat_id = %s AND user_id = %s
        ORDER BY created_at, id
        """,
        (page_id, chat_id, user_id),
    ).fetchall()
    if not claims:
        return []
    sources = conn.execute(
        """
        SELECT claim_id, document_id, chunk_index, page_number, section, filename
        FROM wiki_claim_sources WHERE claim_id = ANY(%s) AND user_id = %s
        ORDER BY document_id, chunk_index
        """,
        ([claim["id"] for claim in claims], user_id),
    ).fetchall()
    by_claim = {}
    for source in sources:
        by_claim.setdefault(source["claim_id"], []).append(
            {
                "document_id": str(source["document_id"]),
                "chunk_index": source["chunk_index"],
                "page_number": source["page_number"],
                "section": source["section"],
                "filename": source["filename"],
            }
        )
    return [{**dict(claim), "sources": by_claim.get(claim["id"], [])} for claim in claims]


# --- Changelog and jobs ----------------------------------------------------------


def add_changelog(
    conn, chat_id, user_id, *, event, summary, document_id=None, job_id=None, pages_created=(),
    pages_updated=(), pages_removed=(), claims_superseded=(),
):
    """Add a changelog entry. False (and nothing added) if this document already has one for this event."""
    row = conn.execute(
        """
        INSERT INTO wiki_changelog (
            chat_id, user_id, job_id, document_id, event, summary,
            pages_created, pages_updated, pages_removed, claims_superseded
        )
        SELECT id, user_id, %s, %s, %s, %s, %s, %s, %s, %s FROM chats WHERE id = %s AND user_id = %s
        ON CONFLICT (document_id, event) WHERE document_id IS NOT NULL DO NOTHING
        RETURNING id
        """,
        (
            job_id, document_id, event, summary, Jsonb(list(pages_created)), Jsonb(list(pages_updated)),
            Jsonb(list(pages_removed)), Jsonb(list(claims_superseded)), chat_id, user_id,
        ),
    ).fetchone()
    return row is not None


def changelog_entries(conn, chat_id, user_id, limit=200):
    rows = conn.execute(
        """
        SELECT created_at, event, document_id, summary, pages_created, pages_updated, pages_removed, claims_superseded
        FROM wiki_changelog WHERE chat_id = %s AND user_id = %s
        ORDER BY created_at DESC, id DESC LIMIT %s
        """,
        (chat_id, user_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def enqueue_job(conn, chat_id, user_id, kind, document_id=None):
    """Queue wiki work for a chat. Returns the job ID, or None if this document already has
    such a job (or the chat is not the user's)."""
    row = conn.execute(
        """
        INSERT INTO wiki_jobs (id, chat_id, user_id, document_id, kind, created_at)
        -- clock_timestamp, so jobs queued in one transaction keep their order.
        SELECT %s, id, user_id, %s, %s, clock_timestamp() FROM chats WHERE id = %s AND user_id = %s
        ON CONFLICT (document_id, kind) WHERE document_id IS NOT NULL DO NOTHING
        RETURNING id
        """,
        (uuid4(), document_id, kind, chat_id, user_id),
    ).fetchone()
    return row["id"] if row else None


def enqueue_removal(conn, chat_id, user_id, document_id, filename):
    """Queue taking a deleted document out of its chat's wiki, if the wiki used it.

    The document's name is kept with the job: the document row is gone by the time it runs.
    Returns the job ID, or None when the wiki has no trace of the document.
    """
    row = conn.execute(
        """
        INSERT INTO wiki_jobs (id, chat_id, user_id, document_id, kind, progress, created_at)
        SELECT %(id)s, c.id, c.user_id, %(document)s, 'remove', %(progress)s, clock_timestamp()
        FROM chats c
        WHERE c.id = %(chat)s AND c.user_id = %(user)s AND (
            EXISTS (SELECT 1 FROM wiki_jobs WHERE document_id = %(document)s AND kind = 'ingest')
            OR EXISTS (SELECT 1 FROM wiki_claim_sources WHERE document_id = %(document)s AND user_id = %(user)s)
            OR EXISTS (SELECT 1 FROM wiki_pages WHERE source_document_id = %(document)s AND user_id = %(user)s)
        )
        ON CONFLICT (document_id, kind) WHERE document_id IS NOT NULL DO NOTHING
        RETURNING id
        """,
        {"id": uuid4(), "document": document_id, "progress": Jsonb({"filename": filename}),
         "chat": chat_id, "user": user_id},
    ).fetchone()
    return row["id"] if row else None


def update_job(job_id, **fields):
    """Set a job's status, stage, progress, error or token counts, and its heartbeat."""
    allowed = {"status", "stage", "progress", "error", "tokens_prompt", "tokens_completion"}
    assignments = ["heartbeat_at = now()"]
    values = []
    for name, value in fields.items():
        if name not in allowed:
            raise ValueError(name)
        if name == "progress":
            # What a job was asked to do is kept: a removal's file name (the document it names
            # is already gone) and a resolution's choice ("request").
            assignments.append(
                "progress = jsonb_strip_nulls(jsonb_build_object("
                "'filename', progress->'filename', 'request', progress->'request')) || %s"
            )
            values.append(Jsonb(value))
        else:
            assignments.append(f"{name} = %s")
            values.append(value)
    if fields.get("status") in ("done", "failed"):
        assignments.append("finished_at = now()")
    with connection() as conn:
        conn.execute(f"UPDATE wiki_jobs SET {', '.join(assignments)} WHERE id = %s", (*values, job_id))


def claim_next_job(max_attempts, waiting_retry_minutes=30):
    """Mark the next job to run as running and return it, or None.

    A job runs only when no older job of the same chat is still unfinished, so a
    chat's documents are always added to its wiki in the order they were added.
    Jobs waiting for the AI allowance are tried again after `waiting_retry_minutes`.
    """
    with connection() as conn:
        return conn.execute(
            """
            UPDATE wiki_jobs SET status = 'running', attempts = attempts + 1, stage = NULL,
                started_at = now(), heartbeat_at = now(), error = NULL
            WHERE id = (
                SELECT j.id FROM wiki_jobs j
                WHERE (j.status = 'queued'
                       OR (j.status = 'waiting_for_allowance'
                           AND j.heartbeat_at < now() - make_interval(mins => %s)))
                  AND j.attempts < %s
                  AND NOT EXISTS (
                      SELECT 1 FROM wiki_jobs earlier
                      WHERE earlier.chat_id = j.chat_id AND earlier.id <> j.id
                        AND earlier.status IN ('queued', 'running', 'waiting_for_allowance')
                        AND (earlier.created_at, earlier.id) < (j.created_at, j.id)
                  )
                ORDER BY j.created_at, j.id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING *
            """,
            (waiting_retry_minutes, max_attempts),
        ).fetchone()


def recover_jobs(max_attempts):
    """At startup: jobs left running by a stopped server run again, or fail after too many tries."""
    with connection() as conn:
        failed = conn.execute(
            """
            UPDATE wiki_jobs SET status = 'failed', finished_at = now(),
                error = 'The wiki update was interrupted too many times.'
            WHERE status IN ('running', 'queued') AND attempts >= %s
            RETURNING id
            """,
            (max_attempts,),
        ).fetchall()
        queued = conn.execute(
            "UPDATE wiki_jobs SET status = 'queued', stage = NULL WHERE status = 'running' RETURNING id"
        ).fetchall()
    return len(queued), len(failed)


def tokens_used_since(hours):
    """Model tokens wiki jobs used in the last `hours` (by when each job started)."""
    with connection() as conn:
        return conn.execute(
            """
            SELECT coalesce(sum(tokens_prompt + tokens_completion), 0) AS used FROM wiki_jobs
            WHERE started_at > now() - make_interval(hours => %s)
            """,
            (hours,),
        ).fetchone()["used"]


def queue_missing(chat_id, user_id):
    """Queue an ingest job for each of the chat's documents that has none. Returns how many."""
    with connection() as conn:
        rows = conn.execute(
            """
            INSERT INTO wiki_jobs (id, chat_id, user_id, document_id, kind, created_at)
            SELECT gen_random_uuid(), d.chat_id, d.user_id, d.id, 'ingest',
                   -- In upload order, so the wiki reads them in that order too.
                   now() + (row_number() OVER (ORDER BY d.uploaded_at, d.id)) * interval '1 microsecond'
            FROM documents d
            WHERE d.chat_id = %s AND d.user_id = %s
              AND NOT EXISTS (SELECT 1 FROM wiki_jobs j WHERE j.document_id = d.id AND j.kind = 'ingest')
            ON CONFLICT (document_id, kind) WHERE document_id IS NOT NULL DO NOTHING
            RETURNING id
            """,
            (chat_id, user_id),
        ).fetchall()
    return len(rows)


def retry_job(document_id, user_id):
    """Queue a failed wiki job of one of the user's documents (adding or removing it) again.
    False if there is none."""
    with connection() as conn:
        row = conn.execute(
            """
            UPDATE wiki_jobs SET status = 'queued', attempts = 0, error = NULL, stage = NULL,
                created_at = now(), finished_at = NULL
            WHERE document_id = %s AND user_id = %s AND kind IN ('ingest', 'remove') AND status = 'failed'
            RETURNING id
            """,
            (document_id, user_id),
        ).fetchone()
    return row is not None


# --- Reads and writes for the wiki agent ------------------------------------------


def wiki_document(conn, chat_id, user_id, document_id):
    row = conn.execute(
        """
        SELECT id, filename, sha256, uploaded_at FROM documents
        WHERE id = %s AND chat_id = %s AND user_id = %s
        """,
        (document_id, chat_id, user_id),
    ).fetchone()
    return dict(row) if row else None


def wiki_chunks(conn, chat_id, user_id, document_id):
    """A document's chunks in order, with what a citation needs."""
    rows = conn.execute(
        """
        SELECT chunk_index, page_number, heading, content FROM chunks
        WHERE document_id = %s AND chat_id = %s AND user_id = %s ORDER BY chunk_index
        """,
        (document_id, chat_id, user_id),
    ).fetchall()
    return [dict(row) for row in rows]


def get_notes(conn, user_id, document_id):
    row = conn.execute(
        "SELECT notes FROM wiki_source_notes WHERE document_id = %s AND user_id = %s", (document_id, user_id)
    ).fetchone()
    return row["notes"] if row else None


def identical_notes(conn, user_id, sha256, document_id):
    """Notes already extracted from an identical document of the same user (its chunks match)."""
    if not sha256:
        return None
    row = conn.execute(
        """
        SELECT n.notes FROM wiki_source_notes n JOIN documents d ON d.id = n.document_id
        WHERE n.user_id = %s AND d.user_id = %s AND d.sha256 = %s AND d.id <> %s
        ORDER BY n.created_at LIMIT 1
        """,
        (user_id, user_id, sha256, document_id),
    ).fetchone()
    return row["notes"] if row else None


def save_notes(conn, chat_id, user_id, document_id, notes):
    conn.execute(
        """
        INSERT INTO wiki_source_notes (document_id, chat_id, user_id, notes)
        SELECT %s, id, user_id, %s FROM chats WHERE id = %s AND user_id = %s
        ON CONFLICT (document_id) DO UPDATE SET notes = excluded.notes
        """,
        (document_id, Jsonb(notes), chat_id, user_id),
    )


def live_pages(conn, chat_id, user_id):
    rows = conn.execute(
        """
        SELECT id, slug, title, page_type, summary, version, source_document_id, parent_page_id FROM wiki_pages
        WHERE chat_id = %s AND user_id = %s AND deleted_at IS NULL ORDER BY created_at, slug
        """,
        (chat_id, user_id),
    ).fetchall()
    return [dict(row) for row in rows]


def page_state(conn, chat_id, user_id, slug):
    """A page as the agent needs it: its stored body and version, and its facts. None if missing."""
    row = _page_row(conn, chat_id, user_id, slug)
    if row is None:
        return None
    return {**dict(row), "claims": page_claims(conn, chat_id, user_id, row["id"])}


def page_for_document(conn, chat_id, user_id, document_id):
    row = conn.execute(
        """
        SELECT slug FROM wiki_pages
        WHERE chat_id = %s AND user_id = %s AND source_document_id = %s AND page_type = 'source_summary'
        ORDER BY created_at LIMIT 1
        """,
        (chat_id, user_id, document_id),
    ).fetchone()
    return row["slug"] if row else None


def ensure_page(conn, chat_id, user_id, *, slug, title, page_type, source_document_id=None, parent_page_id=None):
    """The page's ID and version, adding an empty version-0 page first if it does not exist.

    Lets facts be attached to a new page before its content (which shows them) is written.
    """
    row = _page_row(conn, chat_id, user_id, slug, lock=True)
    if row is None:
        row = conn.execute(
            """
            INSERT INTO wiki_pages (id, chat_id, user_id, slug, title, page_type, source_document_id, parent_page_id, version)
            SELECT %s, id, user_id, %s, %s, %s, %s, %s, 0 FROM chats WHERE id = %s AND user_id = %s
            RETURNING *
            """,
            (uuid4(), slug, title, page_type, source_document_id, parent_page_id, chat_id, user_id),
        ).fetchone()
        if row is None:
            raise NotFound("chat not found")
    return row["id"], row["version"]


def replace_sections(conn, chat_id, user_id, page_id, pairs, embeddings):
    """Replace a page's rows in the wiki search index with (heading, text) pairs and their vectors."""
    conn.execute(
        "DELETE FROM wiki_sections WHERE page_id = %s AND chat_id = %s AND user_id = %s", (page_id, chat_id, user_id)
    )
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO wiki_sections (page_id, chat_id, user_id, section_index, heading, content, embedding)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (page_id, chat_id, user_id, index, heading, text, np.asarray(vector, dtype=np.float32).reshape(-1))
                for index, ((heading, text), vector) in enumerate(zip(pairs, embeddings))
            ],
        )


def search_sections(conn, chat_id, user_id, query_embedding, query_text, limit):
    """The wiki sections nearest a query, best first, with a keyword match counted as a hit too."""
    rows = conn.execute(
        """
        SELECT p.slug, p.title, s.heading, s.content,
               1 - (s.embedding <=> %(query)s) AS similarity,
               s.search_vector @@ plainto_tsquery('english', %(text)s) AS keyword_match
        FROM wiki_sections s JOIN wiki_pages p ON p.id = s.page_id
        WHERE s.chat_id = %(chat_id)s AND s.user_id = %(user_id)s AND p.deleted_at IS NULL
        ORDER BY (s.search_vector @@ plainto_tsquery('english', %(text)s)) DESC, s.embedding <=> %(query)s
        LIMIT %(limit)s
        """,
        {
            "query": np.asarray(query_embedding, dtype=np.float32).reshape(-1),
            "text": query_text,
            "chat_id": chat_id,
            "user_id": user_id,
            "limit": limit,
        },
    ).fetchall()
    return [{**dict(row), "similarity": float(row["similarity"])} for row in rows]


def claims_citing(conn, chat_id, user_id, document_id):
    """IDs of the chat's facts (any status) with a source in the document."""
    rows = conn.execute(
        """
        SELECT DISTINCT claim_id FROM wiki_claim_sources
        WHERE document_id = %s AND chat_id = %s AND user_id = %s
        """,
        (document_id, chat_id, user_id),
    ).fetchall()
    return {row["claim_id"] for row in rows}


def drop_document_sources(conn, chat_id, user_id, document_id):
    """Remove a deleted document from every fact's sources; facts left without any become removed.

    Returns the IDs of the facts now removed.
    """
    citing = list(claims_citing(conn, chat_id, user_id, document_id))
    conn.execute(
        "DELETE FROM wiki_claim_sources WHERE document_id = %s AND chat_id = %s AND user_id = %s",
        (document_id, chat_id, user_id),
    )
    rows = conn.execute(
        """
        UPDATE wiki_claims c SET status = 'removed'
        WHERE c.id = ANY(%s) AND c.chat_id = %s AND c.user_id = %s AND c.status <> 'removed'
          AND NOT EXISTS (SELECT 1 FROM wiki_claim_sources s WHERE s.claim_id = c.id)
        RETURNING c.id
        """,
        (citing, chat_id, user_id),
    ).fetchall()
    return {row["id"] for row in rows}


def restore_claim(conn, chat_id, user_id, claim_id, restored_from, reason):
    """Make a replaced or disputed fact current again, remembering when, why and from what."""
    conn.execute(
        """
        UPDATE wiki_claims
        SET status = 'current', superseded_by = NULL, superseded_at = NULL, supersede_reason_type = NULL,
            supersede_reason = NULL, conflict_with = NULL, conflict_note = NULL,
            restored_at = now(), restore_reason = %s, restored_from = %s
        WHERE id = %s AND chat_id = %s AND user_id = %s
        """,
        (reason, restored_from, claim_id, chat_id, user_id),
    )


def pages_created_only_by(conn, chat_id, user_id, document_id):
    """Live topic pages first written while adding this document that no other document has
    written to since, as slugs."""
    rows = conn.execute(
        """
        SELECT p.slug FROM wiki_pages p
        WHERE p.chat_id = %(chat)s AND p.user_id = %(user)s AND p.deleted_at IS NULL
          AND p.page_type IN ('concept', 'entity')
          AND EXISTS (
              SELECT 1 FROM wiki_page_versions v JOIN wiki_jobs j ON j.id = v.job_id
              WHERE v.page_id = p.id AND v.version = 1 AND j.kind = 'ingest' AND j.document_id = %(document)s
          )
          AND NOT EXISTS (
              SELECT 1 FROM wiki_page_versions v JOIN wiki_jobs j ON j.id = v.job_id
              WHERE v.page_id = p.id AND j.kind = 'ingest' AND j.document_id <> %(document)s
          )
        """,
        {"chat": chat_id, "user": user_id, "document": document_id},
    ).fetchall()
    return {row["slug"] for row in rows}


def disputed_pair(conn, chat_id, user_id, claim_id):
    """A disputed fact and the fact it conflicts with, each with its page slug, or None."""
    rows = conn.execute(
        """
        SELECT c.*, p.slug, p.title AS page_title FROM wiki_claims c
        JOIN wiki_pages p ON p.id = c.page_id
        WHERE c.chat_id = %s AND c.user_id = %s AND c.status = 'disputed' AND p.deleted_at IS NULL
          AND (c.id = %s OR c.conflict_with = %s)
        """,
        (chat_id, user_id, claim_id, claim_id),
    ).fetchall()
    chosen = next((dict(row) for row in rows if row["id"] == claim_id), None)
    other = next((dict(row) for row in rows if chosen and row["id"] == chosen["conflict_with"]), None)
    return (chosen, other) if chosen and other else None


def disputed_pairs(conn, chat_id, user_id):
    """Every open conflict in the chat as (fact, other fact) pairs, each with its page slug."""
    rows = [dict(row) for row in conn.execute(
        """
        SELECT c.*, p.slug, p.title AS page_title FROM wiki_claims c JOIN wiki_pages p ON p.id = c.page_id
        WHERE c.chat_id = %s AND c.user_id = %s AND c.status = 'disputed' AND p.deleted_at IS NULL
        ORDER BY c.created_at, c.id
        """,
        (chat_id, user_id),
    ).fetchall()]
    by_id = {row["id"]: row for row in rows}
    pairs, seen = [], set()
    for row in rows:
        other = by_id.get(row["conflict_with"])
        if other and row["id"] not in seen:
            seen.update({row["id"], other["id"]})
            pairs.append((row, other))
    return pairs


def user_decisions(conn, chat_id, user_id):
    """The choices the user made between conflicting values, newest first, with the chosen
    fact's page and sources (one per chosen value, however many pages it was applied to)."""
    rows = conn.execute(
        """
        SELECT DISTINCT ON (kept.claim_key, kept.value)
               kept.id, kept.claim_key, kept.value, kept.statement, dropped.value AS rejected,
               dropped.statement AS rejected_statement, dropped.supersede_reason AS note,
               dropped.superseded_at AS decided_at, p.slug, p.title
        FROM wiki_claims dropped
        JOIN wiki_claims kept ON kept.id = dropped.superseded_by
        JOIN wiki_pages p ON p.id = kept.page_id
        WHERE dropped.chat_id = %s AND dropped.user_id = %s AND dropped.status = 'superseded'
          AND dropped.supersede_reason_type = 'user_decision' AND kept.status = 'current' AND p.deleted_at IS NULL
        ORDER BY kept.claim_key, kept.value, dropped.superseded_at DESC
        """,
        (chat_id, user_id),
    ).fetchall()
    decisions = [dict(row) for row in rows]
    sources = conn.execute(
        """
        SELECT claim_id, document_id, chunk_index, page_number, section, filename FROM wiki_claim_sources
        WHERE claim_id = ANY(%s) AND user_id = %s
        """,
        ([decision["id"] for decision in decisions], user_id),
    ).fetchall()
    for decision in decisions:
        decision["sources"] = [dict(source) for source in sources if source["claim_id"] == decision["id"]]
    return sorted(decisions, key=lambda decision: decision["decided_at"], reverse=True)


def settle_conflict(conn, chat_id, user_id, keep_id, drop_id, note):
    """The user's choice: the kept fact is current again; the other is superseded by it,
    with the reason "user_decision" and the user's note."""
    conn.execute(
        """
        UPDATE wiki_claims SET status = 'superseded', superseded_by = %s, superseded_at = now(),
            supersede_reason_type = 'user_decision', supersede_reason = %s, conflict_with = NULL, conflict_note = NULL
        WHERE id = %s AND chat_id = %s AND user_id = %s AND status = 'disputed'
        """,
        (keep_id, note, drop_id, chat_id, user_id),
    )
    conn.execute(
        """
        UPDATE wiki_claims SET status = 'current', conflict_with = NULL, conflict_note = NULL
        WHERE id = %s AND chat_id = %s AND user_id = %s AND status = 'disputed'
        """,
        (keep_id, chat_id, user_id),
    )


def queue_resolution(chat_id, user_id, progress):
    """Queue applying the user's choice in a conflict; an identical one already waiting is reused."""
    with connection() as conn:
        existing = conn.execute(
            """
            SELECT id FROM wiki_jobs
            WHERE chat_id = %s AND user_id = %s AND kind = 'resolve' AND status IN ('queued', 'running')
              AND progress->'request'->>'keep' = %s
            """,
            (chat_id, user_id, progress["request"]["keep"]),
        ).fetchone()
        if existing:
            return existing["id"]
        return conn.execute(
            """
            INSERT INTO wiki_jobs (id, chat_id, user_id, kind, progress, created_at)
            SELECT %s, id, user_id, 'resolve', %s, clock_timestamp() FROM chats WHERE id = %s AND user_id = %s
            RETURNING id
            """,
            (uuid4(), Jsonb(progress), chat_id, user_id),
        ).fetchone()["id"]


def delete_notes(conn, user_id, document_id):
    conn.execute("DELETE FROM wiki_source_notes WHERE document_id = %s AND user_id = %s", (document_id, user_id))


def has_topic_pages(conn, chat_id, user_id):
    """True when the chat's wiki has pages to answer from (not just its index and changelog)."""
    return conn.execute(
        """
        SELECT 1 FROM wiki_pages
        WHERE chat_id = %s AND user_id = %s AND deleted_at IS NULL
          AND page_type IN ('source_summary', 'concept', 'entity')
        LIMIT 1
        """,
        (chat_id, user_id),
    ).fetchone() is not None


def links_from(conn, chat_id, user_id, slugs):
    """The live pages that the given pages link to, as slugs."""
    rows = conn.execute(
        """
        SELECT DISTINCT target.slug FROM wiki_links l
        JOIN wiki_pages source ON source.id = l.from_page_id
        JOIN wiki_pages target ON target.id = l.to_page_id
        WHERE l.chat_id = %s AND l.user_id = %s AND source.slug = ANY(%s) AND target.deleted_at IS NULL
        """,
        (chat_id, user_id, list(slugs)),
    ).fetchall()
    return {row["slug"] for row in rows}


def document_exists(conn, chat_id, user_id, document_id):
    return conn.execute(
        "SELECT 1 FROM documents WHERE id = %s AND chat_id = %s AND user_id = %s",
        (document_id, chat_id, user_id),
    ).fetchone() is not None


# --- Reads for the website --------------------------------------------------------


def export_pages(chat_id, user_id):
    """The chat's title and its live pages with their Markdown, for exporting the wiki."""
    with connection() as conn:
        chat = conn.execute("SELECT title FROM chats WHERE id = %s AND user_id = %s", (chat_id, user_id)).fetchone()
        pages = conn.execute(
            """
            SELECT slug, title, page_type, content FROM wiki_pages
            WHERE chat_id = %s AND user_id = %s AND deleted_at IS NULL
            """,
            (chat_id, user_id),
        ).fetchall()
    return (chat["title"] if chat else None), [dict(page) for page in pages]


def _iso(value):
    return value.isoformat() if value else None


def overview(chat_id, user_id):
    """The chat's live pages (index entries), open conflicts and wiki jobs."""
    with connection() as conn:
        pages = conn.execute(
            """
            SELECT p.slug, p.title, p.page_type, p.summary, p.version, p.updated_at,
                   (SELECT COUNT(*) FROM wiki_claims c WHERE c.page_id = p.id AND c.status = 'disputed') AS disputed
            FROM wiki_pages p
            WHERE p.chat_id = %s AND p.user_id = %s AND p.deleted_at IS NULL
            ORDER BY p.page_type, lower(p.title)
            """,
            (chat_id, user_id),
        ).fetchall()
        jobs = conn.execute(
            """
            SELECT j.document_id, j.kind, j.status, j.stage, j.progress, j.error, j.created_at, j.finished_at
            FROM wiki_jobs j
            WHERE j.chat_id = %s AND j.user_id = %s
            ORDER BY j.created_at, j.id
            """,
            (chat_id, user_id),
        ).fetchall()
    return {
        "pages": [
            {
                "slug": page["slug"],
                "title": page["title"],
                "page_type": page["page_type"],
                "summary": page["summary"],
                "version": page["version"],
                "updated_at": _iso(page["updated_at"]),
                # Each conflict involves two disputed facts.
                "conflicts": page["disputed"] // 2,
            }
            for page in pages
        ],
        "jobs": [
            {
                "document_id": str(job["document_id"]) if job["document_id"] else None,
                "kind": job["kind"],
                "status": job["status"],
                "stage": job["stage"],
                "progress": job["progress"],
                "error": job["error"],
                "created_at": _iso(job["created_at"]),
                "finished_at": _iso(job["finished_at"]),
            }
            for job in jobs
        ],
    }


def _serialize_claim(claim):
    return {
        "claim_key": claim["claim_key"],
        "statement": claim["statement"],
        "value": claim["value"],
        "effective_date": claim["effective_date"],
        "status": claim["status"],
        "superseded_at": _iso(claim["superseded_at"]),
        "reason_type": claim["supersede_reason_type"],
        "reason": claim["supersede_reason"],
        "conflict_note": claim["conflict_note"],
        # Let the website pair conflicting facts and say which of the two the user chose.
        "id": str(claim["id"]),
        "conflict_with": str(claim["conflict_with"]) if claim.get("conflict_with") else None,
        "restored_at": _iso(claim.get("restored_at")),
        "restore_reason": claim.get("restore_reason"),
        "sources": [
            {"document_id": source["document_id"], "label": wiki_format.source_label(source)}
            for source in claim["sources"]
        ],
    }


def page(chat_id, user_id, slug):
    """A page (removed pages too, so their history stays readable) with its links, facts and versions."""
    with connection() as conn:
        row = _page_row(conn, chat_id, user_id, slug)
        if row is None:
            return None
        links = conn.execute(
            """
            SELECT p.slug, p.title FROM wiki_links l JOIN wiki_pages p ON p.id = l.to_page_id
            WHERE l.from_page_id = %s AND l.user_id = %s ORDER BY lower(p.title)
            """,
            (row["id"], user_id),
        ).fetchall()
        backlinks = conn.execute(
            """
            SELECT p.slug, p.title FROM wiki_links l JOIN wiki_pages p ON p.id = l.from_page_id
            WHERE l.to_page_id = %s AND l.user_id = %s AND p.deleted_at IS NULL ORDER BY lower(p.title)
            """,
            (row["id"], user_id),
        ).fetchall()
        versions = conn.execute(
            """
            SELECT version, changed_at, reason FROM wiki_page_versions
            WHERE page_id = %s AND user_id = %s ORDER BY version DESC
            """,
            (row["id"], user_id),
        ).fetchall()
        claims = page_claims(conn, chat_id, user_id, row["id"])
    return {
        "slug": row["slug"],
        "title": row["title"],
        "page_type": row["page_type"],
        "summary": row["summary"],
        "content": row["content"],
        "version": row["version"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "removed": row["deleted_at"] is not None,
        "links": [dict(link) for link in links],
        "backlinks": [dict(link) for link in backlinks],
        "claims": [_serialize_claim(claim) for claim in claims],
        "versions": [
            {"version": v["version"], "changed_at": _iso(v["changed_at"]), "reason": v["reason"]} for v in versions
        ],
    }


def page_version(chat_id, user_id, slug, version):
    """One saved version of a page: its title, summary and content at the time."""
    with connection() as conn:
        row = conn.execute(
            """
            SELECT v.version, v.title, v.summary, v.content, v.changed_at, v.reason
            FROM wiki_page_versions v JOIN wiki_pages p ON p.id = v.page_id
            WHERE p.chat_id = %s AND p.user_id = %s AND p.slug = %s AND v.version = %s AND v.user_id = %s
            """,
            (chat_id, user_id, slug, version, user_id),
        ).fetchone()
    if row is None:
        return None
    return {**dict(row), "changed_at": _iso(row["changed_at"])}


def changelog(chat_id, user_id, limit=200):
    with connection() as conn:
        entries = changelog_entries(conn, chat_id, user_id, limit)
    return [
        {
            **entry,
            "created_at": _iso(entry["created_at"]),
            "document_id": str(entry["document_id"]) if entry["document_id"] else None,
        }
        for entry in entries
    ]
