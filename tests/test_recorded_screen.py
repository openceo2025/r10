"""Regression tests against a real OCR reading of the practice system.

``tests/data/kintai_before.json`` is what Windows OCR actually returned for the
attendance page rendered in Edge at 200% zoom — noise, split cells, misread
characters and all.  These tests are the bridge between the synthetic fixtures
(which model the geometry) and the live run (which needs a screen): they keep
the resolver honest against real output on any machine, with no OCR installed.

Re-record with::

    python tools/open_fixture.py --page kintai.html --zoom 5
    python tools/record_screen.py
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from r10.layout import cell, find_row, header_row_for
from r10.matching import MatchStatus, find, snap
from r10.ocr.replay import boxes_from_json
from r10.types import Box, Region, Screen

DATA = Path(__file__).parent / "data" / "kintai_before.json"
STATUSES = ["未処理", "仮確", "本確"]


@pytest.fixture(scope="module")
def screen() -> Screen:
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    return Screen.of(boxes_from_json(payload["frames"][0]), source="recorded")


@pytest.fixture(scope="module")
def window(screen: Screen) -> Region:
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    left, top, right, bottom = payload["region"]
    return Region(left, top, right - left, bottom - top, "window:socia")


def test_the_recording_is_not_empty(screen: Screen):
    assert len(screen.boxes) > 60


@pytest.mark.parametrize("label", ["対象日", "日次計算", "月次確定", "状態", "日付", "実働"])
def test_labels_and_buttons_resolve(screen: Screen, window: Region, label: str):
    """Buttons only survive because OCR runs in bands (see windows_ocr)."""
    assert find(screen, label, region=window).ok


def test_heading_split_across_boxes_still_matches(screen: Screen, window: Region):
    """``勤務表（当月）`` comes back as 「勤務表」 and 「(当月)」 on one line."""
    got = find(screen, "勤務表（当月）", region=window)
    assert got.ok


def after_typing(screen: Screen) -> Screen:
    """The same screen once 9/5 has been typed into the 対象日 field.

    The recording is of a freshly opened page, so the field is empty.  Adding
    the value the scenario types reproduces the state the run is actually in
    when it reads the row.
    """
    label = find(screen, "対象日").box
    assert label is not None
    typed = Box("9/5", label.x1 + 60, label.y, 40, label.h)
    return Screen.of([*screen.boxes, typed], source="recorded+typed")


def test_a_bare_date_anchor_collides_with_the_input_field(screen: Screen, window: Region):
    """Refusing here is what forced ``in_row`` to accept a column."""
    row, hit = find_row(after_typing(screen), "9/5", region=window)
    assert hit.status is MatchStatus.MULTIPLE


def test_a_column_pinned_date_anchor_resolves(screen: Screen, window: Region):
    row, hit = find_row(after_typing(screen), "9/5", region=window, column="日付")
    assert hit.ok and row is not None
    assert "土" in row.text


def test_reading_the_status_survives_the_typed_date(screen: Screen, window: Region):
    got = cell(
        after_typing(screen), in_row="9/5", column="状態", region=window, row_column="日付"
    )
    assert got.ok
    assert snap(got.text, STATUSES).value in STATUSES


def test_reads_the_status_of_todays_row(screen: Screen, window: Region):
    got = cell(screen, in_row="9/5", column="状態", region=window, row_column="日付")
    assert got.ok
    assert snap(got.text, STATUSES).value in STATUSES


def test_column_header_row_is_found_above_the_data(screen: Screen, window: Region):
    row, _ = find_row(screen, "9/5", region=window, column="日付")
    assert row is not None
    header, hit = header_row_for(screen, "状態", above=row, region=window)
    assert header is not None and hit.ok


def test_border_noise_still_snaps_to_a_catalogue_value(screen: Screen, window: Region):
    """Cell borders enter the reading as a stray stroke: ``-本石寉`` for ``本確``.

    Whatever the row happens to hold, a catalogue read either resolves to a
    real value or refuses — it never invents one.
    """
    for day in ("9/1", "9/2"):
        got = cell(screen, in_row=day, column="状態", region=window, row_column="日付")
        if not got.ok or not got.text:
            continue
        outcome = snap(got.text, STATUSES)
        assert outcome.value in STATUSES or outcome.status in (
            MatchStatus.NOT_FOUND,
            MatchStatus.AMBIGUOUS,
        )
