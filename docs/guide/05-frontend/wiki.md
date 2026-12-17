# Frontend: the Wiki tab (`frontend/app/wiki/`)

The files that show a chat's wiki in the website: its index, pages, page history,
changelog, conflicts, the "Check the wiki" report and the Markdown export, plus the
safe Markdown renderer that answers use too. How the wiki is written is explained in
[Backend: the wiki](../06-backend/wiki.md).

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[frontend/app](app.md) · [/api forwarder](app-api.md)

---

## What you see

When the server has the wiki switched on, each chat shows two tabs above the
conversation: **Chat** and **Wiki**. With the wiki off, there are no tabs and the
website looks exactly as before.

```mermaid
flowchart TB
    tabs["Chat | Wiki tabs (page.js)"] --> idx["Wiki index<br/>pages grouped: Sources, Concepts, Entities"]
    idx -->|click a title| pg["Page<br/>rendered Markdown, version, backlinks"]
    pg -->|History| hist["History<br/>versions with reasons, changes between versions"]
    idx -->|Changelog| cl["Changelog<br/>newest first"]
    idx -->|N conflicts| cf["Conflicts<br/>both values, choose the correct one"]
    idx -->|Check the wiki| chk["Wiki check report<br/>problems + suggested fixes"]
    idx -->|Export .md| dl[("Download<br/>chat-title-wiki.md")]
    pg -->|"[[link]] in the text"| pg
```

- **Index.** Every page with its one-line summary, grouped by type, with a
  "conflict" badge on pages that have one. Above it, a toolbar (**Check the wiki**,
  **Changelog**, **Export .md**, and **N conflicts** when there are any) and status
  notes: documents being added ("Updating the wiki: 1 document in progress"), paused
  work ("Paused: the AI service's daily limit is used up…"), a choice being applied,
  a deleted document being taken out (with **Retry** if that failed), documents that
  failed to be added, and documents not in the wiki yet, with an **Add to the wiki**
  button (chats from before the wiki).
- **Page.** The page's text with clickable `[[links]]` to other pages, its version
  and date, a **History** button and "Linked from:" the pages that link to it. A
  removed page says so and keeps its history.
- **History.** Every version with its date and reason ("Updated from stack-2026.docx");
  clicking one shows what changed from the version before, line by line (added lines
  green, removed red), computed on the server.
- **Changelog.** What each document addition, removal or conflict decision changed.
- **Conflicts.** Each disagreement with both values, their sources and the note on why
  it is unclear. Type an optional reason ("the policy changed in 2026") and click
  "*value* is correct"; the other value moves to the page's History as "Decided by
  you". Or leave it open.
- **Wiki check.** The report from `GET /wiki/lint`, grouped by kind (open conflicts,
  broken links, facts without a source, citations to missing passages, pages missing
  from the index, pages nothing links to, possible duplicates), each with a suggested
  fix. It changes nothing.
- **Export .md.** Downloads the whole wiki as one Markdown file (shown once the wiki
  has pages).

In the **Chat** tab, each attached document also shows its wiki status next to its
name ("Wiki: waiting", "Updating wiki: writing pages 3 of 6…", "In wiki", "Wiki: paused
until the daily AI limit resets", or "Wiki update failed" with a **Retry** button), and
a source from the wiki has an **Open the wiki page** button (see
[page.js](app.md#pagejs)).

---

## WikiPanel.js

**Location:** `frontend/app/wiki/WikiPanel.js` (609 lines)

**In one sentence:** everything inside the Wiki tab: the index, a page, its history,
the changelog, the conflicts with their choices, the check report and the export
button.

**Analogy:** the reading room of the library: the catalogue, the binders on the
shelves, the logbook of changes, and a desk where you can settle a dispute.

**Why it exists:** without it the wiki would be invisible; the backend only stores
it. It is a separate file so the already large `page.js` stays as it was.

**Receives:** from `page.js`: the `api` function (adds the sign-in token), the chat's ID
and documents, the chat's wiki overview (`GET /api/chats/{id}/wiki`), which view is
open, and callbacks to change the view or refresh. **Gives back:** the screen, and
requests to the wiki routes.

**Talks to:**

```mermaid
flowchart LR
    page[page.js] --> wp[WikiPanel.js]
    wp --> md[Markdown.js]
    wp --> st[status.js]
    wp -->|"/api/chats/{id}/wiki/..."| route["api/[...path]/route.js"] --> be[Document service]
```

**Data:** nothing permanent; it holds the page, history or report it loaded while it
is open. The overview is kept by `page.js`.

### For developers

| Part | What it does |
| --- | --- |
| `WikiPanel` (default export) | Shows "turned off" or "Loading the wiki...", then the view: `{kind: "index"}`, `{kind: "page" \| "history", slug}`, `{kind: "changelog" \| "conflicts" \| "lint"}`, with a "← Wiki index" button on every view but the index |
| `WikiIndex` | Groups the overview's pages (`GROUPS`), counts active, paused, failed and removal jobs, and calls `POST /api/chats/{id}/wiki/build` ("Add to the wiki"), `POST /api/documents/{id}/wiki/retry` (failed removals) and `GET /api/chats/{id}/wiki/export` (`exportWiki`: reads the file name from `Content-Disposition`, falling back to `wiki.md`, and downloads the response through a temporary object URL) |
| `useWikiData` | Loads one URL and ignores the answer if the view changed meanwhile |
| `WikiPage` | `GET …/wiki/pages/{slug}`; strips the title and summary lines (`pageBody`) and renders the rest with `Markdown` |
| `WikiHistory`, `DiffLine` | The version list; `GET …/versions/{v}?diff_from={v-1}` and colours each diff line |
| `WikiChangelog`, `EVENT_LABELS` | `GET …/wiki/changelog`; page names link to pages that still exist |
| `WikiConflicts`, `ConflictChoice` | Loads each page with conflicts, pairs disputed facts by `conflict_with`, and sends `POST …/wiki/conflicts/resolve` with `{keep, note}`; shows "Applying your choice…" while a `resolve` job runs |
| `WikiCheck`, `CHECK_LABELS` | `GET …/wiki/lint`; links each finding's pages; "Choose the correct values" opens Conflicts |
| `readJson` | Turns an error response into its `detail` message |

Surprising or fragile:

- `EVENT_LABELS` has no label for `conflict_resolved`, so those changelog entries show
  the raw event name.
- The export button appears only when the wiki has topic or summary pages; the server
  also refuses an empty export (`wiki_empty`).
- After a conflict choice, the page only updates when the overview is refreshed (the
  `onChanged` callback and `page.js`'s polling do that).

---

## Markdown.js

**Location:** `frontend/app/wiki/Markdown.js` (44 lines)

**In one sentence:** shows AI-written text (wiki pages and answers) as formatted
Markdown, safely: no HTML, no web links, no images, and `[[page]]` links that open
wiki pages.

**Analogy:** a typesetter who prints bold and tables properly but blacks out anything
that could be a hidden door: links to other buildings and pictures pulled from
outside.

**Why it exists:** before it, answers showed raw `**asterisks**`. And because pages and
answers come from documents that might contain injected text, a link or image could
otherwise make your browser contact an outside address.

**Receives:** the text, and optionally page titles and an `onOpenPage` callback.
**Gives back:** the formatted text.

**Talks to:**

```mermaid
flowchart LR
    page[page.js answers] --> md[Markdown.js]
    wp[WikiPanel.js pages] --> md
    md --> rm[react-markdown + remark-gfm]
```

**Data:** none.

### For developers

- Uses `react-markdown` with `remark-gfm` (tables, lists) and `skipHtml`, so raw HTML
  is dropped rather than rendered.
- `[[slug]]` is rewritten to a link to `#wiki/<slug>` with the page's title as its
  text; the `a` renderer turns those into buttons calling `onOpenPage`, and any other
  link into plain text. Images become their alt text.
- Answers use it without `onOpenPage`, so `[[links]]` in answers show as plain text.

---

## status.js

**Location:** `frontend/app/wiki/status.js` (50 lines)

**In one sentence:** turns wiki job states into the short labels shown next to each
document and in the Wiki tab.

**Analogy:** the departures board that turns the airline's codes into "Boarding" or
"Delayed".

**Why it exists:** `page.js` and `WikiPanel.js` both need the same wording.

**Receives:** jobs from the wiki overview. **Gives back:** labels and helpers.

**Talks to:**

```mermaid
flowchart LR
    page[page.js] --> st[status.js]
    wp[WikiPanel.js] --> st
```

**Data:** none.

### For developers

| Part | What it does |
| --- | --- |
| `ACTIVE_STATUSES` | `queued` and `running`: the states that keep `page.js` polling |
| `ingestJobsByDocument` | The latest `ingest` job per document ID |
| `hasActiveJobs` | Whether any job of the chat is queued or running |
| `wikiJobLabel` | `queued` → "Wiki: waiting"; `running` → "Updating wiki: reading / planning pages / writing pages / saving" with "N of M" from the job's progress; `waiting_for_allowance` → "Wiki: paused until the daily AI limit resets"; `done` → "In wiki"; `failed` → "Wiki update failed" |
| `formatDate` | A short local date |

Note: a job in `waiting_for_allowance` does not count as active, so polling stops
while it waits; the status updates the next time the chat or the Wiki tab is opened.
