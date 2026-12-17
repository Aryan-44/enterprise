"""Copy chats, messages and documents from the old SQLite data folder into Postgres and file storage.

Run from the project root once DATABASE_URL (and SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY
for Supabase Storage) are set:

    python -m Basic_Rag.migrate_sqlite            # reads ./data
    python -m Basic_Rag.migrate_sqlite path/to/data

Safe to re-run: chats and documents that already exist in Postgres are skipped.
"""
import argparse
import hashlib
import logging
import os
import sqlite3
import sys

from . import config, db, persistence
from .embeddings import get_embeddings
from .logging_setup import configure_logging
from .main import load_chunks
from .storage import CONTENT_TYPES, create_storage

logger = logging.getLogger("rag.migrate")


def _timestamp(value):
    # SQLite's CURRENT_TIMESTAMP is UTC without a zone.
    return f"{value}+00" if value else None


def _find_file(stored_path, data_dir):
    if stored_path and os.path.isfile(stored_path):
        return stored_path
    candidate = os.path.join(data_dir, "uploads", os.path.basename(stored_path or ""))
    return candidate if os.path.isfile(candidate) else None


def migrate(data_dir):
    sqlite_path = os.path.join(data_dir, "rag.sqlite3")
    if not os.path.isfile(sqlite_path):
        raise SystemExit(f"No SQLite database found at {sqlite_path}")

    source = sqlite3.connect(sqlite_path)
    source.row_factory = sqlite3.Row
    storage = create_storage()
    summary = {"chats": 0, "messages": 0, "documents": 0, "skipped_documents": 0}

    for chat in source.execute("SELECT id, title, created_at, updated_at FROM chats ORDER BY created_at").fetchall():
        chat_id = persistence.parse_id(chat["id"])
        with db.connection() as conn:
            inserted = conn.execute(
                """
                INSERT INTO chats (id, title, created_at, updated_at)
                VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING
                """,
                (chat_id, chat["title"], _timestamp(chat["created_at"]), _timestamp(chat["updated_at"])),
            ).rowcount
            if not inserted:
                logger.info("chat already migrated", extra={"chat_id": str(chat_id)})
                continue
            messages = source.execute(
                "SELECT role, content, created_at FROM messages WHERE chat_id = ? ORDER BY id",
                (chat["id"],),
            ).fetchall()
            for message in messages:
                conn.execute(
                    "INSERT INTO messages (chat_id, role, content, created_at) VALUES (%s, %s, %s, %s)",
                    (chat_id, message["role"], message["content"], _timestamp(message["created_at"])),
                )
        summary["chats"] += 1
        summary["messages"] += len(messages)

        documents = source.execute(
            "SELECT id, filename, file_path FROM documents WHERE chat_id = ? ORDER BY uploaded_at, id",
            (chat["id"],),
        ).fetchall()
        for document in documents:
            path = _find_file(document["file_path"], data_dir)
            extension = os.path.splitext(path or "")[1].lower()
            if not path or extension not in CONTENT_TYPES:
                logger.warning("document file missing, skipped", extra={"document": document["filename"]})
                summary["skipped_documents"] += 1
                continue

            chunks = load_chunks(path)
            if not chunks:
                logger.warning("no readable text, skipped", extra={"document": document["filename"]})
                summary["skipped_documents"] += 1
                continue
            for chunk in chunks:
                chunk["source"] = document["filename"]
            with open(path, "rb") as stored_file:
                data = stored_file.read()

            document_id = persistence.parse_id(document["id"])
            storage_path = f"{chat_id}/{document_id}{extension}"
            storage.upload(storage_path, data, CONTENT_TYPES[extension])
            persistence.add_document(
                {
                    "id": document_id,
                    "chat_id": chat_id,
                    "filename": document["filename"],
                    "source_type": "url" if extension == ".txt" else "file",
                    "storage_path": storage_path,
                    "content_type": CONTENT_TYPES[extension],
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
                chunks,
                get_embeddings(chunks),
                max_documents=len(documents),
            )
            summary["documents"] += 1
            logger.info("document migrated", extra={"document": document["filename"], "chunks": len(chunks)})

        # Adding documents bumps updated_at; restore the original so chat order is kept.
        with db.connection() as conn:
            conn.execute(
                "UPDATE chats SET title = %s, updated_at = %s WHERE id = %s",
                (chat["title"], _timestamp(chat["updated_at"]), chat_id),
            )

    logger.info("migration finished", extra=summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("data_dir", nargs="?", default=os.path.join(config.PROJECT_ROOT, "data"))
    args = parser.parse_args()
    configure_logging(config.LOG_LEVEL)
    if not config.DATABASE_URL:
        sys.exit("Set DATABASE_URL first.")
    summary = migrate(args.data_dir)
    print(
        f"Migrated {summary['chats']} chats, {summary['messages']} messages and "
        f"{summary['documents']} documents ({summary['skipped_documents']} skipped)."
    )
    db.close()


if __name__ == "__main__":
    main()
