# Vital Signs — design spec

Self-hosted digital signage. A web UI on a server controls which web pages and info are shown on each monitor attached to a Raspberry Pi.

This document records the decisions already made. Build to it. Where something is marked **Verify on device**, check it on the real hardware before committing to an approach, and record what you found in `docs/`.

## 1. Environment

| Part | Detail |
|---|---|
| Server | Ubuntu LXC on Proxmox, runs `vitalsigns-server` |
| Client | Raspberry Pi 5 on Raspberry Pi OS desktop, runs `vitalsigns-agent` |
| Displays | 2 × LG ultrawide in portrait, 1080 × 2560 each, side by side (left and right) |
| Network | LAN and Tailscale only. Server sits behind a Zoraxy reverse proxy. The signed-in admin UI is also public through a Cloudflare tunnel; screens, agents and the control API stay on the LAN (`auth.tunnel_allowed()`) |
| Repo | `github.com/marctew/vital-signs` |

Design for multiple Pis and any number of displays per Pi from the start, even though there is one Pi with two displays today.

## 2. Architecture

- The **server** is the single source of truth: displays, content, playlists, assignments, local pages, admin UI and API.
- The **agent** is a small Python service on the Pi. It launches and supervises one Chromium window per monitor and makes each one show what the server says it should.
- The agent drives Chromium over the **Chrome DevTools Protocol (CDP)**. Content is never iframed, so any URL works and logins persist.
- Communication is **REST only**. The agent polls the server roughly every 2 seconds. There is no WebSocket and no MQTT.
- Everything the agent displays is a URL. Local pages, uploads and external sites all look the same to it.

## 3. Repository layout

One monorepo, cloned in full on both devices. Each device runs only its own install script.

```
vital-signs/
  server/     Flask app, admin UI, API, database models
  agent/      Pi-side Python agent
  shared/     API contract and protocol version, used by both sides
  pages/      Version-controlled local pages (one folder per page)
  deploy/     install-server.sh, install-agent.sh, update.sh, systemd units
  docs/       Findings from on-device verification, setup notes
  CLAUDE.md
  DESIGN.md
```

- Runtime data (database, uploaded pages, config with secrets, Chromium profiles) lives outside the tracked tree or is gitignored. Ship example config files.
- Updating either device is `deploy/update.sh`: pull, install dependencies, restart the service.
- The agent reports its git SHA and protocol version on every poll. The UI shows when an agent is out of step with the server.

## 4. Server

**Stack:** Flask, SQLite, server-rendered templates with a little vanilla JS. No frontend build step. Runs as a plain systemd service, no Docker.

### Data model

- **Agent** — a Pi. Identified by hostname, auto-registers on first poll. Stores last seen time, git SHA, protocol version.
- **Display** — one monitor on an agent. Identified by agent plus output connector name (for example `HDMI-A-1`). Has a friendly name (`left`, `right`), last screenshot, and the resolution and orientation the agent reports for it. Nothing may assume 1080 × 2560 portrait: other Pis will have a single landscape screen or a different resolution. A display also has its own zoom multiplier, applied on top of each content item's zoom, so the same item can be reused across screens of different sizes.
- **Content item** — a URL plus rendering settings: zoom level, refresh interval, optional injected CSS. The URL can be external, a repo page or an uploaded page.
- **Playlist** — an ordered list of content items, each with a duration. A playlist of one item is a static screen.
- **Assignment** — which playlist a display is showing.
- **Override** — a temporary "show this URL on this display for N minutes", after which the display returns to its assignment.

### Agent API

The model is desired state plus a small command queue.

- **Poll** — the agent sends its identity, versions and per-display status. The server replies with the desired state for each display and a revision number, so an unchanged poll is cheap.
- **Commands** — one-shot actions (identify, reload, screenshot now) are queued per agent, delivered in the poll response and acknowledged by the agent.
- **Screenshots** — the agent uploads a thumbnail per display periodically and on content change.
- **Errors** — the agent reports page load failures so the UI can flag them.
- Agent requests carry a shared token from the agent's config file.

### Control API

REST endpoints for Home Assistant and n8n: list displays, assign a playlist, push an override, clear an override, trigger identify or reload. Same operations the UI uses. No auth in v1 beyond being LAN-only, but structure it so a token can be added.

### Admin UI

- Dashboard: every display with its live screenshot, current item, agent status and version drift.
- Manage content items, playlists and assignments.
- Push and clear overrides.
- Per-display actions: identify, reload.
- Local pages: list, upload, delete.

### Local pages

- Each page is a folder with an `index.html` and its assets, served at `/pages/<name>/`.
- Two sources, both scanned and offered in the UI as content automatically:
  - `pages/` in the repo, for pages built properly and deployed by `git pull`.
  - A data folder outside the repo, for pages uploaded through the UI as a zip or single HTML file.
- Uploads must be unpacked safely (no path traversal, sensible size limit).
- Provide a shared base stylesheet that is responsive: sized in viewport units with portrait and landscape layouts, so a page works on any display. 1080 × 2560 portrait is the primary target, not the only one.
- The agent appends the display's name, width, height and orientation as query parameters when loading a local page, so a page can adapt beyond what CSS can do.
- Pages can take query parameters so one page can be reused with different settings per display.
- **Data proxy:** pages fetch external data through the server, which avoids CORS and keeps API keys out of page source. Sources are named and configured server-side with their secrets. It must not be an open "fetch any URL" proxy.

## 5. Agent

**Stack:** Python, run as a systemd user service inside the Pi's graphical session, with desktop autologin enabled.

### Chromium

- One Chromium instance per display, each with its own persistent profile directory and its own CDP port bound to localhost.
- Launched in kiosk mode with crash-restore prompts, first-run screens and info bars suppressed.
- Persistent profiles keep site logins across restarts.

### Window placement

Each window must always land fullscreen on its own monitor. Left is always left.

- Raspberry Pi OS uses Wayland (labwc), where applications cannot position their own windows.
- **Preferred approach:** run Chromium under XWayland so `--window-position` is honoured. Place one window at the origin of each output, let kiosk mode fullscreen it there, then read the window bounds back over CDP and relaunch if wrong.
- **Fallback:** give each Chromium a distinct class and use labwc window rules to send it to a named output and fullscreen it.
- **Verify on device:** which approach actually works on the installed OS, labwc and Chromium versions. Document the result.

### Display mapping

- Displays are keyed on connector name, which is tied to the physical port and stable across reboots. Do not key on monitor model or serial, the two monitors are identical.
- Agent config maps connector to friendly name. **Verify on device:** the actual connector names.
- Agent config lists one or more outputs, each with its own rotation and position. A Pi with a single landscape screen is a config with one entry and no rotation. The install script must not assume two outputs or portrait.
- Output position and rotation are pinned in the compositor config from those settings, not handled in the browser. The install script sets this up.
- The agent reads each output's actual resolution and orientation at startup and reports them to the server.
- On startup the agent waits until every configured output is detected before launching any window.
- **Identify:** on command, each display shows its friendly name in large text for a few seconds.

### Playback

- Each playlist item is preloaded in its own tab. The agent rotates by switching the active tab, so there is no white flash or load wait.
- Each item reloads on its own refresh interval.
- Zoom and injected CSS are applied per item.
- An override takes over the display immediately and the playlist resumes when it expires.

### Resilience

- The last known desired state is cached on disk. The agent starts from the cache after a reboot and keeps running if the server is unreachable.
- If a page fails to load, skip to the next item and report it.
- A watchdog relaunches Chromium if it exits or stops responding over CDP.

### Remote access

Install wayvnc so sites can be logged in to once by remoting in. **Verify on device:** that it works alongside the chosen window placement approach.

## 6. Scope

**v1**

- Agent registration, polling and cached state
- Correct fullscreen placement on both monitors, with identify
- Content items, playlists with preloaded tab rotation, assignments
- Temporary overrides
- Per-item zoom, refresh interval and CSS injection
- Screenshot previews in the dashboard
- Local pages from the repo and from uploads, base stylesheet, data proxy
- Control API for Home Assistant and n8n
- Install and update scripts, systemd units

**v2, do not build yet but do not block**

- Split zones within one display (two or three stacked panes)
- Time-based schedules for assignments
- Scheduled screen power on and off
- Home Assistant integration beyond plain REST
- Update triggered from the UI
- Auth on the admin UI and control API

## 7. Suggested build order

1. On-device verification: connector names, rotation, window placement approach, wayvnc. Write up in `docs/`.
2. Agent prototype with hardcoded URLs: two kiosk windows on the right monitors, driven over CDP, surviving a reboot.
3. Shared API contract, then server skeleton: models, agent poll endpoint, registration.
4. Agent reconciles against server state, with caching and the watchdog.
5. Admin UI: content, playlists, assignments, dashboard with screenshots.
6. Playlist rotation with preloaded tabs, per-item settings, failure handling.
7. Overrides, identify and reload commands, control API.
8. Local pages: serving, upload, base stylesheet, data proxy, one example page.
9. Deploy scripts, systemd units, README for a fresh install on both devices.

## 8. Done means

- After a cold boot of the Pi with no keyboard attached, both monitors come up fullscreen on the correct sides showing their assigned playlists.
- Changing an assignment in the UI changes the screen within a few seconds.
- An override pushed over the API appears, then the playlist resumes on its own.
- Stopping the server leaves the screens running. Killing Chromium brings it back.
- A new page dropped into `pages/` and pulled on the server shows up as selectable content.
- A fresh LXC and a fresh Pi can each be set up from the repo with one install script.

## 9. Built since v1

Sections 1 to 8 are the original spec. This section records what was added afterwards and the decisions that changed. Details of each API are in `shared/API.md`; how to use each feature is in `README.md`.

### Decisions that changed

- **Content is iframed in one place.** Section 2 says content is never iframed. Split screens are the exception, chosen on 2026-10-04: a split screen is a server page that shows other content items in iframes on a grid. The agent removes frame-blocking response headers for those tabs. The cost is that sites needing a login may not stay signed in inside a pane.
- **Screenshots are full resolution.** Scaled captures made the real screens flash, so the agent captures without scaling.
- **The cursor is hidden by the compositor, not the page.** Chromium's cursor changes do not reach the pointer under XWayland on labwc.

### From the v2 list

- **Split zones**: built as split screens on a 2 x 4 (portrait) or 4 x 2 (landscape) grid, with a drag-and-drop editor. A 3 x 2 grid was added later for e-ink panels.
- **Time-based schedules for assignments**: "playlists by time", a playlist shown while a named schedule is active.
- **Scheduled screen power**: named schedules assigned to displays, a manual on/off override that holds until the next scheduled change, and a weekly timeline.
- **Update triggered from the UI**: "Update all" runs `deploy/update.sh` on the server and every agent.
- **Auth**: optional admin password (`python -m server set-password`) and a control API token.
- **Home Assistant integration beyond plain REST**: built over MQTT discovery (`server/ha_mqtt.py`): each Pi and display is a device, and each display has a Notice to send words to.

### Not in the original spec

- **Modules**: configurable local pages (clock, calendar, RSS, Plex now playing, weather, Frigate cameras, 3D printers, SABnzbd queue, SafeHarbour backups, Home Assistant sensors). A module is a page folder with a `module.json`; each use is a content item with its own settings, and the server fetches outside data so addresses and tokens stay off the page.
- **Flights overhead module**: a live map from free ADS-B sources (adsb.lol, airplanes.live) rather than Flightradar24, whose Gold plan has no API and whose paid API charges per flight. Spec in `docs/specs/flights-module.md`. The map uses OpenStreetMap tiles with CSS filters for the dark style, because CARTO's free basemaps now need a key. The data source sits behind one function so a local receiver (readsb / tar1090) can be added without changing the page.
- **Stand-in pages for split panes**: a pane whose module can report "nothing to show" can hide, or show another content item in its place (`split_panes.fallback_id`). Both stay loaded in the pane's own iframes, so the swap is a fade with no load wait. Built on 2026-11-13 for split panes only; a module shown full screen on a display is not swapped.
- **A module may change a common option's default** (background, accent) by listing an option with the same key in its `module.json`; Backups uses SafeHarbour's graphite accent this way.
- **SafeHarbour's current file name is stripped on the server** unless the Backups item's "show the file" option is ticked, as SABnzbd names are.
- **SABnzbd category privacy is enforced on the server**: download names and categories outside the categories an item allows never leave `server/modules.py`, so they are not in the page, the API reply, screenshots' source or the module cache.
- **Per-display page** in the admin UI, with the dashboard as an overview.
- **Content previews**: the latest screenshot of each content item, taken when a display shows it.
- **Next / Previous** per display, **VNC here** (points wayvnc at a display), and idle cursor hiding.
- **Backups**: nightly, with a restore script.
- **Automated tests** under `tests/`.

### E-ink displays (TRMNL)

Added on 2026-11-17. Spec, with what changed while building it: `docs/specs/trmnl-eink.md`.

- **A second kind of display.** A TRMNL e-ink device is an agent with one display of `kind = 'eink'`. It calls its firmware's own API at the site root (`server/device_api.py`), not the agent API, and proves itself with its MAC address and a key. REST only, as for the Pi.
- **The server renders.** Section 2 says the agent drives Chromium; an e-ink device cannot, so the server draws its pages in a headless Chromium (Playwright) and sends an indexed PNG in the panel's inks (`server/eink.py`). This is the one place the server runs a browser.
- **The server decides what is current.** A Pi rotates its playlist and applies schedules itself, on its own clock. For e-ink the server does both, on the server's clock, because the device only asks "what now?" when it wakes.
- **Screen power schedules mean wake hours** for an e-ink display.
- **Adoption.** A new device is pending until Adopt is pressed, and gets nothing but a picture saying so. Its key is given out only while it is pending, or for a few minutes after Re-pair.
- **Overrides can be words or a photo** (`server/messages.py`): the server keeps the message on the override and serves it at `/pages/on-screen/?m=<token>`, which is LAN only, unguessable, and gone when the override is. To a Pi it is one more local page, so agents needed no change.
- **Overrides can name a content item**, for every kind of display. The item brings its zoom and CSS.
- **A chart library.** The battery chart is the admin UI's first chart. Per `DESIGN-SPEC.md` 11 it is Apache ECharts with the shared theme; the pinned file is kept in `server/static/vendor/` (see `VERSIONS` there), since this app has no build step to fetch it.

### Pixel clocks (AWTRIX)

Started on 2026-12-09. Spec: `docs/specs/awtrix.md`.

- **A third kind of display.** An AWTRIX 3 clock is an agent with one display of `kind = 'awtrix'`, added by its address (the firmware never calls in). The server calls the clock's HTTP API from `server/awtrix.py`; a background thread reads its stats.
- **The clock rotates, the server keeps the set right.** Each playlist item becomes a custom app on the clock, drawn by a small server-side "glance" per module (`server/glances.py`), and the firmware rotates and scrolls them itself. A Pi rotates on its own clock and e-ink on the server's; a pixel clock on its own firmware.
- **Icons are 8 x 8 pixel art in the code**, sent inline as base64 JPEG with each app, so nothing depends on an icon gallery or on uploading files to the clock.
- **Built so far:** adding and forgetting a clock, its readings, a live view of its matrix (`/api/screen`), a test panel, and playlists, rules, overrides and screen power with glances for Weather, Bins, Countdown, Notice, Board and Home Assistant sensors. Control Room alerts are the spec's next step.

### Data model additions

`power_schedules` (named periods), `display_schedules` (screen power), `playlist_rules` (playlists by time), `split_panes` (grid placement, `autohide`, `fallback_id`), and on `content_items`: `kind` (`url`, `split` or `module`), `module` and `config`. For e-ink: `eink_devices`, `eink_logs`, `eink_renders`, `displays.kind`, `overrides.content_id`, and on `content_items`: `eink_ready`, `eink_dither`, `eink_refresh`. For pixel clocks: `awtrix_devices`. Older databases are upgraded on start by `server/db.py`.
