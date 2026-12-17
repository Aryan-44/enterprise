import json
import logging
import time

import groq

from . import config
from .errors import ApiError

logger = logging.getLogger(__name__)


def _error_code(error):
    """The provider's own error code, such as "rate_limit_exceeded", from an error response."""
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        details = body.get("error", body)
        return details.get("code") if isinstance(details, dict) else None
    return None


class RequestTooLarge(ApiError):
    """A request bigger than the provider's per-minute token limit, which waiting cannot fix.

    Users see the same rate-limit error as before; the wiki agent tells the two apart.
    """

    def __init__(self):
        super().__init__(
            429, "llm_rate_limited", "The AI service is receiving too many requests. Please wait a minute and try again."
        )


class LlmClient:
    def __init__(self, api_key=None, model=None, client=None):
        self.model = model or config.LLM_MODEL
        api_key = api_key or config.GROQ_API_KEY
        self.configured = bool(api_key or client)
        # Running totals, read by the evaluation to report what each answer cost.
        self.tokens = {"prompt": 0, "completion": 0}
        # The SDK retries connection errors, timeouts, 429 and 5xx responses with
        # exponential backoff (0.5 s doubling up to 8 s, honouring Retry-After).
        self._client = client or (
            groq.Groq(
                api_key=api_key,
                timeout=groq.Timeout(config.LLM_TIMEOUT_SECONDS, connect=5.0),
                max_retries=config.LLM_MAX_RETRIES,
            )
            if api_key
            else None
        )

    def _require_client(self):
        if not self._client:
            raise ApiError(503, "llm_not_configured", "The AI service is not configured on the server.")

    @staticmethod
    def _options(reasoning_effort, max_completion_tokens):
        options = {"max_completion_tokens": max_completion_tokens or config.LLM_MAX_COMPLETION_TOKENS}
        if reasoning_effort or config.LLM_REASONING_EFFORT:
            options["reasoning_effort"] = reasoning_effort or config.LLM_REASONING_EFFORT
        return options

    def _api_error(self, error):
        """The user-facing error for a failed provider call."""
        # A single request over the per-minute token limit gets 413 rather than 429.
        too_large = isinstance(error, groq.APIStatusError) and error.status_code == 413 and _error_code(error) == "rate_limit_exceeded"
        if isinstance(error, groq.RateLimitError) and "tokens per day" in str(error).lower():
            logger.warning("llm daily limit reached", extra={"model": self.model, "error": str(error)})
            return ApiError(
                429,
                "llm_daily_limit",
                "The AI service has reached its daily limit. Please try again later.",
            )
        if too_large:
            logger.warning("llm request too large", extra={"model": self.model, "error": str(error)})
            return RequestTooLarge()
        if isinstance(error, groq.RateLimitError):
            logger.warning("llm rate limited", extra={"model": self.model, "error": str(error)})
            return ApiError(
                429,
                "llm_rate_limited",
                "The AI service is receiving too many requests. Please wait a minute and try again.",
            )
        if isinstance(error, groq.APIStatusError) and error.status_code == 400 and _error_code(error) == "json_validate_failed":
            logger.warning("llm reply broke the JSON schema", extra={"model": self.model})
            return ApiError(502, "llm_invalid_json", "The AI service returned an unreadable reply.")
        if isinstance(error, (groq.AuthenticationError, groq.PermissionDeniedError)):
            logger.error("llm rejected the API key", extra={"model": self.model, "error": str(error)})
            return ApiError(503, "llm_not_configured", "The AI service is not configured correctly on the server.")
        if isinstance(error, groq.APIStatusError):
            logger.error(
                "llm returned an error",
                extra={"model": self.model, "status_code": error.status_code, "error": str(error)},
            )
            return ApiError(
                502,
                "llm_error",
                f"The AI service returned an error (HTTP {error.status_code}). Please try again.",
            )
        if isinstance(error, groq.APITimeoutError):
            logger.error("llm timed out", extra={"model": self.model})
            return ApiError(504, "llm_timeout", "The AI service took too long to answer. Please try again.")
        logger.error("llm connection failed", extra={"model": self.model, "error": str(error)})
        return ApiError(503, "llm_unavailable", "Could not reach the AI service. Please try again in a moment.")

    def _finish(self, answer, finish_reason, usage, started, messages, streamed):
        self.tokens["prompt"] += getattr(usage, "prompt_tokens", None) or 0
        self.tokens["completion"] += getattr(usage, "completion_tokens", None) or 0
        logger.info(
            "llm completion",
            extra={
                "model": self.model,
                "streamed": streamed,
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "finish_reason": finish_reason,
                "prompt_chars": sum(len(message["content"]) for message in messages),
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
            },
        )
        if not answer and finish_reason == "length":
            raise ApiError(
                502,
                "llm_output_limit",
                "The AI service ran out of room before finishing the answer. Try a narrower question.",
            )
        if not answer:
            raise ApiError(502, "llm_empty_answer", "The AI service returned an empty answer. Please try again.")

    def complete(self, messages, reasoning_effort=None, max_completion_tokens=None):
        self._require_client()
        started = time.perf_counter()
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                **self._options(reasoning_effort, max_completion_tokens),
            )
        except groq.APIError as error:
            raise self._api_error(error) from error

        choice = response.choices[0]
        answer = (choice.message.content or "").strip()
        self._finish(answer, getattr(choice, "finish_reason", None), getattr(response, "usage", None), started, messages, False)
        return answer

    def complete_json(self, messages, schema, name, reasoning_effort=None, max_completion_tokens=None):
        """A reply that matches a JSON schema, parsed.

        Uses the provider's strict structured outputs, which constrain the model to the
        schema (every property required, no extra ones). Not available with streaming.
        """
        self._require_client()
        started = time.perf_counter()
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": name, "strict": True, "schema": schema},
                },
                **self._options(reasoning_effort, max_completion_tokens),
            )
        except groq.APIError as error:
            raise self._api_error(error) from error

        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        self._finish(text, getattr(choice, "finish_reason", None), getattr(response, "usage", None), started, messages, False)
        try:
            return json.loads(text)
        except ValueError as error:
            logger.error("llm returned invalid JSON", extra={"model": self.model, "schema": name})
            raise ApiError(502, "llm_invalid_json", "The AI service returned an unreadable reply.") from error

    def stream(self, messages, reasoning_effort=None, max_completion_tokens=None):
        """Yield the answer as it is generated.

        Yields text pieces, and "" while the model is still reasoning, so callers
        can keep the connection alive before the first word. Raises ApiError like
        complete(), including for an empty answer at the end.
        """
        self._require_client()
        started = time.perf_counter()
        parts, finish_reason, usage = [], None, None
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=True,
                **self._options(reasoning_effort, max_completion_tokens),
            )
            for chunk in response:
                usage = getattr(getattr(chunk, "x_groq", None), "usage", None) or getattr(chunk, "usage", None) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish_reason = choice.finish_reason or finish_reason
                text = choice.delta.content
                if text:
                    parts.append(text)
                    yield text
                elif getattr(choice.delta, "reasoning", None):
                    yield ""
        except groq.APIError as error:
            raise self._api_error(error) from error
        self._finish("".join(parts).strip(), finish_reason, usage, started, messages, True)

    def check(self):
        if not self._client:
            return {"status": "error", "error": "GROQ_API_KEY is not set."}
        try:
            self._client.with_options(timeout=5.0, max_retries=0).models.list()
            return {"status": "ok", "model": self.model}
        except groq.APIError as error:
            return {"status": "error", "model": self.model, "error": type(error).__name__}
