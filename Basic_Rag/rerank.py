import logging
import time
from threading import Lock

from tenacity import before_sleep_log, retry, stop_after_attempt, wait_exponential

from . import config
from .errors import ApiError

logger = logging.getLogger(__name__)
_model = None
_model_lock = Lock()


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, max=10),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
def _load_model():
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    started = time.perf_counter()
    model = TextCrossEncoder(config.RERANK_MODEL, threads=1)
    logger.info(
        "rerank model loaded",
        extra={"model": config.RERANK_MODEL, "duration_ms": round((time.perf_counter() - started) * 1000)},
    )
    return model


def _get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                try:
                    _model = _load_model()
                except Exception as error:
                    logger.exception("rerank model failed to load", extra={"model": config.RERANK_MODEL})
                    raise ApiError(
                        503,
                        "rerank_unavailable",
                        "The document search model could not be loaded. Please try again in a moment.",
                    ) from error
    return _model


def load_model():
    """Load the model now rather than on first use."""
    _get_model()


def is_loaded():
    return _model is not None


def score(query, texts):
    """Relevance of each text to the query; higher is more relevant (roughly, above 0 means relevant)."""
    return [float(value) for value in _get_model().rerank(query, texts, batch_size=4)]
