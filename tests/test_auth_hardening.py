"""CSRF on every state-changing request from a browser session, the login lockout and safe_next (APP-STANDARD 4,
9 and 14). Machines that authenticate their own way (agents, e-ink devices, the control token) send no token."""
import pytest

from conftest import AGENT
from server import auth

PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def no_login_delay(monkeypatch):
    monkeypatch.setattr(auth.lockout, "delay", 0)


def plain(server):
    """A client that sends no CSRF token unless told to."""
    c = server.app.test_client()
    c.csrf = False
    return c


def token(c):
    c.get("/login")
    with c.session_transaction() as s:
        return s.setdefault("csrf", "made-for-the-test")


def signed_in_client(server):
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    assert c.post("/login", data={"password": PASSWORD}).status_code == 302
    return c


# ---- CSRF ---------------------------------------------------------------------------------------

def test_a_form_without_the_token_changes_nothing(server):
    c = signed_in_client(server)
    r = c.post("/playlists", data={"name": "Sneaky"}, headers={"Referer": "http://localhost/playlists"})
    assert r.status_code == 302 and r.headers["Location"] == "/playlists"
    assert "Sneaky" not in server.ids("playlists")
    assert "That form had expired" in c.get("/playlists").text


def test_a_form_with_the_token_works_as_a_field_or_a_header(server):
    c = signed_in_client(server)
    c.post("/playlists", data={"name": "Field", "csrf_token": token(c)})
    c.post("/playlists", data={"name": "Header"}, headers={"X-CSRF-Token": token(c)})
    assert {"Field", "Header"} <= set(server.ids("playlists"))


def test_a_wrong_or_non_ascii_token_is_refused_not_a_500(server):
    c = signed_in_client(server)
    token(c)
    for bad in ("wrong", "été", "☃" * 30):
        r = c.post("/playlists", data={"name": "Bad", "csrf_token": bad})
        assert r.status_code == 302, bad
        r = c.post("/api/design/check", json={}, headers={"X-CSRF-Token": bad.encode().decode("latin-1")})
        assert r.status_code == 403 and r.json["error"].startswith("This page had expired"), bad
    assert "Bad" not in server.ids("playlists")


def test_json_calls_need_the_header(server):
    c = signed_in_client(server)
    assert c.post("/api/design/auto", json={"on": False}).status_code == 403
    assert c.post("/api/design/auto", json={"on": False}, headers={"X-CSRF-Token": token(c)}).status_code != 403


def test_the_control_api_with_a_session_needs_the_token_but_not_with_the_control_token(make_server):
    server = make_server(control_token="ctl")
    server.poll()
    c = signed_in_client(server)
    assert c.post("/api/v1/displays/1/identify").status_code == 403
    assert c.post("/api/v1/displays/1/identify", headers={"X-CSRF-Token": token(c)}).status_code == 200
    machine = plain(server)
    assert machine.post("/api/v1/displays/1/identify", headers={"Authorization": "Bearer ctl"}).status_code == 200


def test_logout_needs_the_token(server):
    c = signed_in_client(server)
    c.post("/logout")
    assert c.get("/playlists").status_code == 200, "still signed in"
    c.post("/logout", data={"csrf_token": token(c)})
    assert c.get("/playlists").status_code == 302


def test_open_mode_still_checks_the_token(server):
    c = plain(server)
    c.post("/playlists", data={"name": "Sneaky"})
    assert "Sneaky" not in server.ids("playlists")
    c.post("/playlists", data={"name": "Fine", "csrf_token": token(c)})
    assert "Fine" in server.ids("playlists")


def test_machine_routes_need_no_token(server):
    server.poll()
    auth.set_password(server.data_dir, PASSWORD)
    m = plain(server)
    assert m.post("/api/agent/poll", headers=AGENT, json={"hostname": "pi", "displays": []}).status_code == 200
    assert m.post("/api/agent/screenshot?hostname=pi&connector=HDMI-A-1", data=b"\xff\xd8x",
                  headers={**AGENT, "Content-Type": "image/jpeg"}).status_code == 200
    assert m.post("/api/log", json={}).status_code == 401, "the device's own key, not a CSRF refusal"


def test_every_page_carries_the_token(server):
    c = signed_in_client(server)
    page = c.get("/").text
    want = token(c)
    assert f'<meta name="csrf-token" content="{want}">' in page
    head = page.split("</head>")[0]
    assert '<script src="/static/csrf.js' in head, "in place before any page script runs"
    assert 'headers.set("X-CSRF-Token", token)' in c.get("/static/csrf.js").text
    for path in ("/", "/playlists", "/content", "/schedules", "/albums", "/local-pages", "/settings", "/settings/devices", "/send",
                 "/content?add=page"):
        html = c.get(path).text
        assert html.count("<form") == html.count(f'name="csrf_token" value="{want}"'), path


# ---- the lockout --------------------------------------------------------------------------------

def _wrong(c, n, **kw):
    for _ in range(n):
        r = c.post("/login", data={"password": "nope"}, **kw)
    return r


def test_five_wrong_passwords_lock_an_address(server):
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    assert "Wrong password" in _wrong(c, 4).text
    r = _wrong(c, 1)
    assert r.status_code == 429 and "Try again in 15 minutes." in r.text
    r = c.post("/login", data={"password": PASSWORD})
    assert r.status_code == 429 and "Too many wrong passwords. Try again in 15 minutes." in r.text, "even the right one"
    other = plain(server)
    assert other.post("/login", data={"password": PASSWORD}, environ_base={"REMOTE_ADDR": "192.168.4.20"}).status_code == 302


def test_the_lock_ends_after_15_minutes(server, monkeypatch):
    auth.set_password(server.data_dir, PASSWORD)
    now = [1000.0]
    monkeypatch.setattr(auth.du_web.time, "monotonic", lambda: now[0])
    c = plain(server)
    _wrong(c, 5)
    now[0] += 15 * 60 - 1
    assert c.post("/login", data={"password": PASSWORD}).status_code == 429
    now[0] += 2
    assert c.post("/login", data={"password": PASSWORD}).status_code == 302


def test_success_resets_the_count(server):
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    _wrong(c, 4)
    assert c.post("/login", data={"password": PASSWORD}).status_code == 302
    assert "127.0.0.1" not in auth.lockout._failed
    assert "Too many" not in _wrong(c, 4).text


CLOUDFLARED = {"REMOTE_ADDR": auth.DEFAULT_TUNNEL_PEER}


def test_through_the_tunnel_the_lockout_is_per_visitor(server):
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    tunnel = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-Proto": "https"}
    base = "https://vitalsigns.marctew.co.uk"
    assert "Too many" in _wrong(c, 5, headers=tunnel, base_url=base, environ_base=CLOUDFLARED).text
    assert auth.lockout.wait("203.0.113.9") and not auth.lockout.wait(auth.DEFAULT_TUNNEL_PEER)
    other = plain(server)
    r = other.post("/login", data={"password": PASSWORD}, base_url=base, environ_base=CLOUDFLARED,
                   headers={**tunnel, "CF-Connecting-IP": "198.51.100.7"})
    assert r.status_code == 302, "another visitor through the same cloudflared isn't locked out"


def test_a_fake_cf_connecting_ip_on_the_lan_doesnt_dodge_the_lockout(server):
    """Only cloudflared's CF-Connecting-IP is believed: a LAN client rotating its own is counted by its address."""
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    lan = {"REMOTE_ADDR": "192.168.4.20"}
    for n in range(5):
        c.post("/login", data={"password": "nope"}, environ_base=lan, headers={"CF-Connecting-IP": f"203.0.113.{n}"})
    assert auth.lockout.wait("192.168.4.20") > 0
    assert not any(addr.startswith("203.0.113.") for addr in auth.lockout._failed)
    r = c.post("/login", data={"password": PASSWORD}, environ_base=lan, headers={"CF-Connecting-IP": "203.0.113.99"})
    assert r.status_code == 429 and "Too many wrong passwords" in r.text


def test_the_tunnel_peer_comes_from_the_environment(server, monkeypatch):
    monkeypatch.setenv("VITALSIGNS_TUNNEL_PEER", "192.168.4.200")
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    tunnel = {"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-Proto": "https"}
    base = "https://vitalsigns.marctew.co.uk"
    _wrong(c, 1, headers=tunnel, base_url=base, environ_base={"REMOTE_ADDR": "192.168.4.200"})
    assert "203.0.113.9" in auth.lockout._failed
    auth.lockout.clear()
    _wrong(c, 1, headers=tunnel, base_url=base, environ_base=CLOUDFLARED)   # the default is no longer trusted
    assert list(auth.lockout._failed) == [auth.DEFAULT_TUNNEL_PEER]


def test_x_forwarded_for_doesnt_dodge_the_lockout_on_the_lan(server):
    auth.set_password(server.data_dir, PASSWORD)
    c = plain(server)
    for n in range(5):
        c.post("/login", data={"password": "nope"}, headers={"X-Forwarded-For": f"10.0.0.{n}"})
    assert auth.lockout.wait("127.0.0.1") > 0


# ---- safe_next ----------------------------------------------------------------------------------

@pytest.mark.parametrize("target", ["/\t/evil.example", "/\n/x", "//evil", "https://evil", "/\\evil", "\\\\evil",
                                    "/\x7f/x", "http:/x", "", None, "evil"])
def test_safe_next_refuses_anything_but_a_path_here(server, target):
    with server.app.test_request_context():
        assert auth.safe_next(target) == "/"


@pytest.mark.parametrize("target", ["/playlists", "/content?x=1", "/displays/3"])
def test_safe_next_keeps_a_path_here(server, target):
    with server.app.test_request_context():
        assert auth.safe_next(target) == target


def test_a_login_with_a_tab_in_next_lands_home(server):
    auth.set_password(server.data_dir, PASSWORD)
    r = plain(server).post("/login", data={"password": PASSWORD, "next": "/\t/evil.example"})
    assert r.status_code == 302 and r.headers["Location"] == "/"
