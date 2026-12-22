"""A page whose server accepts no connection or never replies: Page.navigate gets no answer."""
import pytest

from agent import player
from agent.cdp import CDPDead
from agent.config import Config, Output
from agent.outputs import Geometry


class HangingCDP:
    """Chromium is healthy, but navigating to a URL in `hanging` gets no reply."""

    def __init__(self):
        self.closed = False
        self.hanging = {"https://off.example"}
        self.targets, self.queue, self.visible, self.navigated = 0, [], None, []
        self.closed_targets = []

    def send(self, method, params=None, session=None, timeout=None):
        if method == "Target.createTarget":
            self.targets += 1
            return {"targetId": f"t{self.targets}"}
        if method == "Target.attachToTarget":
            return {"sessionId": "s-" + params["targetId"]}
        if method == "Target.activateTarget":
            self.visible = params["targetId"]
        if method == "Target.closeTarget":
            self.closed_targets.append(params["targetId"])
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "f-" + session}}}
        if method == "Page.navigate":
            self.navigated.append(params["url"])
            if params["url"] in self.hanging:
                raise CDPDead("Page.navigate timed out")
            return {"frameId": "f-" + session}
        return {}

    def events(self):
        queued, self.queue = self.queue, []
        return queued


def item(name):
    return {"id": 1, "content_id": 7, "name": name, "url": f"https://{name}.example", "duration": 30}


@pytest.fixture
def display():
    cfg = Config(server_url="http://x", token="t", hostname="h", outputs=[])
    p = player.Player(cfg, Output("HDMI-A-1", "rig", 9222), Geometry(0, 0, 1024, 600), api=None)
    p.cdp = HangingCDP()
    p.idle_target = p.active = "idle"
    return p


def show(p, *names, override=None, now=0):
    p.set_state({"display_zoom": 1, "transition": "none", "items": [item(n) for n in names],
                 "scheduled": [], "override": override})
    p._apply_state(now)


def test_an_unanswered_page_is_reported_and_tried_again(display):
    show(display, "off")
    assert display.active == "idle"
    assert [e["name"] for e in display._build_status()["errors"]] == ["off"]
    display.cdp.hanging.clear()
    display._tick_refresh(player.RETRY_SECONDS + 1)
    display._tick_rotation(player.RETRY_SECONDS + 1)
    assert display._build_status()["current"]["name"] == "off"


def test_an_unanswered_page_does_not_hold_up_the_rest_of_the_playlist(display):
    show(display, "off", "on")
    assert display._build_status()["current"]["name"] == "on"


def test_an_unanswered_page_does_not_block_an_override(display):
    show(display, "off", override={"id": 5, "url": "https://now.example", "remaining_s": 60})
    assert display._build_status()["current"] == {"override": True, "url": "https://now.example"}


def test_a_page_that_answers_late_is_shown_without_waiting_for_the_retry(display):
    show(display, "off")
    tab = next(iter(display.tabs.values()))
    display.cdp.queue = [
        ("Network.responseReceived", {"type": "Document", "frameId": "f-" + tab.session,
                                      "response": {"status": 200}}, tab.session),
        ("Page.loadEventFired", {}, tab.session)]
    display._drain_events(12)
    display._tick_rotation(12)
    assert tab.status == "ok" and display.active == tab.target_id


def test_a_lost_browser_is_still_treated_as_lost(display):
    display.cdp.closed = True
    with pytest.raises(CDPDead):
        show(display, "off")


def test_an_update_interrupted_by_a_timeout_is_applied_again(display, monkeypatch):
    """Whatever Chromium call times out while applying a new state, the state must not be dropped."""
    attempts = []

    def reconcile(now):
        attempts.append(now)
        if len(attempts) == 1:
            raise CDPDead("Target.createTarget timed out")
        display.stop()

    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(player.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(display, "_ensure_browser", lambda: None)
    monkeypatch.setattr(display, "_browser_responds", lambda: True)
    monkeypatch.setattr(display, "_teardown", lambda: None)
    for name in ("_tick_power", "_tick_screenshot", "_tick_health"):
        monkeypatch.setattr(display, name, lambda now: None)
    monkeypatch.setattr(display, "_reconcile", reconcile)
    ticks = []
    monkeypatch.setattr(display._halt, "wait", lambda s: ticks.append(s) or (len(ticks) > 20 and display.stop()))
    display.run()
    assert len(attempts) == 2


def test_a_tab_that_could_not_be_set_up_is_closed(display):
    send = display.cdp.send

    def no_network(method, params=None, session=None, timeout=None):
        if method == "Network.enable":
            raise CDPDead("Network.enable timed out")
        return send(method, params, session, timeout)

    display.cdp.send = no_network
    with pytest.raises(CDPDead):
        show(display, "on")
    assert display.cdp.closed_targets == ["t1"], "each retry would otherwise leave a stray tab behind"
