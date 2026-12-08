"""gunicorn reads this from the working directory (the repo root, as the unit sets it) on every start.

Polls stay out of the access log. The desk Pi polls every 2 seconds and each module page fetches its data
on a timer, so they were about 40,000 lines a day and buried everything else. Only answers that went well
are left out: a poll that fails (4xx or 5xx) is still logged."""

import re

from gunicorn.glogging import Logger

QUIET = re.compile(r"^/(api/agent/(poll|screenshot)|api/module/\d+/data|healthz)$")


def is_quiet(path, status):
    """True for a poll that went well: one of the QUIET paths, answered below 400."""
    try:
        code = int(str(status).split()[0])
    except (ValueError, IndexError):
        return False
    return code < 400 and bool(QUIET.match(path or ""))


class QuietPolls(Logger):
    def access(self, resp, req, environ, request_time):
        if is_quiet(environ.get("PATH_INFO", ""), getattr(resp, "status", "")):
            return
        super().access(resp, req, environ, request_time)


logger_class = QuietPolls
