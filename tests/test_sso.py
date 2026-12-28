"""Sign in with Pocket ID (du_auth.py, APP-STANDARD 14): Vital Signs' side of it, a single-password app.

Pocket ID itself is a stub (design-uniformity's tools/check_du_auth.py tests du_auth against a fake provider).
These cover what the app adds: auth.json's generation and `sso_subs`, signing in as the one owner, Unlink, the
lockout, sign-out, open mode and the open paths, over the LAN address.
"""
import re

import pytest
from flask import redirect

from conftest import AGENT
from server import auth, du_auth

ISSUER = "https://auth.marctew.co.uk"
END = ISSUER + "/api/oidc/end-session"
LAN = "http://192.168.4.70:8080"
PUBLIC = "https://vitalsigns.marctew.co.uk"
SETTINGS = {"VITALSIGNS_OIDC_ISSUER": ISSUER, "VITALSIGNS_OIDC_CLIENT_ID": "vitalsigns",
            "VITALSIGNS_OIDC_CLIENT_SECRET": "secret",
            "VITALSIGNS_OIDC_REDIRECTS": f"{PUBLIC}/auth/callback {LAN}/auth/callback"}
PASSWORD = "correct horse"


class StubPocketID:
    """Stands in for Authlib's client: whoever 'signs in' at Pocket ID is self.sub."""

    def __init__(self):
        self.sub = None
        self.fail = None
        self.redirect_uri = None

    def authorize_redirect(self, redirect_uri):
        self.redirect_uri = redirect_uri
        return redirect(ISSUER + "/authorize?state=s")

    def authorize_access_token(self):
        if self.fail:
            raise self.fail
        return {"userinfo": {"sub": self.sub}}

    def load_server_metadata(self):
        return {"end_session_endpoint": END}


@pytest.fixture(autouse=True)
def no_login_delay(monkeypatch):
    monkeypatch.setattr(auth.lockout, "delay", 0)


@pytest.fixture
def pocket(server, monkeypatch):
    stub = StubPocketID()
    monkeypatch.setattr(du_auth._SSO, "client", lambda self: stub)
    for k, v in SETTINGS.items():
        monkeypatch.setitem(server.app.config, k, v)
    return stub


@pytest.fixture
def locked(server):
    auth.set_password(server.data_dir, PASSWORD)
    return server


class Browser:
    """A browser on the LAN address, sending the CSRF token the pages carry."""

    def __init__(self, server, base=LAN):
        self.c = server.app.test_client()
        self.c.csrf = False
        self.base = base

    def get(self, url, **kw):
        return self.c.get(url, base_url=self.base, **kw)

    def token(self):
        self.get("/login")
        with self.c.session_transaction(base_url=self.base) as s:
            return s.get("csrf", "")

    def post(self, url, data=None, csrf=True, **kw):
        data = dict(data or {})
        if csrf:
            data.setdefault("csrf_token", self.token())
        return self.c.post(url, data=data, base_url=self.base, **kw)

    def password(self, pw=PASSWORD, next_="/"):
        return self.post("/login", {"password": pw, "next": next_})

    def session(self):
        with self.c.session_transaction(base_url=self.base) as s:
            return dict(s)

    def signed_in(self):
        return self.get("/playlists").status_code == 200

    def sso(self, sub, pocket, mode="signin"):
        """Start at the login page's button (or Settings' Link), 'sign in' at Pocket ID, come back."""
        pocket.sub = sub
        r = self.post("/auth/sso" if mode == "signin" else "/auth/sso/link")
        assert r.status_code == 302 and r.headers["Location"].startswith(ISSUER), r.headers.get("Location")
        return self.get("/auth/callback?code=c&state=s")


def linked(server):
    return auth.read_auth(server.data_dir)["sso_subs"]


# ---- SSO off ------------------------------------------------------------------------------------

def test_sso_off_the_pages_are_as_before_and_auth_sso_refuses(locked):
    b = Browser(locked)
    page = b.get("/login").text
    assert "Pocket ID" not in page and 'class="btn btn-primary">Sign in' in page
    assert b.password().status_code == 302
    assert "Pocket ID" not in b.get("/settings").text
    r = b.post("/auth/sso")
    assert r.status_code == 302 and r.headers["Location"] == "/login"


# ---- SSO on -------------------------------------------------------------------------------------

def test_sso_on_the_button_shows_and_the_password_button_is_ghost(locked, pocket):
    page = Browser(locked).get("/login").text
    assert "Sign in with Pocket ID" in page
    assert 'class="btn btn-ghost">Sign in' in page
    assert page.index("Sign in with Pocket ID") < page.index('name="password"')


def test_link_sign_out_and_sign_in_with_pocket_id(locked, pocket):
    b = Browser(locked)
    b.password()
    assert 'Link Pocket ID' in b.get("/settings").text
    r = b.sso("sub-marc", pocket, mode="link")
    assert r.status_code == 302 and r.headers["Location"] == "/settings"
    assert linked(locked) == ["sub-marc"]
    assert "Linked to Pocket ID" in b.get("/settings").text
    old_csrf = b.session()["csrf"]

    b.post("/logout")
    assert not b.signed_in()
    r = b.sso("sub-marc", pocket)
    assert r.status_code == 302 and r.headers["Location"] == "/"
    s = b.session()
    assert s["admin"] is True and s["gen"] == auth.read_auth(locked.data_dir)["gen"] and s["csrf"]
    assert s["csrf"] != old_csrf, "a fresh session after sign out"
    assert b.signed_in()


def test_linking_twice_and_several_subjects(locked, pocket):
    b = Browser(locked)
    b.password()
    b.sso("sub-marc", pocket, mode="link")
    b.sso("sub-marc", pocket, mode="link")
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-sarah")
        auth.link(auth.OWNER, "sub-sarah")
    assert linked(locked) == ["sub-marc", "sub-sarah"]


def test_an_unlinked_sub_gets_no_session(locked, pocket):
    b = Browser(locked)
    r = b.sso("stranger", pocket)
    assert r.headers["Location"] == "/login"
    assert "isn&#39;t linked to anyone in Vital Signs" in b.get("/login").text
    assert not b.signed_in()


@pytest.mark.parametrize("answer", ["cancel", "error"])
def test_a_refused_answer_signs_no_one_in_and_never_counts_for_the_lockout(locked, pocket, answer):
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    b = Browser(locked)
    b.password("wrong")
    before = dict(auth.lockout._failed)
    pocket.sub = "sub-marc"
    b.post("/auth/sso")
    if answer == "cancel":
        r = b.get("/auth/callback?error=access_denied&state=s")
    else:
        pocket.fail = ValueError("bad signature")
        r = b.get("/auth/callback?code=c&state=s")
    assert r.headers["Location"] == "/login"
    assert not b.signed_in()
    assert auth.lockout._failed == before


def test_unlink_stops_that_sub_signing_in(locked, pocket):
    b = Browser(locked)
    b.password()
    b.sso("sub-marc", pocket, mode="link")
    page = b.get("/settings").text
    assert 'action="/settings/sso/unlink"' in page and "data-confirm" in page
    assert b.post("/settings/sso/unlink").headers["Location"] == "/settings#sso"
    assert linked(locked) == []
    b.post("/logout")
    assert b.sso("sub-marc", pocket).headers["Location"] == "/login"
    assert not b.signed_in()


def test_unlink_needs_a_session_and_the_token(locked, pocket):
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    anon = Browser(locked)
    assert anon.post("/settings/sso/unlink").headers["Location"].startswith("/login")
    b = Browser(locked)
    b.password()
    b.post("/settings/sso/unlink", csrf=False)
    assert linked(locked) == ["sub-marc"]


def test_a_password_change_signs_out_a_pocket_id_session(locked, pocket):
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    b = Browser(locked)
    b.sso("sub-marc", pocket)
    assert b.signed_in()
    auth.set_password(locked.data_dir, "a new password")
    assert not b.signed_in()
    assert linked(locked) == ["sub-marc"], "a password change keeps the links"


def test_set_password_signs_every_session_out(locked):
    a, b = Browser(locked), Browser(locked)
    a.password()
    b.password()
    assert a.signed_in() and b.signed_in()
    auth.set_password(locked.data_dir, PASSWORD)
    assert not a.signed_in() and not b.signed_in()
    a.password()
    assert a.signed_in()


def test_clear_password_forgets_the_links_and_bumps_the_generation(locked):
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    gen = auth.read_auth(locked.data_dir)["gen"]
    auth.clear_password(locked.data_dir)
    assert auth.read_auth(locked.data_dir) == {"gen": gen + 1, "sso_subs": []}


def test_an_old_session_without_a_generation_is_signed_out(locked):
    """Sessions from before this change carry only admin=True: everyone signs in once more after the deploy."""
    b = Browser(locked)
    b.token()
    with b.c.session_transaction(base_url=LAN) as s:
        s["admin"] = True
    assert not b.signed_in()


def test_sign_out_goes_through_pocket_id_after_a_pocket_id_sign_in(locked, pocket):
    with locked.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    b = Browser(locked)
    b.sso("sub-marc", pocket)
    r = b.post("/logout")
    assert r.headers["Location"].startswith(END + "?client_id=vitalsigns&post_logout_redirect_uri=")
    assert "192.168.4.70%3A8080%2Flogin" in r.headers["Location"]
    assert not b.signed_in()


def test_sign_out_with_sso_off_goes_to_the_login_page(locked):
    b = Browser(locked)
    b.password()
    assert b.post("/logout").headers["Location"] == "/login"
    assert not b.signed_in()


# ---- the spec's own cases -----------------------------------------------------------------------

def test_open_mode_stays_open_on_the_lan_with_no_button(server, pocket):
    b = Browser(server)
    assert b.get("/").status_code == 200
    assert b.get("/login").status_code == 302
    assert "Pocket ID" not in b.get("/settings").text
    with server.app.test_request_context():
        auth.link(auth.OWNER, "sub-marc")
    r = b.sso("sub-marc", pocket)
    assert r.headers["Location"] == "/login", "Pocket ID never signs anyone in while no password is set"
    assert "admin" not in b.session()


def test_auth_sso_link_is_not_open(locked, pocket):
    b = Browser(locked)
    r = b.post("/auth/sso/link")
    assert r.status_code == 302 and r.headers["Location"].startswith("/login")
    assert pocket.redirect_uri is None


def test_auth_sso_checks_its_own_token(locked, pocket):
    b = Browser(locked)
    r = b.post("/auth/sso", csrf=False)
    assert r.headers["Location"] == "/login" and pocket.redirect_uri is None
    r = b.post("/auth/sso", {"csrf_token": "été"})
    assert r.status_code == 302 and pocket.redirect_uri is None


def test_every_open_path_works_on_the_lan_with_no_session_and_sso_on(locked, pocket):
    from test_tunnel import open_requests
    anon = Browser(locked)
    for method, path, kw, lan_ok in open_requests(locked):
        r = anon.c.open(path, method=method, base_url=LAN, **kw)
        assert r.status_code in lan_ok, (method, path, r.status_code)


def test_the_callback_url_is_the_lan_one_on_the_lan(locked, pocket):
    Browser(locked).post("/auth/sso")
    assert pocket.redirect_uri == f"{LAN}/auth/callback"


def test_the_settings_card_sits_under_the_settings_and_has_no_password_switch(locked, pocket):
    b = Browser(locked)
    b.password()
    page = b.get("/settings").text
    assert re.search(r'<section id="sso"', page)
    assert "Only sign in with Pocket ID" not in page


def test_the_agent_keeps_polling_with_sso_on(locked, pocket):
    r = Browser(locked).c.post("/api/agent/poll", headers=AGENT, json={"hostname": "pi", "displays": []},
                               base_url=LAN)
    assert r.status_code == 200
