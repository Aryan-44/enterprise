from types import SimpleNamespace

import groq
import httpx
import pytest

from Basic_Rag.errors import ApiError
from Basic_Rag.llm import LlmClient, RequestTooLarge

REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def status_error(error_class, status_code):
    return error_class("error", response=httpx.Response(status_code, request=REQUEST), body=None)


class FakeCompletions:
    def __init__(self, result):
        self.result = result

    def create(self, **kwargs):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def client_returning(result):
    return LlmClient(client=SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(result))))


def completion(content, finish_reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
        usage=None,
    )


@pytest.mark.parametrize(
    "error, status_code, error_code",
    [
        (status_error(groq.RateLimitError, 429), 429, "llm_rate_limited"),
        (groq.RateLimitError(
            "Rate limit reached on tokens per day (TPD): Limit 200000, Used 197591",
            response=httpx.Response(429, request=REQUEST), body=None,
        ), 429, "llm_daily_limit"),
        # A request over the per-minute token limit is refused with 413 instead.
        (groq.APIStatusError(
            "Request too large on tokens per minute (TPM)",
            response=httpx.Response(413, request=REQUEST),
            body={"error": {"code": "rate_limit_exceeded"}},
        ), 429, "llm_rate_limited"),
        (status_error(groq.APIStatusError, 413), 502, "llm_error"),
        # Strict structured outputs can still fail the provider's own schema check.
        (groq.BadRequestError(
            "Failed to validate JSON", response=httpx.Response(400, request=REQUEST),
            body={"error": {"code": "json_validate_failed"}},
        ), 502, "llm_invalid_json"),
        (status_error(groq.AuthenticationError, 401), 503, "llm_not_configured"),
        (status_error(groq.InternalServerError, 500), 502, "llm_error"),
        (groq.APITimeoutError(request=REQUEST), 504, "llm_timeout"),
        (groq.APIConnectionError(request=REQUEST), 503, "llm_unavailable"),
    ],
)
def test_provider_errors_become_clear_api_errors(error, status_code, error_code):
    with pytest.raises(ApiError) as raised:
        client_returning(error).complete([{"role": "user", "content": "prompt"}])
    assert raised.value.status_code == status_code
    assert raised.value.error_code == error_code
    assert raised.value.message


def test_a_request_too_large_is_told_apart_from_a_busy_minute():
    too_large = groq.APIStatusError(
        "Request too large on tokens per minute (TPM): Limit 8000, Requested 10925",
        response=httpx.Response(413, request=REQUEST),
        body={"error": {"code": "rate_limit_exceeded"}},
    )
    with pytest.raises(RequestTooLarge):
        client_returning(too_large).complete([{"role": "user", "content": "prompt"}])
    with pytest.raises(ApiError) as busy:
        client_returning(status_error(groq.RateLimitError, 429)).complete([{"role": "user", "content": "prompt"}])
    assert not isinstance(busy.value, RequestTooLarge)


def test_empty_answer_is_an_error():
    with pytest.raises(ApiError) as raised:
        client_returning(completion("   ")).complete([{"role": "user", "content": "prompt"}])
    assert raised.value.error_code == "llm_empty_answer"


def test_running_out_of_output_tokens_is_explained():
    with pytest.raises(ApiError) as raised:
        client_returning(completion("", finish_reason="length")).complete([{"role": "user", "content": "prompt"}])
    assert raised.value.error_code == "llm_output_limit"


def test_answer_is_stripped():
    assert client_returning(completion("  An answer.  ")).complete([{"role": "user", "content": "prompt"}]) == "An answer."


def test_missing_api_key_is_reported():
    client = LlmClient(api_key="")
    client._client = None
    with pytest.raises(ApiError) as raised:
        client.complete([{"role": "user", "content": "prompt"}])
    assert raised.value.error_code == "llm_not_configured"
    assert client.check()["status"] == "error"



def stream_chunk(content=None, reasoning=None, finish_reason=None):
    delta = SimpleNamespace(content=content, reasoning=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], x_groq=None, usage=None)


class StreamingCompletions:
    def __init__(self, chunks, error=None):
        self.chunks, self.error = chunks, error

    def create(self, **kwargs):
        assert kwargs["stream"] is True

        def generate():
            yield from self.chunks
            if self.error:
                raise self.error

        return generate()


def streaming_client(chunks, error=None):
    return LlmClient(client=SimpleNamespace(chat=SimpleNamespace(completions=StreamingCompletions(chunks, error))))


MESSAGES = [{"role": "user", "content": "prompt"}]


def test_stream_yields_heartbeats_while_reasoning_then_text():
    chunks = [stream_chunk(reasoning="thinking"), stream_chunk(content="Hello "), stream_chunk(content="world", finish_reason="stop")]
    assert list(streaming_client(chunks).stream(MESSAGES)) == ["", "Hello ", "world"]


def test_stream_errors_become_api_errors_even_mid_answer():
    stream = streaming_client([stream_chunk(content="Part")], error=groq.APITimeoutError(request=REQUEST)).stream(MESSAGES)
    assert next(stream) == "Part"
    with pytest.raises(ApiError) as raised:
        next(stream)
    assert raised.value.error_code == "llm_timeout"


def test_a_stream_that_runs_out_of_room_is_explained():
    chunks = [stream_chunk(reasoning="long thought", finish_reason="length")]
    with pytest.raises(ApiError) as raised:
        list(streaming_client(chunks).stream(MESSAGES))
    assert raised.value.error_code == "llm_output_limit"


def test_structured_replies_are_parsed_and_unreadable_ones_reported():
    messages = [{"role": "user", "content": "prompt"}]
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    assert client_returning(completion('{"pages": ["a"]}')).complete_json(messages, schema, "test") == {"pages": ["a"]}
    with pytest.raises(ApiError) as raised:
        client_returning(completion("{not json")).complete_json(messages, schema, "test")
    assert raised.value.error_code == "llm_invalid_json"
