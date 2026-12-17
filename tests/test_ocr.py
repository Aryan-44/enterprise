"""OCR for scanned PDFs, with the real OCR engine on generated page images."""
import io
from threading import Lock

import pytest
from pypdf import PdfReader, PdfWriter

from Basic_Rag import config, ocr, rag
from Basic_Rag.errors import ApiError
from Basic_Rag.parsing import parse_pdf
from tests.scanned_pdf import INVOICE_PAGE, scanned_pdf, text_pdf

TEXT_PAGE_PDF = text_pdf(["This first page has an ordinary text layer."])


def write(tmp_path, data, name="scan.pdf"):
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def mixed_pdf():
    """Page 1 has a text layer, page 2 is scanned."""
    writer = PdfWriter()
    for source in (TEXT_PAGE_PDF, scanned_pdf([INVOICE_PAGE])):
        for page in PdfReader(io.BytesIO(source)).pages:
            writer.add_page(page)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_scanned_pages_are_read_with_ocr(tmp_path):
    path = write(tmp_path, scanned_pdf([INVOICE_PAGE, ["Page two covers the budget review."]]))
    blocks = parse_pdf(path, rag.ocr_reader(Lock()))
    text = " ".join(block["text"] for block in blocks)
    assert "cooling tower inspection was completed on 12 March" in text
    assert "Replacement filters cost 4,200 dollars" in text, "words keep their spaces"
    assert "budget review" in text
    assert {block["page"] for block in blocks} == {1, 2}


def test_without_ocr_scanned_pages_have_no_text(tmp_path):
    assert parse_pdf(write(tmp_path, scanned_pdf([INVOICE_PAGE]))) == []


def test_only_pages_without_a_text_layer_are_read_with_ocr(tmp_path):
    requested = []

    def fake_ocr(path, page_numbers):
        requested.extend(page_numbers)
        return {number: [{"text": "Recognised words from the scan.", "top": 100, "bottom": 112}] for number in page_numbers}

    blocks = parse_pdf(write(tmp_path, mixed_pdf()), fake_ocr)
    assert requested == [2]
    assert [(block["page"], block["text"]) for block in blocks] == [
        (1, "This first page has an ordinary text layer."),
        (2, "Recognised words from the scan."),
    ]


def test_too_many_scanned_pages_are_refused_before_any_ocr(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_OCR_PAGES", 1)
    monkeypatch.setattr(ocr, "read_pages", lambda *args, **kwargs: pytest.fail("no OCR may run"))
    with pytest.raises(ApiError) as error:
        parse_pdf(write(tmp_path, scanned_pdf([INVOICE_PAGE, INVOICE_PAGE])), rag.ocr_reader(Lock()))
    assert error.value.status_code == 413
    assert error.value.error_code == "too_many_scanned_pages"
    assert "2 scanned pages" in error.value.message


def test_progress_is_reported_per_page(tmp_path):
    reports = []
    read = rag.ocr_reader(Lock(), lambda stage, **details: reports.append((stage, details)))
    parse_pdf(write(tmp_path, scanned_pdf([INVOICE_PAGE, ["Second page."]])), read)
    assert reports == [("ocr", {"done": 0, "total": 2}), ("ocr", {"done": 1, "total": 2}), ("ocr", {"done": 2, "total": 2})]


def test_the_bundled_model_is_used_when_the_english_one_cannot_be_downloaded(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "english_model_path", lambda: None)
    pages = ocr.read_pages(write(tmp_path, scanned_pdf([INVOICE_PAGE])), [1])
    assert "inspection" in " ".join(line["text"] for line in pages[1])
