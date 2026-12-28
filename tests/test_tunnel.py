"""The Cloudflare tunnel (https://vitalsigns.marctew.co.uk): only the signed-in admin web UI goes through it.

A request through the tunnel has CF-Connecting-IP or CF-Ray (cloudflared adds both). Every OPEN_PREFIXES path
(display pages, photos, the agent, data, module and e-ink APIs, /healthz) and the control API's token use answer
404 through it, signed in or not, token or not; on the LAN they behave exactly as before. Anything not on the
allow-list answers 404, so a new route is LAN only. With no password set, the tunnel and any public address get 403.
"""
import io

import pytest
from PIL import Image
from flask import redirect

from conftest import AGENT
from server import auth, du_auth
from test_admin_ui import pane, save_split
from test_device_api import HEADERS as EINK

PASSWORD = "correct horse"
LAN = "http://192.168.4.70:8080"
PUBLIC = "https://vitalsigns.marctew.co.uk"
TUNNEL = {"CF-Connecting-IP": "203.0.113.9", "CF-Ray": "8f00000000000000-LHR", "X-Forwarded-Proto": "https",
          "X-Forwarded-For": "203.0.113.9"}


@pytest.fixture(autouse=True)
def no_login_delay(monkeypatch):
    monkeypatch.setattr(auth.lockout, "delay", 0)


def _jpeg():
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "teal").save(out, "JPEG")
    return out.getvalue()


def open_requests(server):
    """One request for every OPEN_PREFIXES path, each made so it succeeds (or gets its own refusal) on the LAN
    with no session: (method, path, kwargs, the statuses the LAN may answer)."""
    c = server.client
    if auth._password_file(server.data_dir).is_file():
        c.post("/login", data={"password": PASSWORD})
    server.poll()
    a = server.add_content("A")
    save_split(server, "/content/split", "Wall", "2x4", [pane(a, 0, 0)])
    server.post("/playlists", name="Info")
    server.post(f"/playlists/{server.ids('playlists')['Info']}/items", content_id=str(a), duration="20")
    c.get("/content")
    server.post("/content/module/weather", name="Weather", opt_location="Towcester", opt_units="celsius",
                opt_wind="mph", opt_days="5")
    ids = server.ids()
    server.post("/albums", name="Holidays")
    c.post("/albums/Holidays/upload", data={"files": (io.BytesIO(_jpeg()), "beach.jpg")},
           content_type="multipart/form-data")
    photo = next((server.data_dir / "photos" / "Holidays").iterdir()).name
    key = c.get("/api/setup", headers=EINK).json["api_key"]
    device = {**EINK, "Access-Token": key}
    c.post("/logout")
    return [
        ("GET", "/static/vitalsigns.css", {}, {200}),
        ("GET", "/pages/clock/", {}, {200}),
        ("GET", f"/split/{ids['Wall']}/", {}, {200}),
        ("GET", f"/rotate/{ids['Info (rotating)']}/", {}, {200}),
        ("GET", f"/photos/Holidays/{photo}", {}, {200}),
        ("POST", "/api/agent/poll", {"headers": AGENT, "json": {"hostname": "pi", "displays": []}}, {200}),
        ("POST", "/api/agent/screenshot?hostname=pi&connector=HDMI-A-1",
         {"headers": {**AGENT, "Content-Type": "image/jpeg"}, "data": _jpeg()}, {200}),
        ("GET", "/api/data/nope", {}, {404}),        # no data sources set up: the route's own 404
        ("GET", f"/api/module/{ids['Weather']}/config", {}, {200}),
        ("GET", "/api/setup", {"headers": EINK}, {200}),
        ("GET", "/api/display", {"headers": device}, {200}),
        ("POST", "/api/log", {"headers": device, "json": {"logs": []}}, {204}),
        ("GET", "/api/eink/image/pending-1/nope.png", {"headers": device}, {404}),   # the route's own 404
        ("GET", "/healthz", {}, {200}),
        ("GET", "/manifest.webmanifest", {}, {301}),   # old address, to static/manifest.json
        ("GET", "/favicon.ico", {}, {301}),
        ("GET", "/login", {}, {200}),
    ]


# Of those, only these go through the tunnel: what the login page and the home screen icon need.
THROUGH_TUNNEL = ("/static/", "/login", "/manifest.webmanifest", "/favicon.ico")
ADMIN_PAGES = ("/", "/send", "/playlists", "/content", "/schedules", "/albums", "/local-pages", "/settings",
               "/about", "/displays/1")


class Visitor:
    """A browser out on the internet, through cloudflared."""

    def __init__(self, server):
        self.c = server.app.test_client()
        self.c.csrf = False

    def open(self, path, method="GET", **kw):
        headers = {**TUNNEL, **kw.pop("headers", {})}
        kw.setdefault("environ_base", {"REMOTE_ADDR": auth.DEFAULT_TUNNEL_PEER})   # cloudflared is the TCP peer
        return self.c.open(path, method=method, base_url=PUBLIC, headers=headers, **kw)

    def get(self, path, **kw):
        return self.open(path, **kw)

    def token(self):
        self.get("/login")
        with self.c.session_transaction(base_url=PUBLIC) as s:
            return s["csrf"]

    def post(self, path, data=None, **kw):
        data = {"csrf_token": self.token(), **(data or {})}
        return self.open(path, method="POST", data=data, **kw)

    def sign_in(self):
        r = self.post("/login", {"password": PASSWORD, "next": "/"})
        assert r.status_code == 302 and r.headers["Location"] == "/", r.text
        return self


@pytest.fixture
def site(server):
    reqs = open_requests(server)
    auth.set_password(server.data_dir, PASSWORD)
    server.reqs = reqs
    return server


def test_open_paths_work_on_the_lan_with_no_session(site):
    anon = site.app.test_client()
    for method, path, kw, lan_ok in site.reqs:
        r = anon.open(path, method=method, base_url=LAN, **kw)
        assert r.status_code in lan_ok, (method, path, r.status_code)
        assert r.status_code not in (302, 401, 403)


def test_every_open_path_but_the_login_page_404s_through_the_tunnel_signed_in_or_not(site):
    for visitor in (Visitor(site), Visitor(site).sign_in()):
        for method, path, kw, _ in site.reqs:
            r = visitor.open(path, method=method, **kw)
            if path.startswith(THROUGH_TUNNEL):
                assert r.status_code in (200, 301), (path, r.status_code)
            else:
                assert r.status_code == 404, (method, path, r.status_code)
                assert r.headers["Cache-Control"] == "no-store"


def test_cf_ray_alone_counts_as_the_tunnel(site):
    r = site.app.test_client().get("/pages/clock/", headers={"CF-Ray": "x"})
    assert r.status_code == 404


def test_a_fake_cf_connecting_ip_on_the_lan_still_counts_as_the_tunnel(site):
    """Faking the header only makes the app stricter: LAN-only paths 404 whatever the peer."""
    r = site.app.test_client().get("/pages/clock/", headers={"CF-Connecting-IP": "203.0.113.9"},
                                   environ_base={"REMOTE_ADDR": "192.168.4.20"})
    assert r.status_code == 404


def test_anything_from_cloudflared_counts_as_the_tunnel_even_without_its_headers(site):
    r = site.app.test_client().get("/pages/clock/", environ_base={"REMOTE_ADDR": auth.DEFAULT_TUNNEL_PEER})
    assert r.status_code == 404


def test_admin_pages_through_the_tunnel_need_a_session(site):
    v = Visitor(site)
    for path in ADMIN_PAGES:
        r = v.get(path)
        assert r.status_code == 302 and r.headers["Location"].startswith("/login"), path
    v.sign_in()
    for path in ADMIN_PAGES:
        assert v.get(path).status_code == 200, path
    photo = next((site.data_dir / "photos" / "Holidays").iterdir()).name
    page = v.get("/albums").text
    assert f'src="/albums/Holidays/photos/{photo}"' in page, "thumbnails come from the admin route"
    r = v.get(f"/albums/Holidays/photos/{photo}")
    assert r.status_code == 200 and r.headers["Cache-Control"].startswith("private")
    assert Visitor(site).get(f"/albums/Holidays/photos/{photo}").headers["Location"].startswith("/login")


def test_forms_through_the_tunnel_need_the_token(site):
    v = Visitor(site).sign_in()
    r = v.open("/playlists", method="POST", data={"name": "Nope"})
    assert r.status_code == 302 and "Nope" not in site.ids("playlists")
    v.post("/playlists", {"name": "Yes"})
    assert "Yes" in site.ids("playlists")


def test_the_login_page_static_and_icons_go_through_without_a_session(site):
    v = Visitor(site)
    for path in ("/login", "/static/vitalsigns.css", "/static/img/icon.svg", "/static/manifest.json",
                 "/static/favicon.ico"):
        assert v.get(path).status_code == 200, path
    for path in ("/static/icon.svg", "/manifest.webmanifest", "/favicon.ico"):     # old addresses
        assert v.get(path).status_code == 301, path


def test_healthz_404s_through_the_tunnel(site):
    assert Visitor(site).get("/healthz").status_code == 404
    assert site.app.test_client().get("/healthz").status_code == 200


def test_the_control_api_through_the_tunnel_is_only_the_pages_own_reads(make_server):
    server = make_server(control_token="ctl")
    auth.set_password(server.data_dir, PASSWORD)
    bearer = {"Authorization": "Bearer ctl"}
    assert server.client.get("/api/v1/displays", headers=bearer).status_code == 200, "LAN as before"
    v = Visitor(server)
    assert v.get("/api/v1/displays", headers=bearer).status_code == 404
    assert v.get("/api/v1/displays").status_code == 404
    v.sign_in()
    assert v.get("/api/v1/displays").status_code == 200, "displays.js on the dashboard"
    assert v.get("/api/v1/displays", headers=bearer).status_code == 404
    assert v.open("/api/v1/displays/1/identify", method="POST", headers={"X-CSRF-Token": v.token()}).status_code == 404


def test_a_new_route_is_lan_only_until_it_is_allowed(server):
    auth.set_password(server.data_dir, PASSWORD)
    server.app.add_url_rule("/new-thing", "new_thing", lambda: "hello")
    server.client.post("/login", data={"password": PASSWORD})
    assert server.client.get("/new-thing").status_code == 200
    assert Visitor(server).get("/new-thing").status_code == 404


def test_open_mode_refuses_the_tunnel_and_public_addresses(server):
    assert server.client.get("/").status_code == 200, "open on the LAN as before"
    for path in ("/", "/login", "/settings", "/healthz", "/pages/clock/"):
        assert Visitor(server).get(path).status_code == 403, path
    public = server.app.test_client()
    assert public.get("/", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403
    assert public.get("/", environ_base={"REMOTE_ADDR": "192.168.4.20"}).status_code == 200


def test_x_forwarded_for_is_ignored(server):
    """ProxyFix trusts only cloudflared's X-Forwarded-Proto and Host: remote_addr stays the real peer."""
    seen = {}

    @server.app.get("/whoami")
    def whoami():
        from flask import request
        seen.update(addr=request.remote_addr, scheme=request.scheme, host=request.host)
        return "ok"

    server.app.test_client().get("/whoami", base_url=LAN,
                                 headers={"X-Forwarded-For": "203.0.113.50", "X-Forwarded-Proto": "https",
                                          "X-Forwarded-Host": "vitalsigns.marctew.co.uk"},
                                 environ_base={"REMOTE_ADDR": "192.168.4.50"})   # not cloudflared: /whoami isn't on the allow-list
    assert seen == {"addr": "192.168.4.50", "scheme": "https", "host": "vitalsigns.marctew.co.uk"}


class StubPocketID:
    def __init__(self):
        self.redirect_uri = None

    def authorize_redirect(self, redirect_uri):
        self.redirect_uri = redirect_uri
        return redirect("https://auth.marctew.co.uk/authorize?state=s")


def test_the_pocket_id_callback_url_follows_the_address_used(site, monkeypatch):
    stub = StubPocketID()
    monkeypatch.setattr(du_auth._SSO, "client", lambda self: stub)
    for k, v in {"VITALSIGNS_OIDC_ISSUER": "https://auth.marctew.co.uk", "VITALSIGNS_OIDC_CLIENT_ID": "vitalsigns",
                 "VITALSIGNS_OIDC_CLIENT_SECRET": "secret",
                 "VITALSIGNS_OIDC_REDIRECTS": f"{PUBLIC}/auth/callback {LAN}/auth/callback"}.items():
        monkeypatch.setitem(site.app.config, k, v)
    # Through the tunnel: cloudflared talks plain http to 192.168.4.70:8080, with the public Host and https.
    c = site.app.test_client()
    c.csrf = False
    c.get("/login", base_url="http://vitalsigns.marctew.co.uk", headers=TUNNEL)
    with c.session_transaction(base_url="http://vitalsigns.marctew.co.uk") as s:
        token = s["csrf"]
    r = c.post("/auth/sso", data={"csrf_token": token}, base_url="http://vitalsigns.marctew.co.uk", headers=TUNNEL)
    assert r.status_code == 302 and stub.redirect_uri == f"{PUBLIC}/auth/callback"
    # The callback itself goes through the tunnel.
    assert c.get("/auth/callback?state=s", base_url="http://vitalsigns.marctew.co.uk",
                 headers=TUNNEL).status_code == 302
    # On the LAN.
    lan = site.app.test_client()
    lan.csrf = False
    lan.get("/login", base_url=LAN)
    with lan.session_transaction(base_url=LAN) as s:
        token = s["csrf"]
    lan.post("/auth/sso", data={"csrf_token": token}, base_url=LAN)
    assert stub.redirect_uri == f"{LAN}/auth/callback"


def _cookie(r):
    return next(v for k, v in r.headers.items() if k == "Set-Cookie" and v.startswith("session="))


def test_cookie_flags_lan_and_tunnel(site):
    lan = _cookie(site.app.test_client().get("/login", base_url=LAN))
    assert "HttpOnly" in lan and "SameSite=Lax" in lan and "Secure" not in lan
    tunnel = _cookie(Visitor(site).get("/login"))
    assert "HttpOnly" in tunnel and "SameSite=Lax" in tunnel and "Secure" in tunnel


def test_every_answer_has_a_cache_control(site):
    v = Visitor(site)
    assert v.get("/login").headers["Cache-Control"] == "no-store"
    assert v.get("/").headers["Cache-Control"] == "no-store"
    assert v.get("/static/vitalsigns.css").headers["Cache-Control"] == "no-cache"
    v.sign_in()
    assert v.get("/settings").headers["Cache-Control"] == "no-store"
    assert v.get("/api/v1/displays").headers["Cache-Control"] == "no-store"
    lan = site.app.test_client()
    photo = next((site.data_dir / "photos" / "Holidays").iterdir()).name
    assert lan.get(f"/photos/Holidays/{photo}").headers["Cache-Control"].startswith("private")


def test_local_pages_are_plain_names_through_the_tunnel(site):
    """/pages/ is LAN only, so the Local pages list doesn't link to it from outside (a link would 404)."""
    html = Visitor(site).sign_in().get("/local-pages").text
    assert 'href="/pages/' not in html
    assert '<span class="block du-row-title">clock</span>' in html
    assert "Open on the home network" in html


def test_local_pages_are_links_on_the_lan(site):
    lan = site.app.test_client()
    r = lan.post("/login", data={"password": PASSWORD, "next": "/"}, base_url=LAN)
    assert r.status_code == 302, r.text
    html = lan.get("/local-pages", base_url=LAN).text
    assert 'href="/pages/clock/"' in html
    assert "Open on the home network" not in html
