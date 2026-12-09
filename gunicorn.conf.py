"""gunicorn reads this from the working directory (the repo root, as the unit sets it) on every start.

The access log: one line a request, with no query strings (APP-STANDARD 3). After the TCP peer (%(h)s) comes the
visitor's address (%(client)s): the CF-Connecting-IP header only when the peer is cloudflared (the same rule as
server/auth.py's from_tunnel_peer()), otherwise the peer again, so a LAN client can't put a made-up address in the log.

Polls stay out of the access log. The desk Pi polls every 2 seconds and each module page fetches its data
on a timer, so they were about 40,000 lines a day and buried everything else (a pixel clock's live view is one
too). Only answers that went well
are left out: a poll that fails (4xx or 5xx) is still logged."""

import os
import re

from gunicorn.glogging import Logger

QUIET = re.compile(r"^/(api/agent/(poll|screenshot)|api/module/\d+/data|displays/\d+/awtrix/screen|healthz)$")

# The same setting and default as server/auth.py's tunnel_peer(); this file doesn't import the app.
DEFAULT_TUNNEL_PEER = "192.168.4.122"     # cloudflared on LXC 702

accesslog = "-"
access_log_format = '%(h)s %(client)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"'


def is_quiet(path, status):
    """True for a poll that went well: one of the QUIET paths, answered below 400."""
    try:
        code = int(str(status).split()[0])
    except (ValueError, IndexError):
        return False
    return code < 400 and bool(QUIET.match(path or ""))


def tunnel_peer():
    """The address cloudflared connects from: VITALSIGNS_TUNNEL_PEER in /etc/vitalsigns.env, or LXC 702's."""
    return (os.environ.get("VITALSIGNS_TUNNEL_PEER") or DEFAULT_TUNNEL_PEER).strip()


def client_addr(environ):
    """The visitor's address to log: CF-Connecting-IP when the TCP peer is cloudflared, otherwise the peer itself."""
    peer = environ.get("REMOTE_ADDR") or "-"
    if peer == tunnel_peer():
        return (environ.get("HTTP_CF_CONNECTING_IP") or "").strip() or peer
    return peer


class QuietPolls(Logger):
    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        # The cf atom too, so a unit still passing the old --access-logformat with it logs the same address.
        atoms["client"] = atoms["{cf-connecting-ip}i"] = client_addr(environ)
        return atoms

    def access(self, resp, req, environ, request_time):
        if is_quiet(environ.get("PATH_INFO", ""), getattr(resp, "status", "")):
            return
        super().access(resp, req, environ, request_time)


logger_class = QuietPolls
