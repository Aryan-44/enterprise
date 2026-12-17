"""Text from scanned PDF pages (pages that are only an image, with no text layer).

RapidOCR runs PaddleOCR's detection and recognition models on ONNX Runtime. The
engine is created for one document and freed afterwards, and pages are rendered
and read one at a time, so the extra memory is only held while a scanned PDF is
being read.
"""
import logging
import os
import time

import numpy as np

from . import config
from .errors import ApiError
from .metrics import memory_usage, release_memory

logger = logging.getLogger(__name__)

# 2x = 144 dpi: small print stays readable without large page images.
RENDER_SCALE = 2
# Recognised text below this confidence is usually noise from stains or pictures.
MIN_CONFIDENCE = 0.5

# The recognition model shipped with RapidOCR reads Chinese and English but often
# drops the spaces between English words ("MaintenanceReport"). The English model
# keeps them. RapidOCR does not ship it and its only source (modelscope.cn) proved
# unreliable, so a copy is kept in Basic_Rag/models/ (see the README there); the
# download is only a fallback if that file is missing.
ENGLISH_MODEL_URL = (
    "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv4/rec/en_PP-OCRv4_rec_mobile.onnx"
)
ENGLISH_MODEL_SHA256 = "e8770c967605983d1570cdf5352041dfb68fa0c21664f49f47b155abd3e0e318"
SHIPPED_ENGLISH_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "en_PP-OCRv4_rec_mobile.onnx")
DOWNLOADED_ENGLISH_MODEL = os.path.join(config.PROJECT_ROOT, "data", "models", "en_PP-OCRv4_rec_mobile.onnx")


def english_model_path():
    """The English recognition model's path, downloading it if it is not shipped,
    or None (the bundled model is used then). Never loads it into memory."""
    if os.path.exists(SHIPPED_ENGLISH_MODEL):
        return SHIPPED_ENGLISH_MODEL
    try:
        from rapidocr.utils.download_file import DownloadFile, DownloadFileInput

        DownloadFile.run(
            DownloadFileInput(
                file_url=ENGLISH_MODEL_URL,
                save_path=DOWNLOADED_ENGLISH_MODEL,
                logger=logger,
                sha256=ENGLISH_MODEL_SHA256,
                verbose=False,
            )
        )
        return DOWNLOADED_ENGLISH_MODEL
    except Exception:
        logger.warning("english ocr model unavailable, using the bundled one", exc_info=True)
        return None


def _engine():
    try:
        from rapidocr import LangRec, RapidOCR

        params = {
            "Global.log_level": "warning",
            # One thread: the instance has a fraction of one CPU, and memory matters more.
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            # Find text on the page scaled to 960 px; it is still read from the full
            # page. The default works on the full page and needed 370 MB for one dense
            # page, against 140 MB with these settings (measured on Linux).
            "Det.limit_type": "max",
            "Det.limit_side_len": 960,
            "Rec.rec_batch_num": 1,
            "Cls.cls_batch_num": 1,
        }
        model_path = english_model_path()
        if model_path:
            params.update({"Rec.lang_type": LangRec.EN, "Rec.model_path": model_path})
        return RapidOCR(params=params)
    except Exception as error:
        logger.exception("ocr engine failed to load")
        raise ApiError(503, "ocr_unavailable", "Scanned pages could not be read right now. Please try again later.") from error


def _lines(result, page_height):
    """Recognised text as lines in reading order, with their position on the page."""
    if result is None or result.txts is None:
        return []
    lines = []
    for text, box, score in zip(result.txts, result.boxes, result.scores):
        text = " ".join(str(text).split())
        if not text or score < MIN_CONFIDENCE:
            continue
        ys = [point[1] for point in box]
        xs = [point[0] for point in box]
        lines.append({
            "text": text,
            "top": min(ys) / RENDER_SCALE,
            "bottom": max(ys) / RENDER_SCALE,
            "left": min(xs),
        })
    # Top to bottom, then left to right for boxes on the same line.
    lines.sort(key=lambda line: (round(line["top"] / 4), line["left"]))
    return lines


def read_pages(path, page_numbers, progress=None):
    """{page number: [line, ...]} for the given 1-based pages of the PDF at path."""
    import pypdfium2

    started = time.perf_counter()
    engine = _engine()
    pdf = pypdfium2.PdfDocument(path)
    pages = {}
    try:
        for done, page_number in enumerate(page_numbers, start=1):
            page = pdf[page_number - 1]
            bitmap = page.render(scale=RENDER_SCALE)
            try:
                image = np.ascontiguousarray(bitmap.to_numpy()[:, :, :3])
                pages[page_number] = _lines(engine(image), page.get_height())
            except Exception:
                logger.warning("ocr failed on a page", extra={"page": page_number}, exc_info=True)
                pages[page_number] = []
            finally:
                bitmap.close()
                page.close()
            if progress:
                progress(done)
    finally:
        pdf.close()
        del engine
        release_memory()
    logger.info(
        "scanned pages read",
        extra={
            "pages": len(page_numbers),
            "lines": sum(len(lines) for lines in pages.values()),
            "duration_ms": round((time.perf_counter() - started) * 1000),
            **memory_usage(),
        },
    )
    return pages
