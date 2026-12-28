"""Glances: what a module looks like on a pixel clock (docs/specs/awtrix.md).

A glance turns a module item's data (or, for modules without a data provider, its options) into one or more
AWTRIX app pages: dicts of the firmware's app fields, normally `text`, `icon` and `color`. None means "nothing to
show", which removes the app from the clock until there is. Glances are pure functions of what they are given,
so they are tested without a device.

Icons are drawn here as 8 x 8 pixel art and sent inline as base64 JPEG, which the firmware accepts in `icon`
(PNG and GIF are ignored: docs/on-device-verification.md), so nothing has to be uploaded to the clock first.
"""
import base64
import io
import re
from datetime import date, datetime
from functools import lru_cache

from PIL import Image

# Named colours, so no glance writes hex itself. Tuned for the TC001's LEDs.
COLOURS = {"text": "#FFFFFF", "dim": "#808080", "ok": "#34D399", "warn": "#FFA000", "bad": "#FF3030",
           "info": "#38BDF8", "accent": "#2DD4BF"}

# --- icons -----------------------------------------------------------------------
# One character per pixel: "." is off, other letters are looked up in INKS.
INKS = {"y": (255, 200, 0), "o": (255, 130, 0), "w": (230, 230, 230), "g": (140, 140, 150), "d": (70, 70, 80),
        "b": (40, 130, 255), "c": (120, 200, 255), "r": (255, 40, 40), "G": (40, 200, 90), "k": (25, 25, 25),
        "p": (170, 90, 255), "t": (45, 212, 191), "n": (150, 90, 40)}

ICONS = {
    "sun": ["...y....", ".y.y..y.", "..yyyy..", "yyyyyyy.", "..yyyy..", ".y.yy.y.", "...y....", "........"],
    "moon": ["..www...", ".www....", "www.....", "www.....", "www.....", ".www..w.", "..wwww..", "........"],
    "partly": [".y......", "yyy.....", ".y.ww...", "..wwww..", ".wwwwww.", "wwwwwwww", "........", "........"],
    "cloud": ["........", "...ww...", "..wwww..", ".wwwwww.", "wwwwwwww", "wwwwwwww", "........", "........"],
    "rain": ["...gg...", "..gggg..", ".gggggg.", "gggggggg", "........", ".b..b..b", "b..b..b.", "........"],
    "snow": ["...gg...", "..gggg..", ".gggggg.", "gggggggg", "........", ".w..w..w", "..w..w..", "w..w..w."],
    "fog": ["........", "gggggg..", "........", "..gggggg", "........", "gggggg..", "........", "..gggggg"],
    "storm": ["...dd...", "..dddd..", ".dddddd.", "dddddddd", "...yy...", "..yy....", "...yy...", "..y....."],
    "bin": [".gggggg.", "gggggggg", ".g.g.g..", ".g.g.g..", ".g.g.g..", ".g.g.g..", ".gggggg.", "........"],
    "calendar": ["r.r..r.r", "rrrrrrrr", "wwwwwwww", "wkwkwkww", "wwwwwwww", "wkwkwkww", "wwwwwwww", "........"],
    "notice": ["...yy...", "..yyyy..", "..yyyy..", "..yyyy..", ".yyyyyy.", "yyyyyyyy", "...yy...", "........"],
    "board": ["tttttttt", "t......t", "t.tttt.t", "t......t", "t.ttt..t", "t......t", "tttttttt", "........"],
    "clock": ["..wwww..", ".w....w.", "w..t...w", "w..t...w", "w..ttt.w", "w......w", ".w....w.", "..wwww.."],
    "leave": ["...yy...", "...yy...", "..yyyy..", ".y.yy.y.", "...yy...", "..y..y..", ".y....y.", "........"],
    "music": ["..tttttt", "..t....t", "..t....t", "..t....t", ".tt...tt", "ttt..ttt", "tt...tt.", "........"],
    "ha": ["...t....", "..ttt...", ".ttttt..", "ttttttt.", ".t...t..", ".t.t.t..", ".ttttt..", "........"],
    "bolt": ["....y...", "...yy...", "..yy....", ".yyyyy..", "...yy...", "..yy....", "..y.....", "........"],
    "ok": ["........", "......G.", ".....GG.", "G...GG..", "GG.GG...", ".GGG....", "..G.....", "........"],
    "warn": ["...oo...", "...oo...", "..o..o..", "..o..o..", ".o.oo.o.", ".o....o.", "o..oo..o", "oooooooo"],
}
# The bin icon is tinted by the bin's name, when the name says a colour.
BIN_COLOURS = {"black": (90, 90, 100), "grey": (150, 150, 160), "gray": (150, 150, 160), "green": (40, 200, 90),
               "blue": (40, 130, 255), "brown": (150, 90, 40), "purple": (170, 90, 255), "red": (255, 40, 40),
               "yellow": (255, 200, 0), "orange": (255, 130, 0)}


@lru_cache(maxsize=128)
def icon(name, tint=None):
    """An icon as the base64 JPEG string the firmware takes in `icon`. `tint` recolours its grey pixels."""
    rows = ICONS[name]
    image = Image.new("RGB", (8, 8))
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch != ".":
                image.putpixel((x, y), tint if (tint and ch == "g") else INKS[ch])
    out = io.BytesIO()
    image.save(out, "JPEG", quality=100, subsampling=0)    # no chroma subsampling: 8 x 8 needs every pixel
    return base64.b64encode(out.getvalue()).decode()


def page(text, icon_name=None, colour="text", tint=None, **extra):
    body = {"text": str(text), "color": COLOURS.get(colour, colour)}
    if icon_name:
        body["icon"] = icon(icon_name, tint)
    body.update(extra)
    return body


def _number(value, decimals=0):
    if value is None:
        return "–"
    rounded = round(float(value), decimals)
    return f"{rounded:.{decimals}f}" if decimals else str(int(round(rounded)))


# --- weather ---------------------------------------------------------------------

def weather_icon(code, is_day=True):
    """The icon for a WMO weather code, as Open-Meteo gives it."""
    if code in (0, 1):
        return "sun" if is_day else "moon"
    if code == 2:
        return "partly" if is_day else "cloud"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "storm"
    return "rain"


def weather(data, cfg, now):
    current = (data or {}).get("current")
    if not current:
        return None
    pages = [page(f"{_number(current.get('temperature'))}°", weather_icon(current.get("code"), current.get("is_day", True)))]
    daily = (data.get("daily") or [])[:1]
    if daily:
        today = daily[0]
        text = f"{_number(today.get('min'))}/{_number(today.get('max'))}°"
        if today.get("rain"):
            text += f" {today['rain']}%"
        pages.append(page(text, weather_icon(today.get("code")), "dim" if not today.get("rain") else "info"))
    return pages


# --- bins ------------------------------------------------------------------------

SHORT_DAYS = {"Today": "Today", "Tomorrow": "Tmrw"}


def bins(data, cfg, now):
    days = (data or {}).get("days") or []
    if not days:
        return None
    first = days[0]
    names = first.get("bins") or []
    tint = next((rgb for n in names for word, rgb in BIN_COLOURS.items() if word in n.lower()), None)
    label = first.get("label", "")
    when = SHORT_DAYS.get(label, label[:3] if first.get("days_away", 9) < 7 else label)
    pages = [page(when, "bin", "warn" if first.get("soon") else "text", tint=tint)]
    if len(names) > 1 or not tint:
        pages[0]["text"] = f"{when} {', '.join(names)}"
    return pages


# --- countdown (no provider: its events are in the item's options) ------------------

_EVENT_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}:\d{2}))?$")


def parse_events(lines):
    events = []
    for line in lines or []:
        name, _, when = str(line).rpartition("|")
        match = _EVENT_DATE.match(when.strip())
        if not match or not name.strip():
            continue
        try:
            at = datetime.fromisoformat(f"{match.group(1)} {match.group(2) or '00:00'}")
        except ValueError:
            continue
        events.append((at, name.strip()))
    return sorted(events)


def countdown(data, cfg, now):
    when = datetime.fromtimestamp(now)
    upcoming = [(at, name) for at, name in parse_events(cfg.get("events")) if at > when]
    if not upcoming:
        return None
    at, name = upcoming[0]
    days = (at.date() - when.date()).days
    if days >= 1:
        left = f"{days}d"
    else:
        hours = int((at - when).total_seconds() // 3600)
        left = f"{hours}h" if hours >= 1 else "now"
    return [page(f"{name} {left}", "calendar", "accent" if days < 7 else "text")]


# --- notice (no provider) --------------------------------------------------------

def _day(text):
    try:
        return date.fromisoformat(str(text).strip()) if str(text or "").strip() else None
    except ValueError:
        return None


def notice(data, cfg, now):
    today = datetime.fromtimestamp(now).date()
    start, end = _day(cfg.get("from")), _day(cfg.get("until"))
    if (start and today < start) or (end and today > end):
        return None
    lines = [str(t).strip() for t in (cfg.get("text") or []) if str(t).strip()]
    heading = str(cfg.get("heading") or "").strip()
    text = " · ".join(([heading] if heading else []) + lines)
    return [page(text, "notice")] if text else None


# --- board (pushed by Home Assistant or n8n) ------------------------------------------

BOARD_COLOURS = {"ok": "ok", "warn": "warn", "bad": "bad"}


def board(data, cfg, now):
    payload = (data or {}).get("payload")
    if not payload:
        return None
    colour = BOARD_COLOURS.get(payload.get("status"), "text")
    pages = []
    if payload.get("value") or payload.get("title"):
        bits = [payload.get("title"), payload.get("value"), payload.get("label")]
        pages.append(page(" ".join(b for b in bits if b), "board", colour))
    if payload.get("text"):
        pages.append(page(payload["text"], None if pages else "board", colour))
    for item in (payload.get("items") or [])[:4]:
        bits = [item.get("label"), item.get("value")]
        pages.append(page(" ".join(b for b in bits if b), None, BOARD_COLOURS.get(item.get("status"), "text")))
    return pages or None


# --- Home Assistant sensors ----------------------------------------------------------

def tile_level(tile):
    """'', 'warn' or 'bad' for a number against the tile's limits, as the page works it out."""
    value, warn, bad = tile.get("value"), tile.get("warn"), tile.get("bad")
    if value is None or (warn is None and bad is None):
        return ""
    if warn is not None and bad is not None and bad < warn:
        return "bad" if value <= bad else "warn" if value <= warn else ""
    if bad is not None and value >= bad:
        return "bad"
    if warn is not None and value >= warn:
        return "warn"
    return ""


def ha_sensors(data, cfg, now):
    pages = []
    for p in (data or {}).get("pages") or []:
        for tile in p.get("tiles") or []:
            if tile.get("kind") == "number":
                decimals = tile.get("decimals")
                value = _number(tile["value"], int(decimals) if isinstance(decimals, (int, float)) else 1
                                if abs(tile["value"]) < 10 and tile["value"] != int(tile["value"]) else 0)
                text = f"{tile.get('label', '')} {value}{tile.get('unit', '')}".strip()
                colour = {"warn": "warn", "bad": "bad"}.get(tile_level(tile), "text")
            elif tile.get("kind") == "state":
                text, colour = f"{tile.get('label', '')} {tile.get('text', '')}".strip(), "ok" if tile.get("on") else "dim"
            else:
                text, colour = f"{tile.get('label', '')} {tile.get('text', '')}".strip(), "dim"
            pages.append(page(text, "ha" if not pages else None, colour))
    return pages[:8] or None


# --- the table ----------------------------------------------------------------------

GLANCES = {"weather": weather, "bins": bins, "countdown": countdown, "notice": notice, "board": board,
           "ha-sensors": ha_sensors}
# Modules the clock shows itself: in a playlist they are skipped, with this reason on the display page.
NATIVE = {"clock": "The clock's own Time app shows the time"}
