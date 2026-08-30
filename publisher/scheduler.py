"""Local "wait until time X, then run" scheduling.

Medium has no native scheduled-publish feature, so this is a hand-rolled sleep-and-check
loop for a single one-shot fire, not a persistent multi-job daemon (which is why this
doesn't reach for APScheduler). Polling in short increments -- rather than one long
sleep -- keeps Ctrl+C responsive and avoids DST/clock-adjustment edge cases.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Callable

from publisher.logger import get_logger

logger = get_logger("scheduler")

_DEFAULT_POLL_INTERVAL_S = 1.0
_DEFAULT_LOG_INTERVAL_S = 30.0
# Inside this window, log every tick so the final wait is visibly counting down.
_FINAL_COUNTDOWN_S = 10

_SUPPORTED_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
)


def parse_target_datetime(value: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' or ISO 8601 into a timezone-aware future datetime."""
    parsed: datetime | None = None
    for fmt in _SUPPORTED_FORMATS:
        try:
            parsed = datetime.strptime(value, fmt).astimezone()
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
        except ValueError as exc:
            raise ValueError(
                f"Could not parse {value!r} as a datetime. Use 'YYYY-MM-DD HH:MM' or ISO 8601."
            ) from exc

    if parsed <= datetime.now().astimezone():
        raise ValueError(f"Target datetime {parsed.isoformat()} is already in the past.")
    return parsed


def wait_until(
    target: datetime,
    poll_interval: float = _DEFAULT_POLL_INTERVAL_S,
    on_tick: Callable[[timedelta], None] | None = None,
) -> None:
    """Sleep in short increments until ``target``, calling ``on_tick`` with the
    remaining time on every increment so a caller can render a countdown."""
    while True:
        remaining = target - datetime.now(target.tzinfo)
        if remaining.total_seconds() <= 0:
            return
        if on_tick is not None:
            on_tick(remaining)
        time.sleep(min(poll_interval, remaining.total_seconds()))


def run_scheduled(
    target: datetime,
    run_fn: Callable[[], None],
    poll_interval: float = _DEFAULT_POLL_INTERVAL_S,
    log_every: float = _DEFAULT_LOG_INTERVAL_S,
) -> None:
    """Wait until ``target``, then call ``run_fn`` (the caller's already-bound
    publish/draft closure -- this module has no knowledge of Article/MediumPublisher)."""
    # Rate-limited by elapsed time rather than by "seconds remaining is a multiple of
    # 30", which only logged at all because poll_interval happened to be exactly 1.0.
    last_logged = [float("-inf")]

    def _log_tick(remaining: timedelta) -> None:
        now = time.monotonic()
        seconds_left = int(remaining.total_seconds())
        if now - last_logged[0] < log_every and seconds_left > _FINAL_COUNTDOWN_S:
            return
        last_logged[0] = now
        logger.info("Waiting until %s (%ds remaining)...", target.isoformat(), seconds_left)

    wait_until(target, poll_interval=poll_interval, on_tick=_log_tick)
    logger.info("Scheduled time reached, running now.")
    run_fn()
