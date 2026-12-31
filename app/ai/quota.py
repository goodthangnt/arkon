"""What happens when the AI provider refuses calls because the quota is used up.

Such a refusal lasts minutes to days, so repeating the call at once is useless, and a
result made without the AI is worse than none. A document job therefore runs in
`job_scope()`. The first refusal is remembered there: later calls of the job fail at
once, and the job is queued again for when the quota is back (see `app/worker.py`).
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

# Used when the provider does not say when it accepts calls again
DEFAULT_WAIT = timedelta(minutes=15)


class QuotaExhausted(RuntimeError):
    """The AI provider accepts no calls until `reset_at`."""

    def __init__(self, reset_at: datetime):
        self.reset_at = reset_at
        super().__init__(f"The AI quota is used up until {reset_at:%Y-%m-%dT%H:%MZ}")


@dataclass
class JobScope:
    blocked: Optional[QuotaExhausted] = None


_scope: ContextVar[Optional[JobScope]] = ContextVar("quota_job_scope", default=None)


@contextmanager
def job_scope() -> Iterator[JobScope]:
    """Tasks started inside share the scope, because they inherit the context."""
    scope = JobScope()
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


def check() -> None:
    """Raise if this job was refused. For steps that tolerate a failed AI call, before
    their incomplete result is stored."""
    scope = _scope.get()
    if scope and scope.blocked:
        raise scope.blocked


@contextmanager
def watch() -> Iterator[None]:
    """Put around every provider call. Outside a document job it changes nothing."""
    check()
    try:
        yield
    except Exception as exc:
        scope = _scope.get()
        reset_at = find_reset_time(exc) if scope else None
        if scope is None or reset_at is None:
            raise
        if scope.blocked is None or reset_at > scope.blocked.reset_at:
            scope.blocked = QuotaExhausted(reset_at)
        raise scope.blocked from exc


def find_reset_time(exc: Exception) -> Optional[datetime]:
    """When calls are accepted again, or None if the error is not about the quota."""
    if getattr(exc, "status_code", None) != 429 and getattr(exc, "code", None) != 429:
        return None

    now = datetime.now(timezone.utc)
    response = getattr(exc, "response", None)
    body = getattr(exc, "body", None) or getattr(exc, "details", None)

    try:
        reset_at = datetime.fromisoformat(str(_find(body, "reset_at")).replace("Z", "+00:00"))
        if reset_at.tzinfo is None:
            reset_at = reset_at.replace(tzinfo=timezone.utc)
        if reset_at > now:
            return reset_at
    except ValueError:
        pass

    headers = getattr(response, "headers", None) or {}
    for value in (_find(body, "retry_after"), _find(body, "retryDelay"), headers.get("retry-after")):
        seconds = re.fullmatch(r"(\d+(?:\.\d+)?)s?", str(value))
        if seconds:
            # A wrong value must not overflow the date
            return now + timedelta(seconds=min(float(seconds[1]), 366 * 24 * 3600))
    return now + DEFAULT_WAIT


def _find(data: Any, key: str) -> Any:
    """First value of `key` anywhere in nested error details."""
    if isinstance(data, dict):
        if data.get(key) is not None:
            return data[key]
        data = list(data.values())
    if isinstance(data, list):
        return next((v for v in (_find(item, key) for item in data) if v is not None), None)
    return None
