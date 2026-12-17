# Model comparison (Phase 5, 2026-10-23)

Nothing was switched: the live site still uses `BAAI/bge-small-en-v1.5` for search
and `openai/gpt-oss-20b` for answers.

## Embedding models (search)

Retrieval-only evaluation on all 27 questions, same code and settings, each model in
its own local database (bge-base needs 768-dimension vectors instead of 384).

| | bge-small-en-v1.5 (current) | bge-base-en-v1.5 |
| --- | --- | --- |
| Retrieval hit rate | **1.000** (27/27) | 0.962 (missed one follow-up) |
| MRR | 0.753 | 0.755 |
| Follow-up hit rate | **1.0** | 0.5 |
| Model memory | **154 MB** | 335 MB |
| Embedding speed (per chunk, 1 thread) | **302 ms** | 989 ms |
| Question embedding | **23 ms** | 64 ms |
| First download | 67 MB | about 220 MB (88 s here) |

Memory was measured locally on Windows; Render's figures differ but the gap is the
same. The live backend idles at about 372 MB of its 512 MB, so bge-base's extra
~180 MB would leave no room and would likely crash the free instance.

bge-m3 was not tested: the embedding library (fastembed) does not offer it, and the
model is about 2 GB, four times the instance's memory.

**Recommendation: keep bge-small.** bge-base is no better on these documents and
needs a paid instance plus a re-index of every document.

## Answer models

13 questions, identical for both: the two follow-up conversations, the three
unanswerable questions, and the six answerable questions with the weakest retrieval
(`--only follow-ups,unanswerable --ids plan-traceability,plan-second-rater,
plan-sqs-cost,problem-supersede,cross-relate,plan-kafka-reason`).

| | gpt-oss-20b (current) | gpt-oss-120b |
| --- | --- | --- |
| Fully correct answers | 6/10 | 7/10 |
| Fact recall | 0.792 | 0.817 |
| Follow-up fact recall | 0.375 | 0.500 |
| Unanswerable questions declined | 2/3 | 2/3 |
| Answers citing the right page | 0.9 | 0.9 |
| Seconds per answer (incl. search) | **18.5** | 22.0 |
| Tokens per answer (prompt + completion) | 3,289 + 478 | 3,303 + 363 |
| Price (Groq, per million tokens in / out) | $0.075 / $0.30 | $0.15 / $0.60 |
| Cost per 1,000 answers on a paid plan | **$0.39** | $0.71 |
| Output speed (Groq's published figure) | **1,000 tokens/s** | 500 tokens/s |

Both models answered "Which database does the Pantheose app itself run on?" by
mistaking the fictional Project Ledgerline in the evaluation plan for Pantheose.
120b's extra correct answer was the Thinker Sandbox follow-up, which 20b got right
in an earlier run the same day, and 20b declined the database question earlier that
day too. With 13 questions, one answer either way is within run-to-run variation.

**Recommendation: keep gpt-oss-20b** for now. 120b is slightly better on this
sample but not clearly, costs about twice as much on a paid plan and is about 3.5 s
slower per answer. A full 27-question run on each (roughly 100,000 tokens per model)
would settle it.

On the free plan, each answer uses about 3,700 tokens, so a 200,000-token daily
allowance covers roughly 50 answers a day in total (evaluation runs included).

## Reproducing

```powershell
# Search, current model
$env:DATABASE_URL = "postgresql://postgres:localdev@127.0.0.1:54329/pan_rag"
.venv\Scripts\python.exe -m Basic_Rag.evaluate --retrieval-only --label bge-small

# Search, bge-base (a database whose chunks.embedding is vector(768))
$env:EMBEDDING_MODEL = "BAAI/bge-base-en-v1.5"
$env:DATABASE_URL = "postgresql://postgres:localdev@127.0.0.1:54329/pan_rag_base"
.venv\Scripts\python.exe -m Basic_Rag.evaluate --retrieval-only --label bge-base

# Answers (set LLM_MODEL to openai/gpt-oss-20b or openai/gpt-oss-120b)
.venv\Scripts\python.exe -m Basic_Rag.evaluate --only follow-ups,unanswerable --ids plan-traceability,plan-second-rater,plan-sqs-cost,problem-supersede,cross-relate,plan-kafka-reason --label answers
```
