"""場所を探す — 画面を 4 つに割って選ばせ、繰り返す（D-059）。

判定器は台本、画面は作った絵、OCR も台本。見ているのは仕組み:

    区画が重なっていて、境目のボタンがどれかに丸ごと入ること
    選ばれた区画に降りていき、ボタンくらいの大きさで止まること
    迷った段で止まり、当てずっぽうを重ねないこと
    絞った区画の中の文字で、押す場所を確かめること
    手順（point:）として書け、確かでなければ押さないこと
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from r10.judge import Judge
from r10.judge import Scripted as ScriptedJudge
from r10.judge.locate import (NAMES, NOWHERE, Box, Found, grid, locate, quarters,
                              snap, words_in)
from r10.ocr.replay import Scripted as ScriptedOcr
from r10.types import Box as TextBox

SCREEN = Image.new("RGB", (1920, 1080), "white")


class Toward:
    """「押すべきもの」がある点に向かって、正しい区画を選ぶ判定器。

    区画は重なっているので、点を含む区画のうち、その点が真ん中に近いほうを選ぶ。
    """

    def __init__(self, x: int, y: int, *, unsure_at: int = -1):
        self.x, self.y = x, y
        self.unsure_at = unsure_at
        self.calls = 0
        self.backend = ScriptedJudge()
        self.calibrate = False

    def choose(self, question, choices, *, images=(), kind="", **_kw):
        from types import SimpleNamespace

        depth = self.calls
        self.calls += 1
        assert images and images[0][:4] == b"\x89PNG"  # 絵を見せていること
        cells = self._cells[depth]
        inside = [i for i, c in enumerate(cells)
                  if c.x <= self.x < c.right and c.y <= self.y < c.bottom]
        best = min(inside, key=lambda i: abs(cells[i].center[0] - self.x)
                   + abs(cells[i].center[1] - self.y))
        margin = 0.2 if depth == self.unsure_at else 5.0
        return SimpleNamespace(choice=NAMES[best], margin=margin, scores={}, ask=False)

    def watch(self):
        self._cells = []
        return lambda step: None


def run(target_x, target_y, **kw):
    judge = Toward(target_x, target_y, **kw)
    cells: list = []
    original = locate.__globals__["quarters"]

    def spy(region, *a, **k):
        out = original(region, *a, **k)
        cells.append(out)
        return out

    locate.__globals__["quarters"] = spy
    judge._cells = cells
    try:
        return judge, locate(judge, SCREEN, "「保存」ボタン")
    finally:
        locate.__globals__["quarters"] = original


def test_quarters_overlap_so_a_button_on_the_line_fits_in_one():
    cells = quarters(Box(0, 0, 1000, 600))
    button = Box(480, 280, 40, 40)  # 真ん中の十字にまたがる
    assert any(c.x <= button.x and button.right <= c.right and c.y <= button.y
               and button.bottom <= c.bottom for c in cells)
    assert cells[0].x == 0 and cells[3].right == 1000 and cells[3].bottom == 600


def test_it_walks_down_to_about_the_size_of_a_button():
    judge, found = run(1600, 800)
    assert found.box is not None and found.sure
    assert found.box.x <= 1600 < found.box.right and found.box.y <= 800 < found.box.bottom
    assert found.box.w < 2 * 56 * 2  # ボタンくらいまで絞れた
    assert len(found.steps) == judge.calls >= 4


def test_it_stops_where_it_hesitates_instead_of_guessing_deeper():
    judge, found = run(1600, 800, unsure_at=2)
    assert not found.sure and "3 段目で迷いました" in found.stopped
    assert judge.calls == 3
    # 迷った段の手前の区画（まだ点を含む）を返す
    assert found.box.x <= 1600 < found.box.right


def test_nowhere_is_an_answer_on_the_first_step():
    class Nowhere:
        backend = ScriptedJudge()
        calibrate = False

        def choose(self, question, choices, **_kw):
            from types import SimpleNamespace
            assert NOWHERE in choices
            return SimpleNamespace(choice=NOWHERE, margin=5.0, scores={}, ask=False)

    found = locate(Nowhere(), SCREEN, "存在しないボタン")
    assert found.point is None and "どの区画にも無い" in found.stopped


def test_the_picture_is_the_region_enlarged_with_a_cross():
    shown = grid(SCREEN, Box(0, 0, 1920, 1080))
    assert max(shown.size) == 1280
    assert shown.getpixel((shown.width // 2, 300))[:3] == (255, 0, 255)  # 縦の線


def test_words_are_taken_from_the_description():
    assert words_in("「保存」ボタン") == ["保存"]
    assert words_in("青い『送信』ボタン") == ["送信"]
    assert words_in("キャンセルボタン") == ["キャンセル"]
    assert words_in("左の一覧のいちばん上にある、まだ開いていない項目") == []


def test_the_text_inside_the_region_fixes_the_point():
    found = Found(Box(1500, 740, 200, 120))
    ocr = ScriptedOcr(lambda _n: [TextBox("保存", 90, 40, 40, 20)])
    snapped = snap(found, SCREEN, "「保存」ボタン", ocr)
    assert snapped.snapped == "保存" and snapped.sure
    area = Box(1500, 740, 200, 120).grown(1.6, Box(0, 0, 1920, 1080))
    assert snapped.point == (area.x + 110, area.y + 50)


def test_a_word_seen_twice_on_the_screen_is_not_trusted_alone():
    """区画の中に無く、画面に 2 つあるなら、どちらかは決めない。"""
    found = Found(Box(0, 0, 200, 120), stopped="1 段目で迷いました")
    ocr = ScriptedOcr(lambda n: [] if n == 1 else
                      [TextBox("保存", 900, 40, 40, 20), TextBox("保存", 1500, 800, 40, 20)])
    snapped = snap(found, SCREEN, "「保存」ボタン", ocr)
    assert snapped.exact is None and not snapped.sure


# --- 手順として（point:） ------------------------------------------------------


def test_point_is_a_step_that_presses_what_it_found(tmp_path: Path):
    from tests.test_judge_steps import build, write

    from r10.engine import load_scenario, validate

    path = write(tmp_path, """
name: a.b
title: 探して押す
steps:
  - say: 保存を押す
    point: 「保存」ボタン
""")
    scenario = load_scenario(path)
    assert not [d for d in validate(scenario) if d.severity == "error"]

    class Right:
        backend = ScriptedJudge()
        calibrate = False

        def choose(self, question, choices, **_kw):
            from types import SimpleNamespace
            return SimpleNamespace(choice=NAMES[3], margin=5.0, scores={}, ask=False)

    # 1 回目は絞った区画を読む（区画の中の座標）。2 回目は画面全体。
    crop_then_whole = [[TextBox("保存", 10, 12, 30, 14)], [TextBox("保存", 600, 380, 30, 14)]]
    runner, hands = build(lambda n: crop_then_whole[min(n, 2) - 1], judge=Right())
    outcome = runner.run(scenario, {})
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    kind, (x, y, _clicks) = hands.actions[0]
    assert kind == "click"
    # 絞った区画（右下）の中の文字の箱の真ん中。区画を少し広げて読むので、
    # その読んだ範囲の左上からの位置で決まる。
    assert 320 <= x <= 640 and 200 <= y <= 400


def test_an_unsure_point_is_not_pressed(tmp_path: Path):
    from tests.test_judge_steps import build, write

    from r10.engine import load_scenario

    path = write(tmp_path, "name: a.b\ntitle: t\nsteps:\n  - point: 左上の丸いアイコン\n")

    class Unsure:
        backend = ScriptedJudge()
        calibrate = False

        def choose(self, question, choices, **_kw):
            from types import SimpleNamespace
            return SimpleNamespace(choice=NAMES[0], margin=0.1, scores={}, ask=False)

    runner, hands = build(lambda _n: [], judge=Unsure())
    outcome = runner.run(load_scenario(path), {})
    assert not outcome.ok and outcome.failed[0].reason == "not_found"
    assert hands.actions == []


def test_a_point_without_a_description_is_caught_before_running(tmp_path: Path):
    from tests.test_judge_steps import write

    from r10.engine import load_scenario, validate

    scenario = load_scenario(write(tmp_path, "name: a.b\ntitle: t\nsteps:\n  - point: ''\n"))
    assert [d for d in validate(scenario) if d.severity == "error"]


def test_the_judge_is_used_without_calibration():
    """校正は絵の無い問いで偏りを測る。区画選びには合わない（実測）。"""
    seen = []

    class Recording(ScriptedJudge):
        def score(self, ask, labels):
            seen.append(ask.text)
            return {label: (5.0 if i == 0 else 0.0) for i, label in enumerate(labels)}

    judge = Judge(Recording(), passes=1, calibrate=True)
    locate(judge, SCREEN, "「保存」ボタン", max_depth=1)
    assert seen and not any("（情報なし）" in text for text in seen)
