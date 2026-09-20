"""``${...}`` expansion for scenario text.

Scenario authors work in a chat window without access to the screen or to a
Python runtime, so the expression language is deliberately tiny: dates with an
offset and a format, scenario inputs, values read earlier in the run, the
environment, and a prompt to the operator.  Anything more would be a program,
and programs belong in the engine rather than in a taught procedure.
"""

from __future__ import annotations

import calendar
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

# ${ name  [+-N unit]  [: format] }
_EXPR = re.compile(r"\$\{([^{}]+)\}")
_DATE_EXPR = re.compile(r"^(today|now)(?:\s*([+-])\s*(\d+)\s*([dwmy]|M))?$")
_TOKEN = re.compile(r"YYYY|YY|MM|DD|HH|mm|ss|M|D")

DEFAULT_DATE_FORMAT = "YYYY/MM/DD"


class VariableError(Exception):
    """A ``${...}`` expression could not be resolved."""


def _add_months(value: date, months: int) -> date:
    total = value.year * 12 + (value.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def shift(value: datetime, sign: str, amount: int, unit: str) -> datetime:
    n = amount if sign == "+" else -amount
    if unit == "d":
        return value + timedelta(days=n)
    if unit == "w":
        return value + timedelta(weeks=n)
    if unit in ("M", "m"):
        moved = _add_months(value.date(), n)
        return datetime.combine(moved, value.time())
    if unit == "y":
        moved = _add_months(value.date(), n * 12)
        return datetime.combine(moved, value.time())
    raise VariableError(f"unknown unit {unit!r}; expected d, w, M or y")


def format_date(value: datetime, fmt: str | None) -> str:
    """Render a date with the scenario token set.

    ``M`` and ``D`` are the unpadded forms, which is how most Japanese business
    screens print a date (``9/5``, not ``09/05``).  ``strftime`` cannot express
    that portably, so the tokens are substituted directly.
    """
    pattern = fmt or DEFAULT_DATE_FORMAT
    table = {
        "YYYY": f"{value.year:04d}",
        "YY": f"{value.year % 100:02d}",
        "MM": f"{value.month:02d}",
        "M": str(value.month),
        "DD": f"{value.day:02d}",
        "D": str(value.day),
        "HH": f"{value.hour:02d}",
        "mm": f"{value.minute:02d}",
        "ss": f"{value.second:02d}",
    }
    return _TOKEN.sub(lambda m: table[m.group()], pattern)


_PARSE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%m/%d",
    "%Y-%m-%dT%H:%M:%S",
)


def coerce_datetime(value: Any, *, today: datetime | None = None) -> datetime | None:
    """Best-effort interpretation of a scenario input as a date."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    if not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in _PARSE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%m/%d":
            base = today or datetime.now()
            parsed = parsed.replace(year=base.year)
        return parsed
    return None


@dataclass
class Context:
    """Everything a ``${...}`` expression may refer to."""

    inputs: dict[str, Any] = field(default_factory=dict)
    reads: dict[str, Any] = field(default_factory=dict)
    now: datetime = field(default_factory=datetime.now)
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    # Asking is injected so that --dry and the tests never block on stdin.
    ask: Callable[[str], str] | None = None
    _asked: dict[str, str] = field(default_factory=dict, repr=False)

    def answer(self, label: str) -> str:
        if label in self._asked:
            return self._asked[label]
        if self.ask is None:
            raise VariableError(
                f"${{ask:{label}}} が必要ですが、対話できません"
                "（--dry では ask は使えません。--input で渡してください）"
            )
        value = self.ask(label)
        self._asked[label] = value
        return value


def _split_format(body: str) -> tuple[str, str | None]:
    head, sep, fmt = body.partition(":")
    return (head.strip(), fmt.strip() if sep else None)


def resolve(body: str, ctx: Context) -> str:
    """Resolve the inside of one ``${...}``."""
    raw = body.strip()

    # ${ask:...} keeps its colon-separated remainder as a human label, so it is
    # handled before the generic name:format split.
    if raw.startswith("ask:"):
        return ctx.answer(raw[4:].strip())
    if raw.startswith("env:"):
        name = raw[4:].strip()
        if name not in ctx.env:
            raise VariableError(f"環境変数 {name} が設定されていません")
        return ctx.env[name]

    name, fmt = _split_format(raw)

    date_match = _DATE_EXPR.match(name)
    if date_match:
        base = ctx.now
        _, sign, amount, unit = date_match.groups()
        if sign:
            base = shift(base, sign, int(amount), unit)
        return format_date(base, fmt)

    if name.startswith("input."):
        key = name[len("input.") :]
        if key not in ctx.inputs:
            raise VariableError(f"入力 {key} が渡されていません")
        return _render(ctx.inputs[key], fmt, ctx)

    if name.startswith("read."):
        key = name[len("read.") :]
        if key in ctx.reads:
            return _render(ctx.reads[key], fmt, ctx)
        # ``read.今日の行.日`` — 1 行まるごと持っている値（judge の行や
        # 表の 1 行）から、列を 1 つ取り出す。行を選ぶのと、その行の中の
        # どこを押すかは別の話なので、指せる必要がある。
        head, dot, column = key.partition(".")
        if dot and isinstance(ctx.reads.get(head), dict):
            row = ctx.reads[head]
            if column not in row:
                raise VariableError(
                    f"{head} に列「{column}」がありません"
                    f"（あるのは: {'、'.join(row) or 'なし'}）")
            return _render(row[column], fmt, ctx)
        raise VariableError(f"まだ read されていない値です: {key}")

    raise VariableError(f"解釈できない変数です: ${{{body}}}")


def _render(value: Any, fmt: str | None, ctx: Context) -> str:
    if isinstance(value, list):
        raise VariableError(
            "一覧は文字列に埋め込めません（rows で読んだ値です）。"
            "上位層の for で 1 行ずつ回してください")
    if fmt:
        moment = coerce_datetime(value, today=ctx.now)
        if moment is not None:
            return format_date(moment, fmt)
    if value is None:
        return ""
    return str(value)


def expand(text: Any, ctx: Context) -> Any:
    """Expand every ``${...}`` in a string.

    Non-strings pass through untouched so that the same function can walk a
    parsed scenario without caring which leaves are text.
    """
    if not isinstance(text, str):
        return text
    if "${" not in text:
        return text
    return _EXPR.sub(lambda m: resolve(m.group(1), ctx), text)


def expand_deep(value: Any, ctx: Context) -> Any:
    """Expand recursively through lists and mappings."""
    if isinstance(value, str):
        return expand(value, ctx)
    if isinstance(value, list):
        return [expand_deep(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: expand_deep(v, ctx) for k, v in value.items()}
    return value
