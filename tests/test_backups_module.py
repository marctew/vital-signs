"""Backups module: SafeHarbour's live and runs feeds, shaped for the page."""
import io
import json
import urllib.error

from server import modules

PHOTOS = {
    "id": "run:19", "title": "Photos", "subtitle": "56% · 1h 20m left",
    "at": "2026-12-02T20:54:56Z", "at_label": "Today 20:54", "tone": "info", "url": None,
    "meta": {
        "run_id": 19, "job": "photos", "job_type": "snapshot", "kind": "backup", "status": "running",
        "first_run": True, "phase": "uploading", "percent": 56.5,
        "bytes_done": 312558632960, "total_bytes": 553509396480,
        "files_done": 28383, "total_files": 30328, "eta_s": 4800,
        "current_file": "57731A7E-20BC.lrprev", "started_at": "2026-12-02T20:54:56Z"}}
PERSONAL = {"id": "run:20", "title": "Personal files", "subtitle": "Waiting for a free slot",
            "meta": {"run_id": 20, "job": "personal-files", "job_type": "snapshot", "kind": "backup",
                     "status": "queued", "first_run": False, "percent": None, "eta_s": None}}
# A real answer, 3 Dec 2026 00:42.
REAL = {"feed": "live", "title": "Running now", "refresh_s": 5, "next_cursor": None,
        "generated_at": "2026-12-03T00:42:51.979112Z",
        "items": [{"id": "run:20", "title": "Photos", "subtitle": "2% · 1h 46m left", "tone": "info",
                   "at": "2026-12-03T00:40:02.906739Z", "at_label": "Today 00:40", "url": "http://192.168.4.91:8650/runs/20",
                   "meta": {"run_id": 20, "job": "photos", "job_type": "snapshot", "kind": "backup", "status": "running",
                            "first_run": True, "phase": "uploading", "percent": 2.4,
                            "bytes_done": 13546501053, "total_bytes": 553512655319, "files_done": 1738, "total_files": 30328,
                            "eta_s": 6374, "current_file": "7219a819-9162-4e5f-9e18-6c75de562a89.HEIC",
                            "started_at": "2026-12-03T00:40:02.906739Z"}}]}
PBS_WAITING = {"id": "run:21", "title": "Proxmox backups", "subtitle": "Waiting for PBS to be idle",
               "meta": {"run_id": 21, "job": "pbs", "job_type": "pbs", "kind": "backup", "status": "running",
                        "first_run": False, "phase": "waiting for PBS to be idle", "percent": None,
                        "bytes_done": None, "total_bytes": None, "files_done": None, "total_files": None, "eta_s": None}}


def run(n, status, kind="backup", job_type="snapshot"):
    return {"id": f"run:{n}", "title": f"Job {n}", "at_label": "Today 03:41",
            "meta": {"run_id": n, "job": f"job-{n}", "job_type": job_type, "kind": kind, "status": status,
                     "bytes_added": 1000, "duration_s": 60}}


def test_running_and_queued():
    data = modules.parse_backups([PHOTOS, PERSONAL], [], {"show_queued": True})
    assert data["state"] == "running" and data["recent"] == []
    assert data["running"] == [{
        "name": "Photos", "kind": "backup", "pbs": False, "first_run": True, "percent": 56.5, "phase": "Uploading",
        "bytes_done": 312558632960, "total_bytes": 553509396480, "files_done": 28383, "total_files": 30328, "eta_s": 4800}]
    assert data["queued"] == [{"name": "Personal files", "kind": "backup", "pbs": False, "first_run": False}]


def test_the_file_name_only_reaches_the_page_when_asked():
    assert "file" not in modules.parse_backups(REAL["items"], [], {})["running"][0]
    shown = modules.parse_backups(REAL["items"], [], {"show_file": True})["running"][0]
    assert shown["file"] == "7219a819-9162-4e5f-9e18-6c75de562a89.HEIC"
    pathy = {**PHOTOS, "meta": {**PHOTOS["meta"], "current_file": "/mnt/photos/2024/IMG_1.HEIC"}}
    assert modules.parse_backups([pathy], [], {"show_file": True})["running"][0]["file"] == "IMG_1.HEIC"


def test_queued_jobs_can_be_left_out():
    data = modules.parse_backups([PHOTOS, PERSONAL], [], {"show_queued": False})
    assert data["queued"] == [] and len(data["running"]) == 1


def test_unknown_progress_shows_the_phase():
    entry = modules.parse_backups([PBS_WAITING], [], {})["running"][0]
    assert entry["percent"] is None and entry["eta_s"] is None and entry["bytes_done"] is None
    assert entry["phase"] == "Waiting for PBS to be idle" and entry["pbs"] is True


def test_prunes_checks_and_odd_values():
    prune = {"title": "Photos", "meta": {"status": "running", "kind": "prune", "phase": "listing offsite chunks",
                                          "percent": "nonsense", "eta_s": -5}}
    entry = modules.parse_backups([prune, "junk", {"meta": "x"}], [], {})["running"][0]
    assert entry["kind"] == "prune" and entry["percent"] is None and entry["eta_s"] is None
    over = {**PHOTOS, "meta": {**PHOTOS["meta"], "percent": 140}}
    assert modules.parse_backups([over], [], {})["running"][0]["percent"] == 100


def test_idle_with_recent_runs():
    runs = [run(30, "running"), run(29, "queued"), run(28, "success"), run(27, "warning", job_type="pbs"),
            run(26, "failed", kind="prune"), run(25, "cancelled"), run(24, "success")]
    data = modules.parse_backups([], runs, {"idle_mode": "recent"})
    assert data["state"] == "idle" and data["running"] == [] and data["queued"] == []
    assert [(r["name"], r["status"]) for r in data["recent"]] == [
        ("Job 28", "success"), ("Job 27", "warning"), ("Job 26", "failed"), ("Job 25", "cancelled")]
    assert data["recent"][1]["pbs"] is True and data["recent"][2]["kind"] == "prune"
    assert data["recent"][0]["at_label"] == "Today 03:41"
    assert modules.parse_backups([], runs, {"idle_mode": "text"})["recent"] == []
    assert modules.parse_backups(None, None, {}) == {"state": "idle", "running": [], "queued": [], "recent": []}


class Reply(io.BytesIO):
    headers = type("H", (), {"get_content_type": lambda s: "application/json"})()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def safeharbour(monkeypatch, live, runs=(), error=None):
    calls = []

    def urlopen(req, timeout=None):
        calls.append((req.full_url, req.get_header("Authorization")))
        if error:
            raise error
        items = live if "/feeds/live" in req.full_url else list(runs)
        return Reply(json.dumps({"feed": "x", "items": items}).encode())
    monkeypatch.setattr(modules.urllib.request, "urlopen", urlopen)
    return calls


def add(server, **opts):
    form = {"name": "Backups", "opt_url": "http://192.168.4.91:8650/", "opt_token": "sh_secret", "opt_show_queued": "on",
            "opt_idle_mode": "text", "opt_idle": "No backups running", **opts}
    server.post("/content/module/backups", **form)
    return server.ids()["Backups"]


def test_the_page_gets_live_progress_using_the_token(server, monkeypatch):
    calls = safeharbour(monkeypatch, REAL["items"] + [PERSONAL])
    item = add(server)
    data = server.client.get(f"/api/module/{item}/data").json
    assert data["state"] == "running" and data["running"][0]["percent"] == 2.4 and data["fetched"] > 0
    assert data["queued"][0]["name"] == "Personal files"
    assert calls == [("http://192.168.4.91:8650/api/v1/feeds/live", "Bearer sh_secret")]
    assert "HEIC" not in json.dumps(data), "the file name stays on the server by default"
    options = server.client.get(f"/api/module/{item}/config").json["options"]
    assert "token" not in options and "url" not in options, "the token and address never reach the page"
    assert "sh_secret" not in server.client.get(f"/content/{item}").text


def test_recent_runs_are_only_fetched_when_idle(server, monkeypatch):
    calls = safeharbour(monkeypatch, [], [run(28, "success")])
    item = add(server, opt_idle_mode="recent")
    data = server.client.get(f"/api/module/{item}/data").json
    assert data["state"] == "idle" and data["recent"][0]["name"] == "Job 28"
    assert [c[0] for c in calls] == ["http://192.168.4.91:8650/api/v1/feeds/live",
                                     "http://192.168.4.91:8650/api/v1/feeds/runs?limit=8"]


def test_a_wrong_token_shows_an_error_and_backs_off(server, monkeypatch):
    error = urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(b'{"error": "bad token"}'))
    calls = safeharbour(monkeypatch, [], error=error)
    item = add(server)
    reply = server.client.get(f"/api/module/{item}/data")
    assert reply.status_code == 502 and "did not accept the token (error 401)" in reply.json["error"]
    server.client.get(f"/api/module/{item}/data")
    assert len(calls) == 1, "the failure backoff holds off the next poll"


def test_safeharbour_down_shows_an_error(server, monkeypatch):
    safeharbour(monkeypatch, [], error=urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")))
    item = add(server)
    reply = server.client.get(f"/api/module/{item}/data")
    assert reply.status_code == 502 and reply.json["error"] == "Could not load backups data: the connection failed."


def test_address_and_token_are_required(server):
    page = server.post("/content/module/backups", name="Backups", opt_url="", opt_token="t").get_data(as_text=True)
    assert "SafeHarbour address is required" in page
    page = server.post("/content/module/backups", name="Backups", opt_url="http://sh.lan", opt_token="").get_data(as_text=True)
    assert "SafeHarbour API token is required" in page


def test_the_module_sets_its_own_accent():
    manifest = modules.list_modules()["backups"]
    accent = [o for o in manifest["options"] if o["key"] == "accent"]
    assert accent == [{"key": "accent", "label": "Accent colour", "type": "color", "default": "#64748b"}]
    assert manifest["options"][-2]["key"] == "background", "the common options stay last"
    assert manifest["can_hide"] is True and manifest["data"] == "backups"
    others = modules.list_modules()["sabnzbd"]["options"]
    assert next(o for o in others if o["key"] == "accent")["default"] == "#4cc2ff"
