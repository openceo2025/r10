"""What r10 needs from an OCR engine, and the post-processing every engine needs.

An engine takes an image and returns :class:`~r10.types.Box` values in that
image's pixel coordinates.  Nothing above this layer knows which engine ran, or
whether the pixels came from a screenshot or a photograph.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from r10.types import Box, fuse as _fuse


class OcrUnavailable(RuntimeError):
    """The engine cannot run here (missing package, missing language pack)."""


class Engine(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(usable, human-readable reason) — never raises."""

    def read(self, image: Any) -> list[Box]:
        """Recognise a PIL image and return boxes in its pixel coordinates."""


@dataclass(frozen=True)
class EngineInfo:
    name: str
    usable: bool
    detail: str


# ---------------------------------------------------------------------------
# Run merging
# ---------------------------------------------------------------------------

# Windows OCR has no way to word-break Japanese, so it returns one box per
# character.  `find(screen, "日次計算")` would never match a box holding a
# single 日.  Characters therefore have to be re-assembled into runs before the
# matcher sees them.
DEFAULT_GAP_RATIO = 0.35
DEFAULT_MIN_GAP = 3


def merge_runs(
    boxes: Sequence[Box],
    *,
    gap_ratio: float = DEFAULT_GAP_RATIO,
    min_gap: int = DEFAULT_MIN_GAP,
) -> list[Box]:
    """Join horizontally adjacent boxes on the same line into runs.

    The split threshold scales with character height, because the gap that
    separates two columns is proportional to the type size while the gap
    between two characters of one word is close to zero.

    Over-splitting is survivable and under-splitting is not: if a run wrongly
    spans two columns, every cell read through it is wrong, whereas a cell that
    stays split into two runs is still joined correctly later by the column
    band.  The threshold is therefore deliberately conservative.
    """
    if not boxes:
        return []

    rows: list[list[Box]] = []
    for box in sorted(boxes, key=lambda b: (b.y, b.x)):
        placed = False
        for row in rows:
            if box.overlaps_y(row[-1], 0.5) or box.overlaps_y(max(row, key=lambda b: b.h), 0.5):
                row.append(box)
                placed = True
                break
        if not placed:
            rows.append([box])

    merged: list[Box] = []
    for row in rows:
        row.sort(key=lambda b: b.x)
        run = [row[0]]
        for box in row[1:]:
            previous = run[-1]
            height = max(1, min(previous.h, box.h))
            threshold = max(min_gap, int(height * gap_ratio))
            if box.x - previous.x1 <= threshold:
                run.append(box)
            else:
                merged.append(_fuse(run))
                run = [box]
        merged.append(_fuse(run))
    return merged


def scale_boxes(boxes: Sequence[Box], factor: float) -> list[Box]:
    """Map boxes recognised on an upscaled image back to source pixels."""
    if factor == 1.0:
        return list(boxes)
    return [
        Box(
            b.text,
            int(round(b.x / factor)),
            int(round(b.y / factor)),
            max(1, int(round(b.w / factor))),
            max(1, int(round(b.h / factor))),
            b.conf,
        )
        for b in boxes
    ]
