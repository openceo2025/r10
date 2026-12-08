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
    # 判定器が無いときは、実行の結果そのままで閉じる
    monkeypatch.setattr(studio, "judging", lambda **_k: None)
    studio.start_resident()
    studio.resident.begin(said="毎日のレポート")
    studio._run_for_errand = True  # 依頼が走らせた実行
    studio._finished(RunResult("codex/mind-atlas", datetime.now(), 1.0, "ok", "ok"))
    studio.update()
    assert not studio.resident.busy
    assert not studio._band_out
    # 依頼なしで走らせた実行でも落ちない
    studio._finished(RunResult("何か", datetime.now(), 1.0, "failed", "x"))
    for window in shown:
        window.destroy()


def test_a_run_from_an_errand_is_judged_afterwards(studio, monkeypatch):
    """判定器があれば、実行のあとに「済んだか」を聞く（AGENT_PLAN の 4）。"""
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.agent import aftermath
    from r10.judge import Judge, Scripted
    from r10.session import RunResult

    judge = Judge(Scripted(answers={aftermath.DONE: 5.0}))
    told: list[str] = []
    opened: list[Any] = []
    monkeypatch.setattr(app_module, "Result",
                        lambda *_a: opened.append(tk.Toplevel(studio)) or opened[-1])
    monkeypatch.setattr(studio, "judging", lambda **_k: judge)
    monkeypatch.setattr(studio, "look", lambda: b"PNG")
    monkeypatch.setattr(studio, "_agent", lambda work: studio._errand_landed(work()))
    studio.start_resident()
    studio.resident.judge = judge
    studio.resident._tell = told.append
    studio.resident.begin(said="毎日のレポート")
    studio._run_for_errand = True
    studio._finished(RunResult("codex.mind-atlas", datetime.now(), 1.0, "ok", "ok"))
    studio.update()
    assert not studio.resident.busy
    assert told and "済みました" in told[0]
    assert any("依頼は果たせましたか" in ask.text for ask in judge.backend.asked)
    for window in opened:
        window.destroy()


def test_the_approval_window_says_no_when_closed(studio):
    """**黙って作る道を作らない。** 閉じたら却下。"""
    from r10.studio.answer import ApproveDialog

    got: list[bool] = []
    dialog = ApproveDialog(studio, "スキルを作る", "elements/x を作ります",
                           on_done=got.append)
    studio.update()
    dialog._finish(False)
    dialog2 = ApproveDialog(studio, "スキルを作る", "…", on_done=got.append)
    dialog2._finish(True)
    dialog2._finish(False)  # 2 回目は効かない
    assert got == [False, True]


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


def _pointing(studio, monkeypatch, positions):
    """3・2・1 を待たずに、決まったカーソルの場所と画面で数える。"""
    from PIL import Image

    import r10.studio.app as app_module
    from r10 import ocr as ocr_module
    from r10.ocr.replay import Scripted as ScriptedOcr
    from r10.screen import Frame
    from r10.types import Box

    places = iter(positions)
    monkeypatch.setattr(app_module, "_cursor", lambda: next(places))
    monkeypatch.setattr(app_module.time, "sleep", lambda _s: None)
    monkeypatch.setattr(studio, "_in_front", lambda work: None)
    monkeypatch.setattr(studio, "_grab_frame",
                        lambda: Frame(Image.new("RGB", (800, 600), "white"), (0, 0)))
    monkeypatch.setattr(ocr_module, "select", lambda _name=None: ScriptedOcr(
        lambda _n: [Box("サインイン", 380, 280, 80, 30, 0.99)]))


def test_pointing_at_text_becomes_a_click(studio, monkeypatch):
    """数え終わった場所に文字があれば ``click:``（記録と同じ名前づけ）。"""
    _pointing(studio, monkeypatch, [(10, 10), (400, 290)])
    draft = studio.point_human("押すべきところ")
    assert draft is not None and draft.steps[0]["click"] == "サインイン"


def test_a_cursor_that_did_not_move_is_not_taken(studio, monkeypatch):
    """**動いていなければ撮らない。** 常駐がもう一度数える。"""
    _pointing(studio, monkeypatch, [(400, 290), (400, 290)])
    assert studio.point_human("押すべきところ") is None


def test_a_late_answer_for_a_stopped_errand_does_not_run(studio, monkeypatch):
    """強制終了のあとに届いた「走らせる」は捨てる（D-057）。"""
    from r10.agent.resident import Act

    started: list = []
    monkeypatch.setattr(studio, "start_run", started.append)
    studio.start_resident()
    studio.resident.begin(said="そしあにログインして")
    studio.force_stop()
    studio._errand_landed(Act("run", SimpleNamespace(address="Socia.日次処理")))
    assert started == []


def test_the_band_stop_also_stops_a_running_program(studio):
    aborted: list = []
    studio.control = SimpleNamespace(abort=lambda: aborted.append(1))
    try:
        studio.start_resident()
        studio.resident.begin(said="何か")
        studio.force_stop()
    finally:
        studio.control = None
    assert aborted == [1]


def test_the_band_and_the_tree_show_what_will_run(studio):
    """最後に選んだものまで見せる。**「Socia」までしか見えない、にしない。**"""
    from r10.agent.resident import Errand

    daily = studio.workspace.programs_root / "勤怠管理" / "日次処理"
    studio.views["work"].programs.refresh()
    errand = Errand(said="勤怠を締めて", at=daily.parent, ran=daily)
    studio.show_errand(errand)
    studio.update()
    assert "実行するもの: 勤怠管理 / 日次処理" in studio.band_where.cget("text")
    assert studio.views["work"].programs.selected_path() == daily
    studio.show_errand(None)


def test_the_circle_goes_back_to_blue_when_the_errand_ends(studio):
    """問いのたびに琥珀にして、依頼が閉じても戻さなかった（D-058）。"""
    from r10.studio.overlay import IDLE, WAITING

    studio.start_resident()
    studio.resident.begin(said="何か")
    studio.overlay.set_mode(WAITING)
    studio.resident.finish("失敗して終わった", kind="failed")
    studio.update()
    assert studio.overlay.mode == IDLE


def test_a_recording_fills_the_skeleton_it_was_made_for(studio, monkeypatch):
    """作成モードで作った骨組みは、録ったもので**埋める**（「すでにあります」にしない）。"""
    from r10.agent.proposals import Book
    from r10.agent.record import Draft

    folder = studio.workspace.elements_root / "骨組み"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "element.yaml").write_text(
        "name: 骨組み\ntitle: 骨組み\nsteps:\n  - say: まだ\n    confirm: まだ\n",
        encoding="utf-8")
    studio._watcher = SimpleNamespace(stop=lambda: None)
    studio._recorder = SimpleNamespace(draft=lambda: Draft(
        steps=[{"say": "「保存」を押す", "click": "保存"}]))
    studio._recording = ("骨組み", "保存して", folder)
    monkeypatch.setattr(studio, "select_tab", lambda _key: None)
    # 見直しの窓は「そのまま提案にする」を押したことにする
    import r10.studio.review as review_module

    monkeypatch.setattr(review_module, "RecordingReview",
                        lambda _app, draft, _n, _w, on_done: on_done(draft))
    studio.stop_recording()
    waiting = [p for p in Book(studio.workspace.root).pending() if "骨組み" in p.target]
    assert waiting and waiting[-1].kind == "edit"
    assert waiting[-1].target == "elements/骨組み/element.yaml"
    assert "name: 骨組み" in waiting[-1].body and "click: 保存" in waiting[-1].body


def test_the_lab_can_look_for_where_to_press(studio, monkeypatch):
    """実験室の 3 つめの答え方: 画面を 4 つに割って場所を探す（D-059）。"""
    import io

    from PIL import Image

    from r10.judge.locate import NAMES
    from r10.studio import lab

    class Right:
        calibrate = False

        def choose(self, question, choices, **_kw):
            return SimpleNamespace(choice=NAMES[3], margin=5.0, scores={NAMES[3]: 5.0},
                                   ask=False)

    view = studio.views["lab"]
    monkeypatch.setattr(view, "_judge", lambda: Right())
    monkeypatch.setattr(lab.threading, "Thread", lambda target, args=(), daemon=None:
                        SimpleNamespace(start=lambda: target(*args)))
    monkeypatch.setattr(view, "after", lambda _ms, work=None: work() if work else None)
    pictures: list = []
    monkeypatch.setattr(view, "_show_picture", pictures.append)
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buffer, format="PNG")
    view.png = buffer.getvalue()
    view.how.set(lab.SPOT)
    view._how_changed()
    view.question.delete(0, "end")
    view.question.insert(0, "右下の角")
    view.ask()
    shown = view.out.get("1.0", "end")
    assert "1 段目 → 4（右下）" in shown and pictures
    view.png = None
    view.how.set(lab.CHOOSE)
    view._how_changed()


def test_a_run_the_errand_did_not_start_is_not_its_answer(studio, monkeypatch):
    """予定で走ったものの結果を、いまの依頼の答にしない（D-060）。"""
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.session import RunResult

    opened: list[Any] = []
    monkeypatch.setattr(app_module, "Result",
                        lambda *_a: opened.append(tk.Toplevel(studio)) or opened[-1])
    studio.start_resident()
    studio.resident.begin(said="何か")
    studio._run_for_errand = False
    studio._finished(RunResult("勤怠管理.日次処理", datetime.now(), 1.0, "ok", "ok"))
    assert studio.resident.busy  # 依頼はそのまま
    studio.force_stop()
    for window in opened:
        window.destroy()


def test_the_schedule_waits_while_an_errand_or_a_recording_is_open(studio, monkeypatch):
    """人が問いに答えている間・録っている間に、予定の実行を始めない（D-060）。"""
    from datetime import datetime

    import r10.studio.app as app_module

    started: list = []
    monkeypatch.setattr(studio, "start_run", started.append)
    monkeypatch.setattr(app_module, "due_now", lambda *_a: (["日次処理"], []))
    studio.start_resident()
    studio.resident.begin(said="何か")
    studio.check_schedule(datetime(2026, 9, 28, 9, 0))
    assert started == []
    studio.force_stop()
    studio._watcher = object()
    studio.check_schedule(datetime(2026, 9, 28, 9, 0))
    assert started == []
    studio._watcher = None
    studio.check_schedule(datetime(2026, 9, 28, 9, 0))
    assert started == [["日次処理"]]


def test_closing_while_running_asks_and_stops_the_run(studio, monkeypatch):
    """閉じる手当て: 走っているなら聞いてから止める（D-060）。

    Tk の根を 2 つ作ると数回に 1 度初期化に失敗するので、共有の管理画面を
    使い、本当に壊すところ（destroy）だけ差し替える。
    """
    import r10.studio.app as app_module

    aborted: list = []
    closed: list = []
    monkeypatch.setattr(studio, "destroy", lambda: closed.append(1))
    monkeypatch.setattr(studio.overlay, "hide", lambda: None)
    studio.session = object()
    studio.control = SimpleNamespace(abort=lambda: aborted.append(1))
    try:
        monkeypatch.setattr(app_module.messagebox, "askokcancel", lambda *_a, **_k: False)
        studio.close()  # 「やめる」なら閉じない
        assert closed == [] and aborted == []
        monkeypatch.setattr(app_module.messagebox, "askokcancel", lambda *_a, **_k: True)
        studio.close()
        assert aborted == [1] and closed == [1]
    finally:
        studio.session = None
        studio.control = None


def test_a_judge_that_would_not_start_is_tried_again_later(studio, monkeypatch):
    """起こせなかったら、しばらくは警告を繰り返さず、時間が経てばまた試す。"""
    import r10.judge as judge_module
    import r10.studio.app as app_module
    from r10.judge import JudgeUnavailable

    tries: list = []
    warned: list = []

    def fail(**_kw):
        tries.append(1)
        raise JudgeUnavailable("llama-server が見つかりません")

    clock = [1000.0]
    monkeypatch.setattr(judge_module, "open_judge", fail)
    monkeypatch.setattr(app_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(app_module.messagebox, "showwarning",
                        lambda *a, **k: warned.append(a))
    studio._judge, studio._judge_tried, studio._judge_tried_at = None, False, 0.0
    assert studio.judging() is None and len(tries) == 1 and len(warned) == 1
    assert studio.judging() is None and len(tries) == 1  # すぐには試さない
    clock[0] += app_module.RETRY_JUDGE + 1
    assert studio.judging() is None and len(tries) == 2  # 時間が経てば、また試す
    studio._judge_tried = False


# --- D-062: 窓は真ん中に。前に出すのは一瞬だけ。メッセージも前に ----------------


def test_a_question_opens_in_the_middle_of_the_screen(studio):
    from r10.studio.answer import AnswerDialog

    dialog = AnswerDialog(studio, "どちらですか？", ["あ", "い"], on_done=lambda _r: None)
    studio.update()
    x, y = dialog.winfo_x(), dialog.winfo_y()
    middle_x = (studio.winfo_screenwidth() - dialog.winfo_width()) // 2
    assert abs(x - middle_x) < 40 and y > 40  # 左上ではない
    dialog.stop()


def test_coming_forward_does_not_stay_on_top(studio, monkeypatch):
    """最前面の印は一瞬だけ。付けたままだと、他のアプリに切り替えられなかった。"""
    import r10.studio.answer as answer_module

    window = tk.Toplevel(studio)
    later: list = []
    monkeypatch.setattr(window, "after", lambda _ms, work: later.append(work))
    answer_module.come_forward(window, bell=False)
    assert window.attributes("-topmost") in (1, True)
    for work in later:
        work()
    assert window.attributes("-topmost") in (0, False)
    window.destroy()


def test_every_message_brings_its_window_forward(studio, monkeypatch):
    import r10.studio.answer as answer_module
    import tkinter.messagebox as real

    brought: list = []
    monkeypatch.setattr(answer_module, "come_forward",
                        lambda window, bell=True: brought.append(window))
    monkeypatch.setattr(real, "showinfo", lambda *a, **k: "ok")
    assert answer_module.front_box.showinfo("r10", "何も録れませんでした",
                                            parent=studio) == "ok"
    assert brought == [studio]


# --- つなぎ先（D-063） ----------------------------------------------------------


def test_an_account_can_be_registered_from_the_connections_tab(studio, monkeypatch, tmp_path):
    from r10 import accounts
    from r10.studio.connections import make_ref

    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "accounts.json"))
    monkeypatch.setattr(accounts, "chrome_profiles", lambda data=None: [
        accounts.ChromeProfile("Profile 5", "openceo")])
    view = studio.views["connections"]
    view.refresh()
    view.platform.set("x")
    view.label.insert(0, "openceo")
    view.profile.set("openceo（Profile 5）")
    view.handle.insert(0, "@openceo2025")
    view._add()
    saved = accounts.load()
    assert [(a.ref, a.handle, a.profile) for a in saved] == [
        ("x-openceo2025", "openceo2025", "Profile 5")]
    assert make_ref("x", "moru_novel") == "x-moru_novel"
    assert make_ref("x", "会社の公式") == "x-account"  # 英数字が無ければ仮の名前


def test_the_result_window_waits_until_the_talk_about_it_is_over(studio, monkeypatch):
    """問いの窓と実行結果の窓を同時に出さない（D-066）。

    同時に出していたころは、問いを前に出すたびに結果の窓が裏に回り、1 秒ほど
    見えて消え、あとで急に出てきた（利用者の報告）。話が終わってから 1 回出す。
    """
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.agent import aftermath
    from r10.judge import Judge, Scripted
    from r10.session import RunResult

    judge = Judge(Scripted(answers={aftermath.NOT_DONE: 5.0, aftermath.THEIRS: 5.0}))
    opened: list[Any] = []
    later: list[Any] = []
    monkeypatch.setattr(app_module, "Result",
                        lambda *_a: opened.append(tk.Toplevel(studio)) or opened[-1])
    monkeypatch.setattr(studio, "judging", lambda **_k: judge)
    monkeypatch.setattr(studio, "look", lambda: b"PNG")
    monkeypatch.setattr(studio, "_agent", later.append)  # 話はあとで進める
    studio.start_resident()
    studio.resident.judge = judge
    studio.resident._tell = lambda _m: None
    studio.resident.begin(said="X に投稿して")
    studio._run_for_errand = True
    studio._finished(RunResult("自動投稿.自動投稿", datetime.now(), 1.0, "failed", "x",
                               failure={"element": "X自動投稿", "step": 1,
                                        "reason": "multiple"}))
    studio.update()
    assert opened == []  # 話の最中には出さない
    assert studio.resident.busy and later

    studio._errand_landed(later[0]())  # 判定器と話して、依頼を閉じる
    studio.update()
    assert not studio.resident.busy
    assert len(opened) == 1  # 話が終わってから 1 回だけ
    for window in opened:
        window.destroy()


def test_the_input_windows_start_from_what_the_request_said(studio, monkeypatch):
    """「本文はテスト 2 回目です」と言ったのに、空の欄で聞き直さない（D-066）。"""
    from r10 import accounts
    from r10.agent.inputs import Proposal
    from r10.program import AskFor
    from r10.studio.answer import Reply

    monkeypatch.setenv("R10_ACCOUNTS", str(Path(studio.workspace.root) / "accounts.json"))
    for ref, label, handle in (("x-moru", "moru", "moru"), ("x-openceo", "openceo",
                                                            "openceo2025")):
        accounts.add(accounts.Account(ref=ref, platform="x", label=label, handle=handle,
                                      profile="Default"))
    studio.start_resident()
    studio.resident.begin(said="OpenCEO で X に投稿して。本文はテスト 2 回目です")
    studio._run_for_errand = True
    heard = {"本文": Proposal("本文", "text", "テスト2回目です", "「テスト2回目です」"),
             "アカウント": Proposal("アカウント", "account", "x-openceo",
                                    "openceo（@openceo2025）")}
    monkeypatch.setattr(studio.resident, "proposal", heard.get)
    texts: list[str] = []
    monkeypatch.setattr(studio, "_ask_text",
                        lambda name, suggested="": texts.append(suggested) or suggested)
    shown: list[Any] = []
    monkeypatch.setattr(studio, "_open_answer", lambda q, choices, note: (
        shown.append((list(choices), note)), Reply(choice=choices[0]))[1])

    assert studio._ask("本文", AskFor("text")) == "テスト2回目です"
    assert texts == ["テスト2回目です"]
    assert studio._ask("アカウント", AskFor("account", "x")) == "x-openceo"
    choices, note = shown[-1]
    assert choices[0] == "openceo（@openceo2025）"  # 聞き取ったものがいちばん上
    assert "依頼では「openceo（@openceo2025）」と聞き取りました" in note
    studio._run_for_errand = False
    studio.force_stop()


def test_a_run_that_could_not_decide_an_input_is_explained_not_judged(studio, monkeypatch):
    """始める前に止めたものに「なぜ済んでいないか」を判定器に聞かない（D-067）。

    アカウントが見つからずに止まったのに、判定器が「相手側の問題」を選び、
    「r10 では直せません」と言って閉じた（利用者の報告）。
    """
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.judge import Judge, Scripted
    from r10.session import RunResult

    judge = Judge(Scripted())
    told: list[str] = []
    opened: list[Any] = []
    monkeypatch.setattr(app_module, "Result",
                        lambda *_a: opened.append(tk.Toplevel(studio)) or opened[-1])
    monkeypatch.setattr(studio, "judging", lambda **_k: judge)
    monkeypatch.setattr(studio, "_agent", lambda work: studio._errand_landed(work()))
    studio.start_resident()
    studio.resident.judge = judge
    studio.resident._tell = told.append
    studio.resident.begin(said="X に投稿して")
    studio._run_for_errand = True
    why = "x のアカウントが 1 つも登録されていません（見た場所: C:\a.json）"
    studio._finished(RunResult("X.投稿する", datetime.now(), 1.0, "failed", "x", failure={
        "reason": "input_missing", "input": "アカウント", "why": why}))
    studio.update()
    assert not studio.resident.busy
    assert told and "始める前に止めました" in told[0] and "見た場所" in told[0]
    assert judge.backend.asked == []  # 判定器には聞かない
    assert opened == []  # 画面に触っていないので、結果の窓も出さない


def test_asking_for_an_account_that_is_not_registered_says_where_it_looked(
        studio, monkeypatch, tmp_path):
    from r10.program import AskFor, InputMissing

    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "無い.json"))
    with pytest.raises(InputMissing) as caught:
        studio._ask("アカウント", AskFor("account", "x"))
    assert "無い.json" in caught.value.why and "R10_ACCOUNTS" in caught.value.why


def test_closing_an_input_window_stops_the_run(studio, monkeypatch):
    from r10.control import Aborted
    from r10.program import AskFor

    monkeypatch.setattr(studio, "_ask_text", lambda name, suggested="": None)
    with pytest.raises(Aborted):
        studio._ask("本文", AskFor("text"))


def test_pressing_send_without_choosing_takes_the_heard_account(studio, monkeypatch, tmp_path):
    """案がいちばん上にあるのに、押さずに「送る」で実行が「人が止めた」で終わった（D-068）。"""
    from r10 import accounts
    from r10.studio.answer import Reply

    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "accounts.json"))
    for ref, label in (("x-moru", "moru"), ("x-openceo", "openceo")):
        accounts.add(accounts.Account(ref=ref, platform="x", label=label, handle=label,
                                      profile="Default"))
    replies = [Reply(text="")]
    monkeypatch.setattr(studio, "_open_answer", lambda *_a: replies.pop(0))
    assert studio._ask_account("アカウント", "x", "x-openceo") == "x-openceo"


def test_an_answer_that_names_no_account_is_asked_again_not_stopped(studio, monkeypatch,
                                                                    tmp_path):
    from r10 import accounts
    from r10.studio.answer import Reply

    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "accounts.json"))
    for ref, label in (("x-moru", "moru"), ("x-openceo", "openceo")):
        accounts.add(accounts.Account(ref=ref, platform="x", label=label, handle=label,
                                      profile="Default"))
    asked: list[str] = []
    replies = [Reply(text="だれだっけ"), Reply(text="openceo で")]

    def answer(question, choices, note):
        asked.append(note)
        return replies.pop(0)

    monkeypatch.setattr(studio, "_open_answer", answer)
    assert studio._ask_account("アカウント", "x") == "x-openceo"
    assert len(asked) == 2 and "決められませんでした" in asked[1]


def test_an_empty_body_is_asked_again_not_stopped(studio, monkeypatch):
    import r10.studio.answer as answer_module
    from r10.studio.answer import Reply

    replies = [Reply(text=""), Reply(text="テスト2回目です")]
    notes: list[str] = []

    class Fake(tk.Toplevel):
        def __init__(self, app, question, choices, *, on_done, note="", initial="", **_k):
            super().__init__(app)
            notes.append(note)
            reply = replies.pop(0)
            self.after(10, lambda: (on_done(reply), self.destroy()))

    monkeypatch.setattr(answer_module, "AnswerDialog", Fake)
    assert studio._ask_text("本文", "テスト2回目") == "テスト2回目です"
    assert len(notes) == 2 and "空です" in notes[1]


def test_a_voice_request_to_a_judge_without_ears_is_asked_in_writing(studio, monkeypatch):
    """耳の無い判定器（Qwen3.8-Flash-Next など）に声を渡しても届かない（D-071）。"""
    from r10.audio import to_wav
    from r10.studio.answer import Reply

    deaf = SimpleNamespace(backend=SimpleNamespace(
        modalities=lambda: {"vision": True, "audio": False}, describe=lambda: "Qwen3.8"))
    monkeypatch.setattr(studio, "judging", lambda **_k: deaf)
    studio.start_resident()
    monkeypatch.setattr(studio, "_open_answer",
                        lambda *_a: Reply(text="OpenCEO で X に投稿して"))
    started: list = []
    monkeypatch.setattr(studio, "_errand_worker", lambda *a: started.append(a))
    studio._heard(to_wav(b"\x00\x01" * 16000))
    import time as _t

    for _ in range(50):
        if started:
            break
        _t.sleep(0.02)
    assert started and started[0][2] == "OpenCEO で X に投稿して"


# ---------------------------------------------------------------------------
# D-091: 実行結果の窓は 1 枚だけ。重ねて残さない
# ---------------------------------------------------------------------------


def _results(studio) -> list:
    from r10.studio.app import Result

    return [w for w in studio.winfo_children() if isinstance(w, Result) and w.winfo_exists()]


def test_a_new_result_closes_the_one_before(studio):
    """実行のたびに「完了しました」が重なって、影が分厚くなった（社長の報告
    2026-11-15）。新しい結果を出すときは、前の窓を閉じる。"""
    from datetime import datetime

    from r10.session import RunResult

    studio.close_results()
    for status in ("ok", "failed", "stopped", "ok"):
        studio._show_result(RunResult("X.投稿する", datetime.now(), 1.0, status, status))
        studio.update()
    assert len(_results(studio)) == 1
    assert studio.close_results() == 1
    studio.update()
    assert _results(studio) == []


def test_a_result_window_closes_itself_after_a_while(studio, monkeypatch):
    from datetime import datetime

    import r10.studio.app as app_module
    from r10.session import RunResult

    studio.close_results()
    later: list = []
    real_after = app_module.Result.after

    def after(self, ms, func=None, *args):
        if ms == app_module.RESULT_LINGER_MS:
            later.append(func)  # 時間が来たことにして、あとで呼ぶ
            return "later"
        return real_after(self, ms, func, *args)

    monkeypatch.setattr(app_module.Result, "after", after)
    studio._show_result(RunResult("X.投稿する", datetime.now(), 1.0, "failed", "x"))
    studio.update()
    assert len(_results(studio)) == 1 and len(later) == 1
    later[0]()
    studio.update()
    assert _results(studio) == []  # 止まった実行の窓も残らない


def test_a_run_for_publisher_shows_no_result_window(studio, monkeypatch):
    """Publisher の依頼の実行は、人が待っていない。窓を出さず、前の窓も閉じる。"""
    from datetime import datetime

    from r10.session import RunResult

    studio.close_results()
    studio._show_result(RunResult("前の実行", datetime.now(), 1.0, "ok", "ok"))
    studio.update()
    assert len(_results(studio)) == 1
    ended: list = []
    monkeypatch.setattr(studio, "desk", SimpleNamespace(
        end=lambda record, result, procedure: ended.append(result.status),
        store=SimpleNamespace(get=lambda _id: SimpleNamespace(status="outcome_unknown"))),
        raising=False)
    studio._publication = (SimpleNamespace(request_id="20261115-morusuko-daily-x"), None)
    studio._finished(RunResult("X.投稿する", datetime.now(), 1.0, "failed", "x"))
    studio.update()
    assert ended == ["failed"]
    assert _results(studio) == []
