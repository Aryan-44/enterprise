# Backend: the `Basic_Rag/models/` folder

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[reading documents (ocr.py)](reading-documents.md#ocrpy) ·
[the AI models at Groq](#not-in-this-folder-the-ai-models-that-write-answers-and-wiki-pages)

---

## en_PP-OCRv4_rec_mobile.onnx (third-party file)

**Location:** `Basic_Rag/models/en_PP-OCRv4_rec_mobile.onnx` (7.6 MB)

**In one sentence:** a ready-made AI model that recognises English text in images,
used to read scanned PDF pages.

**Analogy:** a trained eye for printed English letters, bought in rather than built.

**Why it exists:** the text-recognition model that comes with the OCR library reads
Chinese and English but often drops the spaces between English words
("MaintenanceReport"). This English model keeps them. The library does not ship it
and its only download site was unreliable from the hosting network, so a copy is kept
in the repository.

**Receives / gives back:** loaded by `ocr.py` through RapidOCR; not opened directly.

**Talks to:**

```mermaid
flowchart LR
    ocr[ocr.py english_model_path] --> model[en_PP-OCRv4_rec_mobile.onnx]
```

**Data:** none of yours. It is PaddleOCR's PP-OCRv4 English recognition model,
converted to ONNX by the RapidOCR project, under the Apache License 2.0.

### For developers

`ocr.py` checks this file first. If it is missing, it downloads the same file (and
checks its SHA-256 fingerprint) into `data/models/`, and if that fails it falls back
to RapidOCR's bundled model.

---

## README.md (a file we wrote)

**Location:** `Basic_Rag/models/README.md` (14 lines)

Records where the model file came from: its source address, its SHA-256 fingerprint,
its licence (Apache 2.0, PaddleOCR and RapidOCR), why it is kept here, and what
happens if it is missing. It is documentation only; no code reads it.

---

## Not in this folder: the AI models that write answers and wiki pages

The models in this folder run **inside** the document service. The models that write
text run at Groq and are chosen by name in settings (`Basic_Rag/config.py`):

| Job | Model | Setting | Why |
| --- | --- | --- | --- |
| Answers, rewriting follow-ups, choosing wiki pages for an answer | `openai/gpt-oss-20b` | `LLM_MODEL` | Fast and cheap; compared in `eval/model-comparison.md` |
| Writing wiki pages (notes, plans, pages, removals, conflict decisions) | `openai/gpt-oss-120b` | `WIKI_LLM_MODEL` | In trials, 20b abandoned about 3 in 10 document updates and got change and conflict decisions wrong; 120b abandoned none (`eval/wiki-model-comparison.md`, chosen on 2026-10-25) |

On Groq's free tier each model has its own allowance (8,000 tokens a minute and
200,000 a day), so wiki writing doesn't use up the allowance answers depend on. On a
paid plan, 120b costs twice as much per token as 20b ($0.15 / $0.60 per million input /
output tokens, against $0.075 / $0.30, as recorded in `Basic_Rag/evaluate.py`). See
[Backend: the wiki, cost and limits](wiki.md#cost-and-limits).
