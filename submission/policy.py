"""Reliability hooks used by the streaming gateway."""
from __future__ import annotations

import random
import threading
import time

CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",
    "max_attempts": 2,
    "request_timeout_s": 0.75,
    "max_inflight": 14,
    "tenant_rate_per_s": 9.5,
    "tenant_burst": 13,
    "breaker_failure_threshold": 3,
    "breaker_reset_s": 2.0,
}

RETRYABLE_STATUSES = frozenset({502, 503, 504})
BACKOFF_BASE_S = 0.04
BACKOFF_CAP_S = 0.16


def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Return full jitter, with any provider-specified delay as a lower bound."""
    ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** min(2, max(0, attempt - 1)))
    return max(rng.uniform(0.0, ceiling), retry_after_s or 0.0)


def is_retryable(status: int) -> bool:
    """Keep retries to transient upstream errors that fit the latency budget."""
    return status in RETRYABLE_STATUSES


class CircuitBreaker:
    """Track consecutive failures and admit one recovery probe per open period."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.generation = 0
        self.admission = threading.local()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "open" and now() - self.opened_at >= self.reset_s:
                self.state = "half-open"
            elif self.state != "closed":
                self.admission.generation = None
                return False

            self.admission.generation = self.generation
            return True

    def record(self, success: bool) -> None:
        with self.lock:
            # Calls already in flight may return after a circuit transition.
            if getattr(self.admission, "generation", None) != self.generation:
                return
            if success:
                self.failures = 0
                if self.state == "half-open":
                    self.state = "closed"
                    self.generation += 1
                return
            self.failures += 1
            if self.state == "half-open" or self.failures >= self.failure_threshold:
                self.state = "open"
                self.opened_at = now()
                self.generation += 1


class TokenBucket:
    """Refill per-tenant burst credit with elapsed monotonic time."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.tokens = float(burst)
        self.updated_at = now()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            timestamp = now()
            elapsed = timestamp - self.updated_at
            self.updated_at = timestamp
            self.tokens = min(self.burst, self.tokens + elapsed * self.rate_per_s)
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Limit work in flight without depending on a stale latency sample."""
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()
