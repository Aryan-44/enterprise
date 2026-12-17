from uuid import uuid4

import numpy as np
import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag import persistence  # noqa: E402
from Basic_Rag.db import connection  # noqa: E402
from Basic_Rag.wiki import format as wf  # noqa: E402
from Basic_Rag.wiki import store  # noqa: E402

ALICE, BOB = uuid4(), uuid4()
WIKI_TABLES = [
    "wiki_pages", "wiki_page_versions", "wiki_links", "wiki_claims", "wiki_claim_sources",
    "wiki_changelog", "wiki_sections", "wiki_jobs", "wiki_source_notes",
]


def new_chat(user_id=ALICE):
    chat_id = uuid4()
    persistence.create_chat(chat_id, user_id)
    return chat_id


def add_document(chat_id, filename="plan.pdf", pages=(1, 2), user_id=ALICE):
    document_id = uuid4()
    persistence.add_document(
        {
            "id": document_id, "chat_id": chat_id, "user_id": user_id, "filename": filename,
            "source_type": "file", "storage_path": f"{user_id}/{chat_id}/{document_id}.pdf",
        },
        [{"chunk": f"text on page {page}", "page_number": page, "heading": "Plan > Auth"} for page in pages],
        [np.zeros(384, dtype=np.float32) for _ in pages],
        5,
    )
    return document_id


def source(document_id, chunk_index=0):
    return {"document_id": document_id, "chunk_index": chunk_index}


def save(conn, chat_id, slug="authentication", content="# Authentication\n", user_id=ALICE, **fields):
    return store.save_page(
        conn, chat_id, user_id, slug=slug, title=fields.pop("title", slug.title()),
        page_type=fields.pop("page_type", "concept"), summary=fields.pop("summary", "How users sign in."),
        content=content, **fields,
    )


def count(table, **where):
    clause = " AND ".join(f"{name} = %s" for name in where) or "true"
    with connection() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {clause}", tuple(where.values())).fetchone()["n"]


# --- Pages and versions ---


def test_every_version_of_a_page_is_kept_with_its_reason():
    chat = new_chat()
    with connection() as conn:
        assert store.lock_chat(conn, chat, ALICE)
        first = save(conn, chat, reason="Created from plan.pdf")
        unchanged = save(conn, chat, reason="Same content again")
        second = save(conn, chat, content="# Authentication\nNow with Supabase.\n", reason="Updated from stack.docx")

    assert (first["version"], unchanged["changed"], second["version"]) == (1, False, 2)
    page = store.page(chat, ALICE, "authentication")
    assert page["version"] == 2 and "Supabase" in page["content"]
    assert [(v["version"], v["reason"]) for v in page["versions"]] == [
        (2, "Updated from stack.docx"), (1, "Created from plan.pdf"),
    ]
    assert store.page_version(chat, ALICE, "authentication", 1)["content"] == "# Authentication\n"


def test_an_update_based_on_an_old_version_is_refused():
    chat = new_chat()
    with connection() as conn:
        save(conn, chat)
        save(conn, chat, content="v2", expected_version=1)
        with pytest.raises(store.VersionConflict):
            save(conn, chat, content="v3 from a stale read", expected_version=1)
    assert store.page(chat, ALICE, "authentication")["content"] == "v2"


def test_a_removed_page_keeps_its_history_and_leaves_the_index():
    chat = new_chat()
    with connection() as conn:
        save(conn, chat, slug="source-plan", page_type="source_summary")
        assert store.remove_page(conn, chat, ALICE, "source-plan", "plan.pdf was deleted")
        assert not store.remove_page(conn, chat, ALICE, "source-plan", "again")

    assert store.overview(chat, ALICE)["pages"] == []
    removed = store.page(chat, ALICE, "source-plan")
    assert removed["removed"] and removed["versions"][0]["reason"] == "plan.pdf was deleted"


def test_invalid_slugs_and_page_types_are_refused():
    chat = new_chat()
    with connection() as conn:
        with pytest.raises(ValueError):
            save(conn, chat, slug="Not A Slug")
        with pytest.raises(ValueError):
            save(conn, chat, page_type="essay")


# --- Links ---


def test_links_are_rebuilt_and_unknown_or_removed_pages_are_reported():
    chat = new_chat()
    with connection() as conn:
        auth = save(conn, chat)
        save(conn, chat, slug="supabase")
        save(conn, chat, slug="auth0")
        store.remove_page(conn, chat, ALICE, "auth0", "merged")
        unresolved = store.replace_links(conn, chat, ALICE, auth["id"], ["supabase", "auth0", "missing", "supabase"])
        assert unresolved == ["auth0", "missing"]

    assert [link["slug"] for link in store.page(chat, ALICE, "authentication")["links"]] == ["supabase"]
    assert [link["slug"] for link in store.page(chat, ALICE, "supabase")["backlinks"]] == ["authentication"]

    with connection() as conn:
        store.replace_links(conn, chat, ALICE, auth["id"], [])
    assert store.page(chat, ALICE, "supabase")["backlinks"] == []


# --- Facts ---


def test_a_fact_must_cite_a_chunk_of_this_chat():
    chat, other_chat = new_chat(), new_chat()
    document = add_document(chat)
    elsewhere = add_document(other_chat, "other.pdf")
    with connection() as conn:
        page = save(conn, chat)
        claim = store.add_claim(
            conn, chat, ALICE, page["id"], claim_key="auth-provider", statement="Uses Auth0.", value="Auth0",
            sources=[source(document, 1)],
        )
        [stored] = store.page_claims(conn, chat, ALICE, page["id"])
        assert stored["id"] == claim
        assert stored["sources"] == [
            {"document_id": str(document), "chunk_index": 1, "page_number": 2, "section": "Plan > Auth", "filename": "plan.pdf"}
        ]
        for bad in ([source(document, 99)], [source(elsewhere, 0)], [source(uuid4(), 0)], []):
            with pytest.raises(store.UnknownSource):
                with conn.transaction():
                    store.add_claim(conn, chat, ALICE, page["id"], claim_key="x", statement="y", sources=bad)


def test_a_changed_fact_is_kept_as_superseded_with_when_why_and_by_what():
    chat = new_chat()
    old_document = add_document(chat, "stack-2025.pdf")
    new_document = add_document(chat, "stack-2026.pdf", pages=(3,))
    with connection() as conn:
        page = save(conn, chat)
        old = store.add_claim(
            conn, chat, ALICE, page["id"], claim_key="auth-provider", statement="Sign-in uses Auth0.",
            value="Auth0", sources=[source(old_document)],
        )
        new = store.supersede_claim(
            conn, chat, ALICE, old, statement="Sign-in uses Supabase Auth.", value="Supabase Auth",
            effective_date="June 2026", sources=[source(new_document)], reason_type="newer_effective_date",
            reason="The 2026 stack document says the switch happened in June 2026 to cut costs.",
        )
        claims = {claim["id"]: claim for claim in store.page_claims(conn, chat, ALICE, page["id"])}
        # Only current facts can be replaced.
        with pytest.raises(store.NotFound):
            with conn.transaction():
                store.supersede_claim(conn, chat, ALICE, old, statement="x", sources=[source(new_document)],
                                      reason_type="other", reason="")

    assert claims[old]["status"] == "superseded"
    assert claims[old]["superseded_by"] == new and claims[old]["superseded_at"] is not None
    assert claims[old]["supersede_reason_type"] == "newer_effective_date"
    assert claims[old]["sources"][0]["filename"] == "stack-2025.pdf"  # the old source stays
    assert claims[new]["status"] == "current" and claims[new]["effective_date"] == "June 2026"

    [row] = wf.history_rows(list(claims.values()))
    assert (row["before"], row["now"]) == ("Auth0 [src: stack-2025.pdf p.1]", "Supabase Auth")
    assert row["changed"].startswith("June 2026 (stated), recorded ")
    assert row["source"] == "[src: stack-2026.pdf p.3]"
    assert row["reason"].startswith("Newer date: The 2026 stack document")


def test_a_contradiction_without_a_clear_winner_keeps_both_as_disputed():
    chat = new_chat()
    first_document, second_document = add_document(chat, "a.pdf"), add_document(chat, "b.pdf")
    with connection() as conn:
        page = save(conn, chat)
        first = store.add_claim(conn, chat, ALICE, page["id"], claim_key="session-length",
                                statement="Sessions last 7 days.", value="7 days", sources=[source(first_document)])
        second = store.dispute_claim(conn, chat, ALICE, first, statement="Sessions last 30 days.", value="30 days",
                                     sources=[source(second_document)], note="Neither source is dated.")
        claims = {claim["id"]: claim for claim in store.page_claims(conn, chat, ALICE, page["id"])}

    assert {claims[first]["status"], claims[second]["status"]} == {"disputed"}
    assert claims[first]["conflict_with"] == second and claims[second]["conflict_with"] == first
    assert store.overview(chat, ALICE)["pages"][0]["conflicts"] == 1


def test_a_page_has_one_current_fact_per_key():
    chat = new_chat()
    document = add_document(chat)
    with connection() as conn:
        page = save(conn, chat)
        store.add_claim(conn, chat, ALICE, page["id"], claim_key="auth-provider", statement="Auth0",
                        sources=[source(document)])
        with pytest.raises(Exception, match="wiki_claims_current_key"):
            with conn.transaction():
                store.add_claim(conn, chat, ALICE, page["id"], claim_key="auth-provider", statement="Again",
                                sources=[source(document)])


def test_a_known_source_is_added_once():
    chat = new_chat()
    document = add_document(chat)
    with connection() as conn:
        page = save(conn, chat)
        claim = store.add_claim(conn, chat, ALICE, page["id"], claim_key="k", statement="s", sources=[source(document)])
        store.add_claim_sources(conn, chat, ALICE, claim, [source(document), source(document, 1)])
    assert count("wiki_claim_sources", claim_id=claim) == 2


# --- Changelog and jobs (idempotent) ---


def test_a_document_gets_one_changelog_entry_and_one_job_per_kind():
    chat = new_chat()
    document = add_document(chat)
    with connection() as conn:
        assert store.add_changelog(conn, chat, ALICE, event="document_added", summary="Added plan.pdf.",
                                   document_id=document, pages_created=["source-plan"])
        assert not store.add_changelog(conn, chat, ALICE, event="document_added", summary="Again.",
                                       document_id=document)
        assert store.add_changelog(conn, chat, ALICE, event="document_removed", summary="Removed plan.pdf.",
                                   document_id=document)
        assert store.enqueue_job(conn, chat, ALICE, "ingest", document) is not None
        assert store.enqueue_job(conn, chat, ALICE, "ingest", document) is None
        assert store.enqueue_job(conn, chat, ALICE, "remove", document) is not None

    entries = store.changelog(chat, ALICE)
    assert [entry["summary"] for entry in entries] == ["Removed plan.pdf.", "Added plan.pdf."]
    assert entries[1]["pages_created"] == ["source-plan"]
    assert [(job["kind"], job["status"]) for job in store.overview(chat, ALICE)["jobs"]] == [
        ("ingest", "queued"), ("remove", "queued"),
    ]


def test_chunk_sources_label_only_this_chats_chunks():
    chat, other_chat = new_chat(), new_chat()
    document, elsewhere = add_document(chat), add_document(other_chat)
    with connection() as conn:
        found = store.chunk_sources(conn, chat, ALICE, [(document, 1), (document, 7), (elsewhere, 0)])
    assert list(found) == [wf.source_key(document, 1)]
    assert wf.source_label(found[wf.source_key(document, 1)]) == "plan.pdf p.2"


# --- Isolation, cascade and row-level security ---


def alice_wiki():
    chat = new_chat(ALICE)
    document = add_document(chat)
    with connection() as conn:
        page = save(conn, chat)
        target = save(conn, chat, slug="supabase")
        store.replace_links(conn, chat, ALICE, page["id"], ["supabase"])
        claim = store.add_claim(conn, chat, ALICE, page["id"], claim_key="k", statement="s", sources=[source(document)])
        store.add_changelog(conn, chat, ALICE, event="document_added", summary="Added.", document_id=document)
        store.enqueue_job(conn, chat, ALICE, "ingest", document)
        conn.execute(
            "INSERT INTO wiki_sections (page_id, chat_id, user_id, section_index, heading, content, embedding)"
            " VALUES (%s, %s, %s, 0, 'Overview', 'text', %s)",
            (page["id"], chat, ALICE, np.zeros(384, dtype=np.float32)),
        )
        conn.execute(
            "INSERT INTO wiki_source_notes (document_id, chat_id, user_id, notes) VALUES (%s, %s, %s, '[]')",
            (document, chat, ALICE),
        )
    return chat, document, page["id"], target["id"], claim


def test_another_user_can_neither_read_nor_change_a_wiki():
    chat, document, page_id, target_id, claim = alice_wiki()

    assert store.overview(chat, BOB) == {"pages": [], "jobs": []}
    assert store.page(chat, BOB, "authentication") is None
    assert store.page_version(chat, BOB, "authentication", 1) is None
    assert store.changelog(chat, BOB) == []
    with connection() as conn:
        assert not store.lock_chat(conn, chat, BOB)
        assert store.chunk_sources(conn, chat, BOB, [(document, 0)]) == {}
        assert store.page_claims(conn, chat, BOB, page_id) == []
        assert store.live_slugs(conn, chat, BOB) == set()
        assert not store.remove_page(conn, chat, BOB, "authentication", "sneaky")
        assert store.enqueue_job(conn, chat, BOB, "lint") is None
        assert not store.add_changelog(conn, chat, BOB, event="lint_fix", summary="sneaky")
        attempts = [
            lambda: save(conn, chat, slug="sneaky", user_id=BOB),
            lambda: save(conn, chat, content="overwritten", user_id=BOB),  # Bob's view: no such page, and no chat
            lambda: store.replace_links(conn, chat, BOB, page_id, []),
            lambda: store.add_claim(conn, chat, BOB, page_id, claim_key="k2", statement="s", sources=[source(document)]),
            lambda: store.supersede_claim(conn, chat, BOB, claim, statement="x", sources=[source(document)],
                                          reason_type="other", reason=""),
            lambda: store.dispute_claim(conn, chat, BOB, claim, statement="x", sources=[source(document)], note=""),
        ]
        for attempt in attempts:
            with pytest.raises(store.WikiStoreError):
                with conn.transaction():
                    attempt()

    # Alice's wiki is untouched, row for row.
    assert store.page(chat, ALICE, "authentication")["content"] == "# Authentication\n"
    assert [link["slug"] for link in store.page(chat, ALICE, "authentication")["links"]] == ["supabase"]
    assert count("wiki_pages", user_id=BOB) == 0
    assert all(count(table, user_id=BOB) == 0 for table in WIKI_TABLES)


def test_deleting_a_chat_deletes_its_whole_wiki():
    chat, *_ = alice_wiki()
    assert all(count(table, chat_id=chat) > 0 for table in WIKI_TABLES)
    persistence.delete_chat(chat, ALICE)
    assert all(count(table, chat_id=chat) == 0 for table in WIKI_TABLES)


def test_row_level_security_is_on_for_every_wiki_table():
    with connection() as conn:
        rows = conn.execute(
            "SELECT relname, relrowsecurity FROM pg_class WHERE relname = ANY(%s)", (WIKI_TABLES,)
        ).fetchall()
    assert {row["relname"]: row["relrowsecurity"] for row in rows} == {table: True for table in WIKI_TABLES}
