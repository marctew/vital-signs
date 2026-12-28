# Vital Signs

Self-hosted digital signage. A web UI on a server controls which web pages are shown on each monitor attached to a Raspberry Pi, and on TRMNL e-ink displays.

- `server/` Flask app: admin UI, control API, agent API, local pages, data proxy.
- `agent/` Python service on the Pi: one kiosk Chromium per monitor, driven over the Chrome DevTools Protocol.
- `shared/` protocol version and the API contract ([shared/API.md](shared/API.md)).
- `pages/` version-controlled local pages, one folder each.
- `deploy/` install and update scripts, systemd units.
- `docs/` on-device verification notes.
- `tools/make_icons.py` makes the admin UI's home screen icons and `favicon.ico` from `server/static/brand/logo.svg` (Design Uniformity PWA-ICONS.md 6).

The design is in [DESIGN.md](DESIGN.md). Both devices clone the whole repo and run only their own install script. Python 3.11 or newer is needed on both.

## Install the server (Ubuntu LXC)

```bash
git clone https://github.com/marctew/vital-signs.git
cd vital-signs
bash deploy/install-server.sh
```

This creates a virtualenv in `.venv`, writes `/etc/vitalsigns/server.toml` with a fresh agent token, keeps data in `/var/lib/vitalsigns` and starts the `vitalsigns-server` systemd service on port 8080. Point Zoraxy at that port.

It also downloads a Chromium (through Playwright, about 500 MB) that the server uses to draw the pictures for e-ink displays, and installs the Inter font they are drawn in. If that step fails, everything else still works.

## Install the agent (Raspberry Pi OS desktop)

Run as the desktop user, not root.

```bash
git clone https://github.com/marctew/vital-signs.git
cd vital-signs
bash deploy/install-agent.sh
```

The first run installs packages and creates `~/.config/vitalsigns/agent.toml`. Edit it:

- `server_url` and `token` (the `agent_token` from the server's `server.toml`)
- one `[[outputs]]` block per monitor: connector (from `wlr-randr`), friendly name, rotation, position

Then run the script again. It pins the output layout in kanshi, installs the systemd user service, starts it with the graphical session, and enables desktop autologin and wayvnc. Reboot to check that everything comes up unattended.

A Pi with one landscape screen is a config with a single `[[outputs]]` block and `rotation = 0`.

Before relying on it, work through [docs/on-device-verification.md](docs/on-device-verification.md).

## Update either device

```bash
bash deploy/update.sh
```

Pulls, installs dependencies and restarts whichever service is installed on that device. Nothing restarts when there is nothing new (`--force` restarts anyway).

**Update all** on the dashboard does the same on the server and every Pi at once. New system packages are not installed this way: when a release needs one, re-run the install script on that device. The release that added e-ink displays is one: run `bash deploy/install-server.sh` on the server once, for Chromium. The dashboard flags an agent whose git SHA or protocol version differs from the server's.

## Backups

`install-server.sh` sets up a nightly backup to `/var/lib/vitalsigns/backups`, keeping the last 14. Each is one file with the database, uploaded pages, the admin password and `server.toml`. Copy them somewhere else if the LXC's disk is not itself backed up.

```bash
cd /opt/vital-signs && .venv/bin/python -m server backup
```

```bash
bash /opt/vital-signs/deploy/restore.sh /var/lib/vitalsigns/backups/vitalsigns-20261004-033000.tar.gz
```

Restoring stops the server, replaces its data with the backup's and starts it again. Screenshots and content previews are not backed up; the displays send new ones.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests cover the server and the agent's decision logic. They do not drive a real browser, a Pi or an e-ink device; see [docs/on-device-verification.md](docs/on-device-verification.md) for what has been checked on hardware.

## Using it

1. Open the server in a browser. Displays appear on the dashboard once their agent polls.
2. **Content**: add URLs with optional zoom, refresh interval and injected CSS. Local pages are listed automatically.
   A **split screen** is a content item that shows several others at once on a grid (2 by 4 for portrait, 4 by 2 for landscape, 3 by 2 for an e-ink panel); a page can cover one cell or a block of them. It uses iframes, so sites that need a login may not stay signed in inside a pane.
   To make one cell of a split screen rotate through several pages, put them in a playlist and place "*playlist name* (rotating)" on the grid.
3. **Playlists**: order content items and give each a duration. One item makes a static screen.
4. **Displays**: every screen in one list, problems first, with what each is showing. Open one to assign a playlist, push a temporary override, identify or reload a screen, step through the playlist, set a per-display zoom, and choose which screen power schedules apply.
5. **Send**: put a notice, a photo, a page from Content or a link on one screen or all of them for a while, from Displays, the Send page, a phone's share menu or a bookmark. A sent photo is deleted once no screen shows it. A pixel clock takes notices and pages with a pixel-clock view, not photos or links.
6. **Schedules**: define named periods (start time, end time, days). Use them per display for screen power (the monitor is on during any ticked schedule, always on with none) and for playlists by time (show a different playlist while a schedule is active).

### E-ink displays (TRMNL)

A TRMNL e-ink display can be pointed at Vital Signs instead of TRMNL's cloud. It then shows playlists and overrides like any other display. Tested design target: the 7.5" black / white / red / yellow model (BWRY); the black and white model uses the same code. Design and what is still to be checked on a real device: [docs/specs/trmnl-eink.md](docs/specs/trmnl-eink.md).

An e-ink display cannot run a browser, so the server draws each page and sends it a picture. The device sleeps between pictures, and only changes when it wakes.

1. On the TRMNL, open its Wi-Fi setup: hold the button for about 5 seconds so it forgets its Wi-Fi, then join the network it puts up. Enter your Wi-Fi details and, under the advanced options, set the custom **server** to this server's address, for example `http://192.168.4.50:8080`. An IP address is the safe choice; whether the device resolves your local names depends on your DNS.
2. It appears at the top of the dashboard as "New e-ink display" with an ID, and shows "Adopt this display" with the same ID on its panel. Press **Adopt**.
3. Assign it a playlist on its page. It draws it the next time it wakes (within a minute while it is new).

What is different about one:

- **The strip along the bottom** says when the data was checked ("Checked 14:32"), which page it is, and the battery and Wi-Fi. If a page's data could not be fetched, it turns red and gives the time of the last good data ("Data from 09:15"). It can be turned off per display.
- **Sleep times.** The display's page sets the shortest and longest it sleeps (5 and 60 minutes to start with). The shortest is how long a change, such as an override, can take to appear; shorter costs battery. Tick **On mains power** to let it wake every minute.
- **Wake hours.** Schedules ticked for an e-ink display are the hours it wakes in. Outside them the panel keeps its picture and the battery is left alone.
- **Unchanged pictures are not redrawn.** A four-colour panel takes about 20 seconds of flashing to refresh, so when a page looks the same it is left alone, except once an hour (settable) so the "Checked" time keeps moving.
- **Colours.** Modules marked for e-ink (Meal plan, Bins, Weather, Calendar, Board, Notice, Home Assistant sensors) are drawn in flat black, white and red. Other pages and photos are dithered: toned for the panel first, then mixed from the inks so that solid colours stay solid and skies are not peppered with dots. Each content item can override this, and can be kept ready so showing it on demand does not wait to be drawn.
- **Playlists rotate on the clock**, and an item stays up at least as long as the shortest sleep.
- **Several things on one picture.** A split screen with the "E-ink panel: 3 wide by 2 tall" grid puts several modules on the panel at once, with a rule between them. Each pane is drawn in the e-ink style, and the picture is taken once every pane has its data.
- **Smallest text.** Pages are laid out for big screens, so in a small space, such as one pane of a split, text can come out too small for the panel. Each display has a smallest text size (14 pixels to start with, 0 for no limit) on its page: modules lay themselves out around it, and anything still smaller, on any page, is enlarged before the picture is taken.
- **Battery chart.** A reading is kept each time the device wakes, and the display's page charts the level over 24 hours to 90 days. After a day of readings since the last charge it also says how fast the level is falling and roughly when it will be empty. The level comes from the battery's voltage, so treat it as a guide.
- **A frame that covers the edge.** If the frame hides part of the panel, enter how many pixels it covers on each side under "Hidden behind the frame" on the display's page. Every page and the strip along the bottom are then drawn inside those margins.

**Showing something on demand.** Push an override that names a content item:

```bash
curl -X POST http://vitalsigns.lan:8080/api/v1/displays/trmnl-00180c:panel/override \
  -H 'Content-Type: application/json' -d '{"content": "Meal plan", "minutes": 10}'
```

It appears at the device's next wake, then the playlist comes back. In Home Assistant the display has a **Show** select that does the same, so "Alexa, show me the meal plan" is a script that sets it, exposed to Alexa:

```yaml
script:
  show_meal_plan:
    alias: Show the meal plan
    sequence:
      - action: select.select_option
        target:
          entity_id: select.vital_signs_trmnl_00180c_show
        data:
          option: Meal plan
```

Check the entity id in Home Assistant; it follows the device's name. An alert is the same call from an automation. Naming a content item also works for the Pi's screens.

### Pixel clocks (AWTRIX)

An Ulanzi TC001, or another clock running [AWTRIX 3](https://blueforcer.github.io/awtrix3), is added by address: **Add a pixel clock** on the Displays page, with a short name (`desk`), its IP address and, if set on the clock, its username, password and MQTT prefix. The server checks the clock answers before adding it, then reads its stats every 30 seconds.

A clock takes a playlist, playlists by time, screen power schedules and overrides like any display. Each item with a pixel-clock view becomes an app in the clock's own rotation, after its Time app: Weather (temperature, then today's low, high and chance of rain), Bins (the next collection, with the bin's colour), Countdown, Notice, Board and Home Assistant sensors (one page per tile, coloured by the tile's limits; this is how an energy price or the like gets on a clock). Web pages and other modules are skipped and listed on the display page. An override shows as a held notification until it ends. A red pixel in the top right means a source's data has gone stale.

**Brightness** is set per clock on its display page: as the clock has it, automatic from its light sensor, or a set level. Outside its Screen power schedules a clock either turns its matrix off or, with night dimming, keeps showing at a lower level; the Screen off button still turns it off.

Its display page also has a live view of the matrix and a **test panel** that sends the firmware's own API calls by hand. In Home Assistant a clock has Online, Showing, Page problem, Screen, Playlist and Show; its battery, sensors and buttons come from the firmware's own MQTT discovery. Spec: `docs/specs/awtrix.md`.

### Send to screen

The **Send** page puts any web address on a display for a set time. It has a bookmark button for computers (click it on any page to send that page) and works from a phone's browser. Opened over `https://` and installed as an app on Android, Vital Signs also appears in the Share menu.

### Login

The admin UI is open until you set a password on the server:

```bash
cd /opt/vital-signs && .venv/bin/python -m server set-password
```

After that the UI asks for it, and the control API needs `control_token` from `server.toml` as a Bearer token. The pages shown on the displays and the agent API are not affected. `clear-password` turns the login off again.

### Local pages

A page is a folder with an `index.html`, served at `/pages/<name>/`. Add one to `pages/` in the repo and pull on the server, or upload a zip or single HTML file under **Local pages**. See [pages/clock/](pages/clock/index.html) for an example.

- `/pages/_shared/base.css` is a responsive base stylesheet sized in viewport units.
- `/pages/_shared/vitalsigns.js` exposes `VS.params`, `VS.display` and `VS.data(source)`.
- The agent adds `display`, `width`, `height` and `orientation` query parameters to local pages. Add your own in the content item's URL, for example `/pages/clock/?tz=Europe/London`.
- Pages fetch external data through the data proxy: define a named source under `[data_sources.<name>]` in `server.toml` and call `VS.data('<name>')`.

### Modules

Clock, World clocks, Countdown, Calendar, RSS feed, Meal plan, Bins, Weather, Sun and moon, Air quality, Plex now playing, Frigate cameras, 3D printers, SABnzbd queue, Backups, Home Assistant sensors, Service status, Flights overhead, Photo frame, Image, Notice, QR code and Board are ready-made pages under `pages/` that resize to fit a whole screen or any block of a split screen. Add one from **Content → Add a module**; each one you add has its own settings, so the same module can appear several times configured differently. Feed and calendar addresses, the Plex token, the SABnzbd API key, the SafeHarbour token and the Home Assistant token stay on the server, which fetches the data for the page.

**Flights overhead** shows a live map of aircraft around a place with a card about one of them: photo, airline, type, registration, route, height and speed. Aircraft come from [adsb.fi](https://adsb.fi) ([adsb.lol](https://adsb.lol) as a fallback), routes from adsb.lol, photos from planespotters.net, and the map from OpenStreetMap, so it needs no account. Aircraft type names and airline names come from bundled tables in `server/flightdata/`, rebuilt with `tools/make_flight_data.py` (see that file for the sources); fix a wrong airline in `tools/airlines_extra.json` and rebuild. The server asks for aircraft at most every 10 seconds per item, however many screens show it (they limit faster polling), and about a point to the nearest kilometre rather than the exact place. A source that fails is left alone for a while: as long as a 429 reply asks, and an hour after a 403. Every module backs off the same way when its service fails, doubling up to 2 minutes, and shows the last good data meanwhile.

In a split screen, a module whose `module.json` has `"can_hide": true` can be set to disappear while it has nothing to show (nothing playing, every service up, no events, no headlines); the page says so with `VS.setActive(false)` and the other panes take its space. Or it can show another content item in its place instead: weather while the 3D printers are idle, say. Both pages stay loaded in the pane and it fades between them; if the stand-in can hide too and also has nothing, the pane disappears.

**SABnzbd queue** shows the download speed, what is left and each download's progress, plus anything being unpacked. Tick the categories whose download names may show; anything in another category (including categories added to SABnzbd later) reaches the screen without its name: neighbouring ones in the queue fold into one "Other items · N downloads" row with their combined progress, size and time left (as BingeStats does), or they are left out if you choose. The server strips the names before the page or the module cache on disk ever sees them.

**Home Assistant sensors** shows pages of readings that turn over every few seconds (dots along the bottom say which page is up). Each page is a set of entities, each shown as a big number, a gauge or a bar, with an optional label, unit, range, decimals, and Amber from / Red from limits that colour it (make Red lower than Amber when low is bad, such as a battery). A reading can be an entity's attribute instead of its state, such as a thermostat's `current_temperature`. Doors, motion and other binary sensors read as Open / Closed, Detected / Clear and so on, and timestamps as a time. The editor suggests entities from Home Assistant using the address and token on the Settings page; only the entities you pick are fetched, and only their readings reach the screen.

**Backups** shows what SafeHarbour is backing up right now: each running job with a progress bar, percent, time left, bytes and files done, tagged First run, PBS sync, Prune, Check or Restore where that applies, and the jobs queued behind it. While SafeHarbour doesn't know the numbers yet (connecting, waiting for PBS, a check) it shows what the job is doing in words instead. With nothing running it says so, shows the last few finished runs with a status dot, or hides in a split screen pane. It reads SafeHarbour's `/api/v1/feeds/live` (and `/api/v1/feeds/runs` when idle): give it SafeHarbour's address and a read token made in SafeHarbour under Settings, System, API tokens (`sh_…`); the token stays on the server. The name of the file being uploaded is only sent to the screen if you tick the option for it.

**Meal plan** shows today's meals large and the next few days beneath, and **Bins** shows the next collections, both from [HomeForm](https://github.com/marctew/homeform)'s feeds (`/api/v1/feeds/meals` and `/api/v1/feeds/bins`). Give each HomeForm's address and a read token made in HomeForm under Settings, API tokens; the token stays on the server.

The **Board** module shows whatever another system sends it, so a new data source can be an n8n workflow or a script instead of a new module:

```bash
curl -X POST http://vitalsigns.lan:8080/api/v1/boards/Workshop \
  -H 'Content-Type: application/json' -d '{"value": 12, "label": "Open jobs", "items": ["Smith, 09:30", "Jones, 11:00"]}'
```

The **Photo frame** shows an album uploaded on the **Photos** page.

A module is a page folder with a `module.json` listing its options (see [pages/weather/module.json](pages/weather/module.json)). Its page calls `VS.module()` for its options and `VS.moduleData()` for data, and sizes things with `calc(var(--s) * N)` from `/pages/_shared/module.css`. A new kind of outside data needs a provider in `server/modules.py`.

### Home Assistant

On the **Settings** page, enter the address and login of the MQTT broker Home Assistant uses. Every Pi and display then appears in Home Assistant by itself, as devices with entities: online status, a screen switch, a playlist selector, what is showing, page problems, the Pi's temperature, memory and power, buttons for Identify, Reload, Next, Previous, Restart browsers and Reboot, and a **Notice** per display: `notify.send_message` with that entity puts the words on the screen for 10 minutes (the first line biggest). Only the server talks to the broker; the Pis still talk only to the server. If the server stops, the entities show as unavailable.

An e-ink display appears as one device with its own entities: online (it made the wake it was told to make), battery, battery voltage, Wi-Fi signal, last and next check-in, what the panel shows and when it was drawn, page problem, data stale, a playlist selector, a **Show** selector (pick a content item to show it for 10 minutes; "Playlist" goes back) and a Draw again button.

For alerts, import `homeassistant/blueprints/vitalsigns_problem_alert.yaml` into Home Assistant (Settings, Automations, Blueprints) and pick which sensors to watch and where to send the notification. It covers displays and Pis going offline, page and power problems, stale data and a low e-ink battery. If you imported it before e-ink displays were added, import it again to get the battery option.

Turning the screen switch on or off is the same as the dashboard's Screen on / Screen off: it holds until the display's schedule next changes.

### Control API

For Home Assistant and n8n. Full contract in [shared/API.md](shared/API.md).

```bash
curl -X POST http://vitalsigns.lan:8080/api/v1/displays/signage-pi:left/override \
  -H 'Content-Type: application/json' -d '{"url": "https://example.com", "minutes": 5}'
```

Words work too, with no page to make first. The screen draws them as big as they fit:

```bash
curl -X POST http://vitalsigns.lan:8080/api/v1/displays/signage-pi:left/override \
  -H 'Content-Type: application/json' \
  -d '{"title": "Leave in 10 minutes", "text": "Dentist, 14:30", "icon": "leave", "minutes": 10}'
```

## Development

Without a config file the server keeps its data in `./data` (gitignored):

```bash
python -m venv .venv
.venv/bin/pip install -r server/requirements.txt -r agent/requirements.txt
VITALSIGNS_CONFIG=dev-server.toml .venv/bin/python -m server
```

The agent can run against any desktop Chrome or Chromium without a Wayland compositor: in its config set `detect_outputs = false`, `placement = "none"`, give each output a `width` and `height`, and optionally `extra_chromium_args = ["--headless=new"]`. Then `python -m agent --config dev-agent.toml`.

## Logs

```bash
journalctl -u vitalsigns-server -f
```

```bash
journalctl --user-unit vitalsigns-agent -f
```
