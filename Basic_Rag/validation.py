import io
import zipfile

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from . import config
from .errors import ApiError

MAX_DOCX_ENTRIES = 2000
# Ordinary DOCX parts compress at most about 10-20x; far higher ratios are zip bombs.
MAX_COMPRESSION_RATIO = 100

TYPE_NAMES = {".pdf": "PDF", ".docx": "DOCX"}


def detect_type(data):
    """The real type of an upload from its contents: ".pdf", ".docx" or None."""
    # PDF readers accept the header anywhere in the first 1 KB.
    if b"%PDF-" in data[:1024]:
        return ".pdf"
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return None
        if "word/document.xml" in names and "[Content_Types].xml" in names:
            return ".docx"
    return None


def _validate_pdf(data):
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ApiError(400, "encrypted_pdf", "Password-protected PDFs are not supported. Remove the password and upload it again.")
        page_count = len(reader.pages)
    except (PdfReadError, ValueError, KeyError) as error:
        raise ApiError(400, "unreadable_document", "The document could not be read.") from error
    if page_count > config.MAX_PDF_PAGES:
        raise ApiError(
            413,
            "too_many_pages",
            f"PDFs can have at most {config.MAX_PDF_PAGES} pages; this one has {page_count}. Split it into smaller files.",
        )


def _validate_docx(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
    names = {entry.filename for entry in entries}
    if "word/vbaProject.bin" in names:
        raise ApiError(415, "macro_document", "Word documents with macros are not supported.")
    total_size = sum(entry.file_size for entry in entries)
    suspicious = len(entries) > MAX_DOCX_ENTRIES or total_size > config.MAX_DOCX_UNCOMPRESSED_BYTES or any(
        entry.compress_size and entry.file_size / entry.compress_size > MAX_COMPRESSION_RATIO and entry.file_size > 1024 * 1024
        for entry in entries
    )
    if suspicious:
        raise ApiError(400, "suspicious_document", "This DOCX file is unusually large when unpacked and was not processed.")


def validate_upload(data, extension):
    """Check an upload whose name ends in extension really is that kind of file and is safe to parse."""
    detected = detect_type(data)
    if detected != extension:
        raise ApiError(
            415,
            "file_type_mismatch",
            f"This file is not a valid {TYPE_NAMES[extension]} document.",
        )
    if extension == ".pdf":
        _validate_pdf(data)
    else:
        _validate_docx(data)


def check_chunk_count(chunks):
    if len(chunks) > config.MAX_CHUNKS_PER_DOCUMENT:
        raise ApiError(
            413,
            "document_too_long",
            "This document has too much text to process at once. Split it into smaller files.",
        )
