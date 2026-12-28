"""Shared fixtures. Run from the repo root: python -m pytest"""
import secrets
import sqlite3
import sys
from pathlib import Path

import pytest
from flask.testing import FlaskClient
from werkzeug.datastructures import Headers

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, create_app  # noqa: E402

AGENT = {"Authorization": "Bearer agent-token"}


@pytest.fixture(autouse=True)
def fresh_module_state():
    """Module data caches and failure back-offs live in memory, keyed by content id: every test starts clean."""
    from server import auth, modules
    for state in (modules._cache, modules._failures, modules._last_failure, modules._source_down):
        state.clear()
    auth.lockout.clear()
    yield


class CsrfClient(FlaskClient):
    """Sends the session's CSRF token with every POST, PUT, PATCH and DELETE, as the admin pages do (base.html's
    meta tag and hidden fields; auth.py checks it). Set csrf = False for a client that doesn't."""
    csrf = True

    def open(self, *args, **kwargs):
        method = str(kwargs.get("method") or "GET").upper()
        if self.csrf and method in ("POST", "PUT", "PATCH", "DELETE") and not (args and not isinstance(args[0], str)):
            headers = Headers(kwargs.get("headers") or {})
            if "X-CSRF-Token" not in headers:
                with self.session_transaction() as s:
                    headers["X-CSRF-Token"] = s.setdefault("csrf", secrets.token_urlsafe(24))
                kwargs["headers"] = headers
        return super().open(*args, **kwargs)


class Server:
    """A test server with its own empty data folder, and shortcuts for the calls tests repeat."""

    def __init__(self, data_dir, **overrides):
        self.cfg = config.load("no-such-file")
        self.cfg.update(data_dir=data_dir, agent_token="agent-token", **overrides)
        self.data_dir = data_dir
        self.app = create_app(self.cfg)
        self.app.test_client_class = CsrfClient
        self.client = self.app.test_client()

    def poll(self, hostname="pi", displays=None, **extra):
        """Poll as an agent. `displays` is a list of connector names or full status dicts."""
        if displays is None:
            displays = ["HDMI-A-1", "HDMI-A-2"]
        status = [d if isinstance(d, dict) else {"connector": d, "name": {"HDMI-A-1": "Left", "HDMI-A-2": "Right"}.get(d, d)}
                  for d in displays]
        r = self.client.post("/api/agent/poll", headers=AGENT, json={"hostname": hostname, "displays": status, **extra})
        assert r.status_code == 200, r.get_data(as_text=True)
        return r.json

    def post(self, path, **form):
        return self.client.post(path, data=form, follow_redirects=True)

    def db(self):
        return sqlite3.connect(str(self.data_dir / "vitalsigns.db"))

    def ids(self, table="content_items"):
        with self.db() as db:
            return dict(db.execute(f"SELECT name, id FROM {table}").fetchall())

    def add_content(self, name, url=None, **fields):
        form = {"zoom": "1", "refresh_interval": "0", "css": "", **fields}
        self.post("/content", name=name, url=url or f"https://{name.lower()}.example", **form)
        return self.ids()[name]


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


@pytest.fixture
def make_server(tmp_path):
    """For tests that need non-default config, or a second app on the same data."""
    return lambda **overrides: Server(tmp_path, **overrides)
