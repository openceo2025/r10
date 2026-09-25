"""管理画面が、常駐するかたちで組み上がること。

窓は出さない（``withdraw``）。見ているのは配線だけ——タブがあるか、丸が
待ち顔で出るか、押しボタンが実行中は効かないか、承認待ちの数がタブに出るか。

画面の見た目は試せない。**だが「押しても何も起きない」は試せる。** ここで
落ちるのは、たいてい繋ぎ忘れ。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from r10.studio.model import PROGRAM_FILE

tk = pytest.importorskip("tkinter")


def seeded(tmp_path: Path) -> Path:
    daily = tmp_path / "programs" / "勤怠管理" / "日次処理"
    daily.mkdir(parents=True)
    (daily / PROGRAM_FILE).write_text(
        '"""日次処理\n\n@schedule 毎日 09:00\n"""\n', encoding="utf-8")
    (tmp_path / "elements").mkdir()
    return tmp_path


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    """**この場に Tk の根は 1 つだけ。**

    テストごとに Tk の根を作って壊すと、Windows では数回に 1 度 Tcl の
    初期化に失敗する（``couldn't read file init.tcl``）。テストの都合で
    落ちるテストは、テストの意味を消す。
    """
    from r10.studio.app import Studio

    try:
        app = Studio(seeded(tmp_path_factory.mktemp("workspace")))
    except tk.TclError as exc:  # pragma: no cover - 画面の無い環境
        pytest.skip(f"Tk を開けません: {exc}")
    app.withdraw()
    app.update()
    yield app
    app.overlay.hide()
    app.destroy()


def test_the_day_has_its_own_tab(studio):
    assert "today" in studio.views
    assert any(key == "today" for _label, key in
               __import__("r10.studio.app", fromlist=["TABS"]).TABS)


def test_the_circle_waits_in_the_corner_from_the_start(studio):
    """常駐しているのだから、**話しかけられる場所が最初から在る**。"""
    from r10.studio.overlay import IDLE

    studio.start_resident()
    studio.update()
    assert studio.overlay.visible
    assert studio.overlay.mode == IDLE


def test_waiting_shows_two_buttons_and_working_shows_one(studio):
    """46px の丸にボタンは 2 つ入らない。待っているときだけ横に伸びる。"""
    from r10.studio.overlay import (COUNT, IDLE, LISTEN, RUN, SIZE, WAITING,
                                    WIDE)

    for mode in (IDLE, WAITING):
        studio.overlay.set_mode(mode)
        assert studio.overlay.width == WIDE, mode
    for mode in (LISTEN, COUNT, RUN):
        studio.overlay.set_mode(mode)
        assert studio.overlay.width == SIZE, mode
    studio.overlay.set_mode(IDLE)


def test_the_two_buttons_are_told_apart_by_where_you_press(studio):
    from r10.studio.overlay import CAMERA, IDLE, MIC, RUN, SIZE

    studio.overlay.set_mode(IDLE)
    assert studio.overlay.which(10) == MIC
    assert studio.overlay.which(SIZE + 20) == CAMERA
    studio.overlay.set_mode(RUN)
    assert studio.overlay.which(SIZE + 20) == MIC  # 丸 1 つなら押し分けない
    studio.overlay.set_mode(IDLE)


def test_the_countdown_lives_in_the_circle(studio):
    from r10.studio.overlay import COUNT, IDLE

    studio.overlay.set_count(3)
    assert studio.overlay.mode == COUNT and studio.overlay.count == 3
    studio.overlay.set_mode(IDLE)


def test_the_band_shows_the_errand_and_hides_when_it_ends(studio):
    """**人が監視できる場所を 1 つ決める。** 依頼の間だけ出る。"""
    from r10.agent.resident import Errand

    studio.show_errand(Errand(said="経費を精算したい"))
    studio.update()
    assert studio._band_out
    assert "経費を精算したい" in studio.band_said.cget("text")
    assert "いま:" in studio.band_where.cget("text")
    studio.show_errand(None)
    studio.update()
    assert not studio._band_out


def test_the_band_has_a_way_out(studio):
    studio.start_resident()
    studio.resident.begin(said="何か")
    studio.update()
    assert studio._band_out
    studio.force_stop()
    studio.update()
    assert not studio._band_out
    assert not studio.resident.busy


def test_a_run_that_an_errand_started_closes_the_errand(studio, monkeypatch):
    """実行が終わったら依頼も閉じる。**落ちずに**（to_root が残っていて落ちた）。"""
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.session import RunResult

    shown: list[Any] = []
    monkeypatch.setattr(app_module, "Result",
                        lambda parent, _r: shown.append(tk.Toplevel(parent)) or shown[-1])
    studio.start_resident()
    studio.resident.begin(said="毎日のレポート")
    studio._finished(RunResult("codex/mind-atlas", datetime.now(), 1.0, "ok", "ok"))
    studio.update()
    assert not studio.resident.busy
    assert not studio._band_out
    # 依頼なしで走らせた実行でも落ちない
    studio._finished(RunResult("何か", datetime.now(), 1.0, "failed", "x"))
    for window in shown:
        window.destroy()


def test_an_answer_carries_whatever_the_person_gave(studio):
    from r10.studio.answer import AnswerDialog

    got: dict = {}
    dialog = AnswerDialog(studio, "どちらですか？", ["あ", "い"],
                          on_done=lambda reply: got.setdefault("r", reply))
    studio.update()
    dialog.entry.insert(0, "こっち")
    dialog.pick(1)
    studio.update()
    assert got["r"].choice == "い" and got["r"].text == "こっち"


def test_closing_the_question_window_counts_as_stopping(studio):
    """**呼ばれないまま待ち続ける道を作らない。**"""
    from r10.studio.answer import AnswerDialog

    got: dict = {}
    dialog = AnswerDialog(studio, "ん？",
                          on_done=lambda reply: got.setdefault("r", reply))
    studio.update()
    dialog.stop()
    studio.update()
    assert got["r"].stopped


def test_looking_at_the_screen_works_from_the_main_thread(studio):
    """丸の 📷 は本体側から `look()` を呼ぶ。自分待ちで固まらないこと。"""
    png = studio.look()
    assert png is None or png[:4] == bytes([0x89, 0x50, 0x4E, 0x47])


def test_opening_the_studio_is_written_in_the_day(studio):
    studio.start_resident()
    assert "start" in [e.kind for e in studio.trail.entries()]


def test_the_judge_is_not_woken_just_by_opening(studio):
    """起こすのに 10 秒かかる。開いた瞬間に固まらせない。"""
    assert studio._judge is None
    assert not studio._judge_tried


def test_push_to_talk_does_nothing_while_a_program_is_running(studio, monkeypatch):
    """実行中の丸は「止める」ボタン。録り始めてしまわないこと。"""
    started = []
    monkeypatch.setattr("r10.audio.Microphone",
                        lambda *a, **k: started.append(1))
    studio.session = object()
    studio.talk_start()
    assert started == []
    studio.session = None


def test_a_waiting_proposal_shows_up_on_the_tab(studio):
    from r10.agent.proposals import Book, Proposal

    Book(studio.workspace.root).propose(
        Proposal("new_element", "elements/あ", "あ", body="x"))
    studio.views["today"].refresh()
    studio._badge()
    assert "1" in studio.nav["today"].cget("text")


def test_the_today_view_lists_what_happened(studio):
    studio.trail.add("done", "勤怠管理.日次処理: 状態=本確")
    view = studio.views["today"]
    view.refresh()
    assert view.scroller.body.winfo_children()


def test_recording_stops_when_the_circle_is_pressed(studio, monkeypatch):
    """丸を押したときの行き先が、顔ごとに分かれていること。"""
    stopped = []
    monkeypatch.setattr(type(studio), "stop_recording",
                        lambda self: stopped.append(1))
    studio._watcher = object()
    studio.pause_run()
    assert stopped == [1]
    studio._watcher = None


def test_making_a_new_skill_offers_all_three_ways(studio):
    from r10.agent import authoring
    from r10.studio.make import MakeDialog

    dialog = MakeDialog(studio)
    studio.update()
    shown = _labels(dialog.routes)
    for route in authoring.ROUTES:
        assert any(route.name in text for text in shown), route.name
    dialog.destroy()


def test_nothing_is_recommended_until_the_judge_is_asked(studio):
    from r10.studio.make import MakeDialog

    dialog = MakeDialog(studio)
    studio.update()
    assert dialog.recommended is None
    assert not any("おすすめ" in text for text in _labels(dialog.routes))
    dialog.destroy()


def test_the_recommendation_is_marked_but_every_way_stays_pressable(studio):
    """決めるのは人。おすすめは印であって、締め出しではない（D-047）。"""
    from r10.agent import authoring
    from r10.judge import Judge, Scripted
    from r10.studio.make import MakeDialog

    dialog = MakeDialog(studio)
    judge = Judge(Scripted(answers={authoring.ROUTES[0].line: 5.0}))
    dialog._recommended(authoring.pick(judge, "何か"))
    studio.update()
    shown = _labels(dialog.routes)
    assert sum("おすすめ" in text for text in shown) == 1
    assert len([w for w in _buttons(dialog.routes)]) == len(authoring.ROUTES)
    dialog.destroy()


def _labels(parent) -> list[str]:
    out: list[str] = []
    for child in parent.winfo_children():
        if isinstance(child, tk.Label):
            out.append(str(child.cget("text")))
        out += _labels(child)
    return out


def _buttons(parent) -> list[Any]:
    out = []
    for child in parent.winfo_children():
        if isinstance(child, tk.Button) and "これで作る" in str(child.cget("text")):
            out.append(child)
        out += _buttons(child)
    return out


def test_the_lab_can_ask_for_a_written_answer(studio, monkeypatch):
    """選ばせるだけでなく、普通に文章で答えさせる道もある（利用者の要望）。"""
    from r10.judge import Judge, Scripted
    from r10.studio import lab

    view = studio.views["lab"]
    backend = Scripted(words=["東京です。"])
    monkeypatch.setattr(view, "_judge", lambda: Judge(backend))
    # テストには Tk のループが無い。別スレッドの after() は届かないので、その場で回す。
    monkeypatch.setattr(lab.threading, "Thread", lambda target, args=(), daemon=None:
                        SimpleNamespace(start=lambda: target(*args)))
    monkeypatch.setattr(view, "after", lambda _ms, work=None: work() if work else None)
    view.how.set(lab.TALK)
    view._how_changed()
    view.question.delete(0, "end")
    view.question.insert(0, "日本の首都は？")
    view.choices.delete("1.0", "end")  # 選択肢は無くてよい
    view.ask()
    for _ in range(50):
        studio.update()
        if not view.busy:
            break
        __import__("time").sleep(0.05)
    shown = view.out.get("1.0", "end")
    assert "東京です。" in shown and "日本の首都は？" in shown
    assert "選ぶなら" not in backend.asked[-1].text
    view.how.set(lab.CHOOSE)
    view._how_changed()


def test_a_written_answer_shows_the_choices_only_when_given():
    from r10.studio.lab import VOICE_TALK, talk_prompt

    assert "- 東京" in talk_prompt("首都は？", ["東京", "大阪"], "")
    assert talk_prompt("", [], "", voiced=True) == VOICE_TALK
