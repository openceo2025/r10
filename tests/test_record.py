"""やってみせる — 人の操作を手順にする。

見ているのは 1 点。**押した瞬間の画面で名前が決まること。** 押したあとの
画面で名前を引くと、次の画面の文字が付いてしまい、走らせるとそこを押す。

文字で名前を付けられない場所は絵にする。絵にできない場所（模様が無い）は、
勝手に座標を書かずに ``confirm:`` にして人へ返す。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw

from r10.agent.record import CROP_H, CROP_W, Draft, Moment, Recorder
from r10.ocr.replay import Scripted
from r10.screen import Eyes, Frame
from r10.types import Box


def painted(*, blank: bool = False):
    """押す場所の絵。模様が要るので、実際に描く。"""
    image = Image.new("RGB", (800, 600), "white")
    if not blank:
        draw = ImageDraw.Draw(image)
        draw.rectangle((320, 260, 420, 300), outline="black", width=2)
        draw.line((330, 270, 410, 290), fill="black", width=3)
        draw.ellipse((340, 265, 360, 295), outline="black", width=2)
    return Frame(image, (0, 0))


def recorder(boxes) -> Recorder:
    return Recorder(Eyes(Scripted(lambda _n: boxes)))


BUTTON = [Box("日次計算", 300, 150, 80, 24), Box("対象日", 30, 150, 60, 20)]


# --- 押した場所の名前 ---------------------------------------------------------


def test_a_click_on_text_becomes_that_text(tmp_path: Path):
    rec = recorder(BUTTON)
    rec.add(Moment("click", 1.0, 330, 160, frame=painted()))
    draft = rec.draft()
    assert draft.steps == [{"say": "「日次計算」を押す", "click": "日次計算"}]
    assert draft.pictures == {}


def test_the_name_comes_from_the_box_under_the_point_not_the_nearest(tmp_path: Path):
    """空欄を押したとき、隣のラベルの名前を付けない。

    近さで選ぶと ``対象日`` が付き、走らせるとラベルのほうを押す。
    """
    rec = recorder(BUTTON)
    rec.add(Moment("click", 1.0, 150, 158, frame=painted()))  # ラベルの右の空欄
    draft = rec.draft()
    assert "click" not in draft.steps[0]


def test_a_click_with_no_text_becomes_a_picture(tmp_path: Path):
    rec = recorder(BUTTON)
    rec.add(Moment("click", 1.0, 370, 280, frame=painted()))
    draft = rec.draft()
    assert draft.steps == [{"say": "部品1 を押す", "image": "部品1"}]
    assert set(draft.pictures) == {"部品1"}
    assert draft.pictures["部品1"].startswith(b"\x89PNG")
    assert draft.unnamed == 1


def test_a_featureless_spot_is_handed_back_to_the_person(tmp_path: Path):
    """模様の無い絵は画面じゅうと一致する。撮っても押せない（D-030）。"""
    rec = recorder([])
    rec.add(Moment("click", 1.0, 400, 300, frame=painted(blank=True)))
    draft = rec.draft()
    assert "confirm" in draft.steps[0]
    assert draft.pictures == {}


def test_the_picture_is_cut_around_the_point(tmp_path: Path):
    rec = recorder([])
    rec.add(Moment("click", 1.0, 370, 280, frame=painted()))
    png = rec.draft().pictures["部品1"]
    import io

    with Image.open(io.BytesIO(png)) as opened:
        assert opened.size == (CROP_W, CROP_H)


def test_pictures_are_written_next_to_the_element(tmp_path: Path):
    rec = recorder([])
    rec.add(Moment("click", 1.0, 370, 280, frame=painted()))
    written = rec.draft().save(tmp_path)
    assert [p.name for p in written] == ["部品1.png"]
    assert (tmp_path / "部品1.png").exists()


# --- 打った文字 ---------------------------------------------------------------


def test_letters_typed_together_become_one_step():
    rec = recorder([])
    for index, char in enumerate("9/5"):
        rec.add(Moment("text", 1.0 + index * 0.1, text=char))
    assert rec.draft().steps == [{"say": "「9/5」と打つ", "type": "9/5"}]


def test_a_long_pause_splits_what_was_typed():
    rec = recorder([])
    rec.add(Moment("text", 1.0, text="a"))
    rec.add(Moment("text", 9.0, text="b"))
    assert [s["type"] for s in rec.draft().steps] == ["a", "b"]


def test_a_key_press_splits_it_too_and_stays_a_key():
    rec = recorder([])
    rec.add(Moment("text", 1.0, text="a"))
    rec.add(Moment("key", 1.2, key="ctrl+t"))
    rec.add(Moment("text", 1.4, text="b"))
    steps = rec.draft().steps
    assert steps[0]["type"] == "a"
    assert steps[1] == {"say": "ctrl+t を押す", "key": "ctrl+t"}
    assert steps[2]["type"] == "b"


# --- できあがり ---------------------------------------------------------------


def test_the_window_comes_first_when_it_was_noted():
    rec = recorder(BUTTON)
    rec.add(Moment("window", 0.5, text="Socia - Chrome"))
    rec.add(Moment("click", 1.0, 330, 160, frame=painted()))
    steps = rec.draft().steps
    assert steps[0]["window"] == {"title": "Socia - Chrome"}


def test_the_draft_is_a_real_element_that_the_engine_accepts(tmp_path: Path):
    """録れたものが、そのまま r10 の検査を通ること（値の埋めは人の仕事）。"""
    from r10.engine import load_scenario, validate

    rec = recorder(BUTTON)
    rec.add(Moment("click", 1.0, 330, 160, frame=painted()))
    rec.add(Moment("text", 1.2, text="9/5"))
    draft = rec.draft()
    path = tmp_path / "element.yaml"
    path.write_text(draft.yaml("socia.録った", "録った手順"), encoding="utf-8")
    problems = [str(d) for d in validate(load_scenario(path))
                if d.severity == "error"]
    assert problems == [], problems


def test_the_draft_leaves_a_place_for_the_result():
    """**何も返さない自動化は Capability になれない**（SPEC.md §1）。

    下書きにも読み取りの枠を置いておく。人はそこを埋めるだけで済む。
    """
    text = Draft().yaml("a.b", "題")
    assert "outputs" in text and "状態" in text
    assert "read" in text


def test_the_draft_names_the_ocr_it_was_recorded_with():
    assert "windows" in Draft().yaml("a.b", "題")


def test_r10s_own_windows_and_the_circle_are_not_recorded():
    """録り始めは管理画面が前にいる。録り終わりに丸を押す。どちらも手順ではない。"""
    from r10.agent.record import Moment, Recorder

    recorder = Recorder(SimpleNamespace(ocr=None),
                        own_window=lambda title: title == "r10",
                        own_point=lambda x, y: x > 1800 and y < 60)
    for moment in (Moment("window", 0.0, text="r10"),
                   Moment("key", 0.1, key="ctrl+t"),          # r10 の窓の中
                   Moment("window", 0.2, text="Socia - Chrome"),
                   Moment("key", 0.3, key="enter"),
                   Moment("click", 0.4, x=1850, y=30)):       # 丸を押して止めた
        recorder.add(moment)
    steps = recorder.draft().steps
    assert steps == [{"say": "Socia - Chrome を前面に出す",
                      "window": {"title": "Socia - Chrome"}},
                     {"say": "enter を押す", "key": "enter"}]
