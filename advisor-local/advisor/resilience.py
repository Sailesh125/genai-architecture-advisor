"""Resilience — retries with jittered backoff for transient failures.

Bedrock throttling (ThrottlingException / ServiceUnavailable) and MCP
network blips are expected in production, not exceptional. Every model call
and every MCP tool call goes through `retry()`, which:

- retries ONLY transient errors (throttling, 5xx, timeouts, connection
  resets) — never validation, auth, or guardrail-intervention errors, which
  would just fail again and waste tokens;
- uses exponential backoff with full jitter (AWS's recommended pattern) so
  concurrent runs don't retry in lockstep;
- emits a metric + log per retry so throttling is visible in CloudWatch
  rather than silently inflating latency.
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Awaitable, Callable, TypeVar

from advisor import observability as obs

T = TypeVar("T")

MAX_ATTEMPTS = 4
BASE_DELAY = 1.0
MAX_DELAY = 20.0

_TRANSIENT_MARKERS = (
    "throttl", "toomanyrequests", "serviceunavailable", "service unavailable",
    "internalserver", "internal server", "timeout", "timed out",
    "connection reset", "connection aborted", "temporarily unavailable",
    "modelnotready", "503", "429", "500",
)
# Never retry these — retrying cannot help and costs money/latency.
_PERMANENT_MARKERS = (
    "validationexception", "accessdenied", "unrecognizedclient",
    "invalid_request_error", "credit balance", "guardrail",
    "resourcenotfound", "expiredtoken",
)


def is_transient(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    if any(m in text for m in _PERMANENT_MARKERS):
        return False
    return any(m in text for m in _TRANSIENT_MARKERS)


def _delay(attempt: int) -> float:
    """Exponential backoff with full jitter."""
    return random.uniform(0, min(MAX_DELAY, BASE_DELAY * (2 ** attempt)))


def retry(fn: Callable[[], T], *, op: str, attempts: int = MAX_ATTEMPTS) -> T:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt == attempts - 1 or not is_transient(e):
                break
            wait = _delay(attempt)
            obs.metric("Retries", 1, "Count", operation=op)
            obs.log("retry", level="WARNING", operation=op, attempt=attempt + 1,
                    wait_s=round(wait, 2), error_type=type(e).__name__,
                    error=str(e)[:200])
            time.sleep(wait)
    obs.metric("RetriesExhausted", 1, "Count", operation=op)
    raise last  # type: ignore[misc]


async def aretry(fn: Callable[[], Awaitable[T]], *, op: str,
                 attempts: int = MAX_ATTEMPTS) -> T:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt == attempts - 1 or not is_transient(e):
                break
            wait = _delay(attempt)
            obs.metric("Retries", 1, "Count", operation=op)
            obs.log("retry", level="WARNING", operation=op, attempt=attempt + 1,
                    wait_s=round(wait, 2), error_type=type(e).__name__,
                    error=str(e)[:200])
            await asyncio.sleep(wait)
    obs.metric("RetriesExhausted", 1, "Count", operation=op)
    raise last  # type: ignore[misc]
