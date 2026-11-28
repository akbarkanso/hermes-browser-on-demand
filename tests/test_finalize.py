"""Regression: `hermes chat -q` leaked its cloud browser.

The chat's tools run in an auto-spawned ``--idle-exit`` gateway, so the chat process exiting does
not run this plugin's atexit. The gateway finalizes the detached session (on_session_finalize) in
the process that owns the browser; the plugin must stop the browser there.
"""
import json

from browser_on_demand.live import make_finalize_hook, make_transform_hook


def exec_result():
    return json.dumps({"success": True, "exit_code": 0, "output": "ok"})


def hooks(provider, enabled=True):
    transform = make_transform_hook(provider.registry, provider.is_cloud_session)
    finalize = make_finalize_hook(provider.registry, provider.close_session, lambda: enabled)
    return transform, finalize


def use(transform, session, sid):
    transform(tool_name="browser_exec", args={"code": "x", "session": session}, result=exec_result(),
              session_id=sid, task_id="t", turn_id="u")


def test_finalize_stops_browser_of_ended_session(provider, fake_bu):
    transform, finalize = hooks(provider)
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    use(transform, "cloud-x", "S1")
    assert fake_bu.active() == [bid]
    finalize(session_id="S1", platform="cli")
    assert fake_bu.active() == []
    assert provider.registry.lookup("cloud-x")["closed"] is True
    assert bid not in provider.ledger.entries()


def test_finalize_of_other_session_keeps_browser(provider, fake_bu):
    transform, finalize = hooks(provider)
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    use(transform, "cloud-x", "S1")
    finalize(session_id="S2", platform="telegram")
    finalize(session_id=None, platform="cli")
    assert fake_bu.active() == [bid]


def test_shared_browser_stops_after_last_owner(provider, fake_bu):
    transform, finalize = hooks(provider)
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    use(transform, "cloud-x", "S1")
    use(transform, "cloud-x", "S2")
    finalize(session_id="S1")
    assert fake_bu.active() == [bid]
    finalize(session_id="S2")
    assert fake_bu.active() == []


def test_local_sessions_and_unclaimed_browsers_untouched(provider, fake_bu):
    transform, finalize = hooks(provider)
    bid = provider.create_session("bu-named-cloud-y")["bb_session_id"]  # never used through a hooked result
    use(transform, "research", "S1")  # local session name: no owner recorded
    finalize(session_id="S1")
    assert fake_bu.active() == [bid]


def test_setting_off_disables_stop(provider, fake_bu):
    transform, finalize = hooks(provider, enabled=False)
    bid = provider.create_session("bu-named-cloud-x")["bb_session_id"]
    use(transform, "cloud-x", "S1")
    finalize(session_id="S1")
    assert fake_bu.active() == [bid]


def test_finalize_never_raises(provider):
    _, finalize = make_transform_hook(provider.registry, provider.is_cloud_session), make_finalize_hook(
        provider.registry, lambda _bid: (_ for _ in ()).throw(RuntimeError("boom")), lambda: True)
    provider.create_session("bu-named-cloud-x")
    provider.registry.add_owner("cloud-x", "S1")
    assert finalize(session_id="S1") is None
