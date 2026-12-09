"""AWTRIX 3 pixel clocks (Ulanzi TC001): the third kind of display. Spec: docs/specs/awtrix.md.

This first step is the device itself: adding a clock by its address, reading its stats in the background, and the
test panel on its display page, which sends the firmware's own API calls by hand so the spec's "Verify on device"
list can be worked through. Playlists, glances and Control Room alerts come later and build on this.

The firmware never calls in. Everything here is a REST call from the server to the clock's HTTP API, through
`_http`, the one function tests replace.
"""
import json
import logging
import re
import threading
import time
from datetime import datetime

import requests

from .services import ServiceError

log = logging.getLogger("server.awtrix")

TIMEOUT = 3                 # seconds for one call; a clock that does not answer must not hold anything up
ONLINE_SECONDS = 90         # answered within this long: online
STATS_SECONDS = 30          # how often the background thread reads each clock's stats
SKIP_SECONDS = 30           # after a failed call, leave that clock alone this long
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
        db.execute("UPDATE awtrix_devices SET pushed = '{}' WHERE agent_id = ?", (dev["agent_id"],))  # it restarted
    if stats.get("version"):
        db.execute("UPDATE agents SET git_sha = ? WHERE id = ?", (str(stats["version"])[:40], dev["agent_id"]))
    db.commit()
    return stats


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
    db.execute("UPDATE awtrix_devices SET host = ?, username = ?, password = ?, mqtt_prefix = ? WHERE agent_id = ?",
               (host, username, password, prefix, dev["agent_id"]))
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
    app = stats.get("app")
    return {
        "online": is_online(dev, now),
        "version_drift": False,
        "screen_on": True,
        "current": {"name": app} if app else None,
        "errors": [{"name": dev["host"], "error": dev["last_error"]}] if dev["last_error"] else [],
        "screenshot_url": None,
        "awtrix": {
            "host": dev["host"], "username": dev["username"], "has_password": bool(dev["password"]),
            "mqtt_prefix": dev["mqtt_prefix"], "firmware": stats.get("version", ""), "app": app or "",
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
        pushed = json.loads(dev["pushed"] or "{}")
        if body:
            pushed[app] = "test"
        else:
            pushed.pop(app, None)
        db.execute("UPDATE awtrix_devices SET pushed = ? WHERE agent_id = ?", (json.dumps(pushed), dev["agent_id"]))
        db.commit()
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
    names = sorted(json.loads(dev["pushed"] or "{}"))
    for name in names:
        call(db, dev, "POST", f"custom?name={name}", {})
    db.execute("UPDATE awtrix_devices SET pushed = '{}' WHERE agent_id = ?", (dev["agent_id"],))
    db.commit()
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


# --- the background thread ----------------------------------------------------------

class Poller(threading.Thread):
    """Reads every clock's stats every STATS_SECONDS, so Online and the readings stay current with nobody watching.
    The push loop for playlists will live here too."""

    PASS_SECONDS = 5

    def __init__(self, app):
        super().__init__(name="awtrix", daemon=True)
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
                db = connect(self.db_path)
                try:
                    self.pass_once(db, time.time())
                finally:
                    db.close()
            except Exception:       # never let one bad pass end the thread
                log.exception("AWTRIX pass failed")
            self._halt.wait(self.PASS_SECONDS)

    @staticmethod
    def pass_once(db, now):
        for dev in db.execute("SELECT * FROM awtrix_devices").fetchall():
            if dev["failed_at"] and now - dev["failed_at"] < SKIP_SECONDS:
                continue
            if now - dev["last_ok"] < STATS_SECONDS:
                continue
            try:
                read_stats(db, dev)
            except ServiceError as e:
                log.info("AWTRIX %s: %s", dev["host"], e)


poller = None


def start(app):
    global poller
    poller = Poller(app)
    poller.start()
    return poller
