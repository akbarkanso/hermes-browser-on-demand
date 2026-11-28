"""Cleanup ledger: every Browser Use browser this plugin creates, until it is stopped.

Three layers make sure no cloud browser outlives its Hermes process for long:
1. ``close_session`` / ``emergency_cleanup`` (called by Hermes) stop the browser and drop the entry.
2. A plugin ``atexit`` handler stops every entry this process created and has not closed yet
   (covers a one-shot ``hermes chat -q`` that exits before Hermes's own cleanup runs).
3. A sweep (at the first create of a process and on each idle tick) stops entries whose owning
   process is dead while their server-side timeout has not passed yet. The server-side ``timeout``
   set at create time is the final backstop if all of the above are skipped (SIGKILL, power loss).

Entries live in the plugin's profile-scoped state (``ctx.state["browsers"]``):
``{browser_id: {"pid": int, "created": float, "timeout_at": float}}``.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

logger = logging.getLogger(__name__)

STATE_KEY = "browsers"


def parse_timeout_at(value: Any, fallback_minutes: int) -> float:
    """Epoch seconds from a Browser Use ``timeoutAt`` ISO string (fallback: now + timeout)."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return time.time() + 60 * max(1, int(fallback_minutes))


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


class Ledger:
    def __init__(self, state: Any, stop: Callable[[str], bool], *,
                 pid_alive_fn: Callable[[int], bool] = pid_alive, clock: Callable[[], float] = time.time):
        """``state`` has ``get(key, default)`` / ``set(key, value)`` (PluginState); ``stop(id) -> bool``."""
        self._state = state
        self._stop = stop
        self._alive = pid_alive_fn
        self._clock = clock
        self._lock = threading.RLock()
        self._atexit_registered = False
        self._swept = False

    # -- state helpers -------------------------------------------------------------------------
    @contextlib.contextmanager
    def _process_lock(self) -> Iterator[None]:
        """Serialize multi-step read-modify-write across Hermes processes sharing a HERMES_HOME."""
        data_dir = getattr(self._state, "data_dir", None)
        if os.name == "nt" or not isinstance(data_dir, Path):
            yield
            return
        try:
            import fcntl
            data_dir.mkdir(parents=True, exist_ok=True)
            lock_path = data_dir / ".ledger.lock"
            with open(lock_path, "a+b") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            yield

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = self._state.get(STATE_KEY, {}) or {}
        except Exception as e:
            logger.debug("browser-on-demand: ledger read failed: %s", e)
            return {}
        return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        try:
            self._state.set(STATE_KEY, data)
        except Exception as e:
            logger.warning("browser-on-demand: ledger write failed: %s", e)

    def entries(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return self._load()

    # -- lifecycle -----------------------------------------------------------------------------
    def unregister_atexit(self) -> None:
        with self._lock:
            if self._atexit_registered:
                atexit.unregister(self.stop_own)
                self._atexit_registered = False

    def add(self, browser_id: str, timeout_at: float) -> None:
        with self._lock, self._process_lock():
            data = self._load()
            data[str(browser_id)] = {"pid": os.getpid(), "created": self._clock(), "timeout_at": float(timeout_at)}
            self._save(data)
            if not self._atexit_registered:
                atexit.register(self.stop_own)
                self._atexit_registered = True

    def remove(self, browser_id: str) -> None:
        with self._lock, self._process_lock():
            data = self._load()
            if data.pop(str(browser_id), None) is not None:
                self._save(data)

    def stop_own(self) -> list[str]:
        """Stop every live entry owned by this process (the atexit handler). Never raises."""
        stopped: list[str] = []
        try:
            with self._lock, self._process_lock():
                data = self._load()
                me = os.getpid()
                changed = False
                for bid, entry in list(data.items()):
                    if entry.get("pid") != me:
                        continue
                    if entry.get("timeout_at", 0) > self._clock() and not self._safe_stop(bid):
                        continue  # keep it for the next sweep
                    data.pop(bid, None)
                    stopped.append(bid)
                    changed = True
                if changed:
                    self._save(data)
        except Exception as e:
            logger.debug("browser-on-demand: atexit cleanup failed: %s", e)
        return stopped

    def sweep_orphans(self) -> list[str]:
        """Stop entries whose owner process is gone and whose server timeout has not passed. Never raises."""
        stopped: list[str] = []
        try:
            with self._lock, self._process_lock():
                self._swept = True
                data = self._load()
                now, me, changed = self._clock(), os.getpid(), False
                for bid, entry in list(data.items()):
                    pid = entry.get("pid")
                    pid = pid if isinstance(pid, int) else 0
                    if pid == me or self._alive(pid):
                        continue
                    if entry.get("timeout_at", 0) > now:
                        if not self._safe_stop(bid):
                            continue
                        stopped.append(bid)
                    data.pop(bid, None)  # stopped, or already expired server-side
                    changed = True
                if changed:
                    self._save(data)
        except Exception as e:
            logger.debug("browser-on-demand: orphan sweep failed: %s", e)
        return stopped

    def sweep_once(self) -> Optional[list[str]]:
        """Sweep on the first call in this process only."""
        if self._swept:
            return None
        return self.sweep_orphans()

    def _safe_stop(self, browser_id: str) -> bool:
        try:
            return bool(self._stop(browser_id))
        except Exception:
            return False
