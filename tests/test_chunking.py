import os

import docx
import pytest

from Basic_Rag.chunk_text import chunking_text
from Basic_Rag.main import load_blocks, load_chunks
from Basic_Rag.parsing import blocks_to_markdown, chunk_blocks, embedding_text, parse_docx, parse_markdown, table_to_markdown

WORDS = " ".join(f"word{i}" for i in range(400))
PLAN_PDF = os.path.join("Basic_Rag", "Pantheose — Decision-History Evaluation Plan.pdf")


def heading(text, level=1, page=None):
    return {"type": "heading", "text": text, "level": level, "page": page}


def paragraph(text, page=None):
    return {"type": "paragraph", "text": text, "page": page}


# chunking_text: still used to split paragraphs longer than a chunk.

def test_long_text_splits_within_the_size_limit_with_overlap():
    chunks = chunking_text(WORDS, 200, 50)
    assert len(chunks) > 1 and all(len(chunk) <= 200 for chunk in chunks)
    for previous, current in zip(chunks, chunks[1:]):
        assert current.split()[0] in previous.split()


def test_overlap_must_be_smaller_than_chunk_size():
    with pytest.raises(ValueError):
        chunking_text(WORDS, 100, 100)


# chunk_blocks

def test_chunks_never_cross_a_heading():
    blocks = [heading("Alpha"), paragraph("A" * 100), heading("Beta"), paragraph("B" * 100)]
    chunks = chunk_blocks(blocks, "doc.pdf", size=1000)
    assert [(chunk["heading"], chunk["chunk"][0]) for chunk in chunks] == [("Alpha", "A"), ("Beta", "B")]


def test_heading_paths_follow_nesting():
    blocks = [
        heading("Guide", 1), heading("Setup", 2), paragraph("Install the package first, then configure it."),
        heading("Usage", 2), paragraph("Run the command afterwards to see the output."),
        heading("Appendix", 1), paragraph("Extra notes go here at the end."),
    ]
    assert [chunk["heading"] for chunk in chunk_blocks(blocks, "doc.md")] == [
        "Guide > Setup", "Guide > Usage", "Appendix",
    ]


def test_paragraphs_are_packed_up_to_the_size_and_overlap():
    sentences = [paragraph(f"Sentence number {i} has some words in it.") for i in range(30)]
    chunks = chunk_blocks([heading("Section")] + sentences, "doc.pdf", size=300, overlap=80)
    assert len(chunks) > 1
    assert all(len(chunk["chunk"]) <= 300 for chunk in chunks)
    for previous, current in zip(chunks, chunks[1:]):
        assert current["chunk"].split("\n\n")[0] in previous["chunk"], "each chunk starts with the end of the previous one"


def test_long_tables_are_split_by_row_with_the_header_repeated():
    rows = [["ID", "Description"]] + [[f"R{i}", "x" * 40] for i in range(30)]
    table = {"type": "table", "text": table_to_markdown(rows), "page": 3}
    chunks = chunk_blocks([table], "doc.pdf", size=400)
    assert len(chunks) > 1
    for chunk in chunks:
        lines = chunk["chunk"].split("\n")
        assert lines[:2] == ["| ID | Description |", "|---|---|"]
        assert len(chunk["chunk"]) <= 400
    all_rows = [line for chunk in chunks for line in chunk["chunk"].split("\n")[2:]]
    assert len(all_rows) == 30, "every row appears exactly once"


def test_chunks_keep_the_page_they_start_on():
    blocks = [heading("H", page=1), paragraph("p" * 600, page=1), paragraph("q" * 600, page=2)]
    assert [chunk["page_number"] for chunk in chunk_blocks(blocks, "doc.pdf", size=700)] == [1, 2]


def test_tiny_fragments_are_dropped():
    assert chunk_blocks([heading("H"), paragraph("ok")], "doc.pdf") == []


def test_embedding_text_includes_the_section():
    assert embedding_text({"heading": "Scoring", "chunk": "Text"}) == "Scoring\nText"
    assert embedding_text({"heading": None, "chunk": "Text"}) == "Text"


# Parsers

def test_markdown_round_trip():
    blocks = [heading("Title", 1), paragraph("Intro paragraph."), heading("Part", 2), paragraph("- item one"),
              {"type": "table", "text": "| a | b |\n|---|---|\n| 1 | 2 |", "page": None}]
    assert parse_markdown(blocks_to_markdown(blocks)) == blocks


def test_docx_headings_lists_and_tables(tmp_path):
    document = docx.Document()
    document.add_heading("Report", level=1)
    document.add_paragraph("An introduction.")
    document.add_heading("Findings", level=2)
    document.add_paragraph("First finding", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Metric", "Value"
    table.cell(1, 0).text, table.cell(1, 1).text = "Hit rate", "0.83"
    path = tmp_path / "report.docx"
    document.save(path)

    blocks = parse_docx(str(path))
    assert [(block["type"], block.get("level"), block["text"]) for block in blocks] == [
        ("heading", 1, "Report"),
        ("paragraph", None, "An introduction."),
        ("heading", 2, "Findings"),
        ("paragraph", None, "- First finding"),
        ("table", None, "| Metric | Value |\n|---|---|\n| Hit rate | 0.83 |"),
    ]


@pytest.mark.skipif(not os.path.exists(PLAN_PDF), reason="sample PDF not present")
def test_pdf_headings_and_tables_are_recovered():
    blocks = load_blocks(PLAN_PDF)
    headings = {block["text"] for block in blocks if block["type"] == "heading"}
    assert "3. Scoring rubric (0–3)" in headings
    assert "INC-212 postmortem: Month-end queue backlog (2025-11-04)" in headings
    tables = [block["text"] for block in blocks if block["type"] == "table"]
    assert any("| A10 | S3 Glacier |" in table for table in tables)
    assert not any(block["text"] == "Pantheose — Decision-History Evaluation Plan" and block["type"] == "paragraph" for block in blocks), \
        "the running page header is removed"

    chunks = load_chunks(PLAN_PDF)
    incident = next(chunk for chunk in chunks if "110,000 jobs" in chunk["chunk"])
    assert incident["page_number"] == 7
    assert incident["heading"].endswith("INC-212 postmortem: Month-end queue backlog (2025-11-04)")


@pytest.mark.skipif(not os.path.exists(PLAN_PDF), reason="sample PDF not present")
def test_every_pdf_page_is_closed_after_parsing(monkeypatch):
    """flush_cache() alone leaves pdfplumber's per-page text map in memory, about
    10 MB a page for dense text; a 60-page PDF went past the 512 MB instance."""
    import pdfplumber
    from Basic_Rag.parsing import parse_pdf

    with pdfplumber.open(PLAN_PDF) as pdf:
        pages = list(range(1, len(pdf.pages) + 1))
    closed = []
    close_page, close_document = pdfplumber.page.Page.close, pdfplumber.PDF.close
    monkeypatch.setattr(pdfplumber.page.Page, "close", lambda page: closed.append(page.page_number) or close_page(page))
    monkeypatch.setattr(pdfplumber.PDF, "close", lambda pdf: closed.append("document") or close_document(pdf))
    parse_pdf(PLAN_PDF)
    # Each page as soon as it has been read, not only when the whole document closes.
    assert closed[: len(pages) + 1] == pages + ["document"]


def test_overview_lists_title_sections_and_opening():
    from Basic_Rag.parsing import build_overview

    chunks = [
        {"heading": "Report > Introduction", "chunk": "This report explains the results. " * 20},
        {"heading": "Report > Introduction", "chunk": "More."},
        {"heading": "Report > Findings > Detail", "chunk": "Detail."},
    ]
    overview = build_overview(chunks)
    lines = overview.split("\n")
    assert lines[0] == "Title: Report"
    assert lines[1] == "Sections: Introduction; Findings"
    assert lines[2].startswith("Begins: This report explains the results.")
    assert lines[2].endswith("…") and len(lines[2]) < 320
    assert build_overview([]) is None


@pytest.mark.skipif(not os.path.exists(PLAN_PDF), reason="sample PDF not present")
def test_overview_of_the_sample_plan():
    from Basic_Rag.parsing import build_overview

    overview = build_overview(load_chunks(PLAN_PDF))
    assert overview.startswith("Title: Pantheose — Decision-History Evaluation Plan\nSections: ")
    assert "3. Scoring rubric (0–3)" in overview
