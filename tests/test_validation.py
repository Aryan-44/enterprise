import io
import zipfile

import pytest
from pypdf import PdfWriter

from Basic_Rag import validation
from Basic_Rag.errors import ApiError


def make_pdf(pages=1, password=None):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_docx(extra_files=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
        for name, content in (extra_files or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


def error_code(data, extension):
    with pytest.raises(ApiError) as raised:
        validation.validate_upload(data, extension)
    return raised.value.error_code


def test_real_files_are_accepted():
    validation.validate_upload(make_pdf(), ".pdf")
    validation.validate_upload(make_docx(), ".docx")


@pytest.mark.parametrize(
    "data, extension",
    [
        (b"MZ\x90\x00 an executable", ".pdf"),
        (b"plain text pretending to be a PDF", ".pdf"),
        (make_docx(), ".pdf"),
        (make_pdf(), ".docx"),
        (b"PK\x03\x04 not really a zip", ".docx"),
    ],
)
def test_type_is_checked_from_contents(data, extension):
    assert error_code(data, extension) == "file_type_mismatch"


def test_any_zip_is_not_a_docx():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "hello")
    assert error_code(buffer.getvalue(), ".docx") == "file_type_mismatch"


def test_password_protected_pdf_is_rejected():
    assert error_code(make_pdf(password="secret"), ".pdf") == "encrypted_pdf"


def test_page_limit(monkeypatch):
    monkeypatch.setattr(validation.config, "MAX_PDF_PAGES", 3)
    validation.validate_upload(make_pdf(pages=3), ".pdf")
    assert error_code(make_pdf(pages=4), ".pdf") == "too_many_pages"


def test_macro_documents_are_rejected():
    assert error_code(make_docx({"word/vbaProject.bin": b"macro"}), ".docx") == "macro_document"


def test_zip_bombs_are_rejected():
    bomb = make_docx({"word/media/huge.bin": b"\0" * (20 * 1024 * 1024)})
    assert len(bomb) < 100 * 1024
    assert error_code(bomb, ".docx") == "suspicious_document"


def test_chunk_limit(monkeypatch):
    monkeypatch.setattr(validation.config, "MAX_CHUNKS_PER_DOCUMENT", 2)
    validation.check_chunk_count([{}, {}])
    with pytest.raises(ApiError) as raised:
        validation.check_chunk_count([{}, {}, {}])
    assert raised.value.error_code == "document_too_long"
