"""
In-memory sliding-window rate limits.

State lives in this process, which is right for this app: it runs as a single worker
(the Dockerfile starts one uvicorn process so the scheduler runs once). Limits reset
when the process restarts.
"""

import threading
import time
from collections import deque
from typing import Optional

# name: [(max requests, window in seconds), ...]
LIMITS: dict[str, list[tuple[int, int]]] = {
    "login": [(10, 60), (60, 3600)],  # per client IP
    "add_article": [(5, 60), (60, 86400)],  # each one may call the AI and fetch a page
    "poll": [(2, 300), (24, 86400)],  # each one may create up to 10 drafts
    "approve": [(5, 60), (25, 86400)],  # protects the LinkedIn app's daily API quota
    "add_feed": [(10, 3600)],
    "save_api_key": [(5, 3600)],  # each one calls the AI provider to check the key
}

_MAX_KEYS = 20_000


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def hit(self, name: str, who: str, now: Optional[float] = None) -> Optional[int]:
        """
        Record one request. Returns None if allowed, or the seconds to wait if a limit
        is reached (a refused request is not counted).
        """
        now = time.monotonic() if now is None else now
        rules = LIMITS[name]
        longest = max(window for _, window in rules)
        key = f"{name}:{who}"
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= _MAX_KEYS:
                    self._evict(now)
                hits = self._hits[key] = deque()
            while hits and hits[0] <= now - longest:
                hits.popleft()
            for limit, window in rules:
                recent = [t for t in hits if t > now - window]
                if len(recent) >= limit:
                    return max(1, int(recent[0] + window - now) + 1)
            hits.append(now)
            return None

    def _evict(self, now: float) -> None:
        longest = max(window for rules in LIMITS.values() for _, window in rules)
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= now - longest]:
            del self._hits[key]
        if len(self._hits) >= _MAX_KEYS:  # still full: drop the oldest half
            for key in sorted(self._hits, key=lambda k: self._hits[k][-1])[: _MAX_KEYS // 2]:
                del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def wait_message(seconds: int) -> str:
    if seconds < 90:
        return f"Too many requests. Try again in {seconds} seconds."
    minutes = (seconds + 59) // 60
    if minutes < 120:
        return f"Too many requests. Try again in {minutes} minutes."
    return f"Daily limit reached. Try again in about {(minutes + 59) // 60} hours."
