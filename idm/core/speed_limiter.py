"""Thread-safe token bucket bandwidth limiter for global and per-download caps."""

from __future__ import annotations

import threading
import time


class TokenBucketLimiter:
    """Thread-safe token bucket rate limiter with live dynamic reconfiguration."""

    def __init__(self, kbps: int = 0, enabled: bool = False) -> None:
        self._lock = threading.Lock()
        self._enabled = bool(enabled and kbps > 0)
        self._rate_bps = max(1024, int(kbps) * 1024) if kbps > 0 else 0
        self._burst = float(max(65536, self._rate_bps))
        self._tokens = self._burst
        self._last_refill = time.monotonic()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def kbps(self) -> int:
        with self._lock:
            return self._rate_bps // 1024 if self._rate_bps > 0 else 0

    def set_limit(self, kbps: int, enabled: bool) -> None:
        """Update rate limit in real time without restarting active downloads."""
        with self._lock:
            self._enabled = bool(enabled and kbps > 0)
            self._rate_bps = max(1024, int(kbps) * 1024) if kbps > 0 else 0
            # Keep burst moderate so rate caps stabilize quickly while allowing smooth 64KB chunks
            self._burst = float(max(32768, min(self._rate_bps, 262144))) if self._enabled else 65536.0
            self._tokens = min(self._tokens, self._burst)
            self._last_refill = time.monotonic()

    def consume(self, num_bytes: int, stop_event: threading.Event | None = None) -> bool:
        """Block until num_bytes tokens are available, or return False if stopped."""
        if num_bytes <= 0:
            return True

        remaining = float(num_bytes)
        while remaining > 0:
            if stop_event and stop_event.is_set():
                return False

            wait_time = 0.0
            with self._lock:
                if not self._enabled or self._rate_bps <= 0:
                    return True

                now = time.monotonic()
                elapsed = max(0.0, now - self._last_refill)
                self._last_refill = now
                self._tokens = min(self._burst, self._tokens + elapsed * self._rate_bps)

                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return True

                if self._tokens > 0:
                    remaining -= self._tokens
                    self._tokens = 0.0

                deficit = remaining
                wait_time = min(0.05, max(0.005, deficit / self._rate_bps))

            if stop_event:
                if stop_event.wait(wait_time):
                    return False
            else:
                time.sleep(wait_time)
        return True
