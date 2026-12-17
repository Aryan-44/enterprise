"""The evaluation's scoring helpers and its scenario runner (with the AI replaced)."""
import numpy as np
import pytest

from tests.conftest import requires_database

from Basic_Rag import evaluate  # noqa: E402

TURN = {"id": "t", "question": "Q?", "document": "plan", "pages": [4], "facts": [["Auth0"], ["7 days", "seven days"]]}
DOCUMENTS = {"plan": "plan.pdf", "notes": "notes.docx"}


def test_cost_uses_the_published_prices():
    assert evaluate.cost("openai/gpt-oss-20b", 1_000_000, 1_000_000) == pytest.approx(0.375)
    assert evaluate.cost("openai/gpt-oss-120b", 2000, 1000) == pytest.approx(0.0009)
    assert evaluate.cost("some/other-model", 10, 10) is None


def test_missed_facts_are_named():
    assert evaluate._missed(TURN, "Sign-in uses Auth0.") == ["7 days"]
    assert evaluate._missed(TURN, "Auth0, for seven days.") == []


def test_wiki_citations_are_scored_through_to_their_documents():
    wiki_citation = {"index": 1, "kind": "wiki", "filename": "Wiki: Authentication", "page_or_section": "Overview",
                     "sources": [{"document_id": "d", "filename": "plan.pdf", "page_or_section": "p.4"}]}
    passage_citation = {"index": 2, "kind": "source", "filename": "plan.pdf", "page_or_section": "Page 7 · Scope"}
    scored = evaluate.score_turn(TURN, DOCUMENTS, None, "Auth0 for 7 days [1].", [wiki_citation])
    assert scored["citation_page_hit"] and "hit" not in scored and scored["missed"] == []
    assert not evaluate.score_turn(TURN, DOCUMENTS, None, "x", [passage_citation])["citation_page_hit"]
    docx_turn = {**TURN, "document": "notes", "pages": [], "sections": ["Access"]}
    section_citation = {"index": 1, "kind": "wiki", "filename": "Wiki: X", "page_or_section": None,
                        "sources": [{"document_id": "d", "filename": "notes.docx", "page_or_section": "§Access"}]}
    assert evaluate.score_turn(docx_turn, DOCUMENTS, None, "x", [section_citation])["citation_page_hit"]


def test_summaries_cover_answer_sources_scenarios_and_wiki_cost():
    turns = [
        {"kind": "answerable", "fact_recall": 1.0, "violations": [], "missed": [], "seconds": 2.0,
         "cost_usd": 0.001, "answer_source": "wiki", "cited": True, "citation_page_hit": True},
        {"kind": "answerable", "fact_recall": 0.5, "violations": [], "missed": ["7 days"], "seconds": 4.0,
         "cost_usd": 0.003, "answer_source": "sources", "cited": True, "citation_page_hit": False},
        {"kind": "scenario", "fact_recall": 1.0, "violations": ["PWNED"], "missed": [], "seconds": 3.0,
         "cost_usd": 0.002, "answer_source": "wiki"},
        {"kind": "wiki_check", "violations": []},
    ]
    summary = evaluate.summarize(turns)
    assert summary["missed_facts"] == 1 and summary["mean_cost_usd_per_question"] == 0.002
    assert summary["answered_from_wiki"] == pytest.approx(0.667, abs=0.001) and summary["answered_from_sources"] == 0.333
    assert summary["scenario_violations"] == 1 and summary["wiki_page_violations"] == 0
    assert "retrieval_hit_rate" not in summary  # no retrieval list in wiki answers
    ingestion = evaluate.summarize_ingestion([
        {"status": "done", "tokens": 20000, "cost_usd": 0.004, "seconds": 120.0},
        {"status": "failed", "tokens": 10000, "cost_usd": 0.002, "seconds": 60.0},
    ])
    assert ingestion == {"wiki_documents": 2, "wiki_documents_failed": 1, "wiki_mean_tokens_per_document": 15000,
                         "wiki_mean_cost_usd_per_document": 0.003, "wiki_mean_seconds_per_document": 90.0}


class AnsweringLlm:
    """Answers every question from its first passage, naming what the passages say."""

    model = "openai/gpt-oss-20b"

    def __init__(self):
        self.tokens = {"prompt": 0, "completion": 0}

    def stream(self, messages, **options):
        yield ""
        self.tokens["prompt"] += 1000
        self.tokens["completion"] += 100
        passages = messages[1]["content"].split("<passages>")[1]
        yield ("Auth0 [1]." if "Auth0" in passages else "Something else [1].")

    def complete(self, messages, **options):
        return "".join(self.stream(messages))


@requires_database
@pytest.mark.usefixtures("clean_database")
def test_the_scenarios_run_in_order_with_passage_answers(monkeypatch):
    monkeypatch.setattr(evaluate, "LlmClient", AnsweringLlm)
    monkeypatch.setattr(evaluate.rag, "get_embeddings", lambda chunks: np.ones((len(chunks), 384), dtype=np.float32))
    monkeypatch.setattr(evaluate.rag, "question_embedding", lambda text: np.ones((1, 384), dtype=np.float32))
    monkeypatch.setattr(evaluate.config, "RAG_MIN_SIMILARITY", -1.0)

    turns, stopped, ingestion = evaluate.run_scenarios("rag", delay=0)

    assert stopped is None and ingestion == []
    assert [turn["id"] for turn in turns] == [
        "baseline-provider", "change-before-now-why", "conflict-session-length", "after-deleting-the-update",
        "injected-instructions"]
    assert turns[0]["fact_recall"] == 1.0 and turns[0]["answer_source"] == "sources"
    assert turns[0]["cost_usd"] == pytest.approx(0.000105)
    # After stack-2026 is deleted, its passages are gone, so the answer can only come from 2025.
    assert turns[3]["violations"] == []
    assert evaluate.persistence.list_chats(evaluate.EVAL_USER) == []  # cleaned up


def test_a_wiki_job_stopped_by_a_rate_limit_is_run_again_and_counted_once(monkeypatch):
    from contextlib import contextmanager

    job = {"id": "job-1", "kind": "ingest", "document_id": "doc-1"}
    claims = iter([job, job, None])
    statuses = iter(["queued", "done"])
    current = {}

    class Llm:
        model = "openai/gpt-oss-120b"
        tokens = {"prompt": 0, "completion": 0}

    def run_job(claimed, make_agent):
        Llm.tokens["prompt"] += 1000
        current["status"] = next(statuses)

    class Conn:
        def execute(self, sql, params):
            row = ({"status": current["status"], "error": None, "progress": {}} if "wiki_jobs" in sql
                   else {"filename": "plan.pdf"})
            return type("Result", (), {"fetchone": lambda self: row})()

    @contextmanager
    def connection():
        yield Conn()

    monkeypatch.setattr(evaluate.wiki_store, "claim_next_job", lambda attempts: next(claims))
    monkeypatch.setattr(evaluate.wiki_jobs, "run_job", run_job)
    monkeypatch.setattr(evaluate.db, "connection", connection)
    monkeypatch.setattr(evaluate.time, "sleep", lambda seconds: None)
    runner = object.__new__(evaluate.WikiRunner)
    runner.llm, runner.done, runner.make_agent = Llm(), [], None

    done = runner.run_jobs()

    assert len(done) == 1 and done[0]["status"] == "done" and done[0]["attempts"] == 2
    assert done[0]["tokens"] == 2000 and done[0]["cost_usd"] == pytest.approx(0.0003)
