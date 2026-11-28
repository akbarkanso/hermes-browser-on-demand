"""Minimal Browser Use v3 REST client (stdlib only).

Endpoints used (https://docs.browser-use.com):
- ``POST  /browsers``                  create a browser -> ``id``, ``cdpUrl``, ``liveUrl``, ``timeoutAt``
- ``PATCH /browsers/{id}``             ``{"action": "stop"}`` stops it (unused time is refunded)
- ``GET   /browsers?filterBy=active``  list active browsers

The API key is sent only in the ``X-Browser-Use-API-Key`` header and never appears in errors or logs.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

API_BASE = "https://api.browser-use.com/api/v3"
_ALREADY_STOPPED = frozenset({404, 409, 422})
_ERR_BODY_CAP = 300


class BrowserUseError(RuntimeError):
    """A Browser Use API call failed (network error or non-2xx status)."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


def _default_transport(request: urllib.request.Request, timeout: float):
    # Public Hermes helper: never forwards the credential header across origins on redirect.
    from hermes_cli.urllib_security import open_credentialed_url
    return open_credentialed_url(request, timeout=timeout)


def _user_agent() -> str:
    try:
        from hermes_cli.version_info import hermes_user_agent
        return hermes_user_agent("hermes-browser-on-demand")
    except Exception:
        return "hermes-browser-on-demand"


class BrowserUseClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = API_BASE,
        transport: Optional[Callable[[urllib.request.Request, float], Any]] = None,
        timeout: float = 30.0,
    ):
        if not api_key:
            raise ValueError("BROWSER_USE_API_KEY is not set")
        self._api_key = api_key
        self._base = base_url.rstrip("/")
        self._transport = transport or _default_transport
        self._timeout = timeout

    def __repr__(self) -> str:  # never show the key
        return f"BrowserUseClient(base_url={self._base!r})"

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self._base + path, data=data, method=method)
        req.add_header("X-Browser-Use-API-Key", self._api_key)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _user_agent())
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            resp = self._transport(req, self._timeout)
            try:
                status = getattr(resp, "status", None) or resp.getcode()
                raw = resp.read()
            finally:
                close = getattr(resp, "close", None)
                if close:
                    close()
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except Exception:
                raw = b""
            return e.code, _parse(raw)
        except Exception as e:
            raise BrowserUseError(f"{method} {path}: {type(e).__name__}: {e}") from e
        return int(status), _parse(raw)

    @staticmethod
    def _fail(method: str, path: str, status: int, payload: Any) -> BrowserUseError:
        detail = payload if isinstance(payload, str) else json.dumps(payload)[:_ERR_BODY_CAP]
        return BrowserUseError(f"{method} {path} -> HTTP {status}: {detail[:_ERR_BODY_CAP]}", status)

    def create_browser(self, *, timeout_minutes: int, proxy_country_code: Optional[str]) -> dict:
        body = {"timeout": int(timeout_minutes), "proxyCountryCode": proxy_country_code}
        status, payload = self._request("POST", "/browsers", body)
        if not 200 <= status < 300 or not isinstance(payload, dict):
            raise self._fail("POST", "/browsers", status, payload)
        cdp = payload.get("cdpUrl") or payload.get("connectUrl")
        missing = ([k for k in ("id",) if not payload.get(k)]
                   + ([] if cdp else ["cdpUrl"]))
        if missing:
            raise BrowserUseError(f"POST /browsers: response lacks {', '.join(missing)}", status)
        if not payload.get("cdpUrl"):
            payload = {**payload, "cdpUrl": cdp}
        return payload

    def stop_browser(self, browser_id: str) -> bool:
        """True when the browser is stopped (or was already gone). Never raises."""
        path = f"/browsers/{urllib.parse.quote(str(browser_id), safe='')}"
        try:
            status, _ = self._request("PATCH", path, {"action": "stop"})
        except BrowserUseError:
            return False
        return 200 <= status < 300 or status in _ALREADY_STOPPED

    def list_active(self) -> list[dict]:
        status, payload = self._request("GET", "/browsers?filterBy=active")
        if not 200 <= status < 300:
            raise self._fail("GET", "/browsers", status, payload)
        if isinstance(payload, dict):
            items = payload.get("items") or payload.get("browsers") or payload.get("data") or []
        else:
            items = payload or []
        return [b for b in items if isinstance(b, dict)]


def _parse(raw: bytes) -> Any:
    if not raw:
        return None
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        return text[:_ERR_BODY_CAP]
