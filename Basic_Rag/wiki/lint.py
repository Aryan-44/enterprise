"""The wiki's maintenance check (Phase 7): finds problems and suggests fixes, changing nothing.

It uses no AI calls, so it can run whenever the user asks. Each finding names the pages
involved, says what is wrong in plain words, and suggests a fix; open conflicts are the
one kind the user can settle from the Wiki tab.
"""
import difflib
import re

import numpy as np

from ..db import connection
from . import format as wiki_format

GENERATED = {"index", "changelog"} | wiki_format.SECTION_INDEX_SLUGS
TOPIC_TYPES = ("concept", "entity")
# Pages whose summaries are this similar (cosine of their embeddings), or whose titles are
# this similar, are reported as possible duplicates.
DUPLICATE_SIMILARITY = 0.92
DUPLICATE_TITLE_RATIO = 0.88

KIND_ORDER = [
    "unresolved_conflict", "broken_link", "unsupported_fact", "missing_citation",
    "missing_from_index", "orphan_page", "possible_duplicate",
]


def _finding(kind, pages, detail, suggestion):
    return {"kind": kind, "pages": pages, "detail": detail, "suggestion": suggestion}


def _page_ref(page):
    return {"slug": page["slug"], "title": page["title"]}


def _array(vector):
    """A stored vector (pgvector's Vector, or a list) as a numpy array."""
    return np.asarray(vector.to_numpy() if hasattr(vector, "to_numpy") else vector, dtype=np.float32)


def _normalized_title(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def check(chat_id, user_id):
    """The maintenance report for a chat's wiki: counts by kind and the findings."""
    with connection() as conn:
        pages = [dict(row) for row in conn.execute(
            """
            SELECT id, slug, title, page_type, content, body FROM wiki_pages
            WHERE chat_id = %s AND user_id = %s AND deleted_at IS NULL ORDER BY lower(title)
            """,
            (chat_id, user_id),
        ).fetchall()]
        inbound = conn.execute(
            """
            SELECT target.slug, array_agg(source.slug) AS sources FROM wiki_links l
            JOIN wiki_pages source ON source.id = l.from_page_id
            JOIN wiki_pages target ON target.id = l.to_page_id
            WHERE l.chat_id = %s AND l.user_id = %s AND source.deleted_at IS NULL
            GROUP BY target.slug
            """,
            (chat_id, user_id),
        ).fetchall()
        facts = conn.execute(
            """
            SELECT c.id, c.claim_key, c.statement, c.value, c.status, c.conflict_with, p.slug,
                   (SELECT COUNT(*) FROM wiki_claim_sources s
                    JOIN chunks ch ON ch.document_id = s.document_id AND ch.chunk_index = s.chunk_index
                                  AND ch.chat_id = c.chat_id AND ch.user_id = c.user_id
                    WHERE s.claim_id = c.id) AS live_sources
            FROM wiki_claims c JOIN wiki_pages p ON p.id = c.page_id
            WHERE c.chat_id = %s AND c.user_id = %s AND p.deleted_at IS NULL
              AND c.status IN ('current', 'disputed')
            ORDER BY p.slug, c.created_at
            """,
            (chat_id, user_id),
        ).fetchall()
        chunk_keys = {
            wiki_format.source_key(row["document_id"], row["chunk_index"])
            for row in conn.execute(
                "SELECT document_id, chunk_index FROM chunks WHERE chat_id = %s AND user_id = %s",
                (chat_id, user_id),
            ).fetchall()
        }
        summaries = conn.execute(
            """
            SELECT p.slug, s.embedding FROM wiki_sections s JOIN wiki_pages p ON p.id = s.page_id
            WHERE s.chat_id = %s AND s.user_id = %s AND s.section_index = 0 AND p.deleted_at IS NULL
              AND p.page_type IN ('concept', 'entity')
            """,
            (chat_id, user_id),
        ).fetchall()

    by_slug = {page["slug"]: page for page in pages}
    linked_from = {row["slug"]: set(row["sources"]) for row in inbound}
    findings = []

    for page in pages:
        for target in wiki_format.links_in(page["content"]):
            if target not in by_slug:
                findings.append(_finding(
                    "broken_link", [_page_ref(page)],
                    f'Links to "{target}", which is not a page in this wiki.',
                    "Remove the link, or add a document that covers that topic.",
                ))

    index_links = set()
    for slug in GENERATED - {"changelog"}:
        if slug in by_slug:
            index_links |= set(wiki_format.links_in(by_slug[slug]["content"]))
    for page in pages:
        if page["slug"] in GENERATED:
            continue
        if page["slug"] not in index_links:
            findings.append(_finding(
                "missing_from_index", [_page_ref(page)], "This page is not listed in the index.",
                "The index is rebuilt after the next wiki update; adding or removing a document refreshes it.",
            ))
        others = linked_from.get(page["slug"], set()) - GENERATED - {page["slug"]}
        if page["page_type"] in TOPIC_TYPES and not others:
            findings.append(_finding(
                "orphan_page", [_page_ref(page)], "No other page links to this page; only the index lists it.",
                "Link it from a related page, or merge it into one if it repeats another page.",
            ))
        body = page["body"] or {}
        missing = [key for section in body.get("sections") or []
                   for key in wiki_format.references_in(section["markdown"]) if key not in chunk_keys]
        if missing:
            findings.append(_finding(
                "missing_citation", [_page_ref(page)],
                f"{len(set(missing))} citation{'s' if len(set(missing)) != 1 else ''} on this page point to "
                "passages that no longer exist (the document was re-read or removed).",
                "Add the document again, or remove the statements that rely on it.",
            ))

    shown_conflicts = set()
    facts_by_id = {fact["id"]: fact for fact in facts}
    for fact in facts:
        page = by_slug.get(fact["slug"])
        if not page:
            continue
        if fact["live_sources"] == 0:
            findings.append(_finding(
                "unsupported_fact", [_page_ref(page)],
                f'The fact "{fact["statement"]}" no longer has a source in this chat.',
                "Remove the fact, or add a document that states it.",
            ))
        other = facts_by_id.get(fact["conflict_with"])
        if fact["status"] == "disputed" and other and fact["id"] not in shown_conflicts:
            shown_conflicts.update({fact["id"], other["id"]})
            label = fact["claim_key"].replace("-", " ").capitalize()
            findings.append(_finding(
                "unresolved_conflict", [_page_ref(page)],
                f"{label}: {fact['value'] or fact['statement']} vs {other['value'] or other['statement']}.",
                "Choose which is correct in Conflicts, or leave it open until a document settles it.",
            ))

    topic_pages = [page for page in pages if page["page_type"] in TOPIC_TYPES]
    vectors = {row["slug"]: _array(row["embedding"]) for row in summaries}
    for first_index, first in enumerate(topic_pages):
        for second in topic_pages[first_index + 1:]:
            title_ratio = difflib.SequenceMatcher(
                None, _normalized_title(first["title"]), _normalized_title(second["title"])
            ).ratio()
            similarity = None
            if first["slug"] in vectors and second["slug"] in vectors:
                a, b = vectors[first["slug"]], vectors[second["slug"]]
                similarity = float(a @ b / ((np.linalg.norm(a) * np.linalg.norm(b)) or 1))
            if title_ratio >= DUPLICATE_TITLE_RATIO or (similarity or 0) >= DUPLICATE_SIMILARITY:
                findings.append(_finding(
                    "possible_duplicate", [_page_ref(first), _page_ref(second)],
                    "These pages look like they cover the same subject.",
                    "Merge them into one page (not done automatically).",
                ))

    findings.sort(key=lambda finding: KIND_ORDER.index(finding["kind"]))
    counts = {kind: sum(1 for finding in findings if finding["kind"] == kind) for kind in KIND_ORDER}
    return {"pages_checked": len([p for p in pages if p["slug"] not in GENERATED]), "counts": counts,
            "findings": findings}
