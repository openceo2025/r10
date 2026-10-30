"""OCR splitting and same-tab recovery, with no real desktop input."""
import json
from pathlib import Path

import pytest

from r10.engine import load_scenario, validate
from r10.types import Box
from tests.test_judge_steps import build, write

CHECK = Path(__file__).resolve().parents[1] / "tools/note-check-existing.yaml"
ACCOUNT_URL = "https://note.com/settings/account"
DRAFT_URL = "https://editor.note.com/notes/n5a679c2af292/edit/"
TITLE = "マンホールの蓋は、なぜ丸い？"
BODY = "雨上がりの道を歩く。\n答え\n穴に落ちない形だから。"
SETTINGS = [Box("ポイ", 538, 462, 28, 18), Box("ン", 571, 462, 12, 18),
            Box("ト管理", 589, 462, 44, 18),
            Box("お支払先", 538, 528, 62, 18), Box("お支払先", 540, 546, 62, 18),
            Box("joyous_fenne1522", 787, 419, 124, 18)]
EDITOR = [Box("下書き保存", 1700, 100, 100, 20),
          Box("マンホ-ルの蓋は", 600, 220, 240, 40),
          Box("雨上がりの道", 600, 320, 140, 20)]


def test_split_settings_marker_is_resolved_without_relaxing_matching(tmp_path):
    # A lost or separated primary marker must not be necessary if the other
    # measured settings marker is available. A page with neither still stops.
    for screen, expected in [(SETTINGS[3:], True), (SETTINGS, True), (EDITOR, False)]:
        runner, hands = build(lambda _: screen)
        scenario = write(tmp_path, "name: settings\nsteps:\n  - wait:\n      text: "
                         + json.dumps(["ポイント管理", "お支払先"], ensure_ascii=False)
                         + "\n      occurrence: 1\n    timeout: 1\n")
        result = runner.run(load_scenario(scenario))
        assert result.ok is expected
        assert not hands.actions


def run_check(monkeypatch, *, copied=None, screen=None):
    runner, hands = build(lambda _: screen if screen is not None else SETTINGS + EDITOR)
    # Window selection is outside this unit test; the actual scenario retains it.
    monkeypatch.setattr(runner, "_do_window", lambda _: "selected test window")
    values = iter(copied or [ACCOUNT_URL, DRAFT_URL, TITLE, BODY])
    original_copy = hands.copy_all

    def copy(*args, **kwargs):
        hands.clipboard = next(values)
        return original_copy(*args, **kwargs)

    monkeypatch.setattr(hands, "copy_all", copy)
    result = runner.run(load_scenario(CHECK), {
        "ウィンドウ": "アカウント設定｜note（ノート） - Google Chrome",
        "ハンドル": "joyous_fennel522", "下書きのURL": DRAFT_URL,
        "題名": TITLE, "本文の形": BODY,
        "題名の目印": "マンホ-ルの蓋は", "本文の目印": "雨上がりの道",
    })
    return result, hands


def test_recovery_checks_url_account_title_and_body_in_the_same_tab(monkeypatch):
    scenario = load_scenario(CHECK)
    assert not [d for d in validate(scenario) if d.severity == "error"]
    assert scenario.options["window"]
    assert not any(s.verb in {"browser", "close_tab", "paste_html", "confirm"} for s in scenario.steps)
    assert [s.argument for s in scenario.steps if s.verb == "paste"] == ["${input.下書きのURL}"]
    result, hands = run_check(monkeypatch)
    assert result.ok, [o.detail for o in result.failed]
    assert ("key", "ctrl+t") not in hands.actions
    assert hands.actions.count(("paste", DRAFT_URL)) == 1
    assert len([a for a in hands.actions if a[0] == "copy"]) == 4


@pytest.mark.parametrize("index,wrong", [
    (0, "https://example.com/settings/account"),
    (1, "https://editor.note.com/notes/n3230b3162c76/edit/"),
    (2, TITLE + "。"),
    (3, BODY.replace("形", "型")),
])
def test_a_different_url_title_or_body_stops(monkeypatch, index, wrong):
    copied = [ACCOUNT_URL, DRAFT_URL, TITLE, BODY]
    copied[index] = wrong
    result, hands = run_check(monkeypatch, copied=copied)
    assert not result.ok and result.failed[0].reason == "verify_failed"
    assert len([a for a in hands.actions if a[0] == "copy"]) == index + 1
    if index == 0:
        assert not any(a[0] == "paste" for a in hands.actions)


def test_another_account_stops_before_opening_the_draft(monkeypatch):
    screen = [b for b in SETTINGS if b.text != "joyous_fenne1522"] + EDITOR
    screen.append(Box("joyous_fennel523", 787, 419, 124, 18))
    result, hands = run_check(monkeypatch, screen=screen)
    assert not result.ok and result.failed[0].reason == "wrong_account"
    assert not any(a[0] == "paste" for a in hands.actions)
