"""The access log (gunicorn.conf.py) leaves out polls that went well, keeps everything else, and believes
CF-Connecting-IP only from cloudflared."""

import datetime
import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("gunicorn")
spec = importlib.util.spec_from_file_location("gunicorn_conf", Path(__file__).resolve().parents[1] / "gunicorn.conf.py")
conf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conf)


@pytest.mark.parametrize("path", ["/api/agent/poll", "/api/agent/screenshot", "/api/module/12/data", "/healthz",
                                  "/displays/3/awtrix/screen"])
def test_polls_that_went_well_are_left_out(path):
    assert conf.is_quiet(path, "200 OK")
    assert conf.is_quiet(path, 204)


@pytest.mark.parametrize("status", ["401 UNAUTHORIZED", "404 NOT FOUND", "500 INTERNAL SERVER ERROR", 503])
def test_a_poll_that_failed_is_still_logged(status):
    assert not conf.is_quiet("/api/agent/poll", status)


@pytest.mark.parametrize("path", ["/", "/login", "/settings", "/api/module/12/config", "/api/agent/poll/x",
                                  "/api/module/x/data", "/pages/clock/", "/api/v1/displays", ""])
def test_everything_else_is_logged(path):
    assert not conf.is_quiet(path, "200 OK")


def test_the_logger_skips_quiet_requests_only(monkeypatch):
    seen = []
    monkeypatch.setattr(conf.Logger, "access", lambda self, resp, req, environ, t: seen.append(environ["PATH_INFO"]))

    class Resp:
        status = "200 OK"

    log = conf.QuietPolls.__new__(conf.QuietPolls)
    log.access(Resp(), None, {"PATH_INFO": "/api/agent/poll"}, None)
    log.access(Resp(), None, {"PATH_INFO": "/settings"}, None)
    assert seen == ["/settings"]
    assert conf.logger_class is conf.QuietPolls


# ---- whose address the access log shows ------------------------------------------------------------

class _Resp:
    status = "200 OK"
    headers = []
    sent = 12


class _Req:
    def __init__(self, headers):
        self.headers = [(k.upper(), v) for k, v in headers.items()]


def _logged(monkeypatch, peer, headers=None, path="/settings", fmt=None):
    """Run one request through the real logger and return the line it would have written."""
    from gunicorn.config import Config

    cfg = Config()
    cfg.set("accesslog", "-")
    cfg.set("access_log_format", fmt or conf.access_log_format)
    log = conf.QuietPolls(cfg)
    lines = []
    monkeypatch.setattr(log.access_log, "info", lambda f, atoms: lines.append(f % atoms))
    headers = headers or {}
    environ = {"REMOTE_ADDR": peer, "REQUEST_METHOD": "GET", "RAW_URI": path, "PATH_INFO": path,
               "SERVER_PROTOCOL": "HTTP/1.1", "QUERY_STRING": "", "HTTP_USER_AGENT": "test"}
    environ.update({"HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items()})
    log.access(_Resp(), _Req(headers), environ, datetime.timedelta(seconds=0))
    return lines


@pytest.fixture
def default_peer(monkeypatch):
    monkeypatch.delenv("VITALSIGNS_TUNNEL_PEER", raising=False)


def test_a_lan_client_with_a_made_up_header_is_logged_by_its_own_address(monkeypatch, default_peer):
    [line] = _logged(monkeypatch, "192.168.4.50", {"CF-Connecting-IP": "203.0.113.9"})
    assert line.startswith("192.168.4.50 192.168.4.50 ")
    assert "203.0.113.9" not in line


def test_a_request_from_cloudflared_is_logged_by_the_visitors_address(monkeypatch, default_peer):
    [line] = _logged(monkeypatch, "192.168.4.122", {"CF-Connecting-IP": "203.0.113.9"})
    assert line.startswith("192.168.4.122 203.0.113.9 ")


def test_cloudflared_without_the_header_logs_the_peer(monkeypatch, default_peer):
    [line] = _logged(monkeypatch, "192.168.4.122")
    assert line.startswith("192.168.4.122 192.168.4.122 ")


def test_the_tunnel_peer_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("VITALSIGNS_TUNNEL_PEER", "10.0.0.7")
    assert _logged(monkeypatch, "10.0.0.7", {"CF-Connecting-IP": "203.0.113.9"})[0].startswith("10.0.0.7 203.0.113.9 ")
    assert _logged(monkeypatch, "192.168.4.122", {"CF-Connecting-IP": "203.0.113.9"})[0].startswith(
        "192.168.4.122 192.168.4.122 ")


def test_an_old_unit_format_with_the_cf_atom_logs_the_trusted_address_too(monkeypatch, default_peer):
    old = '%(h)s %({cf-connecting-ip}i)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"'
    assert _logged(monkeypatch, "192.168.4.50", {"CF-Connecting-IP": "203.0.113.9"}, fmt=old)[0].startswith(
        "192.168.4.50 192.168.4.50 ")
    assert _logged(monkeypatch, "192.168.4.122", {"CF-Connecting-IP": "203.0.113.9"}, fmt=old)[0].startswith(
        "192.168.4.122 203.0.113.9 ")


def test_the_format_has_no_query_string_and_quiet_polls_stay_out(monkeypatch, default_peer):
    assert "%(q)s" not in conf.access_log_format and "%(r)s" not in conf.access_log_format
    assert _logged(monkeypatch, "192.168.4.50", path="/api/agent/poll") == []


def test_the_default_tunnel_peer_matches_the_app():
    from server import auth

    assert conf.DEFAULT_TUNNEL_PEER == auth.DEFAULT_TUNNEL_PEER
