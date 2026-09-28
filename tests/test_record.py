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
    assert draft.clean_steps() == [{"say": "部品1 を押す", "image": "部品1"}]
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


def test_a_recording_is_born_as_a_draft_with_nothing_left_to_fill_in():
    """録ったものは**下書き**で生まれる。「ここに書いてください」を残さない（D-066）。

    前は最後に「（ここに画面の文字を書いてください）」を読む手順を必ず足して
    いた。見直しの窓にはそこを書く場所が無く、録ったスキルは最後の手順で
    必ず止まる形のまま木に入った。
    """
    import yaml

    from r10 import readiness

    text = Draft(steps=[{"say": "押す", "click": "保存"}]).yaml("a.b", "題")
    data = yaml.safe_load(text)
    assert data["status"] == readiness.DRAFT
    assert not readiness.unfilled_in(text)
    assert [step.get("click") for step in data["steps"]] == ["保存"]


def test_the_finished_text_is_waited_for_and_returned(tmp_path: Path):
    """見直しで「終わったとき出る文字」を書けば、それを待って「状態」として返す。

    値を返す Capability になる（SPEC.md §1）。書かなければ Action-only element
    （値を返さず、最後まで通れば完了、D-070）。
    """
    import yaml

    from r10.engine import load_scenario, validate

    text = Draft(steps=[{"say": "押す", "click": "保存"}], done="保存しました").yaml("a.b", "題")
    data = yaml.safe_load(text)
    assert "状態" in data["outputs"]
    assert data["steps"][-2] == {"say": "終わったことを確かめる", "wait": "保存しました"}
    assert "read" in data["steps"][-1]
    file = tmp_path / "element.yaml"
    file.write_text(text, encoding="utf-8")
    assert not [d for d in validate(load_scenario(file)) if d.severity == "error"]


def test_a_name_that_is_not_unique_on_that_screen_is_not_used(tmp_path: Path):
    """押した点の「0」が画面に 5 つあった。走らせると「どの 0 か」で止まる（D-066）。

    録ったその画面で 1 か所に決まらない文字は名前にしない。絵にする。
    """
    screen = [Box("0", 360, 270, 12, 16)] + [Box("0", 20, 100 + 60 * i, 12, 16)
                                             for i in range(4)]
    rec = recorder(screen)
    rec.add(Moment("click", 1.0, 365, 278, frame=painted()))
    draft = rec.draft()
    assert "click" not in draft.steps[0]
    assert draft.clean_steps()[0].get("image") == "部品1"


def test_a_picture_that_matches_many_places_is_cut_wider_or_handed_back(tmp_path: Path):
    """同じアイコンが並んでいると、切り取った絵も何か所にも当たる。"""
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    for left in (100, 400):  # まったく同じ模様を 2 つ、まわりも同じ
        draw.rectangle((left, 260, left + 60, 300), outline="black", width=2)
        draw.line((left + 10, 270, left + 50, 290), fill="black", width=3)
    rec = recorder([])
    rec.add(Moment("click", 1.0, 130, 280, frame=Frame(image, (0, 0))))
    draft = rec.draft()
    from r10 import readiness

    # 広げても 2 つとも同じなので決まらない → 人に返す（下書きのまま）
    assert draft.steps[0].get("confirm") == readiness.UNNAMED_CLICK
    assert draft.pictures == {}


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


# --- D-062: 録ったものを手順として成り立たせる --------------------------------


def test_a_taskbar_click_is_not_a_step_but_the_window_switch_is():
    """タスクバーでブラウザに切り替えた操作が「0 を押す」になっていた。"""
    recorder = Recorder(SimpleNamespace(ocr=None))
    for moment in (Moment("click", 0.0, x=765, y=1056, where="taskbar"),
                   Moment("window", 0.1, text="X - Google Chrome"),
                   Moment("window", 0.2, text="X - Google Chrome"),  # 同じ窓の繰り返し
                   Moment("key", 0.3, key="enter")):
        recorder.add(moment)
    draft = recorder.draft()
    assert draft.clean_steps() == [
        {"say": "X - Google Chrome を前面に出す", "window": {"title": "X - Google Chrome"}},
        {"say": "enter を押す", "key": "enter"}]
    assert draft.first_window == "X - Google Chrome"


def test_japanese_typing_becomes_one_step_to_fill_in():
    """IME で打ったところは録れない。1 手にまとめて、中身は人に書いてもらう。"""
    from r10.agent.record import FLAG, IME_TEXT

    recorder = Recorder(SimpleNamespace(ocr=None))
    keys = [Moment("text", 0.1 * i, text=c, ime=True) for i, c in enumerate("tesuto")]
    keys += [Moment("key", 0.7, key="backspace", ime=True),
             Moment("key", 0.8, key="enter", ime=True),
             Moment("key", 0.9, key="enter")]
    for moment in keys:
        recorder.add(moment)
    steps = recorder.draft().steps
    assert steps[0]["paste"] == IME_TEXT and steps[0][FLAG] == "ime"
    assert steps[1:] == [{"say": "enter を押す", "key": "enter"}]


def test_backspaces_fix_the_text_instead_of_becoming_steps():
    recorder = Recorder(SimpleNamespace(ocr=None))
    for i, moment in enumerate([*"abx"] + ["BS"] + [*"c"]):
        recorder.add(Moment("key", i * 0.1, key="backspace") if moment == "BS"
                     else Moment("text", i * 0.1, text=moment))
    assert recorder.draft().clean_steps() == [{"say": "「abc」と打つ", "type": "abc"}]


def test_letters_and_digits_are_their_own_characters():
    from r10.agent.record import plain_char

    assert plain_char(0x54, False) == "t" and plain_char(0x54, True) == "T"
    assert plain_char(0x30, False) == "0" and plain_char(0x62, False) == "2"
    assert plain_char(0x0D, False) == ""


def test_every_click_keeps_a_picture_of_where_it_was(tmp_path: Path):
    """止まったとき「録ったときはここを押していました」と見せるため。"""
    from r10.agent.record import shot_of

    image = Image.new("RGB", (1000, 600), "white")
    recorder = Recorder(Eyes(Scripted(lambda _n: [Box("保存", 480, 290, 40, 20)])))
    recorder.add(Moment("click", 0.0, x=500, y=300, frame=Frame(image, (0, 0))))
    draft = recorder.draft()
    assert 0 in draft.shots
    folder = tmp_path / "skill"
    (folder).mkdir()
    (folder / "element.yaml").write_text("name: a\n", encoding="utf-8")
    draft.save_shots(folder)
    assert shot_of(folder / "element.yaml", 1) == draft.shots[0]
    assert shot_of(folder / "element.yaml", 2) is None


def test_a_picture_cut_at_the_screen_edge_keeps_where_the_click_was(tmp_path: Path):
    """端で切り取りが寄ると、押した点は絵の真ん中ではない。走るときは真ん中を
    押すので、ずれを offset で持たせる（D-040、D-066）。"""
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 262, 40, 298), outline="black", width=2)
    draw.line((6, 270, 36, 292), fill="black", width=3)
    rec = recorder([])
    rec.add(Moment("click", 1.0, 20, 280, frame=Frame(image, (0, 0))))
    step = rec.draft().clean_steps()[0]
    assert step["image"]["name"] == "部品1"
    dx, dy = step["image"]["offset"]
    assert dx < 0 and dy == 0  # 絵の真ん中より左を押していた
