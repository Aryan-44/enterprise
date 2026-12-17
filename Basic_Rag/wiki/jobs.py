"""The background worker that runs wiki jobs, one at a time.

Jobs live in the wiki_jobs table, so they survive restarts, deploys and the free
instance going to sleep: a job left running is queued again at startup. One worker
means one job at a time across all chats, which keeps wiki work inside the AI
provider's per-minute limit, and a chat's jobs run in the order they were queued.
"""
import logging
import threading

from .. import config
from ..errors import ApiError
from ..logging_setup import user_id_var
from . import store
from .agent import AgentFailed, AllowanceExhausted, Pacer, WikiAgent

logger = logging.getLogger(__name__)
IDLE_SECONDS = 30
FAILED = "The wiki update failed. Try again later."


def run_job(job, make_agent):
    """Run one claimed job and record how it ended."""
    def report(stage, **progress):
        # Tokens are saved as the job goes, so the daily budget counts a job in progress.
        store.update_job(job["id"], stage=stage, progress=progress, **_tokens(job, agent))

    agent = make_agent(report)
    token = user_id_var.set(str(job["user_id"]))
    try:
        if job["kind"] == "ingest":
            result = agent.ingest(job)
        elif job["kind"] == "remove":
            result = agent.remove(job)
        elif job["kind"] == "resolve":
            result = agent.resolve(job)
        else:
            raise AgentFailed(f"Wiki jobs of kind {job['kind']} are not available yet.")
        store.update_job(job["id"], status="done", stage=None, progress=result, **_tokens(job, agent))
        logger.info("wiki job done", extra={"job_id": str(job["id"]), **_tokens(job, agent)})
    except AllowanceExhausted:
        # Not the job's fault: it does not count as an attempt.
        store.update_job(job["id"], status="waiting_for_allowance", stage="waiting_for_allowance", **_tokens(job, agent))
        _uncount_attempt(job["id"])
        logger.warning("wiki job waiting for the daily token budget", extra={"job_id": str(job["id"])})
    except store.VersionConflict:
        store.update_job(job["id"], status="queued", stage=None, **_tokens(job, agent))
        logger.warning("wiki page changed during the job; it will run again", extra={"job_id": str(job["id"])})
    except AgentFailed as error:
        store.update_job(job["id"], status="failed", stage=None, error=str(error), **_tokens(job, agent))
        logger.warning("wiki job failed", extra={"job_id": str(job["id"]), "error": str(error)})
    except Exception as error:
        message = error.message if isinstance(error, ApiError) else FAILED
        if job["attempts"] >= config.WIKI_JOB_ATTEMPTS:
            store.update_job(job["id"], status="failed", stage=None, error=message, **_tokens(job, agent))
        else:
            store.update_job(job["id"], status="queued", stage=None, error=message, **_tokens(job, agent))
        logger.exception("wiki job stopped by an error", extra={"job_id": str(job["id"])})
    finally:
        user_id_var.reset(token)


def _tokens(job, agent):
    return {
        "tokens_prompt": job["tokens_prompt"] + agent.tokens["prompt"],
        "tokens_completion": job["tokens_completion"] + agent.tokens["completion"],
    }


def _uncount_attempt(job_id):
    from ..db import connection

    with connection() as conn:
        conn.execute("UPDATE wiki_jobs SET attempts = greatest(attempts - 1, 0) WHERE id = %s", (job_id,))


class WikiWorker:
    def __init__(self, llm, embed_texts, embed_query):
        self.llm = llm
        self.embed_texts = embed_texts
        self.embed_query = embed_query
        self.pacer = Pacer(
            config.WIKI_TOKENS_PER_MINUTE,
            config.WIKI_DAILY_TOKEN_BUDGET,
            used_today=lambda: store.tokens_used_since(24),
        )
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    def make_agent(self, report):
        return WikiAgent(self.llm, self.embed_texts, self.embed_query, self.pacer, report)

    def start(self):
        try:
            queued, failed = store.recover_jobs(config.WIKI_JOB_ATTEMPTS)
            if queued or failed:
                logger.info("wiki jobs recovered", extra={"queued": queued, "failed": failed})
        except ApiError:
            logger.error("could not recover wiki jobs; the worker will retry")
        self._thread = threading.Thread(target=self._run, name="wiki-worker", daemon=True)
        self._thread.start()

    def notify(self):
        """New work was queued: look for it now rather than at the next idle check."""
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                job = store.claim_next_job(config.WIKI_JOB_ATTEMPTS)
            except ApiError:
                job = None  # the database is unreachable; try again later
            if job is None:
                self._wake.wait(IDLE_SECONDS)
                self._wake.clear()
                continue
            run_job(job, self.make_agent)
