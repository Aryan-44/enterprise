# Start here

## What is LLM WIKI?

LLM WIKI is a private website where you **upload documents and ask questions about
them**. You get answers in plain sentences, with a list of the exact passages each
answer came from, so you can check it.

Think of it as a very fast research assistant who has read only the documents you
handed over. You ask "What was the budget?" and it answers "4,200 dollars, page 1",
instead of making you search through the files yourself.

When the administrator has switched the **wiki** on, each chat also gets its own
small [wiki](01-glossary.md#wiki): linked pages the AI writes from the chat's
documents, in the background, after each document is added. The wiki keeps track of
facts one by one. When a newer document changes a fact, the page keeps the old value
in a History table with the date, the source and the reason; when two documents
disagree and neither says which is right, the page shows a Conflict for you to settle.
Questions are then answered from the wiki first, and from the original passages when
the wiki isn't enough.

## Who is it for?

People who need answers from their own documents: reports, plans, policies, notes
or web pages. Accounts are created by the administrator; there is no public sign-up
page (`frontend/app/page.js`, the `SignIn` component, says so to the user).

## What can you do with it?

- **Sign in** with an email address and password.
- **Create chats.** Each chat is a separate conversation with its own set of documents.
- **Attach up to 5 documents per chat**: PDF files, Word files (DOCX), or web pages
  added by their address. Each file can be up to 10 MB. Both limits can be changed by
  the administrator.
- **Scanned PDFs work too.** Pages that are only pictures of text are read with
  text recognition (OCR, explained in the [glossary](01-glossary.md#ocr)).
- **Ask questions.** The answer appears word by word as it is written, followed by a
  "Sources" list. Click a source to see the passage it came from.
- **Get asked back.** If the documents do not contain the answer, or your question
  could mean several things, the assistant says so and asks you what you meant.
- **Remove a document** from a chat (the site asks you to confirm first).

With the wiki switched on, you can also:

- **Read the chat's wiki** in the **Wiki** tab: an index, one summary page per
  document, pages about the main topics, and a changelog. Each statement cites the
  document passage it comes from, such as `[src: plan.pdf p.4]`.
- **Follow each document's wiki status** next to its name ("Updating wiki: writing
  pages 3 of 6…", "In wiki", or "Wiki update failed" with a **Retry** button).
- **See what changed:** every page keeps its earlier versions, with the reason for each
  and the differences between them.
- **Settle conflicts:** when documents disagree, choose which value is correct (with an
  optional reason). Answers then use your choice.
- **Check the wiki** for broken links, unsupported facts, possible duplicates and open
  conflicts (it only reports; it changes nothing).
- **Export the wiki** as one Markdown file (**Export .md**).

Removing a document also takes it out of the wiki: facts only it supported are
removed, and facts it had replaced come back. See
[user journeys 10–13](03-user-journeys.md#10-the-wiki-update-after-adding-a-document).

## What it does not do

- It does not search the internet. It only uses the documents in the chat (and web
  pages you add yourself).
- It does not learn from your files. Your documents are used only to answer your
  questions; see the [FAQ](08-faq.md#does-the-ai-learn-from-my-files).
- It does not share your chats or documents with other users. Every user sees only
  their own (see [Security](02-architecture.md#security-in-plain-language)).

## The app in one picture

```mermaid
flowchart LR
    You([You, in a web browser]) -->|questions and files| Site[LLM WIKI website]
    Site -->|finds the right passages| Docs[(Your documents)]
    Site -->|asks for an answer written only from those passages| AI[AI writing service]
    AI -->|answer with source numbers| Site
    Site -->|answer and sources| You
```

The important idea is in the middle: before the AI writes anything, the app first
**finds the passages in your documents** that match your question, then gives the AI
**only those passages** and tells it to answer from them alone. This technique is
called RAG (see the [glossary](01-glossary.md#rag-retrieval-augmented-generation)).

With the wiki on, there is a second path, which runs in the background:

```mermaid
flowchart LR
    Doc[A document you add] -->|after it is saved| Worker[Wiki worker<br/>in the background]
    Worker -->|reads it in parts,<br/>writes pages| AI2[AI writing service<br/>larger model]
    Worker --> Wiki[(The chat's wiki pages)]
    Q([Your question]) --> Site[LLM WIKI website]
    Site -->|1. wiki pages first| Wiki
    Site -.->|2. if the wiki isn't enough| Docs[(Your documents)]
```

Answers say where they came from: the wiki, the documents, or both.

## How to read this guide

Every page explains things in plain language first. Technical detail follows under
a **For developers** heading, which you can skip if you do not write code. Words
with a special meaning are explained in the [glossary](01-glossary.md) the first
time they matter.

| Page | What it answers |
| --- | --- |
| [01 Glossary](01-glossary.md) | What does this word mean? |
| [02 Architecture](02-architecture.md) | What are the parts of the system and how do they fit together? How is it kept secure? What happens when something goes wrong? |
| [03 User journeys](03-user-journeys.md) | Step by step, what happens when you sign in, upload, ask a question, delete something, settle a wiki conflict or export the wiki? |
| [04 Data map](04-data-map.md) | Where is every piece of data kept, who can see it, and when is it deleted? |
| [05 Frontend](05-frontend/app.md) | What does each file of the website do? |
| [06 Backend](06-backend/web-server-and-requests.md) | What does each file of the server do? |
| [07 Configuration and deployment](07-configuration-and-deployment.md) | Which settings exist and how is the app put online? |
| [08 FAQ](08-faq.md) | Common questions in plain language |
| [09 Known gaps and risks](09-known-gaps-and-risks.md) | What is fragile, unclear or worth improving |

All the per-file pages:

- Frontend: [frontend folder](05-frontend/frontend-root.md) ·
  [frontend/app](05-frontend/app.md) · [frontend/app/api](05-frontend/app-api.md) ·
  [the Wiki tab](05-frontend/wiki.md)
- Backend: [web server and requests](06-backend/web-server-and-requests.md) ·
  [reading documents](06-backend/reading-documents.md) ·
  [search and answers](06-backend/search-and-answers.md) ·
  [the wiki](06-backend/wiki.md) ·
  [storing data](06-backend/storing-data.md) ·
  [maintenance and the command-line version](06-backend/maintenance-and-cli.md) ·
  [text extractors](06-backend/text-extractors.md) · [models folder](06-backend/models.md) ·
  [tests](06-backend/tests.md) · [evaluation](06-backend/eval.md)
- Configuration files at the top of the repository (`.env.example`, `.gitignore`,
  `README.md`) are covered in [07 Configuration and deployment](07-configuration-and-deployment.md).

Every statement in this guide is based on the code. File names are given so a
developer can check them; where the code does not make something clear, the guide
says **Not certain:** instead of guessing.

## For developers

- The repository has two applications: a **Next.js** website in `frontend/` and a
  **FastAPI** server in `Basic_Rag/`, plus automated tests in `tests/` and an
  evaluation set in `eval/`. The project `README.md` covers local setup commands.
- Live deployment: both run as web services on **Render**; data lives in
  **Supabase** (Postgres database, file storage, sign-in). Answers come from
  **Groq** (model `openai/gpt-oss-20b` by default, `LLM_MODEL` in
  `Basic_Rag/config.py`); wiki pages are written by `openai/gpt-oss-120b`
  (`WIKI_LLM_MODEL`).
- The wiki lives in `Basic_Rag/wiki/` (backend) and `frontend/app/wiki/` (Wiki tab).
  It is off unless `WIKI_ENABLED=true`; with it off, the app behaves as it did before
  the wiki. The design and its decisions are in `docs/design/llm-wiki.md`.
- Start with [02 Architecture](02-architecture.md), then the
  [user journeys](03-user-journeys.md), which name the functions involved at each step.
