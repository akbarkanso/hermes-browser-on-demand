import json
import logging
from pathlib import Path

import yaml

import browser_on_demand
from tests_support import FakeCtx

REPO = Path(browser_on_demand.__file__).resolve().parent


def test_register_wires_every_surface():
    ctx = FakeCtx()
    browser_on_demand.register(ctx)
    try:
        assert [p.name for p in ctx.providers] == ["browser-on-demand"]
        assert set(ctx.hooks) == {"transform_tool_result", "on_session_finalize"}
        assert set(ctx.tools) == {"browser_live_link"}
        assert ctx.tools["browser_live_link"]["toolset"] == "browser"
        assert set(ctx.skills) == {"cloud-browser"} and Path(ctx.skills["cloud-browser"]).is_file()
        task = ctx.idle_tasks["maintenance"]
        assert task["interval_hours"] == 1 and task["min_idle_hours"] == 0 and task["first_run"] == "immediate"
        for name in ("browser.session", "tools.browser_session", "tools.browser_use_cli"):
            assert "RouteLocalFilter" in [type(f).__name__ for f in logging.getLogger(name).filters]
        assert len(ctx.unload_callbacks) == 1
        ctx.unload_callbacks[0]()
        for name in ("browser.session", "tools.browser_session", "tools.browser_use_cli"):
            assert "RouteLocalFilter" not in [type(f).__name__ for f in logging.getLogger(name).filters]
    finally:
        from browser_on_demand import logfilter
        for name in logfilter.TARGET_LOGGERS:
            lg = logging.getLogger(name)
            for f in [f for f in lg.filters if type(f).__name__ == "RouteLocalFilter"]:
                lg.removeFilter(f)


def test_manifest_matches_registrations():
    manifest = yaml.safe_load((REPO / "plugin.yaml").read_text())
    assert manifest["name"] == "browser-on-demand"
    assert manifest["provides_browser_providers"] == ["browser-on-demand"]
    assert manifest["provides_tools"] == ["browser_live_link"]
    assert manifest["provides_hooks"] == ["transform_tool_result", "on_session_finalize"]
    assert manifest["requires_env"][0]["name"] == "BROWSER_USE_API_KEY"
    for key in ("cloud_prefix", "cloud_timeout_minutes", "proxy_country_code", "stop_on_session_end",
                "quiet_route_logs", "selfcheck_enabled", "selfcheck_notify", "watch_prs"):
        assert key in manifest["config_schema"]


def test_quiet_route_logs_setting_is_live():
    ctx = FakeCtx()
    browser_on_demand.register(ctx)
    try:
        flt = next(f for f in logging.getLogger("tools.browser_use_cli").filters
                   if type(f).__name__ == "RouteLocalFilter")
        rec = logging.LogRecord("tools.browser_use_cli", logging.WARNING, __file__, 1,
                                "x browser-on-demand:route-local y", None, None)
        assert flt.filter(rec) is False
        ctx.settings["quiet_route_logs"] = False
        assert flt.filter(rec) is True
    finally:
        from browser_on_demand import logfilter
        for name in logfilter.TARGET_LOGGERS:
            lg = logging.getLogger(name)
            for f in [f for f in lg.filters if type(f).__name__ == "RouteLocalFilter"]:
                lg.removeFilter(f)


def test_tool_handler_end_to_end_through_ctx(fake_bu):
    from browser_on_demand.bu_client import BrowserUseClient
    ctx = FakeCtx()
    browser_on_demand.register(ctx)
    provider = ctx.providers[0]
    provider._client_factory = lambda key: BrowserUseClient(key, transport=fake_bu)
    provider._secret = lambda name: "k"
    provider.create_session("bu-named-cloud-e2e")
    out = json.loads(ctx.tools["browser_live_link"]["handler"]({"session": "cloud-e2e"}))
    assert out["live_url"].startswith("https://live.")
    hooked = json.loads(ctx.hooks["transform_tool_result"](
        tool_name="browser_exec", args={"session": "cloud-e2e"}, result=json.dumps({"success": True})))
    assert hooked["browser_route"] == "cloud"
    provider.close_session(out and provider.registry.lookup("cloud-e2e")["browser_id"])
    assert fake_bu.active() == []
