"""Text normalisation for comparing OCR output against scenario text.

Japanese business screens mix full-width and half-width forms freely, and OCR
engines insert and drop spaces inside Japanese text almost at random.  Every
comparison in r10 goes through :func:`normalize` first so that scenario authors
can write what they see rather than what the OCR engine happened to emit.
"""

from __future__ import annotations

import re
import unicodedata

# Trailing decoration that labels carry on screen but authors rarely type.
# Stripped from both ends of both sides of a comparison.
_TRIM = "：:*＊※・.。、,　 \t\r\n（）()[]［］【】<>＜＞"

_WS = re.compile(r"[\s　]+")


def normalize(text: str) -> str:
    """Canonical form used for all matching.

    - NFKC folds full-width alphanumerics, half-width katakana and the many
      duplicate punctuation code points onto one representation.
    - All whitespace is removed.  OCR splits ``日次 計算`` and joins
      ``日 次計算`` unpredictably; whitespace carries no meaning in Japanese UI
      labels, so removing it is strictly safer than trying to align it.
    - ASCII is lower-cased.
    - Decorative leading/trailing punctuation is trimmed.

    Internal punctuation is deliberately kept: ``43:33/45:00`` and ``1/6`` lose
    their meaning without it.
    """
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = _WS.sub("", s)
    s = s.lower()
    s = s.strip(_TRIM)
    return s


# Character groups that OCR confuses on Japanese business screens.  Members of
# a group substitute for one another at reduced cost during distance
# computation.  This is what lets ``木確`` still resolve to ``本確`` while
# keeping ``未確`` a genuinely different string.
_CONFUSABLE_GROUPS: tuple[str, ...] = (
    # kanji pairs that differ by one short stroke
    "本木",
    "未末",
    "日目曰",
    "土士",
    "千干",
    "大犬太",
    "己已巳",
    "天夭",
    "刀力",
    "宮官",
    "貝目",
    "問間",
    "陣障",
    # observed on a real 12px screen capture with Windows OCR:
    #   月間時間外 -> 月問時問外 / 管理集計 -> 管理隼計 / 未処理 -> 禾処埋・床処理
    "集隼",
    "未禾床",
    "理埋",
    "働動",
    "確碓",
    "状犬",
    # katakana / kanji / latin homoglyphs
    "口ロ0oO〇",
    "工エ",
    "エェ",
    "ツシ",
    "ソン",
    "八ハ",
    "二ニ2",
    "夕タ",
    "へヘ",
    "力カ",
    "十ナ",
    "ー一－‐-—―",
    "1lI｜|",
    "5s",
    "8bB",
    "9g",
    "6b",
    "z2",
    "。.",
    "、,",
)

def _merge_groups(groups: tuple[str, ...]) -> list[set[str]]:
    """Merge groups that share a character into single equivalence classes.

    Some characters legitimately belong to more than one confusion pair (力 is
    confused with both 刀 and カ).  Keeping only the first group a character
    appeared in would silently drop the other pair, so overlapping groups are
    unioned instead.
    """
    classes: list[set[str]] = []
    for group in groups:
        chars = set(group)
        overlapping = [c for c in classes if c & chars]
        for c in overlapping:
            chars |= c
            classes.remove(c)
        classes.append(chars)
    return classes


_CONFUSABLE: dict[str, int] = {}
for _gid, _class in enumerate(_merge_groups(_CONFUSABLE_GROUPS)):
    for _ch in _class:
        _CONFUSABLE[_ch] = _gid


def confusable(a: str, b: str) -> bool:
    """True when two characters are a known OCR confusion pair."""
    if a == b:
        return True
    ga = _CONFUSABLE.get(a)
    return ga is not None and ga == _CONFUSABLE.get(b)


def looks_numeric(text: str) -> bool:
    return bool(re.fullmatch(r"[0-9０-９.,:：/／\-ー－\s]+", text or ""))


_DURATION = re.compile(r"^(\d{1,4}):(\d{1,2})$")


def to_number(text: str) -> float | None:
    """Parse a screen value as a number, tolerating separators and units."""
    s = normalize(text)
    s = re.sub(r"[,，]", "", s)
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    value = float(m.group())
    return value


def to_minutes(text: str) -> int | None:
    """Parse ``43:33`` style durations into whole minutes.

    Attendance systems show worked time as ``HH:MM`` where HH regularly exceeds
    24, so this cannot go through ``datetime``.
    """
    s = normalize(text)
    # Values are often shown as "used/limit"; take the left side.
    s = s.split("/")[0]
    m = _DURATION.match(s)
    if not m:
        return None
    hours, minutes = int(m.group(1)), int(m.group(2))
    if minutes >= 60:
        return None
    return hours * 60 + minutes
