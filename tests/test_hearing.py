"""声を文字に起こす — 起こすだけで、返事も想像もさせない。

「Socia のログインをして」が帯に「『プログラム』と『スキル』の説明をして
ほしい」と出た。指示が「何をしてほしいか」を聞き、画面も渡していたから。
"""

from __future__ import annotations

import array
from pathlib import Path

from r10.agent import knowledge
from r10.audio import to_wav
from r10.judge import Judge, Scripted
from r10.judge.hearing import QUIET, level_of, tidy, transcribe


def test_the_words_inside_the_brackets_are_taken():
    assert tidy("「Socia のログインをして」") == "Socia のログインをして"
    assert tidy("「メールを確認して」、仕事") == "メールを確認して"
    assert tidy("メールを確認して\n補足: …") == "メールを確認して"


def test_a_reply_is_not_mistaken_for_what_was_said():
    """起こさずに返事をしたら、起こせなかったことにする。"""
    assert tidy("承知いたしました。") == ""
    assert tidy("かしこまりました") == ""


def test_only_the_voice_goes_to_the_model_never_the_screen():
    backend = Scripted(words=["「Socia のログインをして」"])
    said = transcribe(Judge(backend), b"RIFFfake")
    assert said == "Socia のログインをして"
    sent = backend.asked[-1]
    assert sent.audio and not sent.images
    assert "何をしてほしい" not in sent.text  # 想像させる聞き方をしない


def test_the_resident_writes_down_without_the_screen(tmp_path: Path):
    from r10.agent.resident import Resident
    from r10.agent.trail import Trail
    from r10.studio.model import Workspace

    (tmp_path / "programs").mkdir()
    (tmp_path / "elements").mkdir()
    backend = Scripted(words=["「Socia のログインをして」"])
    agent = Resident(Workspace.load(tmp_path), judge=Judge(backend),
                     trail=Trail(tmp_path))
    errand = agent.begin(b"RIFFfake", b"PNGscreen")
    assert errand.said == "Socia のログインをして"
    assert not backend.asked[-1].images


def _voiced(tmp_path: Path):
    """声で頼まれ、「小シアのログイン」と起こされた依頼で歩く常駐。"""
    from r10.agent.resident import Resident
    from r10.agent.trail import Trail
    from r10.studio.model import PROGRAM_FILE, Workspace

    folder = tmp_path / "programs" / "Socia"
    folder.mkdir(parents=True)
    (folder / PROGRAM_FILE).write_text('"""Socia"""\n\nログイン()\n', encoding="utf-8")
    (tmp_path / "elements").mkdir()
    backend = Scripted(words=["「小シアのログイン」"], answers={})
    agent = Resident(Workspace.load(tmp_path), judge=Judge(backend),
                     trail=Trail(tmp_path), look=lambda: b"PNG")
    agent.begin(b"RIFFvoice")
    return agent, backend


def test_a_spoken_request_reaches_the_judge_as_voice_only(tmp_path: Path):
    """**人が打っていない文字は渡さない。** 書き起こしは人に見せるだけ（D-055）。"""
    agent, backend = _voiced(tmp_path)
    assert agent.errand.said == "小シアのログイン"  # 帯には出る
    backend.answers = {label: 5.0 if label.startswith("Socia") else -5.0
                       for label in agent.choices()[0]}
    agent.walk()
    judged = backend.asked[1:]  # 最初の 1 つは書き起こし
    assert judged, "判定器に聞いていない"
    for ask in judged:
        assert "小シア" not in ask.text
    # 校正の問い（中身を抜いたもの）は何も持たない。それ以外は声を持つ
    real = [ask for ask in judged if "声で依頼しました" in ask.text]
    assert real and all(ask.audio == (b"RIFFvoice",) for ask in real)


def test_a_typed_request_is_given_as_text(tmp_path: Path):
    from r10.agent.resident import Errand, Resident
    from r10.agent.trail import Trail
    from r10.studio.model import Workspace

    (tmp_path / "programs").mkdir()
    agent = Resident(Workspace.load(tmp_path), trail=Trail(tmp_path))
    assert "利用者の依頼:「経費を精算したい」" in agent._question(
        Errand(said="経費を精算したい", typed=True))
    # 打った文字と声の両方があるなら、打った文字は人が渡したもの
    both = Errand(said="経費", wav=b"RIFF", typed=True)
    assert not both.voice_only and "経費" in agent._question(both)


def test_the_transcription_stays_in_the_day_but_not_in_the_judges_context(tmp_path: Path):
    agent, _backend = _voiced(tmp_path)
    agent.stop()
    shown = [entry.text for entry in agent.trail.entries()]
    assert any("小シア" in text for text in shown)  # 「きょう」では読める
    assert not any("小シア" in line for line in agent.trail.lines())


def test_answering_by_voice_keeps_the_request_voice_too(tmp_path: Path):
    """返事の声だけを渡すと、何の依頼だったかが判定器から消える。"""
    from r10.agent.resident import _voices
    from r10.studio.answer import Reply

    agent, _backend = _voiced(tmp_path)
    assert _voices(agent.errand, Reply(wav=b"RIFFreply")) == [b"RIFFvoice", b"RIFFreply"]
    assert "2 つ目は r10 の問いへの返事" in agent._question(
        agent.errand, Reply(wav=b"RIFFreply"))


def test_choosing_how_to_make_by_voice_alone():
    from r10.agent import authoring

    backend = Scripted(answers={})
    authoring.pick(Judge(backend), "", audio=[b"RIFF"])
    assert "声で話しました" in backend.asked[-1].text


def _wav(level: float, bits_like: int = 16) -> bytes:
    samples = array.array("h", [int(32767 * level) if i % 2 else 0
                                for i in range(1600)])
    return to_wav(samples.tobytes())


def test_the_level_says_when_the_voice_is_too_quiet():
    loud = level_of(_wav(0.5))
    quiet = level_of(_wav(QUIET / 2))
    assert not loud.quiet and quiet.quiet
    assert "小さすぎます" in quiet.describe()
    assert level_of(_wav(0.5), source_bits=8).bits == 8


def test_resetting_knowledge_moves_it_aside_and_touches_only_that_folder(tmp_path: Path):
    top = tmp_path / "programs"
    below = top / "codex"
    below.mkdir(parents=True)
    knowledge.add(top, "「プログラム」と「スキル」の違い", "間違って覚えたこと")
    knowledge.add(below, "codex は Claude とは別", "codex は Claude とは別")
    assert knowledge.reset(top) == 1
    assert knowledge.load(top) == []
    assert (top / knowledge.ARCHIVE).exists()
    assert "間違って覚えたこと" in (top / knowledge.ARCHIVE).read_text(encoding="utf-8")
    assert len(knowledge.load(below)) == 1  # 下の階層には触らない
    assert knowledge.reset(top) == 0  # 2 回目は何もしない
    knowledge.add(top, "新しく", "新しく")
    assert knowledge.reset(top) == 1
    import yaml

    assert len(yaml.safe_load((top / knowledge.ARCHIVE).read_text(encoding="utf-8"))) == 2
