"""実行のあと — 済んだかを聞き、済んでいなければ直す（AGENT_PLAN の 4〜6）。

画面もモデルも要らない。台本の判定器と、本物のフォルダだけ。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import yaml

from r10.agent import aftermath, knowledge
from r10.agent.aftermath import (CANT_PRESS, DONE, END, GIVE_UP, NOT_DONE, NOWHERE,
                                 POINT, RERUN, THEIRS, UPPER, WRONG_WAY, patched)
from r10.agent.record import Draft
from r10.agent.resident import Resident
from r10.agent.trail import Trail
from r10.judge import Judge, Scripted
from r10.studio.answer import Reply
from r10.studio.model import ELEMENT_FILE, PROGRAM_FILE, Workspace


def workspace(tmp_path: Path) -> Workspace:
    """勤怠管理 / {日次処理, 月次処理}、経費精算。日次処理が呼ぶスキルが 1 つ。"""
    programs = tmp_path / "programs"
    group = programs / "勤怠管理"
    for name in ("日次処理", "月次処理"):
        folder = group / name
        folder.mkdir(parents=True)
        (folder / PROGRAM_FILE).write_text(f'"""{name}"""\n\nログイン()\n',
                                           encoding="utf-8")
    other = programs / "経費精算"
    other.mkdir()
    (other / PROGRAM_FILE).write_text('"""経費精算"""\n\n精算する()\n', encoding="utf-8")
    skill = tmp_path / "elements" / "socia" / "ログイン"
    skill.mkdir(parents=True)
    (skill / ELEMENT_FILE).write_text(yaml.safe_dump({
        "name": "socia.ログイン", "title": "ログイン", "options": {"ocr": "windows"},
        "steps": [{"say": "窓を出す", "window": {"title": "Socia"}},
                  {"say": "ログインを押す", "click": "ログイン", "timeout": 5}],
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    # 呼ぶものを直下に置く（揃っていないプログラムは候補にならない、D-066）
    for name in ("日次処理", "月次処理"):
        (group / name / "ログイン.ref").write_text("elements/socia/ログイン\n",
                                                  encoding="utf-8")
    keihi = tmp_path / "elements" / "keihi" / "精算する"
    keihi.mkdir(parents=True)
    (keihi / ELEMENT_FILE).write_text(
        "name: keihi.精算する\ntitle: 精算する\nsteps:\n"
        "  - say: 精算を押す\n    click: 精算\n", encoding="utf-8")
    (other / "精算する.ref").write_text("elements/keihi/精算する\n", encoding="utf-8")
    return Workspace.load(tmp_path)


def resident(tmp_path: Path, *, replies=(), answers=None, words=(), approve=True,
             point=None, said="勤怠を締めて", wav=None) -> Resident:
    space = workspace(tmp_path)
    queue = list(replies)
    agent = Resident(
        space, judge=Judge(Scripted(answers=dict(answers or {}), words=list(words))),
        trail=Trail(tmp_path), look=lambda: b"PNG",
        ask=lambda q, c, n, picture=None: (agent.asked.append((q, list(c), n)),
                             queue.pop(0) if queue else Reply(stopped=True))[1],
        tell=lambda m: agent.told.append(m),
        approve=lambda title, detail: (agent.approvals.append((title, detail)), approve)[1],
        point=point)
    agent.asked, agent.told, agent.approvals = [], [], []
    agent.begin(wav, b"PNG", said="" if wav else said)
    if wav:
        agent.errand.said = "（書き起こし）"
    agent.errand.ran = tmp_path / "programs" / "勤怠管理" / "日次処理"
    agent.errand.at = tmp_path / "programs" / "勤怠管理"
    return agent


def result(status="ok", failure=None, program="勤怠管理.日次処理"):
    return SimpleNamespace(program=program, status=status, summary="",
                           outputs={"状態": "本確"}, failure=failure or {})


# --- 4. 済んだか ---------------------------------------------------------------


def test_a_finished_run_is_reported_and_closes_the_errand(tmp_path: Path):
    agent = resident(tmp_path, answers={DONE: 5.0})
    act = aftermath.settle(agent, result())
    assert act.kind == "done" and not agent.busy
    assert agent.told and "済みました" in agent.told[0]


def test_the_judge_is_asked_even_when_r10_thinks_it_failed(tmp_path: Path):
    """**r10 が失敗と分かっていても必ず聞く**（利用者の指示）。"""
    agent = resident(tmp_path, answers={DONE: 5.0})
    act = aftermath.settle(agent, result("failed", {"reason": "verify_failed"}))
    assert act.kind == "done"
    asked = agent.judge.backend.asked
    assert any("途中で止まった" in ask.text for ask in asked)  # 結果は渡している


def test_what_the_judge_sees_is_the_screen_after_the_run(tmp_path: Path):
    agent = resident(tmp_path, answers={DONE: 5.0})
    aftermath.settle(agent, result())
    real = [ask for ask in agent.judge.backend.asked if "依頼は果たせましたか" in ask.text]
    assert real and real[0].images == (b"PNG",)
    assert "状態=本確" in real[0].text  # 返り値も渡る


def test_a_stopped_run_is_not_judged(tmp_path: Path):
    agent = resident(tmp_path, answers={DONE: 5.0})
    act = aftermath.settle(agent, result("stopped"))
    assert act.kind == "done" and not agent.judge.backend.asked


def test_when_the_judge_cannot_tell_the_person_is_asked(tmp_path: Path):
    agent = resident(tmp_path, answers={aftermath.CANT_TELL: 5.0},
                     replies=[Reply(choice=DONE)])
    act = aftermath.settle(agent, result())
    assert act.kind == "done"
    assert agent.asked and agent.asked[0][1] == [DONE, NOT_DONE]


def test_someone_elses_problem_is_reported_and_closed(tmp_path: Path):
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, THEIRS: 5.0})
    act = aftermath.settle(agent, result("failed"))
    assert act.kind == "done" and not agent.busy
    assert "相手側" in agent.told[0]


def test_a_voice_request_is_judged_by_its_voice_only(tmp_path: Path):
    agent = resident(tmp_path, answers={DONE: 5.0}, wav=b"RIFFvoice")
    aftermath.settle(agent, result())
    for ask in agent.judge.backend.asked[1:]:
        assert "書き起こし" not in ask.text
    real = [ask for ask in agent.judge.backend.asked if "依頼は果たせましたか" in ask.text]
    assert real[0].audio == (b"RIFFvoice",)


# --- 5. A 道を間違えた --------------------------------------------------------


def _wrong(**kw):
    return dict(answers={NOT_DONE: 5.0, WRONG_WAY: 5.0}, **kw)


def test_the_right_sibling_is_learned_and_run(tmp_path: Path):
    agent = resident(tmp_path, words=["勤怠を締めるなら月次処理を選ぶ"],
                     replies=[Reply(choice="月次処理")], **_wrong())
    # 札は describe() の形。人が押すのはその文字列
    agent._ask = _picker(agent, "月次処理")
    act = aftermath.settle(agent, result("failed"))
    assert act.kind == "run" and act.program.folder.name == "月次処理"
    notes = knowledge.load(tmp_path / "programs" / "勤怠管理")
    assert notes and notes[-1].text == "勤怠を締めるなら月次処理を選ぶ"
    assert any(e.kind == "teach" for e in agent.trail.entries())


def _picker(agent, starts: str):
    def ask(question, choices, note):
        agent.asked.append((question, list(choices), note))
        for choice in choices:
            if choice.startswith(starts):
                return Reply(choice=choice)
        return Reply(stopped=True)
    return ask


def test_the_program_that_failed_is_not_offered_again(tmp_path: Path):
    agent = resident(tmp_path, **_wrong())
    agent._ask = _picker(agent, "月次処理")
    aftermath.settle(agent, result("failed"))
    offered = agent.asked[-1][1]
    assert not any(c.startswith("日次処理") for c in offered)
    assert UPPER in offered and NOWHERE in offered


def test_going_up_asks_again_one_level_higher(tmp_path: Path):
    agent = resident(tmp_path, **_wrong())
    picks = iter([UPPER, "経費精算"])

    def ask(question, choices, note):
        agent.asked.append((question, list(choices), note))
        want = next(picks)
        return Reply(choice=next(c for c in choices if c.startswith(want)))

    agent._ask = ask
    act = aftermath.settle(agent, result("failed"))
    assert act.kind == "run" and act.program.folder.name == "経費精算"
    assert knowledge.load(tmp_path / "programs")  # 根（programs/）に覚えた
    assert UPPER not in agent.asked[-1][1]  # いちばん上にはもう上が無い


def test_being_told_in_words_learns_and_walks_again(tmp_path: Path):
    agent = resident(tmp_path, words=["締めは月次のほう"],
                     replies=[Reply(text="締めは月次のほうだよ")], **_wrong())
    act = aftermath.settle(agent, result("failed"))
    assert act.kind == "again"
    assert agent.errand.at == tmp_path / "programs" / "勤怠管理"
    assert knowledge.load(tmp_path / "programs" / "勤怠管理")[-1].text == "締めは月次のほう"


def test_nowhere_in_the_tree_turns_into_making(tmp_path: Path):
    agent = resident(tmp_path, replies=[Reply(choice=NOWHERE)], **_wrong())
    assert aftermath.settle(agent, result("failed")).kind == "make"


def test_what_a_voice_errand_learns_is_written_from_the_voice(tmp_path: Path):
    agent = resident(tmp_path, words=["月次を選ぶ"], wav=b"RIFFvoice", **_wrong())
    agent._ask = _picker(agent, "月次処理")
    aftermath.settle(agent, result("failed"))
    wrote = [a for a in agent.judge.backend.asked if "書き留めて" in a.text]
    assert wrote and wrote[-1].audio == (b"RIFFvoice",)
    assert "書き起こし" not in wrote[-1].text


# --- 6. B 押せなかった --------------------------------------------------------


def _press_failure(tmp_path: Path) -> dict:
    file = tmp_path / "elements" / "socia" / "ログイン" / ELEMENT_FILE
    return {"element": "socia.ログイン", "folder": str(file.parent), "file": str(file),
            "step": 2, "verb": "click", "argument": "ログイン", "say": "ログインを押す",
            "reason": "not_found", "detail": "✗ 見つかりません"}


def _draft(step, pictures=None):
    return Draft(steps=[step], pictures=dict(pictures or {}))


def test_pointing_fixes_the_step_after_approval(tmp_path: Path):
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=POINT), Reply(choice=END)],
                     point=lambda _why: _draft({"say": "x", "click": "サインイン"}))
    act = aftermath.settle(agent, result("failed", _press_failure(tmp_path)))
    assert act.kind == "done"
    body = yaml.safe_load((tmp_path / "elements" / "socia" / "ログイン" /
                           ELEMENT_FILE).read_text(encoding="utf-8"))
    step = body["steps"][1]
    assert step["click"] == "サインイン"
    assert step["say"] == "ログインを押す" and step["timeout"] == 5  # 添え物は残す
    assert len(agent.approvals) == 1


def test_a_picture_lands_next_to_the_skill_with_a_free_name(tmp_path: Path):
    folder = tmp_path / "elements" / "socia" / "ログイン"
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=POINT), Reply(choice=RERUN)],
                     point=lambda _why: _draft({"image": "部品1"}, {"部品1": b"PNGDATA"}))
    act = aftermath.settle(agent, result("failed", _press_failure(tmp_path)))
    assert act.kind == "run"  # もう一度実行する
    assert (folder / "直した部品1.png").read_bytes() == b"PNGDATA"
    body = yaml.safe_load((folder / ELEMENT_FILE).read_text(encoding="utf-8"))
    assert body["steps"][1]["image"] == "直した部品1"


def test_nothing_changes_without_approval(tmp_path: Path):
    file = tmp_path / "elements" / "socia" / "ログイン" / ELEMENT_FILE
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=POINT)], approve=False,
                     point=lambda _why: _draft({"click": "サインイン"}))
    before = file.read_text(encoding="utf-8") if file.exists() else None
    agent.workspace = workspace(tmp_path / "again")  # 別の木でも同じ
    agent.errand.ran = None
    failure = _press_failure(tmp_path)
    aftermath.settle(agent, result("failed", failure))
    assert file.read_text(encoding="utf-8") == before
    assert not list(file.parent.glob("直した部品*.png"))


def test_words_given_before_pointing_are_kept(tmp_path: Path):
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(text="右上の青いボタン"), Reply(choice=POINT),
                              Reply(choice=END)],
                     point=lambda _why: _draft({"click": "サインイン"}))
    aftermath.settle(agent, result("failed", _press_failure(tmp_path)))
    assert "右上の青いボタン" in agent.asked[1][2]  # 2 回目の窓に「受け取った補足」
    assert agent.approvals  # 補足のあとでも、数えて直すところまで進む


def test_the_cursor_is_asked_again_when_it_did_not_move(tmp_path: Path):
    tries = []

    def point(_why):
        tries.append(1)
        return None if len(tries) < 2 else _draft({"click": "サインイン"})

    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=POINT), Reply(choice=END)], point=point)
    aftermath.settle(agent, result("failed", _press_failure(tmp_path)))
    assert len(tries) == 2 and agent.approvals


def test_giving_up_closes_without_changing_anything(tmp_path: Path):
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=GIVE_UP)])
    act = aftermath.settle(agent, result("failed", _press_failure(tmp_path)))
    assert act.kind == "done" and not agent.approvals


def test_patching_keeps_the_window_modifier(tmp_path: Path):
    file = tmp_path / "e.yaml"
    file.write_text(yaml.safe_dump({"name": "a", "steps": [
        {"say": "押す", "click": "旧", "window": "Socia"}]}, allow_unicode=True),
        encoding="utf-8")
    body, before, after = patched(file, 1, "click", {"image": "部品1"},
                                  pictures={"部品1": b"x"})
    step = yaml.safe_load(body)["steps"][0]
    assert step == {"say": "押す", "image": "直した部品1", "window": "Socia"}
    assert "旧" in before and "直した部品1" in after


# --- ナレッジの手入れ ---------------------------------------------------------


def test_knowledge_over_the_limit_is_compacted_and_the_original_kept(tmp_path: Path):
    folder = tmp_path / "programs" / "勤怠管理"
    folder.mkdir(parents=True)
    for index in range(30):
        knowledge.add(folder, f"元の言葉{index}", "長い覚え書き" * 8 + str(index))
    assert knowledge.size(folder) > knowledge.LIMIT
    judge = Judge(Scripted(words=["- 月末は月次処理\n- 日次は毎朝"]))
    assert knowledge.compact(judge, folder)
    assert [n.text for n in knowledge.load(folder)] == ["月末は月次処理", "日次は毎朝"]
    archived = yaml.safe_load((folder / knowledge.ARCHIVE).read_text(encoding="utf-8"))
    assert len(archived) == 30 and archived[0]["said"] == "元の言葉0"


def test_a_short_folder_is_left_alone(tmp_path: Path):
    folder = tmp_path / "programs" / "x"
    folder.mkdir(parents=True)
    knowledge.add(folder, "短い", "短い")
    assert not knowledge.compact(Judge(Scripted(words=["- 何か"])), folder)


def test_a_bad_compaction_changes_nothing(tmp_path: Path):
    folder = tmp_path / "programs" / "x"
    folder.mkdir(parents=True)
    for index in range(30):
        knowledge.add(folder, "x", "長い覚え書き" * 8 + str(index))
    assert not knowledge.compact(Judge(Scripted(words=["箇条書きではない返事"])), folder)
    assert len(knowledge.load(folder)) == 30


def test_one_note_can_be_removed_and_is_kept_aside(tmp_path: Path):
    folder = tmp_path / "programs" / "x"
    folder.mkdir(parents=True)
    first = knowledge.add(folder, "a", "間違って覚えた")
    knowledge.add(folder, "b", "正しい")
    gone = knowledge.remove(folder, first.at.isoformat(timespec="seconds"))
    assert gone is not None and gone.text == "間違って覚えた"
    assert [n.text for n in knowledge.load(folder)] == ["正しい"]
    assert "間違って覚えた" in (folder / knowledge.ARCHIVE).read_text(encoding="utf-8")


# --- D-062: どこの操作かを見せる。要らない手順は消せる --------------------------


def test_the_failed_step_is_shown_with_its_picture_and_place(tmp_path: Path):
    from r10.agent.record import SHOTS, shot_name

    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0})
    failure = _press_failure(tmp_path)
    shots = Path(failure["file"]).parent / SHOTS
    shots.mkdir()
    (shots / shot_name(2)).write_bytes(b"PNG-at-recording")
    seen: dict = {}

    def ask(question, choices, note, picture=None):
        seen.update(choices=choices, note=note, picture=picture)
        return Reply(choice=GIVE_UP)

    agent._ask = ask
    aftermath.settle(agent, result("failed", failure))
    assert seen["picture"] == b"PNG-at-recording"
    assert "全 2 手中 2 手目「ログインを押す」" in seen["note"]
    assert "前:「窓を出す」" in seen["note"]
    assert aftermath.DROP in seen["choices"]


def test_a_step_that_was_never_needed_can_be_removed(tmp_path: Path):
    """「0 を押す」はタスクバーのクリックだった。直すのではなく消す。"""
    from r10.agent.record import SHOTS, shot_name

    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=aftermath.DROP), Reply(choice=END)])
    failure = _press_failure(tmp_path)
    failure["step"] = 1
    file = Path(failure["file"])
    shots = file.parent / SHOTS
    shots.mkdir()
    (shots / shot_name(1)).write_bytes(b"one")
    (shots / shot_name(2)).write_bytes(b"two")
    act = aftermath.settle(agent, result("failed", failure))
    assert act.kind == "done" and agent.approvals[0][0] == "手順を消す"
    body = yaml.safe_load(file.read_text(encoding="utf-8"))
    assert [s["say"] for s in body["steps"]] == ["ログインを押す"]
    assert (shots / shot_name(1)).read_bytes() == b"two"  # 絵の番号も詰めた
    assert not (shots / shot_name(2)).exists()


def test_nothing_is_removed_without_approval(tmp_path: Path):
    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=aftermath.DROP)], approve=False)
    failure = _press_failure(tmp_path)
    file = Path(failure["file"])
    before = file.read_text(encoding="utf-8")
    aftermath.settle(agent, result("failed", failure))
    assert file.read_text(encoding="utf-8") == before


def test_a_stuck_skill_can_be_handed_to_chatgpt_with_everything_it_needs(tmp_path: Path):
    """ChatGPT が作ったスキルは ChatGPT に直してもらう。記録とスキルを 1 通にする。"""
    from r10.agent.record import SHOTS, shot_name

    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(text="右上の青いボタンです"),
                              Reply(choice=aftermath.FIX_BY_CHATGPT)])
    handed: list = []
    agent._hand_over = lambda file, text: handed.append((file, text))
    failure = _press_failure(tmp_path)
    shots = Path(failure["file"]).parent / SHOTS
    shots.mkdir()
    (shots / shot_name(2)).write_bytes(b"png")
    act = aftermath.settle(agent, result("failed", failure))
    assert act.kind == "done" and not agent.busy
    file, text = handed[0]
    assert file == Path(failure["file"])
    assert "全 2 手中 2 手目「ログインを押す」" in text
    assert "name: socia.ログイン" in text  # いまの element.yaml を丸ごと
    assert "右上の青いボタンです" in text  # 人が足したこと
    assert str(shots / shot_name(2)) in text  # 録ったときの絵の場所
    assert "勤怠を締めて" in text  # そもそもの依頼


# --- 確認のあとで止まったもの（D-069） -----------------------------------------


def test_a_stop_after_the_confirmed_step_is_never_rerun_or_rewritten(tmp_path: Path):
    """投稿（確認のあと）の後の確かめで止まったのを「押す場所」にし、手順を click に
    書き換えて「もう一度実行」で投稿の手順をもう一度通した。やり直さない。"""
    from r10.agent.aftermath import FIX_BY_CHATGPT

    agent = resident(tmp_path, answers={NOT_DONE: 5.0, CANT_PRESS: 5.0},
                     replies=[Reply(choice=END)])
    agent._hand_over = lambda *_a: None
    skill = tmp_path / "elements" / "socia" / "ログイン" / ELEMENT_FILE
    before = skill.read_text(encoding="utf-8")
    act = aftermath.settle(agent, result("failed", failure={
        "element": "socia.ログイン", "file": str(skill), "step": 2, "verb": "verify_posted",
        "say": "載ったか確かめる", "reason": "wrong_window",
        "after_confirm": "投稿する前に人に確かめる"}))
    assert act.kind == "done" and not agent.busy
    question, choices, note = agent.asked[-1]
    assert choices == [FIX_BY_CHATGPT, END]  # もう一度実行・押す場所は出さない
    assert "もう一度走らせると、同じ操作をもう一度します" in note
    assert agent.judge.backend.asked == []  # 判定器に「なぜ」を聞かない
    assert skill.read_text(encoding="utf-8") == before  # 手順を書き換えない


def test_only_pressing_steps_are_fixed_by_teaching_where_to_press():
    from r10.agent.aftermath import Report

    base = {"file": "a/element.yaml", "step": 3}
    assert Report("p", "failed", failure={**base, "verb": "click"}).pressable
    assert Report("p", "failed", failure={**base, "verb": "image"}).pressable
    assert not Report("p", "failed", failure={**base, "verb": "verify_posted"}).pressable
    assert not Report("p", "failed", failure={**base, "verb": "wait_gone"}).pressable


def test_the_screen_that_stopped_the_run_is_kept_as_a_picture(tmp_path: Path,
                                                              monkeypatch):
    """on_step は止まった手順では呼ばれない。そのままだと「何を見て止まったか」の
    絵だけが記録から抜ける（2026-11-10: verify_posted が 60 秒で止まり、最後の
    絵は投稿欄が閉じた所で、確かめていた一覧の画面が残らなかった）。"""
    from PIL import Image

    import r10.session as session_module
    from r10.input import Hands
    from r10.ocr.replay import Scripted as Ocr
    from r10.screen import Eyes, Frame
    from r10.session import Session

    folder = tmp_path / "elements" / "見る"
    folder.mkdir(parents=True)
    (folder / ELEMENT_FILE).write_text(
        "name: 見る\ntitle: 見る\nsteps:\n"
        "  - say: 出るのを待つ\n    wait: 出ません\n    timeout: 0\n",
        encoding="utf-8")
    monkeypatch.setattr(session_module, "capture",
                        lambda region=None: Frame(Image.new("RGB", (60, 40), "white"),
                                                  (0, 0)))
    session = Session(Workspace.load(tmp_path), shots=True)
    session._eyes_by_engine[None] = Eyes(Ocr(lambda _n: []), capturer=lambda region=None:
                                         Frame(Image.new("RGB", (100, 60), "white"), (0, 0)))
    session._hands = Hands(dry=True)
    result = session.try_element(folder, {})
    assert result.status == "failed"
    assert any("止まった" in path for path in result.shots)
    assert Path(result.shots[-1]).exists()  # 止まったときの画面そのもの


def test_the_run_remembers_that_it_passed_the_confirmation(tmp_path: Path):
    from PIL import Image

    from r10.input import Hands
    from r10.ocr.replay import Scripted as Ocr
    from r10.screen import Eyes, Frame
    from r10.session import Session

    folder = tmp_path / "elements" / "送る"
    folder.mkdir(parents=True)
    (folder / ELEMENT_FILE).write_text(
        "name: 送る\ntitle: 送る\nsteps:\n"
        "  - say: 送る前に確かめる\n    confirm: 送りますか\n"
        "  - say: 送る\n    key: ctrl+enter\n"
        "  - say: 送れたか見る\n    wait: 送信しました\n    timeout: 0\n",
        encoding="utf-8")
    session = Session(Workspace.load(tmp_path), shots=False, confirm=lambda _m: True)
    session._eyes_by_engine[None] = Eyes(Ocr(lambda _n: []), capturer=lambda region=None:
                                         Frame(Image.new("RGB", (100, 60), "white"), (0, 0)))
    session._hands = Hands(dry=True)
    result = session.try_element(folder, {})
    assert result.status == "failed"
    assert result.failure["after_confirm"] == "送る前に確かめる"
    assert result.failure["step"] == 3
