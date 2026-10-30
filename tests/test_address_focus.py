"""An asynchronous browser focus change must settle before the next copy."""
from types import SimpleNamespace

from r10.input import Hands


def test_address_focus_is_ready_before_copy(monkeypatch):
    state = {"elapsed": 0.0, "pending": False, "address": False}

    def hotkey(*parts):
        if parts == ("ctrl", "l"):
            state["pending"] = True

    def sleep(seconds):
        state["elapsed"] += seconds
        if state["pending"] and state["elapsed"] >= 0.2:
            state["address"] = True

    monkeypatch.setattr("r10.input._gui", lambda: SimpleNamespace(hotkey=hotkey))
    monkeypatch.setattr("r10.input.time.sleep", sleep)
    hands = Hands()
    hands.key("ctrl+l")
    assert state["address"], "a following copy would read the page, not its URL"
