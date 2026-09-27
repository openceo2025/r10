"""作成モード — 木に無い依頼を、プロジェクトとスキルにする（AGENT_PLAN の 7）。"""

from __future__ import annotations

from pathlib import Path

import yaml

from r10.agent import creation
from r10.agent.creation import (AUTOMATION, CHATGPT, FOLDER_ONLY, DONT_USE, FINISH, LOCAL, NEW_FOLDER,
                                NO_SKILL, RECORD, TRY, USE, project_body, skeleton)
from r10.agent.resident import Resident
from r10.agent.trail import Trail
from r10.judge import Judge, Scripted
from r10.studio.answer import Reply
from r10.studio.model import ELEMENT_FILE, PROGRAM_FILE, Workspace


def workspace(tmp_path: Path) -> Workspace:
    """programs/勤怠管理（まとまり）と、elements/socia/ログイン。"""
    (tmp_path / "programs" / "勤怠管理").mkdir(parents=True)
    skill = tmp_path / "elements" / "socia" / "ログイン"
    skill.mkdir(parents=True)
    (skill / ELEMENT_FILE).write_text(skeleton("socia.ログイン", "Socia にログインする"),
                                      encoding="utf-8")
    return Workspace.load(tmp_path)


class Human:
    """台本どおりに答え、承認し、何を聞かれたかを覚える人。"""

    def __init__(self, answers, approve=True):
        self.answers = list(answers)
        self.asked: list = []
        self.approvals: list = []
        self.told: list = []
        self.approve_all = approve

    def ask(self, question, choices, note, picture=None):
        self.asked.append((question, list(choices), note))
        if question.startswith("このプロジェクトの説明"):
            return Reply(choice=choices[0])  # 説明は案のまま受ける（台本を減らさない）
        if not self.answers:
            return Reply(stopped=True)
        answer = self.answers.pop(0)
        if callable(answer):
            return answer(question, list(choices))
        return answer

    def approve(self, title, detail):
        self.approvals.append((title, detail))
        return self.approve_all if isinstance(self.approve_all, bool) \
            else self.approve_all(title)


def pick(starts: str):
    return lambda _q, choices: Reply(choice=next(c for c in choices if c.startswith(starts)))


def resident(tmp_path: Path, human: Human, *, answers=None, words=(), said="勤怠の締め"):
    agent = Resident(workspace(tmp_path),
                     judge=Judge(Scripted(answers=dict(answers or {}), words=list(words))),
                     trail=Trail(tmp_path), look=lambda: b"PNG", ask=human.ask,
                     tell=human.told.append, approve=human.approve)
    agent.begin(None, None, said=said)
    return agent


def test_an_existing_skill_is_offered_before_making_one(tmp_path: Path):
    """**作らずに済むなら作らない。** まず elements を歩く。"""
    human = Human([Reply(choice=AUTOMATION), Reply(choice=USE), pick("勤怠管理"), Reply(text="Socia 締め"),
                   Reply(choice=FINISH)])
    agent = resident(tmp_path, human, answers={"socia": 5.0, "ログイン": 5.0})
    # 判定器: socia に降り、ログインを選ぶ（名前の案は words が空なので既定）
    agent.judge.backend.answers = {
        "socia — 中にあるもの: ログイン": 5.0, "ログイン — Socia にログインする": 5.0}
    act = creation.create(agent)
    assert act.kind == "done"
    project = tmp_path / "programs" / "勤怠管理" / "Socia 締め"
    assert (project / PROGRAM_FILE).read_text(encoding="utf-8").rstrip().endswith("ログイン()")
    assert (project / "ログイン.ref").read_text(encoding="utf-8").strip() == \
        "elements/socia/ログイン"
    # 新しいスキルは作っていない。承認はプロジェクトの 1 回だけ
    assert [title for title, _ in human.approvals] == ["プロジェクトを作る"]


def test_three_approvals_folder_project_skill(tmp_path: Path):
    """**1 操作 1 承認。** フォルダ → プロジェクト → スキル で 3 回。"""
    human = Human([
        Reply(choice=AUTOMATION),
        Reply(choice=NO_SKILL),                  # ① 迷ったら人に: 使えるスキルは無い
        Reply(choice=NEW_FOLDER, text="経理"),   # ② 新しいフォルダ（名前は欄に）
        Reply(text="経費精算"),                  # ③ プロジェクトの名前
        Reply(text="経費入力"),                  # ③ スキルの名前
        Reply(choice=FINISH),                    # ⑥
    ])
    agent = resident(tmp_path, human, answers={LOCAL: 5.0},
                     words=["", "", "", "name: 経費入力\ntitle: 経費入力\nsteps:\n"
                            "  - say: 経費を開く\n    confirm: 開いてください\n"])
    act = creation.create(agent)
    assert act.kind == "done", human.told
    assert [title for title, _ in human.approvals] == [
        "フォルダを作る", "プロジェクトを作る", "スキルを作る"]
    assert (tmp_path / "programs" / "経理" / "経費精算" / PROGRAM_FILE).exists()
    body = yaml.safe_load((tmp_path / "elements" / "経費入力" / ELEMENT_FILE)
                          .read_text(encoding="utf-8"))
    assert body["steps"][0]["say"] == "経費を開く"  # 手元のモデルの下書きが入った
    assert not agent.busy


def test_nothing_is_made_past_a_declined_approval(tmp_path: Path):
    human = Human([Reply(choice=AUTOMATION), Reply(choice=NO_SKILL), pick("勤怠管理"), Reply(text="締め"),
                   Reply(text="締め")],
                  approve=lambda title: title != "プロジェクトを作る")
    agent = resident(tmp_path, human, answers={LOCAL: 5.0})
    act = creation.create(agent)
    assert act.kind == "stop"
    assert not (tmp_path / "programs" / "勤怠管理" / "締め").exists()
    assert not (tmp_path / "elements" / "締め").exists()  # スキルの承認まで行かない
    assert "承認されませんでした" in human.told[-1]


def test_chatgpt_gets_the_persons_request_in_the_prompt(tmp_path: Path):
    """ChatGPT に渡す文には、**人が入れた自動化要望**を入れる（利用者の指示）。"""
    human = Human([Reply(choice=AUTOMATION), Reply(choice=NO_SKILL), pick("勤怠管理"), Reply(text="日報"),
                   Reply(text="日報を書く")])
    agent = resident(tmp_path, human, answers={CHATGPT: 5.0}, said="毎日の日報を書いて送る")
    act = creation.create(agent)
    assert act.kind == "chatgpt"
    assert Path(act.program) == tmp_path / "elements" / "日報を書く" / ELEMENT_FILE
    assert Path(act.program).exists()  # 骨組みはある
    assert "毎日の日報を書いて送る" in act.why
    assert "日報を書く" in act.why  # スキルの名前も渡す
    assert not agent.busy  # 依頼は閉じ、続きはエディタで


def test_the_person_decides_when_the_judge_leaves_it_to_them(tmp_path: Path):
    human = Human([Reply(choice=AUTOMATION), Reply(choice=NO_SKILL), pick("勤怠管理"), Reply(text="締め"),
                   Reply(text="締め入力"), Reply(choice=RECORD)])
    agent = resident(tmp_path, human, answers={creation.HUMAN: 5.0})
    act = creation.create(agent)
    assert act.kind == "record"
    assert Path(act.program) == tmp_path / "elements" / "締め入力"  # 骨組みを埋める
    assert [RECORD, CHATGPT, LOCAL] in [choices for _q, choices, _n in human.asked]


def test_trying_the_new_project_runs_it(tmp_path: Path):
    human = Human([Reply(choice=AUTOMATION), Reply(choice=USE), pick("勤怠管理"), Reply(text="ログインだけ"),
                   Reply(choice=TRY)])
    agent = resident(tmp_path, human)
    agent.judge.backend.answers = {
        "socia — 中にあるもの: ログイン": 5.0, "ログイン — Socia にログインする": 5.0}
    act = creation.create(agent)
    assert act.kind == "run" and act.program.folder.name == "ログインだけ"


def test_declining_the_found_skill_makes_a_new_one(tmp_path: Path):
    human = Human([Reply(choice=AUTOMATION), Reply(choice=DONT_USE), pick("勤怠管理"), Reply(text="別の"),
                   Reply(text="別のスキル"), Reply(choice=FINISH)])
    agent = resident(tmp_path, human, answers={LOCAL: 5.0})
    agent.judge.backend.answers = {
        "socia — 中にあるもの: ログイン": 5.0, "ログイン — Socia にログインする": 5.0,
        LOCAL: 5.0}
    act = creation.create(agent)
    assert act.kind == "done"
    assert (tmp_path / "elements" / "別のスキル" / ELEMENT_FILE).exists()


def test_names_that_exist_get_a_number(tmp_path: Path):
    (tmp_path / "x").mkdir()
    assert creation._free(tmp_path / "x").name == "x2"
    assert creation._clean("「経費/精算.v2」") == "経費精算v2"


def test_the_project_and_the_skeleton_pass_the_checks(tmp_path: Path):
    from r10.studio.check import check_file

    space = workspace(tmp_path)
    folder = tmp_path / "elements" / "締め"
    folder.mkdir()
    (folder / ELEMENT_FILE).write_text(skeleton("締め", "締め"), encoding="utf-8")
    project = tmp_path / "programs" / "勤怠管理" / "締め"
    project.mkdir()
    (project / PROGRAM_FILE).write_text(project_body("締め", "締め", "勤怠を締める"),
                                        encoding="utf-8")
    from r10.studio.model import write_ref

    write_ref(project, "締め", folder, tmp_path)
    space.reload()
    for file in (folder / ELEMENT_FILE, project / PROGRAM_FILE):
        assert not [p for p in check_file(file, space) if p.startswith("✗")], file


# --- D-058: 利用者が触って出たもの ----------------------------------------------


def test_a_folder_alone_can_be_made(tmp_path: Path):
    """「コーデックスってあるけど、クロードを作って」は、フォルダを 1 つ作る話。"""
    human = Human([Reply(choice=FOLDER_ONLY), Reply(choice="（いちばん上）"),
                   Reply(text="claude")])
    agent = resident(tmp_path, human, said="コーデックスってあるけど、クロードを作ってほしい")
    act = creation.create(agent)
    assert act.kind == "done"
    assert (tmp_path / "programs" / "claude").is_dir()
    assert [title for title, _ in human.approvals] == ["フォルダを作る"]  # 1 回だけ
    assert not (tmp_path / "elements" / "claude").exists()  # スキルは作らない


def test_a_name_said_out_loud_is_the_name(tmp_path: Path):
    """**声で答えた名前を捨てない。** 聞こえた名前を見せて確かめる。"""
    human = Human([Reply(wav=b"RIFFclaude"),
                   lambda _q, choices: Reply(choice=choices[0])])
    agent = resident(tmp_path, human, words=["新しい案", "「claude」"])
    assert creation.name(agent, "フォルダ") == "claude"
    assert "「claude」と聞こえました" in human.asked[-1][0]


def test_the_name_prompt_names_the_content_not_the_voice(tmp_path: Path):
    """声の依頼だと「音声依頼の自動化」と名付けた。中身から付けさせる。"""
    human = Human([Reply(choice="x")])
    agent = resident(tmp_path, human, words=["claude"])
    creation.name(agent, "フォルダ")
    sent = agent.judge.backend.asked[-1].text
    assert "「音声」「声」「依頼」「自動化」という言葉は名前に入れない" in sent


def test_the_project_description_is_what_it_does_not_the_request(tmp_path: Path):
    """依頼の文を説明欄に書き込まない（聞き違いが次の依頼を引き寄せた、D-061）。"""
    human = Human([Reply(choice=AUTOMATION), Reply(choice=NO_SKILL), pick("勤怠管理"),
                   Reply(text="投稿"), Reply(text="投稿する"), Reply(choice=FINISH)])
    agent = resident(tmp_path, human, answers={LOCAL: 5.0},
                     words=["", "", "X に文章を投稿する。", ""],
                     said="プログラムの中のグループにさ、Xの自動投稿を作って")
    creation.create(agent)
    text = (tmp_path / "programs" / "勤怠管理" / "投稿" / PROGRAM_FILE).read_text(encoding="utf-8")
    assert "グループにさ" not in text


def test_saying_that_is_fine_accepts_the_suggestion(tmp_path: Path):
    """声の「それでいいよ」は名前ではなく、案を受けるという返事（D-062）。"""
    human = Human([Reply(wav=b"RIFFok")])
    agent = resident(tmp_path, human, words=["X自動投稿", "「それでいいよ」"])
    assert creation.name(agent, "スキル") == "X自動投稿"
    assert len(human.asked) == 1  # 「『それでいいよ』と聞こえました」と聞き返さない
    assert creation.agrees("それでいいよ") and creation.agrees("OK")
    assert not creation.agrees("それでいい感じの自動投稿の仕組み")


def test_the_description_can_be_rewritten_before_the_project_is_made(tmp_path: Path):
    human = Human([Reply(choice=AUTOMATION), Reply(choice=NO_SKILL), pick("勤怠管理"),
                   Reply(text="投稿"), Reply(text="投稿する"), Reply(choice=FINISH)])

    def ask(question, choices, note, picture=None):
        if question.startswith("このプロジェクトの説明"):
            return Reply(text="X に下書きを投稿する")
        return Human.ask(human, question, choices, note)

    agent = resident(tmp_path, human, answers={LOCAL: 5.0})
    agent._ask = ask
    creation.create(agent)
    text = (tmp_path / "programs" / "勤怠管理" / "投稿" / PROGRAM_FILE).read_text(encoding="utf-8")
    assert "X に下書きを投稿する" in text
