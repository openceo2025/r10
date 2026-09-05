"""OCR post-processing: run merging, gap filling, coordinate scaling.

These are the pieces that turn one engine's quirks into the box list the rest
of r10 expects, so they are tested independently of any engine being installed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from r10.ocr.base import merge_runs, scale_boxes
from r10.ocr.replay import Recorder, Replay, boxes_from_json, boxes_to_json
from r10.ocr.windows_ocr import fill_gaps
from r10.types import Box


def chars(text: str, x: int, y: int, step: int = 16, h: int = 16) -> list[Box]:
    """Windows OCR's shape for Japanese: one box per character."""
    return [Box(c, x + i * step, y, step - 1, h) for i, c in enumerate(text)]


def test_characters_become_words():
    """``find(screen, "日次計算")`` cannot match boxes holding a single 日."""
    merged = merge_runs(chars("日次計算", 100, 50))
    assert [b.text for b in merged] == ["日次計算"]


def test_a_wide_gap_keeps_two_cells_apart():
    boxes = chars("日次計算", 100, 50) + chars("月次確定", 300, 50)
    assert [b.text for b in merge_runs(boxes)] == ["日次計算", "月次確定"]


def test_rows_are_kept_separate():
    boxes = chars("本確", 100, 50) + chars("未処理", 100, 90)
    assert sorted(b.text for b in merge_runs(boxes)) == ["未処理", "本確"]


def test_merged_box_spans_its_characters():
    merged = merge_runs(chars("日次計算", 100, 50))[0]
    assert merged.x == 100
    assert merged.x1 >= 100 + 3 * 16


def test_scale_boxes_maps_back_to_source_pixels():
    scaled = scale_boxes([Box("a", 200, 100, 40, 20)], 2.0)
    assert (scaled[0].x, scaled[0].y, scaled[0].w) == (100, 50, 20)


def test_fill_gaps_adds_only_what_was_missing():
    """Two passes read the same glyph a pixel apart; only new pixels are kept."""
    primary = chars("対象日", 40, 100)
    second = chars("対象日", 41, 101) + chars("日次計算", 300, 100)
    filled = fill_gaps(primary, second)
    assert [b.text for b in merge_runs(filled)] == ["対象日", "日次計算"]


def test_fill_gaps_prevents_the_doubling_that_broke_reads():
    """Without centre containment this produced 対対象象日."""
    filled = fill_gaps(chars("対象日", 40, 100), chars("対象日", 42, 100))
    assert merge_runs(filled)[0].text == "対象日"


def test_replay_repeats_its_last_frame():
    engine = Replay([[Box("a", 0, 0, 10, 10)], [Box("b", 0, 0, 10, 10)]])
    assert engine.read()[0].text == "a"
    assert engine.read()[0].text == "b"
    assert engine.read()[0].text == "b"


def test_replay_round_trips_through_json(tmp_path: Path):
    boxes = chars("本確", 10, 20)
    path = tmp_path / "frames.json"
    path.write_text(
        json.dumps({"frames": [boxes_to_json(boxes)]}, ensure_ascii=False),
        encoding="utf-8",
    )
    engine = Replay.from_file(path)
    assert [b.text for b in engine.read()] == ["本", "確"]
    assert boxes_from_json(boxes_to_json(boxes)) == boxes


def test_recorder_passes_through_and_saves(tmp_path: Path):
    inner = Replay([chars("本確", 10, 20)])
    recorder = Recorder(inner, tmp_path / "out.json")
    assert [b.text for b in recorder.read(None)] == ["本", "確"]
    saved = json.loads(recorder.save().read_text(encoding="utf-8"))
    assert saved["frames"][0][0]["text"] == "本"


@pytest.mark.parametrize("engine_name", ["windows", "rapid"])
def test_every_engine_reports_availability_without_raising(engine_name):
    from r10 import ocr as ocr_module

    info = {e.name: e for e in ocr_module.available_engines()}[engine_name]
    assert isinstance(info.usable, bool)
    assert info.detail
