"""Matching policy: find the button, refuse to guess the status."""

from __future__ import annotations

import pytest

from r10.matching import (
    Intent,
    MatchPolicy,
    MatchStatus,
    find,
    similarity,
    snap,
)
from r10.types import Box, Region, Screen

from fixtures import build_screen

STATUSES = ["未処理", "仮確", "本確"]


# --- snapping to a known catalogue -----------------------------------------


def test_snap_recovers_a_confused_character():
    """``本`` misread as ``木`` still resolves, because they are a known pair."""
    got = snap("木確", STATUSES)
    assert got.ok and got.value == "本確"


def test_snap_keeps_genuinely_different_statuses_apart():
    assert snap("未確", STATUSES).value != "本確"


def test_snap_refuses_when_two_candidates_are_equally_close():
    """Reading ``仮確定`` as ``本確定`` would falsely report success.

    When the distinguishing character is the one OCR lost, both candidates are
    equally plausible.  Refusing is the only safe answer.
    """
    got = snap("口確定", ["仮確定", "本確定", "未処理"])
    assert got.status is MatchStatus.AMBIGUOUS
    assert got.value is None


def test_snap_rejects_a_reading_unlike_every_candidate():
    got = snap("エラー", STATUSES)
    assert got.status is MatchStatus.NOT_FOUND


def test_snap_exact_value_wins_outright():
    for status in STATUSES:
        assert snap(status, STATUSES).value == status


# --- length-scaled thresholds ----------------------------------------------


def test_short_text_requires_an_exact_match_when_read():
    """Two characters cannot be trusted to open-vocabulary OCR."""
    read = MatchPolicy.for_intent(Intent.READ)
    assert read.min_score("本確") == 1.0
    locate = MatchPolicy.for_intent(Intent.LOCATE)
    assert locate.min_score("日次計算") < locate.min_score("状態")


def test_similarity_penalises_unrelated_substitutions_more_than_confusions():
    assert similarity("木確", "本確") > similarity("未確", "本確")


# --- finding on screen ------------------------------------------------------


def test_find_locates_a_button_despite_ocr_noise():
    """One wrong character in a four-character label is still findable."""
    screen = Screen.of([Box("日次計筫", 100, 100, 90, 20)], width=800, height=600)
    assert find(screen, "日次計算").ok


def test_find_gives_up_on_heavily_corrupted_text():
    """Two errors in four characters is not a match — report it, do not click."""
    screen = Screen.of([Box("日次言十算", 100, 100, 90, 20)], width=800, height=600)
    assert not find(screen, "日次計算").ok


def test_find_refuses_between_two_similarly_named_buttons():
    """``日次計算1`` and ``日次計算2`` are equally good matches for ``日次計算``."""
    screen = Screen.of(
        [Box("日次計算1", 100, 100, 90, 20), Box("日次計算2", 100, 140, 90, 20)],
        width=800,
        height=600,
    )
    got = find(screen, "日次計算")
    assert got.status is MatchStatus.AMBIGUOUS


def test_a_clearly_better_match_still_wins():
    screen = Screen.of(
        [Box("日次計算", 100, 100, 80, 20), Box("日次集計", 100, 140, 80, 20)],
        width=800,
        height=600,
    )
    got = find(screen, "日次計算")
    assert got.ok and got.box is not None and got.box.text == "日次計算"


def test_repeated_text_needs_an_occurrence():
    screen = Screen.of(
        [Box("承認", 100, 100, 40, 20), Box("承認", 100, 300, 40, 20)],
        width=800,
        height=600,
    )
    assert find(screen, "承認").status is MatchStatus.MULTIPLE
    picked = find(screen, "承認", occurrence=2)
    assert picked.ok and picked.box is not None and picked.box.y == 300


def test_region_scoping_removes_the_duplicate():
    screen = Screen.of(
        [Box("承認", 100, 100, 40, 20), Box("承認", 100, 300, 40, 20)],
        width=800,
        height=600,
    )
    got = find(screen, "承認", region=Region(0, 200, 800, 400, "lower"))
    assert got.ok and got.box is not None and got.box.y == 300


def test_exact_match_beats_a_substring_hit():
    """``9/5`` as a whole cell must win over ``9/5`` inside ``2026/9/5``."""
    screen = Screen.of(
        [Box("2026/9/5", 100, 60, 90, 20), Box("9/5", 100, 100, 40, 20)],
        width=800,
        height=600,
    )
    got = find(screen, "9/5")
    assert got.ok and got.box is not None and got.box.text == "9/5"


def test_alternatives_let_one_format_win():
    screen = Screen.of([Box("09/05", 100, 100, 60, 20)], width=800, height=600)
    assert find(screen, ["9/5", "09/05"]).ok


def test_failure_carries_candidates_for_the_author():
    screen = build_screen()
    got = find(screen, "日次計算")
    assert not got.ok
    assert got.near_misses(), "the error message must be able to suggest alternatives"


@pytest.mark.parametrize("needle", ["状態", "日付", "実働"])
def test_headers_resolve_unambiguously_in_the_fixture(needle):
    assert find(build_screen(), needle).ok
