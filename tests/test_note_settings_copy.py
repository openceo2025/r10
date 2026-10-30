"""Copied account fields are exact, scoped to the real settings URL twice."""
import pytest

from r10.engine import Step
from r10.types import Box
from tests.test_judge_steps import build

URL = "https://note.com/settings/account"


@pytest.mark.parametrize("before,body,after,expected", [
    (URL, "クリエイター名\nにっち\nnote ID\njoyous_fennel522\n変更", URL, True),
    (URL, "note ID\nother\n紹介 joyous_fennel522", URL, False),
    (URL, "note ID\njoyous_fennel522extra\n", URL, False),
    (URL, "note ID\njoyous_fennel522\nnote ID\nother\n", URL, False),
    ("https://note.com/someone/n/article", "note ID\njoyous_fennel522\n", URL, False),
    (URL, "note ID\njoyous_fennel522\n", "https://note.com/other", False),
])
def test_note_settings_copy_is_bound_to_exact_field_and_url(monkeypatch, before, body, after, expected):
    runner, hands = build(lambda _: [Box("クリエイター名", 100, 100, 150, 25)])
    copied = iter([before, body, after])
    monkeypatch.setattr(hands, "copy_all", lambda **_: next(copied))
    assert runner._verify_note_settings_id("joyous_fennel522", Step("verify_account", {}, {}, 1)) is expected
    assert not any(action in {"paste", "type"} for action, _ in hands.actions)
