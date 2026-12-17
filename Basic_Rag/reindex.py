"""Re-chunk and re-embed every stored document with the current parser.

Run from the project root after deploying parsing or chunking changes:

    python -m Basic_Rag.reindex

Each document is re-processed from its original file in storage and its chunks are
replaced in one transaction, so it stays searchable throughout. Chats and messages
are not touched. Safe to re-run.
"""
import os
import sys
import tempfile
import time

from . import config, db, persistence
from .embeddings import get_embeddings
from .logging_setup import configure_logging
from .main import load_chunks
from .parsing import build_overview
from .storage import create_storage


def reindex():
    storage = create_storage()
    documents = persistence.list_all_documents()
    done = failed = 0
    for document in documents:
        started = time.perf_counter()
        extension = os.path.splitext(document["storage_path"])[1].lower()
        try:
            data = storage.download(document["storage_path"])
            with tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, f"document{extension}")
                with open(path, "wb") as file:
                    file.write(data)
                chunks = load_chunks(path)
            if not chunks:
                raise ValueError("no readable text")
            for chunk in chunks:
                chunk["source"] = document["filename"]
            persistence.replace_chunks(document["id"], chunks, get_embeddings(chunks), build_overview(chunks))
            done += 1
            print(f"  {document['filename'][:60]:60} {len(chunks):4} chunks  {time.perf_counter() - started:5.1f}s")
        except Exception as error:  # keep going; report every document that failed
            failed += 1
            print(f"  {document['filename'][:60]:60} FAILED: {error}")
    print(f"Re-indexed {done} of {len(documents)} documents ({failed} failed).")
    return failed


def main():
    configure_logging("WARNING")
    sys.stdout.reconfigure(encoding="utf-8")
    if not config.DATABASE_URL:
        sys.exit("Set DATABASE_URL first.")
    failed = reindex()
    db.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
