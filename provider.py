"""``browser-on-demand`` browser provider: local Chromium by default, Browser Use cloud per session.

Select it with ``browser.cloud_provider: browser-on-demand``. Hermes then calls
:meth:`create_session` for every new browser session:

- session name is the cloud prefix, or starts with it plus ``-``/``_`` -> a Browser Use browser;
- anything else (other names, unnamed task-id sessions) -> :class:`RouteLocal` is raised and Hermes
  builds its regular local Chromium session for that key (the only public way to serve local from a
  provider today; see README "How local routing works").
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from agent.browser_provider import BrowserProvider

from .bu_client import BrowserUseClient
from .ledger import Ledger, parse_timeout_at
from .logfilter import RouteLocal
from .routing import DEFAULT_CLOUD_PREFIX, SessionRegistry, is_cloud_name, session_name_from_key

logger = logging.getLogger(__name__)

PROVIDER_NAME = "browser-on-demand"
API_KEY_ENV = "BROWSER_USE_API_KEY"
DEFAULT_TIMEOUT_MINUTES = 30
DEFAULT_PROXY_COUNTRY = "us"

Settings = Callable[[str, Any], Any]


def _get_secret(name: str) -> Optional[str]:
    try:
        from agent.secret_scope import get_secret
        return get_secret(name)
    except Exception:
        return None


def clamp_timeout(value: Any) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        minutes = DEFAULT_TIMEOUT_MINUTES
    return max(1, min(240, minutes))


def proxy_setting(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("", "none", "null", "off", "false", "no"):
        return None
    return text


class BrowserOnDemandProvider(BrowserProvider):
    def __init__(
        self,
        settings: Settings,
        state: Any,
        *,
        registry: Optional[SessionRegistry] = None,
        client_factory: Optional[Callable[[str], BrowserUseClient]] = None,
        secret: Callable[[str], Optional[str]] = _get_secret,
    ):
        self._settings = settings
        self._secret = secret
        self._client_factory = client_factory or (lambda key: BrowserUseClient(key))
        self.registry = registry or SessionRegistry()
        self.ledger = Ledger(state, self._stop_remote)

    # -- identity --------------------------------------------------------------------------------
    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def display_name(self) -> str:
        return "Browser on demand (local + Browser Use cloud)"

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "paid (cloud only)",
            "tag": "Local Chromium by default; Browser Use for sessions named cloud-*, with a live-view link.",
            "env_vars": [{"key": API_KEY_ENV, "prompt": "Browser Use API key",
                          "url": "https://cloud.browser-use.com/settings?tab=api-keys"}],
        }

    def is_available(self) -> bool:
        return bool(self._secret(API_KEY_ENV))

    # -- settings --------------------------------------------------------------------------------
    def setting(self, key: str, default: Any) -> Any:
        try:
            value = self._settings(key, default)
        except Exception:
            return default
        return default if value is None and default is not None else value

    @property
    def cloud_prefix(self) -> str:
        return str(self.setting("cloud_prefix", DEFAULT_CLOUD_PREFIX) or DEFAULT_CLOUD_PREFIX)

    def is_cloud_session(self, session: str) -> bool:
        return is_cloud_name(session, self.cloud_prefix)

    def _client(self) -> BrowserUseClient:
        key = self._secret(API_KEY_ENV)
        if not key:
            raise ValueError(f"{API_KEY_ENV} is not set")
        return self._client_factory(key)

    # -- lifecycle -------------------------------------------------------------------------------
    def create_session(self, task_id: str) -> dict[str, object]:
        cache_key = str(task_id)
        name = session_name_from_key(cache_key)
        if not self.is_cloud_session(name):
            raise RouteLocal(cache_key)

        self.ledger.sweep_once()
        timeout = clamp_timeout(self.setting("cloud_timeout_minutes", DEFAULT_TIMEOUT_MINUTES))
        proxy = proxy_setting(self.setting("proxy_country_code", DEFAULT_PROXY_COUNTRY))
        try:
            browser = self._client().create_browser(timeout_minutes=timeout, proxy_country_code=proxy)
        except Exception as e:
            reason = str(e) or type(e).__name__
            self.registry.record_failure(cache_key, reason)
            logger.warning("browser-on-demand: cloud browser for session %r failed: %s", name, reason)
            raise RuntimeError(f"browser-on-demand: Browser Use create failed: {reason}") from e

        browser_id = str(browser["id"])
        timeout_at = parse_timeout_at(browser.get("timeoutAt"), timeout)
        self.ledger.add(browser_id, timeout_at)
        self.registry.record_cloud(cache_key, browser_id, str(browser.get("liveUrl") or ""))
        info: dict[str, object] = {
            "session_name": f"bod-{name}-{browser_id[:8]}",
            "bb_session_id": browser_id,
            "cdp_url": str(browser["cdpUrl"]),
            "features": {"browser_use": True, "proxies": proxy is not None, "live_view": bool(browser.get("liveUrl"))},
        }
        if browser.get("timeoutAt"):
            info["expires_at"] = str(browser["timeoutAt"])
        return info

    def _stop_remote(self, session_id: str) -> bool:
        try:
            return self._client().stop_browser(session_id)
        except Exception as e:
            logger.debug("browser-on-demand: stop %s failed: %s", session_id, e)
            return False

    def close_session(self, session_id: str) -> bool:
        try:
            ok = self._stop_remote(session_id)
            if ok:
                self.ledger.remove(session_id)
                self.registry.mark_closed(session_id)
            else:
                logger.warning("browser-on-demand: could not stop Browser Use browser %s; "
                               "the server-side timeout will end it", session_id)
            return ok
        except Exception:
            return False

    def emergency_cleanup(self, session_id: str) -> None:
        try:
            self.close_session(session_id)
        except Exception:
            pass
