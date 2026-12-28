"""Notices and photos sent to a screen: what the screens load, the Send page, the control API, Home Assistant."""
import io
import json
import os
import time

import pytest
from PIL import Image

from server import awtrix, eink, ha_mqtt, messages, services
from server import db as database
from server.services import ServiceError
from tests.test_awtrix import FakeClock, add_clock, display_id


def jpeg(size=(400, 300)):
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, "JPEG")
    return out.getvalue()


def send(server, **form):
    if "photo" in form:
        form["photo"] = (io.BytesIO(form["photo"]), "IMG_1.jpg")
    return server.client.post("/send", data=form, content_type="multipart/form-data", follow_redirects=True)


def override(server, connector="HDMI-A-1"):
    return server.poll()["displays"][connector]["override"]


def open_db(server):
    return database.connect(str(server.data_dir / "vitalsigns.db"))


def sent(server):
    return sorted(p.name for p in (server.data_dir / "sent").glob("*"))


def age(server, seconds=600):
    for path in (server.data_dir / "sent").glob("*"):
        os.utime(path, (time.time() - seconds,) * 2)


# --- a notice ------------------------------------------------------------------------

def test_a_notice_shows_on_a_pi_as_a_local_page(server):
    server.poll()
    page = send(server, kind="notice", text="Tea <b>is</b> ready\nMind the cat", icon="bell", display="1", minutes="5").text
    assert "Showing on Left for 5 minutes." in page
    shown = override(server)
    assert shown["url"].startswith("/pages/on-screen/?m=") and shown["local"], "an ordinary local page to the agent"
    assert "zoom" not in shown and "message" not in shown
    r = server.client.get(shown["url"] + "&display=Left&width=1080&height=1920&orientation=portrait")
    assert "Tea &lt;b&gt;is&lt;/b&gt; ready" in r.text and "Mind the cat" in r.text and "icons.svg#bell" in r.text
    assert override(server, "HDMI-A-2") is None

    d = server.client.get("/api/v1/displays/1").json
    assert d["override"]["kind"] == "notice" and d["override"]["name"] == "Tea <b>is</b> ready"
    assert d["showing"] == "Tea <b>is</b> ready, 5 min left"


def test_the_page_goes_when_the_notice_does(server):
    server.poll()
    send(server, kind="notice", text="Tea", display="1")
    url = override(server)["url"]
    assert server.client.get(url).status_code == 200
    server.post("/displays/1/override/clear")
    assert server.client.get(url).status_code == 404
    assert server.client.get("/pages/on-screen/").status_code == 404
    assert server.client.get("/pages/on-screen/?m=%25").status_code == 404


def test_an_expired_notice_is_gone_before_anything_tidies_up(server):
    server.poll()
    send(server, kind="notice", text="Tea", display="1")
    url = override(server)["url"]
    with server.db() as db:
        db.execute("UPDATE overrides SET expires_at = ?", (time.time() - 1,))
    assert server.client.get(url).status_code == 404


@pytest.mark.parametrize("fields, problem", [
    ({}, "needs a title"), ({"title": "x" * 201}, "up to 200"), ({"title": "x", "text": "y" * 401}, "up to 400"),
    ({"title": "x", "icon": "dragon"}, "Unknown icon"), ({"title": "x", "image": "javascript:alert(1)"}, "image must be"),
    ({"title": ["x"]}, "title must be text")])
def test_a_notice_is_checked(fields, problem):
    with pytest.raises(ServiceError, match=problem):
        messages.notice(**fields)


def test_every_icon_has_a_picture_for_both_kinds_of_screen(server):
    from server import glances
    glyphs = server.client.get("/static/design/icons.svg").text
    for _, glyph, pixels in messages.ICONS.values():
        assert f'id="{glyph}"' in glyphs and pixels in glances.ICONS


def test_no_upload_can_take_the_pages_name(server):
    page = server.client.post("/local-pages/upload", data={"name": "On screen", "file": (io.BytesIO(b"x"), "a.html")},
                              content_type="multipart/form-data", follow_redirects=True).text
    assert "choose another name" in page


# --- a photo -------------------------------------------------------------------------

def test_a_photo_shows_and_is_deleted_afterwards(server):
    server.poll()
    page = send(server, kind="photo", photo=jpeg((4000, 3000)), display="all", minutes="15").text
    assert "Showing on Left, Right for 15 minutes." in page and "Photo" in page
    name, = sent(server)
    html = server.client.get(override(server)["url"]).text
    assert f'src="/pages/on-screen/{name}"' in html
    picture = server.client.get(f"/pages/on-screen/{name}")
    assert picture.status_code == 200 and max(Image.open(io.BytesIO(picture.data)).size) == 2560

    age(server)
    server.post("/displays/1/override/clear")
    assert sent(server) == [name], "the other screen still shows it"
    server.post("/displays/2/override/clear")
    assert sent(server) == []
    assert server.client.get(f"/pages/on-screen/{name}").status_code == 404


def test_a_photo_that_runs_out_is_deleted_at_the_next_poll(server):
    server.poll()
    send(server, kind="photo", photo=jpeg(), display="1")
    age(server)
    with server.db() as db:
        db.execute("UPDATE overrides SET expires_at = ?", (time.time() - 1,))
    server.poll()
    assert sent(server) == []


def test_a_photo_left_behind_is_deleted_when_the_server_starts(server, make_server):
    server.poll()
    (server.data_dir / "sent").mkdir(exist_ok=True)
    (server.data_dir / "sent" / "left-behind-token.jpg").write_bytes(b"x")
    age(server)
    make_server()
    assert sent(server) == []


def test_not_a_photo(server):
    server.poll()
    assert "is not a picture" in send(server, kind="photo", photo=b"nope", display="1").text
    assert "Choose a photo" in send(server, kind="photo", display="1").text
    assert override(server) is None and sent(server) == []


def test_sent_photos_stay_out_of_the_backups():
    from server import backup
    assert "sent" not in backup.DATA_FOLDERS


# --- the Send page -------------------------------------------------------------------

def test_a_page_from_content(server):
    server.poll()
    item = server.add_content("News")
    send(server, kind="content", content_id=str(item), display="1")
    assert override(server)["url"] == "https://news.example"
    assert "News, 15 min left" in server.client.get("/").text


def test_sending_from_displays_comes_back_there(server):
    server.poll()
    r = server.client.post("/send", data={"kind": "notice", "text": "Tea", "display": "1", "from": "displays"})
    assert r.headers["Location"] == "/"
    r = server.client.post("/send", data={"kind": "notice", "text": "Tea", "display": "1"})
    assert r.headers["Location"] == "/send"


def test_words_from_the_share_menu_are_a_notice_and_an_address_is_a_link(server):
    server.poll()
    page = server.client.get("/send?title=Shopping&text=Milk+and+eggs").text
    assert ">Shopping\nMilk and eggs</textarea>" in page and 'value="notice" class="sr-only" checked' in page
    page = server.client.get("/send?title=Recipe&text=Look+https%3A%2F%2Fexample.com%2Fr").text
    assert 'value="https://example.com/r"' in page and 'value="link" class="sr-only" checked' in page


def test_a_pixel_clock_gets_notices_but_not_photos_or_links(server, monkeypatch):
    monkeypatch.setattr(awtrix, "_http", FakeClock())
    server.poll()
    add_clock(server)
    clock = str(display_id(server))
    assert f'name="display" value="{clock}" class="sr-only" data-kind="awtrix"' in server.client.get("/send").text, "send.js reads it"
    assert "can&#39;t show a photo" in send(server, kind="photo", photo=jpeg(), display=clock).text
    assert "can&#39;t show a web page" in send(server, kind="link", url="https://a.example", display=clock).text
    page = send(server, kind="photo", photo=jpeg(), display="all").text
    assert "Showing on Left, Right for" in page, "All means all that can"
    send(server, kind="notice", text="Tea is ready\nKitchen", icon="leave", display=clock)
    db = open_db(server)
    want = awtrix.desired(db, int(clock), time.time(), str(server.data_dir), {})
    assert "Tea is ready" in json.dumps(want, ensure_ascii=False) and "Kitchen" in json.dumps(want, ensure_ascii=False)


# --- the other ways in ---------------------------------------------------------------

def test_the_control_api_takes_a_title_a_line_and_an_icon(server):
    server.poll()
    r = server.client.post("/api/v1/displays/pi:Left/override",
                           json={"title": "Leave in 10 minutes", "text": "Dentist", "icon": "leave", "minutes": 10})
    assert r.status_code == 200 and r.json["override"]["name"] == "Leave in 10 minutes"
    assert "Dentist" in server.client.get(override(server)["url"]).text
    r = server.client.post("/api/v1/displays/pi:Left/override",
                           json={"title": "Blue Monday", "text": "New Order", "image": "http://encore.example/art/1.jpg"})
    assert 'src="http://encore.example/art/1.jpg"' in server.client.get(override(server)["url"]).text
    r = server.client.post("/api/v1/displays/pi:Left/override", json={"title": "x", "icon": "dragon"})
    assert r.status_code == 400 and "Unknown icon" in r.json["error"]


def test_home_assistant_can_put_words_on_a_screen(server):
    server.poll()
    db = open_db(server)
    config = json.loads(ha_mqtt.build_messages(db, "homeassistant")["homeassistant/notify/vitalsigns_display_1_notice/config"])
    assert config["command_topic"] == "vitalsigns/display/1/set/notice"
    said = ha_mqtt.handle_command(db, config["command_topic"], "Washing is done\nHang it up")
    assert said and "Washing" not in said, "what was said stays out of the log"
    assert services.get_display(db, 1)["override"]["name"] == "Washing is done"
    assert ha_mqtt.handle_command(db, config["command_topic"], "x" * 900) is None


def test_an_eink_display_draws_words_flat_and_pictures_dithered():
    words = eink._url_item("/pages/on-screen/?m=1", 1, {"title": "Tea"})
    assert (words["name"], words["dither"]) == ("Tea", "none")
    assert eink._url_item("/pages/on-screen/?m=2", 1, {"photo": "a.jpg"})["dither"] == "dither"
    assert eink._url_item("https://a.example", 1)["name"] == "https://a.example"


# --- what needs a look ---------------------------------------------------------------

def test_displays_puts_problems_first(server):
    server.poll()
    page = server.client.get("/").text
    assert "All 2 are showing what they should." in page and "du-needs-danger" not in page
    server.poll(displays=[{"connector": "HDMI-A-1", "name": "Left"},
                          {"connector": "HDMI-A-2", "name": "Right", "errors": [{"name": "News", "error": "HTTP 500"}]}])
    page = server.client.get("/").text
    assert "1 of 2 is showing what they should." in page and "Right can&#39;t show News" in page
    assert page.index('data-display="2"') < page.index('data-display="1"')
    with server.db() as db:
        db.execute("UPDATE agents SET last_seen = last_seen - 3600")
    page = server.client.get("/").text
    assert "pi has gone quiet" in page and "Left, Right. Last heard" in page and "can&#39;t show" not in page


# --- the policy ----------------------------------------------------------------------

def test_admin_pages_have_the_policy_and_no_script_of_their_own(server):
    import re
    server.poll()
    policy = server.client.get("/").headers["Content-Security-Policy"]
    assert "script-src 'self'" in policy and "'unsafe-inline'" not in policy.split("script-src")[1].split(";")[0]
    item = server.add_content("News")
    server.post("/playlists", name="Main")
    allowed = set(re.findall(r"'(sha256-[^']+)'", policy))
    from base64 import b64encode
    from hashlib import sha256
    for path in ("/", "/displays/1", "/send", "/content", f"/content/{item}", "/content?add=split", "/content?module=ha-sensors",
                 "/playlists", "/playlists/1", "/schedules", "/albums", "/local-pages", "/settings", "/settings/devices", "/about"):
        page = server.client.get(path).text
        for script in re.findall(r"<script>(.*?)</script>", page, re.S):
            assert "sha256-" + b64encode(sha256(script.encode()).digest()).decode() in allowed, path
        for handler in re.findall(r'\son[a-z]+="([^"]*)"', page):
            assert "sha256-" + b64encode(sha256(handler.encode()).digest()).decode() in allowed, (path, handler)


def test_what_a_screen_shows_can_still_be_framed_and_run_its_scripts(server):
    server.poll()
    send(server, kind="notice", text="Tea", display="1")
    for path in ("/pages/clock/", override(server)["url"]):
        r = server.client.get(path)
        assert "script-src" not in r.headers.get("Content-Security-Policy", "") and "X-Frame-Options" not in r.headers, path
