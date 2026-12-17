import math
import time
from collections import defaultdict, deque
from threading import Lock

from .errors import ApiError


class RateLimiter:
    """Sliding-window limits per key, kept in memory.

    Counts reset when the backend restarts and are not shared between instances,
    which is fine for a single small instance.
    """

    # Keys with no recent requests are dropped after this many requests, so counting
    # many different addresses cannot grow memory without bound.
    PRUNE_EVERY = 1000

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._events = defaultdict(deque)
        self._lock = Lock()
        self._hits = 0
        self._longest = 0

    def hit(self, key, limits, message="You've made too many requests. Please try again in {wait}."):
        """Record one request for key, or raise a 429 if any (count, seconds) limit is reached.

        Returns how many more requests the tightest limit allows.
        """
        now = self._clock()
        longest = max(seconds for _, seconds in limits)
        with self._lock:
            self._prune(now, longest)
            events = self._events[key]
            while events and events[0] <= now - longest:
                events.popleft()
            remaining = None
            for count, seconds in limits:
                recent = [moment for moment in events if moment > now - seconds]
                if len(recent) >= count:
                    retry_after = max(1, math.ceil(recent[-count] + seconds - now))
                    raise ApiError(
                        429,
                        "rate_limited",
                        message.format(wait=_describe(retry_after)),
                        headers={"Retry-After": str(retry_after)},
                    )
                left = count - len(recent) - 1
                remaining = left if remaining is None else min(remaining, left)
            events.append(now)
            return remaining

    def _prune(self, now, longest):
        self._hits += 1
        self._longest = max(self._longest, longest)
        if self._hits % self.PRUNE_EVERY == 0:
            for key in [key for key, events in self._events.items() if not events or events[-1] <= now - self._longest]:
                del self._events[key]

    def reset(self):
        with self._lock:
            self._events.clear()


def _describe(seconds):
    if seconds < 90:
        return f"{seconds} seconds"
    if seconds < 90 * 60:
        return f"{math.ceil(seconds / 60)} minutes"
    return f"{math.ceil(seconds / 3600)} hours"
