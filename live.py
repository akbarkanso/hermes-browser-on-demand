"""Live-view URL delivery: a ``transform_tool_result`` hook and the ``browser_live_link`` tool.

Hermes does not pass extra session-dict keys to the model, so the provider's registry is the source:
- the hook adds ``browser_route`` / ``live_url`` / ``browser_note`` to the first ``browser_exec``
  result after a cloud browser is created (or a notice when cloud creation failed and the session
  runs locally);
- ``browser_live_link(session)`` returns the same facts on demand.
"""

from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
from typing import Any, Callable, Optional

from .routing import SessionRegistry

_URL_LITERAL_RE = re.compile(r"https?://[^\s'\"`)\]<>]+", re.IGNORECASE)
_PRIVATE_SUFFIXES = (".localhost", ".local", ".lan", ".internal")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _url_is_private_literal(url: str) -> bool:
    """Fast lexical check for private/loopback URL literals (no DNS) to avoid mislabeling local-sidecar calls."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip in _CGNAT


def _is_local_only_call(args: dict) -> bool:
    """True when ``browser_exec`` explicitly requested local or only references private/loopback URLs."""
    if args.get("local"):
        return True
    code = args.get("code")
    if not isinstance(code, str):
        return False
    urls = _URL_LITERAL_RE.findall(code)
    return bool(urls) and any(_url_is_private_literal(u) for u in urls)


LIVE_NOTE = ("Cloud browser (Browser Use). Send live_url to the user if they want to watch or take over; "
             "it grants full control of this browser, so share it only with the user.")
CLOSED_NOTE = ("This cloud browser was stopped (its chat ended, or it was closed). "
               "Start a new browser_exec session with a fresh cloud name (e.g. cloud-task-2) to open a new one.")
FAILED_NOTE = ("Cloud browser failed ({error}); this session runs on the LOCAL browser. "
               "To retry in the cloud, use a new session name with the cloud prefix.")

TOOL_NAME = "browser_live_link"
TOOL_SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Get the live-view URL of a cloud browser_exec session (session names starting with the cloud "
        "prefix, default 'cloud', e.g. 'cloud-shop'). The user can open it on a phone to watch or take "
        "over. Run browser_exec with that session first; the link grants full control, so send it only "
        "to the user."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "session": {"type": "string", "description": "The browser_exec session name, e.g. 'cloud-shop'."},
        },
        "required": ["session"],
    },
}


def _facts(entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("route") == "cloud":
        out = {"browser_route": "cloud", "live_url": entry.get("live_url", ""), "browser_note": LIVE_NOTE}
        if entry.get("closed"):
            out["browser_note"] = CLOSED_NOTE
            out.pop("live_url")
        return out
    return {"browser_route": "local", "browser_note": FAILED_NOTE.format(error=entry.get("error") or "unknown error")}


def _attach_facts(result: str, facts: dict[str, Any]) -> str:
    try:
        payload = json.loads(result)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        payload.update(facts)
        return json.dumps(payload, ensure_ascii=False)
    lines = [f"[browser-on-demand] {k}: {v}" for k, v in facts.items()]
    return result + "\n\n" + "\n".join(lines)


def _is_failed_result(result: str) -> bool:
    try:
        payload = json.loads(result)
    except ValueError:
        return False
    return isinstance(payload, dict) and (payload.get("success") is False or bool(payload.get("error")))


def make_transform_hook(registry: SessionRegistry, is_cloud: Callable[[str], bool]):
    def transform_tool_result(tool_name: str = "", args: Optional[dict] = None, result: Any = None,
                              session_id: Any = "", **_: Any) -> Optional[str]:
        if tool_name != "browser_exec" or not isinstance(args, dict):
            return None
        session = args.get("session")
        if not isinstance(session, str) or not is_cloud(session):
            return None
        # Remember which agent session uses this cloud browser, so on_session_finalize can stop it.
        registry.add_owner(session, str(session_id or ""))
        if not isinstance(result, str) or _is_local_only_call(args):
            return None  # multimodal or local-sidecar call; keep the notice pending for the next cloud call
        entry = registry.take_pending(session)
        if entry is not None:
            return _attach_facts(result, _facts(entry))
        # If this cloud session was already stopped (e.g. previous chat finalized) and a call reusing
        # the same name failed against Hermes's cached dead CDP endpoint, tell the model to pick a new name.
        existing = registry.lookup(session)
        if existing and existing.get("route") == "cloud" and existing.get("closed") and _is_failed_result(result):
            return _attach_facts(result, _facts(existing))
        return None

    return transform_tool_result


def make_finalize_hook(registry: SessionRegistry, stop: Callable[[str], Any], enabled: Callable[[], bool]):
    """``on_session_finalize``: stop cloud browsers whose last owning agent session just ended.

    Needed because ``hermes chat -q`` runs its tools inside an auto-spawned ``--idle-exit`` gateway:
    the chat process exits, but the browser (and this plugin's atexit) live on in the gateway until it
    idles out. The gateway finalizes the detached session, which fires this hook in that process.
    """
    def on_session_finalize(session_id: Any = None, **_: Any) -> None:
        try:
            if not session_id or not enabled():
                return None
            for browser_id in registry.release_owner(str(session_id)):
                stop(browser_id)
        except Exception:
            pass
        return None

    return on_session_finalize


def make_tool_handler(registry: SessionRegistry, is_cloud: Callable[[str], bool], prefix: Callable[[], str]):
    def browser_live_link(args: dict, **_: Any) -> str:
        session = str((args or {}).get("session") or "").strip()
        if not session:
            return json.dumps({"error": "session is required"})
        if not is_cloud(session):
            return json.dumps({"session": session, "browser_route": "local",
                               "error": f"'{session}' is a local session; cloud sessions are named "
                                        f"'{prefix()}' or '{prefix()}-<name>'."})
        entry = registry.lookup(session)
        if entry is None:
            return json.dumps({"session": session,
                               "error": "no cloud browser for this session in this process yet; run "
                                        "browser_exec with this session first (and check that "
                                        "browser.cloud_provider is browser-on-demand)."})
        return json.dumps({"session": session, **_facts(entry)}, ensure_ascii=False)

    return browser_live_link
