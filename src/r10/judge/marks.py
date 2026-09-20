"""印を付けて選ばせる（Set-of-Mark）。

「今日の行はどれ？」に座標で答えさせると、モデルは平気で 12 ピクセル外す。
**画面のほうに印を描いてしまえば**、答えるのは記号 1 文字で済み、外しようが
なくなる。印と選択肢は同じ記号なので、:mod:`r10.judge.choice` の並べ替えと
そのまま噛み合う。

r10 がすでに持っている行の切り出し（:mod:`r10.layout`）の上に描くので、印の
位置は OCR が読んだ行そのもの。**判定器が選んだ行を、r10 が同じ座標で
クリックできる**——これが座標を答えさせない理由でもある。

実測（gemma-4-E4B、520x260 の勤務表、4 行に印）: 正解の記号が -0.000、
2 位が -9.6。約 0.1 秒。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from r10.types import Region

RING = (224, 49, 49)  # 赤。業務画面にはあまり出ない色
TAG_TEXT = (255, 255, 255)
RING_WIDTH = 2
TAG_PAD = 3
FONT_SIZE = 15
FONTS = ("seguisb.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
# 判定器に渡す絵の長辺。大きい画面ほど遅くなる（実測、to_png）。
IMAGE_LIMIT = 1280


@dataclass(frozen=True)
class Mark:
    """1 つの候補。画面上の四角と、それを説明する短い文。

    ``note`` は画像と一緒に文でも渡す。画像だけだと、モデルが印を読み違えた
    ときに気づけない。文と画像が食い違えば margin が下がり、人に聞くほうへ
    倒れる——**曖昧さが黙って消えない**。
    """

    label: str
    region: Region
    note: str = ""
    payload: Any = None  # 選ばれたときに返すもの（行の中身など）


def paint(image, marks: Sequence[Mark], *, origin: tuple[int, int] = (0, 0)):
    """印を描いた画像を新しく作る。元の画像には触らない。

    ``origin`` は画像の左上が画面のどこかを表す。部分を撮った画像に、画面
    座標の ``Region`` を描けるようにするため。
    """
    from PIL import ImageDraw

    canvas = image.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    font = _font()
    ox, oy = origin
    for mark in marks:
        box = (mark.region.x - ox, mark.region.y - oy,
               mark.region.x + mark.region.w - ox,
               mark.region.y + mark.region.h - oy)
        draw.rectangle(box, outline=RING, width=RING_WIDTH)
        _tag(draw, font, mark.label, box[0], box[1], box[3])
    return canvas


def _tag(draw, font, label: str, x0: int, y0: int, y1: int) -> None:
    """記号の札を、枠の左の外側に貼る。外に出られなければ、内側の左端に。

    真ん中や右に置くと、その下の文字（1 文字のセルなど）を隠してしまう。
    隠れた文字は OCR で読んだ値と食い違い、あとで理由の分からない判断に
    なる。左端なら、表の行でも欄の外側でも、たいてい空いている。
    """
    width, height = _measure(draw, font, label)
    size = max(width + 2 * TAG_PAD, height + 2 * TAG_PAD)
    left = x0 - size - 1
    if left < 0:  # 画面の端。枠の内側に入れる
        left = max(0, x0 + 1)
    top = max(0, (y0 + y1 - size) // 2)
    draw.rectangle((left, top, left + size, top + size), fill=RING)
    draw.text((left + size / 2, top + size / 2), label, fill=TAG_TEXT,
              font=font, anchor="mm")


def _measure(draw, font, text: str) -> tuple[int, int]:
    try:
        box = draw.textbbox((0, 0), text, font=font)
        return box[2] - box[0], box[3] - box[1]
    except Exception:  # pragma: no cover - 古い Pillow
        return FONT_SIZE, FONT_SIZE


def _font():
    from PIL import ImageFont

    for name in FONTS:
        try:
            return ImageFont.truetype(name, FONT_SIZE)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=FONT_SIZE)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


def rows_as_marks(rows: Sequence[Any], labels: Sequence[str], *,
                  left: int | None = None, right: int | None = None,
                  describe=None) -> list[Mark]:
    """表の行（:class:`r10.layout.TableRow`）を候補に変える。

    **枠はどの行も同じ幅にする。** 行ごとの文字の外接矩形をそのまま使うと、
    空欄の多い行だけ枠が短くなり、印と行の対応が見て分からなくなる。既定は
    全部の行を合わせた幅——表の中身にぴったり沿う。

    窓の幅いっぱいに引いてはいけない。実測（練習用の勤務表、1500px の窓に
    620px の表）で、表の右に 900px の空白まで枠が伸び、隣の行の枠と重なって
    どれがどれだか見えなくなった。

    高さは行より少し広く取る。OCR の行は文字の外接矩形なので、そのままだと
    枠が文字に食い込む。
    """
    rows = list(rows)
    if not rows:
        return []
    x0 = left if left is not None else min(r.row.x0 for r in rows)
    x1 = right if right is not None else max(r.row.x1 for r in rows)
    out: list[Mark] = []
    for label, entry in zip(labels, rows):
        row = entry.row
        region = Region(x0 - 2, row.y0 - 3, max(1, x1 - x0 + 4),
                        max(1, row.y1 - row.y0 + 6))
        note = describe(entry) if describe else _row_text(entry)
        out.append(Mark(label, region, note, entry))
    return out


def _row_text(entry: Any) -> str:
    cells = getattr(entry, "cells", None)
    if isinstance(cells, dict):
        return "、".join(f"{k}={v}" for k, v in cells.items() if v)
    return str(getattr(entry, "row", entry))


def to_png(image, limit: int = 0) -> bytes:
    """判定器に渡す形。**大きすぎる画面は縮める。**

    実測（3840x1080 のデスクトップ全体、gemma-4-E4B、``r10 judge --look``、
    並べ替え 2 回ぶん）: そのまま渡すと 1.71 秒、長辺 1280 に縮めて 0.76 秒。
    答は同じで、1 位と 2 位の差はむしろ開いた（1.71 → 4.53）。

    判定器は文字を読む係ではない——読むのは r10 の OCR で、読んだ値は文でも
    渡している。ここで要るのは**どこに何があるか**なので、縮めてよい。
    """
    import io

    limit = limit or IMAGE_LIMIT
    longest = max(image.width, image.height)
    if limit and longest > limit:
        scale = limit / longest
        image = image.resize((max(1, int(image.width * scale)),
                              max(1, int(image.height * scale))))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
