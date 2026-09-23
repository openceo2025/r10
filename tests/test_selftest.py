"""目と耳が届いているかの確かめ方そのものを、確かめる。

この道具は「当たったかどうか」で届いているかを測る。だから**測り方が
甘いと、届いていないのに届いていると言う**。ここで見るのはそこ:

    届いていないときに、ちゃんと落とすか
    1 回でも外したら「届いています」と言わないか
    目や耳を持たない相手には、試さずに理由を言うか

本物のモデルには当てない（それは :mod:`tests.test_judge_live` の仕事）。
"""

from __future__ import annotations

import pytest

from r10.judge.selftest import (LOW, HIGH, Probe, Result, check_hearing,
                                check_vision, number_image, report)


class Fake:
    """当たる／外す／目が無い、を演じる判定器。"""

    def __init__(self, right: bool = True, sees: bool = True,
                 hears: bool = True, miss_on: int = -1):
        self.right = right
        self.miss_on = miss_on  # 何回目だけ外すか
        self.backend = _Senses(sees, hears)
        self.asked: list[dict] = []

    def choose(self, question, choices, *, images=(), audio=(), **kw):
        from r10.judge.choice import Decision

        self.asked.append({"question": question, "choices": list(choices),
                           "images": len(images), "audio": len(audio)})
        turn = len(self.asked)
        right = self.right and turn != self.miss_on
        # 正解は「出したもの」。ここでは選択肢の中の当たりを知らないので、
        # 当たり役は最初、外れ役は最後を選ぶ——呼ぶ側が target を先頭に
        # 入れない作りなので、テスト側で照合する。
        chose = choices[0] if right else choices[-1]
        return Decision(chose, choices.index(chose), False, "", 5.0,
                        {c: 0.0 for c in choices}, 1, 12, "fake", "")


class _Senses:
    def __init__(self, sees: bool, hears: bool):
        self._on = {"vision": sees, "audio": hears}

    def modalities(self):
        return dict(self._on)


# --- 絵そのもの ---------------------------------------------------------------


def test_the_number_is_drawn_big_and_alone():
    image = number_image(472)
    assert image.size == (420, 200)
    # 白地に黒。数字以外を置かないので、白でない画素はそれなりに少ない
    grey = image.convert("L")
    dark = sum(1 for pixel in grey.tobytes() if pixel < 128)
    assert 0 < dark < image.size[0] * image.size[1] // 4


# --- 目 -----------------------------------------------------------------------


def test_a_model_that_can_see_gets_asked_with_a_picture():
    judge = Fake()
    got = check_vision(judge, rounds=2, seed=1)
    assert got.total == 2
    assert all(ask["images"] == 1 for ask in judge.asked)
    assert all(ask["audio"] == 0 for ask in judge.asked)


def test_the_wrong_answers_are_far_enough_apart_to_be_fair():
    """1 桁ずれで外すような候補を並べない。**測りたいのは細かさではない。**"""
    judge = Fake()
    check_vision(judge, rounds=3, seed=3)
    for ask in judge.asked:
        numbers = sorted(int(c) for c in ask["choices"])
        assert all(LOW <= n <= HIGH for n in numbers)
        assert min(b - a for a, b in zip(numbers, numbers[1:])) > 80


def test_there_are_four_ways_to_be_wrong_so_chance_is_one_in_four():
    judge = Fake()
    check_vision(judge, rounds=1, seed=5)
    assert len(judge.asked[0]["choices"]) == 4


def test_a_model_with_no_eyes_is_not_tested_but_says_why():
    got = check_vision(Fake(sees=False), rounds=3)
    assert got.total == 0
    assert "目を持っていません" in got.skipped
    assert not got.ok


# --- 耳 -----------------------------------------------------------------------


def test_a_model_with_no_ears_is_not_tested_but_says_why():
    got = check_hearing(Fake(hears=False), rounds=3)
    assert got.total == 0
    assert "耳を持っていません" in got.skipped


def test_hearing_is_skipped_when_there_is_no_japanese_voice(monkeypatch):
    monkeypatch.setattr("r10.judge.selftest.speak", lambda _text: b"")
    got = check_hearing(Fake(), rounds=2)
    assert got.total == 0
    assert "読み上げ音声を作れません" in got.skipped


def test_the_sound_reaches_the_judge_as_sound(monkeypatch):
    monkeypatch.setattr("r10.judge.selftest.speak", lambda _text: b"RIFFfake")
    judge = Fake()
    check_hearing(judge, rounds=2, seed=2)
    assert all(ask["audio"] == 1 for ask in judge.asked)
    assert all(ask["images"] == 0 for ask in judge.asked)


# --- 数え方 -------------------------------------------------------------------


def test_everything_right_means_it_arrived():
    got = Result("目", [Probe("目", "1", "1"), Probe("目", "2", "2")])
    assert got.ok and got.hits == 2
    assert "届いています" in got.line()


def test_one_miss_is_enough_to_doubt_it():
    """**1 回でも外したら疑う。** 3 回中 2 回は偶然でも起きる。"""
    got = Result("目", [Probe("目", "1", "1"),
                        Probe("目", "2", "9", margin=9.0)])
    assert not got.ok and got.hits == 1
    assert "届いていないかもしれません" in got.line()


def test_nothing_tried_is_not_the_same_as_passing():
    assert not Result("目").ok
    assert "試していません" in Result("目").line()


def test_an_exception_becomes_a_miss_with_its_reason(monkeypatch):
    class Broken(Fake):
        def choose(self, *a, **kw):
            raise RuntimeError("つながりません")

    got = check_vision(Broken(), rounds=1, seed=9)
    assert not got.ok
    assert "つながりません" in got.probes[0].detail


def test_the_report_shows_what_was_put_in_and_what_came_back():
    got = Result("目", [Probe("目", "431", "431", ["431", "200"], 3.2, 100),
                        Probe("目", "528", "200", ["528", "200"], 0.4, 90)])
    text = report([got])
    assert "1/2 正解" in text
    assert "○ 出した: 431" in text and "× 出した: 528" in text
    assert "選んだ: 200" in text


def test_a_shy_miss_and_a_confident_miss_are_not_the_same():
    """差が小さいまま外した＝聞き取れなかった。開いたまま外した＝別物が届いた。

    後者のほうがずっと悪いので、同じ言葉で片づけない。
    """
    shy = Result("耳", [Probe("耳", "かさ", "みかん", margin=0.15),
                        Probe("耳", "とけい", "とけい", margin=8.0)])
    assert not shy.ok and not shy.confident_miss
    assert "判別できない回" in shy.line()

    sure = Result("耳", [Probe("耳", "かさ", "みかん", margin=9.0)])
    assert sure.confident_miss
    assert "届いていないかもしれません" in sure.line()


def test_the_words_are_long_enough_to_hear():
    """2 拍の語は読み上げが短すぎて、届いていても外した（実測）。"""
    from r10.judge.selftest import THINGS

    assert all(len(word) >= 3 for word in THINGS)
    assert len(set(THINGS)) == len(THINGS)
