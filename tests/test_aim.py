"""毎日の投稿で、手元のモデルに押す場所を言わせる手伝い（D-095）。

守ること: 違う所を押さない。手伝いが失敗しても投稿は止めない。公開・投稿の手では、
文字か絵で確かめられない所を押さない。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from r10 import aim as A
from r10 import loadsets as L
from r10.engine import Runner, load_scenario
from r10.input import Hands
from r10.judge.backend import JudgeUnavailable, Scripted
from r10.loop.brain import Brain
from r10.ocr.replay import Scripted as Screens
from r10.screen import Eyes, Frame
from r10.types import Box

W, H = 1920, 1080
BUTTON = Box("公開に進む", 1700, 20, 100, 24)  # 真ん中は (1750, 32)


def capture(_region=None) -> Frame:
    return Frame(Image.new("RGB", (W, H), "white"), (0, 0))


def helper(tmp_path: Path, *words: str, mode: str = A.LEAD, yes: float = 0.0,
           element: str = "note.公開する") -> A.Aim:
    """台本のモデルが付いた手伝い。``yes`` は、確かめに「はい」と言う強さ。"""
    from r10.loop.pointer import NO, YES

    backend = Scripted(words=list(words), answers={YES: yes, NO: 0.0})
    loadset = L.find("inkling2-mini")
    pointer = loadset.pointer(Brain(backend))
    pointer.check = False
    return A.Aim(A.AimSettings(mode), element, tmp_path, pointer=pointer)


def run(tmp_path: Path, aim, steps: str, boxes=(BUTTON,), confirm=lambda _m: True):
    path = tmp_path / "element.yaml"
    path.write_text(f"name: note.公開する\ntitle: 試し\nsteps:\n{steps}", encoding="utf-8")
    hands = Hands(dry=True)
    ticks = iter(range(0, 100_000))
    runner = Runner(Eyes(Screens(lambda _n: list(boxes)), capturer=capture), hands,
                    clock=lambda: float(next(ticks)), sleeper=lambda _: None,
                    activate_windows=False, confirm=confirm, aim=aim)
    result = runner.run(load_scenario(path))
    aim.finish(result.ok)
    return result, [a[1][:2] for a in hands.actions if a[0] == "click"]


GO = "  - say: 公開の設定に進む\n    click: 公開に進む\n"
SURE = "  - say: 人に確かめる\n    confirm: 公開しますか\n"


def records(tmp_path: Path) -> list[dict]:
    path = A.records_path(tmp_path)
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] \
        if path.exists() else []


# -- 言葉 ---------------------------------------------------------------------


@pytest.mark.parametrize("verb, argument, say, want", [
    ("click", "公開に進む", "公開の設定に進む（OCR は…）", "「公開に進む」と書いてあるボタンか欄"),
    ("click", "記事タイトル", "題名の欄を押す", "題名の欄（「記事タイトル」と書いてある所）"),
    ("click", {"text": "画像をアッ", "occurrence": 1},
     "メニューの「画像をアップロード」を押す（1 つ目）", "メニューの「画像をアップロード」"),
    ("image", "note-header-icon", "題名の上の「見出し画像」のアイコン（灰色の絵＋）を押す",
     "題名の上の「見出し画像」のアイコン"),
    ("image", "plus", "", "plus"),
])
def test_what_to_press_is_said_in_plain_words(verb, argument, say, want):
    assert A.wording(verb, argument, say) == want


# -- 押す点 -------------------------------------------------------------------


def test_the_models_point_is_pressed_when_todays_way_agrees(tmp_path):
    result, clicks = run(tmp_path, helper(tmp_path, '{"x": 1735, "y": 30}'), GO)
    assert result.ok and clicks == [(1735, 30)]
    [note] = records(tmp_path)
    assert note["pressed"] == "モデル" and note["same"] and note["today"] == [1750, 32]
    assert A.tally(tmp_path)["inkling2-mini"]["same"] == 1


def test_todays_point_is_pressed_when_they_disagree(tmp_path):
    """隣の「下書き保存」を指しても、押すのは今までどおりの「公開に進む」。"""
    result, clicks = run(tmp_path, helper(tmp_path, '{"x": 1580, "y": 32}'), GO)
    assert result.ok and clicks == [(1750, 32)]
    [note] = records(tmp_path)
    assert note["pressed"] == "今まで" and note["same"] is False and note["model"] == [1580, 32]


def test_the_edge_of_the_button_counts_as_the_button(tmp_path):
    """OCR の四角は文字だけ。ボタンの縁を指しても、同じボタン。"""
    _, clicks = run(tmp_path, helper(tmp_path, '{"x": 1682, "y": 14}'), GO)
    assert clicks == [(1682, 14)]


def test_no_answer_and_a_broken_model_never_stop_the_post(tmp_path):
    result, clicks = run(tmp_path, helper(tmp_path, "分かりません"), GO)
    assert result.ok and clicks == [(1750, 32)]

    aim = helper(tmp_path)

    def broken(*_a, **_k):
        raise JudgeUnavailable("llama-server が落ちた")

    aim.pointer.find = broken
    result, clicks = run(tmp_path, aim, GO + GO)
    assert result.ok and clicks == [(1750, 32)] * 2
    assert aim.gave_up and not aim.leads  # 2 つ目からは聞かない（毎回待たせない）


# -- 文字で見つからないとき ---------------------------------------------------


def test_before_the_confirm_a_checked_point_may_stand_in(tmp_path):
    aim = helper(tmp_path, '{"x": 400, "y": 300}', yes=8.0)
    result, clicks = run(tmp_path, aim, GO + SURE, boxes=())
    assert result.ok and clicks == [(400, 300)]
    assert records(tmp_path)[0]["pressed"] == "モデルだけ"


def test_an_unsure_point_is_not_pressed(tmp_path):
    aim = helper(tmp_path, '{"x": 400, "y": 300}', yes=-8.0)
    result, clicks = run(tmp_path, aim, GO + SURE, boxes=())
    assert not result.ok and clicks == []


@pytest.mark.parametrize("steps", [SURE + GO, GO])
def test_after_the_confirm_only_what_todays_way_sees_is_pressed(tmp_path, steps):
    """公開・投稿の手（確認の後ろ）と、確認の手が無い手順では、今までどおり止まる。"""
    aim = helper(tmp_path, '{"x": 400, "y": 300}', yes=8.0)
    result, clicks = run(tmp_path, aim, steps, boxes=())
    assert not result.ok and clicks == []
    assert records(tmp_path)[0]["pressed"] == "押さない"


# -- 記録だけ -----------------------------------------------------------------


def test_record_mode_presses_as_today_and_keeps_the_screen(tmp_path):
    aim = helper(tmp_path, mode=A.RECORD)
    result, clicks = run(tmp_path, aim, GO)
    assert result.ok and clicks == [(1750, 32)]
    assert aim.pointer.brain.backend.asked == [] and records(tmp_path) == []
    data = json.loads((A.posted_folder(tmp_path) / "set.json").read_text(encoding="utf-8"))
    [page] = data["pages"].values()
    [target] = page["targets"]
    assert target["text"] == "公開に進む" and page["element"] == "note.公開する"
    x1, y1, x2, y2 = target["box"]
    assert x1 < 1750 < x2 and y1 < 32 < y2
    assert Image.open(A.posted_folder(tmp_path) / page["image"]).size == (W, H)


def test_a_run_that_stopped_leaves_no_question(tmp_path):
    """途中で止まった回の「押した場所」は、正しかったか分からない。"""
    result, clicks = run(tmp_path, helper(tmp_path, mode=A.RECORD),
                         GO + "  - say: 投稿する\n    click: 投稿する\n")
    assert not result.ok and len(clicks) == 1
    assert not A.posted_folder(tmp_path).exists()


def test_kept_screens_become_a_test_and_stop_at_the_limit(tmp_path, monkeypatch):
    from r10 import clickbench as cb

    monkeypatch.setattr(A, "KEEP", 1)
    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs" / "clickbench")
    run(tmp_path, helper(tmp_path, mode=A.RECORD), GO + GO)
    [item] = cb.load(cb.POSTED)[0]
    assert item.set == cb.POSTED and item.text == "公開に進む" and item.image.exists()


# -- 設定 ---------------------------------------------------------------------


def test_settings_are_off_until_someone_turns_them_on(tmp_path, monkeypatch):
    monkeypatch.delenv(A.ENV_MODE)
    path = tmp_path / "click_model.json"
    assert A.AimSettings.load(path).mode == A.OFF
    A.AimSettings(A.LEAD, "inkling2-mini-zoom").save(path)
    settings = A.AimSettings.load(path)
    assert settings.mode == A.LEAD and settings.loadset == "inkling2-mini-zoom"
    assert settings.covers("note.公開する") and settings.covers("x.投稿する")
    assert not settings.covers("勤怠.日次処理")  # ほかの業務の手順は変えない
    for broken in ("こわれた", "[]", '{"mode": "all"}', '{"mode": "lead", "elements": 3}'):
        path.write_text(broken, encoding="utf-8")
        assert A.AimSettings.load(path).elements == A.ELEMENTS
    monkeypatch.setenv(A.ENV_MODE, "off")
    A.AimSettings(A.LEAD).save(path)
    assert A.AimSettings.load(path).mode == A.OFF  # その場だけ止める


def test_a_missing_model_or_a_busy_gpu_means_posting_as_today(tmp_path, monkeypatch):
    said: list[str] = []
    aim = A.Aim(A.AimSettings(A.LEAD), "note.公開する", tmp_path, log=said.append)
    monkeypatch.setattr(L.LoadSet, "resolve", lambda self, models=None: None)
    aim.warm()
    assert not aim.leads and "見つかりません" in said[-1]

    model = type("M", (), {"path": tmp_path / "m.gguf", "mmproj": None})()
    monkeypatch.setattr(L.LoadSet, "resolve", lambda self, models=None: model)
    monkeypatch.setattr(A, "free_vram", lambda: 2000)
    aim = A.Aim(A.AimSettings(A.LEAD), "note.公開する", tmp_path, log=said.append)
    aim.warm()
    assert not aim.leads and "GPU の空きが足りません" in said[-1]


def test_a_model_that_does_not_answer_is_found_out_before_the_post(tmp_path):
    aim = helper(tmp_path)

    def dead(*_a, **_k):
        raise JudgeUnavailable("つながりません")

    aim.pointer.brain.backend.say = dead
    aim.warm()
    assert not aim.leads and "つながりません" in aim.gave_up


def test_dry_runs_never_ask(tmp_path):
    runner = Runner(Eyes(Screens(lambda _n: [BUTTON]), capturer=capture), Hands(dry=True),
                    dry=True, aim=helper(tmp_path))
    assert runner.aim is None


def test_the_session_helps_only_the_posting_elements(tmp_path, monkeypatch):
    from r10.session import Session
    from types import SimpleNamespace

    settings = A.AimSettings(A.RECORD)
    monkeypatch.setattr(A.AimSettings, "load", classmethod(lambda cls, path=None: settings))
    path = tmp_path / "e.yaml"
    me = SimpleNamespace(dry=False, workspace=SimpleNamespace(root=tmp_path),
                         journal=SimpleNamespace(write=lambda _m: None))
    made = {}
    for name, steps in (("note.公開する", GO), ("勤怠.日次", GO),
                        ("x.投稿する", "  - say: 送る\n    key: ctrl+enter\n")):
        path.write_text(f"name: {name}\ntitle: 試し\nsteps:\n{steps}", encoding="utf-8")
        made[name] = Session._aim(me, load_scenario(path))
    assert made["note.公開する"] is not None and made["note.公開する"].root == tmp_path
    assert made["勤怠.日次"] is None  # 手伝う相手ではない
    assert made["x.投稿する"] is None  # 押す手が無い（キーだけ）
