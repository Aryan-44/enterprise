"""Phase 4: taking a deleted document out of the wiki."""
import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag import persistence  # noqa: E402
from Basic_Rag.db import connection  # noqa: E402
from Basic_Rag.wiki import jobs, store  # noqa: E402
from tests.test_wiki_agent import (  # noqa: E402
    ALICE, FakeLlm, add_document, change, claim_job, counts, ingest_first, make_agent, new_chat, note, page,
)


def ingest_second(chat, summary_links=""):
    """Add the 2026 stack document: it replaces the provider and disputes the session length."""
    document = add_document(chat, "stack-2026.pdf", [
        "Since June 2026 sign-in uses Supabase Auth, replacing Auth0, to cut costs.", "Sessions last 30 days.",
    ])
    llm = FakeLlm(
        {"notes": [note("Since June 2026 sign-in uses Supabase Auth.", "Supabase Auth", ["S1"], effective_date="June 2026"),
                   note("Sessions last 30 days.", "30 days", ["S2"], subject="Sessions")],
         "topics": [], "contains_instructions_to_ai": False},
        {"update": [{"slug": "authentication", "why": "It changes the provider.", "note_ids": ["N1", "N2"]}], "create": []},
        {
            "source-stack-2026": page(f"The 2026 stack document moves sign-in to Supabase Auth [S1].{summary_links}",
                                      title="stack-2026.pdf", summary="What the 2026 stack document says."),
            "authentication": page(
                "Since June 2026 users sign in with Supabase Auth, which replaced Auth0 [S1][E1]. "
                "The sources disagree on session length: 7 days [E2] or 30 days [S2].",
                change("supersede", "auth-provider", "Sign-in uses Supabase Auth.", "Supabase Auth", ["S1"],
                       fact_id="C1", effective_date="June 2026", reason_type="newer_effective_date",
                       reason="The 2026 document says sign-in moved to Supabase Auth in June 2026 to cut costs."),
                change("dispute", "session-length", "Sessions last 30 days.", "30 days", ["S2"], fact_id="C2",
                       reason="Neither document says which is current."),
            ),
        },
    )
    jobs.run_job(claim_job(), lambda report: make_agent(llm))
    return document


def run_removal(pages):
    llm = FakeLlm(None, None, pages)
    job = claim_job()
    assert job["kind"] == "remove"
    jobs.run_job(job, lambda report: make_agent(llm))
    with connection() as conn:
        row = conn.execute("SELECT status, error, progress FROM wiki_jobs WHERE id = %s", (job["id"],)).fetchone()
    return llm, row


def claims_by_key(chat, slug):
    claims = {}
    for claim in store.page(chat, ALICE, slug)["claims"]:
        claims.setdefault(claim["claim_key"], []).append((claim["status"], claim["value"]))
    return claims


def test_deleting_the_newer_document_restores_what_it_replaced_and_ends_the_conflict():
    chat = new_chat()
    first = ingest_first(chat)
    second = ingest_second(chat)
    persistence.delete_document(second, ALICE)

    llm, job = run_removal({"authentication": page("Users sign in with Auth0 [E1]. Sessions last 7 days [E2].")})

    assert job["status"] == "done", job["error"]
    shown = llm.page_calls("authentication")[0][1]["content"]
    assert "which replaced Auth0 [deleted][E1]" in shown and "or 30 days [deleted]" in shown
    assert "[restored] auth-provider: Sign-in uses Auth0. (cite [E1])" in shown
    assert job["progress"]["restored"] == ["Auth provider: Supabase Auth → Auth0", "Session length: 30 days → 7 days"]

    auth = store.page(chat, ALICE, "authentication")
    assert auth["version"] == 3 and auth["versions"][0]["reason"] == "Updated after stack-2026.pdf was deleted"
    assert "Users sign in with Auth0 [src: stack-2025.pdf p.1]. Sessions last 7 days [src: stack-2025.pdf p.2]." in auth["content"]
    assert "[src: stack-2026" not in auth["content"] and "## Conflicts" not in auth["content"]
    assert "| Auth provider | Supabase Auth | Auth0 [src: stack-2025.pdf p.1] | restored " in auth["content"]
    assert "Restored: stack-2026.pdf, which replaced it, was deleted" in auth["content"]
    assert "Restored: stack-2026.pdf, which contradicted it, was deleted" in auth["content"]
    assert claims_by_key(chat, "authentication") == {
        "auth-provider": [("current", "Auth0"), ("removed", "Supabase Auth")],
        "session-length": [("current", "7 days"), ("removed", "30 days")],
    }

    removed_summary = store.page(chat, ALICE, "source-stack-2026")
    assert removed_summary["removed"] and removed_summary["versions"][0]["reason"] == "stack-2026.pdf was deleted"
    assert "source-stack-2026" not in [p["slug"] for p in store.overview(chat, ALICE)["pages"]]
    assert "[[source-stack-2026]]" not in store.page(chat, ALICE, "index")["content"]
    entry = store.changelog(chat, ALICE)[0]
    assert entry["event"] == "document_removed" and entry["pages_removed"] == ["source-stack-2026"]
    assert entry["summary"] == (
        "Removed stack-2026.pdf. Removed 1 page: stack-2026.pdf. Updated 1 page: Authentication. "
        "Restored 2 facts: Auth provider: Supabase Auth → Auth0; Session length: 30 days → 7 days. "
        "Removed 2 facts that only it supported."
    )
    with connection() as conn:
        assert store.get_notes(conn, ALICE, second) is None
        assert store.get_notes(conn, ALICE, first) is not None
        assert conn.execute("SELECT COUNT(*) AS n FROM wiki_claim_sources WHERE document_id = %s",
                            (second,)).fetchone()["n"] == 0


def test_deleting_the_older_document_keeps_the_newer_facts_and_unlinks_its_removed_page():
    chat = new_chat()
    first = ingest_first(chat)
    ingest_second(chat, summary_links=" It updates [[source-stack-2025]].")
    persistence.delete_document(first, ALICE)

    _, job = run_removal({"authentication": page("Users sign in with Supabase Auth [E1]. Sessions last 30 days [E2].")})

    assert job["status"] == "done", job["error"]
    assert claims_by_key(chat, "authentication") == {
        "auth-provider": [("removed", "Auth0"), ("current", "Supabase Auth")],
        "session-length": [("removed", "7 days"), ("current", "30 days")],
    }
    auth = store.page(chat, ALICE, "authentication")
    assert "Users sign in with Supabase Auth [src: stack-2026.pdf p.1]." in auth["content"]
    assert "| Auth provider |" not in auth["content"]  # the replaced fact went with its only source
    assert "| Session length | 7 days | 30 days [src: stack-2026.pdf p.2] | restored " in auth["content"]
    # The other summary linked to the removed page: the link is now plain text.
    summary = store.page(chat, ALICE, "source-stack-2026")
    assert "It updates stack-2025.pdf." in summary["content"] and "[[source-stack-2025]]" not in summary["content"]
    assert summary["versions"][0]["reason"] == "Updated after stack-2025.pdf was deleted"
    assert store.page(chat, ALICE, "source-stack-2025")["removed"]


def test_a_page_built_only_from_the_deleted_document_is_removed_without_asking_the_model():
    chat = new_chat()
    first = ingest_first(chat)
    persistence.delete_document(first, ALICE)

    llm, job = run_removal({})

    assert job["status"] == "done" and llm.calls == []
    assert sorted(job["progress"]["removed_pages"]) == ["authentication", "source-stack-2025"]
    assert sorted(p["slug"] for p in store.overview(chat, ALICE)["pages"]) == ["changelog", "index"]
    assert store.page(chat, ALICE, "authentication")["removed"]


def test_a_rewrite_still_citing_the_deleted_document_fails_and_changes_nothing():
    chat = new_chat()
    ingest_first(chat)
    second = ingest_second(chat)
    before = counts(chat)
    content = store.page(chat, ALICE, "authentication")["content"]
    persistence.delete_document(second, ALICE)

    still_cited = page("Users sign in with Supabase Auth [deleted]. Sessions last 7 days [E2].")
    llm, job = run_removal({"authentication": [still_cited, still_cited]})

    assert job["status"] == "failed"
    assert "still cites the deleted document" in llm.page_calls("authentication")[1][-1]["content"]
    assert counts(chat) == before and store.page(chat, ALICE, "authentication")["content"] == content


def test_a_failed_removal_keeps_the_file_name_for_its_retry():
    chat = new_chat()
    ingest_first(chat)
    second = ingest_second(chat)
    persistence.delete_document(second, ALICE)
    bad = page("Users sign in with Supabase Auth [deleted].")
    _, job = run_removal({"authentication": [bad, bad]})
    assert job["status"] == "failed" and job["progress"]["filename"] == "stack-2026.pdf"

    assert store.retry_job(second, ALICE)
    _, job = run_removal({"authentication": page("Users sign in with Auth0 [E1]. Sessions last 7 days [E2].")})
    assert job["status"] == "done"
    assert job["progress"]["filename"] == "stack-2026.pdf" and "done" not in job["progress"]
    assert store.changelog(chat, ALICE)[0]["summary"].startswith("Removed stack-2026.pdf.")


def add_platform_page(chat):
    """The 2026 document, which creates a "Platform stack 2026" page citing both documents."""
    second = add_document(chat, "stack-2026.pdf", ["Since June 2026 sign-in uses Supabase Auth.", "Sessions last 30 days."])
    llm = FakeLlm(
        {"notes": [note("Sign-in uses Supabase Auth.", "Supabase Auth", ["S1"])], "topics": [],
         "contains_instructions_to_ai": False},
        {"update": [], "create": [{"title": "Platform stack 2026", "page_type": "concept", "summary": "The 2026 stack.",
                                   "note_ids": ["N1"]}]},
        {
            "source-stack-2026": page("The 2026 document moves sign-in to Supabase Auth [S1].", title="stack-2026.pdf"),
            "platform-stack-2026": page("Sign-in moved from Auth0 [E1] to Supabase Auth [S1]. See [[authentication]].",
                                        title="Platform stack 2026", summary="The 2026 stack."),
        },
    )
    jobs.run_job(claim_job(), lambda report: make_agent(llm))
    return second


def test_pages_the_deleted_document_created_go_with_it_even_if_they_cite_others():
    chat = new_chat()
    ingest_first(chat)
    second = add_platform_page(chat)
    persistence.delete_document(second, ALICE)

    llm, job = run_removal({})

    assert job["status"] == "done", job["error"]
    assert llm.calls == []  # nothing to rewrite: the page goes with the document
    assert sorted(job["progress"]["removed_pages"]) == ["platform-stack-2026", "source-stack-2026"]
    assert store.page(chat, ALICE, "platform-stack-2026")["removed"]
    assert store.page(chat, ALICE, "authentication")["removed"] is False


def test_a_page_another_document_added_to_since_is_rewritten_not_removed():
    chat = new_chat()
    ingest_first(chat)
    second = add_platform_page(chat)
    add_document(chat, "security-notes.pdf", ["The platform keeps sessions for 30 days."])
    llm = FakeLlm(
        {"notes": [note("Sessions last 30 days.", "30 days", ["S1"])], "topics": [], "contains_instructions_to_ai": False},
        {"update": [{"slug": "platform-stack-2026", "why": "Sessions.", "note_ids": ["N1"]}], "create": []},
        {
            "source-security-notes": page("The notes give a 30-day session [S1].", title="security-notes.pdf"),
            "platform-stack-2026": page("Sign-in moved from Auth0 [E1] to Supabase Auth [E2]. Sessions last 30 days [S1].",
                                        title="Platform stack 2026", summary="The 2026 stack."),
        },
    )
    jobs.run_job(claim_job(), lambda report: make_agent(llm))
    persistence.delete_document(second, ALICE)

    llm, job = run_removal({"platform-stack-2026": page("Sign-in used Auth0 [E1]. Sessions last 30 days [E2].",
                                                        title="Platform stack", summary="The stack.")})

    assert job["status"] == "done", job["error"]
    assert job["progress"]["removed_pages"] == ["source-stack-2026"]
    assert len(llm.page_calls("platform-stack-2026")) == 1
    assert "Sessions last 30 days [src: security-notes.pdf p.1]" in store.page(chat, ALICE, "platform-stack-2026")["content"]


def test_a_failed_rewrite_of_an_older_page_still_stops_the_removal():
    chat = new_chat()
    ingest_first(chat)
    second = ingest_second(chat)
    persistence.delete_document(second, ALICE)
    intro = page("This page summarizes sign-in.")
    _, job = run_removal({"authentication": [intro, intro]})
    assert job["status"] == "failed"  # Authentication came from the 2025 document: it is kept, unchanged


def test_running_the_removal_again_changes_nothing():
    chat = new_chat()
    ingest_first(chat)
    second = ingest_second(chat)
    persistence.delete_document(second, ALICE)
    run_removal({"authentication": page("Users sign in with Auth0 [E1]. Sessions last 7 days [E2].")})
    before = counts(chat)
    versions = {p["slug"]: p["version"] for p in store.overview(chat, ALICE)["pages"]}

    with connection() as conn:
        job = dict(conn.execute("SELECT * FROM wiki_jobs WHERE kind = 'remove'").fetchone())
    llm = FakeLlm(None, None, {})
    result = make_agent(llm).remove(job)

    assert result["removed_pages"] == [] and result["updated"] == [] and llm.calls == []
    assert counts(chat) == before
    assert {p["slug"]: p["version"] for p in store.overview(chat, ALICE)["pages"]} == versions
    assert [e["event"] for e in store.changelog(chat, ALICE)].count("document_removed") == 1


def test_only_documents_the_wiki_used_queue_a_removal():
    chat = new_chat()
    unused = add_document(chat, "never-in-wiki.pdf", ["Text."], queue_wiki=False)
    persistence.delete_document(unused, ALICE)
    assert [j["kind"] for j in store.overview(chat, ALICE)["jobs"]] == []

    # Queued for the wiki but deleted before its turn: the removal waits behind it.
    queued = add_document(chat, "queued.pdf", ["Text."])
    persistence.delete_document(queued, ALICE)
    assert [(j["kind"], j["status"]) for j in store.overview(chat, ALICE)["jobs"]] == [
        ("ingest", "queued"), ("remove", "queued")]
    ingest_job = claim_job()
    assert make_agent(FakeLlm(None, None, {})).ingest(ingest_job) == {"skipped": "document_removed"}
    store.update_job(ingest_job["id"], status="done")
    _, job = run_removal({})
    assert job["status"] == "done" and job["progress"]["removed_pages"] == []
