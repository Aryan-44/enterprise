from uuid import uuid4

import numpy as np
import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag import persistence  # noqa: E402

ALICE, BOB = uuid4(), uuid4()


def vector(*values):
    full = np.zeros(384, dtype=np.float32)
    full[: len(values)] = values
    return full


def search(chat_id, user_id, query_vector, text="", limit=10):
    """Vector candidates in vector order (keyword-only matches last)."""
    results = persistence.search_candidates(chat_id, user_id, query_vector, text, limit)
    return sorted(results, key=lambda result: result["vector_rank"] or 10**6)


def add_document(chat_id, filename, texts_and_vectors, user_id=ALICE, max_documents=5):
    document_id = uuid4()
    chunks = [{"chunk": text, "page_number": 1} for text, _ in texts_and_vectors]
    embeddings = [embedding for _, embedding in texts_and_vectors]
    result = persistence.add_document(
        {
            "id": document_id,
            "chat_id": chat_id,
            "user_id": user_id,
            "filename": filename,
            "source_type": "file",
            "storage_path": f"{user_id}/{chat_id}/{document_id}.pdf",
        },
        chunks,
        embeddings,
        max_documents,
    )
    return document_id if result == "added" else result


def new_chat(user_id=ALICE):
    chat_id = uuid4()
    persistence.create_chat(chat_id, user_id)
    return chat_id


def test_search_only_returns_chunks_from_the_requested_chat():
    chat_a, chat_b = new_chat(), new_chat()
    add_document(chat_a, "a.pdf", [("chat A text", vector(1, 0))])
    add_document(chat_b, "b.pdf", [("chat B text", vector(1, 0))])

    results = search(chat_a, ALICE, vector(1, 0))

    assert [result["text_chunk"] for result in results] == ["chat A text"]
    assert results[0]["source"] == "a.pdf"


def test_users_cannot_see_or_change_each_others_data():
    alice_chat = new_chat(ALICE)
    document_id = add_document(alice_chat, "private.pdf", [("secret", vector(1))])
    persistence.add_exchange(alice_chat, ALICE, "question", "answer")

    assert persistence.list_chats(BOB) == []
    assert persistence.get_chat(alice_chat, BOB) is None
    assert not persistence.chat_exists(alice_chat, BOB)
    assert persistence.get_messages(alice_chat, BOB) == []
    assert persistence.count_chat_documents(alice_chat, BOB) == 0
    assert search(alice_chat, BOB, vector(1)) == []
    assert persistence.get_document(document_id, BOB) is None
    assert persistence.delete_document(document_id, BOB) is None
    assert persistence.delete_chat(alice_chat, BOB) is None
    assert not persistence.add_exchange(alice_chat, BOB, "sneaky", "answer")
    assert add_document(alice_chat, "sneaky.pdf", [("x", vector(1))], user_id=BOB) == "chat_not_found"

    chat = persistence.get_chat(alice_chat, ALICE)
    assert [m["content"] for m in chat["messages"]] == ["question", "answer"]
    assert [d["filename"] for d in chat["uploadedDocuments"]] == ["private.pdf"]


def test_list_chats_only_returns_the_users_chats():
    alice_chat, bob_chat = new_chat(ALICE), new_chat(BOB)
    assert [chat["id"] for chat in persistence.list_chats(ALICE)] == [str(alice_chat)]
    assert [chat["id"] for chat in persistence.list_chats(BOB)] == [str(bob_chat)]


def test_vector_candidates_are_ranked_by_similarity():
    chat_id = new_chat()
    add_document(chat_id, "doc.pdf", [("close", vector(1, 0.1)), ("far", vector(0, 1)), ("closest", vector(1, 0))])

    results = search(chat_id, ALICE, vector(1, 0))

    assert [result["text_chunk"] for result in results] == ["closest", "close", "far"]
    assert [result["vector_rank"] for result in results] == [1, 2, 3]
    assert results[0]["similarity"] == pytest.approx(1.0)


def test_keyword_search_finds_exact_terms_the_vectors_miss():
    chat_id = new_chat()
    add_document(chat_id, "doc.pdf", [
        ("Lock contention during incident INC-212 delayed reconciliation.", vector(0, 1)),
        ("A long unrelated passage about scoring rubrics and raters.", vector(1, 0)),
    ])

    results = persistence.search_candidates(chat_id, ALICE, vector(1, 0), "What happened in INC-212?", limit=1)

    by_text = {result["text_chunk"][:6]: result for result in results}
    assert by_text["Lock c"]["keyword_rank"] == 1, "found by keyword although its vector is far away"
    assert by_text["Lock c"]["vector_rank"] is None
    assert by_text["A long"]["vector_rank"] == 1


def test_keyword_ranking_prefers_short_specific_passages():
    chat_id = new_chat()
    long_text = "INC-212 is mentioned once in this very long table. " + "Filler words about other topics. " * 60
    add_document(chat_id, "doc.pdf", [(long_text, vector(1)), ("INC-212: queue backlog incident.", vector(1))])

    results = persistence.search_candidates(chat_id, ALICE, vector(1), "INC-212", limit=10)

    best = min(results, key=lambda result: result["keyword_rank"])
    assert best["text_chunk"].startswith("INC-212: queue backlog")


def test_questions_made_only_of_stop_words_still_return_vector_results():
    chat_id = new_chat()
    add_document(chat_id, "doc.pdf", [("Some passage text here.", vector(1))])
    results = persistence.search_candidates(chat_id, ALICE, vector(1), "what is it?", limit=10)
    assert [result["keyword_rank"] for result in results] == [None]


def test_keyword_search_respects_ownership():
    alice_chat = new_chat(ALICE)
    add_document(alice_chat, "doc.pdf", [("Secret code ZX-99 lives here.", vector(1))])
    assert persistence.search_candidates(alice_chat, BOB, vector(1), "ZX-99", limit=10) == []


def test_document_limit_is_enforced():
    chat_id = new_chat()
    assert add_document(chat_id, "one.pdf", [("text", vector(1))], max_documents=1) != "too_many_documents"
    assert add_document(chat_id, "two.pdf", [("text", vector(1))], max_documents=1) == "too_many_documents"
    assert persistence.count_chat_documents(chat_id, ALICE) == 1


def test_deleting_a_document_removes_its_chunks():
    chat_id = new_chat()
    document_id = add_document(chat_id, "doc.pdf", [("text", vector(1))])

    assert persistence.delete_document(document_id, ALICE) == f"{ALICE}/{chat_id}/{document_id}.pdf"
    assert search(chat_id, ALICE, vector(1)) == []
    assert persistence.delete_document(document_id, ALICE) is None


def test_deleting_a_chat_removes_everything_and_returns_file_paths():
    chat_id = new_chat()
    document_id = add_document(chat_id, "doc.pdf", [("text", vector(1))])
    persistence.add_exchange(chat_id, ALICE, "question", "answer")

    assert persistence.delete_chat(chat_id, ALICE) == [f"{ALICE}/{chat_id}/{document_id}.pdf"]
    assert persistence.get_chat(chat_id, ALICE) is None
    assert search(chat_id, ALICE, vector(1)) == []
    assert persistence.get_messages(chat_id, ALICE) == []


def test_exchange_saves_both_messages_and_sets_the_title():
    chat_id = new_chat()
    persistence.add_exchange(chat_id, ALICE, "What is in the report?", "A summary.")

    chat = persistence.get_chat(chat_id, ALICE)
    assert [(m["role"], m["content"]) for m in chat["messages"]] == [
        ("user", "What is in the report?"),
        ("assistant", "A summary."),
    ]
    assert chat["title"] == "What is in the report?"


def test_document_title_drops_only_the_file_extension():
    chat_id = new_chat()
    add_document(chat_id, "en.wikipedia.org/wiki/RAG", [("text", vector(1))])
    assert persistence.get_chat(chat_id, ALICE)["title"] == "en.wikipedia.org/wiki/RAG"


@pytest.mark.parametrize("bad_id", ["not-a-uuid", "", "1; DROP TABLE chats"])
def test_invalid_ids_are_treated_as_missing(bad_id):
    assert persistence.get_chat(bad_id, ALICE) is None
    assert persistence.get_document(bad_id, ALICE) is None
    assert persistence.delete_chat(bad_id, ALICE) is None
    assert persistence.delete_document(bad_id, ALICE) is None


def test_recent_messages_are_returned_oldest_first():
    chat_id = new_chat()
    for number in range(3):
        persistence.add_exchange(chat_id, ALICE, f"q{number}", f"a{number}")

    assert [m["content"] for m in persistence.get_messages(chat_id, ALICE, limit=4)] == ["q1", "a1", "q2", "a2"]


def test_unowned_chats_from_before_sign_in_can_be_assigned():
    from Basic_Rag.db import connection

    legacy_chat = uuid4()
    with connection() as conn:
        conn.execute("INSERT INTO chats (id) VALUES (%s)", (legacy_chat,))
    assert add_document(legacy_chat, "old.pdf", [("old text", vector(1))], user_id=None) != "chat_not_found"
    assert persistence.list_chats(ALICE) == []

    assert persistence.assign_unowned(ALICE) == 1
    assert search(legacy_chat, ALICE, vector(1))[0]["text_chunk"] == "old text"
    assert persistence.get_chat(legacy_chat, ALICE)["uploadedDocuments"][0]["filename"] == "old.pdf"
    assert persistence.assign_unowned(BOB) == 0


def test_replace_chunks_swaps_a_documents_chunks_and_keeps_its_owner():
    chat_id = new_chat()
    document_id = add_document(chat_id, "doc.pdf", [("old chunk", vector(1))])

    new_chunks = [{"chunk": "new chunk", "page_number": 2, "heading": "Section"}]
    assert persistence.replace_chunks(document_id, new_chunks, [vector(1)])

    results = search(chat_id, ALICE, vector(1))
    assert [(r["text_chunk"], r["page_number"], r["heading"]) for r in results] == [("new chunk", 2, "Section")]
    assert search(chat_id, BOB, vector(1)) == []
    assert not persistence.replace_chunks(uuid4(), new_chunks, [vector(1)])


def test_every_document_gets_candidates_even_when_another_dominates():
    chat_id = new_chat()
    add_document(chat_id, "big.pdf", [(f"big passage {i}", vector(1, 0.01 * i)) for i in range(10)])
    add_document(chat_id, "small.docx", [("small passage one", vector(0, 1)), ("small passage two", vector(0.1, 1))])

    without = persistence.search_candidates(chat_id, ALICE, vector(1, 0), "", limit=3)
    with_reserve = persistence.search_candidates(chat_id, ALICE, vector(1, 0), "", limit=3, per_document=2)

    assert {r["source"] for r in without} == {"big.pdf"}
    small = [r for r in with_reserve if r["source"] == "small.docx"]
    assert len(small) == 2
    assert all(r["vector_rank"] > 3 for r in small), "they keep their real (low) chat-wide rank"


def test_overviews_are_stored_copied_and_replaced():
    first, second = new_chat(), new_chat()
    document_id = uuid4()
    persistence.add_document(
        {"id": document_id, "chat_id": first, "user_id": ALICE, "filename": "plan.pdf",
         "source_type": "file", "storage_path": "p", "overview": "Title: Plan"},
        [{"chunk": "text", "page_number": 1}], [vector(1)], 5,
    )
    persistence.add_document(
        {"id": uuid4(), "chat_id": second, "user_id": ALICE, "filename": "copy.pdf",
         "source_type": "file", "storage_path": "q"},
        None, None, 5, copy_chunks_from=document_id,
    )
    strip = lambda rows: [{"filename": r["filename"], "overview": r["overview"]} for r in rows]
    assert strip(persistence.document_overviews(first, ALICE)) == [{"filename": "plan.pdf", "overview": "Title: Plan"}]
    assert strip(persistence.document_overviews(second, ALICE)) == [{"filename": "copy.pdf", "overview": "Title: Plan"}]
    assert persistence.document_overviews(first, BOB) == []

    persistence.replace_chunks(document_id, [{"chunk": "new", "page_number": 1}], [vector(1)], "Title: Plan v2")
    assert persistence.document_overviews(first, ALICE)[0]["overview"] == "Title: Plan v2"


def test_missing_overviews_are_built_from_stored_chunks_once():
    from Basic_Rag import rag

    chat_id = new_chat()
    persistence.add_document(
        {"id": uuid4(), "chat_id": chat_id, "user_id": ALICE, "filename": "old.pdf",
         "source_type": "file", "storage_path": "p"},
        [{"chunk": "An old document from before overviews.", "page_number": 1, "heading": "Old > Intro"}],
        [vector(1)], 5,
    )
    assert persistence.document_overviews(chat_id, ALICE)[0]["overview"] is None

    built = rag.document_overviews(ALICE, chat_id)[0]["overview"]
    assert built == "Title: Old\nSections: Intro\nBegins: An old document from before overviews."
    assert persistence.document_overviews(chat_id, ALICE)[0]["overview"] == built, "saved for next time"
    assert rag.document_overviews(BOB, chat_id) == []


def add_sections(chat_id, sections, user_id=ALICE):
    """Adds a document whose chunks have headings: [(heading, text), ...], all with the same vector."""
    document_id = uuid4()
    chunks = [{"chunk": text, "page_number": 1, "heading": heading} for heading, text in sections]
    persistence.add_document(
        {
            "id": document_id,
            "chat_id": chat_id,
            "user_id": user_id,
            "filename": "plan.pdf",
            "source_type": "file",
            "storage_path": f"{user_id}/{chat_id}/{document_id}.pdf",
        },
        chunks,
        [vector(1)] * len(chunks),
        5,
    )


def test_the_section_named_by_an_id_is_found_even_when_mentions_outrank_it():
    chat_id = new_chat()
    add_sections(chat_id, [
        ("Plan > Questions", "Q6: Is ADR-003 current? ADR-003 ADR-003 appears in many questions."),
        ("Plan > Records > ADR-003: Use a Postgres job queue", "Status: Accepted. Context: small team."),
        ("Plan > Records > ADR-003: Use a Postgres job queue", "Decision: a jobs table claimed with SKIP LOCKED."),
        ("Plan > Records > ADR-0031: Something else", "Not the record asked about."),
        ("Plan > ADR-003 history > Notes", "Only a parent heading names it."),
    ])

    results = persistence.search_candidates(
        chat_id, ALICE, vector(0, 1), "What does ADR-003 decide?", limit=10, identifiers=["ADR-003"]
    )

    sections = sorted((r for r in results if r["section_rank"]), key=lambda r: r["section_rank"])
    assert [r["text_chunk"][:9] for r in sections] == ["Status: A", "Decision:"], "its own heading, in order"


def test_no_identifiers_means_no_section_matches():
    chat_id = new_chat()
    add_sections(chat_id, [("Plan > ADR-003: Queue", "Text about the queue.")])
    results = persistence.search_candidates(chat_id, ALICE, vector(1), "the queue", limit=10)
    assert all(result["section_rank"] is None for result in results)


def test_section_matches_respect_ownership():
    chat_id = new_chat()
    add_sections(chat_id, [("Plan > ADR-003: Queue", "Text about the queue.")])
    results = persistence.search_candidates(chat_id, BOB, vector(1), "ADR-003", limit=10, identifiers=["ADR-003"])
    assert results == []
