"""ループ（D-072）: 見る・決める・やる・確かめる・覚える。

モデルは台本（Scripted）、手は Hands(dry=True)、画面は作った絵。本物の
画面にもマウスにも触らない。
"""

from __future__ import annotations

import json

import pytest
from PIL import Image

from r10.input import Hands
from r10.judge.backend import Scripted
from r10.loop import moves as M
from r10.loop.agent import Agent, Frame, pointed
from r10.loop.brain import Brain, read_point
from r10.loop.dream import apply, dream, journal_text, seed_from_old
from r10.loop.memory import ROOT_ID, Memory, Node, Tree, key_of
from r10.loop.pointer import Pointer, around


def say(**raw) -> str:
    return json.dumps(raw, ensure_ascii=False)


class FakeWindow:
    def __init__(self, answers=(), confirm=True, stop_after=None, verdicts=()):
        self.answers = list(answers)
        self.confirms = confirm
        self.shown: list[tuple[str, str]] = []
        self.asked: list[tuple[str, bool]] = []
        self.previews: list[tuple[int, int]] = []  # 予告した場所（場所のある一手だけ）
        self.plans = []  # 予告した一手
        self.looks: list[tuple] = []  # 見ていると知らせたもの
        self.records: dict[int, object] = {}  # 記録帳
        self.verdicts = list(verdicts)  # 予告への人の答え（無ければ「そのまま」）
        self.said: list[str] = []
        self.stop_after = stop_after
        self.pending: list[str] = []

    def show(self, mood, text=""):
        self.shown.append((mood, text))

    def look(self, frame, area=None, note=""):
        self.looks.append((area, note))

    def announce(self, plan):
        self.plans.append(plan)
        if plan.point is not None:
            self.previews.append(plan.point)
        return self.verdicts.pop(0) if self.verdicts else "go"

    def record(self, step):
        self.records[step.n] = step

    def hold(self):
        return True

    def ask(self, question, *, can_point=False):
        self.asked.append((question, can_point))
        return self.answers.pop(0) if self.answers else None

    def confirm(self, text, spot=None):
        self.said.append(text)
        return self.confirms

    def stopped(self):
        return self.stop_after is not None and len(self.previews) >= self.stop_after

    def remarks(self):
        out, self.pending = self.pending, []
        return out


def screen() -> Frame:
    return Frame(Image.new("RGB", (1000, 500), "white"))


def agent(tmp_path, words, *, window=None, answers=None, check=False):
    backend = Scripted(words=list(words), answers=answers or {})
    brain = Brain(backend)
    memory = Memory(tmp_path / "memory")
    return Agent(brain=brain, pointer=Pointer(brain, method="zoom", style="k", check=check),
                 memory=memory, window=window or FakeWindow(), eyes=screen,
                 hands=Hands(dry=True), settle=0, sleep=lambda _s: None), backend, memory


# ---------------------------------------------------------------------------
# 一手
# ---------------------------------------------------------------------------


def test_a_move_without_what_it_needs_turns_into_a_question():
    assert Move_of(do="click").do == M.ASK
    assert Move_of(do="fly", target="x").do == M.ASK
    assert Move_of(do="type").do == M.ASK
    ok = Move_of(do="click", target="「保存」ボタン", was="はじめの一手")
    assert ok.do == M.CLICK and ok.points and "保存" in ok.line()


def Move_of(**raw):
    return M.Move.of(raw)


def test_a_point_is_read_in_thousandths_and_boxes_are_centred():
    assert read_point('{"x": 500, "y": 250}', "k") == (0.5, 0.25)
    assert read_point('{"bbox_2d": [100, 200, 300, 400]}', "box") == (0.2, 0.3)
    assert read_point('{"x": 1500, "y": 20}', "k") is None  # 目盛りの外は信じない
    assert read_point("わかりません", "k") is None


def test_the_zoomed_area_stays_on_the_screen():
    box = around(990, 10, 1000, 500, 1 / 3)
    assert box.x + box.w <= 1000 and box.y >= 0
    assert (box.w, box.h) == (333, 166)


def test_a_pointing_answer_carries_the_place_and_how_to_press():
    assert pointed("(812, 344)").point == (812, 344)
    assert pointed("(812, 344)").kind == ""
    assert pointed("（12、34）").point == (12, 34)
    assert pointed("右クリック (5, 6)") == (5, 6, "右クリック")
    assert pointed("ダブルクリック (5, 6)").text() == "ダブルクリック (5, 6)"
    assert pointed("右上の青いボタン") is None


# ---------------------------------------------------------------------------
# 記憶
# ---------------------------------------------------------------------------


def test_the_tree_is_rendered_whole_and_keeps_history(tmp_path):
    memory = Memory(tmp_path)
    tree = memory.tree()
    tree.root.children.append(Node("n1", "X への投稿", notes=["投稿は右上の青いボタン"],
                                   how=["Chrome を開く", "ポストする"]))
    memory.save_tree(tree)
    memory.save_tree(memory.tree(), why="2 回目")
    text = memory.tree().render()
    assert "X への投稿" in text and "投稿は右上の青いボタン" in text and "→" in text
    assert len(list((tmp_path / "tree-history").glob("*.json"))) == 1


def test_a_long_tree_drops_deep_steps_first():
    tree = Tree()
    parent = tree.root
    for depth in range(5):
        child = Node(f"n{depth}", f"段{depth}", how=["手順"] * 40)
        parent.children.append(child)
        parent = child
    short = tree.render(budget=600)
    assert "段4" in short  # 節は残す
    assert len(short) <= 700


def test_spots_are_found_by_what_was_pressed_not_by_pixels(tmp_path):
    memory = Memory(tmp_path)
    image = Image.new("RGB", (400, 300), "white")
    memory.remember_spot(image, (100, 100), "「保存」ボタン")
    assert memory.spots_for("「保存」 ボタン")
    assert not memory.spots_for("「削除」ボタン")
    assert key_of("「保存」 ボタン") == key_of("保存ボタン")


# ---------------------------------------------------------------------------
# ループ
# ---------------------------------------------------------------------------


def test_one_click_then_done(tmp_path):
    words = [say(was="はじめの一手", think="保存を押す", do="click", target="「保存」ボタン"),
             '{"x": 500, "y": 500}',  # 画面全体で
             '{"x": 500, "y": 500}',  # 拡大して
             say(was="うまくいった", think="保存できた", do="done", report="保存しました")]
    loop, backend, memory = agent(tmp_path, words)
    done = loop.run("保存して")
    assert done.status == "done" and done.report == "保存しました"
    clicks = [a for a in loop.hands.actions if a[0] == "click"]
    assert clicks == [("click", (500, 250, 1))]
    kinds = [e["kind"] for e in memory.entries()]
    assert kinds[:2] == ["request", "move"] and "did" in kinds and "outcome" in kinds
    # モデルの「うまくいった」だけでは絵を覚えない（覚えるのは人が決めた場所だけ）
    assert not memory.spots_for("「保存」ボタン")
    # 2 回目の「決める」には、前の一手が流れとして渡っている
    assert "「保存」ボタン を押す" in backend.asked[-1].text


def test_the_tree_is_given_whole_to_every_decision(tmp_path):
    words = [say(was="はじめの一手", think="終わり", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words)
    tree = memory.tree()
    tree.root.children.append(Node("a", "勤怠", children=[Node("b", "日次計算",
                                                              notes=["月次確定と間違えない"])]))
    memory.save_tree(tree)
    loop.run("勤怠をつけて")
    assert "月次確定と間違えない" in backend.asked[0].text


def test_a_question_goes_to_the_human_and_comes_back_as_context(tmp_path):
    window = FakeWindow(answers=["openceo のほう"])
    words = [say(was="はじめの一手", think="どれか分からない", do="ask",
                 question="どのアカウントですか"),
             say(was="うまくいった", think="分かった", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words, window=window)
    assert loop.run("投稿して").status == "done"
    assert window.asked[0][0] == "どのアカウントですか"
    assert "openceo のほう" in backend.asked[-1].text


def test_stopping_while_asked_ends_the_errand(tmp_path):
    window = FakeWindow(answers=[])  # 答えずに止めた
    words = [say(was="はじめの一手", think="?", do="ask", question="どれ？")]
    loop, _, memory = agent(tmp_path, words, window=window)
    assert loop.run("何か").status == "stopped"
    assert memory.entries()[-1]["status"] == "stopped"


def test_a_risky_move_waits_for_a_yes(tmp_path):
    window = FakeWindow(answers=["やめておいて"], confirm=False)
    words = [say(was="はじめの一手", think="投稿する", do="click", target="「ポストする」",
                 risky=True),
             say(was="変わらなかった", think="やめた", do="done", report="投稿しませんでした")]
    loop, backend, _ = agent(tmp_path, words, window=window)
    done = loop.run("投稿して")
    assert done.status == "done"
    assert not [a for a in loop.hands.actions if a[0] == "click"]
    assert "人が止めた" in backend.asked[-1].text


def test_what_the_human_says_midway_reaches_the_next_decision(tmp_path):
    window = FakeWindow()
    words = [say(was="はじめの一手", think="待つ", do="wait"),
             say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, backend, _ = agent(tmp_path, words, window=window)
    original = loop.sleep
    loop.sleep = lambda s: (window.pending.append("違う、右上の青いほう"), original(s))
    loop.run("投稿して")
    assert "違う、右上の青いほう" in backend.asked[-1].text


def test_a_spot_the_model_doubts_is_taught_with_the_cursor(tmp_path):
    window = FakeWindow(answers=["(120, 80)"], confirm=False)
    words = [say(was="はじめの一手", think="押す", do="click", target="歯車のアイコン"),
             '{"x": 900, "y": 900}', '{"x": 500, "y": 500}',
             say(was="うまくいった", think="終わり", do="done", report="済")]
    # 確かめで「いいえ」に寄せる
    loop, _, memory = agent(tmp_path, words, window=window,
                            answers={"はい": -5.0, "いいえ": 0.0}, check=True)
    loop.run("設定を開いて")
    assert window.asked and window.asked[0][1] is True  # カーソルで指せる問い
    assert ("click", (120, 80, 1)) in loop.hands.actions
    assert memory.spots_for("歯車のアイコン")  # 人が指した場所は絵で覚える
    assert any(e["kind"] == "teach" for e in memory.entries())


def test_the_same_failing_move_three_times_asks_the_human(tmp_path):
    click = say(was="変わらなかった", think="押す", do="click", target="「次へ」")
    first = say(was="はじめの一手", think="押す", do="click", target="「次へ」")
    point = '{"x": 500, "y": 500}'
    words = [first, point, point, click, point, point, click, point, point, click]
    window = FakeWindow(answers=[])
    loop, _, _ = agent(tmp_path, words, window=window)
    done = loop.run("進めて")
    assert done.status == "stopped"
    assert "うまくいきません" in window.asked[0][0]


def test_input_never_reaches_the_real_mouse_under_test():
    from r10.input import InputError

    with pytest.raises(InputError):
        Hands().click(1, 1)


# ---------------------------------------------------------------------------
# 夢
# ---------------------------------------------------------------------------


def test_ops_add_note_move_merge_and_drop(tmp_path):
    tree = Tree()
    got = apply(tree, [
        {"op": "add", "parent": ROOT_ID, "id": "new1", "title": "X への投稿",
         "text": "投稿は右上の青いボタン", "steps": ["Chrome", "ポストする"]},
        {"op": "add", "parent": "new1", "id": "new2", "title": "アカウントの切り替え"},
        {"op": "note", "id": "new2", "text": "左下のアイコンから"},
        {"op": "add", "parent": ROOT_ID, "id": "new3", "title": "X 投稿（重複）",
         "text": "本文は 140 字まで"},
        {"op": "merge", "id": "new3", "into": "new1"},
        {"op": "drop_note", "id": "new1", "text": "投稿は右上の青いボタン"},
        {"op": "note", "id": "nope", "text": "無い節"},
        {"op": "move", "id": "new1", "parent": "new2"},  # 自分の子の下へは移せない
    ])
    x = tree.root.children[0]
    assert [c.title for c in tree.root.children] == ["X への投稿"]
    assert x.notes == ["本文は 140 字まで"]
    assert x.how == ["Chrome", "ポストする"]
    assert x.children[0].notes == ["左下のアイコンから"]
    assert len(got.skipped) == 2


def test_dream_reads_only_what_is_new(tmp_path):
    memory = Memory(tmp_path)
    memory.write("request", errand="e1", text="X に投稿して")
    memory.write("heard", errand="e1", text="違う、右上の青いほう")
    memory.write("did", errand="e1", move="右上の青い「ポストする」 を押す")
    memory.write("outcome", errand="e1", was="うまくいった")
    memory.write("end", errand="e1", status="done", report="投稿しました")
    text = journal_text(memory.entries())
    assert "違う、右上の青いほう" in text and "投稿しました" in text
    ops = {"ops": [{"op": "add", "parent": ROOT_ID, "title": "X への投稿",
                    "text": "投稿ボタンは右上の青いもの"}]}
    backend = Scripted(words=[json.dumps(ops, ensure_ascii=False)])
    got = dream(memory, backend)
    assert got.read == 5 and got.changes
    assert "投稿ボタンは右上の青いもの" in memory.tree().render()
    assert "違う、右上の青いほう" in backend.asked[0].text
    again = dream(memory, Scripted(words=[json.dumps(ops)]))
    assert again.read == 0  # 前の夢のあとに新しいことは無い


def test_old_skills_seed_the_tree_once(tmp_path):
    folder = tmp_path / "elements" / "勤怠" / "日次計算"
    folder.mkdir(parents=True)
    (folder / "element.yaml").write_text(
        "name: 日次計算\nsteps:\n  - say: 日次計算を押す\n    click: 日次計算\n",
        encoding="utf-8")
    memory = Memory(tmp_path / "memory")
    assert seed_from_old(memory, tmp_path) == 1
    assert seed_from_old(memory, tmp_path) == 0
    assert "日次計算を押す" in memory.tree().render()


def test_a_deaf_brain_hears_through_its_ears():
    class Deaf(Scripted):
        def modalities(self):
            return {"vision": True, "audio": False}

    head = Deaf(words=["「聞こえない」"])
    brain = Brain(head)
    assert not brain.hears
    brain.ears = Scripted(words=["「X にテストと投稿して」"])
    assert brain.hears
    assert brain.transcribe(b"RIFF....") == "X にテストと投稿して"
    assert not head.asked  # 頭には音を渡していない


def test_pointing_in_answer_to_any_question_presses_there(tmp_path):
    window = FakeWindow(answers=["(640, 120)"])
    words = [say(was="はじめの一手", think="Codex を押す", do="ask", question="どこですか"),
             say(was="うまくいった", think="開いた", do="done", report="開きました")]
    loop, backend, memory = agent(tmp_path, words, window=window)
    assert loop.run("Codex を開いて").status == "done"
    assert ("click", (640, 120, 1)) in loop.hands.actions
    assert "人が教えた場所 (640, 120) を押した" in backend.asked[-1].text
    assert any(e["kind"] == "teach" for e in memory.entries())


def test_pointing_while_working_is_pressed_before_the_next_decision(tmp_path):
    window = FakeWindow()
    window.pending.append("(300, 200)")
    words = [say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, backend, _ = agent(tmp_path, words, window=window)
    loop.run("何か")
    assert loop.hands.actions[0] == ("click", (300, 200, 1))
    assert window.previews == [(300, 200)]  # 押す前に印を見せた
    assert "人が教えた場所 (300, 200) を押した" in backend.asked[0].text


def test_a_spot_the_human_pointed_is_named_after_what_the_model_wanted(tmp_path):
    window = FakeWindow(answers=["(50, 60)"], confirm=False)
    words = [say(was="はじめの一手", think="押す", do="click", target="「Codex」の項目"),
             '{"x": 900, "y": 900}', '{"x": 900, "y": 900}',
             say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, _, memory = agent(tmp_path, words, window=window,
                            answers={"はい": -5.0, "いいえ": 0.0}, check=True)
    loop.run("Codex を開いて")
    assert memory.spots_for("「Codex」の項目")


def test_every_kind_of_move_must_fill_what_it_needs():
    variants = {v["properties"]["do"]["const"]: v for v in M.SCHEMA["anyOf"]}
    assert set(variants) == set(M.VERBS)
    assert "target" in variants[M.CLICK]["required"]
    assert variants[M.CLICK]["properties"]["target"]["minLength"] == 1
    assert "text" in variants[M.TYPE]["required"]
    assert "question" in variants[M.ASK]["required"]


def test_a_right_click_pointed_while_working_is_a_right_click(tmp_path):
    window = FakeWindow()
    window.pending.append("右クリック (300, 200)")
    words = [say(was="うまくいった", think="メニューが出た", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words, window=window)
    loop.run("何か")
    assert loop.hands.actions[0] == ("click", (300, 200, 1, "right"))
    assert "(300, 200) を右クリック" in backend.asked[0].text
    assert any(e.get("how") == "右クリック" for e in memory.entries())


def test_a_double_click_answer_to_where_is_pressed_twice(tmp_path):
    window = FakeWindow(answers=["ダブルクリック (70, 80)"])
    words = [say(was="はじめの一手", think="開く", do="click", target="フォルダのアイコン"),
             "わからない",  # 場所を言えない
             say(was="うまくいった", think="開いた", do="done", report="済")]
    loop, _, memory = agent(tmp_path, words, window=window)
    assert loop.run("フォルダを開いて").status == "done"
    assert ("click", (70, 80, 2)) in loop.hands.actions
    assert memory.spots_for("フォルダのアイコン")


# ---------------------------------------------------------------------------
# 2026-10-04 の堂々巡り（Codex の見出しを押し続けた）から入れた決まり
# ---------------------------------------------------------------------------


class Flicker:
    """押すたびに画面が変わる目（変わったことを確かめるため）。"""

    def __init__(self):
        self.count = 0

    def __call__(self) -> Frame:
        self.count += 1
        image = Image.new("RGB", (1000, 500), "white")
        if self.count % 2:
            image.paste((0, 0, 0), (0, 0, 1000, 250))  # 半分を塗る
        return Frame(image)


def test_after_something_changed_it_asks_whether_the_errand_is_finished(tmp_path):
    words = [say(was="はじめの一手", think="Codex を押す", do="click", target="Codex のアイコン"),
             '{"x": 500, "y": 900}', '{"x": 500, "y": 900}']  # 次の「決める」は呼ばれない
    loop, backend, memory = agent(tmp_path, words,
                                  answers={"もう済んでいる": 0.0, "まだ済んでいない": -5.0})
    loop.eyes = Flicker()
    done = loop.run("Codex を前に出して")
    assert done.status == "done"
    assert len([a for a in loop.hands.actions if a[0] == "click"]) == 1
    assert any(e["kind"] == "finished" and e["done"] for e in memory.entries())


def test_nothing_is_asked_about_finishing_before_anything_was_done(tmp_path):
    words = [say(was="はじめの一手", think="終わり", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words,
                                  answers={"もう済んでいる": 0.0, "まだ済んでいない": -5.0})
    assert loop.run("何か").status == "done"
    kinds = [e["kind"] for e in memory.entries()]
    # 決める前には聞かない。聞いたのは、モデルの「済んだ」を確かめた 1 回だけ（D-076）
    assert kinds.count("finished") == 1 and kinds.index("move") < kinds.index("finished")


def test_same_place_three_times_is_not_pressed_even_if_the_model_says_it_worked(tmp_path):
    click = say(was="うまくいった", think="押す", do="click", target="「Codex」の見出し")
    first = say(was="はじめの一手", think="押す", do="click", target="「Codex」の見出し")
    point = '{"x": 77, "y": 88}'
    words = [first, point, point, click, point, point, click, point, point]
    window = FakeWindow(answers=[])
    loop, _, memory = agent(tmp_path, words, window=window)
    loop.eyes = Flicker()  # 画面は毎回変わる（だから「効かなかった」の歯止めは働かない）
    done = loop.run("Codex をクリックして前面に出して")
    assert len([a for a in loop.hands.actions if a[0] == "click"]) == 2  # 3 回目は押さない
    assert "続けて押そうとしています" in window.asked[0][0]
    assert any(e["kind"] == "loop" for e in memory.entries())
    assert done.status == "stopped"


def test_an_unchanged_screen_is_not_a_success(tmp_path):
    words = [say(was="はじめの一手", think="押す", do="click", target="見出し"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words)  # 画面は真っ白のまま
    loop.run("何か")
    # 次の一手を決める前に、モデルに「画面が変わっていない」と伝えてある
    assert "変わらなかった（押す前と後で画面が変わっていない）" in backend.asked[-1].text
    outcome = next(e for e in memory.entries() if e["kind"] == "outcome")
    assert outcome["was"] == "変わらなかった（押す前と後で画面が変わっていない）"


def test_what_a_human_taught_is_shown_at_every_decision_and_reused(tmp_path):
    window = FakeWindow(answers=["(950, 480)"], confirm=False)
    words = [say(was="はじめの一手", think="押す", do="click", target="コーデックス"),
             '{"x": 10, "y": 10}', '{"x": 10, "y": 10}',  # 探した場所は「違う」
             say(was="うまくいった", think="もう一度", do="click", target="コーデックス"),
             say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words, window=window,
                                  answers={"はい": -5.0, "いいえ": 0.0}, check=True)
    loop.run("コーデックスを前に出して")
    second = [a.text for a in backend.asked if a.text.startswith("あなたは R10")][-1]
    assert "コーデックス … (950, 480) で人が教えた" in second
    clicks = [a for a in loop.hands.actions if a[0] == "click"]
    assert clicks == [("click", (950, 480, 1)), ("click", (950, 480, 1))]  # 探し直さない
    assert [e["by"] for e in memory.taught()] == ["人が教えた"]


def test_a_spot_the_human_confirmed_is_remembered(tmp_path):
    window = FakeWindow(confirm=True)
    words = [say(was="はじめの一手", think="押す", do="click", target="保存"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="うまくいった", think="終わり", do="done", report="済")]
    loop, _, memory = agent(tmp_path, words, window=window,
                            answers={"はい": -5.0, "いいえ": 0.0}, check=True)
    loop.run("保存して")
    assert [e["by"] for e in memory.taught()] == ["人が確かめた"]
    assert memory.spots_for("保存")


def test_a_spot_outside_the_picture_does_not_break_remembering(tmp_path):
    memory = Memory(tmp_path)
    memory.remember_spot(Image.new("RGB", (100, 50), "white"), (1495, 1058), "コーデックス")
    assert memory.spots_for("コーデックス")



# ---------------------------------------------------------------------------
# 一手ずつ見せる・会話としてつなぐ・空回り（D-074）
# ---------------------------------------------------------------------------


def test_every_kind_of_move_is_announced_before_it_is_done(tmp_path):
    words = [say(was="はじめの一手", think="右クリックする", do="right_click", target="ファイル"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="うまくいった", think="下を見る", do="scroll", direction="down",
                 target=""),
             say(was="うまくいった", think="打つ", do="type", text="hello", risky=False),
             say(was="うまくいった", think="確定", do="key", keys="enter", risky=False),
             say(was="うまくいった", think="終わり", do="done", report="済")]
    window = FakeWindow()
    loop, _, _ = agent(tmp_path, words, window=window)
    loop.eyes = Flicker()
    assert loop.run("何か").status == "done"
    kinds = [plan.do for plan in window.plans]
    assert kinds == ["right_click", "scroll", "type", "key"]
    assert window.plans[0].line == "ファイル を右クリックします"
    assert window.plans[1].point == (500, 250)  # 画面の真ん中で回す
    assert "↓" not in window.plans[1].line and "下へスクロール" in window.plans[1].line
    # やった一手はどれも記録帳に残り、結果があとから書き足される
    assert [window.records[n].do for n in sorted(window.records)] == kinds
    assert window.records[1].crop  # 押した場所の周りの絵
    assert window.records[1].outcome == "うまくいった"


def test_saying_no_to_an_announced_move_skips_it_and_asks(tmp_path):
    window = FakeWindow(answers=["右上の青いほう"], verdicts=["skip"])
    words = [say(was="はじめの一手", think="押す", do="click", target="保存"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="はじめの一手", think="終わり", do="done", report="済")]
    loop, backend, _ = agent(tmp_path, words, window=window)
    loop.run("保存して")
    assert not [a for a in loop.hands.actions if a[0] == "click"]
    assert window.asked[0][0] == "では、どうしますか？"
    assert "右上の青いほう" in backend.asked[-1].text


def test_three_scrolls_the_same_way_stop_to_ask_and_then_count_again(tmp_path):
    scroll = say(was="うまくいった", think="探す", do="scroll", direction="down", target="")
    first = say(was="はじめの一手", think="探す", do="scroll", direction="down", target="")
    words = [first, scroll, scroll, scroll, scroll,
             say(was="うまくいった", think="終わり", do="done", report="済")]
    window = FakeWindow(answers=["もう少しスクロールして"])
    loop, _, _ = agent(tmp_path, words, window=window)
    loop.eyes = Flicker()
    loop.run("mind-atlas を探して")
    scrolls = [a for a in loop.hands.actions if a[0] == "scroll"]
    assert "同じ向きに 3 回スクロールしました" in window.asked[0][0]
    assert len(scrolls) == 4  # 3 回 → 4 回目の前に聞く（答えで数え直し）→ もう 1 回
    assert len(window.asked) == 1


def test_where_it_looks_is_shown_while_finding_a_spot(tmp_path):
    words = [say(was="はじめの一手", think="押す", do="click", target="保存"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="はじめの一手", think="終わり", do="done", report="済")]
    window = FakeWindow()
    loop, _, _ = agent(tmp_path, words, window=window, answers={"はい": 0.0, "いいえ": -5.0},
                       check=True)
    loop.run("保存して")
    notes = [note for _area, note in window.looks]
    assert "保存 を画面全体から探しています" in notes
    zoom = next(area for area, note in window.looks if "拡大して" in note)
    assert zoom == (333, 167, 666, 333)  # 画面の 1/3 を、押す点のまわりで
    assert any("確かめています" in note for note in notes)


def test_the_finish_line_comes_from_the_loadset(tmp_path):
    words = [say(was="はじめの一手", think="押す", do="click", target="Codex"),
             '{"x": 500, "y": 900}', '{"x": 500, "y": 900}',
             say(was="うまくいった", think="終わり", do="done", report="済")]
    answers = {"もう済んでいる": 0.0, "まだ済んでいない": -1.2}  # 差 1.2 で「済んでいる」
    for margin, finished in ((2.0, False), (1.0, True)):
        loop, _, memory = agent(tmp_path / str(margin), list(words), answers=answers)
        loop.eyes = Flicker()
        loop.finished_margin = margin
        done = loop.run("Codex を前に出して")
        assert (done.report == "済みました（Codex を前に出して）") is finished


def test_a_continuation_carries_the_earlier_errand_and_the_talk(tmp_path):
    words = [say(was="はじめの一手", think="終わり", do="done", report="済")]
    loop, backend, memory = agent(tmp_path, words)
    loop.run("mind-atlas を開いて（続き: 次は毎日のレポート）",
             earlier=["1. タスクバーの Codex を押す → うまくいった"],
             talk=["人: Codex を前に出して", "R10: 済みました"])
    prompt = backend.asked[0].text
    assert "（前の依頼の流れ）" in prompt and "タスクバーの Codex を押す" in prompt
    assert "R10: 済みました" in prompt
    assert any(e.get("resumed") for e in memory.entries() if e["kind"] == "request")


def test_a_pause_that_ends_in_stop_ends_the_errand(tmp_path):
    class Paused(FakeWindow):
        def hold(self):
            return False  # 一時停止のあいだに止められた

    words = [say(was="はじめの一手", think="押す", do="click", target="保存")]
    loop, _, _ = agent(tmp_path, words, window=Paused())
    assert loop.run("保存して").status == "stopped"
    assert not loop.hands.actions


def test_a_taught_procedure_goes_into_the_tree_by_name(tmp_path):
    memory = Memory(tmp_path)
    count = memory.learn_procedure("毎日のレポートを Codex に頼む",
                                   ["1. タスクバーの Codex を押す（(1495, 1058) 人が教えた場所） → "
                                    "うまくいった", "2. 「mind-atlas」を押す"], note="10/04 に教わった")
    assert count == 2
    text = memory.tree().render()
    assert "教わった手順" in text and "毎日のレポートを Codex に頼む" in text
    assert "タスクバーの Codex を押す（(1495, 1058) 人が教えた場所） → 「mind-atlas」を押す" in text


def test_a_restated_objection_drops_the_announced_move_without_asking_again(tmp_path):
    window = FakeWindow(verdicts=["rethink"])
    words = [say(was="はじめの一手", think="押す", do="click", target="保存"),
             '{"x": 500, "y": 500}', '{"x": 500, "y": 500}',
             say(was="はじめの一手", think="終わり", do="done", report="済")]
    loop, backend, _ = agent(tmp_path, words, window=window)
    loop.run("保存して")
    assert not [a for a in loop.hands.actions if a[0] == "click"]
    assert not window.asked  # 人はもう言い直しているので、聞き直さない
    assert "人が言い直したのでやめた" in backend.asked[-1].text


def test_losing_the_head_ends_the_errand_instead_of_asking_the_person(tmp_path):
    from r10.judge.backend import JudgeGone

    class Gone(Scripted):
        def say(self, ask, *, limit=200, schema=None):
            raise JudgeGone("判定器（http://127.0.0.1:8089）につながりません: [WinError 10061]")

    window = FakeWindow()
    loop, _, memory = agent(tmp_path, [], window=window)
    loop.brain = Brain(Gone())
    done = loop.run("mind-atlas を探して")
    assert done.status == "error" and "頭（モデル）につながらなくなりました" in done.report
    assert "10061" in done.report
    assert not window.asked  # 人に答えようのない質問をしない
    assert not [e for e in memory.entries() if e["kind"] == "ask"]


def test_a_lost_head_is_not_read_as_a_spot_not_found():
    from r10.judge.backend import JudgeGone, JudgeUnavailable

    class Fails(Scripted):
        def __init__(self, error):
            super().__init__()
            self.error = error

        def say(self, ask, *, limit=200, schema=None):
            raise self.error

    with pytest.raises(JudgeGone):
        Brain(Fails(JudgeGone("つながりません"))).where(b"png", "保存")
    assert Brain(Fails(JudgeUnavailable("400 を返しました"))).where(b"png", "保存") is None


# ---------------------------------------------------------------------------
# 「済んだ」を確かめる・スクロールの量（D-076）
# ---------------------------------------------------------------------------


def test_a_done_the_screen_does_not_back_is_looked_at_again_then_asked(tmp_path):
    done = say(was="はじめの一手", think="もう前に出ている", do="done", report="前に出ています")
    class Window(FakeWindow):
        def confirm(self, text, spot=None):
            self.said.append(text)
            return len(self.said) > 1  # 1 回目は「まだ」、2 回目は「済んでいる」

    window = Window()
    words = [done, done, say(was="はじめの一手", think="押す", do="click", target="Codex"),
             '{"x": 500, "y": 900}', '{"x": 500, "y": 900}',
             say(was="うまくいった", think="済んだ", do="done", report="前に出しました")]
    answers = {"もう済んでいる": -5.0, "まだ済んでいない": 0.0}  # 2 択では、はっきり「まだ」
    loop, backend, memory = agent(tmp_path, words, window=window, answers=answers)
    result = loop.run("コーデックスを前面に出して")
    # 1 回目の「済んだ」は見直させ、2 回目は人に聞いた（人は「まだ」）。それで押しに行った
    assert window.said == ["済んだと思いますが、画面を見ると確信が持てません。"
                           "頼まれたことは、もう済んでいますか？"] * 2
    assert [a[0] for a in loop.hands.actions].count("click") == 1
    prompts = [a.text for a in backend.asked if a.text.startswith("あなたは R10")]
    assert "まだ済んでいないようだった" in prompts[1] and "人: まだ済んでいない" in prompts[2]
    assert [e["times"] for e in memory.entries() if e["kind"] == "doubted_done"] == [1, 2, 3]
    assert result.status == "done" and result.report == "前に出しました"  # 最後は人が「済んでいる」


def test_a_done_before_anything_happened_is_checked_with_the_person(tmp_path):
    words = [say(was="はじめの一手", think="もう前に出ている", do="done", report="前に出ています")]
    window = FakeWindow()
    loop, _, _ = agent(tmp_path, words, window=window,
                       answers={"もう済んでいる": 0.0, "まだ済んでいない": -3.0})
    assert loop.run("コーデックスを前面に出して").report == "前に出ています"
    # 2 択も「済んでいる」と言うが、何もしないうちの「済んだ」は人に確かめる
    assert window.said == ["まだ何もしていませんが、もう済んでいるように見えます（前に出ています）。"
                           "これで終わりにしてよいですか？"]


def test_a_done_after_some_work_that_the_screen_backs_ends_at_once(tmp_path):
    words = [say(was="はじめの一手", think="押す", do="click", target="Codex"),
             '{"x": 500, "y": 900}', '{"x": 500, "y": 900}',
             say(was="うまくいった", think="前に出た", do="done", report="前に出しました")]
    window = FakeWindow()
    loop, _, _ = agent(tmp_path, words, window=window,
                       answers={"もう済んでいる": 0.0, "まだ済んでいない": -0.3})
    assert loop.run("コーデックスを前面に出して").report == "前に出しました"
    assert not window.said  # 迷いが小さければ、モデルの「済んだ」を信じる


def test_the_model_says_how_far_to_scroll(tmp_path):
    words = [say(was="はじめの一手", think="大きく下へ", do="scroll", direction="down", amount=12,
                 target=""),
             say(was="うまくいった", think="終わり", do="done", report="済")]
    window = FakeWindow()
    loop, _, _ = agent(tmp_path, words, window=window)
    loop.run("mind-atlas を探して")
    assert ("scroll", ("down", 12)) in loop.hands.actions
    assert window.plans[0].amount == 12 and "（12 目盛り）" in window.plans[0].line
    assert M.Move.of({"do": "scroll", "direction": "up", "amount": 99}).amount == 15
    assert M.Move.of({"do": "scroll", "direction": "up"}).amount == 3
    scroll = next(v for v in M.SCHEMA["anyOf"] if v["properties"]["do"]["const"] == "scroll")
    assert "amount" in scroll["required"]


def test_a_reply_says_whether_it_was_really_work():
    from r10.loop.brain import REPLY_SCHEMA

    brain = Brain(Scripted(words=['{"work": true, "reply": "わかりました。やります"}',
                                  '{"work": false, "reply": "どういたしまして"}', "こんにちは"]))
    assert brain.reply("コーデックスを前面に出して").work
    thanks = brain.reply("ありがとう")
    assert not thanks.work and thanks.text == "どういたしまして"
    assert brain.reply("やあ").text == "こんにちは"  # 形を縛れない相手は、書いたものを返事に
    assert REPLY_SCHEMA["required"] == ["work", "reply"]


def test_the_routing_question_says_what_r10_is_and_how_to_tell():
    from r10.loop.brain import INTENTS, TEACH_END

    backend = Scripted(answers={INTENTS[TEACH_END]: 0.0})
    intent = Brain(backend).classify("これで終わり。今のを覚えて", ["人: 今から教えるね"],
                                     teaching=True)
    asked = backend.asked[-1].text
    assert intent.kind == TEACH_END
    assert "このパソコンの画面を操作する AI 社員" in asked and "教え終わりの合図" in asked
    assert "「メモ」「保存」「覚え」があっても" in asked
    Brain(backend).classify("ありがとう")
    assert INTENTS[TEACH_END] not in backend.asked[-1].text  # 教える時間でなければ出さない
