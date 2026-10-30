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
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from r10.layout import cell, find_row, header_row_for, section_region, table
from r10.matching import MatchStatus, find, snap
from r10.ocr.replay import boxes_from_json
from r10.types import Box, Region, Screen

if TYPE_CHECKING:
    from r10.engine import RunResult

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


# --- whole tables, on the real reading --------------------------------------


@pytest.fixture(scope="module")
def ndl() -> tuple[Screen, Region]:
    """The same page read by NDLOCR instead of Windows OCR."""
    payload = json.loads(
        (Path(__file__).parent / "data" / "kintai_ndl.json").read_text(encoding="utf-8")
    )
    left, top, right, bottom = payload["region"]
    return (
        Screen.of(boxes_from_json(payload["frames"][0]), source="recorded-ndl"),
        Region(left, top, right - left, bottom - top, "window:socia"),
    )


def calendar_table(screen: Screen, window: Region):
    region, _ = section_region(screen, "勤務表（当月）", region=window)
    return table(screen, in_table="日付", region=region or window)


def test_the_real_calendar_splits_into_its_columns(screen: Screen, window: Region):
    result = calendar_table(screen, window)
    assert result.ok
    assert [c.name for c in result.columns] == [
        "日付", "曜日", "状態", "出勤", "退勤", "実働", "時間外",
    ]
    assert len(result.rows) == 9


def test_unworked_days_read_as_empty_not_as_the_next_days_times(
    screen: Screen, window: Region
):
    """9/5 onwards have no times.  Those cells must not borrow from above."""
    rows = {r.cells["日付"]: r.cells for r in calendar_table(screen, window).rows}
    assert rows["9/5"]["出勤"] == ""
    assert rows["9/5"]["退勤"] == ""
    assert rows["9/1"]["出勤"] == "09:00"


def test_filtering_without_a_catalogue_would_silently_lose_a_row(
    screen: Screen, window: Region
):
    """The reason ``where`` requires ``expect``, shown on real OCR output.

    Windows OCR renders one 未処理 cell as 一几理 on this page.  Comparing the
    raw text would quietly return four rows where there are five — a wrong
    answer that looks like a right one.  The catalogue refuses that cell
    instead, and the step stops.
    """
    statuses = [r.cells["状態"] for r in calendar_table(screen, window).rows]
    naive = [s for s in statuses if s == "未処理"]
    assert len(naive) == 4  # 一几理 has been dropped without a sound

    refused = [s for s in statuses if not snap(s, STATUSES).ok]
    assert "一几理" in refused


def test_the_better_engine_reads_every_status(ndl):
    """NDLOCR gets all five, which is why it is the documented default."""
    screen, window = ndl
    rows = calendar_table(screen, window).rows
    statuses = [snap(r.cells["状態"], STATUSES) for r in rows]
    assert all(s.ok for s in statuses)
    assert [s.value for s in statuses].count("未処理") == 4


# --- the shipped element, end to end ----------------------------------------

ELEMENT = (
    Path(__file__).parent / "data" / "workspace"
    / "elements" / "socia" / "attendance" / "未処理一覧" / "element.yaml"
)


def run_element(boxes) -> "RunResult":
    from types import SimpleNamespace

    from r10.engine import Runner, load_scenario
    from r10.input import Hands
    from r10.ocr.replay import Scripted
    from r10.screen import Eyes, Frame

    eyes = Eyes(
        Scripted(lambda n: boxes),
        capturer=lambda region=None: Frame(SimpleNamespace(width=1920, height=1080), (0, 0)),
    )
    ticks = iter(range(10_000))
    runner = Runner(
        eyes,
        Hands(dry=True),  # inert hands: this element only looks
        clock=lambda: float(next(ticks)),
        sleeper=lambda _: None,
        activate_windows=False,
        now=datetime(2026, 9, 6),
    )
    # The recorded screen has no live window. A missing default window now
    # stops a run before any input (see test_existing_note's
    # test_window_selection_failure_stops_before_sending_any_input), so stand
    # in for it here; this test
    # is about reading the recorded page, not about finding the window.
    runner._do_window = lambda step: "recorded screen"
    return runner.run(load_scenario(ELEMENT))


@pytest.mark.skipif(not ELEMENT.exists(), reason="element not in this checkout")
def test_the_shipped_list_element_reads_the_real_page(ndl):
    screen, _ = ndl
    result = run_element(screen.boxes)
    assert result.ok, [o.detail for o in result.outcomes]
    assert result.outputs["未処理"] == [
        {"日付": "9/6", "状態": "未処理"},
        {"日付": "9/7", "状態": "未処理"},
        {"日付": "9/8", "状態": "未処理"},
        {"日付": "9/9", "状態": "未処理"},
    ]


@pytest.mark.skipif(not ELEMENT.exists(), reason="element not in this checkout")
def test_the_shipped_list_element_refuses_the_worse_reading(screen: Screen):
    """Windows OCR mangles the statuses here.  Four of five is not an answer."""
    result = run_element(screen.boxes)
    assert not result.ok
    assert "判定できません" in result.failed[0].detail


def test_the_whole_screen_means_the_primary_monitor():
    """**画面ぜんぶ＝メインのモニタ。** 3 枚を 1 枚に繋げて撮らない。

    繋げて撮ると、見るものも、案内文の出る場所も、判定器に渡す絵も、
    「3 枚ぶんの真ん中」を基準にしてしまう（利用者の指摘）。
    """
    from r10.screen import primary_monitor

    class Fake:
        monitors = [
            {"left": 0, "top": 0, "width": 3840, "height": 1080},  # 和
            {"left": 0, "top": 0, "width": 1920, "height": 1080, "is_primary": True},
            {"left": 1920, "top": 0, "width": 1920, "height": 1080,
             "is_primary": False},
        ]

    assert primary_monitor(Fake())["width"] == 1920


def test_the_primary_is_found_by_its_origin_when_nothing_says_so():
    from r10.screen import primary_monitor

    class Fake:  # is_primary を持たない古い mss
        monitors = [
            {"left": -1920, "top": 0, "width": 3840, "height": 1080},
            {"left": -1920, "top": 0, "width": 1920, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        ]

    assert primary_monitor(Fake())["left"] == 0


def test_one_monitor_is_still_that_monitor():
    from r10.screen import primary_monitor

    class Fake:
        monitors = [{"left": 0, "top": 0, "width": 1920, "height": 1080}]

    assert primary_monitor(Fake())["width"] == 1920
