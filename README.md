# browser-on-demand

A Hermes browser provider: every `browser_exec` session runs on Hermes's **local Chromium (free)**,
unless the session name asks for the cloud. Those sessions run on **[Browser Use](https://browser-use.com)**
and the agent gets the browser's **live-view URL**, so you can watch or take over from a phone.

| `browser_exec(session=...)` | Runs on |
|---|---|
| none, `research`, `cloudflare-x` | local Chromium (Hermes's own local session) |
| `cloud`, `cloud-shop`, `cloud_2` | Browser Use cloud browser + `live_url` in the first result |
| any session, private URL (`localhost`, `127.0.0.1`, LAN) | local (Hermes's hybrid sidecar) |

The plugin ships a skill (`browser-on-demand:cloud-browser`) that tells the agent when to switch:
you ask to watch or for a live link, a site blocks the local browser, or you ask for the cloud.

## Install

```bash
hermes plugins install akbarkanso/hermes-browser-on-demand --enable
# BROWSER_USE_API_KEY must be in your Hermes env (~/.hermes/.env); the installer prompts for it.
hermes config set browser.cloud_provider browser-on-demand
```

Requires Hermes >= 0.23.3. No Python dependencies (stdlib HTTP).

## Config

All optional, under `plugins.entries.browser-on-demand.settings` in `config.yaml`:

| key | default | meaning |
|---|---|---|
| `cloud_prefix` | `cloud` | Session names equal to it, or starting with it plus `-`/`_`, go to the cloud. |
| `cloud_timeout_minutes` | `30` | Server-side lifetime of each cloud browser (1-240). |
| `proxy_country_code` | `us` | Browser Use residential proxy country; `none` disables the proxy. |
| `stop_on_session_end` | `true` | Stop a cloud browser when the last chat session that used it ends. Needed for `hermes chat -q`, whose tools run in an auto-started gateway that outlives the chat. |
| `quiet_route_logs` | `true` | Drop the expected "falling back to local" warnings (see below). |
| `selfcheck_enabled` | `false` | Smoke-test local + cloud after each Hermes update (about 1 cent). |
| `selfcheck_notify` | `""` | `hermes send` target for failures and PR-merge notices, e.g. `telegram:123456789`. |
| `watch_prs` | `[]` | PRs to watch (`owner/repo#123` or full GitHub PR URL); a merge sends the migration steps once. |

## Cost and cleanup

Cloud browsers bill per minute plus proxy data (residential proxy about $5/GB; a typical short
task is about $0.03). Every cloud browser is stopped:
1. when the last chat session that used it ends (`on_session_finalize`, when `stop_on_session_end: true`);
2. when Hermes closes the session (`close_session`, idle reaper, `emergency_cleanup`);
3. at process exit, by the plugin's own `atexit` handler;
4. by a sweep (first cloud create of a process, and hourly via an idle task) of browsers whose
   owning Hermes process died;
5. by Browser Use itself when the server-side `timeout` set at creation runs out.

## Privacy and disclosure

- **Network:** cloud sessions talk to `api.browser-use.com` (create/stop/list browsers) with your
  `BROWSER_USE_API_KEY`, read through Hermes's `get_secret`. Pages you open in a cloud session load in
  Browser Use's infrastructure. Local sessions make no third-party calls.
  Recommended: turn on Browser Use's self-service **Zero Data Retention** in its dashboard.
- **Live URL:** it gives full control of that browser. The agent is told to send it only to you.
  It is added to the tool result, so it is stored in your session history like any tool output.
- **Self-check (opt-in, off by default):** runs `browser_exec` twice (local + cloud, reads your IP
  from `api.ipify.org`), and unauthenticated `api.github.com` PR lookups for `watch_prs`. It reads the
  Hermes checkout's `.git/HEAD` files to detect updates, and delivers failure / PR-merge notices by
  invoking Hermes's own `hermes send --to <selfcheck_notify>` CLI for the active profile (no new
  credentials, no LLM turn).
- **State:** a ledger of open cloud browser ids and self-check status in Hermes's hashed plugin data
  directory (`$HERMES_HOME/plugin-data/agent-plugin-browser-on-demand-*/state.json`). No credentials
  are stored.
- **Logging filter:** see next section.

## How local routing works (and the logging filter)

Hermes has no public "serve this session locally" provider API yet. For a non-cloud session the
provider raises a private `RouteLocal` error from `create_session`; Hermes then builds exactly the
local Chromium session it would build without any provider (marked internally as a cloud fallback,
which only changes logging). Hermes logs each of these as a provider failure (one WARNING with a
traceback per new local session, one per `browser_exec` call). With `quiet_route_logs: true` the plugin
adds a standard `logging.Filter` to the `browser.session` (current Hermes), `tools.browser_session`
(older Hermes) and `tools.browser_use_cli` loggers that
drops **only** records carrying the `browser-on-demand:route-local` marker (and removes it on plugin
unload). Note: in `plugins.isolation: host` mode, the filter runs in the plugin-host child process and
cannot silence warnings logged in the Hermes process. Real cloud failures are always logged, and the
agent is told in the tool result ("cloud browser failed ... runs LOCAL").

Proposed upstream hook (would remove both the raise and the filter): let `create_session` return
`None` to mean "serve this key locally", unflagged.

## Moving to the catalog/upstream version

The catalog entry is proposed in draft PR
[NousResearch/hermes-agent#161201](https://github.com/NousResearch/hermes-agent/pull/161201). To be
told when it merges, enable the self-check and add the PR to `watch_prs` (accepts `owner/repo#number`
or a full GitHub PR URL):

```bash
hermes config set plugins.entries.browser-on-demand.settings.selfcheck_enabled true
hermes config set plugins.entries.browser-on-demand.settings.selfcheck_notify telegram:<your-chat-id>
hermes config set plugins.entries.browser-on-demand.settings.watch_prs '["NousResearch/hermes-agent#161201"]'
```

When the catalog entry (or an upstream hook) is merged, and `watch_prs` lists that PR, the self-check
messages you these steps once (including your exact plugin data directory path):

1. `hermes plugins list` and note the installed name of this git-installed plugin.
2. `hermes plugins remove <installed-name>`
3. `hermes plugins install browser-on-demand --enable`
4. Keep `browser.cloud_provider: browser-on-demand` and the `plugins.entries.browser-on-demand`
   settings. For an upstream core hook, run `hermes update` first and follow this README's newer version.
5. Delete the old plugin data directory (`$HERMES_HOME/plugin-data/agent-plugin-browser-on-demand-*/`,
   exact path printed in the merge notice).
6. Confirm: `hermes plugins list` shows it from the catalog, and a `browser_exec` session named
   `cloud-test` returns a `live_url`.

## Development

```bash
uv pip install --python ~/.hermes/hermes-agent/venv/bin/python --target .testdeps pytest
PYTHONPATH=.testdeps ~/.hermes/hermes-agent/venv/bin/python -m pytest tests   # no network, BU mocked
hermes plugins validate . --install-deps
```

MIT licensed.
