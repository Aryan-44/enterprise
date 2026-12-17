from uuid import UUID, uuid4

import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag.db import connection  # noqa: E402
from Basic_Rag.wiki import store  # noqa: E402
from tests.test_api import client, make_docx, new_chat, upload_docx, user_id  # noqa: E402, F401


def wiki_routes(chat_id):
    return [
        f"/api/chats/{chat_id}/wiki",
        f"/api/chats/{chat_id}/wiki/pages/authentication",
        f"/api/chats/{chat_id}/wiki/pages/authentication/versions/1",
        f"/api/chats/{chat_id}/wiki/changelog",
        f"/api/chats/{chat_id}/wiki/export",
    ]


def seed_page(chat_id, owner):
    """Two versions of one page, as the wiki agent will write them."""
    with connection() as conn:
        for content, reason in [("# Authentication\nAuth0.\n", "Created"), ("# Authentication\nSupabase Auth.\n", "Updated")]:
            store.save_page(
                conn, UUID(chat_id), UUID(owner), slug="authentication", title="Authentication",
                page_type="concept", summary="How users sign in.", content=content, reason=reason,
            )


def test_wiki_routes_require_sign_in(client):
    for path in wiki_routes(uuid4()):
        assert client.get(path).status_code == 401


def test_a_new_chat_has_an_empty_wiki(client):
    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"])
    response = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice)
    assert response.status_code == 200
    assert response.json() == {"pages": [], "jobs": []}
    assert client.get(f"/api/chats/{chat['id']}/wiki/changelog", headers=client.alice).json() == []
    missing = client.get(f"/api/chats/{chat['id']}/wiki/pages/authentication", headers=client.alice)
    assert (missing.status_code, missing.json()["error_code"]) == (404, "page_not_found")
    empty = client.get(f"/api/chats/{chat['id']}/wiki/export", headers=client.alice)
    assert (empty.status_code, empty.json()["error_code"]) == (404, "wiki_empty")


def test_pages_versions_and_diffs(client):
    chat = new_chat(client, client.alice)
    seed_page(chat["id"], user_id(client.alice))

    overview = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()
    assert [(p["slug"], p["version"], p["conflicts"]) for p in overview["pages"]] == [("authentication", 2, 0)]

    page = client.get(f"/api/chats/{chat['id']}/wiki/pages/authentication", headers=client.alice).json()
    assert page["content"] == "# Authentication\nSupabase Auth.\n"
    assert [v["reason"] for v in page["versions"]] == ["Updated", "Created"]

    version = client.get(
        f"/api/chats/{chat['id']}/wiki/pages/authentication/versions/2?diff_from=1", headers=client.alice
    ).json()
    assert version["reason"] == "Updated"
    assert "-Auth0." in version["diff"] and "+Supabase Auth." in version["diff"]

    for path, code in [
        ("versions/9", "version_not_found"),
        ("versions/2?diff_from=9", "version_not_found"),
    ]:
        response = client.get(f"/api/chats/{chat['id']}/wiki/pages/authentication/{path}", headers=client.alice)
        assert (response.status_code, response.json()["error_code"]) == (404, code)
    bad = client.get(f"/api/chats/{chat['id']}/wiki/pages/authentication/versions/latest", headers=client.alice)
    assert bad.status_code == 422


def test_the_export_is_one_markdown_file_of_the_current_pages(client):
    chat = new_chat(client, client.alice)
    seed_page(chat["id"], user_id(client.alice))
    with connection() as conn:
        store.save_page(
            conn, UUID(chat["id"]), UUID(user_id(client.alice)), slug="index", title="Index", page_type="index",
            summary="Every page.", content="# Index\n\n- [[authentication]] Authentication\n", reason="Created",
        )

    response = client.get(f"/api/chats/{chat['id']}/wiki/export", headers=client.alice)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["content-disposition"].endswith('-wiki.md"')
    body = response.text
    assert "Supabase Auth." in body and "Auth0." not in body  # the current version only
    assert body.index('<a id="index">') < body.index('<a id="authentication">')
    assert "[Authentication](#authentication)" in body and "[[" not in body


@pytest.mark.parametrize("guess", ["not-a-uuid", str(uuid4())])
def test_unknown_chats_are_not_found(client, guess):
    for path in wiki_routes(guess):
        response = client.get(path, headers=client.alice)
        assert (response.status_code, response.json()["error_code"]) == (404, "chat_not_found")


def test_another_users_wiki_is_not_found(client):
    chat = new_chat(client, client.alice)
    seed_page(chat["id"], user_id(client.alice))
    for path in wiki_routes(chat["id"]):
        response = client.get(path, headers=client.bob)
        assert (response.status_code, response.json()["error_code"]) == (404, "chat_not_found")
    assert client.get(wiki_routes(chat["id"])[1], headers=client.alice).status_code == 200


# --- Queuing wiki work (Phase 3) ---


@pytest.fixture
def wiki_on(monkeypatch):
    from Basic_Rag import config

    monkeypatch.setattr(config, "WIKI_ENABLED", True)


def test_wiki_write_routes_require_sign_in(client):
    assert client.post(f"/api/chats/{uuid4()}/wiki/build").status_code == 401
    assert client.post(f"/api/documents/{uuid4()}/wiki/retry").status_code == 401


def test_with_the_wiki_off_uploads_queue_nothing(client):
    chat = new_chat(client, client.alice)
    added = upload_docx(client, client.alice, chat["id"]).json()
    assert "wiki_status" not in added
    assert client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"] == []
    response = client.post(f"/api/chats/{chat['id']}/wiki/build", headers=client.alice)
    assert (response.status_code, response.json()["error_code"]) == (409, "wiki_disabled")


def test_with_the_wiki_on_each_upload_queues_one_wiki_job(client, wiki_on):
    chat = new_chat(client, client.alice)
    added = upload_docx(client, client.alice, chat["id"]).json()
    assert added["wiki_status"] == "queued"
    [job] = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]
    assert (job["document_id"], job["kind"], job["status"]) == (added["document_id"], "ingest", "queued")


def test_build_queues_documents_from_before_the_wiki_once(client, monkeypatch):
    from Basic_Rag import config

    chat = new_chat(client, client.alice)
    upload_docx(client, client.alice, chat["id"], "a.docx", make_docx("First document text. " * 20))
    upload_docx(client, client.alice, chat["id"], "b.docx", make_docx("Second document text. " * 20))
    monkeypatch.setattr(config, "WIKI_ENABLED", True)

    assert client.post(f"/api/chats/{chat['id']}/wiki/build", headers=client.bob).status_code == 404
    first = client.post(f"/api/chats/{chat['id']}/wiki/build", headers=client.alice)
    assert (first.status_code, first.json()) == (202, {"queued": 2})
    assert client.post(f"/api/chats/{chat['id']}/wiki/build", headers=client.alice).json() == {"queued": 0}
    jobs = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]
    documents = client.get("/api/chats", headers=client.alice).json()[0]["uploadedDocuments"]
    assert [job["document_id"] for job in jobs] == [document["documentId"] for document in documents]


def test_only_the_owner_can_retry_a_failed_wiki_update(client, wiki_on):
    chat = new_chat(client, client.alice)
    document_id = upload_docx(client, client.alice, chat["id"]).json()["document_id"]
    path = f"/api/documents/{document_id}/wiki/retry"
    assert client.post(path, headers=client.alice).status_code == 404  # queued, not failed

    store.update_job(_job_id(document_id), status="failed", error="The wiki page could not be written.")
    assert client.post(path, headers=client.bob).status_code == 404
    response = client.post(path, headers=client.alice)
    assert (response.status_code, response.json()) == (202, {"queued": True})
    [job] = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]
    assert (job["status"], job["error"]) == ("queued", None)
    assert client.post("/api/documents/not-a-uuid/wiki/retry", headers=client.alice).status_code == 404


def _job_id(document_id):
    with connection() as conn:
        return conn.execute("SELECT id FROM wiki_jobs WHERE document_id = %s", (document_id,)).fetchone()["id"]


def test_deleting_a_document_queues_its_removal_from_the_wiki_for_the_owner_only(client, wiki_on):
    chat = new_chat(client, client.alice)
    document_id = upload_docx(client, client.alice, chat["id"]).json()["document_id"]
    assert client.delete(f"/api/documents/{document_id}", headers=client.bob).status_code == 404
    assert [job["kind"] for job in client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]] == [
        "ingest"]
    assert client.delete(f"/api/documents/{document_id}", headers=client.alice).status_code == 200
    jobs = client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]
    assert [(job["kind"], job["status"], job["progress"]) for job in jobs][-1] == (
        "remove", "queued", {"filename": "notes.docx"})


# --- Maintenance check and settling conflicts (Phase 7) ---


def seed_conflict(client):
    """A chat whose wiki page has two conflicting facts; returns the chat and the facts' IDs."""
    chat = new_chat(client, client.alice)
    document = UUID(upload_docx(client, client.alice, chat["id"]).json()["document_id"])
    chat_id, owner = UUID(chat["id"]), UUID(user_id(client.alice))
    with connection() as conn:
        page_id, _ = store.ensure_page(conn, chat_id, owner, slug="sessions", title="Sessions", page_type="concept")
        first = store.add_claim(conn, chat_id, owner, page_id, claim_key="session-length", statement="7 days.",
                                value="7 days", sources=[{"document_id": document, "chunk_index": 0}])
        second = store.dispute_claim(conn, chat_id, owner, first, statement="30 days.", value="30 days", note="Undated.",
                                     sources=[{"document_id": document, "chunk_index": 0}])
        store.save_page(conn, chat_id, owner, slug="sessions", title="Sessions", page_type="concept",
                        summary="Sessions.", content="# Sessions\n", expected_version=0)
    return chat, first, second


def test_the_maintenance_check_is_private_and_reports_conflicts(client):
    chat, _, _ = seed_conflict(client)
    assert client.get(f"/api/chats/{chat['id']}/wiki/lint").status_code == 401
    assert client.get(f"/api/chats/{chat['id']}/wiki/lint", headers=client.bob).status_code == 404
    report = client.get(f"/api/chats/{chat['id']}/wiki/lint", headers=client.alice).json()
    assert report["counts"]["unresolved_conflict"] == 1
    assert report["findings"][0]["detail"] == "Session length: 7 days vs 30 days."


def test_settling_a_conflict_queues_the_users_choice(client, wiki_on):
    chat, first, second = seed_conflict(client)
    path = f"/api/chats/{chat['id']}/wiki/conflicts/resolve"
    claims = client.get(f"/api/chats/{chat['id']}/wiki/pages/sessions", headers=client.alice).json()["claims"]
    assert {claim["id"] for claim in claims} == {str(first), str(second)}

    assert client.post(path, headers=client.bob, json={"keep": str(first)}).status_code == 404
    missing = client.post(path, headers=client.alice, json={"keep": str(uuid4())})
    assert (missing.status_code, missing.json()["error_code"]) == (404, "conflict_not_found")
    assert client.post(path, headers=client.alice, json={"keep": "x" * 10, "note": "y" * 301}).status_code == 422

    response = client.post(path, headers=client.alice, json={"keep": str(first), "note": " The 2025 policy holds. "})
    assert (response.status_code, response.json()) == (202, {"queued": True})
    again = client.post(path, headers=client.alice, json={"keep": str(first)})
    assert again.status_code == 202
    jobs = [job for job in client.get(f"/api/chats/{chat['id']}/wiki", headers=client.alice).json()["jobs"]
            if job["kind"] == "resolve"]
    assert len(jobs) == 1  # asking twice queues one job
    assert jobs[0]["progress"]["request"] == {"keep": str(first), "note": "The 2025 policy holds."}


def test_settling_a_conflict_needs_the_wiki_on(client):
    chat, first, _ = seed_conflict(client)
    response = client.post(f"/api/chats/{chat['id']}/wiki/conflicts/resolve", headers=client.alice,
                           json={"keep": str(first)})
    assert (response.status_code, response.json()["error_code"]) == (409, "wiki_disabled")

