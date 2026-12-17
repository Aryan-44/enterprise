# Backend: reading documents

The files in `Basic_Rag/` that check uploads and turn PDFs, Word files and web pages
into searchable chunks. Web page downloading is in
[text extractors](text-extractors.md).

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[web server](web-server-and-requests.md) · [search and answers](search-and-answers.md) ·
[storing data](storing-data.md)

---

## validation.py

**Location:** `Basic_Rag/validation.py` (85 lines)

**In one sentence:** checks that an uploaded file really is the kind of file it
claims to be and is safe to open, before any work is done on it.

**Analogy:** the post room scanning parcels before they are opened: is it really what
the label says, and could it be dangerous?

**Why it exists:** without it, a renamed file, a password-protected PDF, a Word file
with macros, or a "zip bomb" (a small file that unpacks to an enormous size) could
crash or overload the service.

**Receives:** the file's bytes and its extension. **Gives back:** nothing if the file
is fine, otherwise an error with a reason.

**Talks to:**

```mermaid
flowchart LR
    api[api.py upload_document] --> val[validation.py]
    rag[rag.py store_document] -->|chunk count| val
    val --> cfg[config.py limits]
```

**Data:** none stored.

### For developers

| Function | What it does |
| --- | --- |
| `detect_type(data)` | `.pdf` if `%PDF-` is in the first 1 KB; `.docx` if it's a ZIP containing `word/document.xml` and `[Content_Types].xml`; else `None` |
| `_validate_pdf` | Opens with pypdf; refuses encrypted PDFs (unless the empty password works) and more than `MAX_PDF_PAGES` (60) pages |
| `_validate_docx` | Refuses `word/vbaProject.bin` (macros); refuses more than 2,000 entries, more than `MAX_DOCX_UNCOMPRESSED_BYTES` (50 MB) unpacked, or a compression ratio over 100 on a part larger than 1 MB |
| `validate_upload(data, extension)` | Type must match the extension, then the type-specific checks |
| `check_chunk_count(chunks)` | Refuses more than `MAX_CHUNKS_PER_DOCUMENT` (400) chunks: "This document has too much text to process at once" |

---

## parsing.py

**Location:** `Basic_Rag/parsing.py` (384 lines)

**In one sentence:** reads the text and structure out of PDFs, Word files and saved
web pages, and cuts it into chunks that each remember their page and section.

**Analogy:** a librarian who reads a book, notes its chapter headings, turns tables
into tidy lists, and writes each few paragraphs onto an index card labelled with its
chapter and page.

**Why it exists:** search works on small, labelled pieces of text. Without it the
system couldn't find or cite anything.

**Receives:** a file path (PDF or DOCX), stored web page text, or a list of blocks.
**Gives back:** a list of blocks (headings, paragraphs, tables), then a list of
chunks; also a short outline of the document.

**Talks to:**

```mermaid
flowchart LR
    main[main.py load_blocks] --> parsing[parsing.py]
    parsing -->|scanned pages| ocrr[rag.py ocr_reader → ocr.py]
    parsing --> ct[chunk_text.py]
    api[api.py web pages] --> parsing
    rag[rag.py] -->|outline, embedding text| parsing
```

**Data:** reads the uploaded file from a temporary folder; stores nothing.

### For developers

Everything becomes the same list of **blocks**: `{"type": "heading", "text", "level",
"page"}` or `{"type": "paragraph" | "table", "text", "page"}`, with tables as
Markdown.

| Function | What it does |
| --- | --- |
| `table_to_markdown(rows)` | Rows → a Markdown table, escaping `\|` |
| `parse_pdf(path, ocr=None)` | pdfplumber, page by page: tables found and extracted; lines outside tables kept with their font size; each page closed after reading. Body text = the most common font size; anything at least 1.12× larger becomes a heading level. Lines on half or more of the pages (headers/footers), page numbers and small print are dropped. Pages with an image and under 20 characters of text are **scanned**: passed to `ocr(path, page_numbers)` if given, else skipped |
| `_ocr_paragraphs` | OCR lines → paragraphs, splitting where the gap is more than 0.8 of a line's height |
| `parse_docx(path)` | python-docx in document order: "Heading N"/"Title" styles become headings, "List" styles become `- ` items, tables become Markdown (merged cells de-duplicated) |
| `parse_markdown(text)` | Stored web pages back into blocks (`#` headings, `\|` tables, paragraphs) |
| `blocks_to_markdown(blocks)` | Blocks → Markdown, used to store web pages |
| `chunk_blocks(blocks, source)` | Packs blocks into chunks of up to 1,200 characters within a section, with about 200 characters of overlap between paragraph chunks; long tables are split by rows with the header repeated; chunks shorter than 30 characters are dropped; each chunk records the heading path (e.g. `Plan > Scoring`) and the page it **starts** on |
| `embedding_text(chunk)` | Heading path + text: what gets embedded |
| `build_overview(chunks)` | "Title:", "Sections:" (up to 12) and "Begins:" (first 300 characters), shown to the AI |

Surprising or fragile:

- Headings in PDFs are guessed from font size. A PDF that uses bold text at body size
  for headings gets no headings, and its chunks have no section labels.
- Chunks are only split at headings, not at page breaks, so a chunk can span pages
  and is labelled with the page it starts on. A citation can then say "Page 1" for
  text that continues onto page 2 or 3; short scanned pages with no headings are a
  common case.
- The `close()` call on each PDF page matters: `flush_cache()` alone left about 10 MB
  per page in memory (comment in `parse_pdf`; test in `tests/test_chunking.py`).
- If pdfplumber fails on an unusual PDF, `main.py` falls back to plain page text
  (`document_to_text.py`), which loses headings and tables.

---

## ocr.py

**Location:** `Basic_Rag/ocr.py` (144 lines)

**In one sentence:** reads the text from PDF pages that are only pictures of text
(scans), one page at a time.

**Analogy:** a typist copying out a photocopied page by eye, page after page.

**Why it exists:** a scanned PDF has no text inside it, only images. Without OCR such
a document would be refused with "No readable text was found in the document".

**Receives:** a PDF path and the page numbers to read. **Gives back:** for each page,
its lines of text in reading order with their positions.

**Talks to:**

```mermaid
flowchart LR
    rag[rag.py ocr_reader] --> ocr[ocr.py]
    ocr --> rapid[RapidOCR on ONNX Runtime]
    ocr --> model[models/en_PP-OCRv4_rec_mobile.onnx]
    ocr --> m[metrics.py release_memory]
```

**Data:** reads the temporary copy of the PDF; stores nothing. If the English model
file were missing, it would download it from RapidOCR's model site into
`data/models/`.

### For developers

| Part | What it does |
| --- | --- |
| `english_model_path()` | The shipped English recognition model in `Basic_Rag/models/`; if missing, downloads it (SHA-256 checked) to `data/models/`; returns `None` if that fails |
| `_engine()` | Creates RapidOCR with one thread, text detection on the page scaled to 960 px (`Det.limit_type = max`), one line at a time (`rec_batch_num`, `cls_batch_num` = 1), and the English model when available; 503 `ocr_unavailable` if it can't load |
| `_lines(result, page_height)` | Keeps text with confidence ≥ 0.5, converts positions back to PDF points, sorts top-to-bottom then left-to-right |
| `read_pages(path, page_numbers, progress)` | Renders each page at 2× (144 dpi) with pypdfium2, reads it, frees it, reports progress; at the end frees the engine and returns memory to the system; logs pages, lines, duration and memory |

Memory, from the comment in `_engine()`: default settings needed about 370 MB for one
dense page; these settings about 140 MB. `rag.ocr_reader` also unloads the embedding
model while OCR runs and caps the number of scanned pages (`MAX_OCR_PAGES`, 10).

Fragile:

- OCR is slow on a small instance (the config comment says tens of seconds a page),
  and other questions wait while it runs because it holds the embedding lock.
- The `page_height` argument of `_lines` is not used.
- A page that fails to read is logged and treated as empty; the upload doesn't fail.
- Handwriting and non-English scripts are not a goal: the shipped model is English.

---

## chunk_text.py

**Location:** `Basic_Rag/chunk_text.py` (25 lines)

**In one sentence:** cuts one long piece of text into overlapping pieces of a set
length, breaking at spaces.

**Analogy:** cutting a long roll of paper into sheets, each overlapping the last by a
few lines so no sentence is lost at a cut.

**Why it exists:** a single paragraph longer than a chunk (1,200 characters) still
has to be split.

**Receives:** text, size, overlap, minimum length. **Gives back:** a list of
text pieces.

**Talks to:**

```mermaid
flowchart LR
    parsing[parsing.py chunk_blocks] --> ct[chunk_text.py chunking_text]
```

**Data:** none.

### For developers

`chunking_text(text, chunk_size, chunk_overlap, min_length=80)` collapses whitespace,
ends each piece at the last space before the size limit, starts the next piece about
`chunk_overlap` characters back (at a space), and drops pieces shorter than
`min_length` (`chunk_blocks` passes 1). Raises `ValueError` if the overlap isn't
smaller than the size.
