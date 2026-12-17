import json

import pytest
import requests

from Basic_Rag.storage import LocalStorage, _effective_status


def response(status_code, body):
    result = requests.Response()
    result.status_code = status_code
    result._content = json.dumps(body).encode() if isinstance(body, dict) else body.encode()
    return result


@pytest.mark.parametrize(
    "status_code, body, expected",
    [
        (400, {"statusCode": "409", "error": "Duplicate"}, 409),
        (400, {"statusCode": "404", "error": "not_found"}, 404),
        (400, {"error": "Bad request"}, 400),
        (400, "not json", 400),
        (409, {"error": "Duplicate"}, 409),
        (500, {"statusCode": "500"}, 500),
    ],
)
def test_effective_status_reads_supabase_error_bodies(status_code, body, expected):
    assert _effective_status(response(status_code, body)) == expected


def test_local_storage_round_trip_and_cleanup(tmp_path):
    storage = LocalStorage(str(tmp_path))
    storage.upload("chat/doc.txt", b"hello", "text/plain")
    assert storage.download("chat/doc.txt") == b"hello"
    storage.delete(["chat/doc.txt"])
    assert not (tmp_path / "chat").exists()


def test_local_storage_rejects_paths_outside_its_folder(tmp_path):
    with pytest.raises(ValueError):
        LocalStorage(str(tmp_path)).upload("../escape.txt", b"x", "text/plain")
