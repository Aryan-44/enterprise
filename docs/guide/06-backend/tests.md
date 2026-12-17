# The `tests/` folder

Automated checks that run the code and confirm it behaves as intended: 382 checks in
23 test files (7 of them for the wiki, and one for the evaluation), plus shared setup. A developer runs them with
`python -m pytest tests` (setup in the project `README.md`).

**Analogy for the whole folder:** a building inspector's checklist, run after every
change: does each door lock, does the fire alarm ring, does the lift stop at every
floor?

**Why it exists:** each change can break something far away. The tests catch that
before the change goes live. For example, they caught a bug where a slow website
could hold a download open far beyond the time limit.

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[evaluation](eval.md)

```mermaid
flowchart LR
    conf[conftest.py<br/>test database, fake sign-in] --> api[test_api.py]
    conf --> pers[test_persistence.py]
    conf --> auth[test_auth.py]
    sp[scanned_pdf.py] --> ocr[test_ocr.py]
    sp --> api
    api --> app[Basic_Rag/api.py and everything behind it]
    conf --> wiki[test_wiki_*.py]
    wiki --> wpkg[Basic_Rag/wiki/ with a scripted AI]
```

**Data:** database tests use a separate, throwaway test database
(`TEST_DATABASE_URL`) that is emptied between tests; files go to temporary folders.
No test touches Supabase, the live site or real user data. The AI is replaced by a
stand-in, except where noted; the wiki tests give it scripted replies (notes, plans,
pages and fact changes) so each decision can be tested exactly.

---

## Shared setup

### conftest.py

**In one sentence:** prepares every test run: points the code at the test database,
switches off Supabase Storage, and provides a fake sign-in system.

- `TEST_DATABASE_URL`: database tests are skipped when it isn't set
  (`requires_database`).
- `clean_database`: empties the tables before each database test (`TRUNCATE chats,
  messages, documents, chunks … CASCADE`, which also empties every wiki table, since
  they all refer to `chats`).
- `FakeJwksClient`, `signing_key`, `make_token`: a locally generated signing key
  stands in for Supabase's, so tests can create valid, expired or forged sign-in tokens.

### scanned_pdf.py

**In one sentence:** builds test PDFs: `scanned_pdf(pages)` makes pages that are only
pictures of text (no text layer), `text_pdf(lines)` makes an ordinary text page;
`INVOICE_PAGE` is sample text.

### \_\_init\_\_.py

Empty; marks `tests` as a package so tests can import `tests.conftest` and
`tests.scanned_pdf`.

---

## The test files

Each file checks one part of the backend. "DB" marks files that need the test
database.

| File | Checks | Main things it proves |
| --- | --- | --- |
| `test_api.py` (DB) | `api.py` end to end, with fake AI and fake embeddings | Upload → ask → delete; streaming answers and upload stages; health shows only the status; every route needs sign-in; users can't reach each other's data with guessed or real IDs; rate limits per user and per address (signed in and signed out, forged addresses); duplicate uploads; follow-up rewriting; keyword search finding exact terms; "not in documents" answers without calling the AI; clarifying questions; configurable limits; API docs off in production; scanned PDFs read with real OCR |
| `test_persistence.py` (DB) | `persistence.py` | Search only within the user's own chat; vector, keyword and section search; ownership of every query; document limit with locking; cascading deletes; outlines |
| `test_auth.py` | `auth.py` | Valid tokens accepted; expired, wrong-audience, wrong-issuer, wrong-role, forged-key and `none`-algorithm tokens refused |
| `test_chunking.py` | `parsing.py`, `chunk_text.py` | Chunk sizes and overlap; chunks never cross headings; tables split with headers; DOCX and PDF structure (with the sample PDF); every PDF page closed after reading; outlines |
| `test_ocr.py` | `ocr.py` with the real OCR engine | Scanned pages read with correct spacing; text pages left alone; too many scanned pages refused before any OCR; per-page progress; fallback model |
| `test_rag.py` | `rag.py` | Follow-up rewriting and its fallbacks; nothing found means no AI call; fusion; per-document balance; top-k; reranking on and off; record IDs and look-alike dashes; clarification flag |
| `test_prompt.py` | `prompt.py` | Rules in the system message; documents can't break out of their tagged sections; names escaped; clarification rules present |
| `test_citations.py` | `citations.py` | Fullwidth brackets fixed; citations in order without duplicates; unknown numbers ignored; "Question for you:" found only on the last line |
| `test_llm_errors.py` | `llm.py` | Each Groq failure maps to the right error code; empty or cut-off answers are errors |
| `test_rate_limit.py` | `rate_limit.py` | Limits, sliding windows, separate counts per key, longer windows |
| `test_client_ip.py` | `client_ip.py` | The real address is used on Render (Cloudflare header shapes recorded from the live service); forged headers ignored; website visitors trusted only with the secret |
| `test_url_fetching.py` | `url_to_text.py` against a real local web server | Redirects to internal addresses blocked before connecting; redirect loops; slow and trickling servers stopped; size limits; compressed pages and compression bombs |
| `test_url_validation.py` | `url_to_text.py` | Internal/public address rules; non-web addresses refused; HTML structure kept |
| `test_validation.py` | `validation.py` | Real file type checked; encrypted PDFs, page limit, macros and zip bombs refused; chunk limit |
| `test_storage.py` | `storage.py` | Local storage saves, reads and cleans up, and refuses paths outside its folder; Supabase's status-in-body quirk |
| `test_wiki_format.py` | `wiki/format.py` | Slugs; links must point to pages of this wiki (or ones created in the same update); web links, images, HTML and big headings rejected; code-written sections can't be written by the model; every paragraph, list item and table row cited; citations point to known chunks and survive a round trip through the model; word limit; facts need keys and sources; `[src: …]` labels; History, Conflicts and Sources rendered from facts; index grouping and splitting; changelog order; the Markdown export |
| `test_wiki_store.py` (DB) | `wiki/store.py` | Every version kept with its reason; updates based on an old version refused; removed pages keep their history and leave the index; links rebuilt; facts cite only this chat's chunks; superseded facts keep when, why and by what; disputes keep both; one current fact per key; one changelog entry and one job per document; another user can neither read nor change a wiki; deleting a chat deletes its wiki; row-level security on every wiki table |
| `test_wiki_agent.py` (DB) | `wiki/agent.py`, `wiki/jobs.py` | A document becomes a summary page, topic pages, an index and a changelog; a later document supersedes one fact and disputes another; undated contradictions can't be passed off as newer or corrected; same value = confirmation; invalid JSON asked again once; a failing page retried once, then the update abandoned with the wiki unchanged; re-running changes nothing; identical documents reuse notes; a document deleted mid-update writes nothing; injected text can't escape its block or reach a page; long pages split; jobs run in order per chat; waiting jobs hold back their chat; restarts recover jobs; daily budget and Groq's daily limit pause without counting an attempt; the pacer |
| `test_wiki_removal.py` (DB) | `agent.remove` | Deleting the newer document restores what it replaced and ends its conflicts; deleting the older one keeps the newer facts; pages built only from the deleted document removed without the AI; a rewrite still citing it fails and changes nothing; pages it created go with it; pages others added to are rewritten; re-running changes nothing; only documents the wiki used queue a removal |
| `test_wiki_answers.py` (DB) | `wiki/query.py` | With the wiki off, answers as before; wiki answers cite the page and the documents behind it; `NEED_SOURCES` falls back and is never shown; `both`; change questions get History and the changelog first; page choice falls back to search; choosing runs before the stream starts; never another user's wiki; the user's decisions in conflicts are passed on |
| `test_wiki_api.py` (DB) | The wiki routes in `api.py` | Sign-in required; empty wiki for a new chat; pages, versions and diffs; the export is one Markdown file of the current pages; unknown and other users' chats not found; uploads queue one job only with the wiki on; build queues missing documents once; only the owner can retry; deleting a document queues its removal for the owner only; the check is private; settling a conflict queues the choice and needs the wiki on |
| `test_wiki_maintenance.py` (DB) | `wiki/lint.py`, `agent.resolve` | Choosing a value settles the conflict and keeps the other in History; the same conflict on another page is settled too; a failed rewrite leaves it open; settled conflicts skipped; each kind of check finding with a suggestion; a healthy wiki reports nothing; only the user's own wiki; near-duplicates found by summaries |
| `test_evaluate.py` (one test needs the DB) | `evaluate.py` | Cost from the published prices; missed facts named; wiki citations scored through to their documents; summaries cover answer sources, scenarios and wiki cost; the scenarios run in order (with a stand-in AI) and clean up after themselves |

### For developers

- `test_api.py` replaces the embedding functions with deterministic fake vectors
  and the AI with `FakeLlm` (or variants), and sets the per-address limit very high
  except in the tests that check it.
- Real network is used only by `test_url_fetching.py` (a local server on
  127.0.0.1, which those tests treat as public) and, for the OCR fallback test, not at
  all (the model is shipped). `test_ocr.py` and the OCR tests in `test_api.py` take
  noticeably longer because they run real OCR.
- What the tests cannot check: the quality of real AI answers and real wiki pages.
  That is measured separately by the [evaluation](eval.md) (`--mode wiki`,
  `--scenarios`) and the model trials in `eval/wiki-model-comparison.md`.
