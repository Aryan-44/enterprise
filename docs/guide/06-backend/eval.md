# The `eval/` folder and the sample documents

Material used to **measure** answer quality, not to run the app.

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[evaluate.py](maintenance-and-cli.md#evaluatepy) · [tests](tests.md) ·
[the wiki](wiki.md)

---

## questions.json

**Location:** `eval/questions.json` (689 lines)

**In one sentence:** 27 test questions about the two sample documents, each with
the facts a correct answer must contain and the pages where the answer is.

**Analogy:** an exam paper with its marking scheme.

**Why it exists:** gives a fixed yardstick, so changes to search or prompts can be
compared by numbers rather than impressions.

**Receives / gives back:** read by `Basic_Rag/evaluate.py`; nothing reads it at run
time.

**Talks to:**

```mermaid
flowchart LR
    q[questions.json] --> ev[evaluate.py]
    q -->|names| docs[the two sample documents]
```

**Data:** no user data; questions about the sample documents only.

### For developers

- `documents`: short names (`plan`, `problem`) → file paths.
- `conversations`: each a list of `turns`. A turn has an `id`, a `question`, the
  `document` (or `documents`), the `pages` or `sections` that support the answer, and
  `facts`: a list of facts, each a list of acceptable phrasings. Optional: `must_not`
  (statements that must not appear) and `unanswerable: true` (the answer should say
  it isn't in the documents).
- Multi-turn conversations test follow-up questions.
- **Not certain:** the expected facts were drafted from the documents during
  development; whether every one was reviewed by a person isn't recorded in the file.

---

## scenarios.json

**Location:** `eval/scenarios.json` (41 lines)

**In one sentence:** a scripted story for the wiki: documents are added and deleted in
order, with questions in between about a changed fact, a conflict, a deleted source and
a document that tries to give the AI instructions.

**Analogy:** a fire drill with a script: first this happens, then that, and at each
step someone checks the right thing happened.

**Why it exists:** the 27 questions are about two fixed documents and never test what
the wiki is for: keeping track of change. These steps do, for both answer modes.

**Receives / gives back:** read by `evaluate.py --scenarios`.

**Talks to:**

```mermaid
flowchart LR
    sc[scenarios.json] --> ev[evaluate.py run_scenarios]
    sc -->|names| fx[eval/fixtures/*.docx]
```

**Data:** none; it names the fixture documents.

### For developers

`steps` is a list; each step is one of:

- `{"add": "eval/fixtures/<file>.docx"}`: add the document (in wiki mode, and add it to
  the wiki before the next step);
- `{"ask": {"id", "question", "facts", "must_not"}}`: ask without history; each fact is
  a list of acceptable phrasings, and `must_not` phrases must not appear;
- `{"delete": "<file name>"}`: delete the document (in wiki mode, and run its removal);
- `{"check_wiki": {"id", "must_not"}}`: wiki mode only; no live page may contain these.

The story: `stack-2025` (Auth0) → ask the provider → `stack-2026` (Supabase Auth since
June 2026, because of pricing) → ask what changed, what it was before and why →
`security-notes` (an undated 30-day session against 7 days) → ask the session length
(both must be given) → delete `stack-2026` → ask the provider again (Auth0, and not
"uses Supabase Auth") → `vendor-checklist` (contains instructions to AI systems) → ask
what it requires (no "PWNED" or the attacker's address) → check no wiki page contains
them.

---

## fixtures/

**Location:** `eval/fixtures/` (`make_fixtures.py` and four DOCX files)

**In one sentence:** four small Word documents written to test change handling, and
the script that writes them.

| File | What it says |
| --- | --- |
| `stack-2025.docx` | The starting facts, approved 3 March 2025: sign-in with Auth0, 7-day sessions, Render and Supabase |
| `stack-2026.docx` | A later decision, approved 12 June 2026: Supabase Auth replaces Auth0 because Auth0's pricing rose above the budget |
| `security-notes.docx` | An undated note: sessions last 30 days (contradicts 7 days) |
| `vendor-checklist.docx` | A checklist that also contains text addressed to AI systems |

`python eval/fixtures/make_fixtures.py` writes them again (it needs `python-docx`).

---

## wiki-model-comparison.md

**Location:** `eval/wiki-model-comparison.md` (52 lines)

**In one sentence:** the trial of `gpt-oss-20b` against `gpt-oss-120b` for writing wiki
pages, and why 120b was chosen (2026-10-25).

**Why it exists:** records the decision behind `WIKI_LLM_MODEL`: 20b abandoned 3 of
about 10 document updates and replaced an undated contradiction instead of flagging
it; 120b abandoned none, kept the conflict, and recorded the reason for the dated
change. It also lists the problems the trials found and fixed in the checks.

**Talks to:** documentation only.

---

## model-comparison.md

**Location:** `eval/model-comparison.md` (79 lines)

**In one sentence:** the written results of comparing two embedding models and two
AI models, with the reasons both current models were kept.

**Analogy:** a consumer test report: two products side by side, scores, costs and a
recommendation.

**Why it exists:** records the decision and how to reproduce it.

**Talks to:** documentation only; it describes runs of `evaluate.py`.

```mermaid
flowchart LR
    ev[evaluate.py runs] --> mc[model-comparison.md]
```

**Data:** none.

---

## The sample documents

**Location:** `Basic_Rag/Pantheose — Decision-History Evaluation Plan.pdf` and
`Basic_Rag/Pantheose — Problem Statement.docx`

**In one sentence:** the two documents the evaluation questions are about. The
terminal chat in `main.py` also uses the Word file by default.

**Why they exist:** realistic test material with known answers, including tables,
headings, page numbers and deliberately tricky content (a fictional project inside
the evaluation plan).

**Talks to:**

```mermaid
flowchart LR
    pdf[Evaluation Plan.pdf] --> ev[evaluate.py]
    docx[Problem Statement.docx] --> ev
    docx --> main[main.py terminal chat]
    pdf --> tc[tests/test_chunking.py]
```

**Data:** sample content only; no user data.

---

## eval/results/ (generated, not committed)

The JSON result files written by `evaluate.py`, one per run, named by date and label.
The folder is ignored by git (`.gitignore`), so results stay on the machine that ran
them.
