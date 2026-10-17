"""Fuzzy text matching with an explicit refusal-to-guess policy.

The single most dangerous failure mode in screen-driven business automation is
not "could not find the button" — that stops loudly.  It is reading ``未確``
as ``本確`` and reporting success.  Every function here is built around that:
when the evidence is ambiguous the result is an error, never a guess.

Two mechanisms carry most of the weight:

``expect``
    When the caller knows the set of values a field can hold (``未処理`` /
    ``仮確`` / ``本確``), the OCR string is snapped to the nearest candidate.
    A three-way choice is far easier than open-vocabulary recognition, which
    is why a short status cell becomes reliable only once its catalogue is
    declared.

length-scaled thresholds
    A one-character error in a two-character string is a 50% edit distance.
    A fixed similarity threshold is therefore either useless for short strings
    or unusable for long ones.  Thresholds scale with length, and very short
    strings require an exact match unless ``expect`` is supplied.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Sequence

from r10.normalize import confusable, normalize
from r10.types import Box, Region, Screen, fuse

# Substitution cost applied to a known OCR confusion pair, versus 1.0 for an
# unrelated substitution.  Low enough that 本->木 stays a strong match, high
# enough that it never outranks a true exact match.
CONFUSION_COST = 0.35

# A substring hit must stay clearly below a clean whole-string hit, or an
# exact match on "9/5" and a substring hit inside "2026/9/5" land within the
# ambiguity margin of each other and the resolver refuses a match it should
# have made.
SUBSTRING_DISCOUNT = 0.90


def edit_distance(a: str, b: str) -> float:
    """Levenshtein distance with reduced cost for OCR-confusable characters."""
    if a == b:
        return 0.0
    if not a:
        return float(len(b))
    if not b:
        return float(len(a))

    previous = [float(i) for i in range(len(b) + 1)]
    for i, ca in enumerate(a, start=1):
        current = [float(i)]
        for j, cb in enumerate(b, start=1):
            if ca == cb:
                sub = previous[j - 1]
            elif confusable(ca, cb):
                sub = previous[j - 1] + CONFUSION_COST
            else:
                sub = previous[j - 1] + 1.0
            current.append(min(previous[j] + 1.0, current[j - 1] + 1.0, sub))
        previous = current
    return previous[-1]


def similarity(a: str, b: str) -> float:
    """0..1 similarity of two already-normalised strings."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    longest = max(len(a), len(b))
    return max(0.0, 1.0 - edit_distance(a, b) / longest)


def contains_similarity(haystack: str, needle: str) -> float:
    """Similarity of the best window of ``haystack`` against ``needle``.

    OCR frequently merges a label with its neighbour (``対象日2026/09/05``) or
    keeps trailing decoration.  A pure whole-string comparison would reject
    those, so a substring window of the needle's length is also considered,
    discounted slightly so that a clean whole-string match always wins.
    """
    whole = similarity(haystack, needle)
    n = len(needle)
    if n == 0 or len(haystack) <= n:
        return whole
    best = 0.0
    for start in range(len(haystack) - n + 1):
        best = max(best, similarity(haystack[start : start + n], needle))
        if best >= 1.0:
            break
    return max(whole, best * SUBSTRING_DISCOUNT)


def narrow(box: Box, needle: str) -> Box:
    """The part of ``box`` that holds ``needle``, when OCR ran it into a neighbour.

    note's editor has 「下書き保存」 and 「公開に進む」 side by side; Windows OCR
    joins them into one run, 「…下書き保存公開に進む」, and the centre of that
    run is the gap between the two buttons (実機, 2026-10-17).  When the needle
    matched a window of the box rather than the box as a whole, return just
    that window, its x placed by character width (full-width counts 1,
    half-width ½).  Otherwise the box is returned unchanged.
    """
    raw = box.text
    target = normalize(needle)
    chars: list[str] = []
    owner: list[int] = []
    for i, ch in enumerate(raw):
        # normalize() without its edge trim, so every character keeps its place
        for c in unicodedata.normalize("NFKC", ch).lower():
            if c.isspace():
                continue
            chars.append(c)
            owner.append(i)
    text = "".join(chars)
    n = len(target)
    if n == 0 or len(text) <= n:
        return box
    whole = similarity(normalize(raw), target)
    start, best = 0, -1.0
    for s in range(len(text) - n + 1):
        score = similarity(text[s : s + n], target)
        if score > best:
            start, best = s, score
    if best * SUBSTRING_DISCOUNT <= whole:
        return box

    def width(ch: str) -> float:
        return 1.0 if unicodedata.east_asian_width(ch) in ("W", "F") else 0.5

    widths = [width(ch) for ch in raw]
    total = sum(widths) or 1.0
    first, last = owner[start], owner[start + n - 1]
    left = sum(widths[:first]) / total
    right = sum(widths[: last + 1]) / total
    x = box.x + int(round(box.w * left))
    w = max(1, int(round(box.w * (right - left))))
    return Box(raw[first : last + 1], x, box.y, w, box.h, box.conf)


# OCR splits a heading wherever it likes: 勤務表（当月） comes back as
# 「勤務表」 and 「(当月)」 with a gap between them.  No single box then holds
# the text the author wrote, so consecutive boxes on a line are also considered
# — but only after a plain box-by-box search has failed.  Doing it always would
# let a partial fused match ("曜日状態" scoring 0.90 for the needle 状態) sit
# within the ambiguity margin of the real box and turn a good read into a
# refusal.
MAX_FUSED_SPAN = 4
FUSE_GAP_RATIO = 2.5


def fused_candidates(screen: Screen) -> list[Box]:
    """Single boxes plus every short run of adjacent boxes on a line."""
    out = list(screen.boxes)
    for row in screen.rows():
        boxes = row.boxes
        if len(boxes) < 2:
            continue
        heights = sorted(b.h for b in boxes)
        limit = max(8, int(heights[len(heights) // 2] * FUSE_GAP_RATIO))
        for i in range(len(boxes)):
            for n in range(2, MAX_FUSED_SPAN + 1):
                if i + n > len(boxes):
                    break
                span = boxes[i : i + n]
                if any(span[k + 1].x - span[k].x1 > limit for k in range(n - 1)):
                    break
                out.append(fuse(span))
    return out


class Intent(Enum):
    """What the caller intends to do with the match.

    The two intents carry different risk, so they carry different thresholds.
    Failing to find a button wastes a run; misreading a status corrupts a
    business record.
    """

    LOCATE = "locate"  # click / wait / scroll_until / anchors
    READ = "read"  # read / verify — the value becomes an output


@dataclass(frozen=True)
class MatchPolicy:
    """Thresholds governing when a match is accepted."""

    intent: Intent = Intent.LOCATE
    # Minimum similarity, chosen by the length of the sought text.
    long_min: float = 0.72
    short_min: float = 0.85
    exact_below: int = 2  # texts shorter than this must match exactly
    short_below: int = 4  # texts shorter than this use ``short_min``
    # The best match must beat the best differently-spelled rival by this much.
    margin: float = 0.08

    @classmethod
    def for_intent(cls, intent: Intent) -> "MatchPolicy":
        if intent is Intent.READ:
            # Reading is strict: an unaided short read is refused outright and
            # must be given an ``expect`` catalogue instead.
            return cls(
                intent=intent,
                long_min=0.90,
                short_min=1.0,
                exact_below=4,
                short_below=6,
                margin=0.12,
            )
        return cls(intent=intent)

    def min_score(self, needle: str) -> float:
        n = len(needle)
        if n < self.exact_below:
            return 1.0
        if n < self.short_below:
            return self.short_min
        return self.long_min


@dataclass(frozen=True)
class Candidate:
    box: Box
    score: float

    @property
    def text(self) -> str:
        return self.box.text


class MatchStatus(Enum):
    OK = "ok"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"  # two differently-spelled candidates are too close
    MULTIPLE = "multiple"  # the same text appears more than once
    FEATURELESS = "featureless"  # 画像のみ: 模様が無く、どこにでも一致してしまう


@dataclass(frozen=True)
class MatchResult:
    status: MatchStatus
    needle: str
    box: Box | None = None
    score: float = 0.0
    candidates: tuple[Candidate, ...] = ()
    duplicates: tuple[Candidate, ...] = ()
    region: Region | None = None

    @property
    def ok(self) -> bool:
        return self.status is MatchStatus.OK

    def near_misses(self, limit: int = 5) -> tuple[Candidate, ...]:
        """Best scoring candidates regardless of threshold, for error output.

        These are what gets shown to the human — and pasted back into the chat
        that authored the scenario — when a step cannot resolve.
        """
        return self.candidates[:limit]


def find(
    screen: Screen,
    needle: str | Sequence[str],
    *,
    policy: MatchPolicy | None = None,
    region: Region | None = None,
    occurrence: int | None = None,
) -> MatchResult:
    """Locate a single box matching ``needle`` (a string or list of alternatives).

    A list is accepted because date formats vary between systems: an author can
    write ``["${today:M/D}", "${today:MM/DD}"]`` and let the first form that
    resolves win, rather than having to know how the screen renders a date.
    """
    policy = policy or MatchPolicy()
    needles = [needle] if isinstance(needle, str) else list(needle)
    scoped = screen.within(region) if region else screen

    best_result: MatchResult | None = None
    fused: list[Box] | None = None
    for raw in needles:
        result = _find_one(scoped.boxes, raw, policy, region, occurrence)
        if result.status is MatchStatus.NOT_FOUND:
            if fused is None:
                fused = fused_candidates(scoped)
            result = _find_one(fused, raw, policy, region, occurrence)
        if result.ok:
            return result
        # Keep the most informative failure to report back to the author.
        if best_result is None or result.score > best_result.score:
            best_result = result
    assert best_result is not None
    return best_result


def _find_one(
    boxes: Sequence[Box],
    needle: str,
    policy: MatchPolicy,
    region: Region | None,
    occurrence: int | None,
) -> MatchResult:
    target = normalize(needle)
    scored: list[Candidate] = []
    for box in boxes:
        score = contains_similarity(normalize(box.text), target)
        if score > 0.0:
            scored.append(Candidate(box, score))
    scored.sort(key=lambda c: (-c.score, c.box.y, c.box.x))
    candidates = tuple(scored)

    floor = policy.min_score(target)
    accepted = [c for c in scored if c.score >= floor]
    if not accepted:
        return MatchResult(
            MatchStatus.NOT_FOUND,
            needle,
            score=scored[0].score if scored else 0.0,
            candidates=candidates,
            region=region,
        )

    best = accepted[0]
    best_text = normalize(best.text)

    # Identical text appearing several times is a disambiguation problem, not
    # an ambiguity problem: ``occurrence`` resolves it deterministically.
    same = [c for c in accepted if normalize(c.text) == best_text]
    if len(same) > 1:
        if occurrence is None:
            return MatchResult(
                MatchStatus.MULTIPLE,
                needle,
                box=best.box,
                score=best.score,
                candidates=candidates,
                duplicates=tuple(same),
                region=region,
            )
        index = occurrence - 1
        if not 0 <= index < len(same):
            return MatchResult(
                MatchStatus.NOT_FOUND,
                needle,
                score=best.score,
                candidates=candidates,
                duplicates=tuple(same),
                region=region,
            )
        # Reading order, so ``occurrence: 2`` means the second one down the page.
        ordered = sorted(same, key=lambda c: (c.box.y, c.box.x))
        chosen = ordered[index]
        return MatchResult(
            MatchStatus.OK,
            needle,
            box=chosen.box,
            score=chosen.score,
            candidates=candidates,
            duplicates=tuple(same),
            region=region,
        )

    # A differently-spelled rival that scores almost as well means the screen
    # does not distinguish what the author asked for.  Refuse.
    rival = next((c for c in accepted[1:] if normalize(c.text) != best_text), None)
    if rival is not None and (best.score - rival.score) < policy.margin:
        return MatchResult(
            MatchStatus.AMBIGUOUS,
            needle,
            box=best.box,
            score=best.score,
            candidates=candidates,
            region=region,
        )

    return MatchResult(
        MatchStatus.OK,
        needle,
        box=best.box,
        score=best.score,
        candidates=candidates,
        region=region,
    )


@dataclass(frozen=True)
class SnapResult:
    status: MatchStatus
    value: str | None
    observed: str
    score: float = 0.0
    runner_up: str | None = None
    runner_up_score: float = 0.0
    scores: tuple[tuple[str, float], ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.status is MatchStatus.OK


# Snapping is a closed-vocabulary decision, so it tolerates far more OCR noise
# than open recognition — but it still refuses when two candidates are close.
SNAP_MIN_SCORE = 0.55
SNAP_MARGIN = 0.15


def snap(
    observed: str,
    candidates: Iterable[str],
    *,
    min_score: float = SNAP_MIN_SCORE,
    margin: float = SNAP_MARGIN,
) -> SnapResult:
    """Resolve a noisy OCR reading to one of a known set of values.

    This is the mechanism that makes a two-character status cell trustworthy.
    ``本確`` misread as ``木確`` snaps home because ``木`` and ``本`` are a
    declared confusion pair; misread as something equidistant from two
    candidates it returns :attr:`MatchStatus.AMBIGUOUS` rather than picking one.
    """
    obs = normalize(observed)
    scores = sorted(
        ((c, similarity(obs, normalize(c))) for c in candidates),
        key=lambda kv: -kv[1],
    )
    if not scores:
        return SnapResult(MatchStatus.NOT_FOUND, None, observed)

    top, top_score = scores[0]
    runner, runner_score = scores[1] if len(scores) > 1 else (None, 0.0)

    if top_score < min_score:
        return SnapResult(
            MatchStatus.NOT_FOUND,
            None,
            observed,
            top_score,
            runner,
            runner_score,
            tuple(scores),
        )
    if runner is not None and (top_score - runner_score) < margin:
        return SnapResult(
            MatchStatus.AMBIGUOUS,
            None,
            observed,
            top_score,
            runner,
            runner_score,
            tuple(scores),
        )
    return SnapResult(
        MatchStatus.OK, top, observed, top_score, runner, runner_score, tuple(scores)
    )
