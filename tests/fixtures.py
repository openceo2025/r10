"""Synthetic OCR output modelled on a real attendance screen.

Everything in these fixtures reproduces a property that makes real screens
hard, so that the resolver is tested against the difficulty rather than
against a convenient idealisation:

* Column headers are **centred** while cell values are **left aligned**, so a
  header's own horizontal extent often does not overlap its own data at all.
* Several independent tables are stacked down the page under grey section
  bars, all with a ``社員番号``-like first column.
* Two unrelated tables sit **side by side** at the same height.
* Statuses are two characters long, which is below the length at which
  open-vocabulary OCR can be trusted.
"""

from __future__ import annotations

from r10.types import Box, Screen

SCREEN_W, SCREEN_H = 2000, 1100
LEFT = 10  # left edge shared by every section heading


def centred(text: str, band: tuple[int, int], y: int, h: int = 20, cw: int = 16) -> Box:
    """A header box centred inside its column band, as real tables render."""
    w = max(cw, len(text) * cw)
    cx = (band[0] + band[1]) // 2
    return Box(text, cx - w // 2, y, w, h)


def left(text: str, band: tuple[int, int], y: int, h: int = 20, cw: int = 16) -> Box:
    """A left-aligned value box, inset slightly from the band's left edge."""
    return Box(text, band[0] + 4, y, max(cw, len(text) * cw), h)


# --- section 1: 管理集計一覧 -------------------------------------------------

SUMMARY_BANDS = [
    (5, 105),
    (105, 340),
    (340, 750),
    (750, 1185),
    (1185, 1480),
    (1480, 1990),
]
SUMMARY_HEADERS = ["社員番号", "氏名", "月間時間外", "年間時間外", "特別条項回数", "健康管理時間"]
SUMMARY_ROWS = [
    ["02286", "エフエム一郎", "43:33/45:00", "93:05/360:00", "1/6", "00:00/80:00"],
    ["02287", "エフエム二郎", "00:00/45:00", "00:00/360:00", "0/6", "00:00/80:00"],
    ["02290", "エフエム三郎", "21:00/45:00", "27:25/360:00", "0/6", "00:00/80:00"],
]

# --- section 2: 勤務表（当月） ----------------------------------------------

CAL_BANDS = [(5, 120), (120, 220), (220, 400), (400, 560), (560, 720), (720, 900)]
CAL_HEADERS = ["日付", "曜日", "状態", "出勤", "退勤", "実働"]
CAL_ROWS = [
    ["9/3", "水", "本確", "09:00", "18:00", "8:00"],
    ["9/4", "木", "本確", "09:00", "19:30", "9:30"],
    ["9/5", "金", "未処理", "09:00", "18:15", "8:15"],
    ["9/6", "土", "仮確", "", "", ""],
    ["9/15", "月", "未処理", "09:00", "18:00", "8:00"],
]

# --- section 3: two unrelated tables side by side ---------------------------

LEFT_BANDS = [(5, 200), (200, 900)]
LEFT_HEADERS = ["勤務日（前月）", "エラー内容"]
LEFT_ROWS = [["8/12", "打刻漏れ"]]

RIGHT_BANDS = [(1000, 1200), (1200, 1900)]
RIGHT_HEADERS = ["勤務日（当月）", "エラー内容"]
RIGHT_ROWS = [["9/5", "退勤打刻なし"]]


def build_screen(
    *,
    calendar_rows: list[list[str]] | None = None,
    include_side_by_side: bool = True,
) -> Screen:
    boxes: list[Box] = []
    y = 30

    boxes.append(Box("管理集計一覧", LEFT, y, 110, 22))
    y += 40
    for header, band in zip(SUMMARY_HEADERS, SUMMARY_BANDS):
        boxes.append(centred(header, band, y))
    y += 30
    for row in SUMMARY_ROWS:
        for value, band in zip(row, SUMMARY_BANDS):
            if value:
                boxes.append(left(value, band, y))
        y += 28

    y += 30
    boxes.append(Box("勤務表（当月）", LEFT, y, 120, 22))
    y += 40
    for header, band in zip(CAL_HEADERS, CAL_BANDS):
        boxes.append(centred(header, band, y))
    y += 30
    for row in calendar_rows if calendar_rows is not None else CAL_ROWS:
        for value, band in zip(row, CAL_BANDS):
            if value:
                boxes.append(left(value, band, y))
        y += 28

    if include_side_by_side:
        y += 30
        boxes.append(Box("勤務表エラー一覧", LEFT, y, 130, 22))
        y += 40
        for header, band in zip(LEFT_HEADERS, LEFT_BANDS):
            boxes.append(centred(header, band, y))
        for header, band in zip(RIGHT_HEADERS, RIGHT_BANDS):
            boxes.append(centred(header, band, y))
        y += 30
        for lrow, rrow in zip(LEFT_ROWS, RIGHT_ROWS):
            for value, band in zip(lrow, LEFT_BANDS):
                boxes.append(left(value, band, y))
            for value, band in zip(rrow, RIGHT_BANDS):
                boxes.append(left(value, band, y))
            y += 28

    return Screen.of(boxes, width=SCREEN_W, height=SCREEN_H, source="fixture")


def form_screen() -> Screen:
    """A small form where the input field holds no text of its own."""
    return Screen.of(
        [
            Box("対象日", 40, 100, 60, 20),
            # the input box itself is empty — nothing to OCR between 対象日 and 日次計算
            Box("日次計算", 420, 100, 80, 24),
            Box("社員番号", 40, 140, 70, 20),
            Box("02286", 200, 140, 60, 20),
        ],
        width=800,
        height=600,
        source="form",
    )
