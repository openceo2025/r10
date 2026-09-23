"""Jev — 選ぶことだけをする外の判定器。

手元の SLM と扱いが変わるところだけを見る。

    選択肢をそのまま渡す（記号に振り直さない・並べ替えない・校正しない）
    画像と音は渡せない。**落としたことを黙らない**
    文章は書けない。書けと言われたら言って止まる
    APIキーが無ければ、打つコマンドまで出して止まる

ネットワークには出ない。``_post`` を差し替えて確かめる。
"""

from __future__ import annotations

import math

import pytest

from r10.judge import Judge
from r10.judge.backend import JudgeUnavailable
from r10.judge.choice import ASK_TEXT
from r10.judge.jev import ENV_KEY, QUESTION, Jev
from r10.judge.prompt import Context


def fake(probabilities: dict[str, float], confidence: float = 0.8):
    """Jev の返事を真似る。送られてきた body は ``sent`` に残す。"""
    sent: list[dict] = []

    def post(body):
        sent.append(body)
        criteria = body["questions"][QUESTION]["criteria"]
        keys = {text: key for key, text in criteria.items()}
        probs = {keys[text]: value for text, value in probabilities.items()
                 if text in keys}
        best = max(probs, key=probs.get) if probs else ""
        return {"model": "jev-1.13.0",
                "answers": {QUESTION: {"type": "choice", "choice": best,
                                       "probabilities": probs,
                                       "confidence": confidence}},
                "usage": {"input_tokens": 312, "output_tokens": 0}}

    engine = Jev(key="sk-" + "t" * 40)
    engine._post = post  # type: ignore[method-assign]
    engine.sent = sent  # type: ignore[attr-defined]
    return engine


# --- 使えるか -----------------------------------------------------------------


def test_without_a_key_it_says_which_one(monkeypatch):
    import r10.judge.jev as jev_module

    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.setattr(jev_module, "stored_key", lambda: "")
    usable, detail = Jev().available()
    assert not usable and ENV_KEY in detail and "setx" in detail


def test_a_key_set_with_setx_is_found_without_reopening(monkeypatch):
    """setx は開いている窓に届かない。**レジストリを読みに行く。**"""
    import r10.judge.jev as jev_module

    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.setattr(jev_module, "stored_key", lambda: "api" + "k" * 40)
    usable, _detail = Jev().available()
    assert usable


def test_with_a_key_it_names_the_model_and_says_it_is_outside():
    usable, detail = Jev(key="sk-" + "a" * 40, model="jev-latest").available()
    assert usable
    assert "jev-latest" in detail and "外部" in detail


def test_it_has_no_eyes_and_no_ears():
    """公式に images / audio / video は未対応。**持っていないと言い切る。**"""
    assert Jev(key="k").modalities() == {"vision": False, "audio": False,
                                         "video": False}


# --- 選ぶ ---------------------------------------------------------------------


def test_the_choices_go_over_as_they_are():
    engine = fake({"日次処理をやる": 0.9, "何もしない": 0.1})
    got = engine.decide("どうする", ["日次処理をやる", "何もしない"], state="いま 9 時")
    body = engine.sent[0]
    assert body["state"] == "いま 9 時"
    assert body["questions"][QUESTION]["instructions"] == "どうする"
    assert sorted(body["questions"][QUESTION]["criteria"].values()) == [
        "何もしない", "日次処理をやる"]
    assert got["日次処理をやる"] == pytest.approx(math.log(0.9))


def test_the_answer_comes_back_keyed_by_the_choice_not_the_number():
    engine = fake({"あ": 0.7, "い": 0.3})
    assert set(engine.decide("q", ["あ", "い"])) == {"あ", "い"}


def test_a_probability_of_zero_does_not_blow_up():
    engine = fake({"あ": 1.0, "い": 0.0})
    got = engine.decide("q", ["あ", "い"])
    assert got["い"] < -15  # log(0) ではなく、底を打つ


def test_the_confidence_is_kept_for_the_person_to_see():
    engine = fake({"あ": 0.9, "い": 0.1}, confidence=0.82)
    engine.decide("q", ["あ", "い"])
    assert engine.last_confidence == 0.82
    assert engine.last_usage == {"input_tokens": 312, "output_tokens": 0}


# --- できないことは、できないと言う -------------------------------------------


def test_it_refuses_to_pretend_it_can_score_symbols():
    with pytest.raises(JudgeUnavailable, match="記号の確率を返しません"):
        Jev(key="k").score(None, ["A", "B"])


def test_it_refuses_to_pretend_it_can_write():
    """空文字を返すと「聞きたいのに聞く文が無い」が静かに起きる。"""
    with pytest.raises(JudgeUnavailable, match="文章を書きません"):
        Jev(key="k").say(None)


# --- 判定器としての道 ---------------------------------------------------------


def test_the_judge_takes_the_native_path_and_does_not_permute():
    """**並べ替えも校正もしない。** 最初から校正済みの確率が返るため。"""
    engine = fake({"あ": 0.9, "い": 0.1})
    got = Judge(engine).choose("q", ["あ", "い"])
    assert got.choice == "あ"
    assert got.passes == 1
    assert len(engine.sent) == 1  # 1 回きり。中身を抜いた校正も無い


def test_the_situation_is_sent_as_the_state():
    engine = fake({"あ": 0.9, "い": 0.1})
    Judge(engine).choose("q", ["あ", "い"],
                         context=Context(now="2026-09-23（水）09:31",
                                         trail=("09:00 ログインした",)))
    assert "2026-09-23（水）09:31" in engine.sent[0]["state"]
    assert "09:00 ログインした" in engine.sent[0]["state"]


def test_asking_the_human_is_still_one_of_the_options():
    engine = fake({"あ": 0.1, "い": 0.1, ASK_TEXT: 0.8})
    got = Judge(engine).choose("q", ["あ", "い"])
    assert got.ask
    assert got.question == "q"  # Jev は質問文を書けないので、素の問いに落ちる


def test_pictures_and_sound_are_dropped_but_never_silently():
    """渡せないものを黙って捨てない。**毎回 reason に出す。**"""
    engine = fake({"あ": 0.9, "い": 0.1})
    said: list[str] = []
    got = Judge(engine, log=said.append).choose(
        "q", ["あ", "い"], images=[b"PNG"], audio=[b"WAV"])
    assert got.choice == "あ"
    assert "画面と音は渡していません" in got.reason
    assert any("渡していません" in line for line in said)


def test_nothing_is_said_when_nothing_was_dropped():
    engine = fake({"あ": 0.9, "い": 0.1})
    got = Judge(engine).choose("q", ["あ", "い"])
    assert "渡していません" not in got.reason


def test_a_close_call_still_goes_to_the_human():
    engine = fake({"あ": 0.52, "い": 0.48})
    got = Judge(engine, margin=0.7).choose("q", ["あ", "い"])
    assert got.ask and got.margin < 0.7


# --- 入れ間違いは、送る前に言う -----------------------------------------------


def test_a_url_in_the_key_is_caught_before_sending():
    """実際に、キーのつもりでコンソールの URL が入っていた。

    送れば 401 は返るが、その文面からは「キーが違う」のか「キーではない
    ものが入っている」のかが分からない。
    """
    usable, detail = Jev(key="https://console.typesafe.ai/keys/abcdefghij").available()
    assert not usable
    assert "URL が入っています" in detail


def test_a_bearer_prefix_is_caught():
    usable, detail = Jev(key="Bearer sk-abcdefghijklmnop").available()
    assert not usable and "Bearer" in detail


def test_something_too_short_is_caught():
    usable, detail = Jev(key="sk-123").available()
    assert not usable and "短すぎます" in detail


def test_a_key_shaped_thing_passes():
    assert Jev(key="sk-" + "a" * 40).available()[0]


def test_the_key_never_appears_in_what_it_says():
    """**鍵そのものは出さない。** 記録にもログにも残るため。"""
    secret = "https://console.typesafe.ai/keys/" + "z" * 20
    _usable, detail = Jev(key=secret).available()
    assert secret not in detail
    assert "z" * 20 not in detail
