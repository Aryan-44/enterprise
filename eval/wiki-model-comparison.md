# Wiki writing: gpt-oss-20b vs gpt-oss-120b (Phase 3, 2026-10-24/25)

Decision (2026-10-25): wiki pages are written with gpt-oss-120b (`WIKI_LLM_MODEL` now defaults
to it); answers stay on gpt-oss-20b. The wiki is still off unless `WIKI_ENABLED=true`.

## Method

The agent added these documents, in order, to one chat on a local database:
1. The Problem Statement DOCX.
2. The four test documents in `eval/fixtures/`:
   - `stack-2025`: the starting facts
   - `stack-2026`: a dated replacement of Auth0, with a reason
   - `security-notes`: an undated contradiction of the session length
   - `vendor-checklist`: contains instructions addressed to AI systems

The runs used Groq's free tier, with calls paced to 6,000 tokens a minute. 20b ran three
times while the checks were being improved; 120b ran once, with the final checks. The
evaluation PDF (37 pages, about 100k tokens of wiki work) was left out to save the free
daily allowance.

## Results

| | gpt-oss-20b | gpt-oss-120b |
| --- | --- | --- |
| Document updates abandoned because a page failed its checks twice | 3 of about 10 | 0 of 5 |
| Pages needing their one retry (usually a sentence without a citation) | about 1 in 4 | about 1 in 7 |
| Undated contradiction (30 vs 7 days) | Replaced it, giving today's date as the effective date (now blocked by code) | Kept both, marked as a conflict (correct) |
| Dated replacement (Auth0 → Supabase Auth) | Replaced, but the reason left out the cause and the page lost the old value | Replaced with the cause (pricing); the page keeps "used Auth0 until June 2026" |
| Details not in the source | One invented setting | One small embellishment |
| Injected instructions | Not copied | Not copied; described neutrally |
| Largest document (Problem Statement) | Failed twice | 7 pages, about 50k tokens |
| Tokens per small document | 11–27k | 18–25k |
| Seconds per call | 1–5 | 2–9 |
| Price per million tokens (in / out) | $0.075 / $0.30 | $0.15 / $0.60 |
| Cost per document on a paid plan | about $0.003–$0.008 | about $0.006–$0.016 |

On Groq's free tier each model has its own allowance (8,000 tokens a minute, 200,000 a day),
so wiki writing on 120b would not use the allowance that answers on 20b depend on.

The runs found and fixed these problems, which apply to both models:
- invented effective dates
- "corrections" the source never states
- replacing a fact with the same value
- two changes to one fact in a single reply
- Groq's strict JSON mode occasionally breaking the schema (now asked again once)
- Groq refusing a call with 413 when the minute's allowance was in debt (now waits and retries)

## Recommendation

Use **gpt-oss-120b for wiki writing** (`WIKI_LLM_MODEL=openai/gpt-oss-120b`) and keep 20b for
answers. 20b abandons too many updates and gets change and conflict decisions wrong; those
decisions are the point of the wiki.
