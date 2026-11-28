import os

import pytest

from browser_on_demand.logfilter import ROUTE_LOCAL_MARKER, RouteLocal
from browser_on_demand.provider import PROVIDER_NAME, clamp_timeout, proxy_setting


def test_identity_and_abc(provider):
    from agent.browser_provider import BrowserProvider
    assert isinstance(provider, BrowserProvider)
    assert provider.name == PROVIDER_NAME == "browser-on-demand"
    assert provider.name != "browser-use"  # the native autospawn branch keys on that name
    schema = provider.get_setup_schema()
    assert schema["env_vars"][0]["key"] == "BROWSER_USE_API_KEY"


def test_is_available_tracks_secret(provider):
    assert provider.is_available() is True
    provider._secret = lambda name: None
    assert provider.is_available() is False


@pytest.mark.parametrize("key", ["task-abc", "browser-exec-default", "bu-named-research", "bu-named-cloudflare-x",
                                 "bu-named-bod-selfcheck-local@/p/x"])
def test_non_cloud_keys_route_local_without_api_calls(provider, fake_bu, key):
    with pytest.raises(RouteLocal) as exc:
        provider.create_session(key)
    assert ROUTE_LOCAL_MARKER in str(exc.value)
    assert isinstance(exc.value, RuntimeError)
    assert fake_bu.requests == []


def test_cloud_key_creates_browser(provider, fake_bu, state):
    info = provider.create_session("bu-named-cloud-shop")
    assert info["bb_session_id"] in fake_bu.active()
    assert info["cdp_url"].startswith("wss://cdp.example/")
    assert info["expires_at"] == "2099-01-01T00:00:00Z"
    assert info["features"]["browser_use"] is True and info["features"]["proxies"] is True
    assert fake_bu.requests[-1]["body"] == {"timeout": 30, "proxyCountryCode": "us"}
    entry = provider.registry.lookup("cloud-shop")
    assert entry["route"] == "cloud" and entry["live_url"].startswith("https://live.browser-use.com")
    ledger = state.data["browsers"]
    assert ledger[info["bb_session_id"]]["pid"] == os.getpid()


def test_scoped_cloud_key(provider, fake_bu, monkeypatch):
    monkeypatch.setattr("browser_on_demand.routing.cache_key_for_session",
                        lambda s: f"bu-named-{s}@/home/u/.hermes/profiles/dev")
    info = provider.create_session("bu-named-cloud@/home/u/.hermes/profiles/dev")
    assert provider.registry.lookup("cloud")["browser_id"] == info["bb_session_id"]


def test_settings_custom_prefix_timeout_and_no_proxy(provider, fake_bu, settings):
    settings.update(cloud_prefix="bu", cloud_timeout_minutes=999, proxy_country_code="none")
    with pytest.raises(RouteLocal):
        provider.create_session("bu-named-cloud-x")
    info = provider.create_session("bu-named-bu-x")
    assert fake_bu.requests[-1]["body"] == {"timeout": 240, "proxyCountryCode": None}
    assert info["features"]["proxies"] is False


def test_cloud_failure_records_and_raises_runtime_error(provider, fake_bu, state):
    fake_bu.fail_create = (402, {"detail": "Insufficient credits"})
    with pytest.raises(RuntimeError) as exc:
        provider.create_session("bu-named-cloud-x")
    assert not isinstance(exc.value, RouteLocal)
    assert ROUTE_LOCAL_MARKER not in str(exc.value)  # real failures must stay visible in logs
    entry = provider.registry.lookup("cloud-x")
    assert entry["route"] == "cloud_failed" and "402" in entry["error"]
    assert not state.data.get("browsers")


def test_cloud_without_key_fails_cleanly(provider, fake_bu):
    provider._secret = lambda name: None
    with pytest.raises(RuntimeError, match="BROWSER_USE_API_KEY"):
        provider.create_session("bu-named-cloud-x")
    assert fake_bu.requests == []


def test_close_session_stops_and_clears_ledger(provider, fake_bu, state):
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    assert provider.close_session(bid) is True
    assert fake_bu.active() == []
    assert bid not in state.data["browsers"]
    assert provider.registry.lookup("cloud-x")["closed"] is True


def test_close_session_failure_keeps_ledger(provider, fake_bu, state):
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    fake_bu.raise_network = True
    assert provider.close_session(bid) is False
    assert bid in state.data["browsers"]


def test_emergency_cleanup_never_raises(provider, fake_bu):
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    provider._secret = lambda name: None  # credentials gone at exit
    provider.emergency_cleanup(bid)
    provider._secret = lambda name: "k"
    provider.emergency_cleanup(bid)
    assert fake_bu.active() == []
    provider.emergency_cleanup("does-not-exist")


def test_first_create_sweeps_orphans(provider, fake_bu, state):
    orphan = provider._client().create_browser(timeout_minutes=5, proxy_country_code=None)["id"]
    state.set("browsers", {orphan: {"pid": 999999999, "created": 0, "timeout_at": 4e9}})
    provider.ledger._alive = lambda pid: False
    provider.create_session("bu-named-cloud-x")
    assert orphan not in fake_bu.active()
    assert orphan not in state.data["browsers"]


def test_clamp_and_proxy_helpers():
    assert clamp_timeout("x") == 30 and clamp_timeout(0) == 1 and clamp_timeout(500) == 240 and clamp_timeout("15") == 15
    assert proxy_setting(None) is None and proxy_setting("None") is None and proxy_setting("") is None
    assert proxy_setting("US") == "us" and proxy_setting("de") == "de"
