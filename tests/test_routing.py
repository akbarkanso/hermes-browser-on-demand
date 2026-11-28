import pytest

from browser_on_demand.routing import SessionRegistry, cache_key_for_session, is_cloud_name, session_name_from_key


@pytest.mark.parametrize("key,name", [
    ("bu-named-cloud-x", "cloud-x"),
    ("bu-named-cloud-x@/home/u/.hermes/profiles/a", "cloud-x"),
    ("bu-named-cloud-x::local", "cloud-x"),
    ("bu-named-cloud-x@abc::local", "cloud-x"),
    ("task-1234", ""),
    ("browser-exec-default", ""),
    ("", ""),
])
def test_session_name_from_key(key, name):
    assert session_name_from_key(key) == name


@pytest.mark.parametrize("name,expected", [
    ("cloud", True), ("cloud-x", True), ("cloud_x", True), ("CLOUD-Shop", True),
    ("cloudflare-x", False), ("mycloud", False), ("clouds", False), ("", False), ("local", False),
])
def test_is_cloud_name_default_prefix(name, expected):
    assert is_cloud_name(name) is expected


def test_is_cloud_name_custom_prefix():
    assert is_cloud_name("bu-shop", "bu")
    assert is_cloud_name("bu", "bu")
    assert not is_cloud_name("cloud-x", "bu")
    assert is_cloud_name("cloud-x", "")  # empty prefix falls back to the default


def test_cache_key_for_session_unscoped():
    assert cache_key_for_session("cloud-x") == "bu-named-cloud-x"


def test_registry_pending_once_and_restore():
    reg = SessionRegistry()
    reg.record_cloud("bu-named-cloud-a", "b1", "https://live/1")
    first = reg.take_pending("cloud-a")
    assert first["live_url"] == "https://live/1" and first["route"] == "cloud"
    assert reg.take_pending("cloud-a") is None
    reg.restore_pending("cloud-a")
    assert reg.take_pending("cloud-a") is not None


def test_registry_lookup_is_strictly_profile_scoped(monkeypatch):
    reg = SessionRegistry()
    reg.record_cloud("bu-named-cloud-a@/profiles/a", "b1", "u1")
    monkeypatch.setattr("browser_on_demand.routing.cache_key_for_session", lambda s: f"bu-named-{s}@/profiles/a")
    assert reg.lookup("cloud-a")["browser_id"] == "b1"
    monkeypatch.setattr("browser_on_demand.routing.cache_key_for_session", lambda s: f"bu-named-{s}@/profiles/b")
    assert reg.lookup("cloud-a") is None
    assert reg.lookup("cloud-b") is None
    assert reg.lookup("") is None


def test_registry_failure_and_close():
    reg = SessionRegistry()
    reg.record_failure("bu-named-cloud-a", "HTTP 402")
    entry = reg.lookup("cloud-a")
    assert entry["route"] == "cloud_failed" and entry["error"] == "HTTP 402"
    reg.record_cloud("bu-named-cloud-a", "b9", "u9")
    reg.mark_closed("b9")
    assert reg.lookup("cloud-a")["closed"] is True
