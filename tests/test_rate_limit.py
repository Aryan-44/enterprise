import pytest

from Basic_Rag.errors import ApiError
from Basic_Rag.rate_limit import RateLimiter


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_requests_within_the_limit_pass_then_the_next_is_rejected():
    clock = Clock()
    limiter = RateLimiter(clock)
    for _ in range(3):
        limiter.hit("user", [(3, 60)])
    with pytest.raises(ApiError) as raised:
        limiter.hit("user", [(3, 60)])
    assert raised.value.status_code == 429
    assert raised.value.error_code == "rate_limited"
    assert raised.value.headers["Retry-After"] == "60"


def test_the_window_slides():
    clock = Clock()
    limiter = RateLimiter(clock)
    limiter.hit("user", [(2, 60)])
    clock.now += 30
    limiter.hit("user", [(2, 60)])
    clock.now += 31
    limiter.hit("user", [(2, 60)])  # the first request has left the window
    with pytest.raises(ApiError) as raised:
        limiter.hit("user", [(2, 60)])
    assert raised.value.headers["Retry-After"] == "29"


def test_users_and_actions_are_counted_separately():
    limiter = RateLimiter(Clock())
    limiter.hit(("a", "chat"), [(1, 60)])
    limiter.hit(("b", "chat"), [(1, 60)])
    limiter.hit(("a", "ingest"), [(1, 60)])
    with pytest.raises(ApiError):
        limiter.hit(("a", "chat"), [(1, 60)])


def test_the_longer_window_also_applies():
    clock = Clock()
    limiter = RateLimiter(clock)
    limits = [(5, 60), (3, 3600)]
    for _ in range(3):
        limiter.hit("user", limits)
        clock.now += 120
    with pytest.raises(ApiError) as raised:
        limiter.hit("user", limits)
    assert "minutes" in raised.value.message
