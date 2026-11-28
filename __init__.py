"""browser-on-demand: local Chromium by default, Browser Use cloud per session, with a live-view link.

Registers (all public plugin surfaces):
- browser provider ``browser-on-demand`` (select with ``browser.cloud_provider: browser-on-demand``);
- ``transform_tool_result`` hook that adds the live-view URL to the first cloud ``browser_exec`` result;
- ``on_session_finalize`` hook that stops cloud browsers when their last owning chat session ends;
- tool ``browser_live_link`` (toolset ``browser``);
- skill ``browser-on-demand:cloud-browser`` (when to switch a session to the cloud);
- idle task ``maintenance``: orphan-browser sweep, and the opt-in after-update self-check / PR watch.
"""

from __future__ import annotations

from pathlib import Path

from . import logfilter
from .live import TOOL_NAME, TOOL_SCHEMA, make_finalize_hook, make_tool_handler, make_transform_hook
from .provider import BrowserOnDemandProvider
from .selfcheck import SelfCheck

PLUGIN_DIR = Path(__file__).resolve().parent


def register(ctx) -> None:
    provider = BrowserOnDemandProvider(lambda key, default: ctx.get_config(key, default), ctx.state)
    ctx.register_browser_provider(provider)

    flt = logfilter.install(lambda: bool(provider.setting("quiet_route_logs", True)))

    def _cleanup() -> None:
        logfilter.uninstall(flt)
        provider.ledger.unregister_atexit()

    if hasattr(ctx, "on_unload"):
        ctx.on_unload(_cleanup)

    ctx.register_hook("transform_tool_result", make_transform_hook(provider.registry, provider.is_cloud_session))
    ctx.register_hook("on_session_finalize", make_finalize_hook(
        provider.registry, provider.close_session, lambda: bool(provider.setting("stop_on_session_end", True))))
    ctx.register_tool(
        name=TOOL_NAME,
        toolset="browser",
        schema=TOOL_SCHEMA,
        handler=make_tool_handler(provider.registry, provider.is_cloud_session, lambda: provider.cloud_prefix),
        description=TOOL_SCHEMA["description"],
        emoji="📺",
    )
    ctx.register_skill("cloud-browser", PLUGIN_DIR / "skills" / "cloud-browser" / "SKILL.md",
                       description="Use when a browser task needs the cloud or the user wants to watch it live.")
    ctx.register_idle_task("maintenance", SelfCheck(ctx, provider), interval_hours=1, min_idle_hours=0,
                           first_run="immediate")
