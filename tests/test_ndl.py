"""NDLOCR-Lite: the adapter, and the resolver against its line-level output.

Windows OCR returns one box per character; NDLOCR returns one box per line.
The layout code has to work with both, so the recorded NDL reading is exercised
the same way the Windows one is.

``tests/data/kintai_ndl.json`` is a real reading of the practice attendance
page. Re-record with::

    python tools/open_fixture.py --page kintai.html --zoom 5
    python tools/record_screen.py --ocr ndl --out tests/data/kintai_ndl.json
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from r10.layout import cell, find_row
from r10.matching import MatchStatus, find, snap
from r10.ocr.ndl import NdlOcr, find_install
from r10.ocr.replay import boxes_from_json
from r10.types import Region, Screen

DATA = Path(__file__).parent / "data" / "kintai_ndl.json"
STATUSES = ["未処理", "仮確", "本確"]


@pytest.fixture(scope="module")
def payload() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def screen(payload: dict) -> Screen:
    return Screen.of(boxes_from_json(payload["frames"][0]), source="ndl")


@pytest.fixture(scope="module")
def window(payload: dict) -> Region:
    left, top, right, bottom = payload["region"]
    return Region(left, top, right - left, bottom - top, "window:socia")


# --- the adapter, without needing it installed ------------------------------


def test_availability_is_reported_not_raised():
    usable, detail = NdlOcr().available()
    assert isinstance(usable, bool)
    assert detail
    if not usable:
        assert "R10_NDLOCR_DIR" in detail or "モデル" in detail or "onnxruntime" in detail


def test_a_wrong_install_path_is_explained(tmp_path: Path):
    usable, detail = NdlOcr(install=tmp_path).available()
    assert not usable and "見つかりません" in detail


@pytest.mark.skipif(find_install() is None, reason="NDLOCR-Lite が未インストール")
def test_the_real_engine_loads_and_reads_nothing_from_a_blank_image():
    from PIL import Image

    boxes = NdlOcr().read(Image.new("RGB", (400, 200), "white"))
    assert boxes == []


# --- the resolver against line-level boxes ----------------------------------


def test_lines_not_characters(screen: Screen):
    """NDL hands back whole labels, so no run merging is needed."""
    assert any(b.text == "日次計算" for b in screen.boxes)
    assert not any(len(b.text) == 1 and b.text in "日次計算" for b in screen.boxes)


@pytest.mark.parametrize(
    "label", ["対象日", "日次計算", "月次確定", "やり直し", "日付", "状態", "実働"]
)
def test_labels_and_buttons_resolve(screen: Screen, window: Region, label: str):
    assert find(screen, label, region=window).ok


def test_the_split_heading_is_one_box_here(screen: Screen, window: Region):
    """Windows OCR splits 勤務表（当月）in two; NDL keeps it whole."""
    assert find(screen, "勤務表（当月）", region=window).ok


def test_a_dated_row_resolves_when_pinned_to_its_column(screen: Screen, window: Region):
    row, hit = find_row(screen, ["9/1", "09/01"], region=window, column="日付")
    assert hit.ok and row is not None


def test_reads_a_status_cell(screen: Screen, window: Region):
    got = cell(screen, in_row="9/1", column="状態", region=window, row_column="日付")
    assert got.ok
    assert snap(got.text, STATUSES).value in STATUSES


def test_worked_time_reads_as_a_duration(screen: Screen, window: Region):
    from r10.normalize import to_minutes

    got = cell(screen, in_row="9/1", column="実働", region=window, row_column="日付")
    assert got.ok
    assert to_minutes(got.text) is not None, got.text


def test_an_absent_row_is_still_refused(screen: Screen, window: Region):
    got = cell(screen, in_row="12/25", column="状態", region=window, row_column="日付")
    assert got.status in (MatchStatus.NOT_FOUND, MatchStatus.AMBIGUOUS)
