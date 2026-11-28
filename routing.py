"""Session-name routing and the per-process session registry.

Hermes calls ``create_session(cache_key)`` with ``bu-named-<session>[@<home_key>]`` for named
``browser_exec`` sessions (tools/browser_use_cli.py ``_backend_cache_key``) and with the task id for
unnamed ones. Session names match ``^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$``, so ``@`` and ``::`` never occur
inside a name.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

NAMED_PREFIX = "bu-named-"
DEFAULT_CLOUD_PREFIX = "cloud"


def session_name_from_key(cache_key: str) -> str:
    """The browser_exec ``session`` name in a cache key, or ``""`` for unnamed (task-id) sessions."""
    key = str(cache_key or "")
    if key.endswith("::local"):
        key = key[: -len("::local")]
    if not key.startswith(NAMED_PREFIX):
        return ""
    return key[len(NAMED_PREFIX):].rsplit("@", 1)[0]


def is_cloud_name(name: str, prefix: str = DEFAULT_CLOUD_PREFIX) -> bool:
    """``cloud``, ``cloud-x`` and ``cloud_x`` are cloud; ``cloudflare-x`` and ``mycloud`` are not."""
    if not name:
        return False
    prefix = (prefix or DEFAULT_CLOUD_PREFIX).strip()
    lname, lprefix = name.lower(), prefix.lower()
    return lname == lprefix or lname.startswith(lprefix + "-") or lname.startswith(lprefix + "_")


def cache_key_for_session(session: str) -> str:
    """Rebuild Hermes's cache key for a named session in the current profile scope (public helpers)."""
    key = f"{NAMED_PREFIX}{session}"
    try:
        from hermes_constants import get_hermes_home_override, hermes_home_key
        if get_hermes_home_override() is not None:
            key = f"{key}@{hermes_home_key()}"
    except Exception:
        pass
    return key


class SessionRegistry:
    """What happened to each cloud-routed cache key in this process (thread-safe).

    Entry: ``{"name", "route": "cloud"|"cloud_failed", "browser_id", "live_url", "error",
    "pending": bool, "closed": bool, "at": float}``. ``pending`` means the transform hook has not yet
    told the model about this browser (or failure).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_key: dict[str, dict[str, Any]] = {}

    def record_cloud(self, cache_key: str, browser_id: str, live_url: str) -> None:
        with self._lock:
            self._by_key[cache_key] = {
                "name": session_name_from_key(cache_key), "route": "cloud", "browser_id": browser_id,
                "live_url": live_url or "", "error": "", "pending": True, "closed": False, "at": time.time(),
            }

    def record_failure(self, cache_key: str, error: str) -> None:
        with self._lock:
            self._by_key[cache_key] = {
                "name": session_name_from_key(cache_key), "route": "cloud_failed", "browser_id": "",
                "live_url": "", "error": str(error), "pending": True, "closed": False, "at": time.time(),
            }

    def mark_closed(self, browser_id: str) -> None:
        with self._lock:
            for entry in self._by_key.values():
                if entry.get("browser_id") == browser_id:
                    entry["closed"] = True

    def _find_locked(self, session: str) -> Optional[dict[str, Any]]:
        """Exact active profile-scoped key only (never crosses profile scopes)."""
        if not session:
            return None
        return self._by_key.get(cache_key_for_session(session))

    def lookup(self, session: str) -> Optional[dict[str, Any]]:
        with self._lock:
            entry = self._find_locked(session)
            return dict(entry) if entry else None

    def take_pending(self, session: str) -> Optional[dict[str, Any]]:
        """Like :meth:`lookup`, but returns the entry only once (clears ``pending``)."""
        with self._lock:
            entry = self._find_locked(session)
            if not entry or not entry.get("pending"):
                return None
            entry["pending"] = False
            return dict(entry)

    def add_owner(self, session: str, owner_id: str) -> None:
        """Record that agent session ``owner_id`` used this browser_exec session's cloud browser."""
        if not owner_id:
            return
        with self._lock:
            entry = self._find_locked(session)
            if entry is not None and entry.get("route") == "cloud" and not entry.get("closed"):
                entry.setdefault("owners", set()).add(str(owner_id))

    def release_owner(self, owner_id: str) -> list[str]:
        """Drop ``owner_id`` from every entry; return browser ids of open cloud browsers it was the
        last owner of (the caller stops them). Entries never claimed by any owner are left alone."""
        if not owner_id:
            return []
        out: list[str] = []
        with self._lock:
            for entry in self._by_key.values():
                owners = entry.get("owners")
                if not owners or owner_id not in owners:
                    continue
                owners.discard(owner_id)
                if not owners and entry.get("route") == "cloud" and not entry.get("closed") and entry.get("browser_id"):
                    out.append(entry["browser_id"])
        return out

    def restore_pending(self, session: str) -> None:
        """Put the pending flag back (the result could not carry the notice)."""
        with self._lock:
            entry = self._find_locked(session)
            if entry is not None:
                entry["pending"] = True
