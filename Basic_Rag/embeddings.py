import logging
import time
from threading import Lock

import numpy as np
from tenacity import before_sleep_log, retry, stop_after_attempt, wait_exponential

from . import config
from .errors import ApiError
from .metrics import release_memory
from .parsing import embedding_text

MODEL_NAME = config.EMBEDDING_MODEL
EMBEDDING_DIMENSIONS = {"BAAI/bge-small-en-v1.5": 384, "BAAI/bge-base-en-v1.5": 768}.get(MODEL_NAME, 384)
logger = logging.getLogger(__name__)
_model = None
_model_lock = Lock()


# The first load downloads the model files, which can fail on a flaky network.
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, max=10),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
def _load_model():
    from fastembed import TextEmbedding

    started = time.perf_counter()
    model = TextEmbedding(
        model_name=MODEL_NAME,
        threads=1,
        providers=["CPUExecutionProvider"],
    )
    logger.info(
        "embedding model loaded",
        extra={"model": MODEL_NAME, "duration_ms": round((time.perf_counter() - started) * 1000)},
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
                    logger.exception("embedding model failed to load", extra={"model": MODEL_NAME})
                    raise ApiError(
                        503,
                        "embeddings_unavailable",
                        "The document search model could not be loaded. Please try again in a moment.",
                    ) from error
    return _model


def load_model():
    """Load the model now rather than on first use."""
    _get_model()


def unload_model():
    """Free the model's memory (it loads again on next use, in a few seconds)."""
    global _model
    with _model_lock:
        _model = None
    release_memory()


def is_loaded():
    return _model is not None


def get_embeddings(chunks):
    texts = [embedding_text(chunk) for chunk in chunks]
    return np.asarray(
        list(_get_model().embed(texts, batch_size=1)),
        dtype=np.float32,
    )


def question_embedding(question):
    return np.asarray(
        list(_get_model().query_embed(question)),
        dtype=np.float32,
    )
