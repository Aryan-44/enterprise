"""Answering questions from the wiki first (Phase 5).

1. Choose pages: the model reads the wiki index and the sections that best match the
   question (or, with WIKI_PAGE_SELECTION=search, the matching sections alone decide).
2. Gather excerpts: the chosen pages' sections, pages they link to that also match the
   question, and for questions about change the History, Conflicts and changelog.
3. Answer from the excerpts. If they are not enough, the model replies NEED_SOURCES
   (held back from the stream, so the user never sees it) and the existing passage
   search answers instead, with the excerpts alongside.

Every citation says whether it is a wiki excerpt or a document passage, and the answer
says which it came from: "wiki", "sources" or "both".
"""
import logging
import re

from .. import config, rag
from ..citations import clarifying_question, extract_citations
from ..db import connection
from ..errors import ApiError
from ..prompt import build_messages
from . import format as wiki_format
from . import prompts, schemas, store

logger = logging.getLogger(__name__)

NEED_SOURCES = "NEED_SOURCES"
GENERATED = {"index", "changelog"} | wiki_format.SECTION_INDEX_SLUGS
MAX_INDEX_PAGES = 150
SEARCH_HITS = 8
LINKED_PAGES = 2
CHANGELOG_ENTRIES = 5
FALLBACK_WIKI_EXCERPTS = 3
CHARS_PER_TOKEN = 4
_SOURCE_LABEL = re.compile(r"\s*\[src: ([^\]]+)\]")
_CHANGE_WORDS = re.compile(
    r"\b(chang\w*|before|previous\w*|used to|formerly|replac\w*|why .* (now|different)|history|switch\w*|no longer)\b",
    re.IGNORECASE,
)

DECISION_RULE = (
    'The passage "Wiki: Your decisions" lists values the user chose when the documents disagreed. For those '
    "facts, answer with the chosen value. Mention another value only as what a document also said, and do "
    "not call it a disagreement or an open conflict."
)
WIKI_RULES = f"""Wiki excerpts (these rules replace rule 8):
- The passages are excerpts from this chat's wiki, which summarizes the attached documents. Cite them by passage index like any passage.
- If the passages do not fully answer the question, reply with exactly {NEED_SOURCES} and nothing else: the documents themselves will then be searched. Do not give a partial answer in that case.
- For questions about what changed, what something was before, or why it is different now, use the History and Conflicts passages and the changelog: say what it was, what it is now, when and why, citing both. If a Conflict is listed, say that the sources disagree instead of choosing one.
- {DECISION_RULE}"""

FALLBACK_RULES = f"""Wiki excerpts:
- Passages whose source starts with "Wiki:" are excerpts from this chat's wiki; the others are passages of the documents themselves. Use both. When they disagree, rely on the documents' own passages.
- For questions about what changed, what something was before, or why it is different now, use the wiki's History and Conflicts passages: say what it was, what it is now, when and why, citing both.
- {DECISION_RULE}"""


def wiki_ready(user_id, chat_id):
    """True when wiki answers are on and the chat has wiki pages to answer from."""
    if not config.WIKI_ENABLED:
        return False
    with connection() as conn:
        return store.has_topic_pages(conn, chat_id, user_id)


def select_pages(llm, embed_query, user_id, chat_id, query):
    """The question type, the chosen page slugs, and the wiki sections matching the query."""
    with connection() as conn:
        pages = [page for page in store.live_pages(conn, chat_id, user_id) if page["slug"] not in GENERATED]
        hits = store.search_sections(conn, chat_id, user_id, embed_query(query), query, SEARCH_HITS)
    slugs = {page["slug"] for page in pages}
    question_type = "change" if _CHANGE_WORDS.search(query) else "other"
    if config.WIKI_PAGE_SELECTION == "model":
        try:
            reply = llm.complete_json(
                prompts.select_messages(query, pages[:MAX_INDEX_PAGES], hits, config.WIKI_ANSWER_PAGES),
                schemas.SELECT, "wiki_select", reasoning_effort="low", max_completion_tokens=1024,
            )
            chosen = [slug for slug in dict.fromkeys(reply["pages"]) if slug in slugs]
            return reply["question_type"], chosen[:config.WIKI_ANSWER_PAGES], hits
        except ApiError as error:
            # Choosing by search alone still works, just less carefully.
            logger.warning("wiki page selection failed", extra={"error_code": error.error_code})
    chosen = [slug for slug in dict.fromkeys(hit["slug"] for hit in hits) if slug in slugs]
    return question_type, chosen[:config.WIKI_ANSWER_PAGES], hits


def _sections(content):
    """A page's rendered Markdown as (heading, text) pairs, without its title and Sources list."""
    parts = re.split(r"^## (.+)$", content or "", flags=re.MULTILINE)
    pairs = [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]
    return [(heading, text) for heading, text in pairs if heading != "Sources" and text]


def _label_sources(state):
    """Each citation label on a page ("plan.pdf p.4") mapped to the document it points to."""
    labels = {}
    sources = list((state.get("body") or {}).get("sources", {}).values())
    sources += [source for claim in state["claims"] for source in claim["sources"]]
    for source in sources:
        label = wiki_format.source_label(source)
        labels.setdefault(label, {
            "document_id": str(source["document_id"]),
            "filename": source["filename"],
            "page_or_section": label[len(source["filename"]):].strip() or None,
        })
    return labels


def gather_excerpts(user_id, chat_id, chosen, hits, question_type):
    """Wiki excerpts as passages for the answer prompt, and the pages they come from.

    The chosen pages come first; pages they link to are added when one of their
    sections also matched the question. For change questions, History and Conflicts
    come first and the latest changelog entries are added. Everything is trimmed to
    WIKI_CONTEXT_TOKENS, keeping sections that matched the question before the rest.
    """
    hit_slugs = list(dict.fromkeys(hit["slug"] for hit in hits))
    hit_sections = {(hit["slug"], hit["heading"].rsplit(" > ", 1)[-1]) for hit in hits}
    with connection() as conn:
        slugs = list(chosen)
        if config.WIKI_LINK_HOPS > 0 and slugs:
            linked = store.links_from(conn, chat_id, user_id, slugs)
            slugs += [slug for slug in hit_slugs if slug in linked and slug not in slugs][:LINKED_PAGES]
        states = {slug: store.page_state(conn, chat_id, user_id, slug) for slug in slugs}
        entries = store.changelog_entries(conn, chat_id, user_id, CHANGELOG_ENTRIES) if question_type == "change" else []

    candidates = []
    for order, slug in enumerate(slugs):
        state = states.get(slug)
        if not state or state.get("deleted_at"):
            continue
        labels = _label_sources(state)
        for position, (heading, text) in enumerate(_sections(state["content"])):
            generated = heading in ("History", "Conflicts")
            if question_type == "change" and generated:
                rank = 0
            elif (slug, heading) in hit_sections:
                rank = 1
            elif generated:
                rank = 3
            else:
                rank = 2
            sources = [labels[label] for label in dict.fromkeys(_SOURCE_LABEL.findall(text)) if label in labels]
            candidates.append({
                "rank": (rank, order, position), "slug": slug, "title": state["title"], "heading": heading,
                "text": _SOURCE_LABEL.sub("", text).strip(), "sources": sources,
            })
    if entries:
        text = "\n".join(f"- {str(entry['created_at'])[:10]}: {entry['summary']}" for entry in entries)
        candidates.append({"rank": (0, len(slugs), 0), "slug": "changelog", "title": "Changelog",
                           "heading": "Latest changes", "text": text, "sources": []})

    budget = config.WIKI_CONTEXT_TOKENS * CHARS_PER_TOKEN
    chosen_excerpts, used = [], 0
    for candidate in sorted(candidates, key=lambda candidate: candidate["rank"]):
        if chosen_excerpts and used + len(candidate["text"]) > budget:
            continue
        chosen_excerpts.append(candidate)
        used += len(candidate["text"])
    # Back in reading order: page by page, section by section.
    chosen_excerpts.sort(key=lambda candidate: candidate["rank"][1:])
    passages = [
        {
            "kind": "wiki",
            "wiki_slug": excerpt["slug"],
            "wiki_sources": excerpt["sources"],
            "document_id": excerpt["sources"][0]["document_id"] if excerpt["sources"] else None,
            "source": f"Wiki: {excerpt['title']}",
            "page_number": None,
            "heading": excerpt["heading"],
            "text_chunk": excerpt["text"],
        }
        for excerpt in chosen_excerpts
    ]
    pages = [{"slug": slug, "title": states[slug]["title"]} for slug in slugs if states.get(slug)]
    return passages, pages


def label_citations(citations, passages):
    """Add to each citation whether it is a wiki excerpt or a document passage."""
    for citation in citations:
        passage = passages[citation["index"] - 1]
        citation["kind"] = passage.get("kind", "source")
        if citation["kind"] == "wiki":
            citation["wiki_slug"] = passage["wiki_slug"]
            citation["sources"] = passage["wiki_sources"]
    return citations


def answer_source(citations, fell_back):
    kinds = {citation["kind"] for citation in citations}
    if "wiki" in kinds and "source" in kinds:
        return "both"
    if "wiki" in kinds:
        return "wiki"
    if "source" in kinds or fell_back:
        return "sources"
    return "wiki"


def _finish(answer, passages, fell_back, pages):
    answer = answer.replace(NEED_SOURCES, "").strip()
    answer, citations = extract_citations(answer, passages)
    citations = label_citations(citations, passages)
    return {
        "answer": answer,
        "citations": citations,
        "needs_clarification": clarifying_question(answer) is not None,
        "answer_source": answer_source(citations, fell_back),
        "wiki_pages": pages,
    }


def stream_answer(
    llm, embedding_lock, user_id, chat_id, question, query, history, documents, excerpts, pages, decisions=(),
):
    """Answer from the wiki excerpts, falling back to the document passages when needed.

    `decisions` (the user's choices in conflicts) go with the evidence either way. Yields
    ("token", text), ("heartbeat", None) and finally ("done", payload) like
    rag.stream_answer, with answer_source and wiki_pages added to the payload.
    """
    decisions = list(decisions)
    if excerpts:
        excerpts = decisions + excerpts
        held, deciding, parts, need_sources = "", True, [], False
        stream = llm.stream(build_messages(excerpts, question, history, documents, extra_rules=WIKI_RULES))
        for piece in stream:
            if not piece:
                yield "heartbeat", None
                continue
            if deciding:
                # Hold the start back until it is clear whether it is NEED_SOURCES.
                held += piece
                start = held.lstrip()
                if start.startswith(NEED_SOURCES):
                    need_sources = True
                    stream.close()
                    break
                if len(start) < len(NEED_SOURCES) and NEED_SOURCES.startswith(start):
                    continue
                deciding = False
                piece = held
            parts.append(piece)
            yield "token", piece
        if deciding and held.strip() and NEED_SOURCES.startswith(held.strip()):
            need_sources = True  # the reply was cut short inside the word
        elif deciding and not need_sources and held.strip():
            parts.append(held)
            yield "token", held
        if not need_sources:
            logger.info("answered from the wiki", extra={"chat_id": str(chat_id), "excerpts": len(excerpts)})
            yield "done", _finish("".join(parts), excerpts, False, pages)
            return

    retrieved = rag.retrieve(embedding_lock, user_id, chat_id, query)
    wiki_excerpts = [excerpt for excerpt in excerpts if excerpt not in decisions][:FALLBACK_WIKI_EXCERPTS]
    passages = [{**passage, "kind": "source"} for passage in retrieved] + decisions + wiki_excerpts
    logger.info(
        "wiki fallback to document passages",
        extra={"chat_id": str(chat_id), "chunks": len(retrieved), "had_excerpts": bool(excerpts)},
    )
    if not retrieved:
        yield "token", rag.NOT_FOUND_ANSWER
        yield "done", {**_finish(rag.NOT_FOUND_ANSWER, [], True, pages), "needs_clarification": True}
        return
    parts = []
    for piece in llm.stream(build_messages(passages, question, history, documents, extra_rules=FALLBACK_RULES)):
        if piece:
            parts.append(piece)
            yield "token", piece
        else:
            yield "heartbeat", None
    yield "done", _finish("".join(parts), passages, True, pages)


def prepare(llm, embedding_lock, user_id, chat_id, question, history):
    """Everything an answer needs before any of it is written: the search query, the
    chosen pages and their excerpts. Runs before a streamed response starts, so its
    failures are ordinary errors."""
    query = rag.search_query(llm, question, history)

    def embed_query(text):
        with embedding_lock:
            return rag.question_embedding(text)

    question_type, chosen, hits = select_pages(llm, embed_query, user_id, chat_id, query)
    excerpts, pages = gather_excerpts(user_id, chat_id, chosen, hits, question_type) if chosen else ([], [])
    logger.info(
        "wiki pages chosen",
        extra={"chat_id": str(chat_id), "question_type": question_type, "pages": [p["slug"] for p in pages]},
    )
    return {"query": query, "excerpts": excerpts, "pages": pages, "decisions": decision_passages(user_id, chat_id)}


def decision_passages(user_id, chat_id):
    """The user's choices in conflicts as one passage ("Wiki: Your decisions"), or none."""
    with connection() as conn:
        decisions = store.user_decisions(conn, chat_id, user_id)
    if not decisions:
        return []
    lines, sources = [], []
    for decision in decisions:
        label = decision["claim_key"].replace("-", " ").capitalize()
        reason = f" Reason given: {decision['note']}." if decision.get("note") else ""
        lines.append(
            f"- {label}: {decision['value'] or decision['statement']} is correct, as the user decided on "
            f"{str(decision['decided_at'])[:10]}. A document also gave {decision['rejected'] or decision['rejected_statement']}."
            f"{reason}"
        )
        for source in decision["sources"]:
            label_text = wiki_format.source_label(source)
            sources.append({
                "document_id": str(source["document_id"]), "filename": source["filename"],
                "page_or_section": label_text[len(source["filename"]):].strip() or None,
            })
    return [{
        "kind": "wiki",
        "wiki_slug": decisions[0]["slug"],
        "wiki_sources": list({source["document_id"] + str(source["page_or_section"]): source for source in sources}.values()),
        "document_id": sources[0]["document_id"] if sources else None,
        "source": "Wiki: Your decisions",
        "page_number": None,
        "heading": "Decisions",
        "text_chunk": "\n".join(lines),
    }]


def answer_question(llm, embedding_lock, user_id, chat_id, question, history):
    """The whole answer at once (for clients that do not stream)."""
    prepared = prepare(llm, embedding_lock, user_id, chat_id, question, history)
    documents = rag.document_overviews(user_id, chat_id)
    for kind, payload in stream_answer(
        llm, embedding_lock, user_id, chat_id, question, prepared["query"], history, documents,
        prepared["excerpts"], prepared["pages"], prepared["decisions"],
    ):
        if kind == "done":
            return payload
    raise AssertionError("the answer stream ended without a result")
