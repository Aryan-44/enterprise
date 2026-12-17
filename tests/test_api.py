import json
import io
import zipfile
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag import api, rag  # noqa: E402
from Basic_Rag.errors import ApiError  # noqa: E402
from Basic_Rag.prompt import REWRITE_PROMPT  # noqa: E402
from Basic_Rag.storage import LocalStorage  # noqa: E402

DOCX_TEXT = "The Pantheose project records decisions and the reasoning behind them. " * 20


def make_docx(text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buffer.getvalue()


def fake_embedding(text):
    rng = np.random.default_rng(abs(hash(text)) % (2**32))
    return rng.standard_normal(384).astype(np.float32)


class FakeLlm:
    def __init__(self):
        self.calls = []
        self.error = None

    def complete(self, messages, **options):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return "The project records decisions [1]."

    def stream(self, messages, **options):
        self.calls.append(messages)
        yield ""  # the model reasoning before its first word
        for piece in ["The project ", "records decisions ", "【1】."]:
            yield piece
        if self.error:
            raise self.error

    def check(self):
        return {"status": "ok", "model": "fake"}


@pytest.fixture
def client(tmp_path, monkeypatch, make_token):
    monkeypatch.setattr(rag, "get_embeddings", lambda chunks: np.stack([fake_embedding(c["chunk"]) for c in chunks]))
    monkeypatch.setattr(rag, "question_embedding", lambda question: fake_embedding(question).reshape(1, -1))
    monkeypatch.setattr(api.config, "RAG_MIN_SIMILARITY", -1.0)
    monkeypatch.setattr(api, "load_embedding_model", lambda: None)  # no real model in tests
    # Every test client shares one address; tests of the address limit lower this.
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 10_000)
    with TestClient(api.app) as test_client:
        api.app.state.llm = FakeLlm()
        api.app.state.storage = LocalStorage(str(tmp_path))
        api.app.state.rate_limiter.reset()
        api.app.state.ip_rate_limiter.reset()
        alice, bob = make_token(user_id=uuid4()), make_token(user_id=uuid4())
        test_client.alice = {"Authorization": f"Bearer {alice}"}
        test_client.bob = {"Authorization": f"Bearer {bob}"}
        yield test_client


def new_chat(client, headers):
    response = client.post("/api/chats", headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def upload_docx(client, headers, chat_id, filename="notes.docx", data=None):
    return client.post(
        "/api/documents",
        headers=headers,
        data={"chat_id": chat_id},
        files={"file": (filename, data or make_docx(DOCX_TEXT), "application/octet-stream")},
    )


def test_public_health_shows_only_the_status(client, monkeypatch):
    monkeypatch.setattr(api.config, "HEALTH_CHECK_TOKEN", "s3cret-token")
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Strict-Transport-Security"].startswith("max-age=")
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert client.get("/api/health", headers={"X-Health-Token": "wrong"}).json() == {"status": "ok"}


def test_health_details_need_the_secret_header(client, monkeypatch):
    monkeypatch.setattr(api.config, "HEALTH_CHECK_TOKEN", "s3cret-token")
    body = client.get("/api/health", headers={"X-Health-Token": "s3cret-token"}).json()
    assert set(body["checks"]) == {"api", "database", "storage", "llm", "embeddings"}
    assert body["checks"]["database"]["status"] == "ok"
    assert set(body["memory"]) == {"rss_mb", "peak_mb"}


def test_health_details_are_never_shown_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(api.config, "HEALTH_CHECK_TOKEN", None)
    assert client.get("/api/health", headers={"X-Health-Token": ""}).json() == {"status": "ok"}


def test_public_health_still_reports_a_degraded_status(client, monkeypatch):
    monkeypatch.setattr(api.app.state.llm, "check", lambda: {"status": "error"})
    api.app.state.health_cache.clear()
    assert client.get("/api/health").json() == {"status": "degraded"}


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/api/chats"),
        ("post", "/api/chats"),
        ("delete", f"/api/chats/{uuid4()}"),
        ("post", "/api/chat"),
        ("post", "/api/documents"),
        ("post", "/api/urls"),
        ("delete", f"/api/documents/{uuid4()}"),
    ],
)
def test_every_route_except_health_requires_sign_in(client, method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 401
    assert response.json()["error_code"] == "not_signed_in"
    bad = getattr(client, method)(path, headers={"Authorization": "Bearer not-a-real-token"})
    assert bad.status_code == 401


def test_upload_ask_and_delete_flow(client, tmp_path):
    chat = new_chat(client, client.alice)

    upload = upload_docx(client, client.alice, chat["id"])
    assert upload.status_code == 201, upload.text
    document_id = upload.json()["document_id"]
    assert list(tmp_path.rglob("*.docx")), "the uploaded file should be stored"

    answer = client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "What does it record?"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["answer"] == "The project records decisions [1]."
    assert len(body["citations"]) == 1
    citation = body["citations"][0]
    assert citation["index"] == 1
    assert citation["document_id"] == document_id
    assert citation["filename"] == "notes.docx"
    assert "Pantheose project records decisions" in citation["snippet"]
    system, user = api.app.state.llm.calls[-1]
    assert system["role"] == "system"
    assert '<passage index="1" source="notes.docx">' in user["content"]

    saved = client.get("/api/chats", headers=client.alice).json()
    assert [m["role"] for m in saved[0]["messages"]] == ["user", "assistant"]
    assert saved[0]["messages"][1]["citations"] == body["citations"]
    assert "citations" not in saved[0]["messages"][0]
    assert saved[0]["uploadedDocuments"] == [{"documentId": document_id, "filename": "notes.docx"}]

    assert client.delete(f"/api/documents/{document_id}", headers=client.alice).json() == {"removed": True}
    assert not list(tmp_path.rglob("*.docx")), "the stored file should be deleted"


def test_users_cannot_reach_each_others_chats(client, tmp_path):
    chat = new_chat(client, client.alice)
    document_id = upload_docx(client, client.alice, chat["id"]).json()["document_id"]
    client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Hi"})
    llm_calls = len(api.app.state.llm.calls)

    assert client.get("/api/chats", headers=client.bob).json() == []
    for response in [
        client.post("/api/chat", headers=client.bob, json={"chat_id": chat["id"], "question": "Leak it"}),
        upload_docx(client, client.bob, chat["id"]),
        client.post("/api/urls", headers=client.bob, json={"chat_id": chat["id"], "url": "https://example.com"}),
        client.delete(f"/api/chats/{chat['id']}", headers=client.bob),
    ]:
        assert response.status_code == 404
        assert response.json()["error_code"] == "chat_not_found"
    assert client.delete(f"/api/documents/{document_id}", headers=client.bob).status_code == 404
    assert len(api.app.state.llm.calls) == llm_calls, "Bob's question must not reach the model"

    alice_view = client.get("/api/chats", headers=client.alice).json()
    assert len(alice_view) == 1
    assert len(alice_view[0]["uploadedDocuments"]) == 1
    assert len(alice_view[0]["messages"]) == 2
    assert len(list(tmp_path.rglob("*.docx"))) == 1


def test_failed_answer_does_not_save_the_question(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    api.app.state.llm.error = ApiError(503, "llm_unavailable", "Could not reach the AI service.")

    response = client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Anything?"})

    assert response.status_code == 503
    assert response.json()["error_code"] == "llm_unavailable"
    assert client.get("/api/chats", headers=client.alice).json()[0]["messages"] == []


def test_errors_have_a_message_and_code(client):
    missing = client.post("/api/chat", headers=client.alice, json={"chat_id": "not-a-chat", "question": "Hi"})
    assert missing.status_code == 404
    assert missing.json()["error_code"] == "chat_not_found"

    invalid = client.post("/api/chat", headers=client.alice, json={"chat_id": "x"})
    assert invalid.status_code == 422
    assert invalid.json()["error_code"] == "invalid_request"
    assert isinstance(invalid.json()["detail"], str)


def test_asking_without_documents_is_explained(client):
    chat = new_chat(client, client.alice)
    response = client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Hi"})
    assert response.status_code == 422
    assert response.json()["error_code"] == "no_documents"


def test_disguised_upload_is_rejected(client):
    chat = new_chat(client, client.alice)
    response = upload_docx(client, client.alice, chat["id"], filename="report.docx", data=b"%PDF-1.7 not a docx")
    assert response.status_code == 415
    assert response.json()["error_code"] == "file_type_mismatch"


def test_sixth_document_is_rejected(client):
    chat = new_chat(client, client.alice)
    for number in range(5):
        data = make_docx(f"Document number {number}. " + DOCX_TEXT)
        assert upload_docx(client, client.alice, chat["id"], filename=f"doc{number}.docx", data=data).status_code == 201
    response = upload_docx(client, client.alice, chat["id"], filename="doc5.docx", data=make_docx("Another. " + DOCX_TEXT))
    assert response.status_code == 400
    assert response.json()["error_code"] == "too_many_documents"


def test_the_document_limit_is_configurable(client, monkeypatch):
    monkeypatch.setattr(api.config, "MAX_DOCUMENTS_PER_CHAT", 2)
    chat = new_chat(client, client.alice)
    for number in range(2):
        data = make_docx(f"Document number {number}. " + DOCX_TEXT)
        assert upload_docx(client, client.alice, chat["id"], filename=f"doc{number}.docx", data=data).status_code == 201
    third = upload_docx(client, client.alice, chat["id"], filename="doc2.docx", data=make_docx("Third. " + DOCX_TEXT))
    assert third.status_code == 400
    assert third.json()["detail"] == "This chat already has the maximum of 2 attached documents."


def test_the_upload_size_limit_is_configurable(client, monkeypatch):
    monkeypatch.setattr(api.config, "MAX_UPLOAD_MB", 1)
    chat = new_chat(client, client.alice)
    big = make_docx(DOCX_TEXT) + b"0" * (1024 * 1024)
    response = upload_docx(client, client.alice, chat["id"], data=big)
    assert response.status_code == 413
    assert response.json()["detail"] == "Documents must be 1 MB or smaller."


def test_the_website_can_read_the_limits(client, monkeypatch):
    monkeypatch.setattr(api.config, "MAX_DOCUMENTS_PER_CHAT", 3)
    monkeypatch.setattr(api.config, "MAX_UPLOAD_MB", 25)
    monkeypatch.setattr(api.config, "WIKI_ENABLED", True)
    assert client.get("/api/limits", headers=client.alice).json() == {
        "max_documents_per_chat": 3, "max_upload_mb": 25, "wiki_enabled": True}
    assert client.get("/api/limits").status_code == 401


def test_chat_rate_limit(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_MINUTE", 2)
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    ask = lambda headers: client.post("/api/chat", headers=headers, json={"chat_id": chat["id"], "question": "Hi"})

    assert ask(client.alice).status_code == 200
    assert ask(client.alice).status_code == 200
    limited = ask(client.alice)
    assert limited.status_code == 429
    assert limited.json()["error_code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) > 0


def test_upload_rate_limit(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_UPLOADS_PER_HOUR", 1)
    chat = new_chat(client, client.alice)
    assert upload_docx(client, client.alice, chat["id"]).status_code == 201
    limited = upload_docx(client, client.alice, chat["id"], filename="second.docx")
    assert limited.status_code == 429


def test_deleting_a_chat_removes_its_files(client, tmp_path):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    assert client.delete(f"/api/chats/{chat['id']}", headers=client.alice).json() == {"removed": True}
    assert not list(tmp_path.rglob("*.docx"))
    assert client.delete(f"/api/chats/{chat['id']}", headers=client.alice).status_code == 404


def test_duplicate_uploads(client, monkeypatch, tmp_path):
    embedded = []
    original_embed = rag.get_embeddings
    monkeypatch.setattr(rag, "get_embeddings", lambda chunks: embedded.append(len(chunks)) or original_embed(chunks))
    first, second = new_chat(client, client.alice), new_chat(client, client.alice)
    # Built once: a DOCX built again a second later has different timestamps inside.
    data = make_docx(DOCX_TEXT)

    assert upload_docx(client, client.alice, first["id"], data=data).status_code == 201
    assert len(embedded) == 1

    again = upload_docx(client, client.alice, first["id"], filename="renamed copy.docx", data=data)
    assert again.status_code == 409
    assert again.json()["error_code"] == "already_attached"

    copy = upload_docx(client, client.alice, second["id"], filename="renamed copy.docx", data=data)
    assert copy.status_code == 201
    assert len(embedded) == 1, "an identical file in another chat reuses its embeddings"

    first_document = client.get("/api/chats", headers=client.alice).json()
    first_id = next(c for c in first_document if c["id"] == first["id"])["uploadedDocuments"][0]["documentId"]
    assert client.delete(f"/api/documents/{first_id}", headers=client.alice).status_code == 200

    answer = client.post("/api/chat", headers=client.alice, json={"chat_id": second["id"], "question": "What is recorded?"})
    assert answer.status_code == 200
    assert answer.json()["citations"][0]["filename"] == "renamed copy.docx"
    assert len(list(tmp_path.rglob("*.docx"))) == 1, "the copy keeps its own stored file"


def test_identical_files_of_other_users_are_not_reused(client, monkeypatch):
    embedded = []
    original_embed = rag.get_embeddings
    monkeypatch.setattr(rag, "get_embeddings", lambda chunks: embedded.append(len(chunks)) or original_embed(chunks))
    upload_docx(client, client.alice, new_chat(client, client.alice)["id"])
    assert upload_docx(client, client.bob, new_chat(client, client.bob)["id"]).status_code == 201
    assert len(embedded) == 2



def parse_events(body):
    """Server-sent events as (event, data) pairs; comment lines are skipped."""
    events = []
    for block in body.strip().split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            event = next(line[6:].strip() for line in lines if line.startswith("event:"))
            data = json.loads("".join(line[5:].strip() for line in lines if line.startswith("data:")))
            events.append((event, data))
    return events


def ask_streaming(client, headers, chat_id, question):
    return client.post(
        "/api/chat",
        headers={**headers, "Accept": "text/event-stream"},
        json={"chat_id": chat_id, "question": question},
    )


def test_answers_stream_token_by_token_then_finish_with_citations(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])

    response = ask_streaming(client, client.alice, chat["id"], "What does it record?")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "no-transform" in response.headers["cache-control"]
    assert response.text.startswith(": stream open")
    events = parse_events(response.text)
    tokens = [data["text"] for event, data in events if event == "token"]
    assert tokens == ["The project ", "records decisions ", "【1】."]
    event, done = events[-1]
    assert event == "done"
    assert done["answer"] == "The project records decisions [1]."
    assert done["citations"][0]["filename"] == "notes.docx"

    saved = client.get("/api/chats", headers=client.alice).json()[0]["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [
        ("user", "What does it record?"),
        ("assistant", "The project records decisions [1]."),
    ]
    assert saved[1]["citations"] == done["citations"]


def test_non_streaming_requests_still_get_json(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    response = client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "What?"})
    assert response.headers["content-type"].startswith("application/json")
    # The original fields, plus the two the wiki added (an answer from the passages alone).
    assert set(response.json()) == {"answer", "citations", "needs_clarification", "answer_source", "wiki_pages"}
    assert response.json()["needs_clarification"] is False
    assert (response.json()["answer_source"], response.json()["wiki_pages"]) == ("sources", [])
    assert all(citation["kind"] == "source" for citation in response.json()["citations"])


def test_an_error_while_streaming_is_reported_and_nothing_is_saved(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    api.app.state.llm.error = ApiError(504, "llm_timeout", "The AI service took too long to answer.")

    events = parse_events(ask_streaming(client, client.alice, chat["id"], "What?").text)

    event, error = events[-1]
    assert event == "error"
    assert error["error_code"] == "llm_timeout"
    assert error["detail"] == "The AI service took too long to answer."
    assert client.get("/api/chats", headers=client.alice).json()[0]["messages"] == []


def test_streaming_checks_happen_before_the_stream_starts(client):
    chat = new_chat(client, client.alice)
    response = ask_streaming(client, client.alice, chat["id"], "Anything?")
    assert response.status_code == 422
    assert response.json()["error_code"] == "no_documents"
    assert ask_streaming(client, client.bob, chat["id"], "Leak?").status_code == 404


def upload_streaming(client, headers, chat_id, filename="notes.docx", data=None):
    return client.post(
        "/api/documents",
        headers={**headers, "Accept": "text/event-stream"},
        data={"chat_id": chat_id},
        files={"file": (filename, data or make_docx(DOCX_TEXT), "application/octet-stream")},
    )


def test_uploads_report_each_stage_then_the_document(client):
    chat = new_chat(client, client.alice)
    response = upload_streaming(client, client.alice, chat["id"])

    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_events(response.text)
    assert [data["stage"] for event, data in events if event == "stage"] == ["parsing", "embedding", "saving"]
    event, done = events[-1]
    assert event == "done"
    assert set(done) == {"document_id", "filename"} and done["filename"] == "notes.docx"
    documents = client.get("/api/chats", headers=client.alice).json()[0]["uploadedDocuments"]
    assert [document["documentId"] for document in documents] == [done["document_id"]]


def test_a_failed_upload_reports_a_readable_reason(client, monkeypatch):
    def unreadable(data, extension, filename, ocr=None):
        raise ApiError(400, "unreadable_document", "The document could not be read.")

    monkeypatch.setattr(rag, "parse_file", unreadable)
    chat = new_chat(client, client.alice)
    events = parse_events(upload_streaming(client, client.alice, chat["id"]).text)
    assert [event for event, data in events] == ["stage", "error"]
    assert events[-1][1]["detail"] == "The document could not be read."
    assert events[-1][1]["error_code"] == "unreadable_document"
    assert client.get("/api/chats", headers=client.alice).json()[0]["uploadedDocuments"] == []


def test_an_identical_file_from_another_chat_skips_to_saving(client):
    data = make_docx(DOCX_TEXT)
    upload_docx(client, client.alice, new_chat(client, client.alice)["id"], data=data)
    events = parse_events(upload_streaming(client, client.alice, new_chat(client, client.alice)["id"], data=data).text)
    assert [data["stage"] for event, data in events if event == "stage"] == ["saving"]
    assert events[-1][0] == "done"


def test_streamed_upload_checks_happen_before_the_stream_starts(client):
    chat = new_chat(client, client.alice)
    assert upload_streaming(client, client.bob, chat["id"]).status_code == 404
    wrong_type = upload_streaming(client, client.alice, chat["id"], filename="notes.txt")
    assert wrong_type.status_code == 415

    data = make_docx(DOCX_TEXT)
    upload_docx(client, client.alice, chat["id"], data=data)
    duplicate = parse_events(upload_streaming(client, client.alice, chat["id"], data=data).text)
    assert duplicate[-1][0] == "error" and duplicate[-1][1]["error_code"] == "already_attached"


def test_web_pages_report_fetching_first(client, monkeypatch):
    monkeypatch.setattr(api, "url_to_blocks", lambda url: [{"type": "paragraph", "text": DOCX_TEXT, "page": None}])
    chat = new_chat(client, client.alice)
    response = client.post(
        "/api/urls",
        headers={**client.alice, "Accept": "text/event-stream"},
        json={"chat_id": chat["id"], "url": "https://example.com/page"},
    )
    events = parse_events(response.text)
    assert [data["stage"] for event, data in events if event == "stage"] == ["fetching", "parsing", "embedding", "saving"]
    assert events[-1][1]["filename"] == "example.com/page"


def test_a_rejected_web_page_is_reported_in_the_stream(client, monkeypatch):
    def refuse(url):
        raise ValueError("That address is not allowed.")

    monkeypatch.setattr(api, "url_to_blocks", refuse)
    chat = new_chat(client, client.alice)
    response = client.post(
        "/api/urls",
        headers={**client.alice, "Accept": "text/event-stream"},
        json={"chat_id": chat["id"], "url": "http://127.0.0.1/admin"},
    )
    assert parse_events(response.text)[-1] == (
        "error",
        {"detail": "That address is not allowed.", "error_code": "url_rejected", "request_id": response.headers["X-Request-ID"]},
    )


class AskingLlm(FakeLlm):
    def complete(self, messages, **options):
        self.calls.append(messages)
        return "I couldn't find a direct link.\nQuestion for you: Do you mean an explicit reference, or shared subjects?"

    def stream(self, messages, **options):
        self.calls.append(messages)
        yield self.complete(messages)


def test_clarifying_questions_are_flagged_when_answering_and_after_reload(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    api.app.state.llm = AskingLlm()

    response = client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Linked?"})
    assert response.json()["needs_clarification"] is True

    streamed = parse_events(ask_streaming(client, client.alice, chat["id"], "Linked again?").text)
    assert streamed[-1][0] == "done" and streamed[-1][1]["needs_clarification"] is True

    messages = client.get("/api/chats", headers=client.alice).json()[0]["messages"]
    assert [m.get("needs_clarification") for m in messages] == [None, True, None, True]


# --- Follow-ups, hybrid search and "not in the documents" answers, end to end ---


class RewritingLlm(FakeLlm):
    """Rewrites follow-ups into a fixed standalone query and answers everything else."""

    def __init__(self, rewrite):
        super().__init__()
        self.rewrite = rewrite

    def complete(self, messages, **options):
        if messages[0]["content"] == REWRITE_PROMPT:
            self.calls.append(messages)
            return self.rewrite
        return super().complete(messages, **options)


def searched_queries(monkeypatch):
    queries = []
    original = rag.retrieve

    def spy(lock, user, chat, query):
        queries.append(query)
        return original(lock, user, chat, query)

    monkeypatch.setattr(rag, "retrieve", spy)
    return queries


def test_a_vague_follow_up_is_searched_as_a_standalone_question(client, monkeypatch):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    llm = api.app.state.llm = RewritingLlm("What is the second risk listed in the project plan?")
    queries = searched_queries(monkeypatch)

    def ask(question):
        return client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": question})

    assert ask("What risks does the plan list?").status_code == 200
    assert ask("what about the second one?").status_code == 200

    assert queries == ["What risks does the plan list?", "What is the second risk listed in the project plan?"]
    rewrite_request = llm.calls[1][1]["content"]
    assert "user: What risks does the plan list?" in rewrite_request
    assert "assistant: The project records decisions [1]." in rewrite_request
    assert rewrite_request.endswith("Follow-up question: what about the second one?")
    # The model answers the user's own words, with the earlier exchange as context.
    answer_request = llm.calls[2][1]["content"]
    assert answer_request.rstrip().endswith("Question: what about the second one?")
    assert "What risks does the plan list?" in answer_request


RARE_TERM_TEXT = (
    "General notes about the project and how the team works together. " * 40
    + "The ZEPHYRQUOTA limit is forty requests per hour. "
    + "More general notes about meetings and schedules. " * 40
)


def test_keyword_search_finds_an_exact_term_even_when_vectors_find_nothing(client, monkeypatch):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"], data=make_docx(RARE_TERM_TEXT))
    # No passage is similar enough by vectors alone: only the keyword search can find it.
    monkeypatch.setattr(api.config, "RAG_MIN_SIMILARITY", 2.0)

    response = client.post(
        "/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "What is the ZEPHYRQUOTA?"}
    )

    assert response.status_code == 200
    passages = api.app.state.llm.calls[-1][1]["content"].split("<passages>")[1]
    assert "ZEPHYRQUOTA limit is forty requests per hour" in passages
    assert passages.count("<passage ") == 1, "only the passage with the term matches"


def test_a_question_the_documents_cannot_answer_is_declined_without_the_model(client, monkeypatch):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    monkeypatch.setattr(api.config, "RAG_MIN_SIMILARITY", 2.0)  # nothing similar, and no shared words below

    json_answer = client.post(
        "/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Who won the 1998 World Cup?"}
    )
    # A new chat, so the question is searched as asked rather than rewritten as a follow-up.
    other = new_chat(client, client.alice)
    upload_docx(client, client.alice, other["id"])
    streamed = parse_events(ask_streaming(client, client.alice, other["id"], "Which football team won in 1998?").text)

    declined = {"answer": rag.NOT_FOUND_ANSWER, "citations": [], "needs_clarification": True,
                "answer_source": "sources", "wiki_pages": []}
    assert json_answer.json() == declined
    assert streamed[-1] == ("done", declined)
    assert api.app.state.llm.calls == [], "the model is not asked when nothing relevant was found"
    for saved_chat in client.get("/api/chats", headers=client.alice).json():
        assert [m["content"] for m in saved_chat["messages"] if m["role"] == "assistant"] == [rag.NOT_FOUND_ANSWER]


def test_the_model_is_told_to_decline_when_passages_do_not_answer(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Who is the CEO?"})
    system = api.app.state.llm.calls[-1][0]["content"]
    assert "I couldn't find this in" in system
    assert 'starts exactly with "Question for you:"' in system


# --- Rate limits on /api/chat, /api/documents and /api/urls ---


def add_page(client, headers, chat_id, url="https://example.com/page"):
    return client.post("/api/urls", headers=headers, json={"chat_id": chat_id, "url": url})


@pytest.fixture
def fetched(monkeypatch):
    """Serves every URL with a fixed page and records which URLs were fetched."""
    urls = []

    def fetch(url):
        urls.append(url)
        return [{"type": "paragraph", "text": f"{url} " + DOCX_TEXT, "page": None}]

    monkeypatch.setattr(api, "url_to_blocks", fetch)
    return urls


def test_web_page_rate_limit(client, monkeypatch, fetched):
    monkeypatch.setattr(api.config, "RATE_LIMIT_UPLOADS_PER_HOUR", 2)
    chat = new_chat(client, client.alice)
    assert add_page(client, client.alice, chat["id"], "https://example.com/1").status_code == 201
    assert add_page(client, client.alice, chat["id"], "https://example.com/2").status_code == 201

    limited = add_page(client, client.alice, chat["id"], "https://example.com/3")
    assert limited.status_code == 429
    assert limited.json()["error_code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) > 0
    assert fetched == ["https://example.com/1", "https://example.com/2"], "a limited request fetches nothing"


def test_uploads_and_web_pages_share_one_budget(client, monkeypatch, fetched):
    monkeypatch.setattr(api.config, "RATE_LIMIT_UPLOADS_PER_HOUR", 1)
    chat = new_chat(client, client.alice)
    assert upload_docx(client, client.alice, chat["id"]).status_code == 201
    assert add_page(client, client.alice, chat["id"]).status_code == 429
    assert upload_streaming(client, client.alice, chat["id"], filename="other.docx").status_code == 429


def test_daily_limits_apply_too(client, monkeypatch, fetched):
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_DAY", 1)
    monkeypatch.setattr(api.config, "RATE_LIMIT_UPLOADS_PER_DAY", 1)
    chat = new_chat(client, client.alice)
    assert add_page(client, client.alice, chat["id"]).status_code == 201
    assert add_page(client, client.alice, chat["id"], "https://example.com/other").status_code == 429

    def ask():
        return client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Hi"})

    assert ask().status_code == 200
    limited = ask()
    assert limited.status_code == 429
    assert "hours" in limited.json()["detail"]


def test_streamed_questions_are_limited_before_the_stream_starts(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_MINUTE", 1)
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    assert ask_streaming(client, client.alice, chat["id"], "Hi").status_code == 200
    limited = ask_streaming(client, client.alice, chat["id"], "Again")
    assert limited.status_code == 429
    assert limited.headers["content-type"].startswith("application/json")


def test_one_users_limit_does_not_affect_another(client, monkeypatch, fetched):
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_MINUTE", 1)
    monkeypatch.setattr(api.config, "RATE_LIMIT_UPLOADS_PER_HOUR", 1)
    alice_chat, bob_chat = new_chat(client, client.alice), new_chat(client, client.bob)
    assert add_page(client, client.alice, alice_chat["id"]).status_code == 201
    assert add_page(client, client.alice, alice_chat["id"], "https://example.com/x").status_code == 429
    assert add_page(client, client.bob, bob_chat["id"]).status_code == 201

    def ask(headers, chat_id):
        return client.post("/api/chat", headers=headers, json={"chat_id": chat_id, "question": "Hi"})

    assert ask(client.alice, alice_chat["id"]).status_code == 200
    assert ask(client.alice, alice_chat["id"]).status_code == 429
    assert ask(client.bob, bob_chat["id"]).status_code == 200


def test_internal_addresses_are_refused_by_the_api(client):
    chat = new_chat(client, client.alice)
    for url in ["http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8000/api/chats", "http://10.0.0.1/"]:
        response = add_page(client, client.alice, chat["id"], url)
        assert response.status_code == 400, url
        assert response.json() == {
            "detail": "URLs that point to private or internal addresses are not allowed.",
            "error_code": "url_rejected",
            "request_id": response.headers["X-Request-ID"],
        }
    assert client.get("/api/chats", headers=client.alice).json()[0]["uploadedDocuments"] == []


# --- Cross-user isolation with guessed and malformed IDs ---


def user_id(headers):
    import jwt

    return jwt.decode(headers["Authorization"].split()[1], options={"verify_signature": False})["sub"]


GUESSED_IDS = [str(uuid4()), "00000000-0000-0000-0000-000000000000", "not-a-uuid", "1 OR 1=1", "%2e%2e%2fadmin"]


@pytest.mark.parametrize("guess", GUESSED_IDS)
def test_guessed_ids_are_not_found_rather_than_errors(client, guess):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    responses = [
        client.post("/api/chat", headers=client.alice, json={"chat_id": guess, "question": "Hi"}),
        upload_docx(client, client.alice, guess),
        add_page(client, client.alice, guess),
        client.delete(f"/api/chats/{guess}", headers=client.alice),
        client.delete(f"/api/documents/{guess}", headers=client.alice),
    ]
    assert [response.status_code for response in responses] == [404] * 5
    assert all("not_found" in response.json()["error_code"] for response in responses)
    assert len(client.get("/api/chats", headers=client.alice).json()[0]["uploadedDocuments"]) == 1


def test_another_users_real_ids_reveal_and_change_nothing(client, tmp_path):
    chat = new_chat(client, client.alice)
    document_id = upload_docx(client, client.alice, chat["id"]).json()["document_id"]
    client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "What does it record?"})

    attempts = [
        ask_streaming(client, client.bob, chat["id"], "Leak it"),
        upload_streaming(client, client.bob, chat["id"]),
        client.post(
            "/api/urls",
            headers={**client.bob, "Accept": "text/event-stream"},
            json={"chat_id": chat["id"], "url": "https://example.com"},
        ),
        client.delete(f"/api/documents/{document_id}", headers=client.bob),
        client.delete(f"/api/chats/{chat['id']}", headers=client.bob),
    ]
    assert [attempt.status_code for attempt in attempts] == [404] * 5
    # The same answer whether the ID belongs to someone else or does not exist.
    missing = client.delete(f"/api/documents/{uuid4()}", headers=client.bob)
    assert attempts[3].json()["detail"] == missing.json()["detail"]

    alice_chat = client.get("/api/chats", headers=client.alice).json()[0]
    assert [d["documentId"] for d in alice_chat["uploadedDocuments"]] == [document_id]
    assert len(alice_chat["messages"]) == 2
    assert len(list(tmp_path.rglob("*.docx"))) == 1


def test_search_never_returns_another_users_passages(client):
    from threading import Lock

    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    chat_id = rag.persistence.parse_id(chat["id"])

    assert rag.retrieve(Lock(), user_id(client.alice), chat_id, "Pantheose decisions")
    assert rag.retrieve(Lock(), user_id(client.bob), chat_id, "Pantheose decisions") == []
    assert rag.persistence.get_messages(chat_id, user_id(client.bob)) == []
    assert rag.document_overviews(user_id(client.bob), chat_id) == []


def test_unknown_routes_use_the_same_error_format(client):
    missing = client.get("/api/nothing-here", headers=client.alice)
    assert missing.status_code == 404
    assert missing.json()["error_code"] == "not_found"
    wrong_method = client.put("/api/chats", headers=client.alice)
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error_code"] == "method_not_allowed"


# --- Production hardening ---


def test_api_docs_are_off_in_production_and_on_in_development(client):
    from fastapi import FastAPI

    production = FastAPI(**api._docs_settings("production"))
    assert (production.docs_url, production.redoc_url, production.openapi_url) == (None, None, None)
    development = FastAPI(**api._docs_settings("development"))
    assert (development.docs_url, development.redoc_url, development.openapi_url) == ("/docs", "/redoc", "/openapi.json")
    assert client.get("/openapi.json").status_code == 200, "the tests run as development"


def test_render_counts_as_production_without_setting_env(monkeypatch):
    import importlib

    from Basic_Rag import config

    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("RENDER", "true")
    assert importlib.reload(config).ENV == "production"
    monkeypatch.delenv("RENDER")
    assert importlib.reload(config).ENV == "development"
    monkeypatch.setenv("ENV", "Production")
    assert importlib.reload(config).ENV == "production"
    monkeypatch.delenv("ENV")
    importlib.reload(config)


def test_uptime_monitors_can_use_head_on_health(client):
    response = client.head("/api/health")
    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-type"].startswith("application/json")


def test_rate_limits_hold_for_requests_sent_straight_to_the_backend(client, monkeypatch):
    """Limits are counted per signed-in user inside the backend, so skipping the
    website or changing proxy headers does not get around them."""
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_MINUTE", 2)
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])

    def ask(forwarded_for):
        headers = {**client.alice, "X-Forwarded-For": forwarded_for, "X-Real-IP": forwarded_for}
        return client.post("/api/chat", headers=headers, json={"chat_id": chat["id"], "question": "Hi"})

    assert ask("203.0.113.1").status_code == 200
    assert ask("203.0.113.2").status_code == 200
    assert ask("203.0.113.3").status_code == 429


# --- Per-address limit, before sign-in ---


def signed_out_chat(client, headers=None):
    return client.post("/api/chat", headers=headers or {}, json={"chat_id": "x", "question": "Hi"})


def test_signed_out_requests_are_limited_per_address_before_sign_in(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 3)
    responses = [signed_out_chat(client, {"X-Forwarded-For": "81.2.69.7"}) for _ in range(4)]

    assert [r.status_code for r in responses] == [401, 401, 401, 429]
    assert [r.headers["X-RateLimit-Remaining"] for r in responses] == ["2", "1", "0", "0"]
    limited = responses[-1]
    assert limited.headers["X-RateLimit-Limit"] == "3"
    assert 0 < int(limited.headers["Retry-After"]) <= 60
    assert limited.json()["error_code"] == "rate_limited"
    assert limited.json()["detail"].startswith("Too many requests from your address (81.2.69.7).")
    assert limited.json()["request_id"] == limited.headers["X-Request-ID"]


def test_forging_the_left_of_x_forwarded_for_does_not_reset_the_count(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 2)
    statuses = [
        signed_out_chat(client, {"X-Forwarded-For": f"93.184.216.{n}, 81.2.69.7"}).status_code for n in range(3)
    ]
    assert statuses == [401, 401, 429]


def test_each_address_has_its_own_count(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 1)
    assert signed_out_chat(client, {"X-Forwarded-For": "81.2.69.7"}).status_code == 401
    assert signed_out_chat(client, {"X-Forwarded-For": "81.2.69.7"}).status_code == 429
    assert signed_out_chat(client, {"X-Forwarded-For": "81.2.69.8"}).status_code == 401


def test_website_visitors_are_counted_by_their_own_address(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 1)
    monkeypatch.setattr(api.config, "FRONTEND_PROXY_SECRET", "shared-secret")

    def via_website(browser, secret="shared-secret"):
        # Every proxied request arrives from the frontend server's own address.
        headers = {"X-Forwarded-For": "93.184.216.50", "X-Client-IP": browser, "X-Frontend-Proxy-Secret": secret}
        return signed_out_chat(client, headers).status_code

    assert via_website("81.2.69.1") == 401
    assert via_website("81.2.69.2") == 401, "another visitor is not limited by the first one"
    assert via_website("81.2.69.1") == 429
    assert via_website("81.2.69.3", secret="wrong") == 401  # counted as the frontend's address
    assert via_website("81.2.69.4", secret="wrong") == 429


def test_signed_in_requests_get_both_limits(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 100)
    monkeypatch.setattr(api.config, "RATE_LIMIT_CHAT_PER_MINUTE", 1)
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])

    def ask():
        return client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "Hi"})

    assert ask().status_code == 200
    per_user = ask()
    assert per_user.status_code == 429 and "address" not in per_user.json()["detail"]
    assert int(per_user.headers["X-RateLimit-Remaining"]) > 0, "the address limit was not the one reached"

    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 1)
    api.app.state.ip_rate_limiter.reset()
    api.app.state.rate_limiter.reset()
    assert ask().status_code == 200
    assert "address" in ask().json()["detail"]


def test_render_health_checks_from_internal_addresses_are_never_limited(client, monkeypatch):
    monkeypatch.setattr(api.config, "RATE_LIMIT_IP_PER_MINUTE", 1)
    assert [client.get("/api/health").status_code for _ in range(5)] == [200] * 5
    public = [client.get("/api/health", headers={"X-Forwarded-For": "81.2.69.7"}).status_code for _ in range(2)]
    assert public == [200, 429]


# --- Scanned PDFs (real OCR) ---


def test_a_scanned_pdf_is_read_with_ocr_and_can_be_asked_about(client, monkeypatch):
    from tests.scanned_pdf import INVOICE_PAGE, scanned_pdf

    monkeypatch.setattr(api.config, "RAG_MIN_SIMILARITY", 2.0)  # only the keyword search can find it
    chat = new_chat(client, client.alice)
    events = parse_events(
        upload_streaming(client, client.alice, chat["id"], filename="scan.pdf", data=scanned_pdf([INVOICE_PAGE])).text
    )

    stages = [data for event, data in events if event == "stage"]
    assert [stage["stage"] for stage in stages] == ["parsing", "ocr", "ocr", "embedding", "saving"]
    assert stages[1:3] == [{"stage": "ocr", "done": 0, "total": 1}, {"stage": "ocr", "done": 1, "total": 1}]
    assert events[-1][0] == "done"

    answer = client.post(
        "/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": "When was the cooling tower inspected?"}
    )
    assert answer.status_code == 200
    passages = api.app.state.llm.calls[-1][1]["content"].split("<passages>")[1]
    assert "cooling tower inspection was completed on 12 March" in passages
    assert answer.json()["citations"][0]["page_or_section"] == "Page 1"


def test_a_pdf_with_too_many_scanned_pages_gets_a_clear_reason(client, monkeypatch):
    from tests.scanned_pdf import INVOICE_PAGE, scanned_pdf

    monkeypatch.setattr(api.config, "MAX_OCR_PAGES", 1)
    chat = new_chat(client, client.alice)
    events = parse_events(
        upload_streaming(client, client.alice, chat["id"], filename="scan.pdf", data=scanned_pdf([INVOICE_PAGE] * 2)).text
    )
    assert events[-1][0] == "error"
    assert events[-1][1]["error_code"] == "too_many_scanned_pages"
    assert events[-1][1]["detail"].startswith("This PDF has 2 scanned pages; at most 1 can be read.")
