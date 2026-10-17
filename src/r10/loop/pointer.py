"""押す場所を探す — モデルに画面の上で言わせる（D-072）。

画像どうしの一致率（``template.py``）では探さない。人が撮った絵を照合の
型にすると、画面が少し変わるだけで外れ、外れたら人が撮り直すことになる。
ここでは**モデルが画面を見て場所を言う**。前に押した絵があれば「前はこう
見えた」と添えて見せるだけで、照合はしない。

既存の探し方は 3 つ。どれが効くかはモデルで違うので、実験で決める
（``tools/pointing/try_pointing.py``、D-072）。

``direct``    画面全体を見せて、座標を 1 回言わせる
``zoom``      ``direct`` のあと、その周りを切り出して拡大し、もう一度言わせる。
              大きな画面の上の小さなボタンは、1 回目では数十 px ずれる
``quarters``  画面を 4 つに割って選ばせ、繰り返す（D-059、:mod:`r10.judge.locate`）

測定専用に ``marks``（OCRの箱に番号の印）と ``quarters-fine``（10段の分割）も
ある。文章を書けない頭をペットに入れる前の測定だけに使う（D-077）。

最後に、押す点の周りに赤い丸を描いて「ここは○○ですか」と 2 択で聞く
（:meth:`Pointer.confirm`）。2 択なので、以前の判定器の「確率で比べる」が
そのまま効き、迷いが数字で出る。
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from r10.judge.locate import Box

DIRECT, ZOOM, QUARTERS, MARKS, QUARTERS_FINE = "direct", "zoom", "quarters", "marks", "quarters-fine"
METHODS = (DIRECT, ZOOM, QUARTERS, MARKS, QUARTERS_FINE)
SHOWN = 1280  # モデルに見せる絵の長辺
ZOOM_PART = 1 / 3  # 拡大して見せる範囲（画面の幅・高さに対する割合）
YES, NO = "はい", "いいえ"
Watch = Callable[[str, Any], None]


@dataclass(frozen=True)
class Spot:
    x: int
    y: int
    how: str  # 「座標」「座標→拡大」「4 分割」「人」
    sure: float | None = None  # 確かめの差（nats）。正なら「はい」寄り。None は確かめていない
    note: str = ""

    @property
    def point(self) -> tuple[int, int]:
        return self.x, self.y

    def describe(self) -> str:
        sure = "" if self.sure is None else f"・確かめ {self.sure:+.1f}"
        return f"({self.x}, {self.y}) {self.how}{sure}"


class Pointer:
    def __init__(self, brain, *, method: str = ZOOM, style: str = "k", check: bool = True,
                 zooms: int = 1, shown: int = SHOWN):
        self.brain = brain
        self.method = method if method in METHODS else ZOOM
        self.style = style
        self.check = check
        self.zooms = max(1, int(zooms))  # 拡大して言い直させる回数（1 回ごとに 1/3 へ）
        self.shown = int(shown) or SHOWN  # モデルに見せる画像の長辺（ロードセットで変える）
        self._judge = None
        self.last_candidates = []

    def find(self, image, target: str, *, origin: tuple[int, int] = (0, 0),
             refs: Sequence[bytes] = (), watch: Watch | None = None,
             rough: bool = False) -> Spot | None:
        """画面（``image``、左上が画面の ``origin``）の上の ``target``。無ければ None。

        ``watch`` を渡すと、いまどこを見ているかを知らせる（人に見せるため）:
        ``watch("whole", None)`` 画面全体、``watch("zoom", Box)`` 拡大している範囲、
        ``watch("check", (x, y))`` 確かめている点（どれも画像の上の座標）。
        ``rough`` なら 1 回だけ聞いて終わる（拡大も確かめもしない。スクロールの場所など、
        だいたいで足りるとき）。
        """
        watch = watch or (lambda _kind, _where: None)
        if self.method == MARKS:
            spot = self._marks(image, target, origin)
        elif self.method in (QUARTERS, QUARTERS_FINE) and (not rough or not getattr(self.brain.backend, "writes", True)):
            spot = self._quarters(image, target, origin)
        else:
            spot = self._direct(image, target, origin, refs, watch, rough)
        if spot is None or not self.check or rough:
            return spot
        watch("check", (spot.x - origin[0], spot.y - origin[1]))
        sure = self.confirm(image, spot.point, target, origin=origin)
        return Spot(spot.x, spot.y, spot.how, sure, spot.note)

    # -- 探し方 ---------------------------------------------------------------

    def _direct(self, image, target: str, origin, refs, watch: Watch,
                rough: bool = False) -> Spot | None:
        ox, oy = origin
        watch("whole", None)
        got = self.brain.where(png_of(image, self.shown), target, style=self.style, refs=refs)
        if got is None:
            return None
        x, y = got[0] * image.width, got[1] * image.height
        how = "座標"
        for depth in range(self.zooms if self.method == ZOOM and not rough else 0):
            area = around(x, y, image.width, image.height, ZOOM_PART ** (depth + 1))
            watch("zoom", area)
            part = image.crop((area.x, area.y, area.right, area.bottom))
            again = self.brain.where(
                png_of(part, self.shown), target, style=self.style, refs=refs,
                note="1 枚目は、画面の一部を切り出して拡大したものです。")
            if again is None:
                break
            x, y = area.x + again[0] * area.w, area.y + again[1] * area.h
            how += "→拡大"
        return Spot(int(round(ox + x)), int(round(oy + y)), how)

    def _quarters(self, image, target: str, origin) -> Spot | None:
        from r10.judge.locate import locate

        # 2026-10-05、6段の区画の中心はベルの正解から2px外れた。既存設定は残し、
        # 測定専用の細かい道だけ10段・最小8pxまで割る（D-077）。
        detail = {"max_depth": 10, "smallest": 8} if self.method == QUARTERS_FINE else {}
        found = locate(self.judge(), image, target, origin=origin, **detail)
        if found.point is None:
            return None
        x, y = found.point
        return Spot(x, y, "4 分割（細かく）" if detail else "4 分割", note=found.describe())

    def _marks(self, image, target, origin):
        from r10.judge.mark_pointer import choose_mark
        point, candidates = choose_mark(self.judge(), image, target, shown=self.shown)
        self.last_candidates = candidates
        return (Spot(point[0] + origin[0], point[1] + origin[1], "印")
                if point is not None else None)

    # -- 確かめる -------------------------------------------------------------

    def judge(self):
        from r10.judge.choice import Judge

        if self._judge is None:
            self._judge = Judge(self.brain.backend, passes=2, calibrate=False)
        return self._judge

    def confirm(self, image, point: tuple[int, int], target: str, *,
                origin: tuple[int, int] = (0, 0)) -> float | None:
        """点の周りに赤い丸を描いて「ここは target か」を 2 択で聞く。正なら「はい」寄り。"""
        try:
            picture = ringed(image, (point[0] - origin[0], point[1] - origin[1]))
            decision = self.judge().choose(
                f"赤い丸の真ん中にあるのは「{target}」ですか。", [YES, NO],
                images=[png_of(picture, self.shown)], allow_ask=False, kind="押す場所の確かめ")
        except Exception:  # noqa: BLE001 - 確かめられなくても、探した点は使える
            if not getattr(self.brain.backend, "writes", True):
                raise
            return None
        return decision.margin if decision.choice == YES else -decision.margin


def around(x: float, y: float, width: int, height: int, part: float) -> Box:
    """(x, y) を真ん中にした、画面の ``part`` 倍の四角（画面からははみ出さない）。"""
    w, h = max(1, int(width * part)), max(1, int(height * part))
    left = int(min(max(0, x - w / 2), max(0, width - w)))
    top = int(min(max(0, y - h / 2), max(0, height - h)))
    return Box(left, top, min(w, width), min(h, height))


def ringed(image, point: tuple[int, int], size: tuple[int, int] = (480, 270)):
    """点の周りを切り出して 2 倍にし、赤い丸を描く。"""
    from PIL import ImageDraw

    w, h = size
    area = Box(int(min(max(0, point[0] - w // 2), max(0, image.width - w))),
               int(min(max(0, point[1] - h // 2), max(0, image.height - h))),
               min(w, image.width), min(h, image.height))
    part = image.crop((area.x, area.y, area.right, area.bottom)).convert("RGB")
    part = part.resize((part.width * 2, part.height * 2))
    pen = ImageDraw.Draw(part)
    cx, cy = (point[0] - area.x) * 2, (point[1] - area.y) * 2
    pen.ellipse((cx - 22, cy - 22, cx + 22, cy + 22), outline="#ff1a1a", width=4)
    return part


def png_of(image, limit: int = SHOWN) -> bytes:
    """モデルに見せる PNG。長辺を ``limit`` に揃える（小さければ拡大する）。"""
    from PIL import Image

    scale = limit / max(image.width, image.height, 1)
    if abs(scale - 1) > 0.01:
        image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                             Image.LANCZOS)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()
