# Known gaps and risks

Things noticed while reading the code that are confusing, undocumented, fragile or
worth improving. Nothing here has been changed; this is a list for planning.

[Back to start](00-start-here.md) · [Glossary](01-glossary.md)

Each item says **what**, **why it matters** and **where**.

---

## Missing features

| What | Why it matters | Where |
| --- | --- | --- |
| No way to delete or rename a chat in the website | Chats and their messages can't be removed by users; the backend route `DELETE /api/chats/{id}` exists but is unused | `frontend/app/page.js` (no call); `Basic_Rag/api.py` `remove_chat` |
| No self-service password reset | Users depend on the administrator; the sign-in page says so | `page.js` `SignIn`; README "Sign-in" |
| Deleting a user account doesn't delete their data | Chats, documents and files stay in the database and storage with no owner able to see them | No link between Supabase Auth and the tables (`schema.sql`) |

## Correctness and data

| What | Why it matters | Where |
| --- | --- | --- |
| Chunks can span pages but are labelled with their first page | A citation can say "Page 1" for text on page 2 or 3, especially in documents without headings | `chunk_blocks` in `Basic_Rag/parsing.py` |
| Failed file deletions leave files behind | If storage deletion fails, the database rows are gone and the file stays forever (only logged) | `delete_files` in `Basic_Rag/rag.py` |
| `reindex.py` does not use OCR | Scanned documents fail to re-index (their old chunks are kept) | `Basic_Rag/reindex.py` calls `load_chunks(path)` |
| A refused question stays on screen | After a rate-limit or other error, the question bubble remains though it was never saved; it vanishes on reload | `sendMessage` in `page.js` |
| PDF headings are guessed from font size | PDFs whose headings are bold body-size text get no sections, so weaker search context and outlines | `parse_pdf` in `parsing.py` |
| Two-step questions | "Was it replaced, and by what?" can find the first record but not the one it points to | Noted in `eval/model-comparison.md`; search design in `rag.py` |
| A known hallucination trap | Both AI models answered "Which database does the Pantheose app run on?" from a fictional project in the sample document | `eval/model-comparison.md` |

## Reliability and performance

| What | Why it matters | Where |
| --- | --- | --- |
| Free plan cold starts | First visit after 15 idle minutes takes ~1 minute for the backend and longer for the first page | Render plan; handled by `page.js` and `route.js` |
| Tight memory (512 MB) | OCR peaks around 440–475 MB by the code comments' measurements; enabling reranking adds ~70 MB | `Basic_Rag/ocr.py`, `config.py` comments |
| One lock for all heavy work | While a scanned PDF is read (minutes), every question waits | `embedding_lock`, `ocr_reader` in `rag.py` |
| In-memory rate limits | Counts reset on every restart or sleep and wouldn't work across several instances | `Basic_Rag/rate_limit.py` |
| No timeout on the website's forwarder | A slow non-streamed backend reply relies on library defaults | `frontend/app/api/[...path]/route.js` |
| Groq free allowance | About 3,700 tokens per answer; a 200,000-token daily allowance (per model) covers roughly 50 answers a day including evaluation runs, fewer with wiki-first answers. The wiki writes with another model and so has its own allowance (see [The wiki](#the-wiki)) | `eval/model-comparison.md`; `evaluate.py` docstring |

## The wiki

| What | Why it matters | Where |
| --- | --- | --- |
| The free Groq tier's daily limit pauses wiki work | 200,000 tokens a day per model, and the wiki's own budget of 120,000: roughly one large or a few small documents a day. Beyond it, jobs show "paused" and are retried every 30 minutes until the allowance returns. A paid plan was recommended before real use, and **not decided** in the code | `WIKI_DAILY_TOKEN_BUDGET`, `Pacer` in `Basic_Rag/wiki/agent.py`; `docs/design/llm-wiki.md` decision 1 |
| Slow updates | Pacing at 4,000 tokens a minute means minutes per small document and 15–25 minutes for a long PDF | `WIKI_TOKENS_PER_MINUTE` |
| One worker for everyone | Jobs run one at a time across all users, so one long document delays every other chat's wiki | `WikiWorker` in `Basic_Rag/wiki/jobs.py` |
| Model cost | Wiki writing uses `gpt-oss-120b`, which costs twice as much per token as 20b on a paid plan (about $0.006–$0.016 per small document in trials) | `WIKI_LLM_MODEL`; `eval/wiki-model-comparison.md` |
| Wiki answers depend on page quality | Pages are written by an AI. If a page is wrong but looks complete, the answer can use it without falling back to the documents; wording can drift over many updates. Mitigations: every statement cited, checks, versions, the check report, and the fallback | `Basic_Rag/wiki/query.py`, `agent.py` |
| Wiki answers cost more tokens | Choosing pages is an extra AI call per question (about 2,500 tokens), and a fallback runs a second answer; `WIKI_PAGE_SELECTION=search` saves the first | `select_pages` in `query.py` |
| Re-reading documents breaks wiki citations | `reindex.py` replaces chunk numbers; wiki citations then point to missing passages. The check reports them, but nothing re-maps them | `Basic_Rag/reindex.py`; `missing_citation` in `wiki/lint.py` |
| Deleted documents live on in old versions | By design, earlier page versions keep quoting a deleted document until the chat is deleted | `wiki_page_versions`; design decision 3 |
| Whole documents go to the AI | With the wiki on, every added document is sent to Groq in full (in parts), not just 8 passages per question | `Basic_Rag/wiki/agent.py` |
| Polling stops while paused | A job waiting for the allowance isn't counted as active, so the website stops checking; its label updates only when the chat or Wiki tab is reopened | `ACTIVE_STATUSES` in `frontend/app/wiki/status.js` |
| "conflict_resolved" has no label | Changelog entries for settled conflicts show the raw event name, on the changelog page and in the Wiki tab | `EVENT_LABELS` in `wiki/format.py` and `WikiPanel.js` |
| Daily budget is approximate | Wiki tokens are counted per job by the time the job last started, so a long or resumed job's tokens may fall in or out of the 24-hour window as a block | `tokens_used_since` in `wiki/store.py` |
| Only suggestions for maintenance | Merging duplicate pages and removing unsupported facts are reported but never applied | `Basic_Rag/wiki/lint.py` |
| The design document differs in places | It lists a `GET …/wiki/status` route (not built; the website polls `GET …/wiki`), `POST …/wiki/lint` (built as `GET`), a `lint` job kind and a `lint_fix` changelog event (allowed by the schema, never used), a duplicate threshold of 0.90 (built: 0.92, plus a title check) and a "not found" wording naming the wiki (built: unchanged). Its *Built* notes cover the rest | `docs/design/llm-wiki.md` |

## Security

| What | Why it matters | Where |
| --- | --- | --- |
| Trust in Cloudflare headers | The visitor address comes from `CF-Connecting-IP`. If Render ever stopped routing through Cloudflare, clients could forge it to dodge rate limits | `Basic_Rag/client_ip.py` |
| Supabase settings outside the code | Whether public sign-ups are off, the session length and the bucket's privacy are dashboard settings the code can't show | Supabase dashboard; README |
| `'unsafe-inline'` styles in the policy | Allows inline styles (needed by React); scripts remain strictly controlled | `frontend/middleware.js` |
| Google Fonts | Every visit tells Google the visitor's address | `frontend/app/globals.css` |
| The backend URL must stay in the policy | Needed for the wake-up ping; removing it would break cold starts | `middleware.js`, `page.js` `wakeBackend` |

## Code structure and documentation

| What | Why it matters | Where |
| --- | --- | --- |
| The web service's loader lives in the old terminal-chat file | `rag.py` imports `main.py`, which also imports the Groq client and in-memory search | `Basic_Rag/main.py` |
| One 1,207-line page file | Most website changes touch the same file (the Wiki tab is in its own folder) | `frontend/app/page.js` |
| The "Question for you:" pattern exists in three places | They must stay identical | `prompt.py`, `citations.py`, `page.js` |
| Out-of-date comments and docs | `config.py` comments and the README say raising `MAX_UPLOAD_MB` above 10 needs the frontend too, and mention a 5-minute proxy limit; both applied to the old rewrite rule. **Not certain:** whether the current forwarder has any body-size limit | `config.py`, `README.md`, `route.js` |
| `_stream_ingest`'s description omits the `ocr` stage | Minor documentation drift | `Basic_Rag/api.py` |
| Unused code | `persistence.get_document` (tests only); the `page_height` argument in `ocr._lines` | `persistence.py`, `ocr.py` |
| The terminal chat reads only `groq_api_key` | Inconsistent with `config.py`, which also accepts `GROQ_API_KEY` | `main.py` |
| Deployment settings aren't in the repository | Build/start commands, Python version and plan live only in Render's dashboard | No `render.yaml` |
| Evaluation answers depend on hand-written expected facts | **Not certain** whether every expected fact was reviewed by a person | `eval/questions.json` |
