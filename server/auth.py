"""Optional login for the admin UI, CSRF, the lockout, the Cloudflare tunnel rules and Pocket ID.

Auth is off until a password is set with `python -m server set-password`, which stores a hash in the data folder.
Pages shown on the displays (/pages/, /api/data/), the agent API and the e-ink device API stay reachable
without a login on the LAN: the kiosk browsers, agents and devices have no session.

A small auth.json beside the hash holds the session generation and the linked Pocket ID subjects
({"gen": n, "sso_subs": [...]}). A session is signed in only while its generation is the current one, so
set_password and clear_password sign every session out. Deleting auth.json with the hash (clear-password)
forgets the links too.

CSRF (APP-STANDARD 4): every POST, PUT, PATCH and DELETE from a browser session needs the session's token, as
the csrf_token form field or the X-CSRF-Token header (base.html adds it to the pages' fetch() calls). Left out:
what machines call with their own credentials (everything under OPEN_PREFIXES: the agents, e-ink devices and
display pages) and the control API with a Bearer token. The login form itself is pre-session.

The Cloudflare tunnel (https://vitalsigns.marctew.co.uk; a request through it comes from cloudflared, whose address
is VITALSIGNS_TUNNEL_PEER (default 192.168.4.122, LXC 702), or has CF-Connecting-IP or CF-Ray):
only the admin web UI goes through it, by an allow-list (tunnel_allowed()). Anything not on it answers 404,
so a new route is LAN only until it's added. Every OPEN_PREFIXES path (display pages, photos, the agent, data,
module and e-ink APIs, /healthz) and the control API's token use answer 404 through it, signed in or not. With
no password set, every request through the tunnel, or from any address that isn't private, gets 403.

Sign in with Pocket ID (design-uniformity APP-STANDARD 14, du_auth.py), when VITALSIGNS_OIDC_* are in
/etc/vitalsigns.env. A single-password app: there are no users, anyone whose Pocket ID subject is linked signs
in as the one owner, the password always stays, and Pocket ID never signs anyone in while no password is set.
"""
import hmac
import ipaddress
import json
import logging
import os
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from . import du_auth                     # copied in by the design updater; needs authlib and requests
except ImportError as e:                      # without them the app still works, with no Pocket ID
    logging.getLogger(__name__).warning("Pocket ID sign-in is off: %s", e)
    du_auth = None

bp = Blueprint("auth", __name__)

OPEN_PREFIXES = ("/static/", "/pages/", "/split/", "/rotate/", "/photos/", "/api/agent/", "/api/data/", "/api/module/", "/login",
                 "/api/setup", "/api/display", "/api/log", "/api/eink/",      # e-ink devices: their own key (device_api.py)
                 "/healthz", "/manifest.webmanifest", "/favicon.ico")
SSO_OPEN = frozenset(du_auth.OPEN_ENDPOINTS) if du_auth else frozenset()   # /auth/sso and /auth/callback only
CHANGES = ("POST", "PUT", "PATCH", "DELETE")
OWNER = {"id": "owner", "name": "Vital Signs"}   # the one person a single-password app has (APP-STANDARD 14)

# Through the tunnel: the admin UI's own blueprints (all behind the login), a few app-level admin routes, and of
# OPEN_PREFIXES only what the login page and the home screen icon need. Everything else answers 404.
TUNNEL_BLUEPRINTS = frozenset({"ui", "photos", "auth", "du_auth", "design_uniformity"})
TUNNEL_ENDPOINTS = frozenset({"static", "screenshot", "preview"})
TUNNEL_OPEN = ("/static/", "/login", "/manifest.webmanifest", "/favicon.ico")

LOCK_STEPS = (60, 300, 900)       # seconds, after 5, 10 and 15 wrong passwords (as Docket)
FAILS_PER_STEP = 5
_fails = {}                       # address -> (wrong passwords, locked until)
_fails_lock = threading.Lock()


# ---- password and auth.json ---------------------------------------------------------------------

def _data_dir(data_dir=None):
    return data_dir or current_app.config["VS"]["data_dir"]


def _password_file(data_dir=None):
    return _data_dir(data_dir) / "admin-password.hash"


def _auth_file(data_dir=None):
    return _data_dir(data_dir) / "auth.json"


def enabled():
    return _password_file().is_file()


def _own(path, data_dir):
    if os.name == "posix":
        os.chmod(path, 0o600)
        owner = data_dir.stat()
        os.chown(path, owner.st_uid, owner.st_gid)     # the service may run as another user


def read_auth(data_dir=None):
    """auth.json as {"gen": int, "sso_subs": [str]}; missing or unreadable is generation 0 with no links."""
    try:
        data = json.loads(_auth_file(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    gen, subs = data.get("gen"), data.get("sso_subs")
    return {"gen": gen if isinstance(gen, int) else 0,
            "sso_subs": [s for s in subs if isinstance(s, str)] if isinstance(subs, list) else []}


def _write_auth(data_dir, data):
    path = _auth_file(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    _own(tmp, data_dir)
    os.replace(tmp, path)


def _bump(data_dir, forget_links=False):
    data = read_auth(data_dir)
    data["gen"] += 1
    if forget_links:
        data["sso_subs"] = []
    _write_auth(data_dir, data)


def set_password(data_dir, password):
    """Set the password and sign every session out (the Pocket ID links stay)."""
    path = _password_file(data_dir)
    path.write_text(generate_password_hash(password), encoding="utf-8")
    _own(path, data_dir)
    _bump(data_dir)


def clear_password(data_dir):
    """Remove the password (the admin UI opens again), forget the Pocket ID links and sign everyone out."""
    _password_file(data_dir).unlink(missing_ok=True)
    _bump(data_dir, forget_links=True)


def secret_key(data_dir):
    """Session signing key, kept across restarts so logins survive them."""
    path = data_dir / "secret-key"
    if not path.is_file():
        path.write_bytes(os.urandom(32))
        if os.name == "posix":
            os.chmod(path, 0o600)
    return path.read_bytes()


def has_valid_token():
    token = current_app.config["VS"]["control_token"]
    sent = request.headers.get("Authorization", "")
    return bool(token) and hmac.compare_digest(sent.encode(), f"Bearer {token}".encode())


def signed_in():
    """A password is set and this session signed in at the current generation."""
    return bool(session.get("admin")) and session.get("gen") == read_auth()["gen"] and enabled()


def sign_in(person=OWNER):
    """What a right password does, and a linked Pocket ID account: a new session at the current generation.
    The CSRF token the sign-in form carried stays, so other open tabs keep working."""
    csrf = session.get("csrf")
    session.clear()
    session.permanent = True
    session.update(admin=True, gen=read_auth()["gen"], csrf=csrf or secrets.token_urlsafe(24))


# ---- CSRF ---------------------------------------------------------------------------------------

@bp.app_template_global()
def csrf_token():
    """The session's CSRF token, made on first use: in base.html's <meta> and every form's hidden field."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def csrf_ok():
    """The X-CSRF-Token header or csrf_token field matches the session's. Compared as bytes, so a non-ASCII
    token is refused rather than raising."""
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    want = session.get("csrf")
    return bool(sent) and bool(want) and hmac.compare_digest(str(sent).encode(), str(want).encode())


def _back():
    """Where a refused form goes back to: the page it came from if it's this app's, else Settings for the
    Pocket ID forms and the dashboard for the rest."""
    ref = urlsplit(request.referrer or "")
    if ref.netloc == request.host and ref.path:
        return safe_next(ref.path + (f"?{ref.query}" if ref.query else ""))
    return url_for("ui.settings") if request.path.startswith(("/auth/sso", "/settings/sso")) else url_for("ui.dashboard")


def _refuse_csrf():
    if request.path.startswith("/api/") or request.is_json:
        return jsonify(error="This page had expired. Reload it and try again."), 403
    flash("That form had expired, so nothing was changed. Try again.", "error")
    return redirect(_back())


# ---- the tunnel ---------------------------------------------------------------------------------

DEFAULT_TUNNEL_PEER = "192.168.4.122"     # cloudflared on LXC 702


def tunnel_peer():
    """The address cloudflared connects from: VITALSIGNS_TUNNEL_PEER in /etc/vitalsigns.env, or LXC 702's."""
    return (os.environ.get("VITALSIGNS_TUNNEL_PEER") or DEFAULT_TUNNEL_PEER).strip()


def from_tunnel_peer():
    """The TCP peer is cloudflared itself (ProxyFix trusts no X-Forwarded-For, so remote_addr is the real peer).
    Only then are cloudflared's headers about the visitor believed."""
    return (request.remote_addr or "") == tunnel_peer()


def from_tunnel():
    """The request came through the Cloudflare tunnel: it's from cloudflared, or it carries the headers cloudflared
    adds. Anyone on the LAN could add the headers too, which only makes the app refuse them more, never less;
    nothing that loosens a rule (client_addr()) believes the headers unless the peer is cloudflared."""
    return (from_tunnel_peer() or bool(request.headers.get("CF-Connecting-IP") or request.headers.get("CF-Ray")))


def from_home_network():
    """A direct request from a private address, never one that came through the tunnel (APP-STANDARD 9)."""
    if from_tunnel():
        return False
    try:
        return ipaddress.ip_address(request.remote_addr or "").is_private
    except ValueError:
        return False


def tunnel_allowed():
    """The allow-list for requests through the tunnel: the signed-in admin web UI and what it needs."""
    path, endpoint = request.path, request.endpoint or ""
    if path.startswith(OPEN_PREFIXES) and not path.startswith(TUNNEL_OPEN):
        return False
    blueprint = endpoint.rpartition(".")[0]
    if blueprint == "control_api":
        # The admin pages' own JSON calls (displays.js reads), from a signed-in session; never a token.
        return request.method in ("GET", "HEAD") and "Authorization" not in request.headers and signed_in()
    return endpoint in TUNNEL_ENDPOINTS or blueprint in TUNNEL_BLUEPRINTS


# ---- the check on every request -----------------------------------------------------------------

@bp.before_app_request
def require_login():
    if not enabled() and not from_home_network():
        return "Vital Signs has no password yet, so it only opens on the home network.", 403
    if from_tunnel() and not tunnel_allowed():
        abort(404)
    if request.path.startswith(OPEN_PREFIXES) or request.endpoint in SSO_OPEN:
        return None     # machines with their own keys, display pages; /auth/sso checks its own CSRF token
    if request.path.startswith("/api/v1/"):
        # The control API takes a signed-in session (with the CSRF token for changes) or the control token.
        # It is only open when neither a password nor a token has been configured.
        if has_valid_token():
            return None
        if signed_in():
            return _refuse_csrf() if request.method in CHANGES and not csrf_ok() else None
        if not enabled() and not current_app.config["VS"]["control_token"]:
            return None
        return jsonify(error="unauthorized"), 401
    if enabled() and not signed_in():
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?") if request.method == "GET" else None))
    if request.method in CHANGES and not csrf_ok():
        return _refuse_csrf()
    return None


def safe_next(target):
    """Only a path in this app. Browsers drop tabs and newlines, so "/<tab>/evil" would become "//evil": any
    control character or backslash is refused outright (APP-STANDARD 14, design v1.31)."""
    home = url_for("ui.dashboard")
    if not target or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in target):
        return home
    try:
        parts = urlsplit(target)
    except ValueError:
        return home
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//"):
        return home
    return target


# ---- the lockout (APP-STANDARD 4 and 9): per address, the visitor's own through the tunnel ----------

def client_addr():
    """Whom to count wrong passwords against: the visitor's own address (CF-Connecting-IP) when the request came
    from cloudflared, otherwise the TCP peer. A LAN client sending its own CF-Connecting-IP is still counted by its
    real address, so changing the header doesn't reset the count."""
    if from_tunnel_peer():
        return request.headers.get("CF-Connecting-IP") or request.remote_addr or "?"
    return request.remote_addr or "?"


def locked_for(addr):
    with _fails_lock:
        _, until = _fails.get(addr, (0, 0))
    return max(0, int(until - time.time()))


def _record_failure(addr):
    with _fails_lock:
        n, until = _fails.get(addr, (0, 0))
        n += 1
        if n % FAILS_PER_STEP == 0:
            step = min(n // FAILS_PER_STEP, len(LOCK_STEPS)) - 1
            until = time.time() + LOCK_STEPS[step]
            current_app.logger.warning("login: %s locked out for %ss after %s wrong passwords", addr, LOCK_STEPS[step], n)
        _fails[addr] = (n, until)


def _clear_failures(addr):
    with _fails_lock:
        _fails.pop(addr, None)


def _minutes(seconds):
    return f"{max(1, -(-seconds // 60))} min"


@bp.route("/login", methods=["GET", "POST"])
def login():
    target = safe_next(request.values.get("next"))
    if not enabled():
        return redirect(target)
    error = None
    if request.method == "POST":
        addr = client_addr()
        wait = locked_for(addr)
        if wait:
            error = f"Too many wrong passwords. Try again in {_minutes(wait)}."
        elif check_password_hash(_password_file().read_text(encoding="utf-8").strip(),
                                 request.form.get("password", "")):
            _clear_failures(addr)
            sign_in()
            return redirect(target)
        else:
            _record_failure(addr)
            time.sleep(1)   # slow down guessing
            wait = locked_for(addr)
            error = f"Wrong password. Too many tries, so wait {_minutes(wait)}." if wait else "Wrong password"
    return render_template("login.html", error=error, next=target)


@bp.post("/logout")
def logout():
    # After a Pocket ID sign-in, end Pocket ID's session in this browser too, so the next sign-in asks again.
    onward = du_auth.end_session_url(url_for("auth.login", _external=True)) if du_auth else None
    session.clear()
    return redirect(onward or url_for("auth.login"))


@bp.app_context_processor
def template_flags():
    return {"auth_enabled": enabled(), "signed_in": signed_in()}


# ---- Pocket ID (du_auth) ------------------------------------------------------------------------

def current():
    return OWNER if signed_in() else None


@bp.app_template_global()
def sso_is_linked():
    """For Settings' Pocket ID card: whether any Pocket ID account is linked."""
    return bool(read_auth()["sso_subs"])


def find(sub):
    """The owner if `sub` is linked, but only while a password is set: Pocket ID never opens an app that's open
    to anyone."""
    return OWNER if enabled() and sub in read_auth()["sso_subs"] else None


def link(person, sub):
    data = read_auth()
    if sub not in data["sso_subs"]:
        data["sso_subs"].append(sub)
        _write_auth(_data_dir(), data)
    return None


@bp.post("/settings/sso/unlink")
def sso_unlink():
    # Signed in and CSRF-checked by require_login(). Unlinks every Pocket ID account: there's one owner.
    data = read_auth()
    if data["sso_subs"]:
        data["sso_subs"] = []
        _write_auth(_data_dir(), data)
    if du_auth:
        session[du_auth.MESSAGE] = {"text": "Pocket ID unlinked. Sign in with your password.", "tone": "success"}
    return redirect(url_for("ui.settings") + "#sso")


def init_sso(app):
    if du_auth:
        du_auth.init_sso(app, prefix="VITALSIGNS", app_name="Vital Signs", find=find, link=link, sign_in=sign_in,
                         current=current, csrf_ok=csrf_ok, login_endpoint="auth.login",
                         settings_endpoint="ui.settings", safe_next=safe_next)
