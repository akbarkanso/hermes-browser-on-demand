---
name: cloud-browser
description: Use when a browser task needs the cloud or the user wants to watch it live.
---

# Local by default, cloud on demand (browser-on-demand)

`browser_exec` sessions run on the **local** browser (free) unless the session name starts with the
cloud prefix (default `cloud`): `session="cloud"`, `session="cloud-shop"`, `session="cloud_2"`.
Those run on a **Browser Use cloud browser** (paid, residential IP, stealth).

## When to use a cloud session

Switch to a `cloud-…` session only when one of these is true:
- the user asks to watch, take over, or get a live link ("let me watch", "send live link", "use cloud");
- a site blocks or fingerprints the local browser (bot wall, 403/429, CAPTCHA loop, "access denied");
- the user explicitly asks for the cloud browser.

Otherwise keep using the default (unnamed or non-cloud) session. Do not move a whole task to the
cloud "just in case": it costs money per minute and per GB.

## How

1. Start (or retry) the work with a distinct task-scoped name:
   `browser_exec(code=..., session="cloud-<short-task-name>")` (e.g. `cloud-shop`, `cloud-reddit-2`).
   Avoid reusing bare `cloud` across unrelated tasks — a cloud browser stopped when an earlier chat
   ended cannot be reattached, so always pick a fresh `cloud-…` name if a reused session errors.
   A cloud session does not share cookies or tabs with the local one; log in again if needed.
2. The first result of a new cloud session carries `live_url` and `browser_note`. If the user wants to
   watch or take over, send them `live_url`. `browser_live_link(session="cloud-…")` fetches it again.
3. The live URL gives full control of that browser. Send it only to the user who asked, never into a
   group chat, a file, or a public place.
4. If the result says `browser_route: local` with "cloud browser failed", the cloud is unavailable
   for that session name; tell the user, then retry once with a new `cloud-…` name or continue locally.
5. Private URLs (localhost, 127.0.0.1, LAN) always open on the local browser, even in a cloud session.
