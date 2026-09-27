"""常駐 — 1 件の依頼を抱えて木を降りる。

見ているのは 3 つ。

    呼べるのは直下の子だけ（実行の規則と同じ 1 本であること）
    入って違ったら戻り、**この依頼の間は二度と入らない**こと
    降りるたびに画面を見て、人に見せること

画面も音もモデルも要らない。台本の判定器と、本物のフォルダだけ。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from r10.agent import authoring, knowledge
from r10.agent.proposals import Book, Proposal, Refused
from r10.agent.resident import BACK, MAKE, Act, Errand, Resident
from r10.agent.trail import Trail
from r10.judge import Judge, Scripted
from r10.studio.answer import Reply
from r10.studio.model import PROGRAM_FILE, Workspace


# 判定器に並ぶ経費精算の札。**何を呼ぶかも札に出る**（呼ぶスキルの題つき）。
KEIHI = "経費精算 — 説明なし — する操作: 精算する"


def workspace(tmp_path: Path) -> Workspace:
    """勤怠管理（まとまり）/ 日次処理、と 経費精算 の 2 本。"""
    programs = tmp_path / "programs"
    group = programs / "勤怠管理"
    daily = group / "日次処理"
    daily.mkdir(parents=True)
    (group / PROGRAM_FILE).write_text('"""勤怠管理"""\n', encoding="utf-8")
    (daily / PROGRAM_FILE).write_text(
        '"""日次処理\n\n@schedule 毎日 09:00\n"""\n\nログイン()\n', encoding="utf-8")
    other = programs / "経費精算"
    other.mkdir()
    (other / PROGRAM_FILE).write_text('"""経費精算"""\n\n精算する()\n',
                                      encoding="utf-8")
    # 呼ぶスキルと参照も置く。**呼ぶものが揃っていないプログラムは、頼まれて
    # 走らせる候補にならない**（D-066）。
    skill(tmp_path, daily, "ログイン", "kintai/ログイン")
    skill(tmp_path, other, "精算する", "keihi/精算する")
    return Workspace.load(tmp_path)


def skill(tmp_path: Path, program: Path, name: str, where: str) -> Path:
    """中身のある（検査に通る）スキルを置き、プログラムから呼べるようにする。"""
    folder = tmp_path / "elements" / where
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "element.yaml").write_text(
        f"name: {where.replace('/', '.')}\ntitle: {name}\nsteps:\n"
        f"  - say: {name}を押す\n    click: {name}\n", encoding="utf-8")
    (program / f"{name}.ref").write_text(f"elements/{where}\n", encoding="utf-8")
    return folder


class Eyes:
    """画面を撮ったふりをして、何回撮ったかだけ数える。"""

    def __init__(self) -> None:
        self.shots = 0

    def __call__(self) -> bytes:
        self.shots += 1
        return b"PNG" + str(self.shots).encode()


def resident_of(tmp_path: Path, answers: dict | None = None, words=(),
                replies=(), **kw) -> Resident:
    space = workspace(tmp_path)
    asked: list[str] = []
    queue = list(replies)
    shown: list = []
    eyes = Eyes()

    def ask(question, choices, note):
        asked.append(question)
        return queue.pop(0) if queue else Reply(stopped=True)

    agent = Resident(space, judge=Judge(Scripted(answers=dict(answers or {}),
                                                 words=list(words))),
                     trail=Trail(tmp_path), look=eyes, ask=ask,
                     show=shown.append, **{"confirm_runs": False, "ask_intent": False, **kw})
    agent.asked = asked  # type: ignore[attr-defined]
    agent.shown = shown  # type: ignore[attr-defined]
    agent.eyes = eyes  # type: ignore[attr-defined]
    return agent


def labels_of(agent: Resident) -> list[str]:
    return agent.choices()[0]


def begin(agent: Resident, said: str = "経費を精算したい") -> Errand:
    return agent.begin(b"RIFFfake", b"PNG", said=said)


# --- 呼べるのは直下の子だけ ---------------------------------------------------


def test_at_the_root_only_the_top_nodes_can_be_entered(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    labels, acts = agent.choices()
    assert any(label.startswith("勤怠管理") for label in labels)
    assert any(label.startswith("経費精算") for label in labels)
    # 中に何があるかは**札に書く**（判定器の材料になる）。でも選べるのは
    # 直下の子だけ——日次処理そのものには、ここからは行けない。
    assert any("日次処理" in label for label in labels)
    assert sorted(a.program.name for a in acts if a.kind == "enter") == [
        "勤怠管理", "経費精算"]


def test_the_root_offers_making_something_new_instead_of_going_up(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    labels = labels_of(agent)
    assert MAKE in labels and BACK not in labels


def test_one_step_down_shows_that_level_and_the_way_back(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    agent.descend(next(p for p in agent.children_of(None) if p.name == "勤怠管理"))
    labels = labels_of(agent)
    assert any("日次処理" in label for label in labels)
    assert BACK in labels and MAKE not in labels


def test_a_group_shows_what_is_inside_it(tmp_path: Path):
    """中身を持たないフォルダは、**中に何があるか**で選べるようにする。"""
    agent = resident_of(tmp_path)
    begin(agent)
    group = next(label for label in labels_of(agent) if label.startswith("勤怠管理"))
    assert "中にあるもの: 日次処理" in group


# --- 降りる -------------------------------------------------------------------


def test_walking_reaches_a_program(tmp_path: Path):
    agent = resident_of(tmp_path)
    errand = begin(agent)
    agent.judge.backend.answers = {KEIHI: 5.0}
    act = agent.walk()
    assert act.kind == "run"
    assert act.program.name == "経費精算"
    assert errand.at is None  # 上位のプログラムなので降りていない


def prefer(agent: Resident, *heads: str) -> None:
    """木のどの階層でも、頭が合う札を選ばせる。

    札の文には中身の一覧や予定が混ざる。テストが札の全文を写すと、
    見せ方を変えるたびにテストが落ちる——見たいのはそこではない。
    """
    from r10.agent.resident import Node

    root = agent.workspace.programs_root
    places = [None] + [Node(f, agent.workspace.program(f))
                       for f in root.rglob("*") if f.is_dir()]
    answers: dict[str, float] = {}
    for here in places:
        for child in agent.children_of(here):
            label = child.describe()
            if any(label.startswith(head) for head in heads):
                answers[label] = 5.0
    agent.judge.backend.answers.update(answers)


def test_walking_descends_through_a_group(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent, "日次処理をやりたい")
    prefer(agent, "勤怠管理", "日次処理")
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "日次処理"
    assert agent.where() == "勤怠管理"


def test_the_screen_is_looked_at_on_every_level(tmp_path: Path):
    """**ことあるごとに画面を見る**（利用者の指示）。"""
    agent = resident_of(tmp_path)
    begin(agent)
    prefer(agent, "勤怠管理", "日次処理")
    agent.walk()
    assert agent.eyes.shots == 2  # 根で 1 枚、勤怠管理で 1 枚


def test_the_level_is_shown_to_the_person_every_time(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    prefer(agent, "勤怠管理", "日次処理")
    agent.walk()
    assert len(agent.shown) >= 2  # 依頼を立てたときと、降りたとき


def test_the_voice_goes_to_the_judge_at_every_level(tmp_path: Path):
    """**書き起こさずに音のまま渡す。** 語尾で判断が変わるため。"""
    agent = resident_of(tmp_path)
    begin(agent)
    agent.judge.backend.answers = {KEIHI: 5.0}
    agent.walk()
    assert any(ask.audio for ask in agent.judge.backend.asked)


# --- 入って、違って、戻る -----------------------------------------------------


def test_a_wrong_branch_is_left_and_never_offered_again(tmp_path: Path):
    agent = resident_of(tmp_path)
    errand = begin(agent)
    group = next(p for p in agent.children_of(None) if p.name == "勤怠管理")
    agent.descend(group)
    agent.ascend()
    assert errand.at is None
    assert group.address(agent.workspace.programs_root) in errand.excluded
    assert not any(label.startswith("勤怠管理") for label in labels_of(agent))


def test_coming_back_is_written_down_so_the_next_errand_skips_it(tmp_path: Path):
    """残さないと、次の依頼でまた同じ枝に潜って同じ距離を引き返す。"""
    agent = resident_of(tmp_path, words=["経費の話で勤怠管理に入っても見つからない"])
    begin(agent)
    agent.descend(next(p for p in agent.children_of(None) if p.name == "勤怠管理"))
    agent.ascend()
    assert knowledge.lines(tmp_path / "programs") == (
        "経費の話で勤怠管理に入っても見つからない",)
    assert any(e.kind == "teach" for e in agent.trail.entries())


def test_the_exclusion_is_forgotten_with_the_errand(tmp_path: Path):
    """除外はこの依頼の中だけ。次の依頼は、また全部から選び直す。"""
    agent = resident_of(tmp_path)
    errand = begin(agent)
    errand.excluded.add("勤怠管理")
    agent.finish("終わり")
    begin(agent, "別の用事")
    assert any(label.startswith("勤怠管理") for label in labels_of(agent))


def test_when_everything_is_excluded_it_gives_up_rather_than_guessing(tmp_path: Path):
    agent = resident_of(tmp_path)
    errand = begin(agent)
    for node in agent.children_of(None):
        errand.excluded.add(node.address(agent.workspace.programs_root))
    act = agent.walk()
    assert act.kind == "give_up"
    assert "処理できるものがありません" in act.why


def test_the_dead_end_note_never_lands_at_the_workspace_root(tmp_path: Path):
    """根に書くと、どこからも探されない場所に溜まる。"""
    agent = resident_of(tmp_path, words=["ここではない"])
    begin(agent)
    agent.descend(next(p for p in agent.children_of(None) if p.name == "勤怠管理"))
    agent.ascend()
    assert not (tmp_path / "knowledge.yaml").exists()


# --- 依頼 ---------------------------------------------------------------------


def test_only_one_errand_lives_at_a_time(tmp_path: Path):
    agent = resident_of(tmp_path)
    assert not agent.busy
    begin(agent)
    assert agent.busy
    agent.finish("できました")
    assert not agent.busy
    assert agent.errand is None


def test_what_was_heard_is_written_down_for_the_person_to_see(tmp_path: Path):
    """判定には音を渡すが、人には言葉で見せる——取り違えに気づけるように。"""
    agent = resident_of(tmp_path, words=["経費の精算をしたい"])
    errand = agent.begin(b"RIFFfake", b"PNG")
    assert errand.said == "経費の精算をしたい"
    assert any("依頼: 経費の精算をしたい" in e.text for e in agent.trail.entries())


def test_an_unreadable_request_still_becomes_an_errand(tmp_path: Path):
    agent = resident_of(tmp_path, words=[])
    errand = agent.begin(b"RIFFfake", b"PNG")
    assert errand.said == "（聞き取れませんでした）"
    assert agent.busy


def test_stopping_closes_the_errand_and_clears_the_band(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    agent.stop()
    assert not agent.busy
    assert agent.shown[-1] is None  # 帯を消す合図


def test_an_undecided_level_asks_the_person_and_then_chooses(tmp_path: Path):
    agent = resident_of(tmp_path, words=["どちらの仕事ですか？"])
    begin(agent)
    agent.judge.backend.answers = {label: 1.0 for label in labels_of(agent)}

    def answer(_question, _choices, _note):
        agent.judge.backend.answers = {KEIHI: 9.0}
        return Reply(text="経費のほう")

    agent._ask = answer
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "経費精算"
    assert any("経費のほう" in ask.text for ask in agent.judge.backend.asked)


def test_the_question_is_about_the_request_not_words_the_model_made_up(tmp_path: Path):
    """問いは r10 が組む。判定器が書いた問いは使わない。

    判定器に書かせたら「『プログラム』と『スキル』の違いは？」が出て、
    利用者は依頼が届いていないと思った。**依頼と、迷った候補だけを見せる。**
    """
    agent = resident_of(tmp_path, words=["「プログラム」と「スキル」の違いは？"])
    begin(agent, "Socia にログインして")
    agent.judge.backend.answers = {label: 1.0 for label in labels_of(agent)}
    seen: dict = {}

    def answer(question, choices, note):
        seen.update(question=question, choices=list(choices), note=note)
        return Reply(stopped=True)

    agent._ask = answer
    agent.walk()
    assert "Socia にログインして" in seen["question"]
    assert "スキル" not in seen["question"]
    assert "Socia にログインして" in seen["note"]  # 聞き取った依頼を見せる
    assert any(c.startswith("経費精算") for c in seen["choices"])


def test_pressing_one_of_the_offered_choices_decides_it(tmp_path: Path):
    agent = resident_of(tmp_path)
    begin(agent)
    agent.judge.backend.answers = {label: 1.0 for label in labels_of(agent)}

    def answer(_question, choices, _note):
        picked = next(c for c in choices if c.startswith("経費精算"))
        return Reply(choice=picked, index=list(choices).index(picked))

    agent._ask = answer
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "経費精算"


def test_an_unfilled_description_is_not_shown_to_the_judge(tmp_path: Path):
    """雛形の「（何をするプログラムか、1 行で）」を、説明として渡さない。"""
    from r10.studio.model import PLACEHOLDER

    agent = resident_of(tmp_path)
    folder = tmp_path / "programs" / "Socia起動"
    folder.mkdir()
    (folder / PROGRAM_FILE).write_text(
        f'"""Socia起動\n\n{PLACEHOLDER}\n"""\n\nログイン()\n', encoding="utf-8")
    (folder / "ログイン.ref").write_text("elements/kintai/ログイン\n", encoding="utf-8")
    agent.workspace.reload()
    begin(agent)
    assert not any(PLACEHOLDER in label for label in labels_of(agent))
    assert any(label.startswith("Socia起動") for label in labels_of(agent))


def test_yesterdays_questions_do_not_follow_the_next_errand(tmp_path: Path):
    """前の依頼での問答は、次の依頼の判定器に渡さない。人が読むぶんには残す。"""
    trail = Trail(tmp_path)
    trail.add("ask", "「プログラム」と「スキル」の違いは？")
    trail.add("answer", "「スキルはクリックなどの最小単位」と書いた")
    trail.add("done", "勤怠管理.日次処理 を実行しました")
    lines = trail.lines()
    assert not any("スキル" in line for line in lines)
    assert any("日次処理" in line for line in lines)
    assert len(trail.entries()) == 3


def test_forcing_a_stop_from_a_question_ends_the_errand(tmp_path: Path):
    agent = resident_of(tmp_path, words=["どちら？"], replies=[Reply(stopped=True)])
    begin(agent)
    agent.judge.backend.answers = {label: 1.0 for label in labels_of(agent)}
    act = agent.walk()
    assert act.kind == "stop"
    assert not agent.busy


def test_with_no_judge_it_gives_up_instead_of_guessing(tmp_path: Path):
    agent = Resident(workspace(tmp_path), judge=None, trail=Trail(tmp_path))
    agent.begin(b"RIFFfake", said="何か")
    assert agent.walk().kind == "give_up"


# --- 時刻で動くぶんは判定器を通さない -----------------------------------------


def test_the_schedule_does_not_go_through_the_judge(tmp_path: Path):
    agent = resident_of(tmp_path)
    run, _late = agent.due(datetime(2026, 9, 21, 9, 30))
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
    assert changed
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
    assert knowledge.lines(tmp_path / "programs" / "勤怠管理") == (
        "土日は日次処理を動かさない",)


def test_a_proposal_cannot_drop_knowledge_at_the_workspace_root(tmp_path: Path):
    """提案の側からも同じ門を通す。承認 1 回で根が汚れない。"""
    workspace(tmp_path)
    book = Book(tmp_path)
    book.propose(Proposal("knowledge", ".", "全体のこと", body="土日は動かさない"))
    with pytest.raises(Refused, match="直下には覚えられません"):
        book.approve(book.pending()[0])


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


# --- 答えの形 -----------------------------------------------------------------


def test_a_reply_says_what_it_carried():
    assert Reply(text="はい").describe() == "「はい」と書いた"
    assert "声で答えた" in Reply(wav=b"x").describe()
    assert Reply(stopped=True).describe() == "（強制終了）"
    assert Reply().describe() == "（何も答えなかった）"


def test_an_act_knows_when_the_walk_is_over():
    assert Act("run").terminal and Act("give_up").terminal
    assert not Act("again").terminal and not Act("enter").terminal


# --- 根では「これなの？」と確かめる -------------------------------------------


def test_a_thin_win_at_the_root_is_checked_with_the_person(tmp_path: Path):
    """木に無い依頼は**上位が団子になる**。1 位と 2 位の差だけでは見抜けない。"""
    from r10.agent.resident import MAKE, SURE

    agent = resident_of(tmp_path)
    begin(agent, "焼きそばを作りたい")
    # 1 位と 2 位の差は開いている（判定器は迷っていない）のに、
    # 「どれでもない」との差が薄い、という形。
    agent.judge.backend.answers = {KEIHI: 2.0, MAKE: 1.0,
                                   "勤怠管理 — 1 個のまとまり": -5.0}
    agent._ask = lambda q, c, n: Reply(choice=SURE)
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "経費精算"


def test_the_question_names_what_it_thinks_it_heard(tmp_path: Path):
    from r10.agent.resident import MAKE, SURE

    agent = resident_of(tmp_path)
    begin(agent, "焼きそばを作りたい")
    labels = labels_of(agent)
    agent.judge.backend.answers = {labels[0]: 2.0, MAKE: 1.0}
    asked: list[str] = []

    def ask(question, choices, note):
        asked.append(question)
        return Reply(choice=SURE)

    agent._ask = ask
    agent.walk()
    assert "焼きそばを作りたい" in asked[0]
    assert "のことですか" in asked[0]


def test_saying_it_is_wrong_turns_into_making_something_new(tmp_path: Path):
    from r10.agent.resident import ELSE, MAKE

    agent = resident_of(tmp_path)
    begin(agent, "焼きそばを作りたい")
    labels = labels_of(agent)
    agent.judge.backend.answers = {labels[0]: 2.0, MAKE: 1.0}
    agent._ask = lambda q, c, n: Reply(choice=ELSE)
    act = agent.walk()
    assert act.kind == "make"


def test_explaining_more_sends_it_back_to_choose_again(tmp_path: Path):
    """「もっと聞かせて」で得た話は、**同じ階層で選び直す**材料になる。"""
    from r10.agent.resident import MAKE

    agent = resident_of(tmp_path)
    begin(agent, "あれをやりたい")
    labels = labels_of(agent)
    agent.judge.backend.answers = {labels[0]: 2.0, labels[1]: 1.8, MAKE: 1.0}

    def explain(_q, _c, _n):
        agent.judge.backend.answers = {KEIHI: 9.0}
        return Reply(text="領収書を出したいんだ")

    agent._ask = explain
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "経費精算"
    assert any("領収書を出したいんだ" in ask.text for ask in agent.judge.backend.asked)


def test_a_clear_win_is_not_questioned(tmp_path: Path):
    """はっきりしているときに毎回確かめない。**煩わしさも失敗のうち。**"""
    from r10.agent.resident import MAKE

    agent = resident_of(tmp_path)
    begin(agent, "経費を精算したい")
    agent.judge.backend.answers = {KEIHI: 9.0, MAKE: -9.0}
    asked: list[str] = []
    agent._ask = lambda q, c, n: asked.append(q) or Reply(stopped=True)
    act = agent.walk()
    assert act.kind == "run" and asked == []


def test_a_thin_win_deeper_down_just_goes_back_up(tmp_path: Path):
    """深い階層では BACK が同じ役目をするので、同じ検査は要らない。"""
    from r10.agent.resident import BACK

    agent = resident_of(tmp_path)
    begin(agent, "何か")
    agent.descend(next(p for p in agent.children_of(None) if p.name == "勤怠管理"))
    agent.judge.backend.answers = {BACK: 2.0, "日次処理 — 予定 毎日 09:00": 1.0}
    asked: list[str] = []
    agent._ask = lambda q, c, n: asked.append(q) or Reply(stopped=True)
    agent.advance()
    assert agent.errand.at is None  # 戻った
    assert asked == []


# --- ただのフォルダも歩く -----------------------------------------------------


def deep(tmp_path: Path) -> Workspace:
    """**上の階層がただのフォルダだけ**の木。会社の PC で実際にこうなっていた。

        programs/codex/mind-atlas/毎日のレポート/program.r10
                 └ codex も mind-atlas も program.r10 を持たない
    """
    leaf = tmp_path / "programs" / "codex" / "mind-atlas" / "毎日のレポート"
    leaf.mkdir(parents=True)
    (leaf / PROGRAM_FILE).write_text('"""毎日のレポート"""\n\n書く()\n',
                                     encoding="utf-8")
    skill(tmp_path, leaf, "書く", "codex/書く")
    return Workspace.load(tmp_path)


def test_a_tree_of_plain_folders_is_still_walkable(tmp_path: Path):
    """プログラムだけ見ていると、**根から何も選べなくなる**（実際に起きた）。"""
    agent = Resident(deep(tmp_path), judge=Judge(Scripted()),
                     trail=Trail(tmp_path))
    agent.begin(said="codex で mind-atlas の毎日のレポートをやって")
    labels, acts = agent.choices()
    assert [a.program.name for a in acts if a.kind == "enter"] == ["codex"]
    assert any(label.startswith("codex") for label in labels)


def test_a_plain_folder_says_what_is_inside_it(tmp_path: Path):
    """判定器が降りる先を決められるように、中身を札に書く。"""
    agent = Resident(deep(tmp_path), judge=Judge(Scripted()),
                     trail=Trail(tmp_path))
    agent.begin(said="何か")
    assert "中にあるもの: mind-atlas" in agent.choices()[0][0]


def test_walking_reaches_a_program_three_folders_down(tmp_path: Path):
    space = deep(tmp_path)
    backend = Scripted()
    agent = Resident(space, judge=Judge(backend), trail=Trail(tmp_path),
                     confirm_runs=False, ask_intent=False)
    agent.begin(said="毎日のレポートをやって")
    prefer(agent, "codex", "mind-atlas", "毎日のレポート")
    act = agent.walk()
    assert act.kind == "run" and act.program.name == "毎日のレポート"
    assert agent.where() == "codex / mind-atlas"


def test_an_empty_folder_is_not_offered(tmp_path: Path):
    """降りても行き止まる場所は出さない。"""
    space = deep(tmp_path)
    (tmp_path / "programs" / "からっぽ").mkdir()
    space.reload()
    agent = Resident(space, judge=Judge(Scripted()), trail=Trail(tmp_path))
    agent.begin(said="何か")
    assert not any("からっぽ" in label for label in agent.choices()[0])


# --- 走らせる前に確かめる（D-057） --------------------------------------------


def _socia(tmp_path: Path) -> Resident:
    """Socia / {ログイン, 日次処理}。日次処理はログインのあとに日次処理を呼ぶ。"""
    from r10.studio.model import ELEMENT_FILE

    root = tmp_path / "w"
    for name, calls in (("ログイン", ["ログイン"]), ("日次処理", ["ログイン", "日次処理"])):
        folder = root / "programs" / "Socia" / name
        folder.mkdir(parents=True)
        body = "".join(f"{call}()\n" for call in calls)
        (folder / PROGRAM_FILE).write_text(f'"""{name}"""\n\n{body}', encoding="utf-8")
        for call in calls:
            (folder / f"{call}.ref").write_text(f"elements/socia/{call}\n", encoding="utf-8")
    for call, title in (("ログイン", "Socia にログインする"), ("日次処理", "当日分を日次処理する")):
        skill = root / "elements" / "socia" / call
        skill.mkdir(parents=True, exist_ok=True)
        (skill / ELEMENT_FILE).write_text(
            f"name: socia.{call}\ntitle: {title}\nsteps:\n  - click: {call}\n",
            encoding="utf-8")
    return Resident(Workspace.load(root), judge=Judge(Scripted()), trail=Trail(root),
                    look=lambda: b"PNG", ask_intent=False)


def test_a_candidate_says_which_skills_it_calls(tmp_path: Path):
    """説明欄が雛形のままでも、**何を呼ぶか**で中身が分かる（D-057）。"""
    agent = _socia(tmp_path)
    labels = {node.name: node.describe() for node in
              agent.children_of(agent.node(tmp_path / "w" / "programs" / "Socia"))}
    assert labels["ログイン"] == "ログイン — 説明なし — する操作: ログイン（Socia にログインする）"
    assert "ログイン（Socia にログインする） → 日次処理（当日分を日次処理する）" in labels["日次処理"]


def _walk_to_daily(agent: Resident, replies):
    queue = list(replies)
    asked = []

    def ask(question, choices, note):
        asked.append((question, list(choices), note))
        reply = queue.pop(0) if queue else Reply(stopped=True)
        return reply(choices) if callable(reply) else reply

    agent._ask = ask
    agent.begin(None, None, said="そしあにログインして")
    agent.judge.backend.answers = {
        label: 9.0 for label in agent.choices()[0] if label.startswith("Socia")}
    agent.walk_labels = asked
    return asked


def test_nothing_runs_until_the_person_says_so(tmp_path: Path):
    """**点数差は正しさの保証ではない。** 選んだものを見せて、承認されてから。"""
    from r10.agent.resident import RUN_IT

    agent = _socia(tmp_path)
    asked = _walk_to_daily(agent, [Reply(choice=RUN_IT)])
    agent.judge.backend.answers.update({
        agent.node(tmp_path / "w" / "programs" / "Socia" / "日次処理").describe(): 9.0})
    act = agent.walk()
    assert act.kind == "run" and act.program.folder.name == "日次処理"
    question, choices, note = asked[-1]
    assert "Socia / 日次処理 を実行します" in question
    assert "ログイン（Socia にログインする） → 日次処理" in note  # どこまでやるかが見える


def test_saying_no_before_running_asks_which_and_learns_it(tmp_path: Path):
    """「違う、ログインのほうだ」→ その階層に覚えて、正しいほうを走らせる。"""
    from r10.agent import knowledge
    from r10.agent.resident import NOT_IT

    agent = _socia(tmp_path)
    agent.judge.backend.words = ["ログインだけの依頼は、日次処理ではなくログインを選ぶ"]
    asked = _walk_to_daily(agent, [
        Reply(choice=NOT_IT),
        lambda choices: Reply(choice=next(c for c in choices if c.startswith("ログイン")))])
    agent.judge.backend.answers.update({
        agent.node(tmp_path / "w" / "programs" / "Socia" / "日次処理").describe(): 9.0})
    act = agent.walk()
    assert act.kind == "run" and act.program.folder.name == "ログイン"
    assert "違うのですね" in asked[-1][0]
    notes = knowledge.load(tmp_path / "w" / "programs" / "Socia")
    assert notes and notes[-1].text == "ログインだけの依頼は、日次処理ではなくログインを選ぶ"
    wrote = [a for a in agent.judge.backend.asked if "書き留めて" in a.text]
    assert "実行する前に" in wrote[-1].text  # 走らせたとは書かない


def test_a_stopped_errand_never_runs_even_if_the_judge_answers_late(tmp_path: Path):
    """判定の途中で強制終了されたら、あとから来た答では走らせない（D-057）。"""
    agent = _socia(tmp_path)
    _walk_to_daily(agent, [])
    real = agent.judge.choose

    def slow(*args, **kwargs):
        decision = real(*args, **kwargs)
        agent.stop()  # 判定器が考えている間に、人が帯の強制終了を押した
        return decision

    agent.judge.choose = slow
    assert agent.walk().kind == "stop"


# --- D-061: 「作りたい」を「走らせたい」にしない ------------------------------


def _intent_agent(tmp_path: Path, answers, replies=()):
    from r10.agent.resident import WANT_MAKE, WANT_RUN  # noqa: F401

    agent = resident_of(tmp_path, answers=answers, replies=replies, ask_intent=True)
    agent.begin(None, None, said="Xの自動投稿機能を作りたい")
    return agent


def test_a_request_to_make_goes_straight_to_making(tmp_path: Path):
    from r10.agent.resident import WANT_MAKE

    agent = _intent_agent(tmp_path, {WANT_MAKE: 5.0})
    act = agent.walk()
    assert act.kind == "make"
    assert not any("で次を選ぶ" in (a.text or "") for a in agent.judge.backend.asked)


def test_an_unsure_kind_of_request_is_asked_once(tmp_path: Path):
    from r10.agent.resident import WANT_MAKE, WANT_RUN

    agent = _intent_agent(tmp_path, {WANT_MAKE: 1.0, WANT_RUN: 0.8},
                          replies=[Reply(choice=WANT_MAKE)])
    assert agent.walk().kind == "make"
    assert agent.asked and "どちらですか" in agent.asked[0]


def test_a_project_that_only_calls_skeletons_is_not_offered(tmp_path: Path):
    """中身の無いプロジェクト（前の依頼の作りかけ）は、走らせる候補にしない。"""
    from r10.agent.creation import project_body, skeleton
    from r10.studio.model import ELEMENT_FILE, write_ref

    agent = resident_of(tmp_path)
    skill = tmp_path / "elements" / "作りかけ"
    skill.mkdir(parents=True)
    (skill / ELEMENT_FILE).write_text(skeleton("作りかけ", "作りかけ"), encoding="utf-8")
    project = tmp_path / "programs" / "音声依頼の自動化" / "音声依頼自動化"
    project.mkdir(parents=True)
    (project / PROGRAM_FILE).write_text(project_body("音声依頼自動化", "作りかけ", ""),
                                        encoding="utf-8")
    write_ref(project, "作りかけ", skill, tmp_path)
    agent.workspace.reload()
    begin(agent)
    assert not any(label.startswith("音声依頼の自動化") for label in labels_of(agent))


def test_saying_make_new_at_the_confirmation_turns_into_making(tmp_path: Path):
    from r10.agent.resident import MAKE_NEW

    agent = _socia(tmp_path)
    _walk_to_daily(agent, [Reply(choice=MAKE_NEW)])
    agent.judge.backend.answers.update({
        agent.node(tmp_path / "w" / "programs" / "Socia" / "日次処理").describe(): 9.0})
    assert agent.walk().kind == "make"
