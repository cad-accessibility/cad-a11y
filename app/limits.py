"""Bounds on what an anonymous caller can make the server do.

Everything here is held in memory and per process, which matches how the app is
served: one process. A restart forgets the counts.
"""

from __future__ import annotations

import ipaddress
import os
import re
import threading
import time
from collections import OrderedDict, deque

# The tactile grid. The largest display, 128 x 64 cells, is 256 x 256 pixels.
MAX_GRID_PIXELS = 512
# Either side of a preview or export image.
MAX_IMAGE_PIXELS = 2000
# Every request body but an upload.
MAX_JSON_BYTES = 256 * 1024
# One analytics event's data, which is stored as sent.
MAX_EVENT_DATA_BYTES = 4 * 1024

_MAX_TRACKED_CLIENTS = 4096


def env_int(name: str, default: int) -> int:
    return int(os.getenv(name, "").strip() or default)


def fit_size(width: int, height: int, limit: int) -> tuple[int, int]:
    """The size, scaled down if need be so neither side passes limit."""
    longest = max(width, height)
    if longest <= limit:
        return width, height
    return max(1, width * limit // longest), max(1, height * limit // longest)


def client_key(request) -> str:
    """The address a limit is counted against.

    Behind the proxy every connection comes from a private address, and the
    proxy appends the real one to X-Forwarded-For, so the last entry is the
    one the caller cannot choose. A connection from a public address is its
    own key whatever headers it sends. An IPv6 caller is its /64, which one
    machine has all of.
    """
    address = request.remote_addr or ""
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        try:
            behind_proxy = ipaddress.ip_address(address).is_private
        except ValueError:
            behind_proxy = False
        if behind_proxy:
            address = forwarded.rsplit(",", 1)[-1].strip() or address
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address[:64]
    if parsed.version == 6 and not parsed.ipv4_mapped:
        return str(ipaddress.ip_network((parsed.packed[:8] + bytes(8), 64)))
    return str(parsed)


class RateLimiter:
    """At most `per_client` calls from one address, and `total` from all of
    them, in any `window` seconds. The total holds even if addresses are forged.
    """

    def __init__(self, per_client: int, total: int, window: float) -> None:
        self.per_client, self.total, self.window = per_client, total, window
        self._lock = threading.Lock()
        self.clear()

    def clear(self) -> None:
        with self._lock:
            self._all: deque[float] = deque()
            self._clients: OrderedDict[str, deque[float]] = OrderedDict()

    def wait_for(self, key: str) -> float:
        """0 and the call is counted, or the seconds until it would be allowed."""
        now = time.monotonic()
        with self._lock:
            mine = self._clients.setdefault(key, deque())
            self._clients.move_to_end(key)
            while len(self._clients) > _MAX_TRACKED_CLIENTS:
                self._clients.popitem(last=False)
            for calls, limit in ((mine, self.per_client), (self._all, self.total)):
                while calls and now - calls[0] >= self.window:
                    calls.popleft()
                if len(calls) >= limit:
                    return max(1.0, self.window - (now - calls[0]) if calls else self.window)
            mine.append(now)
            self._all.append(now)
            return 0


class Slots:
    """How many long-lived streams may be open at once, per address and in all."""

    def __init__(self, per_client: int, total: int) -> None:
        self.per_client, self.total = per_client, total
        self._lock = threading.Lock()
        self.clear()

    def clear(self) -> None:
        with self._lock:
            self._held: dict[str, int] = {}

    def take(self, key: str) -> bool:
        with self._lock:
            mine = self._held.get(key, 0)
            if mine >= self.per_client or sum(self._held.values()) >= self.total:
                return False
            self._held[key] = mine + 1
            return True

    def give_back(self, key: str) -> None:
        with self._lock:
            mine = self._held.get(key, 0)
            if mine <= 1:
                self._held.pop(key, None)
            else:
                self._held[key] = mine - 1


# By Flask endpoint name. A workshop room can share one address, so the numbers
# per address are generous.
RATE_LIMITS: dict[str, RateLimiter] = {
    "upload_model": RateLimiter(60, 300, 600),
    # Totals far above real use: one a few addresses could reach would let
    # them lock everybody else out.
    "session_identify": RateLimiter(60, 3000, 600),
    "track_event": RateLimiter(600, 30000, 60),
    "studies.study_sign_in": RateLimiter(20, 1000, 60),
    # Not an endpoint: any study request that brings its token in a header.
    "study_token_header": RateLimiter(120, 3000, 60),
}

STREAMS = Slots(
    env_int("MAX_STREAMS_PER_CLIENT", 60), env_int("MAX_STREAMS", 300)
)
# A study's own, so open viewers cannot use up what a live session needs.
STUDY_STREAMS = Slots(20, 100)


def reset() -> None:
    for limiter in RATE_LIMITS.values():
        limiter.clear()
    STREAMS.clear()
    STUDY_STREAMS.clear()


# An absolute path, up to and including its last slash.
_DIRECTORIES = re.compile(r"(?<![\w.])(?:[A-Za-z]:)?(?:[/\\][^\s'\"/\\:]+)*[/\\](?=[^\s'\"/\\])")


def without_paths(message: str) -> str:
    """An error message fit to send back: file names stay, server folders go."""
    return _DIRECTORIES.sub("", message)
