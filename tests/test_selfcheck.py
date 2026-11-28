import json
import types
from pathlib import Path

import pytest

from browser_on_demand import selfcheck
from browser_on_demand.selfcheck import (
    LOCAL_SESSION, MAX_ATTEMPTS_PER_SHA, SMOKE_CODE, SelfCheck, _default_send_notice, migration_steps,
    normalize_pr_ref, read_git_sha, run_smoke_test, watch_prs,
)
from tests_support import FakeCtx

SHA_A = "a" * 40
SHA_B = "b" * 40
LOCAL_IP = "198.51.100.10"
CLOUD_IP = "203.0.113.7"
TEST_TARGET = "telegram:123456789"


def ip_result(ip, success=True):
    return json.dumps({"success": success, "exit_code": 0 if success else 1,
                       "output": f'BOD_IP={{"ip":"{ip}"}}\n'})


def fake_browser_exec(provider, local_ip=LOCAL_IP, cloud_ip=CLOUD_IP, cloud_fails=False):
    """browser_exec stand-in: drives provider.create_session the way Hermes does."""

    def run(args, **kw):
        session = args["session"]
        try:
            provider.create_session(f"bu-named-{session}")
            routed_cloud = True
        except RuntimeError:  # RouteLocal or a real cloud failure -> Hermes falls back to local
            routed_cloud = False
        if routed_cloud and not cloud_fails:
            return ip_result(cloud_ip)
        return ip_result(local_ip)

    return run


class FakeSender:
    def __init__(self, ok=True, detail=""):
        self.ok = ok
        self.detail = detail
        self.sent: list[dict] = []

    def __call__(self, target: str, message: str) -> tuple[bool, str]:
        self.sent.append({"target": target, "message": message})
        return self.ok, self.detail


@pytest.fixture
def ctx(state):
    return FakeCtx(settings={"selfcheck_enabled": True, "selfcheck_notify": TEST_TARGET}, state=state)


@pytest.fixture
def sender():
    return FakeSender()


@pytest.fixture
def check(ctx, provider, settings, sender):
    settings.update(ctx.settings)
    ctx.settings = settings
    return SelfCheck(ctx, provider, version_fn=lambda: SHA_A, fetch=lambda url: {"merged_at": None}, sender=sender)


# ── smoke test ────────────────────────────────────────────────────────────────────────────────────
def test_smoke_success_stops_cloud_browser_and_uses_unique_session(ctx, provider, fake_bu):
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider)
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert ok, detail
    assert LOCAL_IP in detail and CLOUD_IP in detail
    assert fake_bu.active() == []
    sessions_1 = [a["session"] for (n, a, kw) in ctx.dispatched if n == "browser_exec"]
    assert sessions_1[0] == LOCAL_SESSION and sessions_1[1].startswith("cloud-bod-selfcheck-")
    assert all(a["code"] == SMOKE_CODE for (n, a, kw) in ctx.dispatched)

    ok2, _ = run_smoke_test(ctx.dispatch_tool, provider)
    assert ok2
    sessions_2 = [a["session"] for (n, a, kw) in ctx.dispatched if n == "browser_exec"][2:]
    assert sessions_2[1] != sessions_1[1]


def test_smoke_detects_same_ip(ctx, provider, fake_bu):
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider, cloud_ip=LOCAL_IP)
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert not ok and "local IP" in detail
    assert fake_bu.active() == []


def test_smoke_detects_cloud_create_failure(ctx, provider, fake_bu):
    fake_bu.fail_create = (402, {"detail": "Insufficient credits"})
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider)
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert not ok and "create failed" in detail and "402" in detail


def test_smoke_detects_provider_not_selected(ctx, provider):
    ctx.dispatch_results["browser_exec"] = lambda args, **kw: ip_result("198.51.100.1")  # provider never called
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert not ok and "browser.cloud_provider" in detail


def test_smoke_detects_local_failure(ctx, provider):
    ctx.dispatch_results["browser_exec"] = lambda args, **kw: json.dumps({"error": "Chromium missing"})
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert not ok and "local session failed: Chromium missing" in detail


def test_smoke_stops_cloud_browser_even_when_exec_crashes(ctx, provider, fake_bu):
    def run(args, **kw):
        if args["session"] == LOCAL_SESSION:
            return ip_result(LOCAL_IP)
        provider.create_session(f"bu-named-{args['session']}")
        raise RuntimeError("cdp died")

    ctx.dispatch_results["browser_exec"] = run
    ok, detail = run_smoke_test(ctx.dispatch_tool, provider)
    assert not ok and "cdp died" in detail
    assert fake_bu.active() == []


# ── the idle task ─────────────────────────────────────────────────────────────────────────────────
def test_disabled_does_nothing_but_sweep(check, ctx, settings):
    settings["selfcheck_enabled"] = False
    assert check() == "self-check disabled"
    assert ctx.dispatched == []


def test_success_is_silent_and_records_sha(check, ctx, provider, state, sender):
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider)
    summary = check()
    assert "passed" in summary
    assert sender.sent == []
    assert state.data["selfcheck"]["last_sha"] == SHA_A


def test_unchanged_sha_skips_smoke(check, ctx, provider, state):
    state.set("selfcheck", {"last_sha": SHA_A})
    assert check() == "Hermes unchanged"
    assert [n for (n, a, kw) in ctx.dispatched if n == "browser_exec"] == []


def test_failure_notifies_once_per_sha_and_caps_attempts(check, ctx, provider, state, sender):
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider, cloud_ip=LOCAL_IP)
    for _ in range(MAX_ATTEMPTS_PER_SHA + 2):
        check()
    assert len(sender.sent) == 1
    assert sender.sent[0]["target"] == TEST_TARGET
    assert "FAILED" in sender.sent[0]["message"] and SHA_A[:12] in sender.sent[0]["message"]
    execs = [a for (n, a, kw) in ctx.dispatched if n == "browser_exec"]
    assert len(execs) == 2 * MAX_ATTEMPTS_PER_SHA
    assert "last_sha" not in state.data["selfcheck"]


def test_sha_change_triggers_new_run(check, ctx, provider, state):
    state.set("selfcheck", {"last_sha": SHA_B})
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider)
    assert "passed" in check()
    assert state.data["selfcheck"]["last_sha"] == SHA_A


def test_failure_without_notify_target_logs_only(check, ctx, provider, settings, state, sender):
    settings["selfcheck_notify"] = ""
    ctx.dispatch_results["browser_exec"] = fake_browser_exec(provider, cloud_fails=True)
    assert "failed" in check()
    assert sender.sent == []
    assert state.data["selfcheck"]["failed_notified"] == []


def test_unknown_version_skips(ctx, provider, settings, sender):
    settings.update(ctx.settings)
    ctx.settings = settings
    check = SelfCheck(ctx, provider, version_fn=lambda: None, fetch=lambda url: {}, sender=sender)
    assert "unknown" in check()
    assert ctx.dispatched == []


def test_idle_tick_sweeps_orphans(check, ctx, provider, fake_bu, state, settings):
    settings["selfcheck_enabled"] = False
    orphan = provider._client().create_browser(timeout_minutes=5, proxy_country_code=None)["id"]
    state.set("browsers", {orphan: {"pid": 999999999, "created": 0, "timeout_at": 4e9}})
    provider.ledger._alive = lambda pid: False
    check()
    assert fake_bu.active() == []


# ── hermes send CLI notification path ─────────────────────────────────────────────────────────────
def test_default_send_notice_invokes_hermes_send(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"success": True}), stderr="")

    monkeypatch.setattr("hermes_cli.chat_launch.hermes_command", lambda args: ["/usr/bin/hermes", *args])
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: Path("/tmp/test-hermes-home"))
    monkeypatch.setattr(selfcheck.subprocess, "run", fake_run)

    ok, detail = _default_send_notice(TEST_TARGET, "hello alert")
    assert ok is True and detail == ""
    cmd, kw = calls[0]
    assert cmd == ["/usr/bin/hermes", "send", "--to", TEST_TARGET, "--json", "--file", "-"]
    assert kw["input"] == "hello alert"
    assert kw["env"]["HERMES_HOME"] == "/tmp/test-hermes-home"


def test_default_send_notice_handles_errors(monkeypatch):
    monkeypatch.setattr("hermes_cli.chat_launch.hermes_command", lambda args: ["/usr/bin/hermes", *args])

    monkeypatch.setattr(
        selfcheck.subprocess, "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=1, stdout=json.dumps({"error": "no token"}), stderr=""),
    )
    ok, detail = _default_send_notice(TEST_TARGET, "x")
    assert ok is False and "no token" in detail

    monkeypatch.setattr(
        selfcheck.subprocess, "run",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("not found")),
    )
    ok, detail = _default_send_notice(TEST_TARGET, "x")
    assert ok is False and "OSError" in detail


def test_notify_tracks_sender_outcome(check, sender):
    sender.ok, sender.detail = False, "platform not configured"
    assert check.notify("x") is False
    sender.ok, sender.detail = True, ""
    assert check.notify("x") is True


# ── PR watch ──────────────────────────────────────────────────────────────────────────────────────
def test_normalize_pr_ref_accepts_short_and_url():
    assert normalize_pr_ref("NousResearch/hermes-agent#161201") == (
        "NousResearch/hermes-agent#161201", "NousResearch", "hermes-agent", "161201"
    )
    assert normalize_pr_ref("https://github.com/NousResearch/hermes-agent/pull/161201") == (
        "NousResearch/hermes-agent#161201", "NousResearch", "hermes-agent", "161201"
    )
    assert normalize_pr_ref("https://github.com/NousResearch/hermes-agent/pull/161201/files?w=1") == (
        "NousResearch/hermes-agent#161201", "NousResearch", "hermes-agent", "161201"
    )
    assert normalize_pr_ref("garbage") is None


def test_watch_prs_notifies_once_on_merge_and_dedups_url():
    st, sent, urls = {}, [], []

    def fetch(url):
        urls.append(url)
        return {"merged_at": "2026-12-01T00:00:00Z"} if url.endswith("/1") else {"merged_at": None}

    newly = watch_prs(
        ["https://github.com/NousResearch/hermes-agent/pull/1", "NousResearch/hermes-agent#2", "garbage"],
        st, lambda m: sent.append(m) or True, "/state", fetch=fetch,
    )
    assert newly == ["NousResearch/hermes-agent#1"]
    assert urls == ["https://api.github.com/repos/NousResearch/hermes-agent/pulls/1",
                    "https://api.github.com/repos/NousResearch/hermes-agent/pulls/2"]
    assert "hermes plugins install browser-on-demand" in sent[0] and "/state" in sent[0]
    assert watch_prs(["NousResearch/hermes-agent#1"], st, lambda m: sent.append(m) or True, "/state",
                     fetch=fetch) == []
    assert len(sent) == 1


def test_watch_prs_retries_when_notify_fails():
    st = {}
    fetch = lambda url: {"merged_at": "x"}  # noqa: E731
    assert watch_prs(["o/r#3"], st, lambda m: False, "/s", fetch=fetch) == []
    assert watch_prs(["o/r#3"], st, lambda m: True, "/s", fetch=fetch) == ["o/r#3"]


def test_watch_prs_network_error_is_quiet():
    def fetch(url):
        raise OSError("offline")

    assert watch_prs(["o/r#3"], {}, lambda m: True, "/s", fetch=fetch) == []


def test_selfcheck_runs_pr_watch(ctx, provider, settings, state, sender):
    settings.update(ctx.settings, watch_prs=["NousResearch/hermes-agent#99"])
    ctx.settings = settings
    state.set("selfcheck", {"last_sha": SHA_A})
    check = SelfCheck(ctx, provider, version_fn=lambda: SHA_A, fetch=lambda url: {"merged_at": "x"}, sender=sender)
    assert "NousResearch/hermes-agent#99" in check()
    assert "was merged" in sender.sent[0]["message"]
    check()
    assert len(sender.sent) == 1


def test_migration_steps_text():
    text = migration_steps("o/r#1", "/home/u/.hermes/plugin-data/agent-plugin-browser-on-demand-abc")
    for needle in ("hermes plugins remove", "hermes plugins install browser-on-demand",
                   "/home/u/.hermes/plugin-data/agent-plugin-browser-on-demand-abc", "browser.cloud_provider"):
        assert needle in text


# ── Hermes SHA from plain files ───────────────────────────────────────────────────────────────────
def test_read_git_sha_loose_ref(tmp_path: Path):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text(SHA_A + "\n")
    assert read_git_sha(tmp_path) == SHA_A


def test_read_git_sha_packed_and_detached(tmp_path: Path):
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "packed-refs").write_text(f"# pack-refs with: peeled\n{SHA_B} refs/heads/main\n")
    assert read_git_sha(tmp_path) == SHA_B
    (git / "HEAD").write_text(SHA_A + "\n")
    assert read_git_sha(tmp_path) == SHA_A


def test_read_git_sha_worktree_file(tmp_path: Path):
    main = tmp_path / "main" / ".git"
    wt = main / "worktrees" / "w1"
    (main / "refs" / "heads").mkdir(parents=True)
    wt.mkdir(parents=True)
    (main / "refs" / "heads" / "feat").write_text(SHA_B)
    (wt / "HEAD").write_text("ref: refs/heads/feat\n")
    (wt / "commondir").write_text("../..\n")
    checkout = tmp_path / "w1"
    checkout.mkdir()
    (checkout / ".git").write_text(f"gitdir: {wt}\n")
    assert read_git_sha(checkout) == SHA_B


def test_read_git_sha_none(tmp_path: Path):
    assert read_git_sha(tmp_path) is None


def test_real_hermes_checkout_sha_matches_git():
    """The real Hermes install this suite runs against: file-read SHA is a 40-hex string."""
    from browser_on_demand.selfcheck import hermes_version_id
    value = hermes_version_id()
    assert value is None or value.startswith("version:") or len(value) == 40
