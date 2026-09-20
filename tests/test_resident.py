"""常駐 — 根で待ち、呼ばれたら降り、終わったら根に戻る。

木の歩き方が**実行の規則と同じ 1 本**であること（呼べるのは直下の子だけ）、
判定器を呼ぶ場所が増えていないこと、そして提案が人の承認なしに木へ入らない
ことを見る。

画面も音もモデルも要らない。台本の判定器と、本物のフォルダだけ。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from r10.agent import authoring
from r10.agent.proposals import Book, Proposal, Refused
from r10.agent.resident import TEACH, UP, WAIT, Act, Resident
from r10.agent.trail import Trail
from r10.judge import Judge, Scripted
from r10.studio.model import PROGRAM_FILE, Workspace


def workspace(tmp_path: Path) -> Workspace:
    """勤怠管理（まとまり）/ 日次処理、と 経費精算 の 2 本。"""
    programs = tmp_path / "programs"
    group = programs / "勤怠管理"
    daily = group / "日次処理"
    daily.mkdir(parents=True)
    (group / PROGRAM_FILE).write_text('"""勤怠管理"""\n\n日次処理()\n', encoding="utf-8")
    (daily / PROGRAM_FILE).write_text(
        '"""日次処理\n\n@schedule 毎日 09:00\n"""\n', encoding="utf-8")
    other = programs / "経費精算"
    other.mkdir()
    (other / PROGRAM_FILE).write_text('"""経費精算"""\n', encoding="utf-8")
    (tmp_path / "elements").mkdir()
    return Workspace.load(tmp_path)


def resident_of(tmp_path: Path, answers: dict, words=(), **kw) -> Resident:
    space = workspace(tmp_path)
    ran: list = []
    agent = Resident(space, judge=Judge(Scripted(answers=dict(answers),
                                                 words=list(words))),
                     trail=Trail(tmp_path), run=ran.append, **kw)
    agent.ran = ran  # type: ignore[attr-defined]
    return agent


# --- 呼べるのは直下の子だけ ---------------------------------------------------


def test_at_the_root_only_the_top_programs_are_offered(tmp_path: Path):
    agent = resident_of(tmp_path, {})
    labels, _ = agent.choices()
    assert any(label.startswith("勤怠管理") for label in labels)
    assert any(label.startswith("経費精算") for label in labels)
    assert not any("日次処理" in label for label in labels)  # まだ 1 段下


def test_the_builtin_ways_out_are_always_offered(tmp_path: Path):
    labels, _ = resident_of(tmp_path, {}).choices()
    assert WAIT in labels and TEACH in labels
    assert UP not in labels  # 根より上は無い


def test_choosing_a_group_walks_one_step_down(tmp_path: Path):
    """中身を持たないまとまりは、走らせずに降りる。"""
    agent = resident_of(tmp_path, {})
    group = next(p for p in agent.reachable() if p.name == "勤怠管理")
    agent.descend(group)
    labels, _ = agent.choices()
    assert any("日次処理" in label for label in labels)
    assert UP in labels
    assert agent.ran == []


def test_coming_back_up_lands_at_the_root(tmp_path: Path):
    agent = resident_of(tmp_path, {})
    agent.descend(next(p for p in agent.reachable() if p.name == "勤怠管理"))
    agent.ascend()
    assert agent.here.at_root


# --- 声で呼ばれる -------------------------------------------------------------


def test_being_called_picks_one_of_the_things_here(tmp_path: Path):
    agent = resident_of(tmp_path, {})
    labels, _ = agent.choices()
    wanted = next(label for label in labels if label.startswith("経費精算"))
    agent.judge.backend.answers = {wanted: 5.0}
    act = agent.hear(b"RIFFfake")
    assert act.kind == "run"
    assert act.program.name == "経費精算"


def test_the_sound_itself_reaches_the_judge(tmp_path: Path):
    """**書き起こさずに音のまま渡す。** 語尾で判断が変わるため。"""
    agent = resident_of(tmp_path, {})
    agent.hear(b"RIFFfake")
    assert any(ask.audio for ask in agent.judge.backend.asked)


def test_an_unclear_request_becomes_a_question(tmp_path: Path):
    agent = resident_of(tmp_path, {}, words=["どちらの仕事ですか？"])
    labels, _ = agent.choices()
    # どれも同じ点数 → 差が開かない → 聞く
    agent.judge.backend.answers = {label: 1.0 for label in labels}
    act = agent.hear(b"RIFFfake")
    assert act.kind == "ask"
    assert act.question == "どちらの仕事ですか？"


def test_the_answer_is_context_not_the_decision(tmp_path: Path):
    """人の返事に従って、**もう一度同じ道で選ぶ**。"""
    agent = resident_of(tmp_path, {}, words=["どちらの仕事ですか？"])
    labels, _ = agent.choices()
    agent.judge.backend.answers = {label: 1.0 for label in labels}
    act = agent.hear(b"RIFFfake")

    wanted = next(label for label in labels if label.startswith("勤怠管理"))
    agent.judge.backend.answers = {wanted: 9.0}
    decided = agent.answered(act, "勤怠のほう")
    assert decided.kind == "run" and decided.program.name == "勤怠管理"
    assert any("勤怠のほう" in ask.text for ask in agent.judge.backend.asked)
    assert any(e.kind == "answer" for e in agent.trail.entries())


def test_with_no_judge_it_asks_instead_of_guessing(tmp_path: Path):
    agent = Resident(workspace(tmp_path), judge=None, trail=Trail(tmp_path))
    assert agent.hear(b"RIFFfake").kind == "ask"


# --- 終わったら根に戻る -------------------------------------------------------


def test_finishing_a_program_returns_to_the_root(tmp_path: Path):
    agent = resident_of(tmp_path, {})
    agent.descend(next(p for p in agent.reachable() if p.name == "勤怠管理"))
    daily = agent.reachable()[0]
    agent.perform(Act("run", daily))
    assert agent.here.at_root
    assert [p.name for p in agent.ran] == ["日次処理"]


def test_it_returns_to_the_root_even_when_the_run_blows_up(tmp_path: Path):
    space = workspace(tmp_path)

    def explode(_program):
        raise RuntimeError("画面が落ちた")

    agent = Resident(space, trail=Trail(tmp_path), run=explode)
    agent.descend(next(p for p in space.programs if p.name == "勤怠管理"))
    with pytest.raises(RuntimeError):
        agent.start(space.programs[0])
    assert agent.here.at_root


# --- 時刻で動くぶんは判定器を通さない -----------------------------------------


def test_the_schedule_does_not_go_through_the_judge(tmp_path: Path):
    agent = resident_of(tmp_path, {})
    run, late = agent.due(datetime(2026, 9, 21, 9, 30))
    assert [p.name for p in run] == ["日次処理"]
    assert agent.judge.backend.asked == []  # 決められる場所では呼ばない


# --- 提案は人が通す -----------------------------------------------------------


def test_a_proposal_changes_nothing_until_a_person_approves(tmp_path: Path):
    space = workspace(tmp_path)
    book = Book(tmp_path)
    book.propose(Proposal("new_element", "elements/socia/ログイン",
                          "Socia のログイン", why="毎回手で入っているため",
                          body="name: socia.ログイン\ntitle: ログイン\n"
                               "outputs:\n  状態:\n"
                               "steps:\n  - read:\n"
                               "      状態: {text: \"勤務入力\", expect: [勤務入力]}\n"))
    assert not (tmp_path / "elements" / "socia").exists()
    assert len(book.pending()) == 1

    changed = book.approve(book.pending()[0], workspace=space,
                           trail=Trail(tmp_path))
    assert changed == ["elements\\socia\\ログイン\\element.yaml"] or changed
    assert (tmp_path / "elements" / "socia" / "ログイン" / "element.yaml").exists()
    assert book.pending() == []


def test_a_rejected_proposal_stays_as_a_record(tmp_path: Path):
    book = Book(tmp_path)
    book.propose(Proposal("edit", "programs/経費精算", "書き換え", body="x"))
    book.reject(book.pending()[0], "いらない", trail=Trail(tmp_path))
    assert book.pending() == []
    assert book.all()[0].status == "rejected"
    assert book.all()[0].note == "いらない"


def test_a_proposal_that_does_not_parse_is_refused_at_the_gate(tmp_path: Path):
    """**壊れたものを木に入れない。** 承認した人が動かないものを掴まない。"""
    space = workspace(tmp_path)
    book = Book(tmp_path)
    book.propose(Proposal("new_element", "elements/壊れ", "壊れ",
                          body=("name: x\ntitle: y\noutputs:\n  状態:\n"
                                'steps:\n  - click: "押す"\n')))
    with pytest.raises(Refused):
        book.approve(book.pending()[0], workspace=space)


def test_a_proposal_cannot_reach_outside_the_workspace(tmp_path: Path):
    book = Book(tmp_path)
    book.propose(Proposal("edit", "../../Windows/system32", "外", body="x"))
    with pytest.raises(Refused, match="ワークスペースの外"):
        book.approve(book.pending()[0])


def test_there_is_no_way_to_propose_a_deletion(tmp_path: Path):
    """消すのは人の仕事のまま。戻せない操作を確かめられない相手に渡さない。"""
    from r10.agent.proposals import KINDS

    assert not any("消" in name for name in KINDS.values())
    book = Book(tmp_path)
    book.propose(Proposal("delete", "programs/経費精算", "消す"))
    with pytest.raises(Refused, match="知らない提案"):
        book.approve(book.pending()[0])


def test_knowledge_can_be_proposed_and_lands_on_the_node(tmp_path: Path):
    space = workspace(tmp_path)
    book = Book(tmp_path)
    book.propose(Proposal("knowledge", "programs/勤怠管理", "土日のこと",
                          body="土日は日次処理を動かさない",
                          extra={"said": "土日はやらないで"}))
    book.approve(book.pending()[0], workspace=space)
    from r10.agent import knowledge

    assert knowledge.lines(tmp_path / "programs" / "勤怠管理") == (
        "土日は日次処理を動かさない",)


# --- 作り方を選ばせる ---------------------------------------------------------


def test_the_judge_recommends_one_of_the_three_ways(tmp_path: Path):
    judge = Judge(Scripted(answers={authoring.ROUTES[0].line: 4.0}))
    decision = authoring.pick(judge, "経費の入力")
    assert authoring.route_of(decision).name == authoring.RECORD


def test_an_unclear_case_is_handed_back_to_the_person(tmp_path: Path):
    judge = Judge(Scripted(answers={r.line: 1.0 for r in authoring.ROUTES},
                           words=["どうやって作りますか？"]))
    decision = authoring.pick(judge, "なにか")
    assert decision.ask
    assert authoring.route_of(decision) is None


def test_all_three_ways_stay_on_the_table():
    """ChatGPT の道は主な道として残す（利用者の指示）。"""
    assert {r.name for r in authoring.ROUTES} == {
        authoring.RECORD, authoring.CHATGPT, authoring.SLM}


def test_the_short_grammar_covers_every_verb_the_engine_knows():
    """**知らない書き方を書かせない。** 文法の要約は動詞を取りこぼさないこと。"""
    from r10.engine import MODIFIERS, VERBS

    missing = [verb for verb in VERBS if verb not in authoring.GRAMMAR]
    assert missing in ([], ["uses"]), missing  # uses は人が書く差し込み
    assert [m for m in MODIFIERS if m not in authoring.GRAMMAR] == []


def test_a_draft_comes_back_without_its_fence(tmp_path: Path):
    judge = Judge(Scripted(words=["```yaml\nname: a.b\ntitle: c\n```"]))
    assert authoring.draft(judge, "何か") == "name: a.b\ntitle: c"


def test_a_proposal_cannot_drop_knowledge_at_the_workspace_root(tmp_path: Path):
    """提案の側からも同じ門を通す。承認 1 回で根が汚れない。"""
    workspace(tmp_path)
    book = Book(tmp_path)
    book.propose(Proposal("knowledge", ".", "全体のこと", body="土日は動かさない"))
    with pytest.raises(Refused, match="直下には覚えられません"):
        book.approve(book.pending()[0])
