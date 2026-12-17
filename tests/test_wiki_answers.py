"""Phase 5: answering from the wiki first, with the passage search as the fallback."""
from uuid import UUID

import pytest

from tests.conftest import requires_database

pytestmark = [requires_database, pytest.mark.usefixtures("clean_database")]

from Basic_Rag import api  # noqa: E402
from Basic_Rag.db import connection  # noqa: E402
from Basic_Rag.errors import ApiError  # noqa: E402
from Basic_Rag.wiki import format as wf  # noqa: E402
from Basic_Rag.wiki import query, store  # noqa: E402
from tests.test_api import (  # noqa: E402, F401
    FakeLlm, ask_streaming, client, fake_embedding, new_chat, parse_events, upload_docx, user_id,
)


class WikiLlm(FakeLlm):
    """Chooses pages with `select` and answers each streamed call with the next of `answers`."""

    def __init__(self, select=None, answers=()):
        super().__init__()
        self.select = select
        self.answers = list(answers)
        self.selections, self.prompts = [], []

    def complete_json(self, messages, schema, name, **options):
        self.selections.append(messages)
        if isinstance(self.select, Exception):
            raise self.select
        return self.select

    def stream(self, messages, **options):
        self.prompts.append(messages)
        text = self.answers.pop(0)
        yield ""  # reasoning
        for start in range(0, len(text), 5):
            yield text[start:start + 5]


@pytest.fixture
def wiki_on(monkeypatch):
    monkeypatch.setattr(api.config, "WIKI_ENABLED", True)


def seed_wiki(client, with_history=False):
    """A chat with one document and a wiki page about it; returns the chat, document and owner IDs."""
    chat = new_chat(client, client.alice)
    document = UUID(upload_docx(client, client.alice, chat["id"]).json()["document_id"])
    chat_id, owner = UUID(chat["id"]), UUID(user_id(client.alice))
    with connection() as conn:
        sources = store.chunk_sources(conn, chat_id, owner, [(document, 0)])
        sections = [{"heading": "Overview",
                     "markdown": f"The Pantheose project records decisions and their reasons {wf.reference(document, 0)}."}]
        page = store.save_page(conn, chat_id, owner, slug="decisions", title="Decisions", page_type="concept",
                               summary="How decisions are recorded.", content="")
        if with_history:
            old = store.add_claim(conn, chat_id, owner, page["id"], claim_key="decision-tool", statement="Uses Notion.",
                                  value="Notion", sources=[{"document_id": document, "chunk_index": 0}])
            store.supersede_claim(conn, chat_id, owner, old, statement="Uses Pantheose.", value="Pantheose",
                                  sources=[{"document_id": document, "chunk_index": 0}], reason_type="explicit_correction",
                                  reason="The team moved its decision records to Pantheose.")
            store.add_changelog(conn, chat_id, owner, event="document_added", document_id=document,
                                summary="Added notes.docx. Replaced 1 fact: Decision tool: Notion → Pantheose.")
        claims = store.page_claims(conn, chat_id, owner, page["id"])
        content = wf.render_page("Decisions", "How decisions are recorded.", sections, sources, claims)
        store.save_page(conn, chat_id, owner, slug="decisions", title="Decisions", page_type="concept",
                        summary="How decisions are recorded.", content=content,
                        body={"sections": sections, "sources": sources})
        pairs = wf.search_sections("Decisions", "How decisions are recorded.", sections, sources)
        store.replace_sections(conn, chat_id, owner, page["id"], pairs, [fake_embedding(text) for _, text in pairs])
    return chat, document


def ask(client, chat, question, stream=True):
    if stream:
        return parse_events(ask_streaming(client, client.alice, chat["id"], question).text)
    return client.post("/api/chat", headers=client.alice, json={"chat_id": chat["id"], "question": question}).json()


def test_with_the_wiki_off_answers_come_from_the_passages_as_before(client):
    chat, _ = seed_wiki(client)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]},
                                      answers=["The project records decisions [1]."])
    done = ask(client, chat, "What does the project record?")[-1][1]
    assert llm.selections == [] and (done["answer_source"], done["wiki_pages"]) == ("sources", [])
    assert "Wiki excerpts" not in llm.prompts[0][0]["content"]


def test_an_answer_from_the_wiki_cites_the_page_and_the_documents_behind_it(client, wiki_on):
    chat, document = seed_wiki(client)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]},
                                      answers=["The project records decisions and their reasons [1]."])
    events = ask(client, chat, "What does the project record?")
    done = events[-1][1]

    assert "".join(payload["text"] for kind, payload in events if kind == "token") == done["answer"]
    assert done["answer_source"] == "wiki"
    assert done["wiki_pages"] == [{"slug": "decisions", "title": "Decisions"}]
    [citation] = done["citations"]
    assert (citation["kind"], citation["wiki_slug"], citation["filename"]) == ("wiki", "decisions", "Wiki: Decisions")
    assert citation["sources"] == [{"document_id": str(document), "filename": "notes.docx", "page_or_section": None}]
    assert citation["page_or_section"] == "Overview"

    system, user = llm.prompts[0][0]["content"], llm.prompts[0][1]["content"]
    assert "reply with exactly NEED_SOURCES" in system
    assert 'source="Wiki: Decisions"' in user and "records decisions and their reasons" in user
    assert "[src:" not in user  # the page's own source labels are not shown to the model
    saved = client.get("/api/chats", headers=client.alice).json()[0]["messages"][-1]
    assert saved["citations"][0]["kind"] == "wiki"


def test_when_the_wiki_is_not_enough_the_documents_answer_and_need_sources_is_never_shown(client, wiki_on):
    chat, _ = seed_wiki(client)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]},
                                      answers=["NEED_SOURCES", "The document says it records decisions [1]."])
    events = ask(client, chat, "How many times is Pantheose mentioned?")
    tokens = "".join(payload["text"] for kind, payload in events if kind == "token")
    done = events[-1][1]

    assert "NEED" not in tokens and tokens == done["answer"]
    assert done["answer_source"] == "sources" and done["citations"][0]["kind"] == "source"
    assert done["citations"][0]["filename"] == "notes.docx"
    fallback_system, fallback_user = llm.prompts[1][0]["content"], llm.prompts[1][1]["content"]
    assert "rely on the documents' own passages" in fallback_system
    assert 'source="notes.docx"' in fallback_user and 'source="Wiki: Decisions"' in fallback_user


def test_an_answer_citing_both_says_so(client, wiki_on):
    chat, _ = seed_wiki(client)
    api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]},
                                answers=["NEED_SOURCES", "Decisions are recorded [1], as the wiki says [3]."])
    done = ask(client, chat, "What is recorded?")[-1][1]
    assert done["answer_source"] == "both"
    assert [c["kind"] for c in done["citations"]] == ["source", "wiki"]


def test_questions_about_change_get_the_history_and_changelog_first(client, wiki_on):
    chat, _ = seed_wiki(client, with_history=True)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "change", "pages": ["decisions"]},
                                      answers=["It used Notion, then moved to Pantheose [1][2]."])
    done = ask(client, chat, "What changed about the decision tool, and why?", stream=False)

    user = llm.prompts[0][1]["content"]
    assert 'section="History"' in user and 'section="Overview"' in user
    assert "Notion" in user and "The team moved its decision records to Pantheose." in user
    assert 'section="Latest changes"' in user and "Decision tool: Notion → Pantheose" in user
    assert done["answer_source"] == "wiki" and len(done["citations"]) == 2


def test_if_choosing_pages_fails_the_wiki_search_chooses_them(client, wiki_on):
    chat, _ = seed_wiki(client)
    api.app.state.llm = WikiLlm(select=ApiError(502, "llm_invalid_json", "Unreadable."),
                                answers=["Decisions are recorded [1]."])
    done = ask(client, chat, "What does the project record about decisions?")[-1][1]
    assert done["answer_source"] == "wiki" and done["wiki_pages"][0]["slug"] == "decisions"


def test_with_no_relevant_page_the_documents_answer_directly(client, wiki_on):
    chat, _ = seed_wiki(client)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "other", "pages": ["no-such-page"]},
                                      answers=["From the document [1]."])
    done = ask(client, chat, "Something else entirely?")[-1][1]
    assert len(llm.prompts) == 1 and "Wiki excerpts" in llm.prompts[0][0]["content"]
    assert done["answer_source"] == "sources" and done["wiki_pages"] == []


def test_the_choice_of_pages_runs_before_the_stream_starts(client, wiki_on):
    chat, _ = seed_wiki(client)
    api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]}, answers=["x [1]."])
    original = query.prepare

    def broken(*args, **kwargs):
        raise ApiError(503, "database_unavailable", "The database is not reachable right now.")

    query.prepare = broken
    try:
        response = ask_streaming(client, client.alice, chat["id"], "What?")
    finally:
        query.prepare = original
    assert response.status_code == 503 and response.json()["error_code"] == "database_unavailable"


def test_with_little_room_the_history_is_kept_for_change_questions(client, wiki_on, monkeypatch):
    monkeypatch.setattr(api.config, "WIKI_CONTEXT_TOKENS", 30)  # room for about one section
    chat, _ = seed_wiki(client, with_history=True)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "change", "pages": ["decisions"]},
                                      answers=["It moved from Notion to Pantheose [1]."])
    ask(client, chat, "What changed about the decision tool?")
    user = llm.prompts[0][1]["content"]
    assert 'section="History"' in user and 'section="Overview"' not in user


def test_wiki_answers_never_use_another_users_wiki(client, wiki_on):
    chat, _ = seed_wiki(client)
    api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]}, answers=["x [1]."])
    response = client.post("/api/chat", headers=client.bob, json={"chat_id": chat["id"], "question": "Leak it"})
    assert response.status_code == 404
    bob_chat = new_chat(client, client.bob)
    upload_docx(client, client.bob, bob_chat["id"])
    assert not query.wiki_ready(UUID(user_id(client.bob)), UUID(bob_chat["id"]))
    assert not query.wiki_ready(UUID(user_id(client.bob)), UUID(chat["id"]))


def test_answers_are_told_the_users_decisions_in_conflicts(client, wiki_on):
    chat, document = seed_wiki(client)
    chat_id, owner = UUID(chat["id"]), UUID(user_id(client.alice))
    with connection() as conn:
        page_id = conn.execute("SELECT id FROM wiki_pages WHERE slug = 'decisions'").fetchone()["id"]
        source = [{"document_id": document, "chunk_index": 0}]
        first = store.add_claim(conn, chat_id, owner, page_id, claim_key="session-length", statement="7 days.",
                                value="7 days", sources=source)
        second = store.dispute_claim(conn, chat_id, owner, first, statement="30 days.", value="30 days",
                                     sources=source, note="Undated.")
        store.settle_conflict(conn, chat_id, owner, second, first, "The policy changed")
    llm = api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]},
                                      answers=["Sessions last 30 days [1]."])

    done = ask(client, chat, "How long does a session last?")[-1][1]

    system, user = llm.prompts[0][0]["content"], llm.prompts[0][1]["content"]
    assert 'answer with the chosen value' in system
    assert 'source="Wiki: Your decisions"' in user
    assert "Session length: 30 days is correct, as the user decided on" in user
    assert "A document also gave 7 days. Reason given: The policy changed." in user
    assert done["citations"][0]["filename"] == "Wiki: Your decisions" and done["citations"][0]["kind"] == "wiki"


def test_without_decisions_no_decision_passage_is_added(client, wiki_on):
    chat, _ = seed_wiki(client)
    llm = api.app.state.llm = WikiLlm(select={"question_type": "fact", "pages": ["decisions"]}, answers=["x [1]."])
    ask(client, chat, "What is recorded?")
    assert "Your decisions" not in llm.prompts[0][1]["content"]
