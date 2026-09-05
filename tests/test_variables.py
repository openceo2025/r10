"""``${...}`` expansion."""

from __future__ import annotations

from datetime import datetime

import pytest

from r10.variables import Context, VariableError, expand, expand_deep, format_date

NOW = datetime(2026, 9, 5, 14, 30, 15)


def ctx(**kw) -> Context:
    kw.setdefault("now", NOW)
    return Context(**kw)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("${today}", "2026/09/05"),
        ("${today:M/D}", "9/5"),
        ("${today:MM/DD}", "09/05"),
        ("${today:YYYY-MM-DD}", "2026-09-05"),
        ("${today-1d:M/D}", "9/4"),
        ("${today+1d:M/D}", "9/6"),
        ("${today-1M:YYYY/MM}", "2026/08"),
        ("${today-1y:YYYY}", "2025"),
        ("${now:HH:mm}", "14:30"),
    ],
)
def test_dates(text, expected):
    assert expand(text, ctx()) == expected


def test_unpadded_tokens_are_what_screens_show():
    """``9/5`` is how a Japanese business screen prints a date, not ``09/05``."""
    assert format_date(NOW, "M/D") == "9/5"
    assert format_date(NOW, "MM/DD") == "09/05"


def test_month_arithmetic_clamps_to_the_shorter_month():
    assert expand("${today-1M:M/D}", ctx(now=datetime(2026, 3, 31))) == "2/28"


def test_inputs_and_formats():
    c = ctx(inputs={"targetDate": "2026-09-05", "who": "02286"})
    assert expand("${input.targetDate:M/D}", c) == "9/5"
    assert expand("${input.who}", c) == "02286"


def test_reads_feed_later_steps():
    c = ctx(reads={"status": "本確"})
    assert expand("状態は${read.status}です", c) == "状態は本確です"


def test_ask_is_asked_once():
    calls: list[str] = []

    def ask(label: str) -> str:
        calls.append(label)
        return "02286"

    c = ctx(ask=ask)
    assert expand("${ask:社員番号}/${ask:社員番号}", c) == "02286/02286"
    assert calls == ["社員番号"]


def test_ask_without_an_interactive_channel_explains_itself():
    with pytest.raises(VariableError) as exc:
        expand("${ask:社員番号}", ctx())
    assert "--input" in str(exc.value)


def test_unknown_input_names_the_missing_key():
    with pytest.raises(VariableError) as exc:
        expand("${input.nope}", ctx())
    assert "nope" in str(exc.value)


def test_env():
    assert expand("${env:R10_TEST}", ctx(env={"R10_TEST": "x"})) == "x"


def test_non_strings_pass_through():
    assert expand(7, ctx()) == 7
    assert expand_deep({"a": ["${today:M/D}", 3]}, ctx()) == {"a": ["9/5", 3]}
