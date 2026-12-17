# Frontend: the `frontend/app/` folder

The files that make up the website itself: the chat screen, the page frame, the
styling and the connection to Supabase sign-in. The `/api` forwarder in the
`api/` subfolder has [its own page](app-api.md), and so do the Wiki tab's files in the
`wiki/` subfolder ([Frontend: the Wiki tab](wiki.md)).

[Back to start](../00-start-here.md) · [Glossary](../01-glossary.md) ·
[Frontend folder](frontend-root.md) · [/api forwarder](app-api.md) ·
[Wiki tab](wiki.md)

---

## page.js

**Location:** `frontend/app/page.js` (1,207 lines)

**In one sentence:** the whole interactive website: the sign-in form, the list of
chats, the conversation, uploads with their progress, sources, and the "Question for
you" box; with the wiki on, also the Chat/Wiki tabs and each document's wiki status
(the Wiki tab itself is in [`wiki/`](wiki.md)).

**Analogy:** the shop floor and the shop assistant together. It shows you
everything, takes your requests, carries them to the back office, and brings the
answers back to the counter.

**Why it exists:** without it there is nothing to see or click; the document
service would have no way to be used except by programmers sending raw requests.

**Receives:** your clicks and typing; files you pick; data from the document service
(chats, answers as they stream, upload progress); your session from Supabase.
**Gives back:** the screen you see; requests to `/api/...` and sign-in requests to
Supabase.

**Talks to:**

```mermaid
flowchart LR
    page[page.js] --> sc[supabase-client.js]
    sc --> auth[Supabase Auth]
    page --> wiki["wiki/WikiPanel.js, Markdown.js, status.js"]
    page -->|/api requests| route["api/[...path]/route.js"]
    route --> be[Document service]
    page -.->|wake-up ping| be
    layout[layout.js] -->|wraps| page
    css[globals.css] -->|styles| page
```

**Data it reads or changes:** no database or storage directly. It holds your chats
in the browser's memory while the page is open; the Supabase library keeps your
session in the browser's storage. Everything permanent goes through the document
service.

### For developers

The file has four React components and a set of helper functions.

| Part | What it does |
| --- | --- |
| `Home` (default export) | Reads the saved Supabase session, listens for sign-in changes, pings the backend to wake it, and shows `SignIn` or `ChatApp` |
| `SignIn` | The email and password form; calls `supabase.auth.signInWithPassword` |
| `ChatApp` | Everything after sign-in: chat list, conversation, uploads, sources |
| `wakeBackend` | `fetch(BACKEND_URL/api/health, {mode: "no-cors"})` at most every 20 s, because only browser requests wake a sleeping Render service |
| `isJson`, `backendIsStarting` | Detect the forwarder's `backend_starting` JSON 503 (or a raw non-JSON 502/503/504) |
| `fetchApiWhileWaking` | Retries a request every 5 s for up to 5 minutes while the backend is starting; retries network errors only for GETs |
| `readEventStream` | Reads a server-sent event stream and calls a handler per `event:`/`data:` block; ignores `:` keep-alive lines |
| `splitClarification` + `CLARIFICATION_LINE` | Splits a last line starting "Question for you:" off an answer |
| `STAGE_LABELS`, `failureMessage`, `getChatTitle` | Upload stage wording, error text, a 36-character chat title |
| `ChatApp` → `api` | Adds `Authorization: Bearer <token>` from `supabase.auth.getSession()`; signs you out on 401 or no session |
| `ChatApp` → `loadChats` / `loadLimits` | First load: `GET /api/chats` (creates one chat if you have none), `GET /api/limits` |
| `ChatApp` → `startNewChat`, `selectChat` | `POST /api/chats`; switching chats |
| `ChatApp` → `sendMessage`, `receiveStreamedAnswer`, `updateStreamingMessage` | `POST /api/chat` with `Accept: text/event-stream`; shows tokens as they arrive; swaps in the final answer and citations on `done`; removes an unfinished answer |
| `ChatApp` → `handleFileSelection`, `addUrl`, `queueDocuments`, `addDocument`, `updatePending`, `dismissPending` | Uploads and web pages, one at a time, with per-document stages from the backend's `stage` events |
| `ChatApp` → `removeDocument`, `confirmingRemoval` | Remove/Keep confirmation, then `DELETE /api/documents/{id}`; refreshes the wiki overview, since the document is taken out of the wiki in the background |
| `WikiStatus` | The wiki label next to a document ("Wiki: waiting", "Updating wiki: writing pages 3 of 6…", "In wiki", "Wiki: paused…", "Wiki update failed" with a **Retry** button), from `wikiJobLabel` in `wiki/status.js` |
| `ChatApp` → `panel`, `wikiView` | Which tab is open (`chat` or `wiki`) and where in the wiki the reader is; the **Chat**/**Wiki** tabs appear only when `limits.wikiEnabled` |
| `ChatApp` → `refreshWiki`, `wikiOverviews` | `GET /api/chats/{id}/wiki` (pages and jobs) per chat: on opening a chat, on opening the Wiki tab, after an upload whose `done` has `wiki_status`, after a removal, and every 10 s (`WIKI_POLL_MS`) while a job of the active chat is queued or running |
| `ChatApp` → `retryWiki` | `POST /api/documents/{id}/wiki/retry`, then a refresh |
| `ChatApp` → `openWikiPage` | Switches to the Wiki tab on a page (the **Open the wiki page** button of a wiki source) |

Important logic:

- **Sign-in state** has three values: `undefined` (still reading the saved session,
  shows "Loading..."), `null` (signed out) or a session. `ChatApp` is keyed by the
  user ID, so a different user gets a fresh screen.
- **Answers stream** into a placeholder message marked `streaming`. Only a `done`
  event keeps it; otherwise it is removed, matching the backend, which saves nothing
  for an unfinished answer.
- **Limits** start at 5 documents and 10 MB and are replaced by `/api/limits` once
  loaded. The browser refuses too many or too-large files before uploading; the
  server enforces the same limits again. The same request says whether the wiki is
  on (`wiki_enabled`); until it says yes, the website shows no wiki at all.
- **Answers are rendered as Markdown** (bold, lists, tables) by `wiki/Markdown.js`,
  which shows web links and images as plain text and never renders HTML. Your own
  questions stay plain text.
- **Sources** from the wiki (`citation.kind === "wiki"`) show "Wiki: *page title*",
  the documents behind the excerpt ("From plan.pdf p.4.") and an **Open the wiki
  page** button. Document sources look as before.
- `initializedRef` stops the first load running twice (React runs effects twice in
  development).

Surprising or fragile:

- It is one large file holding most components; changes anywhere touch it. (The
  Wiki tab was deliberately put in its own folder, `wiki/`.)
- Wiki polling stops while a job only waits for the daily AI allowance
  (`waiting_for_allowance` isn't counted as active); the label updates the next time
  the chat or the Wiki tab is opened.
- A question refused by the server (for example, rate-limited) stays on screen
  though it was never saved; it disappears after a reload.
- There is no button to delete a chat or rename it, although the backend can delete
  chats.
- The "Question for you:" pattern exists twice, here and in `Basic_Rag/citations.py`;
  the two must be kept in step.

---

## layout.js

**Location:** `frontend/app/layout.js` (18 lines)

**In one sentence:** the frame around every page: the page title "LLM WIKI", its
description for search engines and link previews, and the global styles.

**Analogy:** the picture frame and label around a painting.

**Why it exists:** Next.js requires a root layout; without it no page can be shown.
It also forces every page to be built fresh on each visit, which the security policy
needs.

**Receives:** the page to show. **Gives back:** the page inside an `<html>` frame.

**Talks to:**

```mermaid
flowchart LR
    layout[layout.js] --> css[globals.css]
    layout -->|wraps| page[page.js]
    mw[middleware.js] -.->|nonce for each page| layout
```

**Data:** none.

### For developers

- `export const dynamic = "force-dynamic"` makes every page render per request, so
  Next.js can attach the fresh CSP nonce from `middleware.js` to its own scripts; a
  pre-built static page could not carry it.
- `metadata` sets the `<title>` and description.
- `suppressHydrationWarning` on `<html>` silences mismatches some browser extensions
  cause by changing the page before React starts.

---

## globals.css

**Location:** `frontend/app/globals.css` (1,451 lines)

**In one sentence:** all the visual styling: colours, fonts, layout, the chat
bubbles, upload progress, sources, the sign-in card, and the Wiki tab.

**Analogy:** the decorator's plan for the shop: paint colours, signs and where the
furniture goes.

**Why it exists:** without it the site would be plain unstyled text.

**Receives / gives back:** nothing at run time; the browser applies it to the page.

**Talks to:**

```mermaid
flowchart LR
    css[globals.css] -->|loads fonts from| gf[Google Fonts]
    layout[layout.js] -->|imports| css
```

**Data:** none of yours. Loading the fonts makes your browser contact Google Fonts,
which sees your internet address.

### For developers

- Colour tokens are CSS variables on `:root` (`--ink`, `--muted`, `--green`,
  `--green-dark`, `--line`, `--paper`); there is no dark mode.
- Fonts DM Sans and Manrope are imported from `fonts.googleapis.com`, which the CSP
  in `middleware.js` allows.
- Below 600 px wide (`@media (max-width: 600px)`), the sidebar becomes a slide-in
  panel opened by the menu button, with a backdrop.
- Class names match those used in `page.js` (for example `uploaded-document`,
  `pending`, `failed`, `confirming`, `clarification`, `message-sources`) and in
  `wiki/` (`panel-tabs`, `wiki-panel`, `wiki-status`, `wiki-note`, `wiki-diff-line`,
  `wiki-conflict`, `message-markdown`).

---

## supabase-client.js

**Location:** `frontend/app/supabase-client.js` (8 lines)

**In one sentence:** creates the one connection the website uses to talk to Supabase
sign-in.

**Analogy:** the phone line from the reception desk to the security office.

**Why it exists:** without it there is no sign-in, no session and no token to send
to the document service.

**Receives:** two public settings, the Supabase address and the publishable key.
**Gives back:** a ready-to-use Supabase client, or nothing if the settings are
missing (the sign-in form then shows "Sign-in is not configured").

**Talks to:**

```mermaid
flowchart LR
    page[page.js] --> sc[supabase-client.js] --> auth[Supabase Auth]
```

**Data:** your session, which the Supabase library stores in the browser.

### For developers

- Uses `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`. Both
  are public by design and built into the page; the publishable key can only do what
  the Supabase project's own rules allow. It must never be the secret service key.
- `createClient` is called with default options, so the library stores the session
  and renews tokens itself. **Not certain:** the exact storage location and renewal
  timing are library defaults, not set in this code.
