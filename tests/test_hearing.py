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


def test_the_judge_is_told_the_voice_counts_more_than_the_text(tmp_path: Path):
    """起こし違えた文字を、判定器が「依頼」と信じないように。"""
    from r10.agent.resident import Errand, Resident
    from r10.agent.trail import Trail
    from r10.studio.model import Workspace

    (tmp_path / "programs").mkdir()
    agent = Resident(Workspace.load(tmp_path), trail=Trail(tmp_path))
    spoken = agent._question(Errand(said="小シアのログイン", wav=b"RIFF"))
    assert "音声をよく聞いて" in spoken and "聞き違い" in spoken
    typed = agent._question(Errand(said="経費を精算したい"))
    assert "利用者の依頼:「経費を精算したい」" in typed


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
