"""Small helpers shared by tests (importable because pytest puts tests/ on sys.path)."""

from __future__ import annotations

import io
import json
import urllib.error


def responder(status: int, payload):
    """A urllib-style transport that always answers ``status`` / ``payload``."""
    raw = json.dumps(payload).encode()

    class _Resp:
        def __init__(self):
            self.status = status

        def read(self):
            return raw

        def getcode(self):
            return status

        def close(self):
            pass

    def transport(req, timeout):
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(raw))  # type: ignore[arg-type]
        return _Resp()

    return transport


class FakeCtx:
    """Records what register() asks of the plugin context."""

    def __init__(self, settings=None, state=None):
        from conftest import FakeState
        self.settings = settings if settings is not None else {}
        self.state = state or FakeState()
        self.providers, self.hooks, self.tools, self.skills, self.idle_tasks = [], {}, {}, {}, {}
        self.unload_callbacks: list = []
        self.dispatched: list = []
        self.dispatch_results: dict = {}

    def on_unload(self, cb):
        self.unload_callbacks.append(cb)

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_browser_provider(self, provider):
        self.providers.append(provider)

    def register_hook(self, name, cb, **_):
        self.hooks[name] = cb

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler, **kw}

    def register_skill(self, name, path, description=""):
        self.skills[name] = path

    def register_idle_task(self, name, fn, **kw):
        self.idle_tasks[name] = {"fn": fn, **kw}

    def dispatch_tool(self, name, args, **kw):
        self.dispatched.append((name, args, kw))
        handler = self.dispatch_results.get(name)
        if callable(handler):
            return handler(args, **kw)
        return handler if handler is not None else json.dumps({"success": True})
