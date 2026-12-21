"""Pixel clocks (AWTRIX 3): adding one, its readings, the test panel and the background stats thread."""
import json
import sqlite3
import time

import pytest
import requests

from server import awtrix, ha_mqtt, services
from server import db as database

STATS = {"bat": 87, "lux": 12.5, "temp": 22.4, "hum": 41, "wifi_signal": -61, "uptime": 3600, "version": "0.98",
         "app": "Time", "bri": 90, "ip": "192.168.4.150"}


class FakeClock:
    """Stands in for one or more clocks' HTTP APIs. `replies` maps (method, path) to (status, body)."""

    def __init__(self):
        self.calls = []
        self.down = set()
        self.replies = {("GET", "stats"): (200, dict(STATS)), ("GET", "screen"): (200, [0] * 256)}

    def __call__(self, host, username, password, method, path, body=None):
        self.calls.append({"host": host, "auth": (username, password), "method": method, "path": path, "body": body})
        if host in self.down:
            raise requests.ConnectionError("refused")
        return self.replies.get((method, path), (200, {"ok": True} if method == "POST" else {}))


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(awtrix, "_http", fake)
    return fake


def add_clock(server, name="desk", host="192.168.4.150", **form):
    return server.post("/awtrix/add", name=name, host=host, **form)


def display_id(server, hostname="awtrix-desk"):
    with server.db() as db:
        return db.execute("SELECT d.id FROM displays d JOIN agents a ON a.id = d.agent_id WHERE a.hostname = ?",
                          (hostname,)).fetchone()[0]


def device(server):
    db = sqlite3.connect(str(server.data_dir / "vitalsigns.db"))
    db.row_factory = sqlite3.Row
    return db.execute("SELECT * FROM awtrix_devices").fetchone()


def panel(server, did, **body):
    return server.client.post(f"/displays/{did}/awtrix/test", json=body)


# --- adding --------------------------------------------------------------------------

def test_adding_a_clock_checks_it_answers_and_makes_a_display(server, clock):
    r = add_clock(server, mqtt_prefix="awtrix_desk")
    assert "Test panel" in r.get_data(as_text=True)
    assert clock.calls[0]["method"] == "GET" and clock.calls[0]["path"] == "stats"
    d = services.get_display(database.connect(str(server.data_dir / "vitalsigns.db")), "awtrix-desk:matrix")
    assert d["kind"] == "awtrix" and (d["width"], d["height"]) == (32, 8)
    assert d["online"] and d["current"] == {"name": "Time"}
    assert d["awtrix"]["firmware"] == "0.98" and d["awtrix"]["mqtt_prefix"] == "awtrix_desk"
    labels = {f["label"]: f["value"] for f in d["awtrix"]["readings"]}
    assert labels["Battery"] == "87%" and labels["Wi-Fi"] == "-61 dBm" and labels["Up for"] == "1h 0m"


def test_a_clock_that_does_not_answer_is_not_added(server, clock):
    clock.down.add("192.168.4.150")
    r = add_clock(server)
    assert "Nothing answered at 192.168.4.150" in r.get_data(as_text=True)
    assert device(server) is None


def test_something_that_is_not_awtrix_is_not_added(server, clock):
    clock.replies[("GET", "stats")] = (404, "Not found")
    assert "not like an AWTRIX 3 clock" in add_clock(server).get_data(as_text=True)
    clock.replies[("GET", "stats")] = (401, "")
    assert "wants a username and password" in add_clock(server).get_data(as_text=True)
    assert device(server) is None


@pytest.mark.parametrize("name, host", [("My desk", "1.2.3.4"), ("desk", "http://bad host"), ("", "1.2.3.4")])
def test_bad_names_and_addresses_are_refused(server, clock, name, host):
    add_clock(server, name=name, host=host)
    assert device(server) is None
    assert clock.calls == []


def test_the_same_address_or_name_cannot_be_added_twice(server, clock):
    add_clock(server)
    assert "already been added" in add_clock(server, name="other").get_data(as_text=True)
    assert "already a device called awtrix-desk" in add_clock(server, host="192.168.4.151").get_data(as_text=True)


def test_matrix_size_comes_from_the_clock_when_it_says(server, clock):
    clock.replies[("GET", "stats")] = (200, {**STATS, "matrix": {"width": 64, "height": 8}})
    add_clock(server)
    with server.db() as db:
        assert db.execute("SELECT width, height FROM displays WHERE kind = 'awtrix'").fetchone() == (64, 8)


def test_login_is_sent_and_the_password_kept_when_left_empty(server, clock):
    add_clock(server, username="admin", password="pw")
    assert clock.calls[-1]["auth"] == ("admin", "pw")
    did = display_id(server)
    server.post(f"/displays/{did}/awtrix", name="desk", host="192.168.4.150", username="admin", password="")
    assert device(server)["password"] == "pw"
    server.post(f"/displays/{did}/awtrix", name="study", host="192.168.4.150", username="admin", clear_password="1")
    assert device(server)["password"] == ""
    with server.db() as db:
        assert db.execute("SELECT hostname FROM agents").fetchone()[0] == "awtrix-study"


# --- the dashboard, agents and Home Assistant ----------------------------------------

def test_dashboard_and_display_page_show_the_clock(server, clock):
    add_clock(server)
    page = server.client.get("/").get_data(as_text=True)
    assert "Add a pixel clock" in page and "pixel clock" in page and "data-matrix=" in page
    page = server.client.get(f"/displays/{display_id(server)}").get_data(as_text=True)
    assert "Test panel" in page and "awtrix.js" in page
    assert "Identify" not in page and "Zoom for everything" not in page and "VNC here" not in page
    assert "Playlists by time" in page and "an address…" not in page


def test_the_clock_is_a_firmware_device_not_a_pi(server, clock):
    add_clock(server)
    agent = services.list_agents(database.connect(str(server.data_dir / "vitalsigns.db")))[0]
    assert agent["kind"] == "awtrix" and agent["online"] and not agent["version_drift"]
    assert any(f["label"] == "Firmware" for f in agent["facts"])


def test_home_assistant_gets_the_clocks_own_entities_only(server, clock):
    add_clock(server)
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    did = display_id(server)
    messages = ha_mqtt.build_messages(db, "homeassistant")
    configs = {t.split("/")[2]: json.loads(v) for t, v in messages.items() if t.endswith("/config")}
    assert set(configs) == {f"vitalsigns_display_{did}_{k}" for k in ("online", "showing", "problem", "screen",
                                                                       "playlist", "show")}
    assert configs[f"vitalsigns_display_{did}_online"]["device"]["manufacturer"] == "AWTRIX"
    state = json.loads(messages[f"vitalsigns/display/{did}/state"])
    assert state["online"] == "ON" and state["showing"] == "Time" and state["show"] == "Playlist"
    assert ha_mqtt.handle_command(db, f"vitalsigns/display/{did}/press/identify", "PRESS") is None
    assert ha_mqtt.handle_command(db, f"vitalsigns/display/{did}/set/screen", "OFF")
    assert services.get_display(db, did)["power_override"] == "off"


def test_online_follows_the_last_answer(server, clock):
    add_clock(server)
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    db.execute("UPDATE awtrix_devices SET last_ok = ?", (time.time() - awtrix.ONLINE_SECONDS - 1,))
    db.commit()
    assert not services.get_display(db, "awtrix-desk:matrix")["online"]


# --- the test panel ------------------------------------------------------------------

def test_push_a_custom_app(server, clock):
    add_clock(server)
    r = panel(server, display_id(server), action="app", name="vstest", text="Hello", color="#ff8800", progress="40",
             progressC="#00ff00", duration="5", lifetime="60", lifetimeMode="1", noScroll="on")
    assert r.status_code == 200 and r.json["ok"]
    sent = clock.calls[-1]
    assert sent["method"] == "POST" and sent["path"] == "custom?name=vstest"
    assert sent["body"] == {"text": "Hello", "color": "#FF8800", "progress": 40, "progressC": "#00FF00",
                            "duration": 5, "lifetime": 60, "lifetimeMode": 1, "noScroll": True}
    assert json.loads(device(server)["pushed"])["test"] == {"vstest": "test"}


def test_delete_and_clear_test_apps(server, clock):
    add_clock(server)
    did = display_id(server)
    panel(server, did, action="app", name="one", text="1")
    panel(server, did, action="app", name="two", text="2")
    panel(server, did, action="delete_app", name="one")
    assert clock.calls[-1]["body"] == {} and json.loads(device(server)["pushed"])["test"] == {"two": "test"}
    r = server.client.post(f"/displays/{did}/awtrix/clear")
    assert r.json == {"ok": True, "cleared": ["two"]}
    assert clock.calls[-1] == {"host": "192.168.4.150", "auth": ("", ""), "method": "POST", "path": "custom?name=two",
                               "body": {}}
    assert json.loads(device(server)["pushed"])["test"] == {}


def test_notification_options(server, clock):
    add_clock(server)
    panel(server, display_id(server), action="notify", text="Disk 13", color="#ff3b30", hold="on", no_stack="on",
         wakeup="on", rtttl="a:d=8,o=6,b=180:c")
    assert clock.calls[-1]["path"] == "notify"
    assert clock.calls[-1]["body"] == {"text": "Disk 13", "color": "#FF3B30", "hold": True, "stack": False, "wakeup": True,
                                       "rtttl": "a:d=8,o=6,b=180:c"}


@pytest.mark.parametrize("body, method, path, sent", [
    ({"action": "dismiss"}, "POST", "notify/dismiss", {}),
    ({"action": "indicator", "indicator": "2", "color": "#ffaa00", "blink": "500"}, "POST", "indicator2",
     {"color": "#FFAA00", "blink": 500}),
    ({"action": "indicator", "indicator": "1", "off": "1"}, "POST", "indicator1", {"color": "0"}),
    ({"action": "power", "power": "off"}, "POST", "power", {"power": False}),
    ({"action": "builtin", "TIM": "on"}, "POST", "settings", {"TIM": True, "DAT": False, "HUM": False, "TEMP": False,
                                                            "BAT": False}),
    ({"action": "nextapp"}, "POST", "nextapp", {}),
    ({"action": "switch", "name": "vstest"}, "POST", "switch", {"name": "vstest"}),
    ({"action": "loop"}, "GET", "loop", None),
    ({"action": "raw", "method": "POST", "path": "/api/custom?name=x", "body": '{"text": "hi"}'}, "POST",
     "custom?name=x", {"text": "hi"}),
    ({"action": "raw", "method": "get", "path": "api/effects"}, "GET", "effects", None),
])
def test_panel_actions_become_api_calls(server, clock, body, method, path, sent):
    add_clock(server)
    r = panel(server, display_id(server), **body)
    assert r.json["ok"], r.json
    assert (clock.calls[-1]["method"], clock.calls[-1]["path"], clock.calls[-1]["body"]) == (method, path, sent)


@pytest.mark.parametrize("body, message", [
    ({"action": "raw", "method": "GET", "path": "../edit"}, "isn't one of the clock's API paths"),
    ({"action": "raw", "method": "GET", "path": "http://elsewhere/"}, "isn't one of the clock's API paths"),
    ({"action": "raw", "method": "DELETE", "path": "stats"}, "GET or POST"),
    ({"action": "raw", "method": "POST", "path": "notify", "body": "{nope"}, "isn't JSON"),
    ({"action": "app", "name": "bad name", "text": "x"}, "letters, digits and underscores"),
    ({"action": "app", "name": "x"}, "at least the text"),
    ({"action": "app", "name": "x", "text": "y", "color": "orange"}, "colour like #FF8800"),
    ({"action": "app", "name": "x", "text": "y", "progress": "150"}, "between 0 and 100"),
    ({"action": "explode"}, "Unknown test action"),
])
def test_panel_refuses_bad_input_without_calling_the_clock(server, clock, body, message):
    add_clock(server)
    before = len(clock.calls)
    r = panel(server, display_id(server), **body)
    assert r.status_code == 400 and message in r.json["error"]
    assert len(clock.calls) == before


def test_panel_reports_a_clock_that_is_away(server, clock):
    add_clock(server)
    clock.down.add("192.168.4.150")
    r = panel(server, display_id(server), action="stats")
    assert r.status_code == 502 and "could not connect" in r.json["error"]
    assert "could not connect" in device(server)["last_error"]


def test_panel_shows_the_clocks_own_errors(server, clock):
    add_clock(server)
    clock.replies[("POST", "notify")] = (400, "bad json")
    r = panel(server, display_id(server), action="notify", text="x")
    assert r.status_code == 200 and not r.json["ok"] and r.json["status"] == 400 and r.json["reply"] == "bad json"


def test_panel_is_only_for_pixel_clocks(server, clock):
    server.poll()
    with server.db() as db:
        pi_display = db.execute("SELECT id FROM displays").fetchone()[0]
    assert panel(server, pi_display, action="stats").status_code == 404


def test_live_view_returns_the_pixels(server, clock):
    add_clock(server)
    clock.replies[("GET", "screen")] = (200, [0xFF0000] + [0] * 255)
    r = server.client.get(f"/displays/{display_id(server)}/awtrix/screen")
    assert r.json == {"ok": True, "width": 32, "height": 8, "pixels": [0xFF0000] + [0] * 255}
    clock.replies[("GET", "screen")] = (404, "")
    assert server.client.get(f"/displays/{display_id(server)}/awtrix/screen").status_code == 502


def test_admin_routes_need_the_csrf_token(server, clock):
    add_clock(server)
    server.client.csrf = False
    assert panel(server, display_id(server), action="stats").status_code in (400, 403)


# --- the background thread ------------------------------------------------------------

def test_poller_reads_stats_when_due_and_skips_a_clock_that_failed(server, clock):
    add_clock(server)
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    now = time.time()
    clock.calls.clear()
    awtrix.Poller.pass_once(db, now)
    assert clock.calls == []                           # just added, so not due yet
    clock.replies[("GET", "stats")] = (200, {**STATS, "bat": 50})
    awtrix.Poller.pass_once(db, now + awtrix.STATS_SECONDS + 1)
    assert clock.calls[-1]["path"] == "stats"
    assert json.loads(device(server)["stats"])["bat"] == 50

    clock.down.add("192.168.4.150")
    db.execute("UPDATE awtrix_devices SET last_ok = 0")
    db.commit()
    awtrix.Poller.pass_once(db, time.time())
    calls = len(clock.calls)
    assert device(server)["failed_at"]
    awtrix.Poller.pass_once(db, time.time() + 1)
    assert len(clock.calls) == calls                   # left alone for SKIP_SECONDS after a failure
    awtrix.Poller.pass_once(db, time.time() + awtrix.SKIP_SECONDS + 1)
    assert len(clock.calls) == calls + 1


def test_a_restart_of_the_clock_forgets_what_was_pushed(server, clock):
    add_clock(server)
    panel(server, display_id(server), action="app", name="vstest", text="hi")
    clock.replies[("GET", "stats")] = (200, {**STATS, "uptime": 5})
    panel(server, display_id(server), action="stats")   # a manual read keeps the stats but not the restart rule
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    db.execute("UPDATE awtrix_devices SET stats = ?", (json.dumps(STATS),))
    db.commit()
    awtrix.read_stats(db, db.execute("SELECT * FROM awtrix_devices").fetchone())
    assert json.loads(device(server)["pushed"]) == {"test": {}, "scheduled": None}


def test_forgetting_the_device_removes_the_clock(server, clock):
    add_clock(server)
    with server.db() as db:
        agent_id = db.execute("SELECT id FROM agents").fetchone()[0]
    server.post(f"/agents/{agent_id}/delete")
    assert device(server) is None
    with server.db() as db:
        assert db.execute("SELECT COUNT(*) FROM displays").fetchone()[0] == 0


def test_an_old_database_gets_the_table(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE agents (id INTEGER PRIMARY KEY, hostname TEXT NOT NULL UNIQUE, last_seen REAL NOT NULL DEFAULT 0)")
    conn.commit()
    conn.close()
    conn = database.connect(str(path))
    conn.executescript(database.SCHEMA)
    database.migrate(conn)
    assert {r["name"] for r in conn.execute("PRAGMA table_info(awtrix_devices)")} >= {"host", "stats", "pushed", "failed_at"}
