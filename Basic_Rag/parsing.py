"""Structure-aware parsing and chunking.

Every format is turned into the same list of blocks:
    {"type": "heading", "text": ..., "level": 1-6, "page": n or None}
    {"type": "paragraph" | "table", "text": ..., "page": n or None}
Tables are Markdown. Chunks never cross a heading, and carry their section path.
"""
import logging
import re
from collections import Counter

from .chunk_text import chunking_text

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1200
CHUNK_OVERLAP = 200
MIN_CHUNK_LENGTH = 30
_PAGE_NUMBER = re.compile(r"^(page\s+)?\d+(\s+of\s+\d+)?$", re.IGNORECASE)
_MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")


# ---------- Markdown tables ----------

def _cell(value):
    return " ".join(str(value or "").split()).replace("|", "\\|")


def table_to_markdown(rows):
    rows = [[_cell(value) for value in row] for row in rows if row and any(value for value in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(lines)


# ---------- PDF ----------

def _repeated_lines(pages_lines):
    """Lines (headers, footers) that appear on at least half of the pages."""
    if len(pages_lines) < 3:
        return set()
    counts = Counter(text for lines in pages_lines for text in {line["text"] for line in lines})
    return {text for text, count in counts.items() if count >= len(pages_lines) * 0.5}


def _join_lines(lines):
    text = ""
    for line in lines:
        if not text:
            text = line
        elif re.search(r"[A-Za-z]-$", text):
            text += line  # a word hyphenated across lines, such as "cross-" + "source"
        else:
            text += " " + line
    return text


# A page with an image and less text than this is treated as scanned.
SCANNED_PAGE_TEXT = 20


def _ocr_paragraphs(lines, page_number):
    """Paragraph blocks from OCR lines: a gap taller than most of a line starts a new one."""
    blocks, paragraph, previous = [], [], None

    def flush():
        if paragraph:
            blocks.append({"type": "paragraph", "text": _join_lines(paragraph), "page": page_number})
            paragraph.clear()

    for line in lines:
        if previous and line["top"] - previous["bottom"] > (previous["bottom"] - previous["top"]) * 0.8:
            flush()
        paragraph.append(line["text"])
        previous = line
    flush()
    return blocks


def parse_pdf(path, ocr=None):
    """Blocks of a PDF. Scanned pages (an image and next to no text) are read with
    ocr(path, page_numbers) -> {page_number: lines} when it is given, else skipped."""
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        sizes = Counter()
        pages = []
        for page in pdf.pages:
            tables = page.find_tables()
            boxes = [table.bbox for table in tables]

            def outside_tables(obj, boxes=boxes):
                return not any(
                    box[0] <= obj.get("x0", 0) <= box[2] and box[1] <= obj.get("top", 0) <= box[3] for box in boxes
                )

            text_page = page.filter(outside_tables) if boxes else page
            lines = []
            for line in text_page.extract_text_lines(return_chars=True):
                text = line["text"].strip()
                if not text or not line["chars"]:
                    continue
                size = round(max(char["size"] for char in line["chars"]), 1)
                sizes[size] += len(line["chars"])
                lines.append({"text": text, "size": size, "top": line["top"], "bottom": line["bottom"]})
            scanned = sum(len(line["text"]) for line in lines) < SCANNED_PAGE_TEXT and bool(page.images)
            if scanned:
                lines, tables = [], []
            pages.append({"lines": lines, "tables": [(table.bbox[1], table.extract()) for table in tables], "scanned": scanned})
            # close(), not just flush_cache(): pdfplumber also keeps each page's text map,
            # about 10 MB a page for dense text, which ran a 60-page PDF past 512 MB.
            page.close()

    scanned = [number for number, page in enumerate(pages, start=1) if page["scanned"]]
    if scanned and not ocr:
        logger.info("scanned pages skipped", extra={"pages": len(scanned)})
    ocr_lines = ocr(path, scanned) if scanned and ocr else {}

    if not sizes and not any(ocr_lines.values()):
        return []
    body_size = sizes.most_common(1)[0][0] if sizes else 0
    heading_sizes = sorted({size for size in sizes if size >= body_size * 1.12}, reverse=True)
    level_of = {size: index + 1 for index, size in enumerate(heading_sizes)}
    markdown_heading_level = min(len(heading_sizes) + 1, 6)
    repeated = _repeated_lines([page["lines"] for page in pages])

    blocks = []
    for page_number, page in enumerate(pages, start=1):
        if page_number in ocr_lines:
            blocks += _ocr_paragraphs(ocr_lines[page_number], page_number)
            continue
        items = [("table", top, rows) for top, rows in page["tables"]]
        items += [
            ("line", line["top"], line)
            for line in page["lines"]
            if line["text"] not in repeated
            and not _PAGE_NUMBER.match(line["text"])
            and line["size"] >= body_size * 0.75  # running headers and footnotes in small print
        ]
        items.sort(key=lambda item: item[1])

        paragraph, previous = [], None

        def flush(page_number=page_number):
            if paragraph:
                blocks.append({"type": "paragraph", "text": _join_lines(paragraph), "page": page_number})
                paragraph.clear()

        for kind, _, payload in items:
            if kind == "table":
                flush()
                markdown = table_to_markdown(payload)
                if markdown:
                    blocks.append({"type": "table", "text": markdown, "page": page_number})
                previous = None
                continue
            line = payload
            markdown_heading = _MARKDOWN_HEADING.match(line["text"])
            is_heading = (line["size"] in level_of and len(line["text"]) <= 200) or markdown_heading
            if is_heading:
                flush()
                level = level_of.get(line["size"], markdown_heading_level)
                text = markdown_heading.group(2) if markdown_heading and line["size"] not in level_of else line["text"]
                last = blocks[-1] if blocks else None
                # A heading wrapped onto two lines continues the previous heading.
                if previous and previous["size"] == line["size"] and last and last["type"] == "heading" and last["level"] == level:
                    last["text"] += " " + text
                else:
                    blocks.append({"type": "heading", "text": text, "level": level, "page": page_number})
                previous = line
                continue
            gap = line["top"] - previous["bottom"] if previous else 0
            if previous and (previous["size"] != line["size"] or gap > (line["bottom"] - line["top"]) * 0.6 or previous["size"] in level_of):
                flush()
            paragraph.append(line["text"])
            previous = line
        flush()
    return blocks


# ---------- DOCX ----------

def parse_docx(path):
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(path)
    blocks = []
    for element in document.element.body.iterchildren():
        if element.tag == qn("w:p"):
            paragraph = Paragraph(element, document)
            text = " ".join(paragraph.text.split())
            if not text:
                continue
            style = (paragraph.style.name if paragraph.style is not None else "").lower()
            heading = re.match(r"heading (\d)", style)
            if heading or style == "title":
                blocks.append({"type": "heading", "text": text, "level": int(heading.group(1)) if heading else 1, "page": None})
            elif "list" in style:
                blocks.append({"type": "paragraph", "text": f"- {text}", "page": None})
            else:
                blocks.append({"type": "paragraph", "text": text, "page": None})
        elif element.tag == qn("w:tbl"):
            table = Table(element, document)
            rows = []
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    text = cell.text
                    if not cells or cells[-1] != text:  # merged cells repeat their text
                        cells.append(text)
                rows.append(cells)
            markdown = table_to_markdown(rows)
            if markdown:
                blocks.append({"type": "table", "text": markdown, "page": None})
    return blocks


# ---------- Markdown text (stored web pages) ----------

def parse_markdown(text):
    blocks = []
    paragraph, table = [], []

    def flush():
        if paragraph:
            blocks.append({"type": "paragraph", "text": " ".join(paragraph), "page": None})
            paragraph.clear()
        if table:
            blocks.append({"type": "table", "text": "\n".join(table), "page": None})
            table.clear()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        heading = _MARKDOWN_HEADING.match(line)
        if not line:
            flush()
        elif heading:
            flush()
            blocks.append({"type": "heading", "text": heading.group(2).strip(), "level": len(heading.group(1)), "page": None})
        elif line.startswith("|"):
            if paragraph:
                flush()
            table.append(line)
        else:
            if table:
                flush()
            if line.startswith(("- ", "* ")) and paragraph:
                flush()
            paragraph.append(line)
    flush()
    return blocks


def blocks_to_markdown(blocks):
    parts = []
    for block in blocks:
        if block["type"] == "heading":
            parts.append("#" * block["level"] + " " + block["text"])
        else:
            parts.append(block["text"])
    return "\n\n".join(parts)


# ---------- Chunking ----------

def _overlap_tail(text, overlap):
    if len(text) <= overlap:
        return text
    tail = text[-overlap:]
    sentence = re.search(r"[.!?]\s+", tail)
    if sentence and sentence.end() < len(tail) - 40:
        return tail[sentence.end():]
    space = tail.find(" ")
    return tail[space + 1:] if space != -1 else tail


def _split_table(text, size):
    lines = text.split("\n")
    header, rows = lines[:2], lines[2:]
    pieces, current = [], list(header)
    for row in rows:
        if len("\n".join(current + [row])) > size and len(current) > 2:
            pieces.append("\n".join(current))
            current = list(header)
        current.append(row)
    pieces.append("\n".join(current))
    return pieces


def chunk_blocks(blocks, source, size=CHUNK_SIZE, overlap=CHUNK_OVERLAP):
    """Pack blocks into chunks of at most about `size` characters within each section.

    Paragraph text overlaps by about `overlap` characters between neighbouring chunks
    of the same section; tables are split by rows with their header repeated.
    """
    chunks = []
    headings = []  # the open heading path: [(level, text), ...]
    current, current_page = "", None

    def heading_path():
        return " > ".join(text for _, text in headings) or None

    def emit(text, page):
        text = text.strip()
        if len(text) >= MIN_CHUNK_LENGTH:
            chunks.append({"source": source, "page_number": page, "heading": heading_path(), "chunk": text})

    def flush():
        nonlocal current, current_page
        emit(current, current_page)
        current, current_page = "", None

    for block in blocks:
        if block["type"] == "heading":
            flush()
            headings[:] = [item for item in headings if item[0] < block["level"]] + [(block["level"], block["text"])]
            continue

        if block["type"] == "table":
            pieces = _split_table(block["text"], size) if len(block["text"]) > size else [block["text"]]
        elif len(block["text"]) > size:
            pieces = chunking_text(block["text"], size, overlap, min_length=1)
        else:
            pieces = [block["text"]]

        for piece in pieces:
            if current and len(current) + 2 + len(piece) <= size:
                current += "\n\n" + piece
                continue
            if current:
                tail = "" if block["type"] == "table" else _overlap_tail(current, overlap)
                flush()
                if tail and len(tail) + 2 + len(piece) <= size:
                    current, current_page = tail + "\n\n" + piece, block.get("page")
                    continue
            current, current_page = piece, block.get("page")
    flush()
    return chunks


def embedding_text(chunk):
    """What gets embedded: the section path gives the passage its context."""
    return f"{chunk['heading']}\n{chunk['chunk']}" if chunk.get("heading") else chunk["chunk"]


OVERVIEW_SECTIONS = 12
OVERVIEW_OPENING = 300


def build_overview(chunks):
    """A short description of a document from its chunks: title, main sections and opening lines.

    Shown to the model with every question so it knows which documents a chat holds
    and what each covers, even when no passage of a document was retrieved.
    """
    if not chunks:
        return None
    paths = [chunk["heading"].split(" > ") for chunk in chunks if chunk.get("heading")]
    top_level = list(dict.fromkeys(path[0] for path in paths))
    title = None
    if len(top_level) == 1:
        # One top-level heading is the document's title; its children are the sections.
        title = top_level[0]
        sections = list(dict.fromkeys(path[1] for path in paths if len(path) > 1))
    else:
        sections = top_level
    lines = []
    if title:
        lines.append(f"Title: {title[:120]}")
    if sections:
        listed = "; ".join(section[:80] for section in sections[:OVERVIEW_SECTIONS])
        lines.append(f"Sections: {listed}{'; …' if len(sections) > OVERVIEW_SECTIONS else ''}")
    opening = " ".join(chunks[0]["chunk"].split())
    if len(opening) > OVERVIEW_OPENING:
        opening = opening[:OVERVIEW_OPENING].rsplit(" ", 1)[0] + "…"
    lines.append(f"Begins: {opening}")
    return "\n".join(lines)
