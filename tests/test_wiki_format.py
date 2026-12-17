from datetime import datetime, timezone
from uuid import uuid4

import pytest

from Basic_Rag.wiki import format as wf

DOC = str(uuid4())
OTHER = str(uuid4())
SOURCES = {
    wf.source_key(DOC, 0): {"document_id": DOC, "chunk_index": 0, "filename": "plan.pdf", "page_number": 4, "section": None},
    wf.source_key(DOC, 1): {"document_id": DOC, "chunk_index": 1, "filename": "plan.pdf", "page_number": 7, "section": None},
    wf.source_key(OTHER, 3): {
        "document_id": OTHER, "chunk_index": 3, "filename": "notes.docx", "page_number": None,
        "section": "Problem > Access",
    },
}
CITE_4 = wf.reference(DOC, 0)
CITE_7 = wf.reference(DOC, 1)
CITE_DOCX = wf.reference(OTHER, 3)
TARGETS = {"supabase", "user-accounts", "index"}


def section(markdown, heading="Overview"):
    return {"heading": heading, "markdown": markdown}


def validate(*sections, max_words=1200, targets=TARGETS):
    return wf.validate_sections(list(sections), targets, SOURCES, max_words)


# --- Slugs and links ---


@pytest.mark.parametrize(
    "text, slug",
    [
        ("Supabase Auth", "supabase-auth"),
        ("  Café — Décisions! ", "cafe-decisions"),
        ("ADR-003: Use Kafka", "adr-003-use-kafka"),
        ("???", "page"),
        ("word " * 30, ("word-" * 12).rstrip("-")),
    ],
)
def test_slugs_are_short_lower_case_ascii(text, slug):
    assert wf.slugify(text) == slug
    assert wf.is_valid_slug(wf.slugify(text))


def test_unique_slugs_skip_taken_and_reserved_names():
    assert wf.unique_slug("Supabase", {"supabase"}) == "supabase-2"
    assert wf.unique_slug("Supabase", {"supabase", "supabase-2"}) == "supabase-3"
    assert wf.unique_slug("Index", set()) == "index-2"
    assert wf.unique_slug("Changelog", set()) == "changelog-2"
    assert wf.is_reserved("index-concepts") and not wf.is_reserved("index-2")


def test_links_are_found_once_in_order():
    assert wf.links_in("See [[b]] and [[a]], then [[b]] again.") == ["b", "a"]


# --- Link validation ---


def test_links_must_point_to_pages_of_this_wiki():
    errors = validate(section(f"Signs in with [[supabase]] and [[auth0]] {CITE_4}."))
    assert errors == ['Section 1 ("Overview") links to [[auth0]], which is not a page in this wiki.']


def test_a_page_created_in_the_same_update_can_be_linked():
    assert validate(section(f"See [[new-page]] {CITE_4}."), targets=TARGETS | {"new-page"}) == []


@pytest.mark.parametrize(
    "markdown, problem",
    [
        ("Read [the guide](https://example.com) [S]", "Markdown links are not allowed"),
        ("![chart](https://attacker.example/?q=secret) [S]", "images are not allowed"),
        ("Visit www.example.com for more [S]", "web addresses are not allowed"),
        ("Plain http://10.0.0.1/admin [S]", "web addresses are not allowed"),
        ("<script>alert(1)</script> [S]", "HTML is not allowed"),
        ("## Another section\nText [S]", "use ### for headings inside a section"),
    ],
)
def test_links_to_the_web_images_html_and_big_headings_are_rejected(markdown, problem):
    errors = validate(section(markdown.replace("[S]", CITE_4)))
    assert any(problem in error for error in errors), errors


def test_sections_the_code_writes_cannot_be_written_by_the_model():
    errors = validate(section(f"Old value {CITE_4}.", heading="History"))
    assert errors == ['Section 1 ("History"): "History" is written automatically; do not add it.']


# --- Citation validation ---


def test_every_paragraph_list_item_and_table_row_needs_a_citation():
    markdown = "\n".join(
        [
            f"Supabase handles sign-in {CITE_4}.",
            "",
            "This sentence has no source.",
            "",
            f"- invite-only {CITE_DOCX}",
            "- no self-service reset",
            "",
            "| Setting | Value |",
            "| --- | --- |",
            f"| Session | 7 days {CITE_7} |",
            "| Sign-ups | off |",
            "",
            "### Related",
            "",
            "- [[supabase]]",
            "- [[user-accounts]]",
        ]
    )
    errors = validate(section(markdown))
    assert errors == [
        'Section 1 ("Overview") states something without a citation; add the id that supports it, such as [S2], at its end: "This sentence has no source."',
        'Section 1 ("Overview") states something without a citation; add the id that supports it, such as [S2], at its end: "- no self-service reset"',
        'Section 1 ("Overview") states something without a citation; add the id that supports it, such as [S2], at its end: "| Sign-ups | off |"',
    ]


@pytest.mark.parametrize("line", ["See [[supabase]].", "See also [[supabase]] and [[user-accounts]].",
                                  "Related pages: [[supabase]]", "Part of [[supabase]]."])
def test_lines_that_only_point_to_other_pages_need_no_citation(line):
    assert validate(section(f"Users sign in with Auth0 {CITE_4}.\n\n{line}")) == []


def test_a_short_lead_in_to_a_list_needs_no_citation():
    markdown = f"Two parallel tracks are being built:\n\n- sign-in {CITE_4}\n- sessions {CITE_7}"
    assert validate(section(markdown)) == []
    long_lead_in = "The team decided after a long review in March that the sign-in rules change as follows:"
    assert len(validate(section(f"{long_lead_in}\n\n- sign-in {CITE_4}"))) == 1


def test_a_sentence_with_a_link_still_needs_a_citation():
    errors = validate(section("See [[supabase]] for the 30-day session limit."))
    assert len(errors) == 1 and "without a citation" in errors[0]


def test_citations_must_point_to_a_known_chunk():
    errors = validate(section(f"A claim {wf.reference(uuid4(), 9)}."))
    assert errors == ['Section 1 ("Overview") cites a source that does not exist.']


def test_model_markers_become_references_and_unknown_ones_are_reported():
    markers = {"S1": wf.source_key(DOC, 0), "E1": wf.source_key(OTHER, 3)}
    text, unknown = wf.from_model_markers("Fact [S1]. Both [S1, E1]. Also [S1][E1]. Bad [S7].", markers)
    assert unknown == ["S7"]
    assert text == f"Fact {CITE_4}. Both {CITE_4}{CITE_DOCX}. Also {CITE_4}{CITE_DOCX}. Bad [S7]."


def test_existing_citations_survive_a_round_trip_through_the_model():
    stored = [section(f"Kept {CITE_7} and {CITE_DOCX}, again {CITE_7}.")]
    shown, markers = wf.to_model_markers(stored)
    assert shown[0]["markdown"] == "Kept [E1] and [E2], again [E1]."
    restored, unknown = wf.from_model_markers(shown[0]["markdown"], markers)
    assert unknown == [] and restored == stored[0]["markdown"]


def test_the_word_limit_applies_to_the_whole_page():
    long = section(" ".join(["word"] * 30) + f" {CITE_4}")
    assert validate(long, max_words=40) == []
    errors = validate(long, section(" ".join(["more"] * 20) + f" {CITE_4}", heading="More"), max_words=40)
    assert errors == ["The page has 50 words; the limit is 40."]


def test_facts_need_a_key_statement_and_real_sources():
    good = {"claim_key": "auth-provider", "statement": "Uses Supabase Auth.", "sources": [{"document_id": DOC, "chunk_index": 0}]}
    errors = wf.validate_claims(
        [
            good,
            {**good},
            {"claim_key": "Bad Key", "statement": "", "sources": []},
            {"claim_key": "x", "statement": "y", "sources": [{"document_id": DOC, "chunk_index": 99}]},
        ],
        SOURCES,
    )
    assert errors == [
        'Fact 2 ("auth-provider"): another current fact on this page has the same key.',
        'Fact 3 ("Bad Key"): the key must be lower-case words joined by hyphens.',
        'Fact 3 ("Bad Key") has no statement.',
        'Fact 3 ("Bad Key") has no source.',
        'Fact 4 ("x") cites a source that does not exist.',
    ]


# --- Rendering ---


def test_citations_render_as_page_or_section_labels():
    rendered = wf.render_citations(f"A {CITE_4}{CITE_4} B {CITE_DOCX} C {wf.reference(uuid4(), 1)}", SOURCES)
    assert rendered == "A [src: plan.pdf p.4] B [src: notes.docx §Access] C [src: unknown source]"


def claim(key, statement, value, status="current", sources=None, **fields):
    return {
        "id": uuid4(),
        "claim_key": key,
        "statement": statement,
        "value": value,
        "status": status,
        "sources": sources or [SOURCES[wf.source_key(DOC, 0)]],
        "created_at": datetime(2026, 10, 1, tzinfo=timezone.utc),
        **fields,
    }


def test_a_page_renders_history_conflicts_and_sources_from_its_facts():
    new = claim(
        "auth-provider", "Sign-in uses Supabase Auth.", "Supabase Auth",
        sources=[SOURCES[wf.source_key(OTHER, 3)]], effective_date="June 2026",
    )
    old = claim(
        "auth-provider", "Sign-in uses Auth0.", "Auth0", status="superseded", superseded_by=new["id"],
        superseded_at=datetime(2026, 10, 24, tzinfo=timezone.utc), supersede_reason_type="newer_effective_date",
        supersede_reason="The 2026 plan says it moved | to cut costs.",
    )
    first = claim("session-length", "Sessions last 7 days.", "7 days", status="disputed")
    second = claim(
        "session-length", "Sessions last 30 days.", "30 days", status="disputed",
        sources=[SOURCES[wf.source_key(DOC, 1)]], conflict_with=first["id"], conflict_note="Neither source is dated.",
    )
    first["conflict_with"] = second["id"]

    content = wf.render_page(
        "Authentication",
        "How users sign in.",
        [section(f"Users sign in with [[supabase]] {CITE_DOCX}.")],
        SOURCES,
        [old, new, first, second],
    )

    assert content == (
        "# Authentication\n\n"
        "> How users sign in.\n\n"
        "## Overview\nUsers sign in with [[supabase]] [src: notes.docx §Access].\n\n"
        "## Conflicts\n"
        "- **Session length**: 7 days [src: plan.pdf p.4] vs 30 days [src: plan.pdf p.7]. Neither source is dated.\n\n"
        "## History\n"
        "| Fact | Before | Now | Changed | Source of change | Reason |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| Auth provider | Auth0 [src: plan.pdf p.4] | Supabase Auth | June 2026 (stated), recorded 2026-10-24 "
        "| [src: notes.docx §Access] | Newer date: The 2026 plan says it moved \\| to cut costs. |\n\n"
        "## Sources\n"
        "- notes.docx: §Access\n"
        "- plan.pdf: p.4, p.7\n"
    )


def page(slug, page_type="concept", title=None):
    return {"slug": slug, "title": title or slug.title(), "page_type": page_type, "summary": f"About {slug}."}


def test_the_index_groups_pages_by_type():
    pages = [page("source-plan", "source_summary", "Plan"), page("kafka"), page("acme", "entity"), page("index", "index")]
    [index] = wf.render_index(pages, max_entries=10)
    assert index["slug"] == "index"
    assert index["content"] == (
        "# Index\n\n> Every page in this wiki, with a one-line summary.\n\n"
        "## Sources\n- [[source-plan]] Plan: About source-plan.\n\n"
        "## Concepts\n- [[kafka]] Kafka: About kafka.\n\n"
        "## Entities\n- [[acme]] Acme: About acme.\n\n"
        "See also [[changelog]].\n"
    )


def test_a_long_index_is_split_into_one_index_per_type():
    pages = [page(f"concept-{n}") for n in range(3)] + [page("acme", "entity")]
    main, *sections = wf.render_index(pages, max_entries=3)
    assert [s["slug"] for s in sections] == ["index-concepts", "index-entities"]
    assert wf.links_in(main["content"]) == ["index-concepts", "index-entities", "changelog"]
    assert wf.links_in(sections[0]["content"]) == ["concept-0", "concept-1", "concept-2", "index"]


def test_the_changelog_is_newest_first_and_links_only_to_live_pages():
    entries = [
        {"created_at": datetime(2026, 10, 1), "event": "document_added", "summary": "Added plan.pdf.",
         "pages_created": ["source-plan", "kafka"], "pages_updated": [], "pages_removed": []},
        {"created_at": datetime(2026, 10, 5), "event": "document_removed", "summary": "Removed plan.pdf.",
         "pages_created": [], "pages_updated": ["kafka"], "pages_removed": ["source-plan"]},
    ]
    content = wf.render_changelog(entries, existing_slugs={"kafka"})["content"]
    assert content.index("2026-10-05") < content.index("2026-10-01")
    assert "- Removed: source-plan" in content
    assert "- Created: source-plan, [[kafka]]" in content
    assert wf.render_changelog([], set())["content"].endswith("No changes yet.\n")


def test_the_export_orders_pages_and_links_them_inside_the_file():
    pages = [
        {"slug": "changelog", "title": "Changelog", "page_type": "changelog", "content": "# Changelog\n\n### 2026-10-01: Added"},
        {"slug": "kafka", "title": "Kafka", "page_type": "concept",
         "content": "# Kafka\n\n## Use\nSee [[source-plan]] and [[gone-page]].\n```\n# not a heading [[kafka]]\n```"},
        {"slug": "source-plan", "title": "Plan", "page_type": "source_summary", "content": "# Plan\n\nText."},
        {"slug": "index", "title": "Index", "page_type": "index", "content": "# Index\n\n- [[kafka]] Kafka: Queues."},
        {"slug": "empty", "title": "Empty", "page_type": "concept", "content": ""},
    ]
    body = wf.render_export("Project X", pages, datetime(2026, 10, 25, tzinfo=timezone.utc))

    assert body.startswith("# Project X: wiki\n\n> Exported 2026-10-25. 2 pages.")
    anchors = ['<a id="index">', '<a id="source-plan">', '<a id="kafka">', '<a id="changelog">']
    assert [body.index(anchor) for anchor in anchors] == sorted(body.index(anchor) for anchor in anchors)
    assert 'id="empty"' not in body
    assert "- [Kafka](#kafka): Queues." in body  # the index entry does not repeat the title
    assert "## Kafka\n\n### Use\nSee [Plan](#source-plan) and Gone page." in body
    assert "# not a heading [[kafka]]" in body  # code is left as it is
    assert "#### 2026-10-01: Added" in body


def test_a_note_of_an_unlisted_kind_does_not_break_the_reply():
    from Basic_Rag.wiki import schemas

    kind = schemas.NOTES["properties"]["notes"]["items"]["properties"]["kind"]
    assert kind == {"type": "string"}  # strict JSON rejects the whole reply for one unlisted kind
