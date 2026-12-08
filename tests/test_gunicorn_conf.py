"""The access log leaves out polls that went well (gunicorn.conf.py), and keeps everything else."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("gunicorn")
spec = importlib.util.spec_from_file_location("gunicorn_conf", Path(__file__).resolve().parents[1] / "gunicorn.conf.py")
conf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conf)


@pytest.mark.parametrize("path", ["/api/agent/poll", "/api/agent/screenshot", "/api/module/12/data", "/healthz"])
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
