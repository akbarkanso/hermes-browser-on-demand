"""After-update self-check and upstream-PR watch (opt-in: ``selfcheck_enabled: true``).

Runs as an idle task (``ctx.register_idle_task``), i.e. in gateway housekeeping and at CLI startup,
at most hourly. Each run:

1. Watches the PRs in ``watch_prs`` (GitHub REST, unauthenticated). The first time one is merged it
   sends the "Moving to the catalog/upstream version" steps once to ``selfcheck_notify``.
2. Reads the Hermes checkout SHA (file reads under the Hermes install; no git subprocess). When it
   differs from the last SHA that passed, runs a smoke test through ``browser_exec``: one local
   session and one cloud session (about 1 cent), compares their public IPs, then stops the cloud
   browser. Success is silent and records the SHA. Failure notifies once per SHA, and the test is
   retried on later ticks at most 3 times per SHA.

Notifications invoke Hermes's own public ``hermes send`` CLI (via ``hermes_cli.chat_launch.hermes_command``)
for the active profile, using the profile's existing platform credentials with no LLM turn.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

STATE_KEY = "selfcheck"
MAX_ATTEMPTS_PER_SHA = 3
LOCAL_SESSION = "bod-selfcheck-local"
IP_URL = "https://api.ipify.org?format=json"
SMOKE_CODE = (
    "# browser-on-demand self-check: read the public IP\n"
    f"new_tab({IP_URL!r})\n"
    "wait_for_load()\n"
    "print('BOD_IP=' + str(js('document.body.innerText')))\n"
)
_IP_RE = re.compile(r"BOD_IP=.*?\"ip\"\s*:\s*\"([0-9a-fA-F:.]+)\"")
_PR_SHORT_RE = re.compile(r"^([\w.-]+)/([\w.-]+)#(\d+)$")
_PR_URL_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#].*)?$")
_MAX_GH_BYTES = 1_000_000
_SEND_TIMEOUT_S = 30.0


def _user_agent() -> str:
    try:
        from hermes_cli.version_info import hermes_user_agent
        return hermes_user_agent("hermes-browser-on-demand")
    except Exception:
        return "hermes-browser-on-demand"


def normalize_pr_ref(raw: Any) -> Optional[tuple[str, str, str, str]]:
    """Parse ``owner/repo#123`` or ``https://github.com/owner/repo/pull/123``.

    Returns ``(canonical, owner, repo, number)`` or ``None`` if unrecognized.
    """
    text = str(raw or "").strip()
    match = _PR_SHORT_RE.match(text) or _PR_URL_RE.match(text)
    if not match:
        return None
    owner, repo, number = match.groups()
    return f"{owner}/{repo}#{number}", owner, repo, number


# ── Hermes version ────────────────────────────────────────────────────────────────────────────────
def _git_dir(root: Path) -> Optional[Path]:
    dot = root / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():  # worktree / submodule: "gitdir: <path>"
        text = dot.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            path = Path(text[len("gitdir:"):].strip())
            return path if path.is_absolute() else (root / path).resolve()
    return None


def read_git_sha(root: Path) -> Optional[str]:
    """HEAD commit of the git checkout at ``root`` via plain file reads, or None."""
    try:
        gdir = _git_dir(root)
        if gdir is None:
            return None
        head = (gdir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40,64}", head) else None
        ref = head[len("ref:"):].strip()
        common = gdir
        commondir = gdir / "commondir"
        if commondir.is_file():
            common = (gdir / commondir.read_text(encoding="utf-8").strip()).resolve()
        for base in (gdir, common):
            ref_file = base / ref
            if ref_file.is_file():
                return ref_file.read_text(encoding="utf-8").strip()
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.strip().split(" ", 1)
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except OSError:
        return None
    return None


def hermes_version_id() -> Optional[str]:
    """Hermes checkout SHA, else ``version:<x>`` for a non-git install, else None."""
    try:
        import hermes_constants
        sha = read_git_sha(Path(hermes_constants.__file__).resolve().parent)
        if sha:
            return sha
    except Exception:
        pass
    try:
        from importlib.metadata import version
        return f"version:{version('hermes-agent')}"
    except Exception:
        return None


# ── smoke test ────────────────────────────────────────────────────────────────────────────────────
def _parse_exec(raw: Any) -> tuple[bool, str, Optional[str]]:
    """``(success, detail, ip)`` from a browser_exec result string."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return False, f"non-JSON result: {str(raw)[:200]}", None
    if not isinstance(data, dict):
        return False, f"unexpected result: {str(raw)[:200]}", None
    if data.get("error"):
        return False, str(data["error"])[:300], None
    output = str(data.get("output") or "")
    match = _IP_RE.search(output)
    ip = match.group(1) if match else None
    if not data.get("success", False):
        detail = (data.get("stderr") or output or "browser_exec failed")
        return False, str(detail)[:300], ip
    if not ip:
        return False, f"no IP in output: {output[:200]}", None
    return True, "ok", ip


def run_smoke_test(dispatch: Callable[..., str], provider: Any) -> tuple[bool, str]:
    """Local + cloud browser_exec round trip; always stops the cloud browser it caused."""
    # Unique cloud session per run so retries never hit a stale cached CDP endpoint from an earlier stop.
    cloud_session = f"{provider.cloud_prefix}-bod-selfcheck-{uuid.uuid4().hex[:8]}"
    try:
        raw = dispatch("browser_exec", {"code": SMOKE_CODE, "session": LOCAL_SESSION}, task_id="bod-selfcheck")
        ok, detail, local_ip = _parse_exec(raw)
        if not ok:
            return False, f"local session failed: {detail}"
        if provider.registry.lookup(LOCAL_SESSION) is not None:
            return False, "local session unexpectedly created a cloud browser"

        raw = dispatch("browser_exec", {"code": SMOKE_CODE, "session": cloud_session}, task_id="bod-selfcheck")
        entry = provider.registry.lookup(cloud_session)
        if entry is None:
            return False, ("cloud session never reached this provider; is browser.cloud_provider "
                           "set to browser-on-demand?")
        if entry.get("route") != "cloud":
            return False, f"cloud browser create failed: {entry.get('error')}"
        if not entry.get("live_url"):
            return False, "cloud browser has no live URL"
        ok, detail, cloud_ip = _parse_exec(raw)
        if not ok:
            return False, f"cloud session failed: {detail}"
        if cloud_ip == local_ip:
            return False, f"cloud session used the local IP {local_ip}"
        return True, f"local {local_ip}, cloud {cloud_ip}"
    except Exception as e:
        return False, f"smoke test crashed: {type(e).__name__}: {e}"
    finally:
        entry = provider.registry.lookup(cloud_session)
        if entry and entry.get("browser_id") and not entry.get("closed"):
            provider.close_session(entry["browser_id"])
        provider.ledger.sweep_orphans()


# ── PR watch ──────────────────────────────────────────────────────────────────────────────────────
def _http_get_json(url: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": _user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # public, unauthenticated GitHub API
        return json.loads(resp.read(_MAX_GH_BYTES).decode("utf-8"))


def migration_steps(pr: str, state_dir: str) -> str:
    return (
        f"browser-on-demand: {pr} was merged. Move to the catalog/upstream version:\n"
        "1. hermes plugins list   (note the installed name of browser-on-demand)\n"
        "2. hermes plugins remove <installed-name>\n"
        "3. hermes plugins install browser-on-demand --enable\n"
        "4. Keep browser.cloud_provider: browser-on-demand and the plugins.entries.browser-on-demand "
        "settings. If the merged PR is an upstream core hook, update Hermes first (hermes update) and "
        "follow the plugin README for the version that uses it.\n"
        f"5. Delete the old plugin state: {state_dir}\n"
        "6. Confirm: hermes plugins list shows it from the catalog, and a browser_exec session named "
        "cloud-test returns a live_url."
    )


def watch_prs(prs: list, state: dict, notify: Callable[[str], bool], state_dir: str,
              fetch: Callable[[str], Any] = _http_get_json) -> list[str]:
    """Notify once per merged PR. Returns the PRs newly notified (normalized ``owner/repo#number``)."""
    done = set(state.get("prs_notified") or [])
    newly: list[str] = []
    for raw_pr in prs or []:
        parsed = normalize_pr_ref(raw_pr)
        if not parsed:
            continue
        pr, owner, repo, number = parsed
        if pr in done:
            continue
        try:
            data = fetch(f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}")
        except Exception as e:
            logger.info("browser-on-demand: PR watch for %s failed: %s", pr, e)
            continue
        if isinstance(data, dict) and data.get("merged_at"):
            if notify(migration_steps(pr, state_dir)):
                done.add(pr)
                newly.append(pr)
    state["prs_notified"] = sorted(done)
    return newly


# ── notification via public `hermes send` CLI ─────────────────────────────────────────────────────
def _default_send_notice(target: str, message: str) -> tuple[bool, str]:
    """Deliver ``message`` to ``target`` via Hermes's public ``hermes send`` CLI (profile-scoped)."""
    try:
        from hermes_cli.chat_launch import hermes_command
        cmd = hermes_command(["send", "--to", target, "--json", "--file", "-"])
    except Exception as e:
        return False, f"hermes_command unavailable: {e}"
    env = dict(os.environ)
    try:
        from hermes_constants import get_hermes_home
        env["HERMES_HOME"] = str(get_hermes_home())
    except Exception:
        pass
    try:
        proc = subprocess.run(
            cmd, input=message, text=True, capture_output=True,
            timeout=_SEND_TIMEOUT_S, check=False, env=env,
        )
    except Exception as e:
        return False, f"hermes send failed: {type(e).__name__}: {e}"
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    try:
        data = json.loads(stdout) if stdout else {}
    except ValueError:
        data = None
    if proc.returncode == 0 and isinstance(data, dict) and not data.get("error") and (
        data.get("success") or data.get("skipped")
    ):
        return True, ""
    if isinstance(data, dict) and data.get("error"):
        return False, str(data["error"])[:300]
    return False, (stderr or stdout or f"exit {proc.returncode}")[:300]


# ── the idle task ─────────────────────────────────────────────────────────────────────────────────
class SelfCheck:
    def __init__(
        self,
        ctx: Any,
        provider: Any,
        *,
        version_fn: Callable[[], Optional[str]] = hermes_version_id,
        fetch: Callable[[str], Any] = _http_get_json,
        sender: Callable[[str, str], tuple[bool, str]] = _default_send_notice,
    ):
        self._ctx = ctx
        self._provider = provider
        self._version = version_fn
        self._fetch = fetch
        self._sender = sender

    def notify(self, message: str) -> bool:
        target = str(self._provider.setting("selfcheck_notify", "") or "").strip()
        if not target:
            logger.warning("browser-on-demand self-check: %s (no selfcheck_notify target set)", message)
            return False
        try:
            ok, detail = self._sender(target, message)
        except Exception as e:
            logger.warning("browser-on-demand self-check: notification failed: %s", e)
            return False
        if not ok:
            logger.warning("browser-on-demand self-check: notification refused: %s", detail)
        return bool(ok)

    def __call__(self, run: Any = None) -> Optional[str]:
        provider = self._provider
        provider.ledger.sweep_orphans()
        if not provider.setting("selfcheck_enabled", False):
            return "self-check disabled"
        state = dict(self._ctx.state.get(STATE_KEY, {}) or {})
        try:
            state_dir = str(self._ctx.state.data_dir)
        except Exception:
            state_dir = "$HERMES_HOME/plugin-data/agent-plugin-browser-on-demand-*"
        watched = provider.setting("watch_prs", []) or []
        newly = watch_prs(watched if isinstance(watched, list) else [watched], state, self.notify, state_dir,
                          fetch=self._fetch)

        summary = f"PRs notified: {', '.join(newly)}" if newly else ""
        sha = self._version()
        if not sha:
            summary = summary or "Hermes version unknown; smoke test skipped"
        elif sha != state.get("last_sha"):
            attempts = dict(state.get("attempts") or {})
            tried = int(attempts.get(sha, 0))
            if tried < MAX_ATTEMPTS_PER_SHA:
                ok, detail = run_smoke_test(self._ctx.dispatch_tool, provider)
                if ok:
                    state["last_sha"] = sha
                    state["last_ok_at"] = time.time()
                    state["attempts"] = {}
                    state["failed_notified"] = []
                    summary = f"smoke test passed for {sha[:12]} ({detail})"
                else:
                    attempts[sha] = tried + 1
                    state["attempts"] = attempts
                    notified = list(state.get("failed_notified") or [])
                    if sha not in notified and self.notify(
                            f"browser-on-demand self-check FAILED after Hermes update to {sha[:12]} "
                            f"(attempt {tried + 1}/{MAX_ATTEMPTS_PER_SHA}): {detail}"):
                        notified.append(sha)
                    state["failed_notified"] = notified[-10:]
                    summary = f"smoke test failed for {sha[:12]}: {detail}"
            else:
                summary = summary or f"smoke test gave up on {sha[:12]} after {MAX_ATTEMPTS_PER_SHA} attempts"
        else:
            summary = summary or "Hermes unchanged"
        self._ctx.state.set(STATE_KEY, state)
        return summary[:300]
