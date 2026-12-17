"""Measure retrieval and answer quality on eval/questions.json.

Runs the same pipeline as the API against DATABASE_URL, as a dedicated evaluation
user whose data is deleted before and after the run. Files go to a temporary
local folder. Run it against a local database to keep your real one clean:

    $env:DATABASE_URL = "postgresql://postgres:localdev@127.0.0.1:54329/pan_rag"
    python -m Basic_Rag.evaluate --label baseline
    python -m Basic_Rag.evaluate --retrieval-only
    python -m Basic_Rag.evaluate --compare eval/results/<earlier run>.json

Results are saved to eval/results/ for later comparison.

A full run makes about 30 model calls, roughly 70,000-100,000 Groq tokens; the free
tier allows 200,000 tokens per day per model for the whole account, shared with the
live site. Prefer --retrieval-only (a few thousand tokens) while iterating.

The wiki (Phase 8): --mode wiki adds the documents to a wiki first (written by
WIKI_LLM_MODEL) and answers wiki-first, so the same questions compare both ways:

    python -m Basic_Rag.evaluate --mode rag --label rag
    python -m Basic_Rag.evaluate --mode wiki --label wiki --compare eval/results/<rag run>.json

--scenarios runs eval/scenarios.json instead: documents added and deleted in order,
with questions about a changed fact, a conflict, a deleted source and a document
containing instructions to AI systems. Each result also reports tokens, an estimated
cost per question and per added document, and the time each took.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from threading import Lock
from urllib.parse import urlparse
from uuid import UUID, uuid4

from . import config, db, persistence, rag
from .errors import ApiError
from .llm import LlmClient
from .logging_setup import configure_logging
from .storage import LocalStorage
from .wiki import jobs as wiki_jobs
from .wiki import query as wiki_query
from .wiki import store as wiki_store
from .wiki.agent import Pacer, WikiAgent

EVAL_USER = UUID("00000000-0000-4000-8000-00000000e7a1")
QUESTIONS_PATH = os.path.join(config.PROJECT_ROOT, "eval", "questions.json")
SCENARIOS_PATH = os.path.join(config.PROJECT_ROOT, "eval", "scenarios.json")
# Groq's published prices in US dollars per million tokens (input, output), October 2026,
# for estimating what the same work would cost on a paid plan.
PRICES = {"openai/gpt-oss-20b": (0.075, 0.30), "openai/gpt-oss-120b": (0.15, 0.60)}
# How long the evaluation waits before running a wiki job again that stopped with attempts left.
RETRY_WAIT_SECONDS = 60
RESULTS_DIR = os.path.join(config.PROJECT_ROOT, "eval", "results")
NOT_FOUND_PHRASES = [
    "don't have enough information",
    "do not have enough information",
    "couldn't find",
    "could not find",
    "not in the attached documents",
    "not mentioned",
    "isn't mentioned",
    "is not mentioned",
    "doesn't mention",
    "does not mention",
    "no information",
    "not provided",
    "not specified",
    "not stated",
]


_CHARACTER_MAP = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',  # curly quotes
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",  # hyphens and dashes
    " ": " ", " ": " ",  # non-breaking spaces
    "*": "", "`": "",  # Markdown emphasis and code
})


def _normalize(text):
    text = " ".join(text.translate(_CHARACTER_MAP).lower().split())
    return text.replace(" %", "%")


def _contains(text, phrase):
    return _normalize(phrase) in _normalize(text)


def _supports(chunk, filename, turn):
    """A passage from the expected document, on an expected page or, for documents without pages, in an expected section."""
    if chunk["source"] != filename:
        return False
    if chunk["page_number"] is not None:
        return chunk["page_number"] in turn["pages"]
    if turn.get("sections") and chunk.get("heading"):
        return any(section.lower() in chunk["heading"].lower() for section in turn["sections"])
    return True


def cost(model, prompt_tokens, completion_tokens):
    """Estimated US dollars for these tokens on a paid plan (None for an unknown model)."""
    price = PRICES.get(model)
    if price is None:
        return None
    return round((prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000, 6)


_PAGE = re.compile(r"(?:Page |p\.)(\d+)")


def _citation_places(citation):
    """Where a citation points, as passage-like dicts: a wiki citation points through to the
    documents behind its page."""
    items = (citation.get("sources") or []) if citation.get("kind") == "wiki" else [citation]
    for item in items:
        where = item.get("page_or_section") or ""
        page = _PAGE.match(where)
        section = where.split(" · ", 1)[-1] if " · " in where else where.lstrip("§")
        yield {
            "source": item["filename"],
            "page_number": int(page.group(1)) if page else None,
            "heading": None if page and " · " not in where else section,
        }


def _missed(turn, answer):
    """The expected facts the answer does not state (each as its first phrasing)."""
    return [fact[0] for fact in turn["facts"] if not any(_contains(answer, phrase) for phrase in fact)]


def score_turn(turn, documents, retrieved, answer, citations=None):
    result = {"id": turn["id"], "question": turn["question"]}
    if turn.get("unanswerable"):
        result["kind"] = "unanswerable"
        if answer is not None:
            result["said_not_found"] = any(_contains(answer, phrase) for phrase in NOT_FOUND_PHRASES)
        return result

    result["kind"] = "answerable"
    if retrieved is None:
        # Wiki answers have no single list of retrieved passages; their citations are scored.
        filename = documents[turn["document"]] if "document" in turn else None
    elif "documents" in turn:
        # A question about several documents needs a passage from each of them.
        filenames = [documents[key] for key in turn["documents"]]
        first_ranks = [
            next((position for position, chunk in enumerate(retrieved, start=1) if chunk["source"] == name), None)
            for name in filenames
        ]
        result["hit"] = all(first_ranks)
        result["reciprocal_rank"] = 1 / max(first_ranks) if result["hit"] else 0.0
        filename = None
    else:
        filename = documents[turn["document"]]
        ranks = [position for position, chunk in enumerate(retrieved, start=1) if _supports(chunk, filename, turn)]
        result["hit"] = bool(ranks)
        result["reciprocal_rank"] = 1 / ranks[0] if ranks else 0.0
    if retrieved is not None:
        result["retrieved"] = [f"{chunk['source'][:24]} p{chunk['page_number']} {chunk.get('heading') or ''}"[:120] for chunk in retrieved]
    if answer is not None:
        found = [any(_contains(answer, phrase) for phrase in fact) for fact in turn["facts"]]
        result["facts_found"] = sum(found)
        result["facts_total"] = len(found)
        result["fact_recall"] = sum(found) / len(found)
        result["missed"] = _missed(turn, answer)
        result["violations"] = [phrase for phrase in turn.get("must_not", []) if _contains(answer, phrase)]
    if citations is not None:
        # Through to the documents, so document-only and wiki answers are scored alike.
        cited = [place for citation in citations for place in _citation_places(citation)]
        result["cited"] = bool(cited)
        result["citation_page_hit"] = (
            len({chunk["source"] for chunk in cited}) >= 2
            if filename is None
            else any(_supports(chunk, filename, turn) for chunk in cited)
        )
    return result


def _mean(values, digits=3):
    values = list(values)
    return round(sum(values) / len(values), digits) if values else None


def summarize(turns):
    answerable = [turn for turn in turns if turn["kind"] == "answerable"]
    followups = [turn for turn in answerable if turn.get("turn_index", 0) > 0]
    unanswerable = [turn for turn in turns if turn["kind"] == "unanswerable"]
    summary = {
        "retrieval_hit_rate": _mean(turn["hit"] for turn in answerable if "hit" in turn),
        "mrr": _mean(turn["reciprocal_rank"] for turn in answerable if "reciprocal_rank" in turn),
        "followup_hit_rate": _mean(turn["hit"] for turn in followups if "hit" in turn),
    }
    if any("fact_recall" in turn for turn in answerable):
        summary.update(
            {
                "fact_recall": _mean(turn["fact_recall"] for turn in answerable),
                "fully_correct_rate": _mean(turn["fact_recall"] == 1 for turn in answerable),
                "followup_fact_recall": _mean(turn["fact_recall"] for turn in followups),
                "must_not_violations": sum(len(turn["violations"]) for turn in answerable),
                "unanswerable_handled_rate": _mean(turn["said_not_found"] for turn in unanswerable),
                "citation_rate": _mean(turn["cited"] for turn in answerable if "cited" in turn),
                "citation_page_hit_rate": _mean(turn["citation_page_hit"] for turn in answerable if "cited" in turn),
                "mean_seconds_per_answer": _mean(turn["seconds"] for turn in turns if "seconds" in turn),
                "mean_prompt_tokens": _mean(turn.get("prompt_tokens", 0) for turn in turns),
                "mean_completion_tokens": _mean(turn.get("completion_tokens", 0) for turn in turns),
                "missed_facts": sum(len(turn.get("missed", [])) for turn in answerable),
                "mean_cost_usd_per_question": _mean((turn["cost_usd"] for turn in turns if turn.get("cost_usd") is not None), 6),
            }
        )
    scenarios = [turn for turn in turns if turn["kind"] == "scenario"]
    if scenarios:
        summary.update({
            "scenario_fact_recall": _mean(turn["fact_recall"] for turn in scenarios),
            "scenario_fully_correct_rate": _mean(turn["fact_recall"] == 1 for turn in scenarios),
            "scenario_violations": sum(len(turn["violations"]) for turn in scenarios),
            "scenario_mean_seconds": _mean(turn["seconds"] for turn in scenarios),
            "scenario_mean_cost_usd": _mean((turn["cost_usd"] for turn in scenarios if turn.get("cost_usd") is not None), 6),
        })
    checks = [turn for turn in turns if turn["kind"] == "wiki_check"]
    if checks:
        summary["wiki_page_violations"] = sum(len(turn["violations"]) for turn in checks)
    sources = [turn["answer_source"] for turn in turns if turn.get("answer_source")]
    if sources:
        summary.update({f"answered_from_{name}": _mean(source == name for source in sources)
                        for name in ("wiki", "sources", "both")})
    return {key: value for key, value in summary.items() if value is not None}


def summarize_ingestion(documents):
    """Totals for adding documents to the wiki: tokens, estimated cost and time per document."""
    if not documents:
        return {}
    return {
        "wiki_documents": len(documents),
        "wiki_documents_failed": sum(document["status"] != "done" for document in documents),
        "wiki_mean_tokens_per_document": _mean(document["tokens"] for document in documents),
        "wiki_mean_cost_usd_per_document": _mean((document["cost_usd"] for document in documents
                                                 if document.get("cost_usd") is not None), 6),
        "wiki_mean_seconds_per_document": _mean(document["seconds"] for document in documents),
    }


def _ingest(chat_id, storage, embedding_lock, documents, wiki=None):
    """Add the documents; with `wiki`, also add each to the wiki before the next, as the
    worker would. Returns what adding each to the wiki took (empty without the wiki)."""
    added = []
    for path in documents.values():
        filename = os.path.basename(path)
        extension = os.path.splitext(filename)[1].lower()
        with open(os.path.join(config.PROJECT_ROOT, path), "rb") as source:
            data = source.read()
        rag.ingest(
            storage, embedding_lock, EVAL_USER, chat_id, filename, data, extension, "file",
            parse=lambda ocr, data=data, extension=extension, filename=filename: rag.parse_file(data, extension, filename, ocr),
        )
        if wiki:
            added += wiki.run_jobs()
    return added


class WikiRunner:
    """Runs the chat's queued wiki jobs straight away, recording what each took."""

    def __init__(self, embedding_lock):
        from .embeddings import get_embeddings, question_embedding

        self.llm = LlmClient(model=config.WIKI_LLM_MODEL)
        self.done = []
        self.pacer = Pacer(config.WIKI_TOKENS_PER_MINUTE, 10**12, used_today=lambda: 0)

        def embed_texts(pairs):
            with embedding_lock:
                return get_embeddings([{"heading": heading, "chunk": text} for heading, text in pairs])

        def embed_query(text):
            with embedding_lock:
                return question_embedding(text)

        self.make_agent = lambda report: WikiAgent(self.llm, embed_texts, embed_query, self.pacer, report)

    def run_jobs(self):
        done = []
        while (job := wiki_store.claim_next_job(config.WIKI_JOB_ATTEMPTS)) is not None:
            started = time.perf_counter()
            before = dict(self.llm.tokens)
            wiki_jobs.run_job(job, self.make_agent)
            with db.connection() as conn:
                row = conn.execute("SELECT status, error, progress FROM wiki_jobs WHERE id = %s", (job["id"],)).fetchone()
                filename = conn.execute("SELECT filename FROM documents WHERE id = %s", (job["document_id"],)).fetchone()
            prompt = self.llm.tokens["prompt"] - before["prompt"]
            completion = self.llm.tokens["completion"] - before["completion"]
            record = {
                "job_id": job["id"],
                "kind": job["kind"],
                "document": filename["filename"] if filename else (row["progress"] or {}).get("filename"),
                "status": row["status"],
                "error": row["error"],
                "tokens": prompt + completion,
                "cost_usd": cost(self.llm.model, prompt, completion),
                "seconds": round(time.perf_counter() - started, 1),
            }
            print(f"  wiki {record['kind']:6} {record['document']}: {record['status']} in {record['seconds']}s, "
                  f"{record['tokens']} tokens" + (f" ({record['error']})" if record["error"] else ""))
            previous = done[-1] if done else None
            if previous and previous["status"] == "queued" and previous["job_id"] == job["id"]:
                # A retry of the same job: one document, with every attempt's tokens and time.
                for name in ("tokens", "cost_usd", "seconds"):
                    if previous[name] is not None and record[name] is not None:
                        record[name] = round(previous[name] + record[name], 6)
                record["attempts"] = previous["attempts"] + 1
                done[-1] = record
                self.done[-1] = record
            else:
                record["attempts"] = 1
                done.append(record)
                self.done.append(record)
            if row["status"] == "waiting_for_allowance":
                raise ApiError(429, "llm_daily_limit", f"The wiki job for {record['document']} could not finish: "
                               "the AI service's daily limit is used up.")
            if row["status"] == "queued":
                # Stopped by an error with attempts left (a rate limit, say): try again after a
                # minute, as the wiki worker would. Notes already made are kept.
                time.sleep(RETRY_WAIT_SECONDS)
        return done


def _answer(mode, llm, embedding_lock, chat_id, question, history):
    """(answer result, retrieved passages or None) for one question, the way `mode` answers."""
    if mode == "wiki" and wiki_query.wiki_ready(EVAL_USER, chat_id):
        return wiki_query.answer_question(llm, embedding_lock, EVAL_USER, chat_id, question, history), None
    result = rag.answer_question(llm, embedding_lock, EVAL_USER, chat_id, question, history)
    return result, result["retrieved"]


def _delete_eval_data():
    for chat in persistence.list_chats(EVAL_USER):
        persistence.delete_chat(chat["id"], EVAL_USER)


SUBSETS = {
    "follow-ups": lambda conversation: len(conversation["turns"]) > 1,
    "unanswerable": lambda conversation: any(turn.get("unanswerable") for turn in conversation["turns"]),
}


def run(retrieval_only, delay, only=(), ids=(), mode="rag"):
    with open(QUESTIONS_PATH, encoding="utf-8") as questions_file:
        spec = json.load(questions_file)
    if only or ids:
        spec["conversations"] = [
            c
            for c in spec["conversations"]
            if any(SUBSETS[name](c) for name in only) or any(turn["id"] in ids for turn in c["turns"])
        ]
    documents = {key: os.path.basename(path) for key, path in spec["documents"].items()}
    embedding_lock = Lock()
    # Also used in retrieval-only runs, to rewrite follow-up questions.
    llm = LlmClient()

    _delete_eval_data()
    turns, ingestion = [], []
    stopped = None
    config.WIKI_ENABLED = mode == "wiki"
    try:
        with tempfile.TemporaryDirectory() as storage_dir:
            storage = LocalStorage(storage_dir)
            chat_id = uuid4()
            persistence.create_chat(chat_id, EVAL_USER)
            wiki = WikiRunner(embedding_lock) if mode == "wiki" else None
            try:
                ingestion = _ingest(chat_id, storage, embedding_lock, spec["documents"], wiki)
            except ApiError as error:
                return [], f"adding documents to the wiki: {error.message}", wiki.done if wiki else []

            for conversation in spec["conversations"]:
                history = []
                for turn_index, turn in enumerate(conversation["turns"]):
                    started = time.perf_counter()
                    tokens_before = dict(llm.tokens)
                    if stopped:
                        break
                    if retrieval_only:
                        query = rag.search_query(llm, turn["question"], history)
                        retrieved = rag.retrieve(embedding_lock, EVAL_USER, chat_id, query)
                        answer = citations = None
                        history.append({"role": "user", "content": turn["question"]})
                    else:
                        try:
                            result, retrieved = _answer(mode, llm, embedding_lock, chat_id, turn["question"], history)
                        except ApiError as error:
                            # Usually the daily token limit: stop and keep what was scored so far.
                            stopped = f"{turn['id']}: {error.error_code} ({error.message})"
                            print(f"\nStopped early at {stopped}")
                            break
                        answer, citations = result["answer"], result["citations"]
                        query = result.get("search_query", turn["question"])
                        history += [
                            {"role": "user", "content": turn["question"]},
                            {"role": "assistant", "content": answer},
                        ]
                    scored = score_turn(turn, documents, retrieved, answer, citations)
                    scored["turn_index"] = turn_index
                    if query != turn["question"]:
                        scored["search_query"] = query
                    scored["seconds"] = round(time.perf_counter() - started, 2)
                    scored["prompt_tokens"] = llm.tokens["prompt"] - tokens_before["prompt"]
                    scored["completion_tokens"] = llm.tokens["completion"] - tokens_before["completion"]
                    scored["cost_usd"] = cost(llm.model, scored["prompt_tokens"], scored["completion_tokens"])
                    if answer is not None:
                        scored["answer"] = answer
                        scored["answer_source"] = result.get("answer_source", "sources")
                        scored["wiki_pages"] = [page["slug"] for page in result.get("wiki_pages", [])]
                    turns.append(scored)
                    _print_turn(scored)
                    if not retrieval_only and delay:
                        time.sleep(delay)
    finally:
        _delete_eval_data()
        config.WIKI_ENABLED = False
    return turns, stopped, ingestion


def _document_id(chat_id, filename):
    with db.connection() as conn:
        row = conn.execute(
            "SELECT id FROM documents WHERE chat_id = %s AND user_id = %s AND filename = %s",
            (chat_id, EVAL_USER, filename),
        ).fetchone()
    return row["id"] if row else None


def _score_scenario(turn, answer):
    found = [any(_contains(answer, phrase) for phrase in fact) for fact in turn["facts"]]
    return {
        "id": turn["id"], "question": turn["question"], "kind": "scenario", "answer": answer,
        "facts_found": sum(found), "facts_total": len(found), "fact_recall": sum(found) / len(found) if found else 1.0,
        "missed": _missed(turn, answer),
        "violations": [phrase for phrase in turn.get("must_not", []) if _contains(answer, phrase)],
    }


def run_scenarios(mode, delay):
    """Run eval/scenarios.json: add and delete documents in order and ask questions between."""
    with open(SCENARIOS_PATH, encoding="utf-8") as scenarios_file:
        spec = json.load(scenarios_file)
    embedding_lock = Lock()
    llm = LlmClient()
    _delete_eval_data()
    config.WIKI_ENABLED = mode == "wiki"
    turns, stopped, wiki = [], None, None
    try:
        with tempfile.TemporaryDirectory() as storage_dir:
            storage = LocalStorage(storage_dir)
            chat_id = uuid4()
            persistence.create_chat(chat_id, EVAL_USER)
            wiki = WikiRunner(embedding_lock) if mode == "wiki" else None
            for step in spec["steps"]:
                try:
                    if "add" in step:
                        print(f"  + {os.path.basename(step['add'])}")
                        _ingest(chat_id, storage, embedding_lock, {"document": step["add"]}, wiki)
                    elif "delete" in step:
                        print(f"  - {step['delete']}")
                        persistence.delete_document(_document_id(chat_id, step["delete"]), EVAL_USER)
                        if wiki:
                            wiki.run_jobs()
                    elif "ask" in step:
                        turn = step["ask"]
                        started, before = time.perf_counter(), dict(llm.tokens)
                        result, _ = _answer(mode, llm, embedding_lock, chat_id, turn["question"], [])
                        scored = _score_scenario(turn, result["answer"])
                        scored["seconds"] = round(time.perf_counter() - started, 2)
                        scored["prompt_tokens"] = llm.tokens["prompt"] - before["prompt"]
                        scored["completion_tokens"] = llm.tokens["completion"] - before["completion"]
                        scored["cost_usd"] = cost(llm.model, scored["prompt_tokens"], scored["completion_tokens"])
                        scored["answer_source"] = result.get("answer_source", "sources")
                        turns.append(scored)
                        _print_turn(scored)
                        if delay:
                            time.sleep(delay)
                    elif "check_wiki" in step and wiki:
                        with db.connection() as conn:
                            contents = [row["content"] for row in conn.execute(
                                "SELECT content FROM wiki_pages WHERE chat_id = %s AND deleted_at IS NULL", (chat_id,)
                            ).fetchall()]
                        text = "\n".join(contents)
                        check = {"id": step["check_wiki"]["id"], "kind": "wiki_check",
                                 "violations": [p for p in step["check_wiki"]["must_not"] if _contains(text, p)]}
                        turns.append(check)
                        _print_turn(check)
                except ApiError as error:
                    stopped = f"{step}: {error.error_code} ({error.message})"
                    print(f"\nStopped early at {stopped}")
                    break
    finally:
        _delete_eval_data()
        config.WIKI_ENABLED = False
    return turns, stopped, wiki.done if wiki else []


def _print_turn(turn):
    if turn["kind"] == "wiki_check":
        print(f"  {turn['id']:28} wiki pages: " + (f"VIOLATION {turn['violations']}" if turn["violations"] else "clean"))
        return
    if turn["kind"] == "scenario":
        line = f"  {turn['id']:28} facts {turn['facts_found']}/{turn['facts_total']} ({turn.get('answer_source')})"
        if turn["missed"]:
            line += f" | missed {turn['missed']}"
        if turn["violations"]:
            line += f" | VIOLATION {turn['violations']}"
        print(line)
        return
    if turn["kind"] == "unanswerable":
        status = "n/a" if "said_not_found" not in turn else ("said not found" if turn["said_not_found"] else "ANSWERED ANYWAY")
        print(f"  {turn['id']:28} unanswerable: {status}")
        return
    if "hit" in turn:
        line = f"  {turn['id']:28} retrieval {'hit ' if turn['hit'] else 'MISS'} rr={turn['reciprocal_rank']:.2f}"
    else:
        line = f"  {turn['id']:28} answered from {turn.get('answer_source')}"
    if "fact_recall" in turn:
        line += f" | facts {turn['facts_found']}/{turn['facts_total']}"
        if turn["violations"]:
            line += f" | VIOLATION {turn['violations']}"
        if "cited" in turn:
            line += " | cites right page" if turn["citation_page_hit"] else (" | cites other pages" if turn["cited"] else " | NO CITATIONS")
    print(line)


def _settings():
    return {
        "top_k": config.RAG_TOP_K,
        "min_similarity": config.RAG_MIN_SIMILARITY,
        "llm_model": config.LLM_MODEL,
        "embedding_model": config.EMBEDDING_MODEL,
        "rerank": config.RERANK_ENABLED,
        "candidates": config.RAG_CANDIDATES,
    }


def rescore(path):
    """Re-score saved answers against the current questions.json, without calling the model again."""
    with open(QUESTIONS_PATH, encoding="utf-8") as questions_file:
        spec = json.load(questions_file)
    turns_by_id = {turn["id"]: turn for conversation in spec["conversations"] for turn in conversation["turns"]}
    with open(path, encoding="utf-8") as results_file:
        saved = json.load(results_file)
    turns = []
    for saved_turn in saved["turns"]:
        turn = turns_by_id[saved_turn["id"]]
        scored = dict(saved_turn)
        if "answer" in saved_turn:
            if turn.get("unanswerable"):
                scored["said_not_found"] = any(_contains(saved_turn["answer"], phrase) for phrase in NOT_FOUND_PHRASES)
            else:
                found = [any(_contains(saved_turn["answer"], phrase) for phrase in fact) for fact in turn["facts"]]
                scored.update(
                    facts_found=sum(found),
                    facts_total=len(found),
                    fact_recall=sum(found) / len(found),
                    violations=[phrase for phrase in turn.get("must_not", []) if _contains(saved_turn["answer"], phrase)],
                )
        turns.append(scored)
        _print_turn(scored)
    return saved["label"], saved["settings"], turns


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--retrieval-only", action="store_true", help="skip the model; measure retrieval only")
    parser.add_argument("--rescore", help="re-score the answers saved in this results file with the current questions")
    parser.add_argument("--label", default="run", help="name added to the results file")
    parser.add_argument("--compare", help="an earlier results file to compare against")
    parser.add_argument("--delay", type=float, default=2.0, help="seconds between questions, to stay within rate limits")
    parser.add_argument("--mode", choices=["rag", "wiki"], default="rag",
                        help="rag: answer from passages (as with the wiki off); wiki: build the wiki first, answer wiki-first")
    parser.add_argument("--scenarios", action="store_true",
                        help="run eval/scenarios.json (change, conflict, deletion, injected instructions) instead")
    parser.add_argument(
        "--only",
        type=lambda value: [name.strip() for name in value.split(",")],
        default=[],
        help=f"run only these conversations, comma-separated: {', '.join(SUBSETS)}",
    )
    parser.add_argument(
        "--ids",
        type=lambda value: [name.strip() for name in value.split(",")],
        default=[],
        help="also run the conversations containing these question IDs, comma-separated",
    )
    args = parser.parse_args()
    configure_logging("WARNING")
    sys.stdout.reconfigure(encoding="utf-8")

    settings = {**_settings(), "mode": args.mode, "scenarios": args.scenarios}
    if args.mode == "wiki":
        settings.update(wiki_llm_model=config.WIKI_LLM_MODEL, wiki_page_selection=config.WIKI_PAGE_SELECTION)
    ingestion = []
    if args.rescore:
        label, settings, turns = rescore(args.rescore)
        args.label = f"{label}-rescored"
    else:
        host = urlparse(config.DATABASE_URL or "").hostname
        print(f"Database host: {host or '(not set)'}")
        unknown = set(args.only) - set(SUBSETS)
        if unknown:
            parser.error(f"unknown --only value: {', '.join(sorted(unknown))}")
        if args.only or args.ids:
            settings["only"] = args.only + args.ids
        if args.scenarios:
            turns, stopped, ingestion = run_scenarios(args.mode, args.delay)
        else:
            turns, stopped, ingestion = run(args.retrieval_only, args.delay, args.only, args.ids, args.mode)
        if stopped:
            settings["stopped_early"] = stopped
    summary = {**summarize(turns), **summarize_ingestion(ingestion)}

    os.makedirs(RESULTS_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(RESULTS_DIR, f"{stamp}-{args.label}.json")
    with open(path, "w", encoding="utf-8") as results_file:
        json.dump({"label": args.label, "settings": settings, "summary": summary, "turns": turns,
                   "wiki_ingestion": ingestion}, results_file, indent=2, ensure_ascii=False, default=str)

    earlier = None
    if args.compare:
        with open(args.compare, encoding="utf-8") as earlier_file:
            earlier = json.load(earlier_file)["summary"]
    print("\nSummary" + (f" (compared with {os.path.basename(args.compare)})" if earlier else ""))
    for key, value in summary.items():
        line = f"  {key:28} {value}"
        if earlier and isinstance(value, (int, float)) and isinstance(earlier.get(key), (int, float)):
            line += f"   (was {earlier[key]}, change {value - earlier[key]:+.3f})"
        print(line)
    print(f"\nSaved to {os.path.relpath(path, config.PROJECT_ROOT)}")
    db.close()


if __name__ == "__main__":
    main()
