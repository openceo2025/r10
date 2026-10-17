"""ペット（D-072）: 絵と、モデルごとの探し方。窓そのものは実機で確かめる。"""

from __future__ import annotations

from r10.pet import sprite
from pathlib import Path

from r10 import loadsets as L
from r10.pet.app import Pet


def test_every_mood_draws_a_16_by_16_picture_inside_the_body():
    for mood in sprite.MOODS:
        for tick in range(4):
            rows, bob = sprite.frame(mood, tick)
            assert len(rows) == 16 and all(len(row) == 16 for row in rows)
            assert bob in (0, 1)
            marks = {mark for row in rows for mark in row}
            assert marks <= set(sprite.PALETTE) | {".", "L"}


def test_idle_blinks_now_and_then():
    faces = {tuple(sprite.frame("idle", tick)[0]) for tick in range(28)}
    assert len(faces) == 2


def test_the_menu_has_loadsets_and_the_click_test():
    from r10.pet.tray import MenuItem

    class Fake:
        hidden, busy, benching, brain, dreaming = False, False, False, object(), False
        step_mode, teaching, paused = False, None, False
        workspace = Path(".")
        prefs = type("P", (), {"preview": 1.2, "steplog": True})()

        def post(self, fn):
            fn()

        def __getattr__(self, name):  # 献立が指す関数（押さないので中身は要らない）
            return lambda *a, **k: None

    fake = Fake()
    fake.loadset = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b")
    fake.loadsets = lambda: list(L.BUILTIN)
    fake.models = lambda: []
    items = Pet.menu_items(fake, tray=True)
    labels = [i.label for i in items]
    assert labels[:2] == ["隠す", "右下に呼び戻す"] and labels[-1] == "終わる"
    heads = next(i for i in items if i.label.startswith("頭（ロードセット）"))
    assert "Qwen3.6-35B-A3B Q4_K_M（標準）" in heads.label
    assert all(isinstance(c, MenuItem) for c in heads.children)
    bench = next(i for i in items if i.label == "クリック性能テスト")
    assert [c.label.split("（")[0] for c in bench.children if c.label][:4] == [
        "いまの頭で測る", "手早く測る", "この PC の全部のロードセットで順に測る",
        "済んだかの見分けだけ測る"]
    # 一手ずつ見せる・教える（D-074）
    assert "一手ずつ確かめる（「やって」と言うまで動かない）" in labels
    assert "教える時間を始める" in labels
    assert next(i for i in items if i.label == "一手の記録を出す").checked
    assert not any("一時停止" in label for label in labels)  # 仕事をしていないとき
    fake.busy = True
    labels = [i.label for i in Pet.menu_items(fake, tray=True)]
    assert "⏸ 一時停止" in labels


def test_the_tray_icon_is_drawn_from_the_pet(tmp_path):
    from PIL import Image

    from r10.pet.tray import icon_file

    path = icon_file(tmp_path)
    assert path.exists()
    sizes = Image.open(path).info.get("sizes")
    assert (16, 16) in sizes and (32, 32) in sizes


# ---------------------------------------------------------------------------
# 会話としてつなぐ（D-074）— Tk を使わずに、振り分けのあとの道筋だけを確かめる
# ---------------------------------------------------------------------------


def _talker(tmp_path):
    from r10.loop.memory import Memory
    from r10.pet import app as A

    class Talker:
        busy = paused = dreaming = benching = False
        waiting = teaching = None
        step_mode = False
        last_request, last_history = "", []
        mood = A.IDLE

        def __init__(self):
            self.memory = Memory(tmp_path)
            self.talk, self.said, self.errands, self.chats = [], [], [], []
            self.pending_remarks = []
            import threading
            self.remarks_lock = threading.Lock()
            self.halted = self.paused_now = 0
            self.stage = type("S", (), {"clear": lambda *_: None})()
            self.root = type("R", (), {"after": lambda *_: None})()
            self.names = []

        _dispatch = A.Pet._dispatch
        add_talk = A.Pet.add_talk
        route = A.Pet.route
        begin_teaching = A.Pet.begin_teaching
        finish_teaching = A.Pet.finish_teaching
        _end_teaching = A.Pet._end_teaching
        _errand_over = A.Pet._errand_over

        def say(self, mood, text="", **kw):
            self.said.append((text, [b[0] for b in kw.get("buttons", ())]))

        def hear(self, text, **kw):
            pass

        def _give_back_focus(self):
            pass

        def running_buttons(self):
            return ()

        def start_errand(self, request, *, earlier=None):
            self.errands.append((request, earlier))

        def chat(self, text):
            self.chats.append(text)

        def understand(self, text):
            self.said.append(("（振り分ける）", []))

        def halt(self):
            self.halted += 1

        def pause(self):
            self.paused_now += 1

        def ask_text(self, question, done):
            self.said.append((question, []))
            done(self.names.pop(0) if self.names else None)

    return Talker()


def test_utterances_go_where_they_belong(tmp_path):
    from r10.loop import brain as B

    pet = _talker(tmp_path)
    pet._dispatch(B.TASK, "Codex を前に出して")
    pet._dispatch(B.CHAT, "今日は暑いね")
    pet._dispatch(B.NOTE, "レポートは毎朝 9 時")
    assert pet.errands == [("Codex を前に出して", None)]
    assert pet.chats == ["今日は暑いね"]  # 画面は触らない
    notes = [e for e in pet.memory.entries() if e["kind"] == "note"]
    assert notes and notes[0]["text"] == "レポートは毎朝 9 時"
    # 続き: 前の依頼と、その流れを持って始める
    pet.last_request, pet.last_history = "Codex を前に出して", ["1. Codex を押す"]
    pet._dispatch(B.CONTINUE, "次は mind-atlas")
    assert pet.errands[-1] == ("Codex を前に出して（続き: 次は mind-atlas）", ["1. Codex を押す"])
    # 迷ったら、当てずっぽうで画面を触らずに選んでもらう
    pet._dispatch(B.TASK, "あれやっといて", margin=0.1)
    assert len(pet.errands) == 2
    assert pet.said[-1] == ("作業として頼んでいますか？",
                            ["作業として", "さっきの続き", "話として", "メモとして"])


def test_stop_and_wait_work_at_once_while_working(tmp_path):
    from r10.pet.app import said

    pet = _talker(tmp_path)
    pet.busy = True
    pet.route("止めて！")
    pet.route("ちょっと待って")
    pet.route("保存してから閉じて")
    assert pet.halted == 1 and pet.paused_now == 1
    assert pet.pending_remarks == ["保存してから閉じて"]  # 一言として次の一手に渡す
    assert said("ストップしてください", ("ストップ",))
    assert not said("この表を全部閉じてから止めてほしい", ("止めて",))  # 長い言葉は一言


def test_a_teaching_session_ends_as_a_named_procedure(tmp_path):
    from types import SimpleNamespace

    pet = _talker(tmp_path)
    pet.begin_teaching()
    assert pet.step_mode  # 教わるあいだは一手ずつ確かめる
    done = SimpleNamespace(status="done", report="済みました", history=[
        "1. タスクバーの Codex を押す → うまくいった", "人が言った: そこじゃない",
        "人が教えた場所 (1495, 1058) を押した → うまくいった"])
    pet._errand_over(done, "Codex を前に出して")
    pet.names = ["Codex を前に出す"]
    pet.finish_teaching()
    assert pet.teaching is None and not pet.step_mode  # 元に戻る
    text = pet.memory.tree().render()
    assert "Codex を前に出す" in text and "人が言った" not in text
    assert any("として覚えました（2 手）" in t for t, _ in pet.said)


def test_the_stage_draws_every_kind_of_move():
    import tkinter as tk

    from r10.loop.agent import Plan, Step
    from r10.pet.stage import Stage
    from r10.pet.steplog import StepLog

    try:
        root = tk.Tk()
    except tk.TclError:
        import pytest
        pytest.skip("画面が無い")
    root.withdraw()
    try:
        stage = Stage(root, hidden_from_capture=False)
        stage.win.withdraw()  # 人の画面には描かない
        plans = [Plan(1, "click", "押す", point=(100, 100)),
                 Plan(2, "right_click", "右クリック", point=(200, 200)),
                 Plan(3, "double_click", "ダブル", point=(300, 300)),
                 Plan(4, "drag", "ドラッグ", point=(300, 300), to=(500, 500)),
                 Plan(5, "scroll", "スクロール", point=(600, 400), direction="up"),
                 Plan(6, "type", "打つ", text="hello"),
                 Plan(7, "key", "キー", keys="ctrl+s"),
                 Plan(8, "click", "人が指した", point=(50, 50), by="人")]
        for plan in plans:
            stage.plan(plan)
            assert stage.canvas.find_withtag("plan"), plan.do
        texts = " ".join(stage.canvas.itemcget(i, "text") for i in stage.canvas.find_all()
                         if stage.canvas.type(i) == "text")
        assert "押す" in texts
        stage.area((10, 10, 300, 200), "保存 を拡大して")
        assert stage.canvas.find_withtag("area")
        stage.clear()
        assert not stage.canvas.find_all()
        log = StepLog(root, on_object=lambda step: None, on_close=lambda: None,
                      hidden_from_capture=False)
        for n in range(1, 9):
            log.put(Step(n, f"{n}. 押します", "click", point=(n, n)))
        log.put(Step(8, "8. 押します", "click", outcome="変わらなかった"))
        assert len(log.steps) == 8 and log.steps[8].outcome == "変わらなかった"
    finally:
        root.destroy()


def test_the_announced_move_survives_step_mode_pause_and_objection(tmp_path):
    from r10.loop.agent import GO, RETHINK, SKIP, Plan, Step
    from r10.pet import app as A
    from r10.pet.app import _Wait

    pet = _talker(tmp_path)
    pet.busy = True
    pet.prefs = type("P", (), {"step_mode": False, "save": lambda self: None})()
    pet.show_plan = A.Pet.show_plan.__get__(pet)
    pet.set_step_mode = A.Pet.set_step_mode.__get__(pet)
    pet.resume = A.Pet.resume.__get__(pet)
    pet.object_to = A.Pet.object_to.__get__(pet)
    wait = _Wait()
    pet.verdict, pet.announcing = wait, Plan(3, "click", "『保存』を押します", why="保存する")
    # 予告の途中で一手ずつ確かめるを入れても、予告は消えず「やって」が足される
    pet.set_step_mode(True)
    text, buttons = pet.said[-1]
    assert "『保存』を押します" in text and "一手ずつ確かめます" in text
    assert buttons[:2] == ["▶ やって", "✋ 違う"]
    # 一時停止から戻ると、予告をもう一度出す（「やって」が無くならない）
    pet.paused = True
    pet.resume()
    assert pet.said[-1][1][0] == "▶ やって"
    # 記録帳の「ここから違う」に答えたら、待っていた一手はやめて考え直す
    pet.names = ["左の青いほう"]
    pet.object_to(Step(2, "2. 『開く』を押します", "click"))
    assert wait.value == RETHINK and not pet.paused
    assert pet.pending_remarks == ["2 番目の一手（2. 『開く』を押します）から違う: 左の青いほう"]
    assert GO != SKIP != RETHINK


def test_a_chat_that_turns_out_to_be_work_is_taken_as_work(tmp_path, monkeypatch):
    from r10.loop.brain import Reply
    from r10.pet import app as A

    class Now:  # 糸を立てずに、その場で走らせる
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(A.threading, "Thread", Now)
    pet = _talker(tmp_path)
    pet.post = lambda fn: fn()
    pet.eyes = lambda: (_ for _ in ()).throw(RuntimeError("画面は要らない"))
    pet.pointer = None
    pet.chat = A.Pet.chat.__get__(pet)
    pet.brain = type("B", (), {"reply": lambda self, *a: Reply(True, "わかりました。やります")})()
    pet.chat("コーデックスを前面に出して")
    assert pet.errands == [("コーデックスを前面に出して", None)]  # 返事だけで終わらない
    assert not any("やります" in t for t, _ in pet.said)
    pet.brain = type("B", (), {"reply": lambda self, *a: Reply(False, "どういたしまして")})()
    pet.chat("ありがとう")
    assert pet.said[-1][0] == "どういたしまして" and len(pet.errands) == 1
    assert pet.talk[-1] == "てるてる: どういたしまして"


def test_character_name_matches_bubble_tray_and_model_introduction(monkeypatch):
    from types import SimpleNamespace
    from r10.identity import CHARACTER_NAME
    from r10.loop.brain import DECIDE, REPLY
    from r10.pet import tray, win32

    painted = []
    pet = SimpleNamespace(_listening=False, model="Qwen IQ1_M", paused=False,
                          teaching=None, bubble=object(),
                          _paint=lambda *args, **kw: painted.append(args),
                          _show=lambda _: None, _layout=lambda: None)
    monkeypatch.setattr(win32, "can_type", lambda *_: None)
    Pet.say(pet, "idle", "こんにちは")
    assert painted[0][3] == f"{CHARACTER_NAME}・Qwen IQ1_M"
    assert CHARACTER_NAME == "てるてる" and tray.TIP == "てるてる（R10）"
    assert "名前はてるてるです" in DECIDE and "名前はてるてるです" in REPLY
    prompt = DECIDE.format(request="依頼", talk="", tree="", taught="", history="")
    assert prompt.split("［頼まれたこと］", 1)[1].lstrip().startswith("依頼")


def test_a_first_wake_picks_the_recommended_head_not_the_old_judge(monkeypatch):
    from r10.judge import server as srv

    class Fake:
        prefs = type("P", (), {"loadset": ""})()
        _chosen = Pet._chosen

        def loadsets(self):
            return list(L.BUILTIN)

        def models(self):
            return []

    monkeypatch.setattr(L.LoadSet, "resolve", lambda self, models=None: object())
    monkeypatch.setattr(srv.Settings, "load",
                        classmethod(lambda cls, path=None: cls(model="gemma-4-E4B-it.gguf")))
    fake = Fake()
    assert fake._chosen().id == "qwen36-35b-fast"  # 前の r10 の設定（gemma）では選ばない
    fake.prefs.loadset = "gemma-e4b"
    assert fake._chosen().id == "gemma-e4b"  # 人が選んだものは守る
    monkeypatch.setattr(L.LoadSet, "resolve",
                        lambda self, models=None: object() if "gemma" in self.id else None)
    fake.prefs.loadset = ""
    assert fake._chosen().id == "gemma-26b"  # Qwen が無い PC では、ある中ですすめる順
