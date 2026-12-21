# Spec: AWTRIX pixel clocks (Ulanzi TC001)

Make an AWTRIX 3 pixel clock a display in Vital Signs. It shows playlists, overrides and schedules like a Pi screen or a TRMNL. Each module it can show is drawn as a "glance": a few characters and an 8 x 8 icon on a 32 x 8 matrix. It also turns Control Room's open incidents and boot runs into alerts on the clock. Pressing the middle button on the clock acknowledges an incident in Control Room.

Read `CLAUDE.md`, `DESIGN.md` and `docs/specs/trmnl-eink.md` first. This is the third kind of display and follows the e-ink pattern: a device that isn't a Pi, driven by a thread in the server. It changes nothing in the Pi agent, the agent protocol or the e-ink code, beyond sharing the "what should be showing" logic.

## Changed during the build

Building started on 2026-12-09 with a first slice of phase 1, so the clock could be tried before the playlist engine is written. The code is the reference.

- **Built, 2026-12-09:** `awtrix_devices` (only the columns needed: address, login, MQTT prefix, stats, `last_ok`, `last_error`, `failed_at`, `pushed`), adding and forgetting a clock, renaming it and changing its address or login, its readings on the dashboard and display page, and the background thread (`awtrix.Poller`).
- **Live view.** The dashboard card and display page draw the matrix from `GET /api/screen` (the firmware's list of pixel colours), about once a second on the display page and every 3 seconds on the dashboard, only while the page is visible. This replaces the "drawing of the last pushed body" idea in Admin UI: it shows what the clock really shows, built-in apps included.
- **Test panel** on the display page: custom app, notification, indicators, built-in apps, screen power, previous/next/switch, stats/loop/effects/transitions, and any `/api/…` call (paths checked against a list; never anything else on the device). Each call is logged with what was sent and the reply. Apps it creates are kept in `pushed["test"]` so **Clear test apps** can delete them; names like `vs12` are refused there because playlist items use them.
- **The password is stored in `awtrix_devices`**, in the database under the data folder, not in the settings table. Revisit if the settings page gains a secrets store.
- **Playlists, built 2026-12-21** (the rest of phase 1, changed by what the clock showed: `docs/on-device-verification.md`):
  - **Icons are inline.** The firmware takes a base64 **JPEG** in `icon` (PNG and GIF are ignored), so `server/glances.py` draws its icons as 8 x 8 pixel art and sends them with each app. Nothing is uploaded to the clock and `server/static/awtrix-icons/` was not needed.
  - **Order by re-creating.** The firmware ignores `pos` and adds a new app at the end of its rotation. When the playlist's order or its set of apps changes, the server deletes all of its own apps and sends them again in order. Apps are named `vs<content id>`, or `vs<content id>_<page>` for a glance with several pages; an item's playlist time is shared between its pages (at least 4 seconds each).
  - **No lifetime.** `lifetime` and `lifetimeMode` had no effect on 0.98 over two and a half minutes, so they are not sent, and a clock whose server stops keeps showing its last apps. Stale data from a source is still shown: indicator 3 goes red while any item's data is more than twice its refresh time old (and at least 2 minutes).
  - **Clock module.** Turning the firmware's own Time app on or off through `/api/settings` did not take effect without a restart, so the Clock module is not a glance: the Time app stays as the clock has it (set on the clock's own page), and a Clock item in a clock's playlist is listed as skipped with that reason.
  - **Unchanged apps are sent again every 10 minutes**, and everything after the clock restarts (its uptime went down), since it keeps custom apps in memory.
  - **The manual screen switch** holds until the schedule next changes, as on a Pi; the server ends it itself, since a clock has no agent to do it.
  - **Glances built:** Weather, Bins, Countdown, Notice, Board and Home Assistant sensors. Items that can't be shown (web pages, the Clock module, modules without a glance, data that failed to load) are listed in red on the display page and in the Page problem sensor.
  - **Home Assistant:** Online, Showing, Page problem, Screen, Playlist and Show, as one device per clock. Button topics are not subscribed yet; that comes with phase 2.
  - **Brightness, added 2026-12-21:** per clock, `brightness_mode` ('' leaves it as the clock has it, `auto` for the light sensor, `fixed` for a level in per cent), and `night_mode` (`off` turns the matrix off outside its screen schedules, as before; `dim` keeps it on at `night_brightness`). Sent through `/api/settings` as `ABRI` and `BRI` (per cent x 2.55, at least 1), only when it changes. Night dimming needs a daytime mode to go back to. The manual Screen off still turns the matrix off.
  - **Not done:** the "No pixel-clock view" marking in the playlist editor and the content form; Calendar and the phase 3 glances; Control Room (phase 2).

## Why

Marc has two Ulanzi TC001s. One is already on AWTRIX 3 and sits in a 3D-printed desk stand. It used to be fed by n8n and never showed anything useful. The other is new. Two jobs are wanted:

- **Desk (lab).** Homelab health from Control Room at a glance, a loud alert when something breaks, and boot-run progress after a power cut.
- **Household.** Time, weather, bins, Agile price and the like. Vital Signs already has modules for these.

Vital Signs already owns "which display shows what, and when": playlists, playlists by time, power schedules, overrides, the control API and Home Assistant. Control Room already owns "what's wrong". So the clocks belong here, and Control Room stays the source of truth for health.

## The device, as far as this spec relies on it

AWTRIX 3 (`Blueforcer/awtrix3`) firmware on a TC001: an ESP32, a 32 x 8 RGB matrix, three buttons (left, select, right), a light sensor, a temperature/humidity sensor, a buzzer and a small battery. Treat it as mains-powered: the battery is weak and the desk unit is permanently plugged in.

The firmware has an HTTP API and an MQTT API that mirror each other. This spec uses:

| Call | What |
|---|---|
| `POST /api/custom?name=<app>` | Create or replace a custom app in the device's own rotation. JSON: `text`, `icon`, `color`, `progress`, `progressC`, `progressBC`, `duration`, `pos`, `lifetime`, `lifetimeMode`, `noScroll`, `center`, `pushIcon`. An empty body deletes the app. An array body gives the app several pages. |
| `POST /api/notify` | A notification that interrupts the rotation. The custom-app fields plus `hold`, `stack`, `wakeup`, `rtttl`, `sound`, `duration`. |
| `POST /api/notify/dismiss` | Clear a held notification. |
| `GET /api/stats` | `bat`, `lux`, `temp`, `hum`, `wifi_signal`, `uptime`, `version`, `app` (the app showing now), `ip`. |
| `GET /api/loop` | The apps in the rotation, with positions. |
| `POST /api/indicator1..3` | The three corner indicator pixels: `color`, `blink`, `fade`. |
| `POST /api/power` | `{"power": false}` blanks the matrix. |
| `POST /api/settings` | Built-in apps on or off (`TIM`, `DAT`, `HUM`, `TEMP`, `BAT`), `ATIME` (default app time), `ATRANS` (auto-rotate), `ABRI` (auto-brightness). |
| `POST /api/switch`, `/api/nextapp`, `/api/previousapp` | Navigate the rotation. |
| MQTT `<prefix>/stats/buttonLeft`, `buttonSelect`, `buttonRight` | Button state changes. |

The firmware also announces its own Home Assistant entities over MQTT discovery (battery, lux, temperature, humidity, the buttons, brightness, mood light). Vital Signs does not duplicate them.

Every row above is marked **Verify on device** below. Read the AWTRIX 3 docs (`blueforcer.github.io/awtrix3`) before starting and correct this spec where it differs.

## Decisions already made

- **It lives in Vital Signs.** An AWTRIX clock is an agent with one display of `kind = 'awtrix'`.
- **The device rotates, the server keeps the set right.** The firmware already rotates its apps with smooth transitions and does its own scrolling. The server pushes one custom app per playlist item and keeps that set in step with what should be showing. It doesn't drive the rotation tick by tick. This is the opposite of e-ink, where the server picks the current item, and it's deliberate: a 32 x 8 display has to scroll and transition at the device's frame rate.
- **Glances, not screenshots.** A 32 x 8 matrix can't show a rendered page. Each module that supports AWTRIX has a small server-side function that turns its existing data into one or more AWTRIX app pages. Modules without one aren't shown on a clock, and the UI says so.
- **Commands go over HTTP; button presses come in over MQTT.** Everything the server sends to the clock is a REST call to its HTTP API. The firmware reports button presses over MQTT only (verify), so the server's existing MQTT client (`server/ha_mqtt.py`) also subscribes to each clock's button topics. MQTT stays server-only: no Pi or TRMNL behaviour changes. If MQTT is off, everything works except acknowledging with the button. Update the MQTT line in `CLAUDE.md`'s Rules to say the server may also subscribe to AWTRIX button topics.
- **Control Room is read, not copied.** Vital Signs doesn't do its own health checks for the lab. It reads Control Room's existing standard API (`/api/v1/status`, `/api/v1/feeds/incidents`) and acknowledges through `POST /api/v1/actions/ack`. Control Room gets one small addition: a boot-run feed (see "Control Room changes").
- **Polling, not push, between the two apps.** Vital Signs polls Control Room every 15 seconds, and every 5 seconds while a boot run is going. Nothing in Control Room needs to know Vital Signs exists. A 15-second worst case is fine for a desk display; ntfy is still the urgent channel.
- **Stale data is marked, not hidden and not trusted.** Every custom app is pushed with a `lifetime`, so if the server stops pushing, the firmware marks the app stale (`lifetimeMode: 1`) instead of showing old numbers as current. This is the same rule as the TRMNL footer: you can always tell when data is old.
- **Our own icons.** A small set of 8 x 8 icons lives in the repo and is uploaded to each clock. No LaMetric icon IDs, so nothing depends on a third-party gallery or its licence.
- **Nothing may assume 32 x 8 or one clock.** Take the matrix size from the device if it reports one, and default to 32 x 8.

## Phases

1. **The clock as a display.** Device kind, add by address, the push loop, playlists, rules, overrides and power schedules, built-in clock, icons, Home Assistant, plus glances for Clock, Notice, Board, Countdown, Weather, Bins and Home Assistant sensors. The household clock is complete at the end of this phase.
2. **Control Room.** The Control Room module and its glance, alerts with indicator and beep, acknowledging with the button, and boot-run progress. Needs the Control Room change, which is small and can be done first.
3. **More glances.** Calendar, SABnzbd, Plex now playing, Backups and Meals.

Each phase is usable alone. Do them in order.

## Phase 1

### Files

| Path | What |
|---|---|
| `server/awtrix.py` | The device thread: stats poll, desired apps, diff and push, notifications, indicators, icon upload. |
| `server/glances.py` | `GLANCES = {module: fn}`, the glance contract and helpers (fit, colour, icon names). |
| `server/services.py` | AWTRIX operations: add, settings, forget. `_display_dict` gains the AWTRIX fields. Pull the "which playlist is active now" part of `eink.current` into a shared function both kinds use. |
| `server/db.py` | `awtrix_devices` table and the migration. |
| `server/ha_mqtt.py` | Entities for AWTRIX displays; subscribe to button topics and hand presses to `awtrix.button()`. |
| `server/control_api.py` | Nothing new to route. Overrides, playlists and power already work through `services.py`; check they do for this kind. |
| `server/static/awtrix-icons/` | 8 x 8 icons, GIF or JPG as the firmware wants (verify), with a `README.md` listing each one. |
| `server/templates/display.html`, `_display.html`, `dashboard.html` | AWTRIX variant of the display card and page; "Add a pixel clock" form. |
| `pages/*/module.json` | `"awtrix": true` on modules that have a glance. |
| `shared/API.md` | AWTRIX notes in the control API section (what an override does on a clock). |
| `tests/test_awtrix.py`, `tests/test_glances.py` | Tests (below). |
| `README.md`, `DESIGN.md` §9, `docs/on-device-verification.md` | Docs and findings. |

### Data model

```sql
-- displays.kind gains a third value: 'screen', 'eink' or 'awtrix'

CREATE TABLE awtrix_devices (
    agent_id INTEGER PRIMARY KEY REFERENCES agents(id) ON DELETE CASCADE,
    host TEXT NOT NULL UNIQUE,                 -- IP or name; HTTP on port 80
    username TEXT NOT NULL DEFAULT '',         -- the firmware's optional basic auth
    password TEXT NOT NULL DEFAULT '',         -- kept like other secrets in the settings
    mqtt_prefix TEXT NOT NULL DEFAULT '',      -- e.g. awtrix_desk; '' means no buttons
    stats TEXT NOT NULL DEFAULT '{}',          -- last /api/stats reply
    last_ok REAL NOT NULL DEFAULT 0,           -- last successful call of any kind
    last_error TEXT NOT NULL DEFAULT '',
    pushed TEXT NOT NULL DEFAULT '{}',         -- {app name: hash of the body last sent}
    clock_app INTEGER NOT NULL DEFAULT 1,      -- the firmware's own time app on or off
    app_seconds INTEGER NOT NULL DEFAULT 8,    -- default time per app when a playlist item has none
    brightness_auto INTEGER NOT NULL DEFAULT 1,
    alert_content_id INTEGER REFERENCES content_items(id) ON DELETE SET NULL,  -- phase 2
    alert_min_severity TEXT NOT NULL DEFAULT 'warning',                       -- phase 2: warning | critical
    alert_beep TEXT NOT NULL DEFAULT 'critical',                              -- phase 2: never | critical | all
    alert_state TEXT NOT NULL DEFAULT '{}'                                    -- phase 2: what's on the clock now
);
```

- The agent row's `hostname` is `awtrix-<name>`, where the name comes from the add form (e.g. `desk`). The display row's `connector` is `awtrix`, and its `name` defaults to `matrix`. In the control API it's addressed as `awtrix-desk:matrix`, like any other display.
- `agents.last_seen` is set on every successful call to the device.
- Width and height come from `/api/stats` `matrix` if the firmware reports it (verify), else 32 x 8.

### Adding a clock

There's no adoption step: the firmware never calls in. The dashboard gets **Add a pixel clock** with a name, address, optional username and password, and MQTT prefix. On save the server:

1. Calls `GET /api/stats`. It refuses to save if that fails, and shows the reason.
2. Creates the agent, display and `awtrix_devices` rows.
3. Sends `/api/settings`: built-in `DAT`, `HUM`, `TEMP` and `BAT` apps off (their sensors still reach Home Assistant through the firmware's own discovery); `TIM` set from `clock_app`; `ABRI` from `brightness_auto`; `ATRANS` on.
4. Uploads any missing icons (see Icons).

**Forget** deletes every custom app it pushed (by the names in `pushed`), puts the built-in apps back on, and removes the rows.

### What should be showing

The same priority as every other display, using the shared function pulled out of `eink.current`:

1. An active override.
2. The playlist of the first active playlist rule.
3. The assigned playlist.
4. Nothing: one custom app reading "No playlist", in grey.

The device thread works out the **desired set of apps**:

- For each item in the playlist that has a glance, in playlist order: the glance's pages become one custom app named `vs<content id>`, with `pos` set from its playlist position (after the built-in clock if that's on) and `duration` from the playlist item's duration (or `app_seconds`).
- An item without a glance is skipped and flagged on the display page as "No pixel-clock view".
- Each app gets `lifetime = max(120, 3 x its provider's refresh)` seconds and `lifetimeMode: 1`.

**Overrides** use a notification, so they interrupt the rotation without touching it:

- An override naming a content item: `POST /api/notify` with the item's glance (first page if there are several), `hold: true`, `stack: false`. It's dismissed when the override expires or is cleared.
- An override with only a URL: notify the override's title, or "Override", as scrolling text. There's no way to show a web page here, so say so on the override form when the display is a clock.
- Re-send while the override is active only if the glance's body changes.

**Power schedules** call `/api/power`: off outside on-periods, on inside them. An active override turns the matrix on, as on the Pi. The manual screen on/off switch works for this kind.

### The push loop (`server/awtrix.py`)

One background thread, started with the app like the Home Assistant bridge and the e-ink renderer (gunicorn runs one worker). Every 2 seconds, for each AWTRIX display:

1. Work out the desired app set, the override and the power state as above.
2. Build each app's body and hash it. For each app whose hash differs from `pushed`, `POST /api/custom`. For each name in `pushed` that's no longer desired, delete it with an empty body. Write `pushed` back.
3. Re-push every app at least every `lifetime / 2` seconds, even when it hasn't changed, so the firmware's lifetime only runs out if the server really has stopped.
4. Every 30 seconds, `GET /api/stats` into `stats`.

Rules:

- Calls time out after 3 seconds. A clock that doesn't answer is skipped for 30 seconds, and its other calls aren't queued behind it. One dead clock must not slow the others.
- After the device restarts (its `uptime` went down), clear `pushed` so everything is sent again: the firmware keeps custom apps in RAM, not flash (verify).
- Glance data comes from `modules.data(content_id)`, the same cache the pages use, so a clock adds no extra load on outside services.
- If the item's data is stale (its provider's last success is older than twice its refresh interval, the e-ink rule), the glance is drawn in its normal colours with a red indicator 3 pixel. The firmware's `lifetimeMode` covers the "server is gone" case, and this covers the "source is gone" case.

### Glances (`server/glances.py`)

```python
def glance(data: dict, cfg: dict, size: tuple[int, int]) -> list[dict] | None:
    """AWTRIX app pages for one module item, or None for 'nothing to show'."""
```

- Each page is a dict of the firmware's app fields, normally `text`, `icon` and `color`, optionally `progress`, `progressC`, `progressBC` and `noScroll`.
- `None` with `"can_hide": true` in the module means the app is removed from the clock until there's something to show, which is the same idea as split-pane autohide.
- About 5 characters of the default font fit beside an 8 x 8 icon without scrolling (verify). Glances should aim for that and let the firmware scroll anything longer. Never cut text short to make it fit.
- Colours come from a small named set in `glances.py` (`ok`, `warn`, `bad`, `info`, `dim`, `text`), tuned on the device. A glance never writes hex itself.
- Icon names are file names from `server/static/awtrix-icons/` without the extension.
- Pure functions of the data: no fetching, no clock reads (pass `now` in where needed), so they're unit-tested without a device.

**Phase 1 glances:**

| Module | Glance |
|---|---|
| Clock | No custom app: it turns the firmware's own `TIM` app on, at the item's position, and leaves it to keep time. A playlist without Clock turns `TIM` off. |
| Notice | The notice text, scrolling, in the item's accent colour. |
| Board | The board's headline; a second page for its line if it has one. |
| Countdown | Icon `calendar`, then `12d` or `3h` or `NOW`. |
| Weather | Weather icon from the condition code, then the temperature, `14°`. A second page with today's high and low, `9/15`. |
| Bins | Bin icon tinted by the first bin's colour, then `Tue` (or `Today` / `Tmrw`); `"can_hide"` when nothing is due within the item's window. |
| Home Assistant sensors | One page per tile: the tile's icon if one maps, else `ha`; value and unit, coloured by the tile's limits (`ok` / `warn` / `bad`). This is how the Agile price and the like get on the household clock. |

### Icons

`server/static/awtrix-icons/` holds the icons as 8 x 8 files, drawn for this project: `ok`, `warn`, `alert`, `boot`, `bin`, `calendar`, `sun`, `cloud`, `rain`, `snow`, `fog`, `storm`, `moon`, `bolt`, `house`, `download`, `play`, `backup`, `ha`, `server`, `disk`. Start with these and add more only when a glance needs one.

On add, and after a device restart, the server lists the firmware's icon folder and uploads any icon that's missing or a different size. Verify how: the firmware has a file manager at `/edit`, and the docs describe the icon folder.

### Home Assistant

Each AWTRIX display appears as a device with:

| Entity | Type | Notes |
|---|---|---|
| Online | binary_sensor (connectivity) | Off when `last_ok` is older than 90 seconds. |
| Showing | sensor | The content item on the matrix now, mapped back from `stats.app` (`vs12` → item 12), or "Clock" or the override. |
| Playlist | select | As for other displays. |
| Show | select | Content items with a glance; choosing one pushes a 10-minute override. Reads "Playlist" when no override is active. |
| Screen | switch | The manual on/off, as for Pi displays. |
| Alert | binary_sensor (problem) | Phase 2: a Control Room alert is on the matrix. |

Not created for AWTRIX: battery, temperature, humidity, light, the buttons, brightness. The firmware publishes those itself; don't duplicate them. Not created either: Identify, Reload, Next, Previous, Restart browsers, Reboot. (Next and Previous could map to `/api/nextapp` later; leave them out for now.)

**Buttons.** When `mqtt_prefix` is set, subscribe to `<prefix>/stats/buttonLeft`, `buttonSelect` and `buttonRight` and pass each press to `awtrix.button(display, which)`. In phase 1 it does nothing but log, because the firmware's own left/right already move through the rotation and select already dismisses a notification. Phase 2 gives select its meaning.

### Admin UI

Follow `APP-STANDARD.md` and `DESIGN-SPEC.md`; no one-off styles.

- **Dashboard card:** a drawing of the matrix, not a screenshot. Render the app showing now (`stats.app`) from its last pushed body as a 32 x 8 grid of dots in CSS or SVG: text in the default pixel font if that's practical, otherwise the text in a monospace font over a dot pattern. Under it: name, Online, what it's showing, brightness or lux.
- **Display page:** playlist, playlists by time, schedules, override with the content picker, and an AWTRIX settings card: address, login, MQTT prefix, built-in clock on or off, default app time, auto-brightness. Hide zoom, transition, Identify, Reload, Next/Previous and VNC. List the playlist's items that have no glance. Show the last error.
- **Playlist editor:** when the playlist is on a clock, mark modules without a glance "No pixel-clock view", as e-ink does for "not designed for e-ink".

### Tests

- Adding: a stats failure refuses the save; success creates the rows and sends the settings.
- Desired set: playlist order becomes `pos`; items without a glance are skipped and flagged; `can_hide` with nothing to show removes the app; Clock toggles `TIM` instead of pushing an app.
- Diff: an unchanged body isn't re-sent until `lifetime / 2`; a changed one is; a removed item's app is deleted; a device restart clears `pushed`.
- Override: a content override becomes a held notification and is dismissed on expiry; a URL override sends its title.
- Rules and power: the active rule's playlist wins; outside power hours `/api/power` is off, and an override turns it on.
- Timeouts: a dead clock is skipped and doesn't hold up another.
- Glances: each phase 1 glance against fixture data, including stale data and empty data.
- Home Assistant: the AWTRIX entity set is right, and Pi-only and e-ink-only entities are absent.
- Migration: an old database upgrades, and existing displays keep their kind.
- No device in tests: put the HTTP calls behind one function and fake it, as the e-ink renderer is faked.

### Verify on device

Use the desk unit, which is already on AWTRIX 3. Write the answers into `docs/on-device-verification.md`.

1. The firmware version, and whether `/api/stats` reports the matrix size.
2. Do `pos`, `duration`, `lifetime` and `lifetimeMode: 1` on `/api/custom` behave as the docs say? What does a stale app look like?
3. Are custom apps lost on a restart (RAM) or kept (flash)?
4. Does a notification re-sent with `hold: true, stack: false` replace the one showing without a flash or a sound?
5. Button topics and payloads: exact topic names, and whether a press gives `1` then `0`.
6. How many characters fit beside an icon without scrolling, in the default font?
7. How do icons get onto the device over HTTP (`/edit` upload or another way), and what format and size does it want?
8. Does turning `TIM` on or off through `/api/settings` take effect without a restart?
9. Is the HTTP API reachable when basic auth is set, and does it need the auth on every call?

## Phase 2: Control Room

Needs the Control Room change below. Do that first: it's small and in another repo.

### The Control Room module

`pages/controlroom/`: a module like the others, so it can go in any playlist.

- Options: `title`; `url` (Control Room's address, required, e.g. `http://192.168.4.78:8800`); `token` (private: a Control Room API token, **read and write** so the button can acknowledge); `show` (any of `headline`, `guests`, `galaxy`, `backups`; default all).
- Provider `fetch_controlroom`, registered as `"controlroom": (fetch_controlroom, 15)`. It calls `/api/v1/status` and `/api/v1/feeds/incidents`, and `/api/v1/feeds/boot` when status says a run is going (see below). It returns one dict: `state`, `headline`, `counts` (by key), `incidents` (id, title, severity, acked, opened), `boot` (or null).
- While `boot` is not null, the provider's refresh drops to 5 seconds. Add a per-call refresh override to `modules.data` if there isn't one already, and keep it general.
- Page: a plain status page in the module style: headline, counts, open incidents. For big screens, Control Room's own `/display/wall?token=…` stays the better choice as a URL item; say so in the module's description.
- `"awtrix": true`, `"can_hide": false`.

**Glance**, one page per `show` entry:

| Page | Shows |
|---|---|
| headline | `ok` icon and `OK` in green when nothing is open; otherwise `warn` or `alert` icon and the open count, `2`, in amber or red, then the worst incident's title, scrolling. |
| guests | `server` icon, `52/53` (running / expected), red if they differ. |
| galaxy | `disk` icon, array used `71%`, with `progress` set to the same value; amber at 85, red at 95 (thresholds as options). |
| backups | `backup` icon, `OK` or the number overdue in red. |

### Alerts

On the AWTRIX settings card: **Alerts from**, which is a Control Room content item or none. Also **Minimum severity** (warning or critical) and **Beep** (never, critical only, or all).

When it's set, the push loop also, on each pass:

- **New incident.** An open, unacknowledged incident at or above the minimum that isn't already on the clock: `POST /api/notify` with the `alert` icon (critical, red) or `warn` icon (warning, amber), the title as scrolling text, `hold: true`, `stack: false`, `wakeup: true`. Add an RTTTL tune when Beep says so. With more than one, show the worst, and add `+2` to the text.
- **Indicator.** Indicator 1 stays lit while anything at or above the minimum is open, **acknowledged or not**: red for critical, amber for warning, blinking until acknowledged and steady after. Cleared when nothing is open. The dismissed notification doesn't hide that something's still wrong.
- **Acknowledged elsewhere or closed.** The incident is acknowledged in Control Room (by a push button, the web page or the API) or closes: dismiss the notification, and show the next one if there is one.
- **Select pressed.** While a notification is held, the select button acknowledges the shown incident in Control Room (`POST /api/v1/actions/ack {"id": n}`), then dismisses it. If the acknowledge fails, keep the notification and flash indicator 3 red for a few seconds, so a dropped press isn't silent.
- **No double beeps.** `alert_state` holds which incident is on the clock and which ones have beeped, so a restart of the server or of the clock doesn't beep again for the same incident.
- Alerts ignore the item's power schedule: a critical alert turns the matrix on. Turning it off again after acknowledging, inside off-hours, follows the schedule.
- Mutes set in Control Room are already left out of its open list for pushes. Use the incidents feed's `meta.acked` and severity, and don't re-implement mutes here.

### Boot runs

While the Control Room item's data has `boot`:

- A held notification with `stack: false`, re-sent as it changes: the `boot` icon, `7/14` and the guest starting now, scrolling, with `progress` = healthy / total x 100. Amber when the run is waiting on something, red for a failure.
- When the run ends: a 10-second notification (not held), `Boot OK 6:12` in green or `Boot: 2 failed` in red, then back to the rotation.
- Boot runs show on any clock whose **Alerts from** is that item, whatever its playlist. A rehearsal doesn't show, which matches Control Room: rehearsals don't push.

### Home Assistant

The **Alert** binary sensor (phase 1 table) goes on while an incident notification is held.

### Tests

- Provider: status, incidents and boot parsed from fixture replies; the 5-second refresh only while a run is going; a bad token gives a clear error on the item.
- Glance: each page against fixtures, including all-healthy and empty Galaxy.
- Alerts: new incident notifies once; more than one shows the worst with `+n`; severity floor; beep rules; acknowledged elsewhere dismisses; select acknowledges then dismisses; a failed acknowledge keeps it and flags; no repeat beep after a restart; indicator colour and blink follow open and acknowledged state.
- Boot: progress and wording from fixture runs; waiting and failed colours; the end message; rehearsals ignored.

## Phase 3: more glances

| Module | Glance |
|---|---|
| Calendar | `calendar` icon, the next event's start `14:30`, then its title scrolling; "can_hide" with nothing today. |
| SABnzbd | `download` icon, speed `12M`, `progress` for the queue; "can_hide" when idle. Category privacy already applies in the provider. |
| Plex now playing | `play` icon, title scrolling; "can_hide" when nothing is playing. User filter already applies in the provider. |
| Backups (SafeHarbour) | `backup` icon, `OK` or the progress of a running backup. |
| Meals | Tonight's dinner, scrolling. |

## Control Room changes

These go in `marctew/controlroom`, not here. Follow that repo's `CLAUDE.md` and `SPEC.md`; add a migration only if one is needed (none should be).

1. **Boot feed.** Add `boot` to `FEEDS` in `controlroom/api.py`: "The boot run going now, one item per guest in step order; empty when none". Read it from `bootrun.current_real(conn)` and `bootrun.view(...)`, so rehearsals don't count. Each item is `{"id": node, "title": guest name, "subtitle": state, "meta": {"step": n, "state": "pending|starting|healthy|failed|waiting|skipped", "run_id": id, "run_state": "running|waiting", "started_at": iso}}`. Set the feed's refresh to 5 seconds.
2. **Status counts.** In `/api/v1/status`, add `{"key": "boot_running", "value": 1}` while a live run is going, so a client knows to fetch the boot feed. Add `guests_expected` (guests that should be running: not parked, not templates, `expected` set; see `guests.summary`) beside `guests_running`. Add `galaxy_used_pct` (from `pages.galaxy_state`'s total and free) and `backups_overdue`. Follow API-STANDARD's count shape (`key`, `label`, `value`, optional `tone`).
3. **Token.** No code change: create a read-and-write token named "Vital Signs" in Settings → API tokens and paste it into the Control Room module's options. The module's token field help says so.
4. **Tests** for the feed (no run, live run, rehearsal ignored) and the new counts.

## Out of scope

- Flashing or updating AWTRIX firmware from Vital Signs.
- Using the clock's own sensors in Vital Signs. They reach Home Assistant through the firmware.
- Mood light, the firmware's own weather and notification apps, and its built-in date, temperature, humidity and battery apps (turned off).
- Joining two clocks into one 64 x 8 display.
- Long-press and the left and right buttons as inputs beyond what the firmware already does.
- Non-AWTRIX firmware (WLED, ESPHome) on the TC001.

## Done means

- The new TC001, flashed with AWTRIX 3 and added by address, shows the household playlist (clock, weather, bins and an Agile price tile) within a few seconds of saving.
- Changing its playlist, or a playlist rule starting, changes the apps on the clock within a few seconds. An override from Home Assistant's Show select appears at once and goes when it ends.
- Stopping the Vital Signs server leaves the clock rotating, with its apps marked stale after their lifetime.
- On the desk clock, a new critical incident in Control Room shows with a beep within 15 seconds; pressing select acknowledges it in Control Room; indicator 1 stays lit until the incident closes.
- A live boot run from Control Room's Boot map shows its progress on the desk clock, and a summary when it ends.
- Pi screens and the TRMNL behave exactly as before, and their tests pass unchanged.
