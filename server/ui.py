"""Server-rendered admin UI. Mutations go through services, same as the control API."""
import json
import re
from datetime import datetime
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file,
                   url_for)

from shared.protocol import start_update

from . import auth, awtrix, eink, ha_mqtt, localpages, messages, modules, services
from .db import get_db

bp = Blueprint("ui", __name__)


@bp.app_context_processor
def template_helpers():
    return {"week_segments": services.week_segments, "day_names": services.DAY_NAMES,
            "transitions": (("none", "None (switch instantly)"), ("fade", "Fade through black"),
                            ("slow", "Slow fade through black")),
            "server_sha": services.SERVER_SHA}


@bp.app_template_filter("clock")
def clock_filter(when):
    """A Unix time as a time of day on the server's clock, with the day when it is not today."""
    if not when:
        return ""
    then = datetime.fromtimestamp(when)
    return then.strftime("%H:%M") if then.date() == datetime.now().date() else then.strftime("%a %H:%M")


@bp.app_template_filter("showing")
def showing_filter(d):
    return d["showing"]


@bp.errorhandler(services.ServiceError)
def service_error(e):
    flash(str(e), "error")
    return redirect(request.referrer or url_for("ui.dashboard"))


def _int(value, default=0, minimum=0):
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def _float(value, default=1.0):
    try:
        return min(10.0, max(0.1, float(value)))
    except (TypeError, ValueError):
        return default


# --- dashboard --------------------------------------------------------------

def _well(d):
    return d["online"] and d["browser"] != "down" and not d["errors"] and d["placement_ok"] is not False


def attention(displays, agents):
    """What needs a look, worst first: {"title", "body", "tone", "href", "action"}. A Pi that's gone quiet is one
    problem, however many screens it has."""
    needs, warnings = [], []
    devices = url_for("ui.devices")
    by_agent = {}
    for d in displays:
        by_agent.setdefault(d["agent_id"], []).append(d)
    for agent in agents:
        mine = by_agent.get(agent["id"], [])
        one = mine[0] if len(mine) == 1 else None
        href = url_for("ui.display", display_id=one["id"]) if one else devices
        name = one["name"] if one else agent["hostname"]
        if not agent["online"]:
            battery = one["eink"]["battery_percent"] if one and one["kind"] == "eink" and not one["eink"]["mains"] else None
            body = f"Last heard {clock_filter(agent['last_seen'])}" if agent["last_seen"] else "Never heard from"
            if len(mine) > 1:
                body = f"{', '.join(d['name'] for d in mine)}. {body}"
            needs.append({"title": f"{name} has gone quiet", "tone": "danger", "href": href, "action": "Open",
                          "body": body + (f", battery was {battery}%" if battery is not None else "")})
            continue
        for d in mine:
            link = {"href": url_for("ui.display", display_id=d["id"]), "action": "Open"}
            if d["errors"]:
                e = d["errors"][0]
                more = len(d["errors"]) - 1
                warnings.append({"title": f"{d['name']} can't show {e.get('name') or e.get('url')}",
                                 "body": f"{e.get('error')}" + (f", and {more} more" if more else ""), "tone": "", **link})
            elif d["browser"] == "down":
                warnings.append({"title": f"{d['name']}'s browser is restarting", "body": "", "tone": "", **link})
            elif d["placement_ok"] is False:
                warnings.append({"title": f"{d['name']}'s window isn't filling its screen", "body": "", "tone": "", **link})
            if d["kind"] == "eink" and not d["eink"]["mains"] and (d["eink"]["battery_percent"] or 100) < 20:
                warnings.append({"title": f"{d['name']} needs charging", "tone": "",
                                 "body": f"Its battery is at {d['eink']['battery_percent']}%", **link})
        if agent["kind"] == "pi":
            for fact in agent["facts"]:
                if fact["warn"]:
                    warnings.append({"title": f"{agent['hostname']} needs a look", "body": f"{fact['label']}: {fact['value']}",
                                     "tone": "", "href": devices, "action": "Open"})
    drifted = [a["hostname"] for a in agents if a["version_drift"] and a["online"]]
    quiet = [{"title": "Update ready", "tone": "quiet", "href": devices, "action": "Open",
              "body": f"{', '.join(drifted)} {'is' if len(drifted) == 1 else 'are'} on another version from the server"}] if drifted else []
    return needs + warnings + quiet


def _summary(displays):
    well, total = sum(1 for d in displays if _well(d)), len(displays)
    if not total:
        return None
    if well == total:
        return "It's showing what it should." if total == 1 else f"All {total} are showing what they should."
    return f"{well} of {total} {'is' if well == 1 else 'are'} showing what they should." if total > 1 else "It needs a look."


@bp.get("/")
def dashboard():
    db = get_db()
    displays, agents = services.list_displays(db), services.list_agents(db)
    return render_template("dashboard.html", displays=sorted(displays, key=_well),      # poorly ones first
                           needs=attention(displays, agents),
                           summary=_summary(displays), pending=eink.pending_devices(db), send=send_choices(db))


@bp.get("/settings/devices")
def devices():
    """The Pis, e-ink devices and pixel clocks behind the screens: their health, updates, and adding one."""
    return render_template("devices.html", agents=services.list_agents(get_db()))


@bp.get("/displays/<int:display_id>")
def display(display_id):
    db = get_db()
    try:
        d = services.get_display(db, display_id)
    except services.ServiceError:
        abort(404)
    content = db.execute("SELECT id, name, url FROM content_items WHERE kind != 'rotation' ORDER BY name").fetchall()
    device = eink.device_for_display(db, d["id"]) if d["kind"] == "eink" else None
    return render_template("display.html", d=d, displays=services.list_displays(db),
                           schedules=services.list_schedules(db),
                           playlists=services.list_playlists(db), content=content,
                           device_logs=eink.recent_logs(db, device["id"]) if device else [],
                           builtin_apps=awtrix.BUILTIN_APPS)


def _back(display_id):
    """After an action on a display, return to the page it was pressed on."""
    return redirect(request.referrer or url_for("ui.display", display_id=display_id))


@bp.post("/displays/<int:display_id>/assign")
def assign(display_id):
    db = get_db()
    playlist_id = request.form.get("playlist_id")
    services.assign(db, services.get_display(db, display_id)["id"],
                    int(playlist_id) if playlist_id else None)
    return _back(display_id)


@bp.post("/displays/<int:display_id>/override")
def push_override(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    services.push_override(db, d["id"], request.form.get("url"), request.form.get("minutes"),
                           content_id=request.form.get("content_id") or None)
    return _back(display_id)


@bp.post("/displays/<int:display_id>/override/clear")
def clear_override(display_id):
    db = get_db()
    services.clear_override(db, services.get_display(db, display_id)["id"])
    return _back(display_id)


@bp.post("/displays/<int:display_id>/command/<type_>")
def command(display_id, type_):
    db = get_db()
    services.queue_command(db, services.get_display(db, display_id), type_)
    flash(f"Sent {type_}", "ok")
    return _back(display_id)


@bp.post("/displays/<int:display_id>/zoom")
def display_zoom(display_id):
    db = get_db()
    services.set_display_zoom(db, services.get_display(db, display_id)["id"], request.form.get("zoom"))
    return _back(display_id)


@bp.post("/displays/<int:display_id>/power")
def power_schedules(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    services.set_display_schedules(db, d["id"], request.form.getlist("schedule_ids"))
    flash(f"Screen schedules saved for {d['name']}", "ok")
    return _back(display_id)


@bp.post("/displays/<int:display_id>/playlist-rules")
def playlist_rule_add(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    services.add_playlist_rule(db, d["id"], _int(request.form.get("schedule_id")),
                               _int(request.form.get("playlist_id")))
    return _back(display_id)


@bp.post("/displays/<int:display_id>/playlist-rules/<int:rule_id>/delete")
def playlist_rule_delete(display_id, rule_id):
    db = get_db()
    services.delete_playlist_rule(db, services.get_display(db, display_id)["id"], rule_id)
    return _back(display_id)


@bp.post("/displays/<int:display_id>/power/override")
def power_override(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    state = request.form.get("state")
    services.set_power_override(db, d["id"], {"on": True, "off": False}.get(state))
    return _back(display_id)


@bp.post("/displays/<int:display_id>/power/copy")
def power_schedules_copy(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    source = services.get_display(db, request.form.get("from_id") or "0")
    services.copy_display_schedules(db, d["id"], source["id"])
    flash(f"Copied the screen schedules from {source['name']} to {d['name']}", "ok")
    return _back(display_id)


# --- e-ink displays (docs/specs/trmnl-eink.md) ---------------------------------

@bp.post("/eink/devices/<int:device_id>/adopt")
def eink_adopt(device_id):
    display_id = eink.adopt(get_db(), device_id)
    flash("Adopted. It draws its first picture the next time it wakes; assign it a playlist below.", "ok")
    return redirect(url_for("ui.display", display_id=display_id))


@bp.post("/eink/devices/<int:device_id>/forget")
def eink_forget(device_id):
    eink.forget_pending(get_db(), device_id)
    return redirect(url_for("ui.dashboard"))


@bp.post("/displays/<int:display_id>/eink")
def eink_settings(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    eink.save_settings(db, d["id"], request.form)
    if request.form.get("name") and request.form.get("name") != d["name"]:
        eink.rename(db, d["id"], request.form.get("name"))
    flash("Saved. The device picks the new settings up the next time it wakes.", "ok")
    return _back(display_id)


@bp.post("/displays/<int:display_id>/eink/refresh")
def eink_refresh(display_id):
    db = get_db()
    eink.force_render(db, services.get_display(db, display_id)["id"])
    flash("Drawing it again. The panel changes the next time the device wakes.", "ok")
    return _back(display_id)


@bp.post("/displays/<int:display_id>/eink/pair")
def eink_pair(display_id):
    db = get_db()
    eink.allow_pairing(db, services.get_display(db, display_id)["id"])
    flash(f"The device can fetch its key again for the next {eink.PAIR_MINUTES} minutes.", "ok")
    return _back(display_id)


@bp.get("/eink/<int:display_id>.png")
def eink_picture(display_id):
    """The picture the panel is showing, for the dashboard."""
    db = get_db()
    device = eink.device_for_display(db, display_id)
    path = eink.image_path(current_app.config["VS"]["data_dir"], display_id, device["drawn_filename"]) if device else None
    if path is None:
        abort(404)
    return send_file(path, mimetype="image/png", max_age=0)


# --- pixel clocks (docs/specs/awtrix.md) -------------------------------------------------

@bp.post("/awtrix/add")
def awtrix_add():
    f = request.form
    display_id = awtrix.add(get_db(), f.get("name"), f.get("host"), f.get("username"), f.get("password"),
                            f.get("mqtt_prefix"))
    flash("Added. Use the test panel below to try things on the clock.", "ok")
    return redirect(url_for("ui.display", display_id=display_id))


@bp.post("/displays/<int:display_id>/awtrix")
def awtrix_settings(display_id):
    db = get_db()
    awtrix.save_settings(db, services.get_display(db, display_id)["id"], request.form)
    flash("Saved.", "ok")
    return _back(display_id)


def _awtrix_json(work):
    """Run a test-panel call and answer JSON either way, so the panel's log shows failures as well as replies."""
    try:
        return jsonify(work())
    except services.ServiceError as e:
        return jsonify({"ok": False, "error": str(e)}), e.status


@bp.post("/displays/<int:display_id>/awtrix/test")
def awtrix_test(display_id):
    form = request.get_json(silent=True) or request.form
    return _awtrix_json(lambda: awtrix.run_test(get_db(), display_id, form))


@bp.post("/displays/<int:display_id>/awtrix/clear")
def awtrix_clear(display_id):
    return _awtrix_json(lambda: {"ok": True, "cleared": awtrix.clear_test_apps(get_db(), display_id)})


@bp.get("/displays/<int:display_id>/awtrix/screen")
def awtrix_screen(display_id):
    db = get_db()
    d = services.get_display(db, display_id)
    return _awtrix_json(lambda: {"ok": True, "width": d["width"], "height": d["height"],
                                 "pixels": awtrix.screen(db, display_id)})


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+")


def send_choices(db, kind="notice", text="", url="", to=None):
    """What the Send form (_send_form.html) needs."""
    return {"kind": kind, "text": text, "url": url, "to": to, "icons": messages.ICONS, "content": services.list_content(db)}


def _send_what(form):
    """What the Send form asks for, as push_override's arguments. A link when it doesn't say, as before 1.2."""
    kind = form.get("kind") or "link"
    if kind == "notice":
        return kind, {"url": None, "message": messages.notice(text=form.get("text"), icon=form.get("icon"))}
    if kind == "photo":
        f = request.files.get("photo")
        if f is None or not f.filename:
            raise services.ServiceError("Choose a photo to send")
        return kind, {"url": None, "message": messages.photo(f.filename, f.read())}
    if kind == "content":
        return kind, {"url": None, "content_id": form.get("content_id") or "0"}
    return "link", {"url": services.check_url((form.get("url") or "").strip())}


@bp.route("/send", methods=["GET", "POST"])
def send():
    """Put a notice, a photo, a page or a link on a display for a while, from a phone, a bookmark or a share menu."""
    db = get_db()
    if request.method == "POST":
        everywhere = request.form.get("display") == "all"
        displays = services.list_displays(db) if everywhere else [services.get_display(db, request.form.get("display") or "0")]
        kind, what = _send_what(request.form)
        if kind in ("photo", "link"):       # a pixel clock has no room for a picture or a web page
            able = [d for d in displays if d["kind"] != "awtrix"]
            if not able:
                raise services.ServiceError(f"A pixel clock can't show a {'photo' if kind == 'photo' else 'web page'}. Send it a notice instead")
            displays = able
        minutes = request.form.get("minutes") or "15"
        for d in displays:
            services.push_override(db, d["id"], minutes=minutes, **what)
        names, later = ", ".join(d["name"] for d in displays), [d["name"] for d in displays if d["kind"] == "eink"]
        flash(f"Showing on {names} for {minutes} minutes." +
              (f" {', '.join(later)} will change when it next wakes." if later else ""), "ok")
        return redirect(url_for("ui.dashboard" if request.form.get("from") == "displays" else "ui.send"))
    # A share menu may put the address in "text" (sometimes after the page's title); words with no address are a notice.
    shared = " ".join(request.args.get(k, "") for k in ("url", "text"))
    found = _URL_IN_TEXT.search(shared)
    words = "\n".join(filter(None, (request.args.get(k, "").strip() for k in ("title", "text"))))
    asked = request.args.get("kind")
    choices = send_choices(db, kind="link" if found else asked if asked in ("photo", "content", "link") else "notice",
                           text="" if found else words[:messages.MAX_TITLE + messages.MAX_TEXT],
                           url=found.group(0) if found else "", to=request.args.get("to", type=int))
    opener = f"window.open('{request.host_url}send?url='+encodeURIComponent(location.href),'vitalsigns','width=440,height=680')"
    return render_template("send.html", displays=services.list_displays(db), send=choices,
                           bookmarklet=f"javascript:void({opener})")


# The manifest (static/manifest.json) lets a phone install the admin UI as an app, which adds Send to
# screen to Android's share menu. The routes below are the old addresses of it and the icon, for phones
# that installed Vital Signs before 1.1 and pages that still ask there. auth.OPEN_PREFIXES lets them through.

@bp.get("/manifest.webmanifest")
def manifest():
    return redirect(url_for("static", filename="manifest.json"), 301)


@bp.get("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.ico"), 301)


@bp.get("/static/icon.svg")
def old_icon():
    """The icon's old address, before it moved to static/img/ (PWA-ICONS.md 1)."""
    return redirect(url_for("static", filename="img/icon.svg"), 301)


def _bytes(path) -> int:
    path = Path(path)
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.exists() else 0
    except OSError:
        return 0


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}".replace(".0 ", " ")
        n /= 1024


@bp.get("/about")
def about():
    """DESIGN-SPEC 7.15: the app, Your data, Built with."""
    from importlib.metadata import version as pkg_version
    from markupsafe import Markup
    from shared.protocol import PROTOCOL_VERSION
    db = get_db()
    cfg = current_app.config["VS"]
    count = lambda table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: E731
    try:
        server = "gunicorn " + pkg_version("gunicorn")
    except Exception:  # noqa: BLE001  (python -m server runs waitress)
        server = "waitress"
    photos = cfg["data_dir"] / "photos"
    about = {
        "tagline": "Self-hosted digital signage: what each screen on a Raspberry Pi shows",
        "github": "https://github.com/marctew/vital-signs",
        "name": ("Vital", "Signs"), "icon": url_for("static", filename="img/icon.svg"),
        "facts": [("Server", server), ("Agent protocol", f"v{PROTOCOL_VERSION}"),
                  ("Home Assistant", ha_mqtt.bridge.status if ha_mqtt.bridge is not None else "not running")],
        "data": [("Displays", f"{count('displays'):,}"), ("Pis", f"{count('agents'):,}"),
                 ("Content items", f"{count('content_items'):,}"), ("Playlists", f"{count('playlists'):,}"),
                 ("Schedules", f"{count('power_schedules'):,}"),
                 ("Photos", f"{sum(1 for f in photos.rglob('*') if f.is_file()):,}" if photos.exists() else "0"),
                 ("Database", _size(_bytes(current_app.config["DB_PATH"]) + _bytes(current_app.config["DB_PATH"] + "-wal"))),
                 ("Uploads and photos", _size(_bytes(current_app.config["UPLOAD_PAGES_DIR"]) + _bytes(photos)))],
        "data_note": Markup("Everything lives in <code>{}</code>: the database, uploaded pages, photos, screenshots and "
                            "the nightly backups. Settings and tokens are in <code>/etc/vitalsigns/server.toml</code>.").format(cfg["data_dir"]),
        "built_with": ["Flask, SQLite and gunicorn",
                       "Chromium on each Pi, driven over the DevTools protocol",
                       "labwc, kanshi and wlr-randr for the screens",
                       "Home Assistant over MQTT with paho-mqtt",
                       "icalendar, Pillow and segno for calendars, photos and QR codes",
                       "Design Uniformity for the look"],
    }
    return render_template("about.html", about=about)


@bp.route("/settings", methods=["GET", "POST"])
def settings():
    db = get_db()
    if request.method == "POST":
        if request.form.get("section") == "general":
            ha_mqtt.save_general_settings(db, request.form)
            flash("Saved.", "ok")
        elif request.form.get("section") == "ha_api":
            ha_mqtt.save_ha_api_settings(db, request.form)
            flash("Saved.", "ok")
        else:
            ha_mqtt.save_settings(db, request.form)
            if ha_mqtt.bridge is not None:
                ha_mqtt.bridge.reload()
            flash("Saved. The connection status below updates within a few seconds; refresh to see it.", "ok")
        return redirect(url_for("ui.settings"))
    status = ha_mqtt.bridge.status if ha_mqtt.bridge is not None else "Not running (the server was not started normally)"
    return render_template("settings.html", mqtt=ha_mqtt.load_settings(db), status=status,
                           frigate_url=modules.setting("frigate_url"), ha_url=modules.setting("ha_url"),
                           ha_token_set=bool(modules.setting("ha_token")))


@bp.post("/update")
def update_all():
    """Update the server and every agent from the repo."""
    count = services.queue_update(get_db())
    start_update(current_app.config["VS"]["data_dir"] / "update.log")
    flash(f"Update started on the server and {count} agent(s). Anything with changes to pick up "
          "restarts itself in the next minute; the page may be briefly unavailable.", "ok")
    return redirect(url_for("ui.devices"))


@bp.post("/displays/<int:display_id>/transition")
def display_transition(display_id):
    db = get_db()
    services.set_display_transition(db, services.get_display(db, display_id)["id"], request.form.get("transition"))
    return _back(display_id)


@bp.post("/agents/<int:agent_id>/command/<type_>")
def agent_command(agent_id, type_):
    if type_ not in ("restart_browser", "reboot"):
        abort(404)
    db = get_db()
    agent = services.get_agent(db, agent_id)
    services.queue_agent_command(db, agent["id"], type_)
    flash(f"{agent['hostname']} will restart now; its screens go dark for up to a minute." if type_ == "reboot"
          else f"Restarting the browsers on {agent['hostname']}.", "ok")
    return redirect(url_for("ui.devices"))


@bp.post("/agents/<int:agent_id>/delete")
def delete_agent(agent_id):
    db = get_db()
    db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
    db.commit()
    return redirect(url_for("ui.devices"))


# --- content ----------------------------------------------------------------

def _content_form():
    name = request.form.get("name", "").strip()
    url = services.check_url(request.form.get("url"))
    if not name:
        raise services.ServiceError("Name is required")
    return (name, url, _float(request.form.get("zoom")),
            _int(request.form.get("refresh_interval")), request.form.get("css", "").strip())


def _content_page(item=None):
    db = get_db()
    localpages.sync_content(db)
    services.sync_rotations(db)
    items = db.execute("SELECT * FROM content_items ORDER BY name").fetchall()
    splits = {i["id"]: services.get_split(db, i["id"]) for i in items if i["kind"] == "split"}
    available = modules.list_modules()
    adding = request.args.get("add") if item is None and request.args.get("add") in ("page", "split") else None
    placeable = [i for i in items if i["kind"] != "split"]
    # The module form shows for ?module=<name> (adding one) or when editing a module item.
    module = available.get(item["module"] if item and item["kind"] == "module" else request.args.get("module"))
    previews = {}
    for path in current_app.config["PREVIEW_DIR"].glob("*.jpg"):
        if path.stem.isdigit():
            previews[int(path.stem)] = int(path.stat().st_mtime)
    return render_template(
        "content.html", items=items, item=item, adding=adding, pages=localpages.list_pages(), previews=previews,
        has_eink=services.has_eink(db),
        plain_items=placeable, plain_names={i["id"]: i["name"] for i in placeable},
        split_names={k: [p["name"] for p in v["panes"]] for k, v in splits.items()},
        split=splits.get(item["id"]) if item else None,
        modules=available, module=module,
        hideable=[i["id"] for i in items if i["kind"] == "rotation"
                  or (i["kind"] == "module" and available.get(i["module"], {}).get("can_hide"))],
        module_config=json.loads(item["config"] or "{}") if item and item["kind"] == "module" else {},
        frigate_cameras=_frigate_cameras(item) if module and module["id"] == "frigate" else None,
        printer_choices=modules.printer_choices(json.loads(item["config"] or "{}") if item and item["kind"] == "module" else {})
        if module and any(o["type"] == "printers" for o in module["options"]) else None,
        category_choices=modules.sab_categories(json.loads(item["config"] or "{}") if item and item["kind"] == "module" else {})
        if module and any(o["type"] == "categories" for o in module["options"]) else None,
        entity_choices=modules.ha_entity_choices(json.loads(item["config"] or "{}") if item and item["kind"] == "module" else {})
        if module and any(o["type"] == "ha_pages" for o in module["options"]) else None)


def _frigate_cameras(item):
    """The cameras Frigate knows, for the picker: from the item's own address, else the Settings one."""
    stored = json.loads(item["config"] or "{}") if item and item["kind"] == "module" else {}
    return modules.frigate_cameras(stored.get("frigate") or modules.setting("frigate_url"))


@bp.post("/content/module/<module_name>")
@bp.post("/content/<int:item_id>/module/<module_name>")
def module_save(module_name, item_id=None):
    modules.save_module(get_db(), item_id, module_name, request.form.get("name"), request.form)
    return redirect(url_for("ui.content"))


@bp.get("/content")
def content():
    return _content_page()


@bp.post("/content/split")
@bp.post("/content/<int:item_id>/split")
def split_save(item_id=None):
    form = request.form
    keys = ("content_id", "col", "row", "col_span", "row_span")
    panes = [dict(zip(keys, values)) for values in zip(*(form.getlist(k) for k in keys))]
    for pane, autohide in zip(panes, form.getlist("autohide")):
        pane["autohide"] = autohide
    for pane, fallback in zip(panes, form.getlist("fallback_id")):
        pane["fallback_id"] = fallback
    db = get_db()
    content_id = services.save_split(db, item_id, form.get("name"), form.get("grid"), panes)
    services.save_eink_options(db, content_id, form)
    db.commit()
    eink.touch_content(db, content_id)
    return redirect(url_for("ui.content"))


@bp.post("/content")
def content_create():
    db = get_db()
    content_id = db.execute("INSERT INTO content_items (name, url, zoom, refresh_interval, css) VALUES (?, ?, ?, ?, ?)",
                            _content_form()).lastrowid
    services.save_eink_options(db, content_id, request.form)
    db.commit()
    return redirect(url_for("ui.content"))


@bp.get("/content/<int:item_id>")
def content_edit(item_id):
    item = get_db().execute("SELECT * FROM content_items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        abort(404)
    if item["kind"] == "rotation":      # edited by editing its playlist
        return redirect(url_for("ui.playlist", playlist_id=json.loads(item["config"])["playlist_id"]))
    return _content_page(item)


@bp.post("/content/<int:item_id>")
def content_update(item_id):
    db = get_db()
    db.execute("UPDATE content_items SET name = ?, url = ?, zoom = ?, refresh_interval = ?, css = ?"
               " WHERE id = ? AND kind = 'url'", (*_content_form(), item_id))
    services.save_eink_options(db, item_id, request.form)
    db.commit()
    eink.touch_content(db, item_id)
    return redirect(url_for("ui.content"))


@bp.post("/content/<int:item_id>/delete")
def content_delete(item_id):
    db = get_db()
    db.execute("DELETE FROM content_items WHERE id = ? AND kind != 'rotation'", (item_id,))
    db.commit()
    (current_app.config["PREVIEW_DIR"] / f"{item_id}.jpg").unlink(missing_ok=True)
    return redirect(url_for("ui.content"))


# --- playlists --------------------------------------------------------------

@bp.get("/playlists")
def playlists():
    return render_template("playlists.html", playlists=services.list_playlists(get_db()))


@bp.post("/playlists")
def playlist_create():
    db = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        raise services.ServiceError("Name is required")
    if db.execute("SELECT 1 FROM playlists WHERE name = ?", (name,)).fetchone():
        raise services.ServiceError("A playlist with that name already exists")
    cur = db.execute("INSERT INTO playlists (name) VALUES (?)", (name,))
    db.commit()
    return redirect(url_for("ui.playlist", playlist_id=cur.lastrowid))


@bp.get("/playlists/<int:playlist_id>")
def playlist(playlist_id):
    db = get_db()
    localpages.sync_content(db)
    pl = db.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
    if pl is None:
        abort(404)
    items = db.execute(
        "SELECT pi.*, c.name, c.url FROM playlist_items pi JOIN content_items c ON c.id = pi.content_id"
        " WHERE pi.playlist_id = ? ORDER BY pi.position, pi.id", (playlist_id,)).fetchall()
    content = db.execute("SELECT * FROM content_items WHERE kind != 'rotation' ORDER BY name").fetchall()
    on_eink = db.execute("SELECT 1 FROM displays d WHERE d.kind = 'eink' AND (d.id IN (SELECT display_id FROM assignments"
                         " WHERE playlist_id = :p) OR d.id IN (SELECT display_id FROM playlist_rules WHERE playlist_id = :p))",
                         {"p": playlist_id}).fetchone() is not None
    return render_template("playlist.html", playlist=pl, items=items, content=content, on_eink=on_eink)


@bp.post("/playlists/<int:playlist_id>/rename")
def playlist_rename(playlist_id):
    db = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        raise services.ServiceError("Name is required")
    if db.execute("SELECT 1 FROM playlists WHERE name = ? AND id != ?", (name, playlist_id)).fetchone():
        raise services.ServiceError("A playlist with that name already exists")
    db.execute("UPDATE playlists SET name = ? WHERE id = ?", (name, playlist_id))
    db.commit()
    return redirect(url_for("ui.playlist", playlist_id=playlist_id))


@bp.post("/playlists/<int:playlist_id>/delete")
def playlist_delete(playlist_id):
    db = get_db()
    db.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
    db.commit()
    return redirect(url_for("ui.playlists"))


@bp.post("/playlists/<int:playlist_id>/items")
def playlist_item_add(playlist_id):
    db = get_db()
    content_id = _int(request.form.get("content_id"))
    if not db.execute("SELECT 1 FROM content_items WHERE id = ? AND kind != 'rotation'", (content_id,)).fetchone():
        raise services.ServiceError("Choose a content item")
    position = db.execute("SELECT COALESCE(MAX(position), 0) + 1 AS p FROM playlist_items"
                          " WHERE playlist_id = ?", (playlist_id,)).fetchone()["p"]
    db.execute("INSERT INTO playlist_items (playlist_id, content_id, position, duration) VALUES (?, ?, ?, ?)",
               (playlist_id, content_id, position, _int(request.form.get("duration"), 30, 1)))
    db.commit()
    return redirect(url_for("ui.playlist", playlist_id=playlist_id))


@bp.post("/playlists/<int:playlist_id>/items/<int:item_id>/update")
def playlist_item_update(playlist_id, item_id):
    db = get_db()
    db.execute("UPDATE playlist_items SET duration = ? WHERE id = ? AND playlist_id = ?",
               (_int(request.form.get("duration"), 30, 1), item_id, playlist_id))
    db.commit()
    return redirect(url_for("ui.playlist", playlist_id=playlist_id))


@bp.post("/playlists/<int:playlist_id>/items/<int:item_id>/move")
def playlist_item_move(playlist_id, item_id):
    db = get_db()
    ids = [r["id"] for r in db.execute(
        "SELECT id FROM playlist_items WHERE playlist_id = ? ORDER BY position, id", (playlist_id,))]
    if item_id in ids:
        i = ids.index(item_id)
        j = i - 1 if request.form.get("dir") == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for position, pid in enumerate(ids, 1):
            db.execute("UPDATE playlist_items SET position = ? WHERE id = ?", (position, pid))
        db.commit()
    return redirect(url_for("ui.playlist", playlist_id=playlist_id))


@bp.post("/playlists/<int:playlist_id>/items/<int:item_id>/delete")
def playlist_item_delete(playlist_id, item_id):
    db = get_db()
    db.execute("DELETE FROM playlist_items WHERE id = ? AND playlist_id = ?", (item_id, playlist_id))
    db.commit()
    return redirect(url_for("ui.playlist", playlist_id=playlist_id))


# --- screen power schedules -------------------------------------------------

def _schedules_page(schedule=None):
    return render_template("schedules.html", schedules=services.list_schedules(get_db()), schedule=schedule)


@bp.get("/schedules")
def schedules():
    return _schedules_page()


@bp.get("/schedules/<int:schedule_id>")
def schedule_edit(schedule_id):
    try:
        return _schedules_page(services.get_schedule(get_db(), schedule_id))
    except services.ServiceError:
        abort(404)


@bp.post("/schedules")
@bp.post("/schedules/<int:schedule_id>")
def schedule_save(schedule_id=None):
    services.save_schedule(get_db(), schedule_id, request.form.get("name"), request.form.get("on"),
                           request.form.get("off"), request.form.getlist("days"))
    return redirect(url_for("ui.schedules"))


@bp.post("/schedules/<int:schedule_id>/delete")
def schedule_delete(schedule_id):
    services.delete_schedule(get_db(), schedule_id)
    return redirect(url_for("ui.schedules"))


# --- local pages ------------------------------------------------------------

@bp.get("/local-pages")
def pages():
    localpages.sync_content(get_db())
    # /pages/ is LAN only (auth.tunnel_allowed()), so through the tunnel the names aren't links that would 404.
    return render_template("pages.html", pages=localpages.list_pages(), via_tunnel=auth.from_tunnel())


@bp.post("/local-pages/upload")
def page_upload():
    f = request.files.get("file")
    if f is None or not f.filename:
        raise services.ServiceError("Choose a file to upload")
    stem = f.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0]
    label = request.form.get("name", "").strip()
    name = localpages.save_upload(label or stem, f.filename, f.read())
    db = get_db()
    localpages.sync_content(db)
    if label:
        # The folder name is a URL-safe version; content keeps the name as typed.
        db.execute("UPDATE content_items SET name = ? WHERE url = ? AND name = ?",
                   (label, f"/pages/{name}/", name))
        db.commit()
    flash(f"Uploaded page '{label or name}' at /pages/{name}/", "ok")
    return redirect(url_for("ui.pages"))


@bp.post("/local-pages/<name>/delete")
def page_delete(name):
    localpages.delete_upload(name)
    db = get_db()
    # Drop the auto-created content item if nothing customised it.
    db.execute("DELETE FROM content_items WHERE url = ?", (f"/pages/{name}/",))
    db.commit()
    return redirect(url_for("ui.pages"))
