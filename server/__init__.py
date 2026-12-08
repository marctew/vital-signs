__version__ = "1.1.1"

from datetime import timedelta

from flask import Flask, abort, has_request_context, request, send_from_directory
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix

from . import (agent_api, auth, config, control_api, dataproxy, db, device_api, health, localpages, modules, photos,
               split, ui)


class _SessionInterface(SecureCookieSessionInterface):
    """The session cookie is Secure over https, which through the tunnel is always (ProxyFix reads cloudflared's
    X-Forwarded-Proto), as in Muddy Paws and The Back Room. On the LAN, http://192.168.4.70:8080 gets an ordinary
    cookie, because browsers drop Secure cookies on plain-http pages and sign-in would fail."""

    def get_cookie_secure(self, app):
        return has_request_context() and (request.is_secure or auth.from_tunnel())


def create_app(cfg=None):
    cfg = cfg or config.load()
    data_dir = cfg["data_dir"]
    screenshots = data_dir / "screenshots"
    uploads = data_dir / "pages"
    previews = data_dir / "previews"
    for folder in (data_dir, screenshots, uploads, previews):
        folder.mkdir(parents=True, exist_ok=True)

    app = Flask(__name__)
    # cloudflared (LXC 702) sends X-Forwarded-Proto and the public Host, so Pocket ID's callback URL is built as
    # https://vitalsigns.marctew.co.uk; X-Forwarded-For is not trusted, so remote_addr stays the real peer.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=1)
    app.secret_key = auth.secret_key(data_dir)
    app.session_interface = _SessionInterface()
    # SameSite=Lax keeps the cookie off other sites' POSTs, as well as the CSRF token (auth.py) does.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
    app.config["VS"] = cfg
    app.config["DB_PATH"] = str(data_dir / "vitalsigns.db")
    app.config["SCREENSHOT_DIR"] = screenshots
    app.config["PREVIEW_DIR"] = previews
    app.config["UPLOAD_PAGES_DIR"] = uploads
    app.config["MAX_CONTENT_LENGTH"] = cfg["max_upload_mb"] * 1024 * 1024

    db.init_app(app)
    for module in (auth, agent_api, control_api, dataproxy, device_api, health, localpages, modules, photos, split, ui):
        app.register_blueprint(module.bp)
    auth.init_sso(app)                            # Pocket ID, when VITALSIGNS_OIDC_* are set (APP-STANDARD 14)
    try:                                          # the Design system card in Settings; du_flask.py is
        from .du_flask import init_design         # copied in by the design updater, so it may not be here yet
        init_design(app, data_dir / "design", version=__version__)
    except ImportError:
        pass

    @app.after_request
    def cache_headers(resp):
        """APP-STANDARD 12: static files are no-cache, so a deploy shows at once. Every other answer is never
        for a shared cache: no-store if it says nothing (pages, JSON, /healthz, the agent API, redirects,
        errors), and one that set its own caching keeps it, made private (the display pages' no-cache, so a
        screen's browser revalidates rather than refetching on every rotation; screenshots and previews)."""
        if request.endpoint == "static":
            resp.headers["Cache-Control"] = "no-cache"   # revalidate, so a deploy's CSS and JS show at once
            return resp
        words = [w.strip() for w in resp.headers.get("Cache-Control", "").split(",")
                 if w.strip() and w.strip().lower() != "public"]
        if not words:
            words = ["no-store"]
        elif not {"private", "no-store"} & {w.lower() for w in words}:
            words.insert(0, "private")
        resp.headers["Cache-Control"] = ", ".join(words)
        return resp

    @app.get("/screenshots/<int:display_id>.jpg")
    def screenshot(display_id):
        path = screenshots / f"{display_id}.jpg"
        if not path.is_file():
            abort(404)
        return send_from_directory(screenshots, path.name, max_age=0)

    @app.get("/previews/<int:content_id>.jpg")
    def preview(content_id):
        if not (previews / f"{content_id}.jpg").is_file():
            abort(404)
        return send_from_directory(previews, f"{content_id}.jpg", max_age=0)

    return app
