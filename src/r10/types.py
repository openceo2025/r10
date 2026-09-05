"""Core value types shared by every layer.

These types are deliberately free of any dependency on how the pixels were
obtained.  A ``Box`` produced by OCR over a desktop screenshot and a ``Box``
produced by OCR over a photograph of a monitor are indistinguishable here.
That is the whole point: everything above this module survives the eventual
move from ``mss`` screenshots to a camera.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence


@dataclass(frozen=True)
class Box:
    """A single text fragment recognised somewhere on screen.

    Coordinates are in screen pixels, origin top-left, matching what the input
    layer expects for clicks.
    """

    text: str
    x: int
    y: int
    w: int
    h: int
    conf: float = 1.0

    @property
    def x1(self) -> int:
        return self.x + self.w

    @property
    def y1(self) -> int:
        return self.y + self.h

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def center(self) -> tuple[int, int]:
        return (self.cx, self.cy)

    def shifted(self, dx: int, dy: int) -> "Box":
        return Box(self.text, self.x + dx, self.y + dy, self.w, self.h, self.conf)

    def overlaps_y(self, other: "Box", min_ratio: float = 0.5) -> bool:
        """True when two boxes share enough vertical extent to be one row.

        Vertical overlap is used instead of centre distance so that a tall
        section heading and a short cell value are not forced together, and so
        that a row with mixed font sizes still groups correctly.
        """
        top = max(self.y, other.y)
        bottom = min(self.y1, other.y1)
        overlap = bottom - top
        if overlap <= 0:
            return False
        return overlap >= min_ratio * min(self.h, other.h)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Box({self.text!r}, {self.x},{self.y},{self.w},{self.h})"


@dataclass(frozen=True)
class Row:
    """Boxes that sit on the same visual line, ordered left to right."""

    boxes: tuple[Box, ...]

    @property
    def y0(self) -> int:
        return min(b.y for b in self.boxes)

    @property
    def y1(self) -> int:
        return max(b.y1 for b in self.boxes)

    @property
    def cy(self) -> int:
        return (self.y0 + self.y1) // 2

    @property
    def x0(self) -> int:
        return min(b.x for b in self.boxes)

    @property
    def x1(self) -> int:
        return max(b.x1 for b in self.boxes)

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def text(self) -> str:
        return " ".join(b.text for b in self.boxes)

    def __iter__(self) -> Iterator[Box]:
        return iter(self.boxes)

    def __len__(self) -> int:
        return len(self.boxes)


@dataclass(frozen=True)
class Region:
    """A rectangular restriction on where a locator may look.

    ``window`` and ``in_section`` both collapse into one of these before any
    matching happens, so the resolver only ever deals with a rectangle.
    """

    x: int = 0
    y: int = 0
    w: int = 1 << 30
    h: int = 1 << 30
    label: str = "screen"

    @property
    def x1(self) -> int:
        return self.x + self.w

    @property
    def y1(self) -> int:
        return self.y + self.h

    def contains(self, box: Box) -> bool:
        return (
            box.cx >= self.x
            and box.cx < self.x1
            and box.cy >= self.y
            and box.cy < self.y1
        )

    def intersect(self, other: "Region") -> "Region":
        x = max(self.x, other.x)
        y = max(self.y, other.y)
        x1 = min(self.x1, other.x1)
        y1 = min(self.y1, other.y1)
        return Region(x, y, max(0, x1 - x), max(0, y1 - y), f"{self.label}/{other.label}")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        if self.w >= 1 << 29 and self.h >= 1 << 29:
            return f"Region(all, label={self.label!r})"
        return f"Region({self.x},{self.y},{self.w},{self.h}, label={self.label!r})"


FULL_SCREEN = Region()


@dataclass
class Screen:
    """One observation of the screen: the OCR boxes plus their source size."""

    boxes: tuple[Box, ...]
    width: int = 0
    height: int = 0
    source: str = ""
    _rows: tuple[Row, ...] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def of(cls, boxes: Iterable[Box], **kw) -> "Screen":
        return cls(tuple(boxes), **kw)

    def within(self, region: Region) -> "Screen":
        """A new Screen restricted to ``region`` (coordinates are unchanged)."""
        return Screen(
            tuple(b for b in self.boxes if region.contains(b)),
            self.width,
            self.height,
            self.source,
        )

    def rows(self) -> tuple[Row, ...]:
        if self._rows is None:
            self._rows = group_rows(self.boxes)
        return self._rows

    def __len__(self) -> int:
        return len(self.boxes)


def fuse(run: Sequence[Box]) -> Box:
    """Combine adjacent boxes into the single box a reader would see.

    Text is joined without a separator because Japanese has no word spacing;
    the rectangle is the union.
    """
    if len(run) == 1:
        return run[0]
    x = min(b.x for b in run)
    y = min(b.y for b in run)
    x1 = max(b.x1 for b in run)
    y1 = max(b.y1 for b in run)
    return Box(
        "".join(b.text for b in run),
        x, y, x1 - x, y1 - y,
        sum(b.conf for b in run) / len(run),
    )


def group_rows(boxes: Sequence[Box], min_ratio: float = 0.5) -> tuple[Row, ...]:
    """Cluster boxes into visual rows using vertical overlap.

    Two boxes belong to the same row when their vertical extents overlap by at
    least ``min_ratio`` of the shorter box's height.  Overlap beats
    centre-distance clustering on real business screens because a single row
    often mixes a 12px value with a 16px bold label, and a fixed tolerance
    derived from median height either splits those or merges adjacent rows.
    """
    if not boxes:
        return ()
    ordered = sorted(boxes, key=lambda b: (b.y, b.x))
    rows: list[list[Box]] = [[ordered[0]]]
    for box in ordered[1:]:
        # Compare against the row member with the largest vertical extent so a
        # tall box anchors the row rather than the most recently added one.
        anchor = max(rows[-1], key=lambda b: b.h)
        if box.overlaps_y(anchor, min_ratio):
            rows[-1].append(box)
        else:
            rows.append([box])
    return tuple(Row(tuple(sorted(r, key=lambda b: b.x))) for r in rows)
