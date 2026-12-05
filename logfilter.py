"""Narrow stdlib logging filter for the plugin's own local-routing signal.

Local sessions are served by raising :class:`RouteLocal` from ``create_session``; Hermes then builds
its normal local Chromium session (``_create_cloud_session_or_fallback`` in browser/session.py on
current Hermes, tools/browser_session.py on older releases). Hermes logs that as a provider failure:
one WARNING with a traceback per new local session, and one WARNING per ``browser_exec`` call on it.
Those are expected here, not failures.

This filter drops only log records that carry :data:`ROUTE_LOCAL_MARKER` (in the formatted message
or as the attached exception). It is attached with the public ``logging.Logger.addFilter`` API to the
loggers that emit them (``browser.session`` on current Hermes, ``tools.browser_session`` on older
releases, and ``tools.browser_use_cli``); it changes no Hermes code or attribute, and every other
record (real cloud failures included) passes through. Disable with ``quiet_route_logs: false``.
"""

from __future__ import annotations

import logging
from typing import Callable

ROUTE_LOCAL_MARKER = "browser-on-demand:route-local"
# browser.session: current Hermes (browser/session.py). tools.browser_session: older Hermes, kept so
# the filter still works there. tools.browser_use_cli: browser_exec's per-call fallback warning.
TARGET_LOGGERS = ("browser.session", "tools.browser_session", "tools.browser_use_cli")


class RouteLocal(RuntimeError):
    """Raised by ``create_session`` to ask Hermes for its regular local browser for this key."""

    def __init__(self, cache_key: str):
        super().__init__(f"{ROUTE_LOCAL_MARKER} ({cache_key})")
        self.cache_key = cache_key


class RouteLocalFilter(logging.Filter):
    def __init__(self, enabled: Callable[[], bool] = lambda: True):
        super().__init__()
        self._enabled = enabled

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if not self._enabled():
                return True
            exc = record.exc_info[1] if record.exc_info else None
            if isinstance(exc, RouteLocal):
                return False
            return ROUTE_LOCAL_MARKER not in record.getMessage()
        except Exception:
            return True


def install(enabled: Callable[[], bool] = lambda: True) -> RouteLocalFilter:
    """Attach the filter, replacing one left by an earlier load of this plugin (reload-safe)."""
    flt = RouteLocalFilter(enabled)
    for name in TARGET_LOGGERS:
        target = logging.getLogger(name)
        for old in [f for f in target.filters if type(f).__name__ == "RouteLocalFilter"]:
            target.removeFilter(old)
        target.addFilter(flt)
    return flt


def uninstall(flt: RouteLocalFilter) -> None:
    for name in TARGET_LOGGERS:
        logging.getLogger(name).removeFilter(flt)
