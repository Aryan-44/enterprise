import os

from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))


def _int(name, default):
    value = os.getenv(name)
    return int(value) if value else default


def _float(name, default):
    value = os.getenv(name)
    return float(value) if value else default


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
# "production" turns off the interactive API docs. Render sets RENDER=true on its
# services, so the deployed backend counts as production without extra setup.
ENV = (os.getenv("ENV") or ("production" if os.getenv("RENDER") else "development")).lower()
# /api/health shows its details (each dependency, models, memory) only to requests
# that send this value in an X-Health-Token header. Unset = details are never shown.
HEALTH_CHECK_TOKEN = os.getenv("HEALTH_CHECK_TOKEN")

GROQ_API_KEY = os.getenv("GROQ_API_KEY") or os.getenv("groq_api_key")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-20b")
LLM_TIMEOUT_SECONDS = _float("LLM_TIMEOUT_SECONDS", 60)
LLM_MAX_RETRIES = _int("LLM_MAX_RETRIES", 3)
# gpt-oss models reason before answering, and the reasoning counts toward this limit.
LLM_MAX_COMPLETION_TOKENS = _int("LLM_MAX_COMPLETION_TOKENS", 8192)
LLM_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT")  # low, medium or high; unset = model default

DATABASE_URL = os.getenv("DATABASE_URL")
DATABASE_POOL_SIZE = _int("DATABASE_POOL_SIZE", 5)

# Without SUPABASE_URL, files are stored on local disk (for local development only:
# Render's disk is wiped whenever the service restarts).
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
STORAGE_BUCKET = os.getenv("STORAGE_BUCKET", "documents")
LOCAL_STORAGE_DIR = os.path.join(PROJECT_ROOT, "data", "uploads")

RAG_TOP_K = _int("RAG_TOP_K", 8)
RAG_MIN_SIMILARITY = _float("RAG_MIN_SIMILARITY", 0.25)
# Candidates taken from each of vector and keyword search before they are fused.
RAG_CANDIDATES = _int("RAG_CANDIDATES", 20)
# Each document in a chat gets at least this many of the top passages (fewer when
# a chat has many documents), so a small document is not crowded out by a large one.
RAG_MIN_PER_DOCUMENT = _int("RAG_MIN_PER_DOCUMENT", 2)
# Re-scores the fused candidates with a cross-encoder. Costs about 70 MB of memory
# and a few seconds per question on a small instance.
RERANK_ENABLED = os.getenv("RERANK_ENABLED", "false").lower() in {"1", "true", "yes"}
RERANK_CANDIDATES = _int("RERANK_CANDIDATES", 12)
RERANK_MODEL = os.getenv("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")
# For comparisons only: the database column holds 384-dimension vectors, so another
# model also needs a matching column and every document re-embedded.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")

# Uploads. Ingestion runs inside the request until it becomes a background job,
# so these keep a single upload within the frontend proxy's 5-minute limit on a
# small instance.
# Raising MAX_UPLOAD_MB above 10 needs the same value on the frontend service too
# (its proxy accepts request bodies up to that size).
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 10)
MAX_DOCUMENTS_PER_CHAT = _int("MAX_DOCUMENTS_PER_CHAT", 5)
MAX_PDF_PAGES = _int("MAX_PDF_PAGES", 60)
# Scanned pages are read with OCR, which is slow on a small instance (tens of
# seconds a page), so a PDF with more of them is refused with a clear reason.
MAX_OCR_PAGES = _int("MAX_OCR_PAGES", 10)
MAX_CHUNKS_PER_DOCUMENT = _int("MAX_CHUNKS_PER_DOCUMENT", 400)
MAX_DOCX_UNCOMPRESSED_BYTES = _int("MAX_DOCX_UNCOMPRESSED_BYTES", 50 * 1024 * 1024)

# Every request, signed in or not, per client address, checked before sign-in.
RATE_LIMIT_IP_PER_MINUTE = _int("RATE_LIMIT_IP_PER_MINUTE", 30)
# Shared with the frontend, which sends it with the browser's address so the backend
# can tell website visitors apart (they all arrive from the frontend server).
FRONTEND_PROXY_SECRET = os.getenv("FRONTEND_PROXY_SECRET")
# Per-user rate limits, counted in memory (one backend instance).
RATE_LIMIT_CHAT_PER_MINUTE = _int("RATE_LIMIT_CHAT_PER_MINUTE", 10)
RATE_LIMIT_CHAT_PER_DAY = _int("RATE_LIMIT_CHAT_PER_DAY", 200)
RATE_LIMIT_UPLOADS_PER_HOUR = _int("RATE_LIMIT_UPLOADS_PER_HOUR", 20)
RATE_LIMIT_UPLOADS_PER_DAY = _int("RATE_LIMIT_UPLOADS_PER_DAY", 50)

# LLM WIKI (docs/design/llm-wiki.md). Off = no wiki work is queued or run, and the
# site behaves exactly as before.
WIKI_ENABLED = os.getenv("WIKI_ENABLED", "false").lower() in {"1", "true", "yes"}
# The model that writes wiki pages; answers keep using LLM_MODEL. 120b was chosen after
# 20b abandoned too many updates in trials (eval/wiki-model-comparison.md).
WIKI_LLM_MODEL = os.getenv("WIKI_LLM_MODEL", "openai/gpt-oss-120b")
# Wiki work paces itself below the provider's per-minute limit (8,000 on Groq's free
# tier) so questions keep working while a document is added, and stops for the day
# after WIKI_DAILY_TOKEN_BUDGET tokens (the free tier allows 200,000 a day in total).
WIKI_TOKENS_PER_MINUTE = _int("WIKI_TOKENS_PER_MINUTE", 4000)
WIKI_DAILY_TOKEN_BUDGET = _int("WIKI_DAILY_TOKEN_BUDGET", 120000)
# The provider refuses outright one request bigger than this (Groq's free tier: its
# 8,000 tokens a minute), so the wiki keeps each request under it.
WIKI_REQUEST_TOKEN_LIMIT = _int("WIKI_REQUEST_TOKEN_LIMIT", 8000)
# Pages created or updated per document, besides its summary page.
WIKI_MAX_PAGES_PER_SOURCE = _int("WIKI_MAX_PAGES_PER_SOURCE", 6)
# A document is read in parts of about this many tokens.
WIKI_PART_TOKENS = _int("WIKI_PART_TOKENS", 3000)
# A job interrupted or failing this many times is marked failed.
WIKI_JOB_ATTEMPTS = _int("WIKI_JOB_ATTEMPTS", 3)
# Answering from the wiki: how pages are chosen ("model" reads the index, "search" uses
# only the wiki's search index), how many, how much of their text the model gets, and
# how many links it follows from them.
WIKI_PAGE_SELECTION = os.getenv("WIKI_PAGE_SELECTION", "model").lower()
WIKI_ANSWER_PAGES = _int("WIKI_ANSWER_PAGES", 4)
WIKI_CONTEXT_TOKENS = _int("WIKI_CONTEXT_TOKENS", 2500)
WIKI_LINK_HOPS = _int("WIKI_LINK_HOPS", 1)
# A page longer than this is split into sub-pages, so an update of it fits in one
# model call under the free tier's 8,000 tokens a minute.
WIKI_MAX_PAGE_WORDS = _int("WIKI_MAX_PAGE_WORDS", 1200)
# With more pages than this, the index becomes one index page per page type.
WIKI_INDEX_MAX_ENTRIES = _int("WIKI_INDEX_MAX_ENTRIES", 80)
