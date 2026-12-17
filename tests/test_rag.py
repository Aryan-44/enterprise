from threading import Lock

import pytest

from Basic_Rag import rag
from Basic_Rag.errors import ApiError

HISTORY = [
    {"role": "user", "content": "What does ADR-003 decide?"},
    {"role": "assistant", "content": "It uses a Postgres job queue [1]."},
]


class ScriptedLlm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, messages, **options):
        self.calls.append((messages, options))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_first_questions_are_searched_as_asked():
    llm = ScriptedLlm()
    assert rag.search_query(llm, "What is ADR-003?", []) == "What is ADR-003?"
    assert llm.calls == []


def test_follow_ups_are_rewritten_with_low_reasoning_effort():
    llm = ScriptedLlm('"Was ADR-003 replaced, and by what?"')
    assert rag.search_query(llm, "Was it replaced?", HISTORY) == "Was ADR-003 replaced, and by what?"
    messages, options = llm.calls[0]
    assert options["reasoning_effort"] == "low"
    assert "What does ADR-003 decide?" in messages[1]["content"]
    assert messages[1]["content"].endswith("Follow-up question: Was it replaced?")


@pytest.mark.parametrize("reply", [ApiError(503, "llm_unavailable", "down"), "   ", "x" * 600])
def test_a_failed_or_unusable_rewrite_falls_back_to_the_question(reply):
    assert rag.search_query(ScriptedLlm(reply), "Was it replaced?", HISTORY) == "Was it replaced?"


def test_nothing_retrieved_means_no_model_call(monkeypatch):
    monkeypatch.setattr(rag, "retrieve", lambda *args: [])
    llm = ScriptedLlm()
    result = rag.answer_question(llm, Lock(), "user", "chat", "Who is the CEO?", [])
    assert result == {
        "answer": rag.NOT_FOUND_ANSWER,
        "citations": [],
        "needs_clarification": True,
        "retrieved": [],
        "search_query": "Who is the CEO?",
    }
    assert llm.calls == []


def test_answers_use_the_rewritten_query_for_search_but_the_original_question_for_the_model(monkeypatch):
    searched = []
    passage = {"source": "plan.pdf", "page_number": 8, "text_chunk": "Moved to SQS.", "document_id": "d"}
    monkeypatch.setattr(rag, "retrieve", lambda lock, user, chat, query: searched.append(query) or [passage])
    monkeypatch.setattr(rag.persistence, "document_overviews", lambda chat, user: [])
    llm = ScriptedLlm("Was ADR-003 replaced?", "Yes, by SQS [1].")

    result = rag.answer_question(llm, Lock(), "user", "chat", "Was it replaced?", HISTORY)

    assert searched == ["Was ADR-003 replaced?"]
    assert llm.calls[1][0][1]["content"].endswith("Question: Was it replaced?")
    assert result["citations"][0]["page_or_section"] == "Page 8"


def test_fusion_rewards_agreement_between_vector_and_keyword_search():
    candidates = [
        {"id": "vector only, first", "vector_rank": 1, "keyword_rank": None},
        {"id": "both, second", "vector_rank": 2, "keyword_rank": 2},
        {"id": "keyword only, first", "vector_rank": None, "keyword_rank": 1},
    ]
    assert [c["id"] for c in rag.fuse(candidates)] == ["both, second", "vector only, first", "keyword only, first"]



class StreamingLlm:
    def stream(self, messages, **options):
        yield ""
        yield "Moved to "
        yield "SQS 【1】."


def test_stream_answer_yields_tokens_then_the_cited_answer():
    passage = {"source": "plan.pdf", "page_number": 8, "text_chunk": "Moved to SQS.", "document_id": "d"}
    events = list(rag.stream_answer(StreamingLlm(), [passage], "What replaced it?", []))
    assert events[:3] == [("heartbeat", None), ("token", "Moved to "), ("token", "SQS 【1】.")]
    kind, done = events[-1]
    assert kind == "done"
    assert done["answer"] == "Moved to SQS [1]."
    assert done["citations"][0]["page_or_section"] == "Page 8"


def test_stream_answer_without_passages_does_not_call_the_model():
    assert list(rag.stream_answer(None, [], "Who is the CEO?", [])) == [
        ("token", rag.NOT_FOUND_ANSWER),
        ("done", {"answer": rag.NOT_FOUND_ANSWER, "citations": [], "needs_clarification": True}),
    ]


def ranked_list(*documents):
    """Candidates in rank order, labelled by document: ranked_list("a", "a", "b") -> a1, a2, b1."""
    seen = {}
    items = []
    for document in documents:
        seen[document] = seen.get(document, 0) + 1
        items.append({"document_id": document, "id": f"{document}{seen[document]}"})
    return items


def ids(items):
    return [item["id"] for item in items]


def test_balance_reserves_places_for_every_document_and_keeps_rank_order():
    ranked = ranked_list("big", "big", "big", "big", "big", "big", "small", "small")
    assert ids(rag.balance(ranked, limit=4, per_document=2)) == ["big1", "big2", "small1", "small2"]


def test_balance_fills_remaining_places_by_rank():
    ranked = ranked_list("big", "small", "big", "big", "big", "small", "small")
    assert ids(rag.balance(ranked, limit=5, per_document=2)) == ["big1", "small1", "big2", "big3", "small2"]


def test_balance_shrinks_the_reservation_when_a_chat_has_many_documents():
    ranked = ranked_list("a", "a", "b", "b", "c", "c", "d", "d", "e", "e")
    balanced = rag.balance(ranked, limit=5, per_document=2)
    assert len(balanced) == 5
    assert {item["document_id"] for item in balanced} == {"a", "b", "c", "d", "e"}


def test_balance_leaves_a_single_document_chat_alone():
    ranked = ranked_list(*["only"] * 10)
    assert ids(rag.balance(ranked, limit=8, per_document=2)) == [f"only{i}" for i in range(1, 9)]
    assert rag.balance([], limit=8, per_document=2) == []


def test_answers_that_ask_the_user_are_flagged(monkeypatch):
    passage = {"source": "plan.pdf", "page_number": 1, "text_chunk": "Text.", "document_id": "d"}
    monkeypatch.setattr(rag, "retrieve", lambda *args: [passage])
    monkeypatch.setattr(rag.persistence, "document_overviews", lambda chat, user: [])
    asking = ScriptedLlm("I couldn't find this.\nQuestion for you: Do you mean A or B?")
    plain = ScriptedLlm("A plain answer [1].")

    assert rag.answer_question(asking, Lock(), "user", "chat", "Linked?", [])["needs_clarification"] is True
    assert rag.answer_question(plain, Lock(), "user", "chat", "What?", [])["needs_clarification"] is False


def test_the_not_found_answer_asks_the_user_to_explain():
    from Basic_Rag.citations import clarifying_question

    assert clarifying_question(rag.NOT_FOUND_ANSWER)
    assert rag.NOT_FOUND_ANSWER.startswith("I couldn't find this in the attached documents.")


def candidate(number, document="a", vector_rank=None, keyword_rank=None, similarity=0.9):
    return {
        "id": number,
        "document_id": document,
        "text_chunk": f"Passage {number}.",
        "heading": None,
        "similarity": similarity,
        "vector_rank": vector_rank,
        "keyword_rank": keyword_rank,
    }


@pytest.fixture
def search(monkeypatch):
    """Replaces the database search with a fixed candidate list; returns a setter."""
    found = []
    monkeypatch.setattr(rag, "question_embedding", lambda query: [0.0])
    monkeypatch.setattr(rag.persistence, "search_candidates", lambda *args, **kwargs: list(found))
    monkeypatch.setattr(rag.config, "RAG_MIN_PER_DOCUMENT", 0)
    return lambda candidates: found.extend(candidates)


def retrieved_ids(query="What is it?"):
    return [passage["id"] for passage in rag.retrieve(Lock(), "user", "chat", query)]


def test_top_k_limits_how_many_passages_reach_the_model(search, monkeypatch):
    search([candidate(n, vector_rank=n) for n in range(1, 13)])
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", False)
    monkeypatch.setattr(rag.config, "RAG_TOP_K", 3)
    assert retrieved_ids() == [1, 2, 3]
    monkeypatch.setattr(rag.config, "RAG_TOP_K", 8)
    assert retrieved_ids() == [1, 2, 3, 4, 5, 6, 7, 8]


def test_hybrid_search_keeps_keyword_matches_the_vectors_score_low(search, monkeypatch):
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", False)
    monkeypatch.setattr(rag.config, "RAG_MIN_SIMILARITY", 0.5)
    search([
        candidate(1, vector_rank=1, similarity=0.6),
        candidate(2, vector_rank=2, similarity=0.1),  # weak and no keyword match: dropped
        candidate(3, vector_rank=3, keyword_rank=1, similarity=0.1),  # weak vector, exact keyword: kept
        candidate(4, keyword_rank=2, similarity=0.05),
    ])
    assert retrieved_ids() == [3, 1, 4]


def test_reranking_is_off_unless_enabled(search, monkeypatch):
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", False)
    monkeypatch.setattr(rag.rerank, "score", lambda *args: pytest.fail("the reranker must not run"))
    search([candidate(n, vector_rank=n) for n in range(1, 4)])
    assert retrieved_ids() == [1, 2, 3]


def test_reranking_reorders_the_fused_candidates_then_keeps_the_top_k(search, monkeypatch):
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", True)
    monkeypatch.setattr(rag.config, "RERANK_CANDIDATES", 6)
    monkeypatch.setattr(rag.config, "RAG_TOP_K", 3)
    scored = []

    def score(query, texts):
        scored.append((query, texts))
        # The reranker prefers the passages fusion ranked lowest.
        return [float(index) for index, _ in enumerate(texts)]

    monkeypatch.setattr(rag.rerank, "score", score)
    search([candidate(n, vector_rank=n) for n in range(1, 11)])

    assert retrieved_ids("Which vendor?") == [6, 5, 4]
    query, texts = scored[0]
    assert query == "Which vendor?"
    assert texts == [f"Passage {n}." for n in range(1, 7)], "only the top RERANK_CANDIDATES are scored"


def test_reranking_still_keeps_every_document(search, monkeypatch):
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", True)
    monkeypatch.setattr(rag.config, "RERANK_CANDIDATES", 6)
    monkeypatch.setattr(rag.config, "RAG_TOP_K", 4)
    monkeypatch.setattr(rag.config, "RAG_MIN_PER_DOCUMENT", 1)
    # The reranker scores every passage of the long document "a" above the small "b".
    monkeypatch.setattr(rag.rerank, "score", lambda query, texts: [10.0 if t != "Passage 9." else 0.0 for t in texts])
    search([candidate(n, "a", vector_rank=n) for n in range(1, 9)] + [candidate(9, "b", vector_rank=9)])
    ids = retrieved_ids()
    assert len(ids) == 4 and 9 in ids



def test_record_ids_are_found_in_questions():
    assert rag.identifiers("What do ADR-003 and inc-212 say, and FP-14?") == ["ADR-003", "INC-212", "FP-14"]
    assert rag.identifiers("What is the Thinker Sandbox?") == []
    assert rag.identifiers("Is it 2025-11-12 or Q4?") == []


def test_look_alike_hyphens_are_searched_as_normal_hyphens(search, monkeypatch):
    seen = []
    monkeypatch.setattr(
        rag.persistence,
        "search_candidates",
        lambda chat, user, vector, text, limit, per_document=0, identifiers=(): seen.append((text, identifiers)) or [],
    )
    rag.retrieve(Lock(), "user", "chat", "Was ADR\u2011003 replaced?")
    assert seen == [("Was ADR-003 replaced?", ["ADR-003"])]


def test_a_section_named_by_the_question_ranks_with_passages_matching_both_searches(search, monkeypatch):
    monkeypatch.setattr(rag.config, "RERANK_ENABLED", False)
    monkeypatch.setattr(rag.config, "RAG_TOP_K", 2)
    search([
        candidate(1, vector_rank=1, keyword_rank=1),
        candidate(2, vector_rank=2, keyword_rank=2),
        {**candidate(3, similarity=0.1), "section_rank": 1},
    ])
    assert retrieved_ids("What does ADR-003 decide?") == [1, 3]
