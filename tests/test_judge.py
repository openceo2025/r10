"""判定器 — 選ばせる、迷ったら聞く。

ここで確かめているのは「賢いか」ではなく、**賢くないときに正しく壊れるか**。

    記号の癖に引きずられないこと（並べ替え・校正）
    差が小さければ選ばないこと（margin → 人に聞く）
    答が無いと分かったら言えること（ASK の記号）
    選択肢が多すぎたら断ること

モデルもネットワークも要らない。台本（Scripted）で全部通る。
"""

from __future__ import annotations

import pytest

from r10.judge import ASK_TEXT, Judge, Scripted
from r10.judge.backend import FLOOR, Ask
from r10.judge.choice import ALPHABET, MAX_CHOICES
from r10.judge.prompt import Context, build, blank


def judge_of(backend, **kwargs) -> Judge:
    return Judge(backend, **kwargs)


# --- 選ぶ ---------------------------------------------------------------------


def test_the_best_choice_wins():
    backend = Scripted(answers={"日次処理を始める": 2.0, "何もしない": -2.0})
    got = judge_of(backend).choose("次は何をする", ["日次処理を始める", "何もしない"])
    assert got.choice == "日次処理を始める"
    assert got.index == 0
    assert not got.ask


def test_the_choice_is_reported_with_its_margin():
    backend = Scripted(answers={"あ": 3.0, "い": 0.0})
    got = judge_of(backend).choose("q", ["あ", "い"])
    assert got.margin == pytest.approx(3.0)
    assert "差 3.00" in got.reason


# --- 記号の癖に引きずられない -------------------------------------------------


def test_a_label_the_model_likes_does_not_decide_the_answer():
    """**A が好きなモデルでも、A の位置に置いた選択肢が勝たない。**

    校正が無ければ、中身の差（1.0）より記号の癖（3.0）が大きいので、
    1 回目に A に置かれた「間違い」がそのまま選ばれる。
    """
    backend = Scripted(answers={"正しい": 1.0, "間違い": 0.0}, bias={"A": 3.0})
    got = judge_of(backend, calibrate=True, passes=2).choose("q", ["間違い", "正しい"])
    assert got.choice == "正しい"


def test_without_calibration_the_bias_would_have_won():
    """校正を切れば、同じ台本で癖のほうが勝つ——引き算が効いている証拠。"""
    backend = Scripted(answers={"正しい": 1.0, "間違い": 0.0}, bias={"A": 3.0})
    got = judge_of(backend, calibrate=False, passes=1).choose("q", ["間違い", "正しい"])
    assert got.choice == "間違い"


def test_the_labels_are_dealt_differently_on_each_pass():
    backend = Scripted(answers={"あ": 1.0, "い": 3.0})
    judge_of(backend, passes=2).choose("q", ["あ", "い"])
    dealt = [m for m in backend.labellings if "A" in m]
    assert {m["A"] for m in dealt} == {"あ", "い"}


def test_the_prior_is_measured_once_and_reused():
    """校正のための問い合わせは、同じ形なら 1 度きり。実行中の費用を増やさない。"""
    backend = Scripted(answers={"あ": 2.0, "い": 0.0})
    judge = judge_of(backend, passes=2)
    judge.choose("q", ["あ", "い"])
    first = len(backend.asked)
    judge.choose("q2", ["あ", "い"])
    assert len(backend.asked) - first == 2  # 本番 2 回だけ。校正は使い回し


# --- 迷ったら聞く -------------------------------------------------------------


def test_a_close_call_is_handed_to_the_human():
    backend = Scripted(answers={"半休で処理する": 1.0, "全休で処理する": 0.8},
                       words=["半休ですか、全休ですか？"])
    got = judge_of(backend, margin=0.7).choose("どちらで処理する",
                                               ["半休で処理する", "全休で処理する"])
    assert got.ask
    assert got.choice == ""
    assert got.index == -1
    assert got.question == "半休ですか、全休ですか？"
    assert "1 位と 2 位の差" in got.reason


def test_the_ask_label_lets_the_model_say_it_does_not_know():
    """選択肢に答が無いときのための記号。選ばれたら、人に聞く。"""
    backend = Scripted(answers={"あ": 0.0, "い": 0.0, ASK_TEXT: 5.0},
                       words=["この画面は初めてです。どうしますか？"])
    got = judge_of(backend).choose("q", ["あ", "い"])
    assert got.ask
    assert got.question == "この画面は初めてです。どうしますか？"
    assert "人に聞く" in got.reason


def test_asking_can_be_forbidden_where_there_is_nobody_to_ask():
    backend = Scripted(answers={"あ": 1.0, "い": 0.9})
    got = judge_of(backend, margin=0.0).choose("q", ["あ", "い"], allow_ask=False)
    assert not got.ask
    assert ASK_TEXT not in got.scores


def test_the_question_falls_back_to_the_plain_one_when_nothing_is_written():
    backend = Scripted(answers={"あ": 1.0, "い": 1.0}, words=[])
    got = judge_of(backend).choose("どっちにする", ["あ", "い"])
    assert got.ask and got.question == "どっちにする"


# --- 断る ---------------------------------------------------------------------


def test_too_many_choices_is_refused_rather_than_guessed():
    backend = Scripted()
    with pytest.raises(ValueError, match="選択肢が多すぎます"):
        judge_of(backend).choose("q", [f"案{i}" for i in range(MAX_CHOICES + 1)])


def test_no_choices_at_all_is_a_programming_error():
    with pytest.raises(ValueError):
        judge_of(Scripted()).choose("q", [])


def test_labels_never_use_i_or_o():
    """1 と 0 に見える記号は使わない。Z は人に聞くために空けてある。"""
    assert "I" not in ALPHABET and "O" not in ALPHABET and "Z" not in ALPHABET


# --- 渡す文 -------------------------------------------------------------------


def test_the_prompt_carries_the_days_trail_and_what_was_taught():
    context = Context(now="2026-09-20（日）09:31", where="勤怠管理/日次処理",
                      trail=("09:00 ログインした",), knowledge=("土日は休み",),
                      variables={"対象日": "9/20"})
    text = build("今日の行はどれ", ["8 日", "9 日"], ["A", "B"], context=context,
                 ask_label="Z")
    assert "09:00 ログインした" in text
    assert "土日は休み" in text
    assert "対象日: 9/20" in text
    assert "A: 8 日" in text and "Z: " in text


def test_the_calibration_prompt_is_the_same_shape_with_the_content_removed():
    real = build("本当の質問", ["あ", "い"], ["A", "B"], ask_label="Z")
    hollow = blank(["あ", "い"], ["A", "B"], ask_label="Z")
    assert "本当の質問" in real and "本当の質問" not in hollow
    assert "A: あ" in hollow and "B: い" in hollow
    assert real.splitlines()[0] == hollow.splitlines()[0]


def test_pictures_and_sound_go_before_the_words():
    """指示が最後にあるほうが、指示どおりに答える（実測）。"""
    from r10.judge.backend import _content

    parts = _content(Ask("指示", images=(b"png",), audio=(b"wav",)))
    assert [p["type"] for p in parts] == ["image_url", "input_audio", "text"]


def test_an_unseen_label_gets_a_floor_rather_than_nothing():
    backend = Scripted(answers={"あ": 1.0})
    got = backend.score(Ask(build("q", ["あ", "い"], ["A", "B"])), ["A", "B"])
    assert got["B"] == FLOOR


# --- 記録 ---------------------------------------------------------------------


def test_every_judgement_is_handed_to_the_recorder():
    seen = []
    backend = Scripted(answers={"あ": 3.0, "い": 0.0})
    judge = Judge(backend, record=lambda decision, detail: seen.append((decision, detail)))
    judge.choose("何をする", ["あ", "い"], kind="次の一手")
    assert len(seen) == 1
    decision, detail = seen[0]
    assert decision.choice == "あ"
    assert detail["kind"] == "次の一手"
    assert detail["choices"] == ["あ", "い"]
    assert set(detail["labels"]) >= {"A", "B"}


def test_forbidding_the_question_always_yields_a_real_choice():
    """**聞けないなら、必ず選ぶ。**

    迷ったまま ``ask`` を立てると ``index`` が -1 になり、呼んだ側が
    ``choices[-1]`` を——いちばん最後の選択肢を黙って——選んでしまう。
    常駐の「返事のあと」で実際にそれが起きた。
    """
    backend = Scripted(answers={"あ": 1.0, "い": 0.99, "う": 0.98})
    got = judge_of(backend, margin=5.0).choose("q", ["あ", "い", "う"],
                                               allow_ask=False)
    assert not got.ask
    assert got.index == 0 and got.choice == "あ"
    assert "聞けないので" in got.reason


def test_a_close_call_still_says_how_close_it_was():
    backend = Scripted(answers={"あ": 1.0, "い": 0.9})
    got = judge_of(backend, margin=5.0).choose("q", ["あ", "い"], allow_ask=False)
    assert "差 0.10" in got.reason
