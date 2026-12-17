from Basic_Rag.citations import extract_citations, normalize_markers, page_or_section

PASSAGES = [
    {"source": "plan.pdf", "page_number": 7, "text_chunk": "ADR-003 uses a Postgres job queue.", "document_id": "d1"},
    {"source": "notes.docx", "page_number": 1, "heading": "Our bet", "text_chunk": "The engine has three parts.", "document_id": "d2"},
    {"source": "plan.pdf", "page_number": 8, "text_chunk": "Migrate to SQS. " * 40, "document_id": "d1"},
]


def test_citations_follow_the_order_of_first_use_without_duplicates():
    answer, citations = extract_citations("Postgres [1]. Three parts [2][1]. SQS later [3, 2].", PASSAGES)
    assert [citation["index"] for citation in citations] == [1, 2, 3]
    assert citations[0] == {
        "index": 1,
        "document_id": "d1",
        "filename": "plan.pdf",
        "page_or_section": "Page 7",
        "snippet": "ADR-003 uses a Postgres job queue.",
    }
    assert answer == "Postgres [1]. Three parts [2][1]. SQS later [3, 2]."


def test_markers_that_match_no_passage_are_ignored():
    _, citations = extract_citations("Made up [9]. Zero [0]. Real [2].", PASSAGES)
    assert [citation["index"] for citation in citations] == [2]


def test_fullwidth_markers_are_normalized():
    assert normalize_markers("Fact【1】 and more【2，3】.") == "Fact[1] and more[2,3]."
    answer, citations = extract_citations("Fact【3】.", PASSAGES)
    assert answer == "Fact[3]."
    assert citations[0]["index"] == 3


def test_answers_without_markers_have_no_citations():
    assert extract_citations("I don't have enough information to answer that.", PASSAGES)[1] == []


def test_location_labels():
    assert page_or_section(PASSAGES[0]) == "Page 7"
    assert page_or_section(PASSAGES[1]) == "Our bet"
    assert page_or_section({"source": "page.txt", "page_number": 1}) is None


def test_snippets_are_shortened_at_a_word_boundary():
    _, citations = extract_citations("SQS [3].", PASSAGES)
    snippet = citations[0]["snippet"]
    assert len(snippet) <= 241 and snippet.endswith("…") and not snippet.endswith(" …")


from Basic_Rag.citations import clarifying_question  # noqa: E402


def test_the_clarifying_question_on_the_last_line_is_found():
    answer = "I couldn't find this in the attached documents.\nQuestion for you: Do you mean A or B?"
    assert clarifying_question(answer) == "Do you mean A or B?"


def test_markdown_and_spacing_around_the_prefix_are_tolerated():
    assert clarifying_question("Text.\n\n**Question for you:** Do you mean A?\n") == "Do you mean A?"
    assert clarifying_question("Text.\n> question for you: which section?") == "which section?"


def test_no_question_when_it_is_not_the_last_line_or_absent():
    assert clarifying_question("Question for you: A?\nMore text after it.") is None
    assert clarifying_question("A normal answer [1].") is None
    assert clarifying_question("") is None
    assert clarifying_question(None) is None
