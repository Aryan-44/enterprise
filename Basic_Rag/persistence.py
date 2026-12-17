import os
from uuid import UUID

import numpy as np
from psycopg.types.json import Jsonb

from .citations import clarifying_question
from .db import connection
from .wiki import store as wiki_store

TITLE_LENGTH = 36

# Every function takes the signed-in user's ID and only touches rows that user
# owns. Someone else's chat or document behaves exactly like one that does not
# exist, so its existence is never revealed.


def parse_id(value):
    """Return the UUID for a client-supplied ID, or None if it is not a valid UUID."""
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _serialize_chat(row, messages, documents):
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
        "messages": [_serialize_message(message) for message in messages],
        "uploadedDocuments": [
            {"documentId": str(document["id"]), "filename": document["filename"]}
            for document in documents
        ],
    }


def _serialize_message(message):
    serialized = {
        "role": message["role"],
        "content": message["content"],
        "created_at": message["created_at"].isoformat(),
    }
    if message.get("citations") is not None:
        serialized["citations"] = message["citations"]
    if message["role"] == "assistant":
        serialized["needs_clarification"] = clarifying_question(message["content"]) is not None
    return serialized


def create_chat(chat_id, user_id):
    with connection() as conn:
        conn.execute("INSERT INTO chats (id, user_id) VALUES (%s, %s)", (chat_id, user_id))
    return get_chat(chat_id, user_id)


def chat_exists(chat_id, user_id):
    chat_uuid = parse_id(chat_id)
    if chat_uuid is None:
        return False
    with connection() as conn:
        return conn.execute(
            "SELECT 1 FROM chats WHERE id = %s AND user_id = %s",
            (chat_uuid, user_id),
        ).fetchone() is not None


def get_chat(chat_id, user_id):
    chat_uuid = parse_id(chat_id)
    if chat_uuid is None:
        return None
    with connection() as conn:
        row = conn.execute(
            "SELECT id, title, created_at, updated_at FROM chats WHERE id = %s AND user_id = %s",
            (chat_uuid, user_id),
        ).fetchone()
        if row is None:
            return None
        messages = conn.execute(
            "SELECT role, content, citations, created_at FROM messages WHERE chat_id = %s ORDER BY id",
            (chat_uuid,),
        ).fetchall()
        documents = conn.execute(
            "SELECT id, filename FROM documents WHERE chat_id = %s AND user_id = %s ORDER BY uploaded_at, id",
            (chat_uuid, user_id),
        ).fetchall()
    return _serialize_chat(row, messages, documents)


def list_chats(user_id):
    with connection() as conn:
        chats = conn.execute(
            """
            SELECT id, title, created_at, updated_at FROM chats
            WHERE user_id = %s
            ORDER BY updated_at DESC, created_at DESC
            """,
            (user_id,),
        ).fetchall()
        if not chats:
            return []
        chat_ids = [chat["id"] for chat in chats]
        messages = conn.execute(
            "SELECT chat_id, role, content, citations, created_at FROM messages WHERE chat_id = ANY(%s) ORDER BY id",
            (chat_ids,),
        ).fetchall()
        documents = conn.execute(
            """
            SELECT id, chat_id, filename FROM documents
            WHERE chat_id = ANY(%s) AND user_id = %s
            ORDER BY uploaded_at, id
            """,
            (chat_ids, user_id),
        ).fetchall()

    messages_by_chat = {chat_id: [] for chat_id in chat_ids}
    for message in messages:
        messages_by_chat[message["chat_id"]].append(message)
    documents_by_chat = {chat_id: [] for chat_id in chat_ids}
    for document in documents:
        documents_by_chat[document["chat_id"]].append(document)
    return [
        _serialize_chat(chat, messages_by_chat[chat["id"]], documents_by_chat[chat["id"]])
        for chat in chats
    ]


def delete_chat(chat_id, user_id):
    """Delete a chat with its messages, documents and chunks. Returns the stored file paths, or None."""
    chat_uuid = parse_id(chat_id)
    if chat_uuid is None:
        return None
    with connection() as conn:
        # Read the file paths first: the documents are deleted with the chat.
        paths = conn.execute(
            "SELECT storage_path FROM documents WHERE chat_id = %s AND user_id = %s",
            (chat_uuid, user_id),
        ).fetchall()
        deleted = conn.execute(
            "DELETE FROM chats WHERE id = %s AND user_id = %s RETURNING id",
            (chat_uuid, user_id),
        ).fetchone()
        if deleted is None:
            return None
    return [row["storage_path"] for row in paths]


def get_messages(chat_id, user_id, limit=20):
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM (
                SELECT m.id, m.role, m.content FROM messages m
                JOIN chats c ON c.id = m.chat_id
                WHERE m.chat_id = %s AND c.user_id = %s
                ORDER BY m.id DESC LIMIT %s
            ) recent ORDER BY id
            """,
            (parse_id(chat_id), user_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def add_exchange(chat_id, user_id, question, answer, citations=None):
    """Save a question and its answer together, so a failed answer leaves no orphan question."""
    with connection() as conn:
        updated = conn.execute(
            """
            UPDATE chats
            SET title = CASE WHEN title = 'New chat' THEN %s ELSE title END,
                updated_at = now()
            WHERE id = %s AND user_id = %s
            RETURNING id
            """,
            (question.strip()[:TITLE_LENGTH], chat_id, user_id),
        ).fetchone()
        if updated is None:
            return False
        conn.execute(
            """
            INSERT INTO messages (chat_id, role, content, citations)
            VALUES (%s, 'user', %s, NULL), (%s, 'assistant', %s, %s)
            """,
            (chat_id, question, chat_id, answer, Jsonb(citations or [])),
        )
    return True


def count_chat_documents(chat_id, user_id):
    with connection() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS count FROM documents WHERE chat_id = %s AND user_id = %s",
            (parse_id(chat_id), user_id),
        ).fetchone()["count"]


def find_documents_by_hash(user_id, sha256):
    """The user's documents with this content hash, oldest first."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, chat_id FROM documents WHERE user_id = %s AND sha256 = %s ORDER BY uploaded_at",
            (user_id, sha256),
        ).fetchall()
    return [dict(row) for row in rows]


def add_document(document, chunks, embeddings, max_documents, copy_chunks_from=None, queue_wiki=False):
    """Insert a document and its chunks in one transaction.

    With copy_chunks_from, the chunks and embeddings of that existing document of
    the same user are copied instead of inserting new ones. With queue_wiki, a job to
    add the document to the chat's wiki is queued in the same transaction, so every
    saved document gets exactly one.

    Returns "added", "chat_not_found" or "too_many_documents". The chat row is
    locked so two simultaneous uploads cannot both pass the limit.
    """
    chat_id, user_id = document.get("chat_id"), document.get("user_id")
    with connection() as conn:
        # IS NOT DISTINCT FROM lets the SQLite migration (user_id None) add documents
        # to chats that have no owner yet; the API always passes a real user ID.
        chat = conn.execute(
            "SELECT id FROM chats WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE",
            (chat_id, user_id),
        ).fetchone()
        if chat is None:
            return "chat_not_found"
        count = conn.execute(
            "SELECT COUNT(*) AS count FROM documents WHERE chat_id = %s",
            (chat_id,),
        ).fetchone()["count"]
        if count >= max_documents:
            return "too_many_documents"

        conn.execute(
            """
            INSERT INTO documents (
                id, chat_id, user_id, filename, source_type, source_url, storage_path,
                content_type, size_bytes, sha256, chunk_count, overview
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                document["id"],
                chat_id,
                user_id,
                document["filename"],
                document["source_type"],
                document.get("source_url"),
                document["storage_path"],
                document.get("content_type"),
                document.get("size_bytes"),
                document.get("sha256"),
                0 if copy_chunks_from else len(chunks),
                document.get("overview"),
            ),
        )
        if copy_chunks_from:
            copied = conn.execute(
                """
                INSERT INTO chunks (document_id, chat_id, user_id, chunk_index, page_number, heading, content, embedding)
                SELECT %s, %s, %s, chunk_index, page_number, heading, content, embedding
                FROM chunks WHERE document_id = %s AND user_id = %s
                """,
                (document["id"], chat_id, user_id, copy_chunks_from, user_id),
            ).rowcount
            conn.execute(
                """
                UPDATE documents SET chunk_count = %s,
                    overview = (SELECT overview FROM documents WHERE id = %s AND user_id = %s)
                WHERE id = %s
                """,
                (copied, copy_chunks_from, user_id, document["id"]),
            )
        else:
            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO chunks (document_id, chat_id, user_id, chunk_index, page_number, heading, content, embedding)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            document["id"],
                            chat_id,
                            user_id,
                            index,
                            chunk["page_number"],
                            chunk.get("heading"),
                            chunk["chunk"],
                            np.asarray(embedding, dtype=np.float32),
                        )
                        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings))
                    ],
                )
        conn.execute(
            """
            UPDATE chats
            SET title = CASE WHEN title = 'New chat' THEN %s ELSE title END,
                updated_at = now()
            WHERE id = %s
            """,
            (os.path.splitext(document["filename"])[0][:TITLE_LENGTH], chat_id),
        )
        if queue_wiki:
            wiki_store.enqueue_job(conn, chat_id, user_id, "ingest", document["id"])
    return "added"


def get_document(document_id, user_id):
    document_uuid = parse_id(document_id)
    if document_uuid is None:
        return None
    with connection() as conn:
        row = conn.execute(
            "SELECT id, chat_id, filename, storage_path FROM documents WHERE id = %s AND user_id = %s",
            (document_uuid, user_id),
        ).fetchone()
    return dict(row) if row else None


def delete_document(document_id, user_id):
    """Delete a document and its chunks. Returns its stored file path, or None if the user has no such document.

    If the chat's wiki used the document, a job to take it out of the wiki is queued in
    the same transaction (it runs whenever the wiki worker is on).
    """
    document_uuid = parse_id(document_id)
    if document_uuid is None:
        return None
    with connection() as conn:
        row = conn.execute(
            "DELETE FROM documents WHERE id = %s AND user_id = %s RETURNING storage_path, chat_id, filename",
            (document_uuid, user_id),
        ).fetchone()
        if row:
            wiki_store.enqueue_removal(conn, row["chat_id"], user_id, document_uuid, row["filename"])
    return row["storage_path"] if row else None


def document_overviews(chat_id, user_id):
    """ID, filename and overview of each document in the chat, in upload order."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, filename, overview FROM documents WHERE chat_id = %s AND user_id = %s ORDER BY uploaded_at, id",
            (chat_id, user_id),
        ).fetchall()
    return [dict(row) for row in rows]


def document_chunks(document_id, user_id):
    """A document's chunks in order, as {"heading", "chunk"} (enough to build its overview)."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT heading, content FROM chunks WHERE document_id = %s AND user_id = %s ORDER BY chunk_index",
            (document_id, user_id),
        ).fetchall()
    return [{"heading": row["heading"], "chunk": row["content"]} for row in rows]


def set_overview(document_id, user_id, overview):
    with connection() as conn:
        conn.execute(
            "UPDATE documents SET overview = %s WHERE id = %s AND user_id = %s",
            (overview, document_id, user_id),
        )


def search_candidates(chat_id, user_id, query_embedding, query_text, limit, per_document=0, identifiers=()):
    """The chat's best chunks by vector similarity and by keyword match, with both ranks.

    Besides the chat-wide top `limit` of each search, every document's own top
    `per_document` matches are included, so a small document always has candidates.

    Keyword search ORs the query's meaningful words, so a passage matching some of
    them still counts, and ranks with length normalisation so a short passage that
    names the exact term beats a long one that mentions it in passing.

    Chunks of a section whose own heading names one of `identifiers` (record IDs
    such as ADR-003) are included too, ranked in document order: the section that
    defines a record is what a question about it needs, while passages that only
    mention the ID can outnumber it in both other searches.
    """
    with connection() as conn:
        rows = conn.execute(
            """
            WITH vector_ranked AS (
                SELECT id,
                       row_number() OVER (ORDER BY embedding <=> %(query)s) AS vector_rank,
                       row_number() OVER (PARTITION BY document_id ORDER BY embedding <=> %(query)s) AS document_rank
                FROM chunks
                WHERE chat_id = %(chat_id)s AND user_id = %(user_id)s
            ),
            vector AS (
                SELECT id, vector_rank FROM vector_ranked
                WHERE vector_rank <= %(limit)s OR document_rank <= %(per_document)s
            ),
            terms AS (
                SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
                FROM unnest(tsvector_to_array(to_tsvector('english', %(text)s))) AS lexeme
                WHERE lexeme !~ %(unsafe_lexeme)s
            ),
            keyword_ranked AS (
                SELECT c.id,
                       row_number() OVER (ORDER BY ts_rank(c.search_vector, terms.query, 1) DESC) AS keyword_rank,
                       row_number() OVER (
                           PARTITION BY c.document_id ORDER BY ts_rank(c.search_vector, terms.query, 1) DESC
                       ) AS document_rank
                FROM chunks c, terms
                WHERE c.chat_id = %(chat_id)s AND c.user_id = %(user_id)s
                  AND terms.query IS NOT NULL AND c.search_vector @@ terms.query
            ),
            keyword AS (
                SELECT id, keyword_rank FROM keyword_ranked
                WHERE keyword_rank <= %(limit)s OR document_rank <= %(per_document)s
            ),
            section AS (
                SELECT id, row_number() OVER (ORDER BY document_id, chunk_index) AS section_rank
                FROM chunks c
                WHERE c.chat_id = %(chat_id)s AND c.user_id = %(user_id)s
                  AND cardinality(%(identifiers)s::text[]) > 0
                  AND EXISTS (
                      SELECT 1 FROM unnest(%(identifiers)s::text[]) AS identifier
                      -- The last part of the heading path is the chunk's own section.
                      WHERE regexp_replace(c.heading, '^.* > ', '') ~* ('\\m' || identifier || '\\M')
                  )
                LIMIT %(limit)s
            )
            SELECT c.id, c.chunk_index, c.page_number, c.heading, c.content,
                   d.id AS document_id, d.filename, d.source_url,
                   1 - (c.embedding <=> %(query)s) AS similarity,
                   vector.vector_rank, keyword.keyword_rank, section.section_rank
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            LEFT JOIN vector ON vector.id = c.id
            LEFT JOIN keyword ON keyword.id = c.id
            LEFT JOIN section ON section.id = c.id
            WHERE c.chat_id = %(chat_id)s AND c.user_id = %(user_id)s
              AND (vector.id IS NOT NULL OR keyword.id IS NOT NULL OR section.id IS NOT NULL)
            """,
            {
                "query": np.asarray(query_embedding, dtype=np.float32).reshape(-1),
                "text": query_text,
                # Quotes and backslashes would need escaping inside a tsquery; such words are skipped.
                "unsafe_lexeme": r"['\\]",
                "chat_id": chat_id,
                "user_id": user_id,
                "limit": limit,
                "per_document": per_document,
                "identifiers": list(identifiers),
            },
        ).fetchall()
    return [
        {
            "chunk_id": row["id"],
            "chunk_index": row["chunk_index"],
            "document_id": str(row["document_id"]),
            "source": row["filename"],
            "page_number": row["page_number"],
            "heading": row["heading"],
            "source_url": row["source_url"],
            "similarity": float(row["similarity"]),
            "vector_rank": row["vector_rank"],
            "keyword_rank": row["keyword_rank"],
            "section_rank": row["section_rank"],
            "text_chunk": row["content"],
        }
        for row in rows
    ]


def assign_unowned(user_id):
    """Give every chat without an owner (from before sign-in) to user_id. Returns the number of chats."""
    with connection() as conn:
        chats = conn.execute(
            "UPDATE chats SET user_id = %s WHERE user_id IS NULL RETURNING id",
            (user_id,),
        ).fetchall()
        chat_ids = [row["id"] for row in chats]
        if chat_ids:
            conn.execute("UPDATE documents SET user_id = %s WHERE chat_id = ANY(%s)", (user_id, chat_ids))
            conn.execute("UPDATE chunks SET user_id = %s WHERE chat_id = ANY(%s)", (user_id, chat_ids))
    return len(chat_ids)


def list_all_documents():
    """Every document, for maintenance scripts (not filtered by user)."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, user_id, chat_id, filename, storage_path FROM documents ORDER BY uploaded_at"
        ).fetchall()
    return [dict(row) for row in rows]


def replace_chunks(document_id, chunks, embeddings, overview=None):
    """Swap a document's chunks for newly computed ones in one transaction."""
    with connection() as conn:
        document = conn.execute(
            "SELECT chat_id, user_id FROM documents WHERE id = %s FOR UPDATE",
            (document_id,),
        ).fetchone()
        if document is None:
            return False
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO chunks (document_id, chat_id, user_id, chunk_index, page_number, heading, content, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        document_id,
                        document["chat_id"],
                        document["user_id"],
                        index,
                        chunk["page_number"],
                        chunk.get("heading"),
                        chunk["chunk"],
                        np.asarray(embedding, dtype=np.float32),
                    )
                    for index, (chunk, embedding) in enumerate(zip(chunks, embeddings))
                ],
            )
        conn.execute(
            "UPDATE documents SET chunk_count = %s, overview = %s WHERE id = %s",
            (len(chunks), overview, document_id),
        )
    return True
