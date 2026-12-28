"""AWTRIX 3 pixel clocks (Ulanzi TC001): the third kind of display. Spec: docs/specs/awtrix.md.

A clock is added by its address. A background thread reads its stats and keeps it showing what it should: one
custom app per page of each playlist item's glance (server/glances.py), in playlist order, beside the clock's own
Time app; an override as a held notification; the screen on or off by its power schedules. The clock rotates its
apps itself. The test panel on the display page sends the firmware's own API calls by hand.

The firmware never calls in. Everything here is a REST call from the server to the clock's HTTP API, through
`_http`, the one function tests replace.
"""
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime

import requests

from . import glances, messages
from .services import ServiceError

log = logging.getLogger("server.awtrix")

TIMEOUT = 3                 # seconds for one call; a clock that does not answer must not hold anything up
ONLINE_SECONDS = 90         # answered within this long: online
STATS_SECONDS = 30          # how often the background thread reads each clock's stats
SKIP_SECONDS = 30           # after a failed call, leave that clock alone this long
REPUSH_SECONDS = 600        # send unchanged apps again this often, in case the clock lost them unnoticed
MIN_PAGE_SECONDS = 4        # a playlist item's time is shared between its glance's pages, but not below this
BRIGHTNESS_MODES = ("", "auto", "fixed")     # "" leaves brightness as the clock has it
APP_NAME = re.compile(r"^vs(\d+)(?:_\d+)?$")
DEFAULT_SIZE = (32, 8)
BUILTIN_APPS = (("TIM", "Time"), ("DAT", "Date"), ("HUM", "Humidity"), ("TEMP", "Temperature"), ("BAT", "Battery"))
TEST_APP = re.compile(r"^[A-Za-z0-9_]{1,24}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,252})(:\d{1,5})?$")
_PREFIX = re.compile(r"^[A-Za-z0-9_/-]{0,64}$")
_COLOUR = re.compile(r"^#[0-9A-Fa-f]{6}$")
# What the raw box on the test panel may call: the firmware's API paths, and nothing else on the device.
_RAW_PATH = re.compile(r"^(?:stats|loop|effects|transitions|screen|settings|custom|notify|notify/dismiss|apps|switch|"
                       r"nextapp|previousapp|indicator[123]|power|sleep|sound|rtttl|moodlight|reboot|"
                       r"stats/effects|stats/transitions)(?:\?[A-Za-z0-9_=&.-]*)?$")


# --- talking to the clock ---------------------------------------------------------

def _http(host, username, password, method, path, body=None):
    """One call to a clock's API. Returns (HTTP status, parsed JSON or text). Raises requests.RequestException."""
    auth = (username, password) if username else None
    data = None if body is None else json.dumps(body)
    r = requests.request(method, f"http://{host}/api/{path}", data=data, auth=auth, timeout=TIMEOUT,
                         headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text


def _short(e):
    if isinstance(e, requests.Timeout):
        return f"no answer within {TIMEOUT} seconds"
    if isinstance(e, requests.ConnectionError):
        return "could not connect"
    return e.__class__.__name__


def call(db, dev, method, path, body=None):
    """Call a clock and note how it went on its row. Returns (status, reply); raises ServiceError when it fails."""
    now = time.time()
    try:
        status, reply = _http(dev["host"], dev["username"], dev["password"], method, path, body)
    except requests.RequestException as e:
        error = f"{dev['host']}: {_short(e)}"
        db.execute("UPDATE awtrix_devices SET last_error = ?, failed_at = ? WHERE agent_id = ?",
                   (error, now, dev["agent_id"]))
        db.commit()
        raise ServiceError(f"The clock did not answer ({error})", 502)
    if status == 401:
        error = "the clock turned the username or password down"
    elif status >= 400:
        error = f"the clock answered {status} to {method} /api/{path}"
    else:
        error = ""
    db.execute("UPDATE awtrix_devices SET last_ok = ?, last_error = ?, failed_at = 0 WHERE agent_id = ?",
               (now, error, dev["agent_id"]))
    db.execute("UPDATE agents SET last_seen = ? WHERE id = ?", (now, dev["agent_id"]))
    db.commit()
    return status, reply


def read_stats(db, dev):
    """Fetch /api/stats, keep it on the device's row and return it."""
    status, stats = call(db, dev, "GET", "stats")
    if status != 200 or not isinstance(stats, dict):
        raise ServiceError(f"The clock's /api/stats answered {status} without the readings")
    db.execute("UPDATE awtrix_devices SET stats = ? WHERE agent_id = ?", (json.dumps(stats), dev["agent_id"]))
    if stats.get("uptime") is not None and stats.get("uptime") < json.loads(dev["stats"] or "{}").get("uptime", 0):
        # It restarted, and custom apps live in its memory: send everything again on the next pass.
        db.execute("UPDATE awtrix_devices SET pushed = ? WHERE agent_id = ?",
                   (json.dumps({"test": {}, "scheduled": load_state(dev).get("scheduled")}), dev["agent_id"]))
    if stats.get("version"):
        db.execute("UPDATE agents SET git_sha = ? WHERE id = ?", (str(stats["version"])[:40], dev["agent_id"]))
    db.commit()
    return stats


# --- what was sent (awtrix_devices.pushed) --------------------------------------------
#
# {"order": [app names in the order pushed], "hashes": {name: body hash}, "sent_at": time of the last full send,
#  "override": hash of the notification up or null, "power": true/false/null, "stale": true/false/null,
#  "scheduled": the schedule's on/off at the last pass, "skipped": [{"name", "error"}], "test": {test-panel apps}}

def load_state(dev):
    state = json.loads(dev["pushed"] or "{}")
    if state and "order" not in state and "test" not in state:     # the first version kept only test apps, flat
        state = {"test": state}
    state.setdefault("test", {})
    return state


def save_state(db, dev, state):
    db.execute("UPDATE awtrix_devices SET pushed = ? WHERE agent_id = ?", (json.dumps(state, sort_keys=True), dev["agent_id"]))
    db.commit()


# --- devices ----------------------------------------------------------------------

def device_for_display(db, display_id):
    return db.execute("SELECT v.* FROM awtrix_devices v JOIN displays d ON d.agent_id = v.agent_id"
                      " WHERE d.id = ? AND d.kind = 'awtrix'", (display_id,)).fetchone()


def device_for_agent(db, agent_id):
    return db.execute("SELECT * FROM awtrix_devices WHERE agent_id = ?", (agent_id,)).fetchone()


def _check(name, host, prefix):
    name = (name or "").strip().lower()
    host = (host or "").strip().removeprefix("http://").rstrip("/")
    prefix = (prefix or "").strip()
    if not _NAME.match(name):
        raise ServiceError("Give the clock a short name: lower-case letters, digits and dashes, such as desk")
    if not _HOST.match(host):
        raise ServiceError("The address is the clock's IP address or host name, such as 192.168.4.150")
    if not _PREFIX.match(prefix):
        raise ServiceError("The MQTT prefix is letters, digits, underscores, dashes and slashes, as set on the clock")
    return name, host, prefix


def add(db, name, host, username="", password="", mqtt_prefix=""):
    """Add a clock by its address. It must answer first. Returns the new display's id."""
    name, host, mqtt_prefix = _check(name, host, mqtt_prefix)
    username = (username or "").strip()
    if db.execute("SELECT 1 FROM awtrix_devices WHERE host = ?", (host,)).fetchone():
        raise ServiceError(f"A clock at {host} has already been added")
    hostname = f"awtrix-{name}"
    if db.execute("SELECT 1 FROM agents WHERE hostname = ?", (hostname,)).fetchone():
        raise ServiceError(f"There is already a device called {hostname}")
    try:
        status, stats = _http(host, username, password or "", "GET", "stats")
    except requests.RequestException as e:
        raise ServiceError(f"Nothing answered at {host} ({_short(e)}). Is the clock on, and is that its address?")
    if status == 401:
        raise ServiceError("The clock wants a username and password: they are set on its own web page")
    if status != 200 or not isinstance(stats, dict):
        raise ServiceError(f"{host} answered, but not like an AWTRIX 3 clock (/api/stats gave {status})")
    width, height = _size(stats)
    now = time.time()
    agent_id = db.execute("INSERT INTO agents (hostname, last_seen, git_sha) VALUES (?, ?, ?)",
                          (hostname, now, str(stats.get("version", ""))[:40])).lastrowid
    display_id = db.execute(
        "INSERT INTO displays (agent_id, connector, name, width, height, orientation, kind, transition)"
        " VALUES (?, 'awtrix', 'matrix', ?, ?, 'landscape', 'awtrix', 'none')", (agent_id, width, height)).lastrowid
    db.execute("INSERT INTO awtrix_devices (agent_id, host, username, password, mqtt_prefix, stats, last_ok)"
               " VALUES (?, ?, ?, ?, ?, ?, ?)",
               (agent_id, host, username, password or "", mqtt_prefix, json.dumps(stats), now))
    db.commit()
    return display_id


def _size(stats):
    """The matrix size, if the firmware reports it (verify on device), else 32 x 8."""
    matrix = stats.get("matrix")
    if isinstance(matrix, dict) and isinstance(matrix.get("width"), int) and isinstance(matrix.get("height"), int):
        return matrix["width"], matrix["height"]
    return DEFAULT_SIZE


def save_settings(db, display_id, form):
    dev = device_for_display(db, display_id)
    if dev is None:
        raise ServiceError("Not a pixel clock", 404)
    name = db.execute("SELECT a.hostname FROM agents a WHERE a.id = ?", (dev["agent_id"],)).fetchone()["hostname"]
    name, host, prefix = _check(form.get("name") or name.removeprefix("awtrix-"), form.get("host"), form.get("mqtt_prefix"))
    if db.execute("SELECT 1 FROM awtrix_devices WHERE host = ? AND agent_id != ?", (host, dev["agent_id"])).fetchone():
        raise ServiceError(f"Another clock is already at {host}")
    hostname = f"awtrix-{name}"
    if db.execute("SELECT 1 FROM agents WHERE hostname = ? AND id != ?", (hostname, dev["agent_id"])).fetchone():
        raise ServiceError(f"There is already a device called {hostname}")
    username = (form.get("username") or "").strip()
    # The password box is left empty to keep the stored password; ticking "no password" clears it.
    password = "" if form.get("clear_password") or not username else (form.get("password") or dev["password"])
    mode = form.get("brightness_mode", dev["brightness_mode"])
    if mode not in BRIGHTNESS_MODES:
        raise ServiceError("Brightness is automatic, a set level, or as the clock has it")
    night = form.get("night_mode", dev["night_mode"])
    if night not in ("off", "dim"):
        raise ServiceError("Outside its schedules the matrix is either off or dimmed")
    if night == "dim" and not mode:
        raise ServiceError("Night dimming needs a daytime brightness to go back to: choose automatic or a level")
    level = _number(form.get("brightness"), 1, 100, "Brightness") or dev["brightness"]
    night_level = _number(form.get("night_brightness"), 1, 100, "Night brightness") or dev["night_brightness"]
    db.execute("UPDATE awtrix_devices SET host = ?, username = ?, password = ?, mqtt_prefix = ?, brightness_mode = ?,"
               " brightness = ?, night_mode = ?, night_brightness = ? WHERE agent_id = ?",
               (host, username, password, prefix, mode, level, night, night_level, dev["agent_id"]))
    db.execute("UPDATE agents SET hostname = ? WHERE id = ?", (hostname, dev["agent_id"]))
    db.commit()


def is_online(dev, now):
    return now - dev["last_ok"] < ONLINE_SECONDS


def _uptime(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return None
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    return f"{days}d {hours}h" if days else f"{hours}h {rest // 60}m"


def readings(dev):
    """The clock's stats as (label, value, is a warning) rows."""
    stats = json.loads(dev["stats"] or "{}")
    rows = []
    if stats.get("version"):
        rows.append(("Firmware", f"AWTRIX {stats['version']}", False))
    rows.append(("Address", dev["host"], False))
    if isinstance(stats.get("wifi_signal"), (int, float)):
        rows.append(("Wi-Fi", f"{stats['wifi_signal']} dBm", stats["wifi_signal"] < -78))
    if isinstance(stats.get("bat"), (int, float)):
        rows.append(("Battery", f"{stats['bat']}%", stats["bat"] < 20))
    if isinstance(stats.get("lux"), (int, float)):
        rows.append(("Light", f"{stats['lux']:g} lux", False))
    if isinstance(stats.get("temp"), (int, float)):
        rows.append(("Temperature", f"{stats['temp']:g} °C", False))
    if isinstance(stats.get("hum"), (int, float)):
        rows.append(("Humidity", f"{stats['hum']:g}%", False))
    if isinstance(stats.get("bri"), (int, float)):
        rows.append(("Brightness", f"{stats['bri']}", False))
    if _uptime(stats.get("uptime")):
        rows.append(("Up for", _uptime(stats["uptime"]), False))
    if dev["last_ok"]:
        rows.append(("Last answered", datetime.fromtimestamp(dev["last_ok"]).strftime("%H:%M:%S"), False))
    return rows


def device_facts(db, agent_id):
    dev = device_for_agent(db, agent_id)
    if dev is None:
        return []
    return [{"label": label, "value": value, "warn": warn} for label, value, warn in readings(dev)]


def display_fields(db, row, now):
    """What services._display_dict adds for a pixel clock."""
    dev = device_for_agent(db, row["agent_id"])
    if dev is None:
        return {}
    stats = json.loads(dev["stats"] or "{}")
    state = load_state(dev)
    app = stats.get("app")
    showing = app
    match = APP_NAME.match(app or "")
    if match:
        found = db.execute("SELECT name FROM content_items WHERE id = ?", (int(match.group(1)),)).fetchone()
        showing = found["name"] if found else app
    elif app == "Notification" and db.execute("SELECT 1 FROM overrides WHERE display_id = ? AND expires_at > ?",
                                              (row["id"], now)).fetchone():
        showing = "override"
    errors = [{"name": dev["host"], "error": dev["last_error"]}] if dev["last_error"] else []
    errors += [s for s in state.get("skipped", []) if s.get("error")]
    return {
        "online": is_online(dev, now),
        "version_drift": False,
        "screen_on": state.get("power") is not False,
        "current": {"name": showing} if showing else None,
        "errors": errors,
        "screenshot_url": None,
        "awtrix": {
            "host": dev["host"], "username": dev["username"], "has_password": bool(dev["password"]),
            "mqtt_prefix": dev["mqtt_prefix"], "firmware": stats.get("version", ""), "app": app or "",
            "brightness_mode": dev["brightness_mode"], "brightness": dev["brightness"],
            "night_mode": dev["night_mode"], "night_brightness": dev["night_brightness"],
            "last_ok": dev["last_ok"], "last_error": dev["last_error"],
            "readings": [{"label": label, "value": value, "warn": warn} for label, value, warn in readings(dev)],
        },
    }


# --- the test panel ---------------------------------------------------------------

def _text(value, limit=200):
    return str(value or "").strip()[:limit]


def _number(value, low, high, what):
    if value in (None, ""):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        raise ServiceError(f"{what} must be a whole number")
    if not low <= n <= high:
        raise ServiceError(f"{what} must be between {low} and {high}")
    return n


def _colour(value, what="Colour"):
    value = _text(value, 7)
    if not value:
        return None
    if not _COLOUR.match(value):
        raise ServiceError(f"{what} must be a colour like #FF8800")
    return value.upper()


def _app_body(form, notification=False):
    """The fields the test panel offers for a custom app or a notification, checked, with empty ones left out."""
    body = {}
    if _text(form.get("text")):
        body["text"] = _text(form.get("text"))
    if _text(form.get("icon"), 64):
        body["icon"] = _text(form.get("icon"), 64)
    for key, what in (("color", "Text colour"), ("progressC", "Progress colour"), ("progressBC", "Progress background")):
        if _colour(form.get(key), what):
            body[key] = _colour(form.get(key), what)
    for key, low, high, what in (("progress", 0, 100, "Progress"), ("duration", 1, 3600, "Duration"),
                                 ("lifetime", 1, 86400, "Lifetime"), ("lifetimeMode", 0, 1, "Lifetime mode"),
                                 ("pos", 0, 100, "Position")):
        n = _number(form.get(key), low, high, what)
        if n is not None:
            body[key] = n
    for key in ("noScroll", "center", "pushIcon_off"):
        if form.get(key):
            if key == "pushIcon_off":
                body["pushIcon"] = 0
            else:
                body[key] = True
    if notification:
        for key in ("hold", "wakeup"):
            if form.get(key):
                body[key] = True
        if form.get("no_stack"):
            body["stack"] = False
        if _text(form.get("rtttl"), 400):
            body["rtttl"] = _text(form.get("rtttl"), 400)
    if not body:
        raise ServiceError("Fill in at least the text")
    return body


def test_request(form):
    """Turn a test-panel action into (method, path, body, app name it creates or deletes, or None)."""
    action = form.get("action")
    if action in ("stats", "loop", "screen", "effects", "transitions"):
        return "GET", action, None, None
    if action in ("app", "delete_app"):
        name = _text(form.get("name"), 24) or "vstest"
        if not TEST_APP.match(name):
            raise ServiceError("An app name is up to 24 letters, digits and underscores")
        if APP_NAME.match(name):
            raise ServiceError("Names like vs12 belong to playlist items: choose another, such as vstest")
        if action == "delete_app":
            return "POST", f"custom?name={name}", {}, name
        return "POST", f"custom?name={name}", _app_body(form), name
    if action == "notify":
        return "POST", "notify", _app_body(form, notification=True), None
    if action == "dismiss":
        return "POST", "notify/dismiss", {}, None
    if action == "indicator":
        n = _number(form.get("indicator"), 1, 3, "Indicator") or 1
        if form.get("off"):
            return "POST", f"indicator{n}", {"color": "0"}, None
        body = {"color": _colour(form.get("color"), "Indicator colour") or "#FF0000"}
        for key, what in (("blink", "Blink"), ("fade", "Fade")):
            ms = _number(form.get(key), 0, 10000, f"{what} (milliseconds)")
            if ms:
                body[key] = ms
        return "POST", f"indicator{n}", body, None
    if action == "power":
        return "POST", "power", {"power": form.get("power") == "on"}, None
    if action == "builtin":
        return "POST", "settings", {key: bool(form.get(key)) for key, _ in BUILTIN_APPS}, None
    if action in ("nextapp", "previousapp"):
        return "POST", action, {}, None
    if action == "switch":
        name = _text(form.get("name"), 40)
        if not name:
            raise ServiceError("Name the app to switch to (its name in the loop, such as Time or vstest)")
        return "POST", "switch", {"name": name}, None
    if action == "raw":
        method = (form.get("method") or "GET").upper()
        path = _text(form.get("path"), 120).removeprefix("/").removeprefix("api/")
        if method not in ("GET", "POST"):
            raise ServiceError("The method is GET or POST")
        if not _RAW_PATH.match(path):
            raise ServiceError("That isn't one of the clock's API paths (stats, custom?name=…, notify, settings, …)")
        body = None
        if method == "POST":
            raw = (form.get("body") or "").strip()
            try:
                body = json.loads(raw) if raw else {}
            except ValueError as e:
                raise ServiceError(f"The body isn't JSON: {e}")
        return method, path, body, None
    raise ServiceError("Unknown test action")


def run_test(db, display_id, form):
    """Send one test-panel action to the clock. Returns what was sent and what came back, for the panel's log."""
    dev = device_for_display(db, display_id)
    if dev is None:
        raise ServiceError("Not a pixel clock", 404)
    method, path, body, app = test_request(form)
    status, reply = call(db, dev, method, path, body)
    if app and status < 400:        # remember test apps, so "Clear test apps" can remove them all
        state = load_state(device_for_display(db, display_id))
        if body:
            state["test"][app] = "test"
        else:
            state["test"].pop(app, None)
        save_state(db, dev, state)
    if path == "stats" and status == 200 and isinstance(reply, dict):
        db.execute("UPDATE awtrix_devices SET stats = ? WHERE agent_id = ?", (json.dumps(reply), dev["agent_id"]))
        db.commit()
    return {"ok": status < 400, "status": status, "request": {"method": method, "path": f"/api/{path}", "body": body},
            "reply": reply}


def clear_test_apps(db, display_id):
    """Delete every app the test panel created on the clock. Returns their names."""
    dev = device_for_display(db, display_id)
    if dev is None:
        raise ServiceError("Not a pixel clock", 404)
    state = load_state(dev)
    names = sorted(state["test"])
    for name in names:
        call(db, dev, "POST", f"custom?name={name}", {})
    state["test"] = {}
    save_state(db, dev, state)
    return names


def screen(db, display_id):
    """The matrix as the clock shows it now: a list of width x height colours as integers (/api/screen)."""
    dev = device_for_display(db, display_id)
    if dev is None:
        raise ServiceError("Not a pixel clock", 404)
    status, reply = call(db, dev, "GET", "screen")
    if status != 200 or not isinstance(reply, list):
        raise ServiceError(f"The clock's /api/screen answered {status} without the pixels", 502)
    return reply


# --- what the clock should show ------------------------------------------------------

def _active_playlist(db, display_id, now):
    from . import eink, services
    when = datetime.fromtimestamp(now)
    for rule in services.playlist_rules(db, display_id):
        if eink.period_active(rule, when):
            return rule["playlist_id"]
    assigned = db.execute("SELECT playlist_id FROM assignments WHERE display_id = ?", (display_id,)).fetchone()
    return assigned["playlist_id"] if assigned else None


def item_pages(row, now):
    """(pages, why not) for one content item: its glance's pages, or None and the reason it shows nothing.
    Needs an app context, for the module's options and data."""
    from . import modules
    if row["kind"] != "module":
        return None, "Web pages can't be shown on a pixel clock"
    if row["module"] in glances.NATIVE:
        return None, glances.NATIVE[row["module"]]
    glance = glances.GLANCES.get(row["module"])
    if glance is None:
        return None, "This module has no pixel-clock view yet"
    manifest, cfg = modules._instance(row["id"])
    if manifest is None:
        return None, "Unknown module"
    data = None
    if manifest.get("data"):
        body, status = modules.fetch_data(row["id"])
        if status != 200:
            return None, (body or {}).get("error") or f"Its data could not be loaded ({status})"
        data = body
    try:
        return glance(data, cfg, now), None
    except (KeyError, TypeError, ValueError) as e:
        log.warning("Glance %s for item %s failed: %r", row["module"], row["id"], e)
        return None, "Its data was not understood"


def _stale(row, data_dir):
    """The item's data has not been fetched successfully for over twice its refresh time."""
    from . import modules
    manifest = modules.list_modules().get(row["module"])
    provider = modules.PROVIDERS.get((manifest or {}).get("data"))
    if not provider:
        return False
    last = modules.last_success(data_dir, row["id"])
    return bool(last) and time.time() - last > max(2 * provider[1], 120)


def screen_wanted(db, display_id, now, state):
    """(screen on?, the schedule's own answer). A manual switch holds until the schedule next changes."""
    from . import eink, services
    schedules = services.display_schedules(db, display_id)
    when = datetime.fromtimestamp(now)
    scheduled = not schedules or any(eink.period_active(s, when) for s in schedules)
    forced = db.execute("SELECT power_override FROM displays WHERE id = ?", (display_id,)).fetchone()["power_override"]
    if forced and state.get("scheduled") is not None and state["scheduled"] != scheduled:
        services.set_power_override(db, display_id, None)       # the schedule moved on: the manual switch ends
        forced = ""
    return (forced == "on") if forced else scheduled, scheduled, forced


def to_bri(percent):
    """A brightness percentage as the firmware's BRI (1 to 255; 0 would blank the matrix)."""
    return max(1, min(255, round(int(percent) * 255 / 100)))


def brightness(dev, power, forced, override):
    """(matrix on?, the /api/settings brightness to have, or None to leave it). Outside the screen schedules the
    matrix is either off or, with night dimming, on at the night brightness; a manual "off" still turns it off."""
    if not power and not override and forced != "off" and dev["night_mode"] == "dim":
        return True, {"ABRI": False, "BRI": to_bri(dev["night_brightness"])}
    if dev["brightness_mode"] == "auto":
        return power or bool(override), {"ABRI": True}
    if dev["brightness_mode"] == "fixed":
        return power or bool(override), {"ABRI": False, "BRI": to_bri(dev["brightness"])}
    return power or bool(override), None


def desired(db, display_id, now, data_dir, state, dev=None):
    """What the clock should have: apps [(name, body)], an override notification or None, the screen, stale data,
    and the playlist items it can't show."""
    from . import eink
    apps, skipped, stale = [], [], False
    playlist_id = _active_playlist(db, display_id, now)
    for row in (eink.playlist_items(db, playlist_id) if playlist_id else []):
        pages, why = item_pages(row, now)
        if why:
            skipped.append({"name": row["name"], "error": why})
            continue
        if not pages:
            continue                    # nothing to show right now ("can hide")
        stale = stale or _stale(row, data_dir)
        seconds = max(MIN_PAGE_SECONDS, int(row["duration"] or 0) // len(pages))
        for i, body in enumerate(pages):
            name = f"vs{row['id']}" if len(pages) == 1 else f"vs{row['id']}_{i}"
            apps.append((name, {**body, "duration": seconds}))

    override = None
    ov = db.execute("SELECT * FROM overrides WHERE display_id = ? AND expires_at > ? ORDER BY id DESC LIMIT 1",
                    (display_id, now)).fetchone()
    if ov:
        row = db.execute("SELECT * FROM content_items WHERE id = ?", (ov["content_id"],)).fetchone() \
            if ov["content_id"] else None
        pages = item_pages(row, now)[0] if row else None
        message = messages.load(ov["message"])
        if message:
            icon = messages.ICONS[message["icon"]][2] if message.get("icon") in messages.ICONS else "notice"
            override = glances.page(" · ".join([messages.label(message), *(message.get("text") or "").splitlines()]), icon)
        elif pages:
            override = dict(pages[0])
        else:
            override = glances.page(row["name"] if row else "Override", "notice")
        override.update(hold=True, stack=False, wakeup=True)

    power, scheduled, forced = screen_wanted(db, display_id, now, state)
    if dev is not None:
        power, bright = brightness(dev, power, forced, override)
    else:
        power, bright = power or bool(override), None
    return {"apps": apps, "override": override, "power": power, "brightness": bright, "scheduled": scheduled,
            "stale": stale, "skipped": skipped}


def _hash(body):
    return hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def push(db, dev, display_id, now, data_dir):
    """Bring one clock in step with what it should show. Sends only what changed."""
    state = load_state(dev)
    want = desired(db, display_id, now, data_dir, state, dev)
    names = [name for name, _ in want["apps"]]
    hashes = state.get("hashes", {})
    full = names != state.get("order") or now - state.get("sent_at", 0) > REPUSH_SECONDS
    if names != state.get("order"):
        # The firmware adds a new app at the end of its rotation and ignores `pos`, so to keep the playlist's
        # order everything ours is taken off and sent again in order.
        for name in state.get("order", []):
            call(db, dev, "POST", f"custom?name={name}", {})
        hashes = {}
    for name, body in want["apps"]:
        digest = _hash(body)
        if full or hashes.get(name) != digest:
            call(db, dev, "POST", f"custom?name={name}", body)
            hashes[name] = digest
    state.update(order=names, hashes={n: hashes[n] for n in names})
    if full:
        state["sent_at"] = now

    digest = _hash(want["override"]) if want["override"] else None
    if digest != state.get("override"):
        if want["override"]:
            call(db, dev, "POST", "notify", want["override"])
        elif state.get("override"):
            call(db, dev, "POST", "notify/dismiss", {})
        state["override"] = digest
    if want["brightness"] is not None and want["brightness"] != state.get("brightness"):
        call(db, dev, "POST", "settings", want["brightness"])
        state["brightness"] = want["brightness"]
    if want["power"] != state.get("power"):
        call(db, dev, "POST", "power", {"power": want["power"]})
        state["power"] = want["power"]
    if want["stale"] != state.get("stale"):
        call(db, dev, "POST", "indicator3", {"color": glances.COLOURS["bad"]} if want["stale"] else {"color": "0"})
        state["stale"] = want["stale"]
    state.update(scheduled=want["scheduled"], skipped=want["skipped"])
    save_state(db, dev, state)


# --- the background thread ----------------------------------------------------------

class Poller(threading.Thread):
    """Every PASS_SECONDS: keeps each clock showing what it should, and reads its stats every STATS_SECONDS."""

    PASS_SECONDS = 2

    def __init__(self, app):
        super().__init__(name="awtrix", daemon=True)
        self.app = app
        self.db_path = app.config["DB_PATH"]
        self._halt = threading.Event()
        self.alive_at = 0.0

    def stop(self):
        self._halt.set()

    def run(self):
        from .db import connect
        while not self._halt.is_set():
            self.alive_at = time.time()
            try:
                with self.app.app_context():
                    db = connect(self.db_path)
                    try:
                        self.pass_once(db, time.time(), self.app.config["VS"]["data_dir"])
                    finally:
                        db.close()
            except Exception:       # never let one bad pass end the thread
                log.exception("AWTRIX pass failed")
            self._halt.wait(self.PASS_SECONDS)

    @staticmethod
    def pass_once(db, now, data_dir=None):
        for dev in db.execute("SELECT * FROM awtrix_devices").fetchall():
            if dev["failed_at"] and now - dev["failed_at"] < SKIP_SECONDS:
                continue
            try:
                if now - dev["last_ok"] >= STATS_SECONDS:
                    read_stats(db, dev)
                if data_dir is not None:
                    dev = device_for_agent(db, dev["agent_id"])
                    display = db.execute("SELECT id FROM displays WHERE agent_id = ? AND kind = 'awtrix'",
                                         (dev["agent_id"],)).fetchone()
                    push(db, dev, display["id"], now, data_dir)
            except ServiceError as e:
                log.info("AWTRIX %s: %s", dev["host"], e)


poller = None


def start(app):
    global poller
    poller = Poller(app)
    poller.start()
    return poller
