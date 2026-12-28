# Vital Signs

Self-hosted digital signage: a Flask server controls what each monitor on a Raspberry Pi shows. Read DESIGN.md before changing behaviour; it records decisions that are already made.

Built to `docs/design/APP-STANDARD.md` and styled to `docs/design/DESIGN-SPEC.md`, with home screen icons to `docs/design/PWA-ICONS.md` (from `C:/ClaudeCowork/Design Uniformity`). Follow them; no one-off styles or layouts. The home screen PNGs and `favicon.ico` in `server/static/` are made from `server/static/brand/logo.svg` by `python tools/make_icons.py server/static`: never edit them by hand. The admin UI is Home category (teal). Its own styles are in `server/static/vitalsigns.css`; `server/static/design/`, `server/templates/macros/`, `server/templates/partials/`, `server/du_flask.py`, `server/du_auth.py` and `docs/design/` are copied in by the design updater, so never edit them here. Pages shown on the displays (`pages/`) are signage, not admin UI, and keep their own look.

The admin UI has one optional password (`python -m server set-password`) and optional sign-in with Pocket ID (`server/du_auth.py`, APP-STANDARD 14), configured by `VITALSIGNS_OIDC_*` in `/etc/vitalsigns.env` (`deploy/vitalsigns.env.example`, written by `pocketid_inbox.py`); it's a single-password app, so the password always stays and linked Pocket ID accounts sign in as the one owner. The session generation and the links are in `auth.json` beside the hash (`server/auth.py`). Signed-out pages (the login) extend `bare.html`: the brand and one card, no navigation. Every POST, PUT, PATCH and DELETE from a browser needs the CSRF token (base.html's meta tag and fetch wrapper, a hidden `csrf_token` field in every form); only machine routes with their own credentials are left out.

Public at https://vitalsigns.marctew.co.uk through the Cloudflare tunnel (cloudflared on LXC 702), for the signed-in admin UI only. `auth.tunnel_allowed()` is an allow-list: through the tunnel anything not on it answers 404, so a new route is LAN only until it's added there. Every `OPEN_PREFIXES` path (display pages, photos, the agent, data, module and e-ink APIs, `/healthz`) and the control API's token use stay LAN only; never put one on the allow-list. With no password set, the tunnel and any public address get 403.

## Layout

- `server/` Flask + SQLite (plain `sqlite3`, schema in `server/db.py`), server-rendered Jinja templates, vanilla JS. No build step, no ORM.
- `server/device_api.py` and `server/eink.py`: TRMNL e-ink displays. The device calls the first; the second decides what it shows, when it wakes, and draws the pictures in a headless Chromium (the renderer thread, started like the Home Assistant bridge). Spec: `docs/specs/trmnl-eink.md`.
- `server/awtrix.py` and `server/glances.py`: AWTRIX pixel clocks (Ulanzi TC001). The server calls each clock's HTTP API (`_http`, faked in tests); a thread (`awtrix.Poller`) reads their stats and pushes each playlist item as a custom app drawn by its module's glance. The test panel is `templates/_awtrix_test.html` and `static/awtrix.js`. Spec: `docs/specs/awtrix.md`; what the firmware really does is in `docs/on-device-verification.md`.
- `server/messages.py`: notices and photos sent to a screen. An override with a `message` is shown by the local page `/pages/on-screen/` (so no upload or page folder may be called `on-screen`). Its photos live in `<data_dir>/sent/`, aren't backed up, and go when no override uses them. Never log what a notice says.
- `agent/` Pi-side agent. `player.py` is one thread per display and the only code that talks to Chromium (over CDP, `cdp.py`). `browser.py` launches and places the window. `outputs.py` reads `wlr-randr` and renders kanshi / labwc config.
- `shared/` `protocol.py` (PROTOCOL_VERSION) and `API.md`, the contract both sides follow.
- `pages/` local pages. Folders starting with `_` are shared assets, not pages. A folder with a `module.json` is a module: a configurable page whose per-item options live in `content_items.config`, with data fetched by `server/modules.py`.
- `deploy/` install and update scripts, systemd unit templates (`@REPO@`, `@USER@` placeholders).

## Rules

- Both programs run from the repo root: `python -m server`, `python -m agent`. Python 3.11+. In production the server runs under gunicorn (`wsgi.py`, one worker) and deploys with `scripts/update.sh`; `/healthz` needs no login (LAN only). gunicorn reads `gunicorn.conf.py` from the repo root: it sets the access log's format, logs the visitor's `CF-Connecting-IP` only when the peer is cloudflared (`VITALSIGNS_TUNNEL_PEER`, like `auth.from_tunnel_peer()`), and keeps polls that went well (the agents', module data, `/healthz`) out of the access log.
- REST only between agent and server. No WebSocket, no MQTT. The agent polls. (The server alone may talk MQTT to Home Assistant: `server/ha_mqtt.py`.)
- Everything the agent shows is a URL in its own tab. Content is not iframed, with one exception Marc chose on 2026-10-04: split screens (`server/split.py`) put several content items in iframes on a grid on a server page, and the agent strips frame-blocking headers for those tabs.
- Admin pages run under a strict Content-Security-Policy (`du_web.security_headers`): no inline `<script>` or `on…=` in templates. Put code in `server/static/`, and pass data in a `<script type="application/json">`. What screens show (`DISPLAY_BLUEPRINTS` in `server/__init__.py`) is exempt.
- Use the shared classes in templates; `vitalsigns.css` never styles a bare element. `server/du_web.py`, `server/du_mqtt.py`, `server/static/design/` and `templates/macros/` come from Design Uniformity: never edit them.
- UI routes and the control API both go through `server/services.py`. Add operations there, not in the route.
- Changing the poll request or response means updating `shared/API.md` and, if old peers would break, bumping `PROTOCOL_VERSION`.
- Nothing may assume two displays, portrait, or 1080 x 2560. Nothing e-ink may assume four colours or 800 x 480: the size comes from the device and the inks from `eink.MODELS`.
- Runtime data, config with secrets and Chromium profiles stay out of the tracked tree.
- v2 items in DESIGN.md section 6 are not to be built yet, but must not be blocked.
- Anything marked "Verify on device" gets its findings written to `docs/on-device-verification.md`.

## Tests

`python -m pytest` from the repo root (install `requirements-dev.txt`). Add a test with every server or agent-logic change; `tests/conftest.py` has a `server` fixture with shortcuts for polling as an agent and posting forms. Schema changes need a migration in `server/db.py` and a test that upgrades an old database.

## Testing without a Pi

The agent runs against desktop Chrome with `detect_outputs = false`, `placement = "none"`, per-output `width`/`height` and `extra_chromium_args = ["--headless=new"]`. See the Development section of README.md.
