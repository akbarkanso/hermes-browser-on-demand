"""Test setup: make Hermes importable and load this repo as the package ``browser_on_demand``.

Run with the Python that runs Hermes, e.g.
``HERMES_AGENT_DIR=~/.hermes/hermes-agent ~/.hermes/hermes-agent/venv/bin/python -m pytest tests``.
No test talks to Browser Use or GitHub: every HTTP call goes through a fake transport.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import urllib.error
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HERMES_DIR = Path(os.environ.get("HERMES_AGENT_DIR", Path.home() / ".hermes" / "hermes-agent")).expanduser()
if HERMES_DIR.is_dir() and str(HERMES_DIR) not in sys.path:
    sys.path.insert(0, str(HERMES_DIR))

PKG = "browser_on_demand"
if PKG not in sys.modules:
    spec = importlib.util.spec_from_file_location(PKG, REPO / "__init__.py", submodule_search_locations=[str(REPO)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG] = module
    spec.loader.exec_module(module)


class FakeResponse:
    def __init__(self, status: int, payload):
        self.status = status
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._raw

    def getcode(self):
        return self.status

    def close(self):
        pass


class FakeBU:
    """In-memory Browser Use API behind a urllib-style transport. Records every request."""

    def __init__(self):
        self.requests: list[dict] = []
        self.browsers: dict[str, dict] = {}
        self.fail_create: tuple[int, object] | None = None
        self.raise_network = False
        self.counter = 0

    def __call__(self, req, timeout):
        body = json.loads(req.data.decode()) if req.data else None
        headers = {k.lower(): v for k, v in req.header_items()}
        self.requests.append({"method": req.get_method(), "url": req.full_url, "body": body, "headers": headers})
        if self.raise_network:
            raise OSError("network down")
        path = req.full_url.split("/api/v3", 1)[1]
        method = req.get_method()
        if method == "POST" and path == "/browsers":
            if self.fail_create:
                status, payload = self.fail_create
                raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(json.dumps(payload).encode()))
            self.counter += 1
            bid = f"b{self.counter:04d}-0000-0000"
            self.browsers[bid] = {"status": "active"}
            return FakeResponse(201, {
                "id": bid, "status": "active", "cdpUrl": f"wss://cdp.example/{bid}",
                "liveUrl": f"https://live.browser-use.com?wss=example-{bid}",
                "timeoutAt": "2099-01-01T00:00:00Z", "proxyCost": "0", "browserCost": "0",
            })
        if method == "PATCH" and path.startswith("/browsers/"):
            bid = path.split("/")[2]
            if bid not in self.browsers:
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b'{"detail":"not found"}'))
            if self.browsers[bid]["status"] == "stopped":
                raise urllib.error.HTTPError(req.full_url, 422, "stopped", {}, io.BytesIO(b'{"detail":"stopped"}'))
            self.browsers[bid]["status"] = "stopped"
            return FakeResponse(200, {"id": bid, "status": "stopped"})
        if method == "GET" and path.startswith("/browsers"):
            items = [{"id": k, **v} for k, v in self.browsers.items() if v["status"] == "active"]
            return FakeResponse(200, {"items": items, "totalItems": len(items)})
        return FakeResponse(404, {"detail": "unknown route"})

    def active(self) -> list[str]:
        return [k for k, v in self.browsers.items() if v["status"] == "active"]


class FakeState:
    def __init__(self, data_dir: str = "/tmp/bod-state"):
        self.data: dict = {}
        self.data_dir = data_dir

    def get(self, key, default=None):
        return json.loads(json.dumps(self.data.get(key, default)))

    def set(self, key, value):
        self.data[key] = json.loads(json.dumps(value))


@pytest.fixture(autouse=True)
def _no_real_atexit(monkeypatch):
    """Keep test ledgers from registering process-exit handlers."""
    monkeypatch.setattr("browser_on_demand.ledger.atexit.register", lambda fn: None)


@pytest.fixture
def fake_bu():
    return FakeBU()


@pytest.fixture
def state():
    return FakeState()


@pytest.fixture
def settings():
    return {}


@pytest.fixture
def provider(fake_bu, state, settings):
    from browser_on_demand.bu_client import BrowserUseClient
    from browser_on_demand.provider import BrowserOnDemandProvider
    return BrowserOnDemandProvider(
        lambda key, default: settings.get(key, default), state,
        client_factory=lambda key: BrowserUseClient(key, transport=fake_bu),
        secret=lambda name: "test-key-not-real" if name == "BROWSER_USE_API_KEY" else None,
    )
