"""The Flights overhead module: normalising, filtering, lookups and the data endpoint."""
import json
import urllib.error
from pathlib import Path

import pytest

from server import modules

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "adsblol_point.json").read_text())
CENTRE = (52.134, -0.990)
CFG = {"location": "52.134, -0.990", "range_km": 50, "min_alt": 0, "max_alt": 0, "hide_ground": True,
       "route": True, "photo": True, "trails": True}


@pytest.fixture(autouse=True)
def fresh_caches(monkeypatch):
    for name in ("_routes", "_photos", "_trails", "_lookup_down", "_source_down", "_cache", "_failures", "_last_failure"):
        monkeypatch.setattr(modules, name, {})


class Upstream:
    """Stands in for the network: aircraft from the fixture, routes and photos counted."""

    def __init__(self, monkeypatch, aircraft=None, routes=None, photos=None, fail=()):
        self.aircraft = FIXTURE if aircraft is None else aircraft
        self.routes = routes if routes is not None else []
        self.photos = photos or {}
        self.fail = set(fail)
        self.calls = []
        monkeypatch.setattr(modules, "_flight_get", self.get)
        monkeypatch.setattr(modules, "_flight_post", self.post)
        monkeypatch.setattr(modules, "_geocode", self.geocode)

    def geocode(self, location):
        self.calls.append(("geocode", location))
        return 52.1, -1.0, "Towcester"

    def get(self, url):
        self.calls.append(("get", url))
        for name in self.fail:
            if name in url:
                raise urllib.error.URLError("down")
        if "/v2/point/" in url or "adsb.fi/" in url:
            return json.dumps(self.aircraft).encode(), "application/json"
        hex_ = url.rsplit("/", 1)[-1]
        found = self.photos.get(hex_)
        photos = [{"thumbnail_large": {"src": f"https://t.plnspttrs.net/{hex_}.jpg"}, "link": "https://p/1",
                   "photographer": found}] if found else []
        return json.dumps({"photos": photos}).encode(), "application/json"

    def post(self, url, payload):
        self.calls.append(("post", [p["callsign"] for p in payload["planes"]]))
        if "routes" in self.fail:
            raise ValueError("empty reply")
        return self.routes

    def posted(self):
        return [c[1] for c in self.calls if c[0] == "post"]

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


def by_callsign(result):
    return {a["callsign"]: a for a in result["aircraft"]}


def test_normalising_the_live_format():
    aircraft = {a["callsign"]: a for a in (modules.normalise_aircraft(r, *CENTRE) for r in FIXTURE["ac"])}
    ein = aircraft["EIN172"]
    assert ein["type_name"] == "Airbus A-320neo" and ein["reg"] == "EI-NSG" and ein["icon"] == "jet"
    assert ein["airline"] == {"code": "EIN", "name": "Aer Lingus", "iata": "EI"}
    assert ein["alt"] == 21075 and ein["gs"] == 437 and ein["track"] == 140 and ein["vrate"] == -2304
    # adsb.lol gives the distance in nm and the direction itself: ours should agree
    raw = next(r for r in FIXTURE["ac"] if r["flight"].strip() == "EIN172")
    assert abs(ein["dist_km"] - raw["dst"] * 1.852) < 0.5 and abs(ein["bearing"] - raw["dir"]) <= 1
    assert aircraft["FJO68N"]["ground"] and aircraft["FJO68N"]["alt"] == 0
    assert aircraft["GTESJ"]["airline"] is None, "a registration is not an airline callsign"
    assert aircraft["GFRGP"]["icon"] == "heli" and aircraft["GTESJ"]["icon"] == "light"


def test_odd_aircraft():
    base = {"hex": "~abc123", "lat": 52.2, "lon": -1.0, "flight": "XYZ", "seen_pos": 1}
    assert modules.normalise_aircraft({**base, "seen_pos": 90}, *CENTRE) is None, "stale position"
    assert modules.normalise_aircraft({"hex": "abc", "seen_pos": 1}, *CENTRE) is None, "no position"
    odd = modules.normalise_aircraft(base, *CENTRE)
    assert odd["alt"] is None and odd["track"] is None and odd["type_name"] == "" and not odd["emergency"]
    assert modules.normalise_aircraft({**base, "squawk": "7700"}, *CENTRE)["emergency"]
    assert modules.normalise_aircraft({**base, "emergency": "general"}, *CENTRE)["emergency"]
    assert modules.normalise_aircraft({**base, "dbFlags": 1}, *CENTRE)["military"]


def test_filters():
    every = [modules.normalise_aircraft(r, *CENTRE) for r in FIXTURE["ac"]]
    near = modules.filter_aircraft(every, {**CFG, "range_km": 35})
    assert near and all(a["dist_km"] <= 35 for a in near)
    assert [a["dist_km"] for a in near] == sorted(a["dist_km"] for a in near), "nearest first"
    assert "FJO68N" not in {a["callsign"] for a in modules.filter_aircraft(every, CFG)}
    assert "FJO68N" in {a["callsign"] for a in modules.filter_aircraft(every, {**CFG, "hide_ground": False})}
    high = modules.filter_aircraft(every, {**CFG, "min_alt": 10000})
    assert {a["callsign"] for a in high} == {"EIN172", "EZY95GN", "NJE107P"}
    low = modules.filter_aircraft(every, {**CFG, "max_alt": 3000})
    assert low and all(a["alt"] <= 3000 for a in low)
    many = [dict(every[1], hex=f"{i:06x}") for i in range(400)]
    assert len(modules.filter_aircraft(many, CFG)) == modules.MAX_AIRCRAFT


def test_centre(monkeypatch):
    up = Upstream(monkeypatch)
    assert modules._centre({"location": " 52.134 , -0.990 "}) == (52.134, -0.99, "52.134, -0.990")
    assert up.count("geocode") == 0
    with pytest.raises(modules.ServiceError):
        modules._centre({"location": "95, 10"})
    with pytest.raises(modules.ServiceError):
        modules._centre({"location": ""})
    assert modules._centre({"location": "Towcester, UK"})[2] == "Towcester" and up.count("geocode") == 1


def test_the_sources_are_not_told_where_the_house_is(monkeypatch):
    up = Upstream(monkeypatch)
    result = modules.fetch_flights({**CFG, "place": "52.13441, -0.99012", "range_km": 40}, 1)
    asked = next(c[1] for c in up.calls if c[0] == "get" and "adsb" in c[1])
    assert asked.endswith("/lat/52.13/lon/-0.99/dist/23") and result["centre"]["lat"] == 52.134
    assert all(a["dist_km"] <= 40 for a in result["aircraft"])


def test_fallback_source(monkeypatch):
    up = Upstream(monkeypatch, fail={"adsb.fi"})
    result = modules.fetch_flights(CFG, 1)
    assert result["source"] == "adsb.lol" and result["aircraft"]
    up.fail = {"adsb.fi", "/v2/point/"}
    with pytest.raises(urllib.error.URLError):
        modules.fetch_flights(CFG, 1)


ROUTE = {"callsign": "EIN172", "plausible": 1, "_airport_codes_iata": "DUB-LHR", "_airports": [
    {"iata": "DUB", "icao": "EIDW", "name": "Dublin Airport", "location": "Dublin", "countryiso2": "IE"},
    {"iata": "LHR", "icao": "EGLL", "name": "London Heathrow Airport", "location": "London", "countryiso2": "GB"}]}


def test_routes(monkeypatch):
    implausible = {**ROUTE, "callsign": "EZY95GN", "plausible": 0}
    up = Upstream(monkeypatch, routes=[ROUTE, implausible])
    clock = [1_000_000.0]
    monkeypatch.setattr(modules.time, "time", lambda: clock[0])
    first = by_callsign(modules.fetch_flights(CFG, 1))
    assert first["EIN172"]["route"]["from"]["iata"] == "DUB" and first["EIN172"]["route"]["to"]["city"] == "London"
    assert first["EZY95GN"]["route"] is None, "an implausible route is not shown"
    asked = up.posted()[-1]
    assert "EIN172" in asked and "GTESJ" not in asked, "registrations are not looked up"
    modules.fetch_flights(CFG, 1)
    assert up.count("post") == 1, "everything was cached"
    clock[0] += modules.ROUTE_MISS_TTL + 1
    modules.fetch_flights(CFG, 1)
    assert up.count("post") == 2 and "EIN172" not in up.posted()[-1], "only misses are asked again"


def test_route_failure_does_not_fail_the_fetch(monkeypatch):
    up = Upstream(monkeypatch, fail={"routes"})
    result = modules.fetch_flights(CFG, 1)
    assert result["aircraft"] and all(a["route"] is None for a in result["aircraft"])
    modules.fetch_flights(CFG, 1)
    assert up.count("post") == 1, "backs off after a failure"
    assert not modules._routes, "a failure is not cached as 'no route'"


def test_photos(monkeypatch):
    up = Upstream(monkeypatch, photos={"4cad80": "A. Spotter"})
    first = modules.fetch_flights(CFG, 1)
    assert sum(1 for c in up.calls if "planespotters" in str(c)) == modules.PHOTOS_PER_FETCH
    for _ in range(4):
        result = modules.fetch_flights(CFG, 1)
    photos = [c for c in up.calls if "planespotters" in str(c)]
    assert len(photos) == len({c[1] for c in photos}), "misses are cached too"
    ein = by_callsign(result)["EIN172"]
    assert ein["photo"]["photographer"] == "A. Spotter" and ein["photo"]["src"].startswith("https://")
    assert first["aircraft"][0]["photo"] is None or first["aircraft"][0]["photo"]["src"]
    modules._photos.clear()
    up2 = Upstream(monkeypatch)
    modules.fetch_flights({**CFG, "photo": False, "route": False}, 1)
    assert up2.count("get") == 1 and up2.count("post") == 0, "only the aircraft list is fetched"


def test_trails(monkeypatch):
    up = Upstream(monkeypatch)
    clock = [1_000_000.0]
    monkeypatch.setattr(modules.time, "time", lambda: clock[0])
    modules.fetch_flights(CFG, 1)
    modules.fetch_flights(CFG, 1)
    assert len(by_callsign(modules.fetch_flights(CFG, 1))["EIN172"]["trail"]) == 1, "unmoved points are not repeated"
    moved = json.loads(json.dumps(FIXTURE))
    for raw in moved["ac"]:
        raw["lat"] += 0.01
    up.aircraft = moved
    assert len(by_callsign(modules.fetch_flights(CFG, 1))["EIN172"]["trail"]) == 2
    up.aircraft = {"ac": []}
    clock[0] += modules.TRAIL_FORGET + 1
    modules.fetch_flights(CFG, 1)
    assert modules._trails[1] == {}, "aircraft that have gone are forgotten"


def test_lookup_tables():
    airlines = modules._flight_table("airlines.json")
    assert airlines["RYR"][0] == "Ryanair" and airlines["SHT"][0] == "British Airways", "hand corrections win"
    assert "KNM" not in airlines, "defunct airlines are left out: their designators get reused"
    assert modules._flight_table("aircraft_types.json")["B738"][0] == "Boeing 737-800"


def test_module_item_end_to_end(server, monkeypatch):
    assert "flights" in modules.list_modules()
    server.post("/content/module/flights", name="Planes", opt_location="52.134, -0.990", opt_range_km="50",
                opt_min_alt="0", opt_max_alt="0", opt_hide_ground="on", opt_featured="cycle",
                opt_cycle_seconds="12", opt_photo="on", opt_route="on", opt_map_style="dark", opt_units="aviation")
    content_id = server.ids()["Planes"]
    assert server.client.get(f"/api/module/{content_id}/config").json["options"]["range_km"] == 50
    up = Upstream(monkeypatch)
    url = f"/api/module/{content_id}/data"
    good = server.client.get(url).json
    assert good["source"] == "adsb.fi" and good["centre"]["place"] == "52.134, -0.990" and good["aircraft"]
    assert all(a["trail"] == [] for a in good["aircraft"]), "tracks were left off"
    assert server.client.get("/pages/flights/").status_code == 200
    # both sources down: the last good result is served
    modules._cache.clear()
    up.fail = {"adsb.fi/", "/v2/point/"}
    assert server.client.get(url).json == good


def http_error(code, retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}
    import email.message
    message = email.message.Message()
    for k, v in headers.items():
        message[k] = v
    return urllib.error.HTTPError("https://example", code, "nope", message, None)


def test_sources_back_off_after_failing(monkeypatch):
    """One answers 429 with a Retry-After, the other refuses with a 403."""
    clock = [1000.0]
    monkeypatch.setattr(modules.time, "time", lambda: clock[0])
    up = Upstream(monkeypatch)
    replies = {"adsb.fi": http_error(429, 40), "adsb.lol": http_error(403)}

    def get(url):
        up.calls.append(("get", url))
        for name, error in replies.items():
            if name in url and error:
                raise error
        return json.dumps(FIXTURE).encode(), "application/json"
    monkeypatch.setattr(modules, "_flight_get", get)

    with pytest.raises(urllib.error.HTTPError):
        modules.fetch_flights(CFG, 1)
    assert up.count("get") == 2
    # Both are backing off: nothing goes upstream at all.
    clock[0] += 10
    with pytest.raises(urllib.error.URLError, match="backing off"):
        modules.fetch_flights(CFG, 1)
    assert up.count("get") == 2
    # adsb.fi's Retry-After has passed; adsb.lol is still left alone for the hour.
    replies["adsb.fi"] = None
    clock[0] += 31
    assert modules.fetch_flights(CFG, 1)["source"] == "adsb.fi"
    replies["adsb.fi"] = urllib.error.URLError("down")
    clock[0] += 100
    with pytest.raises(urllib.error.URLError):
        modules.fetch_flights(CFG, 1)
    assert not [c for c in up.calls if c[0] == "get" and "adsb.lol" in c[1] and c is not up.calls[1]]
    clock[0] += modules.SOURCE_REFUSED_BACKOFF
    replies["adsb.lol"] = None
    assert modules.fetch_flights(CFG, 1)["source"] == "adsb.lol"


def test_retry_after():
    assert modules.retry_after(http_error(429, 7)) == 7
    assert modules.retry_after(http_error(503, 99999)) == 3600
    assert modules.retry_after(http_error(429, "Wed, 21 Oct 2026 07:28:00 GMT")) is None
    assert modules.retry_after(http_error(403, 7)) is None
    assert modules.retry_after(urllib.error.URLError("down")) is None
    assert modules.source_backoff(http_error(429, 2)) == modules.SOURCE_RATE_LIMIT_MIN
    assert modules.source_backoff(http_error(403)) == modules.SOURCE_REFUSED_BACKOFF


def test_a_failing_item_is_not_fetched_on_every_poll(server, monkeypatch):
    """A page polling every few seconds used to send every poll upstream while the service was down."""
    server.post("/content/module/flights", name="Planes", opt_location="52.134, -0.990", opt_range_km="50",
                opt_min_alt="0", opt_max_alt="0", opt_featured="cycle", opt_cycle_seconds="12",
                opt_map_style="dark", opt_units="aviation")
    url = f"/api/module/{server.ids()['Planes']}/data"
    clock = [1000.0]
    monkeypatch.setattr(modules.time, "time", lambda: clock[0])
    up = Upstream(monkeypatch)
    good = server.client.get(url).json
    ttl = modules.PROVIDERS["flights"][1]

    def fetches():
        return sum(1 for c in up.calls if c[0] == "get" and ("adsb.fi/" in c[1] or "/v2/point/" in c[1]))

    up.fail = {"adsb.fi/", "/v2/point/"}
    clock[0] += ttl
    assert server.client.get(url).json == good and fetches() == 3       # 1 good, then both sources once
    def retry_at():
        return next(iter(modules._failures.values()))[1]

    waits = [retry_at() - clock[0]]
    while clock[0] + 2 < retry_at():                                     # polled every 2 seconds: old data, no fetch
        clock[0] += 2
        assert server.client.get(url).json == good
    assert fetches() == 3
    # The waits double, up to the cap, and a success starts over.
    for _ in range(6):
        clock[0] = retry_at() + modules.SOURCE_BACKOFF        # past the item's wait and the sources' own
        server.client.get(url)
        waits.append(retry_at() - clock[0])
    assert waits[:4] == [ttl, 2 * ttl, 4 * ttl, 8 * ttl] and waits[-1] == modules.FAILURE_BACKOFF_MAX
    up.fail = set()
    clock[0] = retry_at() + modules.SOURCE_BACKOFF
    assert server.client.get(url).json["source"] == "adsb.fi" and not modules._failures


def test_a_failing_item_with_no_saved_data_says_why(server, monkeypatch):
    server.post("/content/module/flights", name="Planes", opt_location="52.134, -0.990", opt_range_km="50",
                opt_min_alt="0", opt_max_alt="0", opt_featured="cycle", opt_cycle_seconds="12",
                opt_map_style="dark", opt_units="aviation")
    url = f"/api/module/{server.ids()['Planes']}/data"
    Upstream(monkeypatch, fail={"adsb.fi/", "/v2/point/"})
    first = server.client.get(url)
    second = server.client.get(url)      # inside the back-off: same answer, no fetch
    assert first.status_code == second.status_code == 502
    assert first.json == second.json and "Could not load" in first.json["error"]
