"""Reading tables off a screen that offers no DOM and no accessibility tree.

Business systems put their answers in grids.  "Did the daily calculation
succeed?" is answered by the status cell on today's row — not by any string
that exists on its own.  This module turns a flat list of OCR boxes into
rows, columns and cells so a scenario can say *the ``状態`` column of the row
containing today's date* and get a trustworthy value back.

Three decisions here matter more than the code:

1. **Rows may span side-by-side tables; columns disambiguate.**  Real pages
   place two independent tables at the same height.  Rather than trying to
   segment tables (fragile), row grouping is allowed to merge them and cell
   selection relies on the column's horizontal band, which belongs to exactly
   one table.

2. **Column bands come from the gaps between headers, not from header extents.**
   Headers are centred over wide columns while values are left-aligned, so a
   header's own x-range frequently fails to cover its own data.  Splitting at
   the midpoint of adjacent header boxes recovers the true band.

3. **Outermost columns extend to the search region's edges.**  Nothing else
   lives out there, and it removes a whole class of off-by-a-few-pixels misses
   on the first and last column.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from r10.matching import Intent, MatchPolicy, MatchResult, MatchStatus, find
from r10.normalize import normalize
from r10.types import FULL_SCREEN, Box, Region, Row, Screen

# 見出し行と認めるのに要るセルの数。1 個の行は表の見出しではなく題名。
MIN_HEADER_CELLS = 2


def _is_ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def join_fragments(boxes: Sequence[Box]) -> str:
    """Join cell fragments the way a human would read them.

    OCR splits a cell unpredictably.  Japanese text must be joined with no
    separator (``日次`` + ``計算`` is one word), while two runs of digits are
    separate values and need a space (``00:00`` + ``80:00``).  The boundary
    characters decide.
    """
    parts = [b.text.strip() for b in boxes if b.text.strip()]
    if not parts:
        return ""
    out = parts[0]
    for part in parts[1:]:
        if out and part and _is_ascii_alnum(out[-1]) and _is_ascii_alnum(part[0]):
            out += " " + part
        else:
            out += part
    return out


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def _heading_like(row: Row, left_edge: int, tol: int = 24) -> bool:
    """A lone left-aligned label, which is how section bars render."""
    return len(row) == 1 and abs(row.x0 - left_edge) <= tol


def section_region(
    screen: Screen,
    heading: str | Sequence[str],
    *,
    until: str | Sequence[str] | None = None,
    region: Region | None = None,
) -> tuple[Region | None, MatchResult]:
    """The band of screen belonging to one section heading.

    The band runs from just under the heading to the next heading-like row at
    the same left edge (or to ``until`` when the author names the boundary
    explicitly).  Scoping a locator to a section is the cheapest large win in
    reliability on dense pages: it removes most duplicate-text ambiguity before
    matching even starts.
    """
    base = region or FULL_SCREEN
    hit = find(screen, heading, policy=MatchPolicy.for_intent(Intent.LOCATE), region=base)
    if not hit.ok or hit.box is None:
        return None, hit

    top = hit.box.y1
    bottom = base.y1 if base.y1 < (1 << 29) else (screen.height or _max_y(screen))

    if until is not None:
        stop = find(screen, until, region=base)
        if stop.ok and stop.box is not None and stop.box.y > hit.box.y:
            bottom = stop.box.y
    else:
        for row in screen.rows():
            if row.y0 <= hit.box.y:
                continue
            if _heading_like(row, hit.box.x):
                bottom = row.y0
                break

    height = max(0, bottom - top)
    return Region(base.x, top, base.w, height, label=f"section:{heading}"), hit


def _max_y(screen: Screen) -> int:
    return max((b.y1 for b in screen.boxes), default=0) + 1


# ---------------------------------------------------------------------------
# Rows and columns
# ---------------------------------------------------------------------------


def row_containing(screen: Screen, box: Box) -> Row | None:
    for row in screen.rows():
        if any(b is box or (b.x == box.x and b.y == box.y and b.text == box.text) for b in row):
            return row
    return None


def find_row(
    screen: Screen,
    anchor: str | Sequence[str],
    *,
    region: Region | None = None,
    occurrence: int | None = None,
    column: str | Sequence[str] | None = None,
) -> tuple[Row | None, MatchResult]:
    """Find the visual row that contains ``anchor``.

    ``column`` restricts the search to one column of the table — "the row whose
    日付 cell reads 9/5" rather than "the row containing 9/5 anywhere".  That
    distinction is what makes a dated row usable in practice: the same date is
    typically also sitting in a search field, a heading, or a second table, and
    without the restriction the resolver can only refuse to choose.

    The row itself is taken from the unscoped screen, so it is never truncated
    by a section boundary that happens to clip its right-hand cells.
    """
    search = screen
    if column is not None:
        header, header_hit = header_row_for(screen, column, region=region)
        if header is None:
            return None, header_hit
        name = normalize(header_hit.box.text) if header_hit.box else ""
        band = next(
            (c for c in column_bands(screen, header, region=region)
             if normalize(c.name) == name),
            None,
        )
        if band is None:
            return None, header_hit
        search = Screen.of(
            b
            for b in (screen.within(region) if region else screen).boxes
            if band.holds(b) and b.cy > header.y1
        )
        region = None  # already applied

    hit = find(
        search,
        anchor,
        policy=MatchPolicy.for_intent(Intent.LOCATE),
        region=region,
        occurrence=occurrence,
    )
    if not hit.ok or hit.box is None:
        return None, hit
    return row_containing(screen, hit.box), hit


@dataclass(frozen=True)
class Column:
    name: str
    x0: int
    x1: int
    header: Box

    def holds(self, box: Box) -> bool:
        return self.x0 <= box.cx < self.x1


def columns_of(header_row: Row, *, region: Region | None = None) -> tuple[Column, ...]:
    """Split a header row into column bands at the midpoints between headers.

    This is the fallback used when a table shows nothing but its header row.
    It is *not* good enough on its own: a wide column with a centred header and
    left-aligned data puts the midpoint boundary to the right of the next
    column's data, silently pulling the neighbour's value into the cell.
    :func:`column_bands` is the real implementation.
    """
    base = region or FULL_SCREEN
    left_edge = base.x if base.x > 0 else min(header_row.x0 - 1, header_row.x0)
    right_edge = base.x1 if base.x1 < (1 << 29) else header_row.x1 + 10_000

    boxes = list(header_row.boxes)
    out: list[Column] = []
    for i, box in enumerate(boxes):
        if i == 0:
            x0 = min(left_edge, box.x)
        else:
            x0 = (boxes[i - 1].x1 + box.x) // 2
        if i == len(boxes) - 1:
            x1 = max(right_edge, box.x1)
        else:
            x1 = (box.x1 + boxes[i + 1].x) // 2
        out.append(Column(box.text, x0, x1, box))
    return tuple(out)


MIN_CORRIDOR = 6


def _corridors(boxes: Sequence[Box], min_gap: int) -> list[tuple[int, int]]:
    """Vertical whitespace corridors running the full height of a table."""
    if not boxes:
        return []
    spans = sorted((b.x, b.x1) for b in boxes)
    merged: list[list[int]] = [list(spans[0])]
    for x0, x1 in spans[1:]:
        if x0 <= merged[-1][1] + min_gap:
            merged[-1][1] = max(merged[-1][1], x1)
        else:
            merged.append([x0, x1])
    return [(merged[i][1], merged[i + 1][0]) for i in range(len(merged) - 1)]


def _table_bottom(screen: Screen, header_row: Row, base: Region) -> int:
    """Where the table under ``header_row`` ends."""
    limit = base.y1 if base.y1 < (1 << 29) else _max_y(screen)
    inside = [b for b in screen.boxes if base.contains(b)]
    if not inside:
        return limit
    left_edge = min(b.x for b in inside)
    for row in screen.rows():
        if row.y0 <= header_row.y1:
            continue
        if row.y0 >= limit:
            break
        if _heading_like(row, left_edge):
            return row.y0
    return limit


def column_bands(
    screen: Screen, header_row: Row, *, region: Region | None = None
) -> tuple[Column, ...]:
    """Derive column bands from the whitespace between columns.

    Header midpoints are not reliable (see :func:`columns_of`).  Neither is the
    whitespace of the table as a whole: a centred header sitting above a narrow
    left-aligned value leaves a gap *inside* its own column that looks exactly
    like a column separator.

    What is reliable is the whitespace between **data cells**.  A data row holds
    one value per column, so every gap between its cells is a real boundary and
    no gap can fall inside a column.  Excluding the header row from the
    projection removes the entire class of false separators, and the header is
    then simply assigned to whichever band its centre falls in — which works
    whether the cell values are left-aligned, centred or right-aligned.

    Falls back to :func:`columns_of` when there is no data to measure.
    """
    base = region or FULL_SCREEN
    bottom = _table_bottom(screen, header_row, base)
    data = [
        b for b in screen.boxes if base.contains(b) and header_row.y1 <= b.cy < bottom
    ]
    if not data:
        return columns_of(header_row, region=region)

    heights = sorted(b.h for b in data)
    median_h = heights[len(heights) // 2]
    min_gap = max(MIN_CORRIDOR, int(median_h * 0.4))

    centres = [(c0 + c1) // 2 for c0, c1 in _corridors(data, min_gap)]
    headers = list(header_row.boxes)
    left_edge = base.x if base.x > 0 else min(min(b.x for b in data), header_row.x0) - 1
    right_edge = (
        base.x1
        if base.x1 < (1 << 29)
        else max(max(b.x1 for b in data), header_row.x1) + 1
    )

    if len(centres) < len(headers) - 1:
        return columns_of(header_row, region=region)

    bounds = _boundaries_for(headers, centres, left_edge, right_edge)
    return tuple(
        Column(box.text, bounds[i], bounds[i + 1], box) for i, box in enumerate(headers)
    )


def _boundaries_for(
    headers: Sequence[Box], centres: Sequence[int], left_edge: int, right_edge: int
) -> list[int]:
    """Pick one boundary per adjacent header pair from the corridor centres.

    With a clean table the counts already agree and each centre is used once.
    When a cell splits into fragments an extra corridor appears; the *leftmost*
    candidate inside a header gap is then the right choice, because a
    within-cell gap always sits to the right of where that cell began.  A gap
    with no candidate at all falls back to the midpoint between the two
    headers.
    """
    if len(headers) - 1 == len(centres):
        return [left_edge, *centres, right_edge]

    bounds = [left_edge]
    for previous, following in zip(headers, headers[1:]):
        window = [c for c in centres if previous.x1 <= c < following.x and c > bounds[-1]]
        bounds.append(window[0] if window else (previous.x1 + following.x) // 2)
    bounds.append(right_edge)
    return bounds


def header_row_for(
    screen: Screen,
    column: str | Sequence[str],
    *,
    above: Row | None = None,
    region: Region | None = None,
) -> tuple[Row | None, MatchResult]:
    """Find the header row that declares ``column``.

    When a target row is supplied, the header is required to sit above it and
    the closest such header wins.  That is what keeps a page with four stacked
    tables from reading a column band out of the wrong table.

    **A header row needs at least two cells.**  Without that rule a page title
    can be taken for a header: OCR dropped ``勤務`` from the real header row, and
    ``勤務`` then matched the title ``勤務表（当月）`` at 0.90 (it contains the
    word).  r10 derived column bands from a one-box line and clicked the wrong
    cell **without saying anything** (docs/DECISIONS.md D-039).  A table with a
    single column is rare; a wrong click is not recoverable.
    """
    base = region or FULL_SCREEN
    scoped = screen.within(base)
    policy = MatchPolicy.for_intent(Intent.LOCATE)

    best: tuple[Row, MatchResult] | None = None
    last_fail: MatchResult | None = None
    for row in screen.rows():
        if above is not None and row.y1 > above.y0:
            continue
        if len(row) < MIN_HEADER_CELLS:
            continue
        candidates = [b for b in row if base.contains(b)]
        if not candidates:
            continue
        hit = find(Screen.of(candidates), column, policy=policy)
        if not hit.ok:
            if last_fail is None or hit.score > last_fail.score:
                last_fail = hit
            continue
        if best is None or row.y0 > best[0].y0:  # closest header above the row
            best = (row, hit)

    if best is not None:
        return best
    if last_fail is not None:
        return None, last_fail
    _ = scoped
    return None, MatchResult(MatchStatus.NOT_FOUND, str(column), region=base)


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CellResult:
    status: MatchStatus
    text: str = ""
    boxes: tuple[Box, ...] = ()
    row: Row | None = None
    column: Column | None = None
    detail: MatchResult | None = None

    @property
    def ok(self) -> bool:
        return self.status is MatchStatus.OK

    @property
    def click_point(self) -> tuple[int, int] | None:
        if self.boxes:
            first, last = self.boxes[0], self.boxes[-1]
            return ((first.x + last.x1) // 2, first.cy)
        if self.row is not None and self.column is not None:
            return ((self.column.x0 + self.column.x1) // 2, self.row.cy)
        return None


def explain_table(screen: Screen, column: str | Sequence[str] | None,
                  region: Region | None = None) -> str:
    """表のどこで詰まったのかを、人が切り分けられる文にする。

    「NOT_FOUND」だけでは、**OCR が読めていないのか、列の切り出しが違うのか、
    その値が本当に無いのか**が分からない。実測でも、同じ表で windows は通り、
    ndl は行ごと 1 つの箱にまとめてしまって通らなかった（D-039）。だから
    失敗したときは、r10 に見えている見出しと、その列の中身をそのまま並べる。
    """
    lines: list[str] = []
    header, hit = header_row_for(screen, column or "", region=region)
    if header is None:
        rows = [r for r in screen.rows() if len(r) >= MIN_HEADER_CELLS]
        shown = "／".join(r.text[:60] for r in rows[:4]) or "（表らしい行がありません）"
        lines.append(f"  見出し行が見つかりません（探した列: {column!r}）")
        lines.append(f"  表らしい行: {shown}")
        return "\n".join(lines)

    bands = column_bands(screen, header, region=region)
    lines.append("  見出し行: " + "｜".join(c.name for c in bands))
    target = None
    if column is not None and hit.box is not None:
        want = normalize(hit.box.text)
        target = next((c for c in bands if normalize(c.name) == want), None)
    if target is not None:
        bottom = _table_bottom(screen, header, region or FULL_SCREEN)
        inside = [b.text for b in screen.boxes
                  if target.holds(b) and header.y1 <= b.cy < bottom]
        shown = "、".join(inside[:12]) or "（空）"
        lines.append(f"  「{target.name}」列の中身: {shown}")
        lines.append("  ここに探している値がそのまま無ければ、"
                     "OCR が隣とくっつけて読んでいます（別のエンジンを試してください）")
    return "\n".join(lines)


def cell(
    screen: Screen,
    *,
    in_row: str | Sequence[str],
    column: str | Sequence[str],
    region: Region | None = None,
    occurrence: int | None = None,
    row_column: str | Sequence[str] | None = None,
) -> CellResult:
    """Read the cell at the intersection of a row anchor and a column header.

    An empty cell is a success with empty text — that is a real answer on a
    screen ("no error recorded"), and conflating it with "could not find the
    cell" would hide genuine state.\n"""
    row, row_hit = find_row(
        screen, in_row, region=region, occurrence=occurrence, column=row_column
    )
    if row is None:
        return CellResult(row_hit.status, detail=row_hit)

    header, header_hit = header_row_for(screen, column, above=row, region=region)
    if header is None:
        return CellResult(header_hit.status, row=row, detail=header_hit)

    target_name = normalize(header_hit.box.text) if header_hit.box else ""
    bands = column_bands(screen, header, region=region)
    band = next((c for c in bands if normalize(c.name) == target_name), None)
    if band is None:
        return CellResult(MatchStatus.NOT_FOUND, row=row, detail=header_hit)

    inside = tuple(b for b in row if band.holds(b))
    return CellResult(
        MatchStatus.OK,
        text=join_fragments(inside),
        boxes=inside,
        row=row,
        column=band,
        detail=row_hit,
    )


# ---------------------------------------------------------------------------
# Whole tables
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableRow:
    """One data row, already split into cells by column header."""

    row: Row
    cells: dict[str, str]

    @property
    def blank(self) -> bool:
        return not any(v for v in self.cells.values())


@dataclass(frozen=True)
class TableResult:
    status: MatchStatus
    columns: tuple[Column, ...] = ()
    rows: tuple[TableRow, ...] = ()
    header: Row | None = None
    detail: MatchResult | None = None

    @property
    def ok(self) -> bool:
        return self.status is MatchStatus.OK

    def band(self, name: str) -> Column | None:
        """The column whose header matches ``name``.

        Matching goes through the same confusion-tolerant search used for
        everything else, so a header OCR'd as ``日忖`` still resolves.
        """
        headers = Screen.of(c.header for c in self.columns)
        hit = find(headers, name, policy=MatchPolicy.for_intent(Intent.LOCATE))
        if not hit.ok or hit.box is None:
            return None
        return next((c for c in self.columns if c.header is hit.box), None)


def table(
    screen: Screen,
    *,
    in_table: str | Sequence[str],
    region: Region | None = None,
) -> TableResult:
    """Every data row of the table whose header row declares ``in_table``.

    This is :func:`cell` without the row anchor: instead of asking for one
    intersection it hands back the whole grid, so the upper layer can loop over
    it.  The table is identified by naming *one of its column headers* — pages
    carry no other stable handle on a table, and a header the scenario already
    wants to read is a name the author has anyway.

    Rows are taken unscoped, exactly as in :func:`cell`, so a section boundary
    that clips the right-hand cells does not truncate the data.  Blank rows are
    dropped: a row that lands inside the table's vertical span but holds nothing
    in any column is spacing, not data.
    """
    header, hit = header_row_for(screen, in_table, region=region)
    if header is None:
        return TableResult(hit.status, detail=hit)

    base = region or FULL_SCREEN
    bands = column_bands(screen, header, region=region)
    bottom = _table_bottom(screen, header, base)

    rows: list[TableRow] = []
    for row in screen.rows():
        if row.cy <= header.y1 or row.cy >= bottom:
            continue
        if not any(base.contains(b) for b in row):
            continue
        entry = TableRow(
            row,
            {c.name: join_fragments([b for b in row if c.holds(b)]) for c in bands},
        )
        if not entry.blank:
            rows.append(entry)

    return TableResult(MatchStatus.OK, columns=bands, rows=tuple(rows),
                       header=header, detail=hit)


# ---------------------------------------------------------------------------
# Relative positioning (for fields that hold no text of their own)
# ---------------------------------------------------------------------------

SIDES = ("right", "left", "below", "above")
DEFAULT_GAP = 60


def near_point(
    screen: Screen,
    anchor: Box,
    side: str = "right",
    *,
    offset: int | None = None,
    region: Region | None = None,
) -> tuple[int, int]:
    """A point to click next to ``anchor``.

    Input fields are usually empty, so there is no box to aim at.  The point is
    placed halfway between the label and whatever text comes next on that side,
    which lands inside the field for typical form layouts.  When nothing
    follows, a fixed offset is used; scenarios can override it when a layout is
    unusually wide.
    """
    if side not in SIDES:
        raise ValueError(f"unknown side {side!r}; expected one of {SIDES}")
    scoped = screen.within(region) if region else screen

    if side in ("right", "left"):
        same_row = [b for b in scoped.boxes if b is not anchor and b.overlaps_y(anchor)]
        if side == "right":
            nxt = min((b for b in same_row if b.x >= anchor.x1), key=lambda b: b.x, default=None)
            if offset is not None:
                return (anchor.x1 + offset, anchor.cy)
            if nxt is not None:
                return ((anchor.x1 + nxt.x) // 2, anchor.cy)
            return (anchor.x1 + DEFAULT_GAP, anchor.cy)
        prev = max((b for b in same_row if b.x1 <= anchor.x), key=lambda b: b.x1, default=None)
        if offset is not None:
            return (anchor.x - offset, anchor.cy)
        if prev is not None:
            return ((prev.x1 + anchor.x) // 2, anchor.cy)
        return (max(0, anchor.x - DEFAULT_GAP), anchor.cy)

    same_col = [
        b
        for b in scoped.boxes
        if b is not anchor and b.x < anchor.x1 and b.x1 > anchor.x  # horizontal overlap
    ]
    if side == "below":
        nxt = min((b for b in same_col if b.y >= anchor.y1), key=lambda b: b.y, default=None)
        if offset is not None:
            return (anchor.cx, anchor.y1 + offset)
        if nxt is not None:
            return (anchor.cx, (anchor.y1 + nxt.y) // 2)
        return (anchor.cx, anchor.y1 + anchor.h)
    prev = max((b for b in same_col if b.y1 <= anchor.y), key=lambda b: b.y1, default=None)
    if offset is not None:
        return (anchor.cx, anchor.y - offset)
    if prev is not None:
        return (anchor.cx, (prev.y1 + anchor.y) // 2)
    return (anchor.cx, max(0, anchor.y - anchor.h))
