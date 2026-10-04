"""画面が変わったか — モデルの「うまくいった」を、そのまま信じないために（D-072）。

2026-10-04 の実地で、gemma-4-E4B は同じ見出しを 6 回押し、6 回とも「うまく
いった」と答えた。画面はほとんど変わっていなかった。押す前と後の画面を
r10 の側で比べ、**何も変わっていないのに「うまくいった」とは扱わない**。

比べるのは 2 か所。

* 画面全体（縮めて比べる。窓が開いた・前に出た、のような大きな変化）
* 押した点の周り（チェックが付いた・欄にカーソルが出た、のような小さな変化）

タスクバーの時計のような小さな動きは、全体の割合ではしきい値に届かない。
"""

from __future__ import annotations

WHOLE = 0.003  # 画面全体で、これより多くの画素が変わっていたら「変わった」
NEAR = 0.01  # 押した点の周りで、これより多くの画素が変わっていたら「変わった」
LEVEL = 24  # 明るさがこれより違えば、その画素は変わった
AROUND = (320, 200)  # 押した点の周りとして比べる大きさ


def changed(before, after, point: tuple[int, int] | None = None) -> bool:
    """``before`` と ``after``（同じ大きさの画面）が違うか。``point`` は画像の上の座標。"""
    if before is None or after is None:
        return True
    if before.size != after.size:
        return True
    a, b = before.convert("L"), after.convert("L")
    small = (max(1, a.width // 4), max(1, a.height // 4))
    if _share(a.resize(small), b.resize(small)) > WHOLE:
        return True
    if point is None:
        return False
    w, h = AROUND
    x, y = point
    box = (max(0, x - w // 2), max(0, y - h // 2), min(a.width, x + w // 2),
           min(a.height, y + h // 2))
    if box[2] <= box[0] or box[3] <= box[1]:
        return False
    return _share(a.crop(box), b.crop(box)) > NEAR


def _share(a, b) -> float:
    """変わった画素の割合。"""
    from PIL import ImageChops

    diff = ImageChops.difference(a, b).point(lambda v: 255 if v > LEVEL else 0)
    return diff.histogram()[255] / max(1, a.width * a.height)
