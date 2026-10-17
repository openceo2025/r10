"""2026-10-06、訂正前の判断を入力・完了へ流さないための試験（D-079）。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from PIL import Image

from r10.input import Hands
from r10.loop.agent import Agent, Frame, _Line
from r10.loop.brain import Thought
from r10.loop.memory import Memory, TAUGHT
from r10.loop.moves import Move
from r10.loop.pointer import Spot
from r10.loop.task import TaskContext
from r10.pet.app import Pet


class Window:
    def __init__(self):
        self.pending, self.plans = [], []
        self.hook = lambda: None
        self.closed = False

    def show(self, *_): pass
    def look(self, *_): pass
    def record(self, *_): pass
    def hold(self): return not self.closed
    def stopped(self): return self.closed
    def ask(self, *_args, **_kwargs): return None
    def confirm(self, *_args):
        self.hook()
        return True
    def announce(self, plan):
        self.plans.append(plan)
        self.hook()
        return "go"
    def remarks(self):
        out, self.pending = self.pending, []
        return out


def make(tmp_path, hook=lambda: None):
    window = Window()
    requests = []
    def decide(_png, request, *_):
        requests.append(request)
        if len(requests) == 1:
            hook()
            return Thought(Move("click", target="保存"), "旧判断")
        return Thought(Move("ask", question="次を教えて"), "相談")
    brain = SimpleNamespace(describe=lambda: "台本", decide=decide,
                            finished=lambda *_: (False, 1))
    pointer = SimpleNamespace(shown=0, find=lambda *_a, **_k: Spot(30, 40, "台本"))
    agent = Agent(brain, pointer, Memory(tmp_path), window,
                  lambda: Frame(Image.new("RGB", (100, 80), "white")),
                  Hands(dry=True), max_steps=4, settle=0, sleep=lambda _: None)
    return agent, window, requests


def test_original_request_and_ordered_human_sources_survive_history_truncation(tmp_path):
    task = TaskContext("10/2を開く。送信しない")
    assert task.render() == task.request
    task.instruction("10/3に変更")
    task.answer("保存する？", "確認だけ")
    agent, _, _ = make(tmp_path)
    agent.task = task
    agent.lines = [_Line(str(n)) for n in range(40)]
    assert len(agent._history()) == 16
    assert "10/3" in task.render() and "送信しない" in task.render()
    assert task.render().index("10/3") < task.render().index("確認だけ")
    assert "保存する？" in task.render()


@pytest.mark.parametrize("phase", ["decide", "find", "announce", "approval"])
def test_correction_after_old_decision_prevents_old_input(tmp_path, phase):
    agent, window, requests = make(tmp_path)
    def revise():
        window.pending.append("保存しない。確認だけに変更")
    if phase == "decide":
        old = agent.brain.decide
        def decide(*args):
            result = old(*args)
            if len(requests) == 1: revise()
            return result
        agent.brain.decide = decide
    elif phase == "find":
        def find(*_a, **_k):
            revise()
            return Spot(30, 40, "台本")
        agent.pointer.find = find
    elif phase == "announce":
        window.hook = revise
    else:
        old = agent.brain.decide
        def decide(*args):
            result = old(*args)
            if len(requests) == 1:
                result = Thought(replace(result.move, risky=True), result.raw)
            return result
        agent.brain.decide = decide
        window.hook = revise
    done = agent.run("保存する")
    assert done.status == "stopped", done.report
    assert agent.hands.actions == []
    assert len(requests) == 2 and "確認だけに変更" in requests[1]
    assert "確認だけに変更" in done.request


def test_stop_during_model_call_prevents_input(tmp_path):
    agent, window, _ = make(tmp_path)
    old = agent.brain.decide
    def decide(*args):
        result = old(*args)
        window.closed = True
        return result
    agent.brain.decide = decide
    assert agent.run("保存する").status == "stopped"
    assert not agent.hands.actions and not window.plans


def test_old_finished_result_cannot_finish_a_corrected_task(tmp_path):
    agent, window, requests = make(tmp_path)
    previous = _Line("直前の操作", move=Move("wait"))
    def moved(_):
        if not agent.lines:
            agent.lines.append(previous)
        return True
    agent._screen_moved = moved
    def finished(_png, request, _history):
        if "10/3" not in request:
            window.pending.append("10/3に変更")
            return True, 5
        return False, 1
    agent.brain.finished = finished
    done = agent.run("10/2を開く")
    assert done.status != "done"
    assert requests and all("10/3" in request for request in requests)
    assert not previous.outcome


@pytest.mark.parametrize("change", ["pixels", "origin", "revision"])
def test_taught_coordinates_are_reused_only_in_the_same_context(tmp_path, change):
    agent, _, _ = make(tmp_path)
    agent.task = TaskContext("保存する")
    frame = agent.eyes()
    agent._learn(frame, (30, 40), "保存", "test", TAUGHT)
    calls = []
    def find(*_a, **kwargs):
        calls.append(kwargs)
        return Spot(60, 50, "現在の画面")
    agent.pointer.find = find
    assert agent._find("保存", frame, "test").point == (30, 40)
    assert not calls and "(30, 40)" in " ".join(agent._taught(frame))
    new = Frame(frame.image.copy(), frame.origin)
    if change == "pixels": new.image.putpixel((5, 5), (0, 0, 0))
    elif change == "origin": new.origin = (10, 20)
    else: agent.task.instruction("保存前に確認")
    assert "(30, 40)" not in " ".join(agent._taught(new))
    assert agent._find("保存", new, "test").point == (60, 50)
    assert calls[0]["refs"] and agent.memory.spots_for("保存")


def test_human_click_during_decision_discards_old_automatic_click(tmp_path):
    agent, window, _ = make(tmp_path)
    old = agent.brain.decide
    def decide(*args):
        result = old(*args)
        if result.move.do == "click": window.pending.append("(12, 13)")
        return result
    agent.brain.decide = decide
    agent.run("保存する")
    assert len(agent.hands.actions) == 1
    assert window.plans[0].by == "人" and window.plans[0].point == (12, 13)


def test_pet_carries_the_corrected_request_into_continue_without_saving_preferences():
    pet = SimpleNamespace(stage=SimpleNamespace(clear=lambda: None), teaching=None,
                          say=lambda *_: None, add_talk=lambda *_: None,
                          root=SimpleNamespace(after=lambda *_: None))
    done = SimpleNamespace(status="stopped", report="停止", history=["操作"],
                           request="10/2を開く。人の訂正: 10/3に変更")
    Pet._errand_over(pet, done, "10/2を開く")
    assert pet.last_request == done.request and pet.last_history == done.history
