"""画像で指す。動かない合成画面の上で、座標と拒否のしかたを確かめる。"""

from __future__ import annotations

from pathlib import Path

import pytest

from r10.matching import MatchStatus
from r10.template import (
    DOUBT,
    MIN_SCORE,
    describe_many,
    describe_miss,
    find_image,
    find_part,
    has_detail,
    parts_in,
)


def canvas(*, twice: bool = False):
    """ボタンとチェックボックスのある、素朴な画面。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (800, 600), (240, 240, 245))
    draw = ImageDraw.Draw(image)

    def button(x: int, y: int) -> None:
        draw.rectangle((x, y, x + 80, y + 30), fill=(30, 110, 220))
        draw.text((x + 12, y + 8), "OK", fill=(255, 255, 255))

    button(300, 200)
    if twice:
        button(300, 400)

    draw.ellipse((100, 450, 130, 480), outline=(20, 20, 20), width=3)
    draw.line((105, 465, 115, 475), fill=(20, 120, 20), width=3)
    draw.line((115, 475, 128, 453), fill=(20, 120, 20), width=3)
    return image


def block(size=(60, 30), colour=(200, 200, 200)):
    from PIL import Image

    return Image.new("RGB", size, colour)


# --- 見つける ---------------------------------------------------------------


def test_it_finds_the_button_where_it_actually_is():
    screen = canvas()
    got = find_image(screen, screen.crop((300, 200, 381, 231)))
    assert got.ok
    assert got.peak.box == (300, 200, 381, 231)
    assert got.peak.centre == (340, 215)
    assert got.best == pytest.approx(1.0, abs=0.001)


def test_the_click_lands_in_the_middle_of_the_picture():
    """押す位置は絵の中心。撮る人はそれを前提に構図を取る。"""
    screen = canvas()
    got = find_image(screen, screen.crop((100, 450, 131, 481)))
    assert got.peak.centre == (115, 465)


def test_something_that_is_not_there_is_not_guessed_at():
    from PIL import Image, ImageDraw

    absent = Image.new("RGB", (40, 20), (255, 255, 255))
    ImageDraw.Draw(absent).line((0, 0, 39, 19), fill=(0, 0, 0), width=2)
    got = find_image(canvas(), absent)
    assert got.status is MatchStatus.NOT_FOUND
    assert got.peak is None


def test_a_template_bigger_than_the_screen_is_not_found():
    assert find_image(canvas(), block((900, 700))).status is MatchStatus.NOT_FOUND


# --- 断る -------------------------------------------------------------------


def test_a_picture_with_no_pattern_is_refused():
    """真っ白な四角は画面じゅうと一致する。押させてはいけない。

    正規化相関は分散で割るので、模様の無い絵は 1.00 で当たる。実測で
    単色ブロックが画面の隅に当たった。数える前に断る。
    """
    assert find_image(canvas(), block()).status is MatchStatus.FEATURELESS


def test_detail_is_measured_on_the_picture_itself():
    import numpy as np

    assert not has_detail(np.asarray(block()))
    assert has_detail(np.asarray(canvas().crop((300, 200, 381, 231))))


def test_the_same_button_twice_stops_instead_of_choosing():
    screen = canvas(twice=True)
    got = find_image(screen, screen.crop((300, 200, 381, 231)))
    assert got.status is MatchStatus.MULTIPLE
    assert len(got.peaks) == 2


def test_one_button_is_counted_once_not_six_times():
    """相関の山は広い。潰し方が甘いと、1 つの当たりを何度も数える。

    半分だけ潰していたときは実測で「6 個あります」と嘘をついた。
    """
    screen = canvas()
    got = find_image(screen, screen.crop((300, 200, 381, 231)))
    assert len(got.peaks) == 1


def test_occurrence_counts_from_the_top():
    screen = canvas(twice=True)
    part = screen.crop((300, 200, 381, 231))
    first = find_image(screen, part, occurrence=1)
    second = find_image(screen, part, occurrence=2)
    assert first.ok and first.peak.box[1] == 200
    assert second.ok and second.peak.box[1] == 400


def test_asking_for_a_third_when_there_are_two_is_not_found():
    screen = canvas(twice=True)
    got = find_image(screen, screen.crop((300, 200, 381, 231)), occurrence=3)
    assert got.status is MatchStatus.NOT_FOUND


# --- 外したときに何を言うか -------------------------------------------------


def test_a_near_miss_blames_how_it_looks_not_what_it_is():
    """0.88 と 0.20 では次にやることが違う。得点を必ず出す。"""
    from r10.template import ImageMatch

    near = ImageMatch(MatchStatus.NOT_FOUND, best=(MIN_SCORE + DOUBT) / 2)
    text = describe_miss("確定ボタン", near, None)
    assert "拡大率" in text and "確定ボタン" in text
    assert f"{near.best:.2f}" in text


def test_a_far_miss_says_it_is_a_different_picture():
    from r10.template import ImageMatch

    far = ImageMatch(MatchStatus.NOT_FOUND, best=0.2)
    assert "かなり違います" in describe_miss("確定ボタン", far, None)


def test_the_miss_lists_what_the_folder_does_hold(tmp_path: Path):
    from r10.template import ImageMatch

    block().save(tmp_path / "確定.png")
    block().save(tmp_path / "取消.png")
    text = describe_miss("けってい", ImageMatch(MatchStatus.NOT_FOUND), tmp_path)
    assert "確定" in text and "取消" in text


def test_finding_many_names_where_they_are():
    screen = canvas(twice=True)
    got = find_image(screen, screen.crop((300, 200, 381, 231)))
    text = describe_many("OK", got)
    assert "2 個" in text and "occurrence" in text


# --- 部品を引く -------------------------------------------------------------


def test_a_part_is_found_by_its_file_name(tmp_path: Path):
    block().save(tmp_path / "パスワード候補.png")
    assert find_part(tmp_path, "パスワード候補").name == "パスワード候補.png"


def test_a_part_in_the_parent_folder_is_not_visible(tmp_path: Path):
    """上へ遡らない。「呼べるのは直下だけ」と同じ理由。"""
    block().save(tmp_path / "上にある.png")
    child = tmp_path / "子"
    child.mkdir()
    assert find_part(child, "上にある") is None


def test_no_folder_means_no_part():
    assert find_part(None, "なんでも") is None


def test_parts_are_listed_in_name_order(tmp_path: Path):
    for name in ("う", "あ", "い"):
        block().save(tmp_path / f"{name}.png")
    (tmp_path / "memo.txt").write_text("画像ではない", encoding="utf-8")
    assert [p.stem for p in parts_in(tmp_path)] == ["あ", "い", "う"]
