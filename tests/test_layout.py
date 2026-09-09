"""The table resolver: rows, centred headers, sections, side-by-side tables."""

from __future__ import annotations

import pytest

from r10.layout import (
    cell,
    column_bands,
    columns_of,
    find_row,
    header_row_for,
    join_fragments,
    near_point,
    section_region,
    table,
)
from r10.matching import MatchStatus
from r10.types import Box, Screen

from fixtures import build_screen, form_screen


def test_rows_group_by_vertical_overlap():
    screen = build_screen()
    rows = screen.rows()
    # Every fixture row is a distinct visual line.
    texts = [r.text for r in rows]
    assert any("社員番号" in t and "氏名" in t for t in texts)
    assert any("02286" in t and "エフエム一郎" in t for t in texts)
    # A row must not swallow the line beneath it.
    assert not any("02286" in t and "02287" in t for t in texts)


def test_band_covers_data_that_lies_outside_its_own_header():
    """The regression this whole design exists for.

    ``月間時間外`` is centred at x≈545 while its data sits at x≈344.  A resolver
    that matched cells against the header box's own extent would find nothing.
    """
    screen = build_screen()
    header, hit = header_row_for(screen, "月間時間外")
    assert header is not None and hit.ok and hit.box is not None

    band = next(c for c in column_bands(screen, header) if c.name == "月間時間外")
    data = next(b for b in screen.boxes if b.text == "43:33/45:00")
    assert not (hit.box.x <= data.cx < hit.box.x1), "fixture must model centred headers"
    assert band.holds(data)


def test_header_midpoints_alone_would_swallow_the_next_column():
    """Why column bands come from whitespace rather than from header midpoints.

    In the side-by-side section the right table's second header is centred far
    to the right of its own left-aligned data.  Splitting at header midpoints
    puts the boundary past that data and pulls it into the previous cell;
    splitting at the empty corridor between columns does not.
    """
    screen = build_screen()
    region, _ = section_region(screen, "勤務表エラー一覧")
    assert region is not None
    header, hit = header_row_for(screen, "勤務日（当月）", region=region)
    assert header is not None and hit.ok

    naive = next(c for c in columns_of(header, region=region) if c.name == "勤務日（当月）")
    good = next(c for c in column_bands(screen, header, region=region) if c.name == "勤務日（当月）")
    neighbour = next(b for b in screen.boxes if b.text == "退勤打刻なし")

    assert naive.holds(neighbour), "midpoint split is expected to over-reach here"
    assert not good.holds(neighbour), "corridor split must stop at the real boundary"


def calendar(screen):
    region, hit = section_region(screen, "勤務表（当月）")
    assert hit.ok and region is not None
    return region


def test_cell_reads_status_of_a_dated_row():
    screen = build_screen()
    got = cell(screen, in_row="9/5", column="状態", region=calendar(screen))
    assert got.ok
    assert got.text == "未処理"


def test_an_unscoped_date_anchor_is_refused_when_it_repeats():
    """``9/5`` appears in two tables on this page.

    Refusing is the correct answer: picking either one would be a coin flip
    that silently reads the wrong table.  Scenario authors scope date anchors
    to a section for exactly this reason.
    """
    screen = build_screen()
    got = cell(screen, in_row="9/5", column="状態")
    assert got.status is MatchStatus.MULTIPLE


def test_cell_picks_the_right_row_among_similar_dates():
    """``9/5`` must not match ``9/15``."""
    screen = build_screen()
    region = calendar(screen)
    assert cell(screen, in_row="9/5", column="実働", region=region).text == "8:15"
    assert cell(screen, in_row="9/15", column="実働", region=region).text == "8:00"


def test_empty_cell_is_a_successful_empty_read():
    """An empty cell is an answer, not a failure to find the cell."""
    screen = build_screen()
    got = cell(screen, in_row="9/6", column="出勤", region=calendar(screen))
    assert got.ok
    assert got.text == ""


def test_side_by_side_tables_do_not_bleed_into_each_other():
    """Rows may span two tables; the column band keeps the read honest."""
    screen = build_screen()
    region, _ = section_region(screen, "勤務表エラー一覧")
    assert region is not None

    got = cell(screen, in_row="9/5", column="勤務日（当月）", region=region)
    assert got.ok
    assert got.text == "9/5"

    left_cell = cell(screen, in_row="8/12", column="勤務日（前月）", region=region)
    assert left_cell.ok
    assert left_cell.text == "8/12"


def test_section_region_bounds_the_search():
    screen = build_screen()
    region, hit = section_region(screen, "勤務表（当月）")
    assert hit.ok and region is not None

    inside = {b.text for b in screen.within(region).boxes}
    assert "日付" in inside and "本確" in inside
    # The summary table above and the error tables below are excluded.
    assert "月間時間外" not in inside
    assert "エラー内容" not in inside


def test_section_scoping_disambiguates_a_repeated_column_name():
    """``エラー内容`` appears twice; a section plus a column band resolves it."""
    screen = build_screen()
    region, _ = section_region(screen, "勤務表エラー一覧")
    assert region is not None
    got = cell(screen, in_row="9/5", column="エラー内容", region=region, occurrence=None)
    # Two columns are named エラー内容 in this section, so the header lookup is
    # ambiguous and must refuse rather than pick the left one arbitrarily.
    assert got.status is MatchStatus.MULTIPLE


def test_missing_row_reports_not_found_with_near_misses():
    screen = build_screen()
    got = cell(screen, in_row="12/25", column="状態", region=calendar(screen))
    assert got.status is MatchStatus.NOT_FOUND
    assert got.detail is not None
    assert got.detail.near_misses(), "author needs candidates to correct the scenario"


def test_a_date_that_collides_with_a_duration_is_refused():
    """On an attendance screen, dates and durations look alike.

    ``9/30`` does not exist, but ``9/3`` (a date) and ``9:30`` (worked hours)
    are each one edit away and score identically.  Guessing between them would
    read a value from an unrelated column.
    """
    screen = build_screen()
    got = cell(screen, in_row="9/30", column="状態", region=calendar(screen))
    assert got.status is MatchStatus.AMBIGUOUS


def test_near_point_lands_between_label_and_next_text():
    """Input fields hold no text, so the click point is inferred from the gap."""
    screen = form_screen()
    anchor = next(b for b in screen.boxes if b.text == "対象日")
    x, y = near_point(screen, anchor, "right")
    assert anchor.x1 < x < 420, "must land in the empty field, not on the button"
    assert y == anchor.cy


def test_near_point_falls_back_to_a_fixed_gap():
    screen = Screen.of([Box("備考", 40, 100, 40, 20)], width=800, height=600)
    anchor = screen.boxes[0]
    x, _ = near_point(screen, anchor, "right")
    assert x > anchor.x1


@pytest.mark.parametrize(
    "fragments,expected",
    [
        (["日次", "計算"], "日次計算"),
        (["00:00", "80:00"], "00:00 80:00"),
        (["43:33/45:00"], "43:33/45:00"),
        (["エフエム", "一郎"], "エフエム一郎"),
    ],
)
def test_join_fragments_respects_script_boundaries(fragments, expected):
    boxes = [Box(t, i * 100, 0, 80, 20) for i, t in enumerate(fragments)]
    assert join_fragments(boxes) == expected


def test_find_row_accepts_alternative_date_formats():
    screen = build_screen()
    row, hit = find_row(screen, ["09/05", "9/5"], region=calendar(screen))
    assert hit.ok and row is not None
    assert "未処理" in row.text


# --- whole tables -----------------------------------------------------------


def test_table_returns_every_data_row_split_into_cells():
    screen = build_screen()
    region, _ = section_region(screen, "勤務表（当月）")
    result = table(screen, in_table="日付", region=region)

    assert result.ok
    assert [r.cells["日付"] for r in result.rows] == ["9/3", "9/4", "9/5", "9/6", "9/15"]
    assert [r.cells["状態"] for r in result.rows] == [
        "本確", "本確", "未処理", "仮確", "未処理",
    ]


def test_table_keeps_empty_cells_rather_than_shifting_them_left():
    """9/6 has no times.  Those cells must read empty, not borrow 9/15's."""
    screen = build_screen()
    region, _ = section_region(screen, "勤務表（当月）")
    saturday = next(
        r for r in table(screen, in_table="日付", region=region).rows
        if r.cells["日付"] == "9/6"
    )
    assert saturday.cells["出勤"] == ""
    assert saturday.cells["退勤"] == ""
    assert saturday.cells["状態"] == "仮確"


def test_table_does_not_reach_into_the_next_section():
    """Without a region the table still stops where its own section ends."""
    screen = build_screen()
    result = table(screen, in_table="日付")
    assert result.ok
    assert "8/12" not in [r.cells["日付"] for r in result.rows]


def test_table_named_by_a_column_that_two_tables_share():
    """Side-by-side tables both have エラー内容; the header found decides."""
    screen = build_screen()
    result = table(screen, in_table="勤務日（前月）")
    assert result.ok
    assert [r.cells["勤務日（前月）"] for r in result.rows] == ["8/12"]


def test_table_band_tolerates_the_punctuation_ocr_swaps():
    """Half-width parentheses are what OCR returns; normalisation absorbs it."""
    screen = build_screen()
    result = table(screen, in_table="勤務日（前月）")
    assert result.band("勤務日(前月)") is not None
    assert result.band("勤務日(前月)").name == "勤務日（前月）"


def test_table_band_refuses_a_header_it_cannot_place():
    """A two-character header one substitution away is *not* guessed at.

    Nothing separates 状態 from 状熊 but a stroke, and a wrong column here
    silently reads the neighbour's values for every row.  The band lookup
    returns nothing and the caller stops.
    """
    screen = build_screen()
    region, _ = section_region(screen, "勤務表（当月）")
    result = table(screen, in_table="日付", region=region)
    assert result.band("状熊") is None


def test_table_reports_a_missing_header_rather_than_guessing():
    screen = build_screen()
    result = table(screen, in_table="存在しない見出し")
    assert not result.ok
    assert result.status is not MatchStatus.OK


# --- 見出し行の条件と、詰まったときの説明 -----------------------------------


def table_screen(*, header_has_column: bool = True):
    """題名 + 見出し + 明細。実画面（Socia）の形に寄せてある。"""
    boxes = [Box("勤務表（当月）", 10, 10, 120, 20)]
    heads = [("状況", 20), ("日", 90), ("曜", 140)]
    if header_has_column:
        heads.append(("勤務", 200))
    for text, x in heads:
        boxes.append(Box(text, x, 50, 14 * len(text), 14))
    for index, (state, day, week) in enumerate(
            [("未", "8", "火"), ("未", "9", "水"), ("済", "10", "木")]):
        y = 80 + index * 26
        boxes += [Box(state, 20, y, 14, 14), Box(day, 90, y, 10, 14),
                  Box(week, 140, y, 14, 14), Box("出勤1(FLEX)", 200, y, 90, 14)]
    return Screen.of(boxes)


def test_a_single_line_is_not_a_header_row():
    """題名を見出し行と間違えない。

    実測: OCR が見出しから「勤務」を落とし、「勤務」が題名『勤務表（当月）』に
    0.90 で一致した。r10 は 1 行の題名から列を割り出し、**黙って違うセルを
    押した**（docs/DECISIONS.md D-039）。
    """
    screen = table_screen(header_has_column=False)
    header, hit = header_row_for(screen, "勤務")
    assert header is None
    assert hit.status is not MatchStatus.OK


def test_a_real_header_row_is_still_found():
    screen = table_screen()
    header, hit = header_row_for(screen, "勤務")
    assert header is not None and hit.ok
    assert "状況" in header.text and "日" in header.text


def test_a_cell_is_not_guessed_when_the_header_is_missing():
    screen = table_screen(header_has_column=False)
    got = cell(screen, in_row="8", column="勤務", row_column="日")
    assert not got.ok
    assert got.click_point is None


def test_a_single_character_cell_resolves():
    """1 文字のセル（日=8）でも行を特定できる。Socia の勤務表がこの形。"""
    screen = table_screen()
    got = cell(screen, in_row="8", column="勤務", row_column="日")
    assert got.ok and got.text == "出勤1(FLEX)"


def test_the_explanation_shows_the_headers_and_the_column_contents():
    """NOT_FOUND だけでは、OCR の問題か表の問題かが切り分けられない。"""
    from r10.layout import explain_table

    text = explain_table(table_screen(), "日")
    assert "見出し行:" in text and "状況" in text
    assert "「日」列の中身:" in text
    assert "8" in text and "9" in text


def test_the_explanation_says_when_there_is_no_header_row():
    from r10.layout import explain_table

    lonely = Screen.of([Box("勤務表（当月）", 10, 10, 120, 20)])
    text = explain_table(lonely, "日")
    assert "見出し行が見つかりません" in text
