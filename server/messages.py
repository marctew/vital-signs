"""What Send puts on a screen for a while that isn't already content: a notice (a title, a line and an icon) or a photo.

A message lives on its override (the `message` column, JSON) and goes when the override does: nothing to tidy up under
Content afterwards. To an agent it's an ordinary local page, /pages/on-screen/?m=<token>, so the Pis need no change; an
e-ink display draws the same page, and a pixel clock gets it as a held notification (server/awtrix.py).

A photo is one JPEG in <data_dir>/sent, served only while an override still shows it, and deleted once none does. The
folder is left out of the backups on purpose.
"""
import json
import logging
import re
import secrets
import time

from flask import Blueprint, abort, current_app, has_app_context, render_template, request, send_from_directory

from .db import get_db

bp = Blueprint("messages", __name__)
log = logging.getLogger(__name__)

PAGE = "on-screen"                  # a page name uploads can't take (localpages.save_upload)
MAX_TITLE, MAX_TEXT = 200, 400
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{10,40}$")
ORPHAN_SECONDS = 60                 # a photo this new may still be waiting for its override

# The icons a notice can have: the name to send, the label on the Send page, its Design Uniformity glyph (screens and
# e-ink) and its 8 x 8 picture (pixel clocks, glances.ICONS).
ICONS = {
    "bell": ("Bell", "bell", "notice"),
    "info": ("Info", "info", "board"),
    "alert": ("Warning", "alert", "warn"),
    "done": ("Done", "check-circle", "ok"),
    "calendar": ("Calendar", "calendar", "calendar"),
    "clock": ("Clock", "clock", "clock"),
    "leave": ("Time to go", "route", "leave"),
    "music": ("Music", "music", "music"),
    "home": ("Home", "home", "ha"),
}


def folder(data_dir=None):
    path = (data_dir or current_app.config["VS"]["data_dir"]) / "sent"
    path.mkdir(exist_ok=True)
    return path


def notice(title=None, text=None, icon=None, image=None):
    """A notice, checked: {"title", "text", "icon", "image"}. `image` is an address for the screen to load beside the
    words, such as an album cover."""
    from .services import ServiceError
    for name, value in (("title", title), ("text", text), ("icon", icon), ("image", image)):
        if value is not None and not isinstance(value, str):
            raise ServiceError(f"{name} must be text")
    title = " ".join((title or "").split())
    text = "\n".join(line for line in (" ".join(part.split()) for part in (text or "").splitlines()) if line)
    if not title:
        title, _, text = text.partition("\n")
    if not title:
        raise ServiceError("Say something: a notice needs a title")
    if len(title) > MAX_TITLE:
        raise ServiceError(f"A title can be up to {MAX_TITLE} characters")
    if len(text) > MAX_TEXT:
        raise ServiceError(f"The text can be up to {MAX_TEXT} characters")
    icon = (icon or "").strip().lower()
    if icon and icon not in ICONS:
        raise ServiceError(f"Unknown icon {icon[:40]!r}. Use one of: {', '.join(ICONS)}")
    image = (image or "").strip()
    if image and not re.match(r"^https?://\S+$", image):
        raise ServiceError("image must be an address starting with http:// or https://")
    return {"title": title, "text": text, "icon": icon, "image": image}


def photo(filename, data):
    """Store a photo to send. Raises ServiceError if it isn't a picture."""
    from . import photos
    name = f"{secrets.token_urlsafe(12)}.jpg"
    photos.read_picture(filename, data).save(folder() / name, "JPEG", quality=86)
    return {"photo": name}


def load(raw):
    """An override's message, or None when it hasn't one."""
    try:
        message = json.loads(raw or "")
    except ValueError:
        return None
    return message if isinstance(message, dict) and (message.get("title") or message.get("photo")) else None


def label(message):
    """What to call it in a list."""
    return "Photo" if message.get("photo") else message["title"]


def new_url():
    return f"/pages/{PAGE}/?m={secrets.token_urlsafe(12)}"


def prune(db):
    """Delete the sent photos no override shows any more."""
    if not has_app_context():
        return
    keep = {(load(r["message"]) or {}).get("photo") for r in db.execute("SELECT message FROM overrides WHERE message != ''")}
    try:
        for path in folder().glob("*.jpg"):
            if path.name not in keep and time.time() - path.stat().st_mtime > ORPHAN_SECONDS:
                path.unlink(missing_ok=True)
    except OSError as e:
        log.warning("Could not tidy the sent photos: %s", e)


# --- what the displays load (LAN only and open, like every page a screen shows) -----------------

@bp.get(f"/pages/{PAGE}/")
def page():
    token = request.args.get("m", "")
    row = get_db().execute("SELECT message FROM overrides WHERE url = ? AND expires_at > ?",
                           (f"/pages/{PAGE}/?m={token}", time.time())).fetchone() if TOKEN_RE.match(token) else None
    message = load(row["message"]) if row else None
    if message is None:
        abort(404)
    glyph = ICONS[message["icon"]][1] if message.get("icon") in ICONS else None
    return (render_template("on_screen.html", message=message, glyph=glyph, eink=request.args.get("medium") == "eink"),
            200, {"Cache-Control": "no-cache"})


@bp.get(f"/pages/{PAGE}/<name>.jpg")
def picture(name):
    if not TOKEN_RE.match(name):
        abort(404)
    filename = f"{name}.jpg"
    rows = get_db().execute("SELECT message FROM overrides WHERE message != '' AND expires_at > ?", (time.time(),))
    if not any((load(r["message"]) or {}).get("photo") == filename for r in rows):
        abort(404)
    return send_from_directory(folder(), filename, max_age=3600)
