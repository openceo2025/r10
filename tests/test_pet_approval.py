"""2026-10-06、承認から入力までの順序と停止を、実入力・設定保存なしで確かめる。"""

import queue
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from r10.input import Hands
from r10.loop.agent import Agent, Frame, Plan, Step
from r10.loop.brain import Thought
from r10.loop.memory import Memory
from r10.loop.moves import Move
from r10.loop.pointer import Spot
from r10.pet.app import Bridge, Pet
from r10.pet.stage import Stage


class Display:
    """UIの糸は試験の主糸。クリックを塞ぐ表示は、退避するまで残す。"""
    call = Pet.call
    show_plan = Pet.show_plan
    _prepare_input = Pet._prepare_input
    _restore_input = Pet._restore_input

    def __init__(self):
        self.queue = queue.Queue()
        self.stop = threading.Event()
        self.remarks_lock = threading.Lock()
        self.pending_remarks = []
        self.step_mode = True
        self.paused = self.picking = self.hidden = False
        self.busy = True
        self.prefs = SimpleNamespace(preview=0, steplog=True)
        self.verdict = self.announcing = None
        self.events, self.buttons, self.records = [], {}, []
        self.bubble, self.heard = object(), object()
        self.shown = {self.bubble: True, self.heard: True}
        self.root = SimpleNamespace(update_idletasks=lambda: self.events.append("flush"))
        self.stage = SimpleNamespace(clear=lambda *_: None, plan=self.plan,
                                     hide_for_input=self.hide_stage)
        self.steplog = SimpleNamespace(visible=True, hide=self.hide_log, show=self.show_log,
                                      put=self.records.append)
        self.blocking = False
        self.fail_prepare = False

    def post(self, fn): self.queue.put(fn)
    def _log(self, text): self.events.append(text)
    def _layout(self): self.events.append("layout")
    def running_buttons(self): return ()
    def _give_back_focus(self): self.events.append("focus")
    def pause(self): self.paused = True
    def halt(self): self.stop.set()
    def show_pet(self): pass
    def _sent(self): pass
    def teach_by_click(self): pass
    def hide_marker(self): pass

    def say(self, mood, text="", **kw):
        self.events.append("say")
        self.buttons = dict(kw.get("buttons", ()))
        self.shown[self.bubble] = True

    def show_look(self, *_): self._restore_input()

    def _keep_clear(self, point):
        assert "▶ やって" in self.buttons
        self.events.append("keep-clear")

    def _hide(self, window):
        self.shown[window] = False
        self.events.append("hide-window")

    def _show(self, window): self.shown[window] = True
    def hide_log(self): self.steplog.visible = False
    def show_log(self): self.steplog.visible = True
    def plan(self, _): self.blocking = True

    def hide_stage(self):
        if self.fail_prepare:
            raise RuntimeError("予告板を隠せません")
        self.blocking = False
        self.events.append("hide-stage")

    def pump_until(self, predicate, timeout=3):
        end = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < end, "UIまたは操作の糸が止まった"
            try: self.queue.get(timeout=.01)()
            except queue.Empty: pass

    def drain(self):
        while not self.queue.empty(): self.queue.get_nowait()()


def start_loop(tmp_path, pet):
    def decide(*_): return Thought(Move("click", target="Edge"), "台本")
    brain = SimpleNamespace(describe=lambda: "台本", decide=decide)
    pointer = SimpleNamespace(shown=0, find=lambda *_a, **_k: Spot(30, 40, "台本"))
    hands = Hands(dry=True)
    original = hands.click
    def click(*args, **kw):
        assert not pet.blocking
        assert not any(pet.shown.values())
        assert not pet.steplog.visible
        assert "focus" in pet.events
        pet.events.append("click")
        original(*args, **kw)
    hands.click = click
    agent = Agent(brain, pointer, Memory(tmp_path), Bridge(pet),
                  lambda: Frame(Image.new("RGB", (100, 80), "white")), hands,
                  max_steps=1, settle=0, sleep=lambda _: None)
    result = []
    worker = threading.Thread(target=lambda: result.append(agent.run("Edgeを開く")), daemon=True)
    worker.start()
    pet.pump_until(lambda: "▶ やって" in pet.buttons)
    return hands, worker, result


def finish(pet, worker):
    pet.pump_until(lambda: not worker.is_alive())
    worker.join()
    pet.drain()


def test_actual_go_button_waits_then_clears_display_before_one_input(tmp_path):
    pet = Display()
    hands, worker, result = start_loop(tmp_path, pet)
    assert not hands.actions and pet.blocking
    pet.buttons["▶ やって"]()
    finish(pet, worker)
    assert hands.actions == [("click", (30, 40, 1))]
    assert len(pet.records) == 1 and pet.records[0].point == (30, 40)
    assert pet.events.index("keep-clear") < pet.events.index("hide-stage") < pet.events.index("click")
    assert pet.steplog.visible and pet.shown[pet.heard]
    assert result[0].status != "error"


@pytest.mark.parametrize("verdict", ["skip", "rethink", "stop"])
def test_refusal_correction_or_stop_never_prepares_input(verdict):
    pet = Display()
    result = []
    worker = threading.Thread(target=lambda: result.append(Bridge(pet).announce(
        Plan(1, "click", "Edgeを押す", point=(30, 40)))), daemon=True)
    worker.start()
    pet.pump_until(lambda: "▶ やって" in pet.buttons)
    pet.verdict.give(verdict)
    finish(pet, worker)
    assert result == [verdict]
    assert "hide-stage" not in pet.events and pet.steplog.visible


def test_stop_after_go_wins_and_no_click_is_sent(tmp_path):
    pet = Display()
    hands, worker, result = start_loop(tmp_path, pet)
    pet.paused = True
    pet.buttons["▶ やって"]()
    pet.stop.set()
    finish(pet, worker)
    assert not hands.actions and result[0].status == "stopped"


def test_paused_after_go_waits_for_resume(tmp_path):
    pet = Display()
    hands, worker, _ = start_loop(tmp_path, pet)
    pet.paused = True
    pet.buttons["▶ やって"]()
    time.sleep(.12)
    pet.drain()
    assert worker.is_alive() and not hands.actions and pet.blocking
    pet.paused = False
    finish(pet, worker)
    assert len(hands.actions) == 1


def test_failed_ui_preparation_becomes_visible_error_without_input(tmp_path):
    pet = Display()
    hands, worker, result = start_loop(tmp_path, pet)
    pet.fail_prepare = True
    pet.buttons["▶ やって"]()
    finish(pet, worker)
    assert not hands.actions and not pet.records
    assert result[0].status == "error" and "予告板を隠せません" in result[0].report


def test_correction_after_approval_abandons_old_input_and_restores_log(tmp_path):
    pet = Display()
    hands, worker, _ = start_loop(tmp_path, pet)
    pet.buttons["▶ やって"]()
    pet.pending_remarks.append("Edgeは開かない。確認だけに変更")
    finish(pet, worker)
    assert not hands.actions and not pet.records
    assert pet.steplog.visible and pet.shown[pet.heard]


def test_outcome_update_does_not_replace_pending_approval_buttons():
    pet = Display()
    pet.announcing = Plan(2, "click", "次のボタンを押す")
    pet.buttons = {"▶ やって": lambda: None}
    buttons = pet.buttons
    Bridge(pet).record(Step(1, "Edgeを押す", "click", outcome="変わらなかった"))
    pet.drain()
    assert pet.buttons is buttons and len(pet.records) == 1


def test_call_timeout_cancels_callback_queued_on_ui_thread():
    pet = Display()
    errors, called = [], []
    def work():
        try: pet.call(lambda: called.append(True), timeout=.03)
        except TimeoutError as exc: errors.append(str(exc))
    worker = threading.Thread(target=work)
    worker.start()
    worker.join(timeout=1)
    assert not worker.is_alive() and errors
    pet.drain()
    assert not called


@pytest.mark.parametrize("setting", ["hidden", "steplog-off"])
def test_temporary_log_retreat_does_not_override_user_visibility(setting):
    pet = Display()
    pet._prepare_input(Plan(1, "click", "Edgeを押す"))
    if setting == "hidden": pet.hidden = True
    else: pet.prefs.steplog = False
    pet._restore_input()
    assert not pet.steplog.visible


def test_stage_is_unmapped_for_input_and_reapplies_styles_for_next_drawing(monkeypatch):
    from r10.pet import win32
    events = []
    monkeypatch.setattr(win32, "click_through", lambda _: events.append("transparent"))
    monkeypatch.setattr(win32, "exclude_from_capture", lambda _: events.append("exclude"))
    stage = object.__new__(Stage)
    stage._input_hidden = False
    stage._hidden_from_capture = True
    stage.canvas = SimpleNamespace(delete=lambda _: events.append("clear"))
    stage.win = SimpleNamespace(withdraw=lambda: events.append("withdraw"),
                                update_idletasks=lambda: events.append("flush"),
                                deiconify=lambda: events.append("map"))
    stage._ring = stage._cross = lambda *_: None
    stage.hide_for_input()
    stage.area(None)
    assert events == ["clear", "withdraw", "flush", "clear"]
    stage.point((30, 40))
    assert events[-3:] == ["map", "transparent", "exclude"]
    assert not stage._input_hidden
