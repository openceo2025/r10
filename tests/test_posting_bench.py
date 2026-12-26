"""毎日の投稿の画面で、押す場所を当てる力を比べる（D-095）。

本物のモデルも OCR も使わない。問題がそろっているか、数え方と表が正しいかを見る。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from r10 import clickbench as cb
from r10 import loadsets as L
from r10.engine import flatten, load_scenario
from r10.judge.backend import Scripted
from r10.loop.brain import Brain
from r10.types import Box

ROOT = Path(__file__).resolve().parents[1]


def items():
    return cb.load(cb.POSTING)[0]


def test_the_posting_set_is_complete_and_on_screen():
    found = items()
    assert len(found) == 66 and len({i.key for i in found}) == 66
    assert sum(1 for i in found if i.text) == 28
    for item in found:
        x1, y1, x2, y2 = item.box
        assert 0 <= x1 < x2 <= cb.W and 0 <= y1 < y2 <= cb.H, item.key
    for path in {i.image for i in found}:
        assert Image.open(path).size == (cb.W, cb.H)


def test_the_posting_set_is_never_mixed_into_the_standard_one():
    """標準の数字は、前に測ったモデルとそのまま比べられるまま。"""
    assert {i.set for i in cb.load("all")[0]} <= {cb.STANDARD, cb.REAL}
    assert len(cb.load(cb.STANDARD)[0]) == 135


def test_the_questions_are_worded_like_the_real_posting_steps():
    """投稿の手順が文字か絵で押す所は、本番でモデルに渡すのと同じ言葉で問題に入っている。"""
    from r10.aim import wording

    asked = {i.say: i.text for i in items()}
    for name in ("note/公開する", "note/見出し画像つきで公開する"):
        for step in flatten(load_scenario(ROOT / "elements" / name / "element.yaml")):
            if step.verb not in ("click", "image"):
                continue
            want = wording(step.verb, step.argument, step.say)
            assert want in asked, (name, step.say, want)
            if step.verb == "click":
                text = step.argument["text"] if isinstance(step.argument, dict) else step.argument
                assert asked[want] == text


class Reads:
    """決まった文字の箱を返す OCR。"""

    name = "scripted"

    def __init__(self, boxes):
        self.boxes = boxes

    def read(self, _image, **_kw):
        return list(self.boxes)


def test_todays_way_finds_text_like_the_posting_steps_do():
    page = Image.new("RGB", (cb.W, cb.H), "white")
    pointer = cb.TextPointer(Reads([Box("公開に進む", 1700, 20, 100, 24)]))
    assert pointer.find(page, "公開に進む").point == (1750, 32)
    assert pointer.find(page, "投稿する") is None  # 無ければ押さない
    twice = cb.TextPointer(Reads([Box("保存", 100, 20, 40, 20), Box("保存", 100, 220, 40, 20)]))
    assert twice.find(page, "保存") is None  # 2 つあれば、決めずに止まる
    assert twice.find(page, "保存", occurrence=2).point == (120, 230)


class Whole:
    """聞かれた画面の、正解の真ん中をピクセルで言うモデル。``miss`` 番ごとに外す。"""

    def __init__(self, found, miss=0):
        self.answers = []
        for n, item in enumerate(found, 1):
            x1, y1, x2, y2 = item.box
            x, y = ((x1 + x2) // 2, (y1 + y2) // 2) if not miss or n % miss else (3, 3)
            self.answers.append(f'{{"x": {x}, "y": {y}}}')


@pytest.fixture
def measured(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    from dataclasses import replace

    loadset = replace(L.find("inkling2-mini"), check=False)

    def go(ls=loadset, miss=0, **kw):
        words = ['{"x": 1, "y": 1}'] + Whole(items(), miss).answers  # 1 つ目は慣らし
        return cb.measure(ls, brain=Brain(Scripted(words=words)), which=cb.POSTING,
                          log=lambda _m: None, **kw)

    return go


def test_a_posting_run_lands_on_the_scoreboard(measured):
    folder = measured()
    rows = cb.scoreboard()
    assert [r["id"] for r in rows] == ["inkling2-mini"]
    score = rows[0]["sets"][cb.POSTING]
    assert (score["hits"], score["n"], score["wrong"], score["missing"]) == (66, 66, 0, 0)
    assert (score["text_hits"], score["text_n"]) == (28, 28)
    assert score["folder"] == folder.name and "posting" in folder.name
    page = cb.write_scoreboard().read_text(encoding="utf-8")
    assert "Inkling 2 Mini" in page and "66/66" in page and "28/28" in page
    text = (cb.RUNS / "scoreboard.txt").read_text(encoding="utf-8")
    assert "66/66（100%）" in text and "文字の所だけなら 28/28" in text


def test_wrong_presses_and_not_found_are_counted_apart(measured):
    measured(miss=6)  # 66 問のうち 11 問で、何も無い所を指す
    score = cb.scoreboard()[0]["sets"][cb.POSTING]
    assert (score["hits"], score["wrong"], score["missing"]) == (55, 11, 0)


def test_a_partial_run_does_not_make_the_scoreboard(measured):
    measured(quick_only=True)
    assert cb.scoreboard() == []
    assert "まだ" in cb.scoreboard_text()


def test_todays_way_is_measured_on_the_same_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    brain = object.__new__(cb._OcrBrain)
    brain.engine, brain.backend, brain.writes = Reads([]), brain, True
    cb.measure(cb.ocr_loadset(), brain=brain, which=cb.POSTING, log=lambda _m: None)
    score = cb.scoreboard()[0]["sets"][cb.POSTING]
    # 文字で探すものだけを測り、絵で探す 38 か所は測らなかったと残す
    assert (score["n"], score["hits"], score["missing"], score["wrong"]) == (28, 0, 28, 0)
    meta = cb.runs()[0][1]["meta"]
    assert meta["skipped_points"] == 38 and meta["command"] == []


def test_the_time_to_point_is_kept_apart_from_the_check(tmp_path, monkeypatch):
    """確かめ（赤い丸の 2 択）は別に数える。場所を言う速さどうしを比べられるように。"""
    from dataclasses import replace

    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    words = ['{"x": 1, "y": 1}'] + Whole(items()).answers
    backend = Scripted(words=words)
    folder = cb.measure(replace(L.find("inkling2-mini"), check=True), brain=Brain(backend), which=cb.POSTING,
                        log=lambda _m: None)
    record = cb._records(folder)[0]
    assert record["sure"] is not None and record["find_sec"] <= record["sec"]
