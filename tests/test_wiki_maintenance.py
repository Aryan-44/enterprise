"""Phase 7: the maintenance check and settling conflicts with the user's choice."""
from uuid import UUID, uuid4

import numpy as np
import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag.db import connection  # noqa: E402
from Basic_Rag.wiki import format as wf  # noqa: E402
from Basic_Rag.wiki import jobs, lint, store  # noqa: E402
from tests.test_wiki_agent import ALICE, FakeLlm, claim_job, ingest_first, make_agent, new_chat, page  # noqa: E402
from tests.test_wiki_removal import ingest_second  # noqa: E402


def disputed(chat, slug, value):
    """The ID of the disputed fact with this value on a page."""
    return next(UUID(c["id"]) for c in store.page(chat, ALICE, slug)["claims"]
                if c["status"] == "disputed" and c["value"] == value)


def run_resolution(chat, keep, note, pages):
    store.queue_resolution(chat, ALICE, {"request": {"keep": str(keep), "note": note}})
    llm = FakeLlm(None, None, pages)
    job = claim_job()
    assert job["kind"] == "resolve"
    jobs.run_job(job, lambda report: make_agent(llm))
    with connection() as conn:
        row = conn.execute("SELECT status, error, progress FROM wiki_jobs WHERE id = %s", (job["id"],)).fetchone()
    return llm, row


AUTH_DECIDED = page("Since June 2026 users sign in with Supabase Auth, which replaced Auth0 [E1][E2]. "
                    "Sessions last 30 days [E4]; an earlier document gave 7 days [E3].")


def test_choosing_a_value_settles_the_conflict_and_keeps_the_other_in_history():
    chat = new_chat()
    ingest_first(chat)
    ingest_second(chat)  # Authentication: sessions last 7 days (2025) vs 30 days (2026)
    keep = disputed(chat, "authentication", "30 days")

    llm, job = run_resolution(chat, keep, "The security policy was updated in 2026", {"authentication": AUTH_DECIDED})

    assert job["status"] == "done", job["error"]
    assert job["progress"]["updated"] == ["authentication"]
    shown = llm.page_calls("authentication")[0][1]["content"]
    assert "The user has decided that 30 days is correct. Their reason: The security policy was updated in 2026." in shown
    auth = store.page(chat, ALICE, "authentication")
    session = {c["value"]: c for c in auth["claims"] if c["claim_key"] == "session-length"}
    assert session["30 days"]["status"] == "current"
    assert (session["7 days"]["status"], session["7 days"]["reason_type"]) == ("superseded", "user_decision")
    assert "## Conflicts" not in auth["content"]
    assert "Sessions last 30 days [src: stack-2026.pdf p.2]" in auth["content"]
    assert ("| Session length | 7 days [src: stack-2025.pdf p.2] | 30 days | recorded " in auth["content"]
            and "| Decided by you: The security policy was updated in 2026 |" in auth["content"])
    assert auth["versions"][0]["reason"] == "You chose 30 days for Session length"
    assert next(p for p in store.overview(chat, ALICE)["pages"] if p["slug"] == "authentication")["conflicts"] == 0
    entry = store.changelog(chat, ALICE)[0]
    assert entry["event"] == "conflict_resolved"
    assert entry["summary"] == ("You chose 30 days for Session length (instead of 7 days). "
                                "Reason: The security policy was updated in 2026. Updated 1 page: Authentication.")


def add_sessions_page(chat, first_document, second_document):
    """A second page with the same conflict, written straight into the database."""
    with connection() as conn:
        sources = store.chunk_sources(conn, chat, ALICE, [(first_document, 1), (second_document, 1)])
        sections = [{"heading": "Length", "markdown": f"Sessions last 7 days {wf.reference(first_document, 1)} "
                                                      f"or 30 days {wf.reference(second_document, 1)}."}]
        page_id, _ = store.ensure_page(conn, chat, ALICE, slug="sessions", title="Sessions", page_type="concept")
        first = store.add_claim(conn, chat, ALICE, page_id, claim_key="session-duration", statement="7 days.",
                                value="7 days", sources=[{"document_id": first_document, "chunk_index": 1}])
        store.dispute_claim(conn, chat, ALICE, first, statement="30 days.", value="30 days", note="Undated.",
                            sources=[{"document_id": second_document, "chunk_index": 1}])
        claims = store.page_claims(conn, chat, ALICE, page_id)
        store.save_page(conn, chat, ALICE, slug="sessions", title="Sessions", page_type="concept", summary="Sessions.",
                        content=wf.render_page("Sessions", "Sessions.", sections, sources, claims),
                        body={"sections": sections, "sources": sources}, expected_version=0)


def test_the_same_conflict_on_another_page_is_settled_too():
    chat = new_chat()
    first = ingest_first(chat)
    second = ingest_second(chat)
    add_sessions_page(chat, first, second)

    _, job = run_resolution(chat, disputed(chat, "authentication", "30 days"), "", {
        "authentication": AUTH_DECIDED,
        "sessions": page("Sessions last 30 days [E2]; an earlier document gave 7 days [E1].", title="Sessions",
                         summary="Sessions.", heading="Length"),
    })

    assert job["status"] == "done", job["error"]
    assert sorted(job["progress"]["updated"]) == ["authentication", "sessions"]
    sessions = {c["value"]: c["status"] for c in store.page(chat, ALICE, "sessions")["claims"]}
    assert sessions == {"7 days": "superseded", "30 days": "current"}
    assert store.changelog(chat, ALICE)[0]["summary"] == (
        "You chose 30 days for Session length (instead of 7 days). Updated 2 pages: Authentication, Sessions.")


def test_a_failed_rewrite_leaves_the_conflict_open():
    chat = new_chat()
    ingest_first(chat)
    ingest_second(chat)
    keep = disputed(chat, "authentication", "30 days")
    content = store.page(chat, ALICE, "authentication")["content"]
    bad = page("This sentence cites nothing.")

    _, job = run_resolution(chat, keep, "", {"authentication": [bad, bad]})

    assert job["status"] == "failed" and "could not be rewritten correctly" in job["error"]
    assert store.page(chat, ALICE, "authentication")["content"] == content
    assert {c["status"] for c in store.page(chat, ALICE, "authentication")["claims"]
            if c["claim_key"] == "session-length"} == {"disputed"}


def test_a_conflict_already_settled_is_skipped():
    chat = new_chat()
    ingest_first(chat)
    ingest_second(chat)
    keep = disputed(chat, "authentication", "30 days")
    run_resolution(chat, keep, "", {"authentication": AUTH_DECIDED})
    llm, job = run_resolution(chat, keep, "", {})
    assert job["status"] == "done" and job["progress"]["skipped"] == "already_resolved" and llm.calls == []


# --- The maintenance check ---


def test_the_check_reports_each_kind_of_problem_with_a_suggestion():
    chat = new_chat()
    first = ingest_first(chat)
    second = ingest_second(chat)
    with connection() as conn:
        # A link to a page that does not exist, on a page nothing links to and the index does not list.
        sources = store.chunk_sources(conn, chat, ALICE, [(first, 0)])
        sections = [{"heading": "Notes", "markdown": f"See [[ghost-page]]. Auth0 is used {wf.reference(first, 0)}."}]
        store.save_page(conn, chat, ALICE, slug="auth-notes", title="Authentications", page_type="concept",
                        summary="Notes.", content=wf.render_page("Authentications", "Notes.", sections, sources),
                        body={"sections": sections, "sources": sources})
        # The 2025 document's passages disappear (as after re-reading it with different chunks).
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (first,))
    del second

    report = lint.check(chat, ALICE)
    kinds = {finding["kind"] for finding in report["findings"]}
    assert {"broken_link", "orphan_page", "missing_from_index", "unsupported_fact", "missing_citation",
            "unresolved_conflict", "possible_duplicate"} <= kinds
    assert report["counts"]["broken_link"] == 1
    conflict = next(f for f in report["findings"] if f["kind"] == "unresolved_conflict")
    assert conflict["detail"] == "Session length: 7 days vs 30 days." and conflict["pages"][0]["slug"] == "authentication"
    duplicate = next(f for f in report["findings"] if f["kind"] == "possible_duplicate")
    assert {p["slug"] for p in duplicate["pages"]} == {"authentication", "auth-notes"}
    assert all(finding["suggestion"] for finding in report["findings"])
    assert report["findings"][0]["kind"] == "unresolved_conflict"  # the most important first


def test_a_healthy_wiki_has_nothing_to_report():
    chat = new_chat()
    ingest_first(chat)
    report = lint.check(chat, ALICE)
    assert report["pages_checked"] == 2 and report["findings"] == []


def test_the_check_only_sees_the_users_own_wiki():
    chat = new_chat()
    ingest_first(chat)
    assert lint.check(chat, uuid4()) == {"pages_checked": 0, "counts": {kind: 0 for kind in lint.KIND_ORDER},
                                         "findings": []}


def test_near_duplicates_are_found_by_their_summaries_too():
    chat = new_chat()
    ingest_first(chat)
    with connection() as conn:
        for slug, title in (("signing-in", "Signing in"), ("log-in-process", "Log-in process")):
            page_id, _ = store.ensure_page(conn, chat, ALICE, slug=slug, title=title, page_type="concept")
            store.save_page(conn, chat, ALICE, slug=slug, title=title, page_type="concept", summary="How to sign in.",
                            content=f"# {title}\n", expected_version=0)
            store.replace_sections(conn, chat, ALICE, page_id, [(title, "How to sign in.")],
                                   [np.ones(384, dtype=np.float32)])
    pairs = [{p["slug"] for p in f["pages"]} for f in lint.check(chat, ALICE)["findings"] if f["kind"] == "possible_duplicate"]
    assert {"signing-in", "log-in-process"} in pairs
