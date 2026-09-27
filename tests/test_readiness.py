"""作りかけを、頼まれて走らせる候補にしない（D-066）。

実際に起きたこと: 「OpenCEO のアカウントで X に投稿して。本文はテスト 2 回目
です」に、朝に録ったまま直していない「自動投稿」（1 手目が「0 を押す」、最後の
確かめが「ここに画面の文字を書いてください」のまま）を選んで走らせ、1 手目で
止まって「0 はどこですか」と聞いた。

見ていること:

    スキルは「下書き」と「使える」。r10 が作ったものは下書きで生まれる
    書いていない古いスキルは中身で決める（検査・「ここは人が書く」印）
    最後まで通った下書きは使えるになる。印が残っていれば上げない
    頼まれたときの候補には使えるものしか出さない。外したことは記録に残す
    走らせる前の確かめに、上の階層で比べた候補も出す
    依頼で言われたアカウント・本文を、入力の案にする（人が確かめる）
"""

from __future__ import annotations

from pathlib import Path

import pytest

from r10 import accounts, readiness
from r10.agent import inputs
from r10.agent.resident import RUN_IT, Resident
from r10.agent.trail import Trail
from r10.judge import Judge, Scripted
from r10.studio.answer import Reply
from r10.studio.model import PROGRAM_FILE, Workspace

GOOD = "name: x.投稿する\ntitle: 投稿する\nsteps:\n  - say: 押す\n    click: 保存\n"
# 朝に録ったまま（実物と同じ形）
RAW = ("name: X自動投稿\ntitle: X自動投稿\noutputs:\n  状態: null\nsteps:\n"
       "- say: 「0」を押す\n  click: '0'\n"
       "- say: 終わったことを確かめる\n  read:\n    状態:\n"
       "      text: （ここに画面の文字を書いてください）\n"
       "      expect:\n      - （候補を書いてください）\n")


def skill(root: Path, where: str, body: str) -> Path:
    folder = root / "elements" / where
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "element.yaml").write_text(body, encoding="utf-8")
    return folder


def program(root: Path, where: str, title: str, calls: dict[str, str],
            inputs_: tuple[str, ...] = (), note: str = "") -> Path:
    folder = root / "programs" / where
    folder.mkdir(parents=True, exist_ok=True)
    meta = "".join(f"@input {spec}\n" for spec in inputs_)
    body = "".join(f"{call}()\n" for call in calls)
    (folder / PROGRAM_FILE).write_text(
        f'"""{title}\n\n{note or title}\n\n@schedule 手動\n{meta}"""\n\n{body}',
        encoding="utf-8")
    for call, target in calls.items():
        (folder / f"{call}.ref").write_text(f"elements/{target}\n", encoding="utf-8")
    return folder


# --- スキルの状態 --------------------------------------------------------------


def test_a_skill_says_draft_or_ready(tmp_path: Path):
    good = skill(tmp_path, "x/投稿する", GOOD)
    assert readiness.of_skill(good).ready
    draft = skill(tmp_path, "x/下書き", GOOD.replace("title:", "status: 下書き\ntitle:"))
    state = readiness.of_skill(draft)
    assert not state.ready and state.reasons[0] == readiness.DRAFT_REASON
    assert state.problems == ()  # 下書きであること以外に、直すところは無い


def test_an_old_recording_is_a_draft_because_of_what_was_left_to_fill_in(tmp_path: Path):
    """status: の無い古い録画も、「ここに書いてください」が残っていれば下書き。"""
    state = readiness.of_skill(skill(tmp_path, "X自動投稿", RAW))
    assert not state.ready and not state.written
    assert "書きかけ" in state.why()


def test_a_skill_that_does_not_pass_the_check_is_not_ready_even_if_marked(tmp_path: Path):
    broken = skill(tmp_path, "壊れ", "name: a\ntitle: a\nstatus: 使える\nsteps:\n"
                                    "  - browser: {url: http://x}\n")
    state = readiness.of_skill(broken)
    assert not state.ready and "検査に通りません" in state.why()


def test_a_program_is_ready_only_when_everything_it_calls_is(tmp_path: Path):
    skill(tmp_path, "x/投稿する", GOOD)
    skill(tmp_path, "X自動投稿", RAW)
    program(tmp_path, "X/投稿する", "投稿する", {"投稿する": "x/投稿する"})
    program(tmp_path, "自動投稿/自動投稿", "自動投稿", {"X自動投稿": "X自動投稿"})
    program(tmp_path, "壊れ", "壊れ", {})
    (tmp_path / "programs" / "壊れ" / PROGRAM_FILE).write_text(
        '"""壊れ"""\n\n無いもの()\n', encoding="utf-8")
    space = Workspace.load(tmp_path)

    def of(where):
        return readiness.of_program(space.program(tmp_path / "programs" / where),
                                    load=space.program)

    assert of("X/投稿する").ready
    assert "X自動投稿" in of("自動投稿/自動投稿").why()
    assert "見つかりません" in of("壊れ").why()


def test_writing_the_status_keeps_the_comments(tmp_path: Path):
    text = "# 設計のメモ\nname: a\ntitle: 題\nsteps: []\n"
    once = readiness.with_status(text, readiness.DRAFT)
    assert once.startswith("# 設計のメモ\nname: a\ntitle: 題\nstatus: 下書き\n")
    assert readiness.with_status(once, readiness.READY).count("status:") == 1


def test_pasting_a_reply_over_a_draft_keeps_it_a_draft():
    """骨組み（下書き）を ChatGPT の返事で置き換えただけで使えるにしない。"""
    old = "name: a\ntitle: a\nstatus: 下書き\nsteps: []\n"
    new = "name: a\ntitle: a\nsteps:\n  - click: 保存\n"
    assert readiness.written_status(readiness.carry_status(old, new)) == readiness.DRAFT
    # 返事が自分で書いていれば、それに従う
    mine = new.replace("title: a", "title: a\nstatus: 使える")
    assert readiness.carry_status(old, mine) == mine


# --- 最後まで通ったら使える ---------------------------------------------------


def _session(space):
    from PIL import Image

    from r10.input import Hands
    from r10.ocr.replay import Scripted as Ocr
    from r10.screen import Eyes, Frame
    from r10.session import Session

    session = Session(space, shots=False)
    session._eyes_by_engine[None] = Eyes(
        Ocr(lambda _n: []), capturer=lambda region=None: Frame(
            Image.new("RGB", (200, 100), "white"), (0, 0)))
    session._hands = Hands(dry=True)
    return session


def test_a_draft_that_runs_to_the_end_becomes_ready(tmp_path: Path):
    folder = skill(tmp_path, "試し", "name: 試し\ntitle: 試し\nstatus: 下書き\nsteps:\n"
                                   "  - say: 押す\n    key: enter\n")
    space = Workspace.load(tmp_path)
    result = _session(space).try_element(folder, {})
    assert result.status == "ok", result.summary
    assert readiness.written_status((folder / "element.yaml").read_text(encoding="utf-8")) \
        == readiness.READY


def test_a_draft_with_something_left_to_fill_in_is_not_promoted(tmp_path: Path):
    body = ("name: 試し\ntitle: 試し\nstatus: 下書き\nsteps:\n  - say: 押す\n    key: enter\n"
            f"  - say: 打つ\n    paste: \"{readiness.IME_TEXT}\"\n")
    assert not readiness.promote(skill(tmp_path, "試し", body))


# --- 頼まれたときの候補 --------------------------------------------------------


def _tree(tmp_path: Path) -> Workspace:
    """実際の木と同じ形: X / 投稿する（使える）と、自動投稿 / 自動投稿（録ったまま）。"""
    skill(tmp_path, "x/投稿する", GOOD)
    skill(tmp_path, "X自動投稿", RAW)
    program(tmp_path, "X/投稿する", "X に投稿する", {"投稿する": "x/投稿する"},
            inputs_=("アカウント = アカウント(x)", "本文 = 聞く"),
            note="登録したアカウントで、本文を1文字も変えずに X に投稿する")
    program(tmp_path, "自動投稿/自動投稿", "自動投稿", {"X自動投稿": "X自動投稿"},
            note="Xの自動投稿をしたい")
    return Workspace.load(tmp_path)


def _resident(tmp_path: Path, answers=None, words=(), replies=()) -> Resident:
    queue = list(replies)
    agent = Resident(_tree(tmp_path), judge=Judge(Scripted(answers=dict(answers or {}),
                                                         words=list(words))),
                     trail=Trail(tmp_path), look=lambda: b"PNG", ask_intent=False,
                     ask=lambda q, c, n, picture=None: (agent.asked.append((q, list(c), n)),
                                                        queue.pop(0) if queue else
                                                        Reply(stopped=True))[1])
    agent.asked = []
    return agent


def test_a_recording_left_as_it_was_is_not_offered(tmp_path: Path):
    agent = _resident(tmp_path)
    agent.begin(b"RIFFvoice", b"PNG")
    _labels, acts = agent.choices()
    entered = [a.program.name for a in acts if a.kind == "enter"]
    assert entered == ["X"]  # 自動投稿 は出さない
    assert "自動投稿/自動投稿" in agent.errand.drafts
    assert any("作りかけなので候補にしません" in e.text for e in agent.trail.entries())


def test_a_folder_says_what_its_programs_do_and_a_program_says_what_it_needs(tmp_path: Path):
    agent = _resident(tmp_path)
    agent.begin(b"RIFFvoice", b"PNG")
    root = agent.choices()[0][0]
    assert "投稿する（登録したアカウントで" in root
    node = agent.node(tmp_path / "programs" / "X" / "投稿する")
    assert "入力: アカウント（x のアカウント）、本文（文章）" in node.describe()


@pytest.fixture
def openceo(tmp_path, monkeypatch):
    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "accounts.json"))
    accounts.add(accounts.Account(ref="x-openceo", platform="x", label="openceo",
                                  handle="openceo2025", profile="Profile 5"))
    accounts.add(accounts.Account(ref="x-moru", platform="x", label="moru",
                                  handle="moru", profile="Profile 1"))


def test_the_confirmation_shows_every_level_compared_and_the_inputs_heard(tmp_path, openceo):
    """上で比べて落としたものも見える。依頼で言ったアカウントと本文が案になる。"""
    # 判定器が書くもの: 書き起こし（人に見せるだけ）、選んだ理由、本文
    words = ["オープン終了のX投稿してほしい", "登録したアカウントで投稿するので合う",
             "テスト2回目です"]
    agent = _resident(tmp_path, words=words, replies=[Reply(choice=RUN_IT)])
    agent.begin(b"RIFFvoice", b"PNG")
    x_label = agent.choices()[0][0]
    agent.judge.backend.answers = {x_label: 9.0, "openceo（@openceo2025）": 9.0}
    agent.descend(agent.choices()[1][0].program)
    post_label = agent.choices()[0][0]
    agent.judge.backend.answers[post_label] = 9.0
    agent.errand.at = None
    agent.errand.path.clear()

    act = agent.walk()
    assert act.kind == "run" and act.program.name == "投稿する"
    question, _choices, note = agent.asked[-1]
    assert "X / 投稿する を実行します" in question
    assert "比べた候補と点数（いちばん上）" in note and "比べた候補と点数（X）" in note
    assert "作りかけなので候補にしなかったもの: 自動投稿/自動投稿" in note
    assert "アカウント → openceo（@openceo2025）" in note
    assert "本文 → 「テスト2回目です」" in note
    # 声だけの依頼には、判定器に文字を渡さない（D-055）
    about = [ask for ask in agent.judge.backend.asked if "声で依頼しました" in ask.text]
    assert len(about) >= 4  # 根・X・理由・アカウント・本文
    for ask in about:
        assert ask.audio == (b"RIFFvoice",), ask.text[:80]
        assert "オープン終了" not in ask.text  # 書き起こしは渡さない


def test_what_was_not_said_is_not_proposed(tmp_path, openceo):
    agent = _resident(tmp_path, words=["なし"])
    agent.begin(b"RIFFvoice", b"PNG")
    agent.judge.backend.answers = {inputs.NOT_SAID: 9.0}
    space = agent.workspace
    proposed = inputs.propose(agent, space.program(tmp_path / "programs" / "X" / "投稿する"))
    assert proposed == {}


def test_the_heard_text_is_cleaned_of_what_the_model_adds():
    assert inputs.clean("「テスト2回目です」", "本文") == "テスト2回目です"
    assert inputs.clean("本文：テスト", "本文") == "テスト"
    assert inputs.clean("なし", "本文") == ""
    assert inputs.clean("1行目\n2行目", "本文") == "1行目\n2行目"  # 改行はそのまま


def test_a_program_that_cannot_start_is_not_run_and_says_why(tmp_path, monkeypatch):
    """アカウントを選ぶ入力があるのに、1 つも登録されていなければ走らせない（D-067）。"""
    monkeypatch.setenv("R10_ACCOUNTS", str(tmp_path / "空.json"))
    agent = _resident(tmp_path)
    agent.confirm_runs = False
    told: list[str] = []
    agent._tell = told.append
    agent.begin(None, None, said="X に投稿して")
    agent.judge.backend.answers = {agent.choices()[0][0]: 9.0}
    agent.descend(agent.choices()[1][0].program)
    agent.judge.backend.answers[agent.choices()[0][0]] = 9.0
    act = agent.walk()
    assert act.kind == "done" and not agent.busy
    assert told and "始められません" in told[0] and "空.json" in told[0]
