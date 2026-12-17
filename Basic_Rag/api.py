import difflib
import hmac
import json
import logging
import os
import queue
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from threading import Lock
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import iterate_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import config, db, persistence, rag, rerank
from .auth import User, current_user
from .client_ip import client_ip, is_public
from .embeddings import MODEL_NAME, get_embeddings, is_loaded, load_model as load_embedding_model, question_embedding
from .errors import ApiError
from .llm import LlmClient
from .logging_setup import configure_logging, request_id_var, user_id_var
from .metrics import memory_usage
from .rate_limit import RateLimiter
from .storage import create_storage
from .parsing import blocks_to_markdown, chunk_blocks
from .Text_extractors.url_to_text import url_to_blocks
from .validation import validate_upload
from .wiki import format as wiki_format
from .wiki import query as wiki_query
from .wiki.lint import check as wiki_lint_check
from .wiki import store as wiki_store
from .wiki.jobs import WikiWorker

HEALTH_CACHE_SECONDS = 60
MINUTE, HOUR, DAY = 60, 3600, 86400
INTERNAL_ERROR = "Something went wrong on the server. Please try again."
# Also reach the browser through the frontend's /api proxy, which does not add its own.
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "frame-ancestors 'none'",
}

configure_logging(config.LOG_LEVEL)
logger = logging.getLogger("rag.api")


class ChatRequest(BaseModel):
    chat_id: str
    question: str = Field(min_length=1, max_length=4000)


class UrlRequest(BaseModel):
    chat_id: str
    url: str = Field(min_length=1, max_length=2000)


class ResolveRequest(BaseModel):
    # The fact the user says is correct (a "claims" id from the page route) and why.
    keep: str
    note: str = Field(default="", max_length=300)


def warm_up():
    """Load the models in the background at startup, so the first question is not slow."""
    started = time.perf_counter()
    try:
        load_embedding_model()
        if config.RERANK_ENABLED:
            rerank.load_model()
        logger.info(
            "models warmed up",
            extra={"duration_ms": round((time.perf_counter() - started) * 1000), **memory_usage()},
        )
    except ApiError:
        # Logged where it failed; the model is loaded again on first use.
        pass


def start_wiki_worker(embedding_lock):
    """The background worker that writes wiki pages, with its own model setting."""

    def embed_texts(pairs):
        with embedding_lock:
            return get_embeddings([{"heading": heading, "chunk": text} for heading, text in pairs])

    def embed_query(text):
        with embedding_lock:
            return question_embedding(text)

    worker = WikiWorker(LlmClient(model=config.WIKI_LLM_MODEL), embed_texts, embed_query)
    worker.start()
    logger.info("wiki worker started", extra={"model": config.WIKI_LLM_MODEL})
    return worker


def notify_wiki(request):
    """Tell the wiki worker that work was queued, so it starts without waiting."""
    worker = getattr(request.app.state, "wiki_worker", None)
    if worker:
        worker.notify()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.llm = LlmClient()
    app.state.storage = create_storage()
    # Embedding is memory-heavy on a small instance, so run one embedding job at a time.
    app.state.embedding_lock = Lock()
    app.state.health_cache = {}
    app.state.rate_limiter = RateLimiter()
    app.state.ip_rate_limiter = RateLimiter()
    try:
        db.get_pool()
    except ApiError:
        # Keep serving: /api/health reports the problem and requests retry the connection.
        logger.error("starting without a database connection")
    # In a thread so the server answers (and /api/health responds) while models load.
    threading.Thread(target=warm_up, name="warm-up", daemon=True).start()
    app.state.wiki_worker = start_wiki_worker(app.state.embedding_lock) if config.WIKI_ENABLED else None
    yield
    if app.state.wiki_worker:
        app.state.wiki_worker.stop()
    db.close()


def _docs_settings(env):
    """No /docs, /redoc or /openapi.json in production: they list every route to anyone."""
    if env == "production":
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {}


app = FastAPI(title="LLM WIKI API", lifespan=lifespan, **_docs_settings(config.ENV))


def error_response(status_code, error_code, message, headers=None):
    body = {"detail": message, "error_code": error_code}
    request_id = request_id_var.get()
    if request_id:
        body["request_id"] = request_id
    return JSONResponse(status_code=status_code, content=body, headers=headers)


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, error: ApiError):
    return error_response(error.status_code, error.error_code, error.message, error.headers)


HTTP_ERROR_CODES = {404: "not_found", 405: "method_not_allowed"}


# Unknown routes and methods, answered by the framework itself, in the same format as other errors.
@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, error: StarletteHTTPException):
    error_code = HTTP_ERROR_CODES.get(error.status_code, "http_error")
    return error_response(error.status_code, error_code, str(error.detail), getattr(error, "headers", None))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, error: RequestValidationError):
    first = error.errors()[0] if error.errors() else {}
    field = ".".join(str(part) for part in first.get("loc", []) if part != "body")
    message = f"Invalid request: {field} {first.get('msg', '')}".strip() if field else "Invalid request."
    return error_response(422, "invalid_request", message)


# Registered before log_requests, so it runs inside it: refused requests are logged
# and carry a request ID. It runs before any route, so before the sign-in check.
@app.middleware("http")
async def limit_by_address(request: Request, call_next):
    limit = config.RATE_LIMIT_IP_PER_MINUTE
    address = client_ip(request.headers, request.client.host if request.client else None, config.FRONTEND_PROXY_SECRET)
    # Render's own health checks come from internal addresses and must never be refused.
    if limit <= 0 or (request.url.path == "/api/health" and not is_public(address)):
        return await call_next(request)
    try:
        remaining = request.app.state.ip_rate_limiter.hit(
            ("address", address),
            [(limit, MINUTE)],
            message=f"Too many requests from your address ({address}). Please try again in {{wait}}.",
        )
    except ApiError as error:
        logger.warning("address rate limited", extra={"client_ip": address, "path": request.url.path})
        headers = {**error.headers, "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0"}
        return error_response(error.status_code, error.error_code, error.message, headers)
    response = await call_next(request)
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    return response


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid4().hex[:12]
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    try:
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("unhandled error", extra={"method": request.method, "path": request.url.path})
            response = error_response(500, "internal_error", INTERNAL_ERROR)
        duration_ms = round((time.perf_counter() - started) * 1000)
        logger.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        response.headers["X-Request-ID"] = request_id
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response
    finally:
        request_id_var.reset(token)


def _cached_check(name, check):
    cache = app.state.health_cache
    cached = cache.get(name)
    if cached and time.monotonic() - cached[0] < HEALTH_CACHE_SECONDS:
        return cached[1]
    result = check()
    cache[name] = (time.monotonic(), result)
    return result


def _shows_health_details(request):
    token = config.HEALTH_CHECK_TOKEN
    supplied = request.headers.get("x-health-token", "")
    return bool(token) and hmac.compare_digest(supplied.encode(), token.encode())


# Public, so it reveals only the overall status; the browser also calls it to wake
# the backend before signing in. Details need the X-Health-Token header. HEAD is
# allowed for uptime monitors; it gets the same status code without a body.
@app.head("/api/health", include_in_schema=False)
@app.get("/api/health")
def health(request: Request, response: Response):
    checks = {
        "api": {"status": "ok"},
        "database": db.check(),
        "storage": _cached_check("storage", request.app.state.storage.check),
        "llm": _cached_check("llm", request.app.state.llm.check),
        # Loaded in the background at startup; "loaded" is false only for the first moments.
        "embeddings": {"status": "ok", "model": MODEL_NAME, "loaded": is_loaded()},
    }
    # 503 only when requests cannot be served at all; other failures are reported as degraded.
    if checks["database"]["status"] != "ok":
        response.status_code = 503
        status = "unavailable"
    elif any(check["status"] != "ok" for check in checks.values()):
        status = "degraded"
    else:
        status = "ok"
    if not _shows_health_details(request):
        return {"status": status}
    return {"status": status, "checks": checks, "memory": memory_usage()}


def _limit(request, user, action):
    limits = {
        "chat": [(config.RATE_LIMIT_CHAT_PER_MINUTE, MINUTE), (config.RATE_LIMIT_CHAT_PER_DAY, DAY)],
        "ingest": [(config.RATE_LIMIT_UPLOADS_PER_HOUR, HOUR), (config.RATE_LIMIT_UPLOADS_PER_DAY, DAY)],
    }[action]
    request.app.state.rate_limiter.hit((user.id, action), limits)


@app.get("/api/chats")
def list_chats(user: User = Depends(current_user)):
    return persistence.list_chats(user.id)


@app.post("/api/chats", status_code=201)
def create_chat(user: User = Depends(current_user)):
    return persistence.create_chat(uuid4(), user.id)


def _require_chat(chat_id, user):
    if not persistence.chat_exists(chat_id, user.id):
        raise ApiError(404, "chat_not_found", "Chat not found.")
    return persistence.parse_id(chat_id)


@app.delete("/api/chats/{chat_id}")
def remove_chat(chat_id: str, request: Request, user: User = Depends(current_user)):
    paths = persistence.delete_chat(chat_id, user.id)
    if paths is None:
        raise ApiError(404, "chat_not_found", "Chat not found.")
    rag.delete_files(request.app.state.storage, paths)
    return {"removed": True}


def _check_document_limit(chat_id, user):
    if persistence.count_chat_documents(chat_id, user.id) >= config.MAX_DOCUMENTS_PER_CHAT:
        raise rag.too_many_documents()


# The website reads these so its checks and hints match the server's.
@app.get("/api/limits")
def limits(user: User = Depends(current_user)):
    return {
        "max_documents_per_chat": config.MAX_DOCUMENTS_PER_CHAT,
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "wiki_enabled": config.WIKI_ENABLED,
    }


@app.post("/api/documents", status_code=201)
def upload_document(
    request: Request,
    chat_id: str = Form(...),
    file: UploadFile = File(...),
    user: User = Depends(current_user),
):
    chat_uuid = _require_chat(chat_id, user)

    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = os.path.splitext(filename)[1].lower()
    if extension not in {".pdf", ".docx"}:
        raise ApiError(415, "unsupported_file_type", "Upload a PDF or DOCX document.")

    max_size = config.MAX_UPLOAD_MB * 1024 * 1024
    data = file.file.read(max_size + 1)
    if not data:
        raise ApiError(400, "empty_file", "The uploaded document is empty.")
    if len(data) > max_size:
        raise ApiError(413, "file_too_large", f"Documents must be {config.MAX_UPLOAD_MB} MB or smaller.")
    _check_document_limit(chat_uuid, user)
    validate_upload(data, extension)
    _limit(request, user, "ingest")

    def add(progress=rag._no_progress):
        added = rag.ingest(
            request.app.state.storage,
            request.app.state.embedding_lock,
            user.id,
            chat_uuid,
            filename,
            data,
            extension,
            "file",
            parse=lambda ocr: rag.parse_file(data, extension, filename, ocr),
            progress=progress,
        )
        notify_wiki(request)
        return added

    return _stream_ingest(add) if _wants_stream(request) else add()


@app.post("/api/urls", status_code=201)
def add_url(body: UrlRequest, request: Request, user: User = Depends(current_user)):
    chat_uuid = _require_chat(body.chat_id, user)
    _check_document_limit(chat_uuid, user)
    _limit(request, user, "ingest")
    url = body.url.strip()

    def add(progress=rag._no_progress):
        progress("fetching")
        try:
            blocks = url_to_blocks(url)
        except ValueError as error:
            raise ApiError(400, "url_rejected", str(error)) from error
        if not blocks:
            raise ApiError(422, "no_text", "No readable text was found at the URL.")

        parsed_url = urlparse(url)
        filename = f"{parsed_url.netloc}{parsed_url.path or '/'}"
        # Stored as Markdown so the page can be re-chunked later with its structure.
        data = blocks_to_markdown(blocks).encode("utf-8")
        added = rag.ingest(
            request.app.state.storage,
            request.app.state.embedding_lock,
            user.id,
            chat_uuid,
            filename,
            data,
            ".txt",
            "url",
            parse=lambda ocr: chunk_blocks(blocks, filename),
            source_url=url,
            progress=progress,
        )
        notify_wiki(request)
        return added

    return _stream_ingest(add) if _wants_stream(request) else add()


@app.delete("/api/documents/{document_id}")
def remove_document(document_id: str, request: Request, user: User = Depends(current_user)):
    path = persistence.delete_document(document_id, user.id)
    if path is None:
        raise ApiError(404, "document_not_found", "Document not found.")
    rag.delete_files(request.app.state.storage, [path])
    notify_wiki(request)
    return {"removed": True}


# --- Wiki (pages are written by the wiki worker, in the background) ---


def _require_wiki():
    if not config.WIKI_ENABLED:
        raise ApiError(409, "wiki_disabled", "The wiki is turned off on this server.")


@app.post("/api/chats/{chat_id}/wiki/build", status_code=202)
def build_wiki(chat_id: str, request: Request, user: User = Depends(current_user)):
    """Queue the chat's documents that are not in its wiki yet (chats from before the wiki)."""
    _require_wiki()
    chat_uuid = _require_chat(chat_id, user)
    _limit(request, user, "ingest")
    queued = wiki_store.queue_missing(chat_uuid, user.id)
    notify_wiki(request)
    return {"queued": queued}


@app.post("/api/documents/{document_id}/wiki/retry", status_code=202)
def retry_wiki(document_id: str, request: Request, user: User = Depends(current_user)):
    _require_wiki()
    document_uuid = persistence.parse_id(document_id)
    if document_uuid is None or not wiki_store.retry_job(document_uuid, user.id):
        raise ApiError(404, "wiki_job_not_found", "This document has no failed wiki update to retry.")
    notify_wiki(request)
    return {"queued": True}


@app.get("/api/chats/{chat_id}/wiki")
def wiki_overview(chat_id: str, user: User = Depends(current_user)):
    return wiki_store.overview(_require_chat(chat_id, user), user.id)


@app.get("/api/chats/{chat_id}/wiki/pages/{slug}")
def wiki_page(chat_id: str, slug: str, user: User = Depends(current_user)):
    page = wiki_store.page(_require_chat(chat_id, user), user.id, slug)
    if page is None:
        raise ApiError(404, "page_not_found", "Wiki page not found.")
    return page


@app.get("/api/chats/{chat_id}/wiki/pages/{slug}/versions/{version}")
def wiki_page_version(
    chat_id: str, slug: str, version: int, diff_from: int | None = None, user: User = Depends(current_user)
):
    """One version of a page; with diff_from, also the line-by-line changes since that version."""
    chat_uuid = _require_chat(chat_id, user)
    result = wiki_store.page_version(chat_uuid, user.id, slug, version)
    if result is None:
        raise ApiError(404, "version_not_found", "This version of the page was not found.")
    if diff_from is not None:
        older = wiki_store.page_version(chat_uuid, user.id, slug, diff_from)
        if older is None:
            raise ApiError(404, "version_not_found", "The version to compare with was not found.")
        result["diff"] = list(
            difflib.unified_diff(
                older["content"].splitlines(),
                result["content"].splitlines(),
                fromfile=f"version {diff_from}",
                tofile=f"version {version}",
                lineterm="",
            )
        )
    return result


@app.get("/api/chats/{chat_id}/wiki/changelog")
def wiki_changelog(chat_id: str, user: User = Depends(current_user)):
    return wiki_store.changelog(_require_chat(chat_id, user), user.id)


@app.get("/api/chats/{chat_id}/wiki/export")
def wiki_export(chat_id: str, user: User = Depends(current_user)):
    """The whole wiki as one Markdown file, to download."""
    title, pages = wiki_store.export_pages(_require_chat(chat_id, user), user.id)
    if not any(page["page_type"] not in ("index", "changelog") for page in pages):
        raise ApiError(404, "wiki_empty", "This chat's wiki has no pages yet.")
    filename = f"{wiki_format.slugify(title) if title else 'chat'}-wiki.md"
    return Response(
        wiki_format.render_export(title, pages, datetime.now(timezone.utc)),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/chats/{chat_id}/wiki/lint")
def wiki_lint(chat_id: str, user: User = Depends(current_user)):
    """The maintenance report: problems in the wiki with suggested fixes. Changes nothing."""
    return wiki_lint_check(_require_chat(chat_id, user), user.id)


@app.post("/api/chats/{chat_id}/wiki/conflicts/resolve", status_code=202)
def resolve_conflict(chat_id: str, body: ResolveRequest, request: Request, user: User = Depends(current_user)):
    """Settle a conflict with the user's choice; the pages are updated in the background."""
    _require_wiki()
    chat_uuid = _require_chat(chat_id, user)
    keep = persistence.parse_id(body.keep)
    with db.connection() as conn:
        pair = wiki_store.disputed_pair(conn, chat_uuid, user.id, keep) if keep else None
    if pair is None:
        raise ApiError(404, "conflict_not_found", "This conflict was not found or is already settled.")
    _limit(request, user, "ingest")
    wiki_store.queue_resolution(chat_uuid, user.id, {"request": {"keep": str(keep), "note": body.note.strip()}})
    notify_wiki(request)
    return {"queued": True}


@app.post("/api/chat")
def chat(body: ChatRequest, request: Request, user: User = Depends(current_user)):
    question = body.question.strip()
    if not question:
        raise ApiError(422, "empty_question", "Question must not be empty.")

    chat_uuid = _require_chat(body.chat_id, user)
    if persistence.count_chat_documents(chat_uuid, user.id) == 0:
        raise ApiError(
            422,
            "no_documents",
            "Upload a PDF or DOCX document or add a web page to this chat before asking a question.",
        )
    _limit(request, user, "chat")

    history = persistence.get_messages(chat_uuid, user.id, limit=12)
    use_wiki = wiki_query.wiki_ready(user.id, chat_uuid)
    if _wants_stream(request):
        return _stream_chat(request, user, chat_uuid, question, history, use_wiki)
    answer = wiki_query.answer_question if use_wiki else rag.answer_question
    result = with_answer_fields(answer(
        request.app.state.llm,
        request.app.state.embedding_lock,
        user.id,
        chat_uuid,
        question,
        history,
    ))
    persistence.add_exchange(chat_uuid, user.id, question, result["answer"], result["citations"])
    return {name: result[name] for name in ANSWER_FIELDS}


# What an answer returns. answer_source ("wiki", "sources" or "both") and wiki_pages were
# added with the wiki; without it, answers come from the documents' passages.
ANSWER_FIELDS = ("answer", "citations", "needs_clarification", "answer_source", "wiki_pages")


def with_answer_fields(result):
    """An answer from the passages alone, given the fields wiki answers also have."""
    for citation in result["citations"]:
        citation.setdefault("kind", "source")
    result.setdefault("answer_source", "sources")
    result.setdefault("wiki_pages", [])
    return result


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


STREAM_HEADERS = {
    # no-transform stops proxies from compressing (and so buffering) the stream.
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}
HEARTBEAT_SECONDS = 5


def _wants_stream(request):
    return "text/event-stream" in request.headers.get("accept", "")


def _error_event(error, request_id):
    return _sse("error", {"detail": error.message, "error_code": error.error_code, "request_id": request_id})


def _stream_ingest(add):
    """Add a document as server-sent events: a "stage" event as each step starts
    ("fetching" for web pages, then "parsing", "embedding", "saving"), then "done"
    with the same body as the JSON response, or "error".

    Checks that need no parsing run before the response starts, so their failures are
    ordinary JSON errors. The work runs in its own thread and finishes even if the
    browser disconnects, so the document still appears after a reload.
    """
    request_id, user_id = request_id_var.get(), user_id_var.get()
    updates = queue.Queue()

    def work():
        request_id_var.set(request_id)
        user_id_var.set(user_id)
        try:
            updates.put(("done", add(progress=lambda stage, **details: updates.put(("stage", {"stage": stage, **details})))))
        except ApiError as error:
            updates.put(("error", error))
        except Exception:
            logger.exception("adding a document failed")
            updates.put(("error", ApiError(500, "internal_error", INTERNAL_ERROR)))

    def events():
        yield ": stream open\n\n"
        threading.Thread(target=work, name="ingest", daemon=True).start()
        while True:
            try:
                kind, payload = updates.get(timeout=HEARTBEAT_SECONDS)
            except queue.Empty:
                yield ": working\n\n"
                continue
            if kind == "stage":
                yield _sse("stage", payload)
            elif kind == "done":
                yield _sse("done", payload)
                return
            else:
                yield _error_event(payload, request_id)
                return

    return StreamingResponse(iterate_in_threadpool(events()), media_type="text/event-stream", headers=STREAM_HEADERS)


def _stream_chat(request, user, chat_id, question, history, use_wiki=False):
    """Answer as server-sent events: "token" pieces, then "done" with citations, or "error".

    Search (and, for the wiki, choosing its pages) runs before the response starts, so
    its failures are ordinary JSON errors.
    """
    llm = request.app.state.llm
    lock = request.app.state.embedding_lock
    documents = rag.document_overviews(user.id, chat_id)
    if use_wiki:
        prepared = wiki_query.prepare(llm, lock, user.id, chat_id, question, history)
        answer_events = wiki_query.stream_answer(
            llm, lock, user.id, chat_id, question, prepared["query"], history, documents,
            prepared["excerpts"], prepared["pages"], prepared["decisions"],
        )
    else:
        _, retrieved = rag.find_passages(llm, lock, user.id, chat_id, question, history)
        answer_events = rag.stream_answer(llm, retrieved, question, history, documents)
    request_id = request_id_var.get()

    def events():
        last_sent = time.monotonic()
        # Sent at once so proxies pass the headers on before the model starts.
        yield ": stream open\n\n"
        try:
            for kind, payload in answer_events:
                if kind == "token":
                    yield _sse("token", {"text": payload})
                    last_sent = time.monotonic()
                elif kind == "heartbeat":
                    if time.monotonic() - last_sent > HEARTBEAT_SECONDS:
                        yield ": thinking\n\n"
                        last_sent = time.monotonic()
                else:
                    payload = with_answer_fields(payload)
                    persistence.add_exchange(chat_id, user.id, question, payload["answer"], payload["citations"])
                    yield _sse("done", payload)
        except ApiError as error:
            yield _error_event(error, request_id)
        except Exception:
            logger.exception("streamed answer failed")
            yield _error_event(ApiError(500, "internal_error", INTERNAL_ERROR), request_id)

    async def with_log_context():
        # The response body is sent after the request middleware has finished, so put
        # the request and user IDs back for log lines written while streaming.
        request_id_var.set(request_id)
        user_id_var.set(str(user.id))
        async for item in iterate_in_threadpool(events()):
            yield item

    return StreamingResponse(with_log_context(), media_type="text/event-stream", headers=STREAM_HEADERS)
