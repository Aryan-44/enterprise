"""The document pipeline shared by the API and the evaluation script."""
import hashlib
import logging
import os
import re
import tempfile
import time
from uuid import uuid4
from zipfile import BadZipFile

from pypdf.errors import PdfReadError

from . import config, ocr, persistence, rerank
from .citations import clarifying_question, extract_citations
from .embeddings import get_embeddings, question_embedding, unload_model as unload_embedding_model
from .errors import ApiError
from .main import load_chunks
from .metrics import memory_usage
from .parsing import build_overview, embedding_text
from .prompt import build_messages, build_rewrite_messages
from .storage import CONTENT_TYPES
from .validation import check_chunk_count

logger = logging.getLogger(__name__)


def parse_file(data, extension, filename, ocr=None):
    """Extract and chunk an uploaded PDF or DOCX; ocr reads scanned PDF pages."""
    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = os.path.join(temp_dir, f"upload{extension}")
        with open(temp_path, "wb") as temp_file:
            temp_file.write(data)
        try:
            return load_chunks(temp_path, ocr)
        except (PdfReadError, BadZipFile, KeyError, OSError, ValueError) as error:
            logger.warning("document could not be parsed", extra={"document_name": filename, "error": str(error)})
            raise ApiError(400, "unreadable_document", "The document could not be read.") from error


def delete_files(storage, paths):
    try:
        storage.delete(paths)
    except ApiError:
        # The database rows are already gone; an orphaned file is logged, not shown to the user.
        logger.warning("could not delete stored files", extra={"paths": paths})


def too_many_documents():
    return ApiError(
        400,
        "too_many_documents",
        f"This chat already has the maximum of {config.MAX_DOCUMENTS_PER_CHAT} attached documents.",
    )


def _no_progress(stage, **details):
    pass


def ocr_reader(embedding_lock, progress=_no_progress):
    """Reads scanned PDF pages, one document at a time. OCR and the embedding model do
    not fit in 512 MB together, so OCR takes the embedding lock and unloads the model
    while it runs; the model loads again for the next embedding (a few seconds).
    Questions asked meanwhile wait for the OCR to finish."""

    def read(path, page_numbers):
        total = len(page_numbers)
        if total > config.MAX_OCR_PAGES:
            raise ApiError(
                413,
                "too_many_scanned_pages",
                f"This PDF has {total} scanned pages; at most {config.MAX_OCR_PAGES} can be read. "
                "Split it into smaller files.",
            )
        progress("ocr", done=0, total=total)
        with embedding_lock:
            unload_embedding_model()
            return ocr.read_pages(path, page_numbers, lambda done: progress("ocr", done=done, total=total))

    return read


def ingest(
    storage, embedding_lock, user_id, chat_id, filename, data, extension, source_type, parse, source_url=None,
    progress=_no_progress,
):
    """Add a document to a chat. `parse` returns its chunks and is only called when needed.

    The same content already in this chat is refused; already in another of the
    user's chats, its chunks and embeddings are reused instead of computed again.
    `progress` is called with each stage as it starts: "parsing", then "ocr" for each
    scanned page (with done and total), "embedding" and "saving".
    `parse(ocr)` returns the chunks, with ocr a reader for scanned PDF pages.
    """
    sha256 = hashlib.sha256(data).hexdigest()
    existing = persistence.find_documents_by_hash(user_id, sha256)
    if any(document["chat_id"] == chat_id for document in existing):
        raise ApiError(409, "already_attached", "This file is already attached to this chat.")
    if existing:
        logger.info("reusing chunks of an identical document", extra={"source_document_id": str(existing[0]["id"])})
        return store_document(
            storage, embedding_lock, user_id, chat_id, filename, data, extension, None, source_type, source_url,
            copy_from=existing[0]["id"], progress=progress,
        )
    progress("parsing")
    chunks = parse(ocr_reader(embedding_lock, progress))
    return store_document(
        storage, embedding_lock, user_id, chat_id, filename, data, extension, chunks, source_type, source_url,
        progress=progress,
    )


def store_document(
    storage, embedding_lock, user_id, chat_id, filename, data, extension, chunks, source_type, source_url=None,
    copy_from=None, progress=_no_progress,
):
    """Embed a parsed document (or copy an identical one's chunks), save the original and its chunks."""
    document_id = uuid4()
    embeddings = None
    if copy_from is None:
        if not chunks:
            raise ApiError(422, "no_text", "No readable text was found in the document.")
        check_chunk_count(chunks)
        for chunk in chunks:
            chunk["source"] = filename
        progress("embedding")
        started = time.perf_counter()
        with embedding_lock:
            embeddings = get_embeddings(chunks)
        logger.info(
            "document embedded",
            extra={
                "document_id": str(document_id),
                "chunks": len(chunks),
                "duration_ms": round((time.perf_counter() - started) * 1000),
                **memory_usage(),
            },
        )

    progress("saving")
    storage_path = f"{user_id}/{chat_id}/{document_id}{extension}"
    storage.upload(storage_path, data, CONTENT_TYPES[extension])
    document = {
        "id": document_id,
        "chat_id": chat_id,
        "user_id": user_id,
        "filename": filename,
        "source_type": source_type,
        "source_url": source_url,
        "storage_path": storage_path,
        "content_type": CONTENT_TYPES[extension],
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        # A copied document takes the overview of the one it copies.
        "overview": None if copy_from else build_overview(chunks),
    }
    try:
        result = persistence.add_document(
            document, chunks, embeddings, config.MAX_DOCUMENTS_PER_CHAT, copy_chunks_from=copy_from,
            queue_wiki=config.WIKI_ENABLED,
        )
    except Exception:
        delete_files(storage, [storage_path])
        raise
    if result != "added":
        delete_files(storage, [storage_path])
        if result == "chat_not_found":
            raise ApiError(404, "chat_not_found", "Chat not found.")
        raise too_many_documents()
    added = {"document_id": str(document_id), "filename": filename}
    if config.WIKI_ENABLED:
        added["wiki_status"] = "queued"
    return added


RRF_K = 60
# Record IDs such as ADR-003, INC-212 or FP-14 (letters, a hyphen, digits).
IDENTIFIER = re.compile(r"\b[A-Za-z]{2,10}-\d{1,6}\b")
# Hyphens that look like "-" but are other characters, which models sometimes write.
_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-"})


# A section whose own heading names the record asked about is strong evidence, so it
# counts as much as matching both other searches.
FUSION_WEIGHTS = {"vector_rank": 1.0, "keyword_rank": 1.0, "section_rank": 2.0}


def identifiers(query):
    return list(dict.fromkeys(match.upper() for match in IDENTIFIER.findall(query)))


def fuse(candidates):
    """Order candidates by reciprocal rank fusion of their vector, keyword and section ranks."""
    for candidate in candidates:
        candidate["fused_score"] = sum(
            weight / (RRF_K + candidate[rank]) for rank, weight in FUSION_WEIGHTS.items() if candidate.get(rank)
        )
    return sorted(candidates, key=lambda candidate: candidate["fused_score"], reverse=True)


def document_overviews(user_id, chat_id):
    """The chat's documents with their overviews, building any that are missing.

    Documents added before overviews existed get one from their stored chunks the
    first time it is needed, so no re-index is required.
    """
    documents = persistence.document_overviews(chat_id, user_id)
    for document in documents:
        if not document["overview"]:
            overview = build_overview(persistence.document_chunks(document["id"], user_id))
            if overview:
                persistence.set_overview(document["id"], user_id, overview)
                document["overview"] = overview
    return documents


def balance(ranked, limit, per_document):
    """The top `limit` of a ranked list, with at least `per_document` from each document.

    Each document's best passages are reserved first, the remaining places go by
    rank, and the result keeps the original order. With several documents in a
    chat, a long one would otherwise fill every place and hide the others.
    """
    documents = list(dict.fromkeys(candidate["document_id"] for candidate in ranked))
    per_document = min(per_document, limit // len(documents)) if documents else 0
    chosen = set()
    for document_id in documents:
        own = [index for index, candidate in enumerate(ranked) if candidate["document_id"] == document_id]
        chosen.update(own[:per_document])
    for index in range(len(ranked)):
        if len(chosen) >= limit:
            break
        chosen.add(index)
    return [ranked[index] for index in sorted(chosen)]


def retrieve(embedding_lock, user_id, chat_id, query):
    """The passages most relevant to a query: vector and keyword search, fused, optionally
    reranked, and balanced so every document in the chat is represented."""
    query = query.translate(_HYPHENS)
    with embedding_lock:
        query_vector = question_embedding(query)
    candidates = persistence.search_candidates(
        chat_id,
        user_id,
        query_vector,
        query,
        config.RAG_CANDIDATES,
        per_document=config.RAG_MIN_PER_DOCUMENT,
        identifiers=identifiers(query),
    )
    candidates = [
        candidate
        for candidate in candidates
        if candidate["similarity"] >= config.RAG_MIN_SIMILARITY
        or candidate["keyword_rank"]
        or candidate.get("section_rank")
    ]
    ranked = fuse(candidates)
    if config.RERANK_ENABLED and ranked:
        ranked = balance(ranked, config.RERANK_CANDIDATES, config.RAG_MIN_PER_DOCUMENT)
        with embedding_lock:
            scores = rerank.score(query, [embedding_text({"heading": c["heading"], "chunk": c["text_chunk"]}) for c in ranked])
        for candidate, value in zip(ranked, scores):
            candidate["rerank_score"] = value
        ranked.sort(key=lambda candidate: candidate["rerank_score"], reverse=True)
    return balance(ranked, config.RAG_TOP_K, config.RAG_MIN_PER_DOCUMENT)


NOT_FOUND_ANSWER = (
    "I couldn't find this in the attached documents.\n"
    "Question for you: Could you describe what you're looking for in other words, "
    "or tell me which document it should be in?"
)
REWRITE_HISTORY_MESSAGES = 6
MAX_QUERY_LENGTH = 500


def search_query(llm, question, history):
    """A standalone search query for a follow-up question; the question itself when there is no history."""
    if not history:
        return question
    try:
        rewritten = llm.complete(
            build_rewrite_messages(question, history[-REWRITE_HISTORY_MESSAGES:]),
            reasoning_effort="low",
            max_completion_tokens=1024,
        )
    except ApiError as error:
        # Retrieval with the original wording still works, just less precisely.
        logger.warning("follow-up rewrite failed", extra={"error_code": error.error_code})
        return question
    rewritten = " ".join(rewritten.split()).strip("\"'")
    return rewritten if 0 < len(rewritten) <= MAX_QUERY_LENGTH else question


def find_passages(llm, embedding_lock, user_id, chat_id, question, history):
    """The search query for a question (rewritten for follow-ups) and the passages it retrieves."""
    query = search_query(llm, question, history)
    retrieved = retrieve(embedding_lock, user_id, chat_id, query)
    logger.info(
        "retrieval",
        extra={
            "chat_id": str(chat_id),
            "chunks": len(retrieved),
            "top_k": config.RAG_TOP_K,
            "rewritten": query != question,
        },
    )
    return query, retrieved


def answer_question(llm, embedding_lock, user_id, chat_id, question, history):
    """Retrieve passages for a question and ask the model.

    Returns the answer, its citations, the passages retrieved and the search query used.
    """
    query, retrieved = find_passages(llm, embedding_lock, user_id, chat_id, question, history)
    if not retrieved:
        # Nothing to ground an answer in, so the model is not asked to guess.
        return {
            "answer": NOT_FOUND_ANSWER,
            "citations": [],
            "needs_clarification": True,
            "retrieved": [],
            "search_query": query,
        }

    documents = document_overviews(user_id, chat_id)
    answer = llm.complete(build_messages(retrieved, question, history, documents))
    answer, citations = extract_citations(answer, retrieved)
    return {
        "answer": answer,
        "citations": citations,
        "needs_clarification": clarifying_question(answer) is not None,
        "retrieved": retrieved,
        "search_query": query,
    }


def stream_answer(llm, retrieved, question, history, documents=None):
    """Generate an answer from already retrieved passages, piece by piece.

    Yields ("token", text) while the answer is written, ("heartbeat", None) while
    the model is still reasoning, and finally ("done", {"answer", "citations"}).
    """
    if not retrieved:
        yield "token", NOT_FOUND_ANSWER
        yield "done", {"answer": NOT_FOUND_ANSWER, "citations": [], "needs_clarification": True}
        return
    parts = []
    for piece in llm.stream(build_messages(retrieved, question, history, documents)):
        if piece:
            parts.append(piece)
            yield "token", piece
        else:
            yield "heartbeat", None
    answer, citations = extract_citations("".join(parts).strip(), retrieved)
    yield "done", {
        "answer": answer,
        "citations": citations,
        "needs_clarification": clarifying_question(answer) is not None,
    }
