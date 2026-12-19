"""Shared timing for automatic observations. Never retry a maintenance action."""
import time

LIMIT = 300
_DELAYS = (5, 10, 20, 30)


def deadline(timeout=LIMIT):
    return time.monotonic() + timeout


def expired(end):
    return time.monotonic() >= end


def delay(attempt):
    """Seconds after a completed attempt, numbered from one."""
    return _DELAYS[min(attempt, len(_DELAYS)) - 1]


def attempts(deadline):
    """Start immediately. Charge probe time and sleeps to the same monotonic budget."""
    attempt = 1
    while not expired(deadline):
        yield attempt
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(delay(attempt), remaining))
        attempt += 1
