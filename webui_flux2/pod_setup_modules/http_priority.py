"""Lightweight thread-safe HTTP activity tracker for background I/O yielding.

Tracks active HTTP requests on both WebUI (8189) and Setup (8192) ports so
background Google Drive sync/staging and system-cache tar operations pause
immediately while a user is loading pages or interacting with the API.
"""

from __future__ import annotations

import os
import threading
import time

DEFAULT_GRACE_SEC = 1.5
POLLING_PATHS = frozenset(
    {
        "/api/setup-state",
        "/api/sunucu-hazir",
        "/api/pod-kurulum",
        "/api/durum",
        "/api/kurulum-durumu",
    }
)

_LOCK = threading.Lock()
_ACTIVE_REQUESTS = 0
_LAST_INTERACTIVE_MONOTONIC = 0.0


def _default_grace_sec() -> float:
    raw = (os.environ.get("COLAB_HTTP_GRACE_SEC") or "").strip()
    if raw:
        try:
            value = float(raw)
            if value >= 0:
                return value
        except ValueError:
            pass
    return DEFAULT_GRACE_SEC


def begin_http_request(*, interactive: bool = True) -> None:
    """Record the start of an incoming HTTP request."""
    global _ACTIVE_REQUESTS, _LAST_INTERACTIVE_MONOTONIC
    now = time.monotonic()
    with _LOCK:
        _ACTIVE_REQUESTS += 1
        if interactive:
            _LAST_INTERACTIVE_MONOTONIC = now


def end_http_request(*, interactive: bool = True) -> None:
    """Record the completion of an incoming HTTP request."""
    global _ACTIVE_REQUESTS, _LAST_INTERACTIVE_MONOTONIC
    now = time.monotonic()
    with _LOCK:
        _ACTIVE_REQUESTS = max(0, _ACTIVE_REQUESTS - 1)
        if interactive:
            _LAST_INTERACTIVE_MONOTONIC = now


def mark_http_activity(*, interactive: bool = True) -> None:
    """Mark recent interactive HTTP activity without an open request bracket."""
    global _LAST_INTERACTIVE_MONOTONIC
    if not interactive:
        return
    now = time.monotonic()
    with _LOCK:
        _LAST_INTERACTIVE_MONOTONIC = now


def is_http_busy(window_sec: float | None = None) -> bool:
    """Return True if an HTTP request is active or within the interactive grace window."""
    grace = _default_grace_sec() if window_sec is None else max(0.0, float(window_sec))
    now = time.monotonic()
    with _LOCK:
        if _ACTIVE_REQUESTS > 0:
            return True
        if grace > 0.0 and _LAST_INTERACTIVE_MONOTONIC > 0.0:
            return (now - _LAST_INTERACTIVE_MONOTONIC) < grace
        return False


def wait_for_http_idle(
    stop_event: threading.Event | None = None,
    *,
    window_sec: float | None = None,
    poll_interval: float = 0.15,
    max_wait_sec: float | None = None,
) -> bool:
    """Yield in small slices until HTTP is idle or stop_event is set.

    Returns True if stop_event was set before HTTP became idle, False otherwise.
    """
    interval = max(0.02, float(poll_interval))
    deadline = (time.monotonic() + float(max_wait_sec)) if max_wait_sec is not None else None
    while is_http_busy(window_sec=window_sec):
        if stop_event is not None and stop_event.is_set():
            return True
        if deadline is not None and time.monotonic() >= deadline:
            return False
        if stop_event is not None:
            if stop_event.wait(interval):
                return True
        else:
            time.sleep(interval)
    return bool(stop_event is not None and stop_event.is_set())


def reset_http_activity() -> None:
    """Reset HTTP activity state (primarily for unit tests)."""
    global _ACTIVE_REQUESTS, _LAST_INTERACTIVE_MONOTONIC
    with _LOCK:
        _ACTIVE_REQUESTS = 0
        _LAST_INTERACTIVE_MONOTONIC = 0.0
