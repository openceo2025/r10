"""Normalisation: fold the noise, keep the meaning."""

from __future__ import annotations

import pytest

from r10.normalize import confusable, normalize, to_minutes, to_number


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("日次 計算", "日次計算"),
        ("　日次　計算　", "日次計算"),
        ("対象日：", "対象日"),
        ("ＡＢＣ１２３", "abc123"),
        ("ｶﾀｶﾅ", "カタカナ"),
        ("（当月）", "当月"),
        ("※必須", "必須"),
    ],
)
def test_normalize_folds_presentation_noise(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize("raw", ["43:33/45:00", "1/6", "09:00"])
def test_normalize_keeps_internal_punctuation(raw):
    """``43:33/45:00`` is meaningless once its separators are stripped."""
    assert normalize(raw) == raw


def test_confusable_pairs_are_symmetric_and_transitive_within_a_class():
    assert confusable("本", "木") and confusable("木", "本")
    assert confusable("力", "カ") and confusable("刀", "力")
    assert not confusable("本", "未")


def test_to_minutes_handles_hours_beyond_a_day():
    assert to_minutes("43:33") == 43 * 60 + 33
    assert to_minutes("43:33/45:00") == 43 * 60 + 33
    assert to_minutes("8:15") == 495
    assert to_minutes("abc") is None
    assert to_minutes("12:75") is None


def test_to_number_tolerates_separators():
    assert to_number("1,234") == 1234
    assert to_number("0/6") == 0
    assert to_number("") is None
