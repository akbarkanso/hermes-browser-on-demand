import pytest

from browser_on_demand.bu_client import API_BASE, BrowserUseClient, BrowserUseError


def make(fake):
    return BrowserUseClient("test-key-not-real", transport=fake)


def test_requires_key():
    with pytest.raises(ValueError):
        BrowserUseClient("")


def test_repr_hides_key(fake_bu):
    assert "test-key" not in repr(make(fake_bu))


def test_create_sends_header_timeout_and_proxy(fake_bu):
    browser = make(fake_bu).create_browser(timeout_minutes=30, proxy_country_code="us")
    req = fake_bu.requests[0]
    assert req["method"] == "POST" and req["url"] == API_BASE + "/browsers"
    assert req["body"] == {"timeout": 30, "proxyCountryCode": "us"}
    assert req["headers"]["x-browser-use-api-key"] == "test-key-not-real"
    assert req["headers"]["content-type"] == "application/json"
    assert req["headers"]["user-agent"].startswith("hermes-browser-on-demand")
    assert browser["cdpUrl"].startswith("wss://") and browser["liveUrl"].startswith("https://live.")


def test_create_without_proxy_sends_null(fake_bu):
    make(fake_bu).create_browser(timeout_minutes=5, proxy_country_code=None)
    assert fake_bu.requests[0]["body"] == {"timeout": 5, "proxyCountryCode": None}


def test_create_http_error_has_status_and_no_key(fake_bu):
    fake_bu.fail_create = (402, {"detail": "Insufficient credits"})
    with pytest.raises(BrowserUseError) as exc:
        make(fake_bu).create_browser(timeout_minutes=5, proxy_country_code="us")
    assert exc.value.status == 402
    assert "Insufficient credits" in str(exc.value)
    assert "test-key" not in str(exc.value)


def test_create_network_error(fake_bu):
    fake_bu.raise_network = True
    with pytest.raises(BrowserUseError, match="network down"):
        make(fake_bu).create_browser(timeout_minutes=5, proxy_country_code="us")


def test_create_rejects_response_without_cdp():
    from tests_support import responder
    client = BrowserUseClient("k", transport=responder(200, {"id": "x"}))
    with pytest.raises(BrowserUseError, match="cdpUrl"):
        client.create_browser(timeout_minutes=5, proxy_country_code=None)


def test_create_accepts_connect_url_fallback():
    from tests_support import responder
    client = BrowserUseClient("k", transport=responder(200, {"id": "x", "connectUrl": "wss://cdp.example/x"}))
    out = client.create_browser(timeout_minutes=5, proxy_country_code=None)
    assert out["cdpUrl"] == "wss://cdp.example/x"


def test_stop_and_already_stopped(fake_bu):
    client = make(fake_bu)
    bid = client.create_browser(timeout_minutes=5, proxy_country_code=None)["id"]
    assert client.stop_browser(bid) is True
    assert fake_bu.requests[-1]["body"] == {"action": "stop"}
    assert fake_bu.requests[-1]["method"] == "PATCH"
    assert client.stop_browser(bid) is True  # 422: already stopped
    assert client.stop_browser("unknown") is True  # 404: gone


def test_stop_network_error_returns_false(fake_bu):
    client = make(fake_bu)
    fake_bu.raise_network = True
    assert client.stop_browser("b1") is False


def test_stop_server_error_returns_false():
    from tests_support import responder
    assert BrowserUseClient("k", transport=responder(500, {"detail": "boom"})).stop_browser("b1") is False


def test_stop_quotes_id(fake_bu):
    make(fake_bu).stop_browser("../x")
    assert fake_bu.requests[-1]["url"].endswith("/browsers/..%2Fx")


def test_list_active(fake_bu):
    client = make(fake_bu)
    a = client.create_browser(timeout_minutes=5, proxy_country_code=None)["id"]
    b = client.create_browser(timeout_minutes=5, proxy_country_code=None)["id"]
    client.stop_browser(a)
    assert [x["id"] for x in client.list_active()] == [b]
    assert fake_bu.requests[-1]["url"].endswith("/browsers?filterBy=active")
