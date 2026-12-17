import logging
import os
import time
from urllib.parse import quote

import requests
from tenacity import before_sleep_log, retry, retry_if_exception, stop_after_attempt, wait_exponential

from . import config
from .errors import ApiError

logger = logging.getLogger(__name__)
STORAGE_UNAVAILABLE = "File storage is not reachable right now. Please try again in a moment."
REQUEST_TIMEOUT = (5, 60)
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
}


def _effective_status(response):
    # Supabase Storage often answers HTTP 400 with the real status in the body,
    # e.g. {"statusCode": "409", "error": "Duplicate"} or "404" for a missing object.
    if response.status_code == 400:
        try:
            return int(response.json().get("statusCode"))
        except (ValueError, TypeError, AttributeError):
            pass
    return response.status_code


def _is_retryable(error):
    if isinstance(error, (requests.ConnectionError, requests.Timeout)):
        return True
    response = getattr(error, "response", None)
    return response is not None and (_effective_status(response) == 429 or _effective_status(response) >= 500)


_retry = retry(
    retry=retry_if_exception(_is_retryable),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, max=4),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)


class SupabaseStorage:
    name = "supabase"

    def __init__(self, url, key, bucket):
        self.base_url = f"{url}/storage/v1"
        self.bucket = bucket
        self.headers = {"apikey": key}
        # Legacy service_role keys are JWTs and go in Authorization as well; the
        # newer sb_secret_ keys are accepted in the apikey header only.
        if key.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {key}"

    def _object_url(self, path):
        return f"{self.base_url}/object/{self.bucket}/{quote(path)}"

    @_retry
    def _request(self, method, url, accept_status=(), **kwargs):
        headers = {**self.headers, **kwargs.pop("headers", {})}
        response = requests.request(method, url, headers=headers, timeout=REQUEST_TIMEOUT, **kwargs)
        if response.ok or _effective_status(response) in accept_status:
            return response
        response.raise_for_status()
        return response

    def _call(self, action, method, url, **kwargs):
        started = time.perf_counter()
        try:
            response = self._request(method, url, **kwargs)
        except requests.RequestException as error:
            response = getattr(error, "response", None)
            status = _effective_status(response) if response is not None else None
            body = getattr(response, "text", "")[:300]
            logger.error("storage request failed", extra={"action": action, "status_code": status, "body": body})
            raise ApiError(503, "storage_unavailable", STORAGE_UNAVAILABLE) from error
        logger.info(
            "storage request",
            extra={"action": action, "duration_ms": round((time.perf_counter() - started) * 1000)},
        )
        return response

    def upload(self, path, data, content_type):
        self._call(
            "upload",
            "POST",
            self._object_url(path),
            data=data,
            headers={"Content-Type": content_type, "x-upsert": "false"},
            # Paths contain a fresh document ID, so "already exists" can only mean
            # an earlier attempt of this same upload succeeded before a retry.
            accept_status=(409,),
        )

    def download(self, path):
        return self._call("download", "GET", self._object_url(path)).content

    def delete(self, paths):
        if paths:
            self._call("delete", "DELETE", f"{self.base_url}/object/{self.bucket}", json={"prefixes": list(paths)})

    def check(self):
        try:
            self._request("GET", f"{self.base_url}/bucket/{self.bucket}")
            return {"status": "ok", "backend": self.name, "bucket": self.bucket}
        except requests.RequestException as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            return {"status": "error", "backend": self.name, "bucket": self.bucket, "error": f"HTTP {status}" if status else type(error).__name__}


class LocalStorage:
    name = "local"

    def __init__(self, root):
        self.root = root

    def _path(self, path):
        full_path = os.path.abspath(os.path.join(self.root, path))
        if not full_path.startswith(os.path.abspath(self.root) + os.sep):
            raise ValueError("Invalid storage path.")
        return full_path

    def upload(self, path, data, content_type):
        full_path = self._path(path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "xb") as stored_file:
            stored_file.write(data)

    def download(self, path):
        with open(self._path(path), "rb") as stored_file:
            return stored_file.read()

    def delete(self, paths):
        for path in paths:
            full_path = self._path(path)
            if os.path.exists(full_path):
                os.remove(full_path)
            folder = os.path.dirname(full_path)
            if folder != os.path.abspath(self.root) and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)

    def check(self):
        return {"status": "ok", "backend": self.name, "warning": "Files are stored on local disk."}


def create_storage():
    if config.SUPABASE_URL and config.SUPABASE_SERVICE_ROLE_KEY:
        return SupabaseStorage(config.SUPABASE_URL, config.SUPABASE_SERVICE_ROLE_KEY, config.STORAGE_BUCKET)
    logger.warning("SUPABASE_URL is not set; storing files on local disk")
    return LocalStorage(config.LOCAL_STORAGE_DIR)
