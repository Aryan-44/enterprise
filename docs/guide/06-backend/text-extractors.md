# Backend: the `Basic_Rag/Text_extractors/` folder

Three small readers: one downloads web pages safely, two are simpler fallback
readers for PDFs and Word files.

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[reading documents](reading-documents.md) · [maintenance and CLI](maintenance-and-cli.md)

---

## url_to_text.py

**Location:** `Basic_Rag/Text_extractors/url_to_text.py` (199 lines)

**In one sentence:** downloads a web page you add, refusing any address inside a
private network, and pulls out its headings, paragraphs, lists and tables.

**Analogy:** a courier who will deliver from any public shop but refuses to go into
the building's own back offices, even if a note on the shop door says "go round the
back".

**Why it exists:** adding web pages is a feature. Without these protections, a user
could make the server fetch internal addresses it can reach but the public can't, such
as cloud settings pages or the server itself
([SSRF](../01-glossary.md#ssrf-server-side-request-forgery)).

**Receives:** a web address. **Gives back:** a list of blocks (headings,
paragraphs, tables), or an error with a reason.

**Talks to:**

```mermaid
flowchart LR
    api[api.py add_url] --> url[url_to_text.py]
    url --> web([The web page])
    url --> parsing[parsing.py table_to_markdown]
    cip[client_ip.py] -->|is_public_address| url
```

**Data:** none stored (the page text is saved later by `rag.py`).

### For developers

| Part | What it does |
| --- | --- |
| `is_public_address(address)` | True only for globally routable, non-multicast addresses (IPv4-mapped IPv6 unwrapped); used for SSRF checks and by `client_ip.py` |
| `BlockedAddressError` | Raised with "URLs that point to private or internal addresses are not allowed." |
| `_PublicOnlyConnectionMixin._new_conn` | For **every** connection, including each redirect: resolves the host once, refuses if **any** address is internal, then connects only to those checked addresses (so the DNS answer can't change in between), trying IPv4 first |
| `_public_session()` | A requests session with that adapter, proxy settings ignored, at most 5 redirects |
| `url_to_blocks(url)` | http/https only; 5 s connect and 20 s read timeouts; HTML or plain text only; reads with `read1` so a 60-second total limit holds even for a server sending a byte at a time; 10 MB limit after decompression; errors become readable messages |
| `html_to_blocks(html)` | BeautifulSoup: drops scripts, styles, nav, header, footer, aside and forms; keeps headings, paragraphs, list items and tables in order; falls back to the visible text when a page has little structure |

Fragile: the 10 MB message is fixed text ("Web pages must be 10 MB or smaller") even
if `MAX_PAGE_SIZE` were changed. Pages that build their text with JavaScript after
loading come back nearly empty, because no browser runs here.

---

## document_to_text.py

**Location:** `Basic_Rag/Text_extractors/document_to_text.py` (26 lines)

**In one sentence:** a simpler PDF reader that extracts plain text page by page,
used only when the main PDF reader fails.

**Analogy:** a spare key: not as good, but it gets you in.

**Why it exists:** some unusual PDFs crash the detailed reader (`parse_pdf`); this
still gets their text, without headings or tables.

**Receives:** a PDF path. **Gives back:** `[{page_number, text}]`.

**Talks to:**

```mermaid
flowchart LR
    main[main.py load_blocks] -->|fallback| d2t[document_to_text.py] --> pypdf[pypdf]
```

**Data:** none.

`document_into_text` uses pypdf, drops lines repeated on half or more of the pages
(with 3+ pages) and "Page N" lines.

---

## docx_to_text.py

**Location:** `Basic_Rag/Text_extractors/docx_to_text.py` (6 lines)

**In one sentence:** a simpler Word reader that returns the whole text as one page,
used only when the main Word reader fails.

**Analogy:** photocopying the whole document instead of indexing it.

**Why it exists:** the same reason as above, for Word files.

**Receives:** a DOCX path. **Gives back:** `[{page_number: 1, text}]` or `[]`.

**Talks to:**

```mermaid
flowchart LR
    main[main.py load_blocks] -->|fallback| x2t[docx_to_text.py] --> d2[docx2txt]
```

**Data:** none.
