"""Pixel clocks showing playlists: the push loop (server/awtrix.py) and the glances (server/glances.py)."""
import json
import time
from datetime import datetime

import pytest

from server import awtrix, glances, services
from server import db as database
from tests.test_awtrix import FakeClock, add_clock, device, display_id


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(awtrix, "_http", fake)
    return fake


def notice(server, name, text):
    server.post("/content/module/notice", name=name, opt_text=text)
    return server.ids()[name]


def playlist(server, name, *items):
    server.post("/playlists", name=name)
    pid = server.ids("playlists")[name]
    for content_id, duration in items:
        server.post(f"/playlists/{pid}/items", content_id=str(content_id), duration=str(duration))
    return pid


def run(server, now=None):
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    with server.app.app_context():
        awtrix.Poller.pass_once(db, now or time.time(), server.data_dir)
    return db


def posts(clock, path=None):
    return [c for c in clock.calls if c["method"] == "POST" and (path is None or c["path"].startswith(path))]


@pytest.fixture
def ready(server, clock):
    add_clock(server)
    clock.calls.clear()
    return display_id(server)


def test_playlist_items_become_apps_in_order(server, clock, ready):
    a, b = notice(server, "First", "hello"), notice(server, "Second", "there")
    pid = playlist(server, "Clock", (a, 12), (b, 8))
    server.post(f"/displays/{ready}/assign", playlist_id=str(pid))
    run(server)
    apps = [(c["path"], c["body"]) for c in posts(clock, "custom")]
    assert [p for p, _ in apps] == [f"custom?name=vs{a}", f"custom?name=vs{b}"]
    assert apps[0][1]["text"] == "hello" and apps[0][1]["duration"] == 12 and apps[0][1]["icon"]
    state = json.loads(device(server)["pushed"])
    assert state["order"] == [f"vs{a}", f"vs{b}"] and state["power"] is True


def test_nothing_is_resent_until_it_changes(server, clock, ready):
    a = notice(server, "First", "hello")
    server.post(f"/displays/{ready}/assign", playlist_id=str(playlist(server, "Clock", (a, 10))))
    now = time.time()
    run(server, now)
    clock.calls.clear()
    run(server, now + 2)
    assert posts(clock) == []
    server.post(f"/content/{a}/module/notice", name="First", opt_text="changed")
    run(server, now + 4)
    assert [c["body"]["text"] for c in posts(clock, "custom")] == ["changed"]
    clock.calls.clear()
    run(server, now + awtrix.REPUSH_SECONDS + 10)       # sent again now and then, in case the clock lost it
    assert len(posts(clock, "custom")) == 1


def test_a_new_order_takes_ours_off_and_sends_them_again(server, clock, ready):
    a, b = notice(server, "First", "one"), notice(server, "Second", "two")
    pid = playlist(server, "Clock", (a, 10), (b, 10))
    server.post(f"/displays/{ready}/assign", playlist_id=str(pid))
    run(server)
    with server.db() as db:
        db.execute("UPDATE playlist_items SET position = 10 - position")
    clock.calls.clear()
    run(server)
    sent = [(c["path"], bool(c["body"])) for c in posts(clock, "custom")]
    assert sent == [(f"custom?name=vs{a}", False), (f"custom?name=vs{b}", False),
                    (f"custom?name=vs{b}", True), (f"custom?name=vs{a}", True)]


def test_unassigning_removes_the_apps_but_not_test_apps(server, clock, ready):
    a = notice(server, "First", "one")
    server.post(f"/displays/{ready}/assign", playlist_id=str(playlist(server, "Clock", (a, 10))))
    server.client.post(f"/displays/{ready}/awtrix/test", json={"action": "app", "name": "vstest", "text": "x"})
    run(server)
    server.post(f"/displays/{ready}/assign", playlist_id="")
    clock.calls.clear()
    run(server)
    assert [(c["path"], c["body"]) for c in posts(clock, "custom")] == [(f"custom?name=vs{a}", {})]
    assert json.loads(device(server)["pushed"])["test"] == {"vstest": "test"}


def test_items_a_clock_cannot_show_are_listed(server, clock, ready):
    url = server.add_content("Site")
    server.post("/content/module/clock", name="Time")
    pid = playlist(server, "Clock", (url, 10), (server.ids()["Time"], 10))
    server.post(f"/displays/{ready}/assign", playlist_id=str(pid))
    run(server)
    assert posts(clock, "custom") == []
    d = services.get_display(database.connect(str(server.data_dir / "vitalsigns.db")), ready)
    assert {e["name"]: e["error"] for e in d["errors"]} == {
        "Site": "Web pages can't be shown on a pixel clock", "Time": "The clock's own Time app shows the time"}


def test_a_playlist_rule_wins_while_it_is_on(server, clock, ready):
    a, b = notice(server, "Day", "day"), notice(server, "Night", "night")
    server.post(f"/displays/{ready}/assign", playlist_id=str(playlist(server, "Usual", (a, 10))))
    night = playlist(server, "Late", (b, 10))
    server.post("/schedules", name="All day", on="00:00", off="23:59", days=[str(d) for d in range(7)])
    with server.db() as db:
        schedule = db.execute("SELECT id FROM power_schedules").fetchone()[0]
    server.post(f"/displays/{ready}/playlist-rules", schedule_id=str(schedule), playlist_id=str(night))
    run(server, datetime.now().replace(hour=12).timestamp())
    assert [c["body"]["text"] for c in posts(clock, "custom")] == ["night"]


def test_an_override_is_a_held_notification_until_it_ends(server, clock, ready):
    a, b = notice(server, "Usual", "usual"), notice(server, "Alert", "look here")
    server.post(f"/displays/{ready}/assign", playlist_id=str(playlist(server, "Clock", (a, 10))))
    server.post(f"/displays/{ready}/override", content_id=str(b), minutes="5")
    now = time.time()
    run(server, now)
    note = posts(clock, "notify")
    assert len(note) == 1 and note[0]["body"]["text"] == "look here"
    assert note[0]["body"]["hold"] is True and note[0]["body"]["stack"] is False
    run(server, now + 2)
    assert len(posts(clock, "notify")) == 1                     # not sent again while it stays the same
    d = services.get_display(database.connect(str(server.data_dir / "vitalsigns.db")), ready)
    assert d["override"]["content"] == "Alert"
    run(server, now + 6 * 60)
    assert posts(clock, "notify/dismiss")


def test_screen_follows_power_schedules_and_the_manual_switch(server, clock, ready):
    server.post("/schedules", name="Mornings", on="06:00", off="09:00", days=[str(d) for d in range(7)])
    with server.db() as db:
        schedule = db.execute("SELECT id FROM power_schedules").fetchone()[0]
    server.post(f"/displays/{ready}/power", schedule_ids=[str(schedule)])
    noon = datetime.now().replace(hour=12, minute=0).timestamp()
    run(server, noon)
    assert posts(clock, "power")[-1]["body"] == {"power": False}
    server.post(f"/displays/{ready}/power/override", state="on")
    run(server, noon + 60)
    assert posts(clock, "power")[-1]["body"] == {"power": True}
    tomorrow_7 = datetime.fromtimestamp(noon + 19 * 3600).timestamp()      # 07:00 the next day: schedule on
    run(server, tomorrow_7)
    with server.db() as db:
        assert db.execute("SELECT power_override FROM displays WHERE id = ?", (ready,)).fetchone()[0] == ""


def test_a_clock_that_fails_mid_push_is_left_alone(server, clock, ready):
    a = notice(server, "First", "one")
    server.post(f"/displays/{ready}/assign", playlist_id=str(playlist(server, "Clock", (a, 10))))
    clock.down.add("192.168.4.150")
    run(server)
    assert device(server)["failed_at"]
    clock.down.clear()
    clock.calls.clear()
    run(server)
    assert clock.calls == []


def test_showing_names_the_item_on_the_matrix(server, clock, ready):
    a = notice(server, "Greeting", "hi")
    clock.replies[("GET", "stats")] = (200, {"app": f"vs{a}", "uptime": 100})
    db = database.connect(str(server.data_dir / "vitalsigns.db"))
    awtrix.read_stats(db, db.execute("SELECT * FROM awtrix_devices").fetchone())
    assert services.get_display(db, ready)["current"] == {"name": "Greeting"}


def test_test_panel_cannot_take_a_playlist_apps_name(server, clock, ready):
    r = server.client.post(f"/displays/{ready}/awtrix/test", json={"action": "app", "name": "vs12", "text": "x"})
    assert r.status_code == 400 and "belong to playlist items" in r.json["error"]


def test_old_test_app_state_is_read(server, clock, ready):
    with server.db() as db:
        db.execute("UPDATE awtrix_devices SET pushed = ?", (json.dumps({"vstest": "test"}),))
    assert server.client.post(f"/displays/{ready}/awtrix/clear").json["cleared"] == ["vstest"]


# --- glances ------------------------------------------------------------------------

NOW = datetime(2026, 12, 21, 13, 0).timestamp()


def test_icons_are_inline_jpegs():
    assert glances.icon("sun").startswith("/9j/")           # JPEG; the firmware ignores PNG and GIF
    assert glances.icon("bin", (40, 200, 90)) != glances.icon("bin")
    assert all(len(rows) == 8 and all(len(r) == 8 for r in rows) for rows in glances.ICONS.values())


def test_weather_glance():
    data = {"current": {"temperature": 13.6, "code": 61, "is_day": True},
            "daily": [{"code": 3, "min": 8.2, "max": 14.7, "rain": 40}]}
    first, second = glances.weather(data, {}, NOW)
    assert first["text"] == "14°" and first["icon"] == glances.icon("rain")
    assert second["text"] == "8/15° 40%" and second["color"] == glances.COLOURS["info"]
    assert glances.weather({}, {}, NOW) is None
    assert glances.weather_icon(0, False) == "moon" and glances.weather_icon(95) == "storm"


def test_bins_glance():
    data = {"days": [{"label": "Tomorrow", "days_away": 1, "soon": True, "bins": ["Green bin"]}]}
    (p,) = glances.bins(data, {}, NOW)
    assert p["text"] == "Tmrw" and p["color"] == glances.COLOURS["warn"]
    assert p["icon"] == glances.icon("bin", glances.BIN_COLOURS["green"])
    data["days"][0]["bins"] = ["Recycling", "Food"]
    assert glances.bins(data, {}, NOW)[0]["text"] == "Tmrw Recycling, Food"
    assert glances.bins({"days": []}, {}, NOW) is None


def test_countdown_glance():
    cfg = {"events": ["Past | 2026-01-01", "Holiday | 2027-01-02", "Party | 2026-12-21 18:30"]}
    assert glances.countdown(cfg and None, cfg, NOW)[0]["text"] == "Party 5h"
    assert glances.countdown(None, {"events": ["Holiday | 2027-01-02"]}, NOW)[0]["text"] == "Holiday 12d"
    assert glances.countdown(None, {"events": ["Old | 2020-01-01", "bad line"]}, NOW) is None


def test_notice_glance_respects_its_dates():
    cfg = {"heading": "Note", "text": ["Bins out", ""], "from": "", "until": ""}
    assert glances.notice(None, cfg, NOW)[0]["text"] == "Note · Bins out"
    assert glances.notice(None, {**cfg, "until": "2026-12-20"}, NOW) is None
    assert glances.notice(None, {**cfg, "from": "2026-12-22"}, NOW) is None


def test_board_glance():
    data = {"payload": {"title": "Agile", "value": "23.4p", "status": "warn", "items": [{"label": "Next", "value": "18p"}]}}
    pages = glances.board(data, {}, NOW)
    assert [p["text"] for p in pages] == ["Agile 23.4p", "Next 18p"]
    assert pages[0]["color"] == glances.COLOURS["warn"]
    assert glances.board({"payload": None}, {}, NOW) is None


def test_ha_sensors_glance_colours_by_the_tiles_limits():
    data = {"pages": [{"title": "Energy", "tiles": [
        {"kind": "number", "label": "Agile", "value": 31.27, "unit": "p", "warn": 20, "bad": 30, "decimals": 1},
        {"kind": "number", "label": "Battery", "value": 12, "unit": "%", "warn": 30, "bad": 15, "decimals": None},
        {"kind": "state", "label": "Door", "text": "Open", "on": True},
        {"kind": "missing", "label": "Gone", "text": "Unavailable"}]}]}
    pages = glances.ha_sensors(data, {}, NOW)
    assert [p["text"] for p in pages] == ["Agile 31.3p", "Battery 12%", "Door Open", "Gone Unavailable"]
    assert [p["color"] for p in pages] == [glances.COLOURS[c] for c in ("bad", "bad", "ok", "dim")]
    assert "icon" in pages[0] and "icon" not in pages[1]


# --- brightness ----------------------------------------------------------------------

def settings(server, did, **form):
    base = {"name": "desk", "host": "192.168.4.150"}
    return server.post(f"/displays/{did}/awtrix", **{**base, **form})


def mornings_only(server, did):
    server.post("/schedules", name="Mornings", on="06:00", off="09:00", days=[str(d) for d in range(7)])
    with server.db() as db:
        schedule = db.execute("SELECT id FROM power_schedules").fetchone()[0]
    server.post(f"/displays/{did}/power", schedule_ids=[str(schedule)])


def test_brightness_is_left_alone_until_chosen(server, clock, ready):
    run(server)
    assert posts(clock, "settings") == []


def test_a_set_level_or_automatic_is_sent_once(server, clock, ready):
    settings(server, ready, brightness_mode="fixed", brightness="40")
    now = time.time()
    run(server, now)
    run(server, now + 2)
    assert [c["body"] for c in posts(clock, "settings")] == [{"ABRI": False, "BRI": 102}]
    settings(server, ready, brightness_mode="auto", brightness="40")
    run(server, now + 4)
    assert posts(clock, "settings")[-1]["body"] == {"ABRI": True}


def test_night_dimming_keeps_the_matrix_on_outside_its_schedules(server, clock, ready):
    mornings_only(server, ready)
    settings(server, ready, brightness_mode="auto", night_mode="dim", night_brightness="4")
    noon = datetime.now().replace(hour=12, minute=0).timestamp()
    run(server, noon)
    assert posts(clock, "settings")[-1]["body"] == {"ABRI": False, "BRI": 10}
    assert posts(clock, "power")[-1]["body"] == {"power": True}
    d = services.get_display(database.connect(str(server.data_dir / "vitalsigns.db")), ready)
    assert d["screen_on"]
    run(server, datetime.now().replace(hour=7, minute=0).timestamp())         # back inside the schedule
    assert posts(clock, "settings")[-1]["body"] == {"ABRI": True}


def test_screen_off_still_turns_a_dimmed_clock_off(server, clock, ready):
    mornings_only(server, ready)
    settings(server, ready, brightness_mode="fixed", brightness="60", night_mode="dim", night_brightness="5")
    noon = datetime.now().replace(hour=12, minute=0).timestamp()
    run(server, noon)
    server.post(f"/displays/{ready}/power/override", state="off")
    run(server, noon + 60)
    assert posts(clock, "power")[-1]["body"] == {"power": False}


def test_night_dimming_needs_a_daytime_setting(server, clock, ready):
    page = settings(server, ready, brightness_mode="", night_mode="dim").get_data(as_text=True)
    assert "needs a daytime brightness" in page
    assert device(server)["night_mode"] == "off"
    page = settings(server, ready, brightness_mode="fixed", brightness="150").get_data(as_text=True)
    assert "between 1 and 100" in page


def test_brightness_settings_show_on_the_page(server, clock, ready):
    settings(server, ready, brightness_mode="fixed", brightness="35", night_mode="dim", night_brightness="3")
    page = server.client.get(f"/displays/{ready}").get_data(as_text=True)
    assert 'value="35"' in page and 'value="3"' in page and "Dim it and keep showing" in page


def test_an_older_clock_table_gets_the_brightness_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE awtrix_devices (agent_id INTEGER PRIMARY KEY, host TEXT NOT NULL UNIQUE,"
                 " pushed TEXT NOT NULL DEFAULT '{}')")
    conn.execute("INSERT INTO awtrix_devices (agent_id, host) VALUES (1, '1.2.3.4')")
    conn.commit()
    conn.close()
    conn = database.connect(str(path))
    conn.executescript(database.SCHEMA)
    database.migrate(conn)
    row = conn.execute("SELECT brightness_mode, brightness, night_mode, night_brightness FROM awtrix_devices").fetchone()
    assert tuple(row) == ("", 50, "off", 5)
