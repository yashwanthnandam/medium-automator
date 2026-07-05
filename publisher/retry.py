"""Retry with exponential backoff + jitter, used to wrap flaky Playwright operations.

No arbitrary sleep() is used elsewhere in this project; the only sleeping happens
here, deliberately, between retry attempts of an operation that has already failed.
"""

from __future__ import annotations

import functools
import random
import time
from typing import Callable, ParamSpec, TypeVar

from pydantic import BaseModel

from publisher.logger import get_logger

logger = get_logger("retry")

P = ParamSpec("P")
T = TypeVar("T")


class RetryConfig(BaseModel):
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    jitter: float = 0.5


class RetryExhaustedError(Exception):
    """Raised when every retry attempt for an operation has failed."""

    def __init__(self, fn_name: str, attempts: int, last_error: Exception) -> None:
        self.fn_name = fn_name
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(
            f"{fn_name!r} failed after {attempts} attempt(s); last error: {last_error!r}"
        )


def _delay_for_attempt(attempt: int, config: RetryConfig) -> float:
    backoff = min(config.base_delay * (2 ** (attempt - 1)), config.max_delay)
    return backoff + random.uniform(0, config.jitter)


def call_with_retry(
    fn: Callable[..., T],
    *args: object,
    config: RetryConfig | None = None,
    exceptions: tuple[type[Exception], ...] = (Exception,),
    op_name: str | None = None,
    **kwargs: object,
) -> T:
    """Call ``fn(*args, **kwargs)``, retrying on the given exception types.

    Non-decorator escape hatch for retrying an ad-hoc call (e.g. a bound method with
    dynamic arguments) without defining a wrapper function just to decorate it.
    """
    cfg = config or RetryConfig()
    name = op_name or getattr(fn, "__name__", repr(fn))
    last_error: Exception | None = None

    for attempt in range(1, cfg.max_attempts + 1):
        try:
            return fn(*args, **kwargs)
        except exceptions as exc:  # noqa: PERF203 - retry loop, not a hot path
            last_error = exc
            if attempt == cfg.max_attempts:
                break
            delay = _delay_for_attempt(attempt, cfg)
            logger.warning(
                "Attempt %d/%d for %r failed (%s); retrying in %.1fs",
                attempt,
                cfg.max_attempts,
                name,
                exc,
                delay,
            )
            time.sleep(delay)

    assert last_error is not None
    raise RetryExhaustedError(name, cfg.max_attempts, last_error) from last_error


def retry(
    config: RetryConfig | None = None,
    exceptions: tuple[type[Exception], ...] = (Exception,),
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Decorator form of :func:`call_with_retry`."""

    def decorator(fn: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            return call_with_retry(
                fn, *args, config=config, exceptions=exceptions, op_name=fn.__name__, **kwargs
            )

        return wrapper

    return decorator
