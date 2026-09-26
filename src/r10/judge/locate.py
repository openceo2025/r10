"""場所を探す — 画面を 4 つに割って「どれにあるか」を選ばせ、繰り返す。

判定器（SLM）に座標を言わせない、は r10 の決まり（D-043）。4B のモデルが
「(812, 344)」と答えても当たらないし、当たったかどうかも確かめられない。
**選ばせるなら、確率で比べられる。** だから座標を当てさせる代わりに、

    画面を十字で 4 つに割る → 「押すべきものはどの区画か」を選ばせる
    → 選ばれた区画をさらに 4 つに割る → また選ばせる → …

を、区画がボタンくらいの大きさになるまで繰り返す（利用者の発案、D-059）。
1 回あたりは 4 択なので、Jev と同じ「選ぶだけ」の使い方で済み、迷い具合
（1 位と 2 位の差）も毎回数字で出る。

見せ方は実測で決めた（E4B、作った業務画面の 8 か所）:

    区画の枠を重ねて描く（格子になる）      1/8
    4 区画を別々の絵にして 4 枚見せる        0〜1/8
    左右・上下の 2 択を繰り返す              0/8（6 段では絞り切れない）
    十字の線＋角に番号、896px               4/8
    十字の線＋角に番号、1280px              5/8   ← これ

**それでも半分しか当たらないので、最後は文字で確かめる。** 押すものに文字が
あれば（「保存」ボタン）、判定器が絞った区画の中だけを OCR で読み、その文字
の箱の真ん中を押す（:func:`snap`）。判定器が絞り、r10 の目が確かめる——
選ぶのは判定器、場所を決めるのは r10、という分け方（D-042）のまま。

区画は少し重ねて切る（境目にまたがったボタンが、どれかに丸ごと入るように）。
迷った段（差が小さい）ではそれ以上割らず、そこまでの区画を返す。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 区画を広げる割合。0.25 なら、境目の両側に区画の 1/4 ずつ重なる。
OVERLAP = 0.25
# これより小さくなったら割らない（画面の px）。ボタン 1 つくらい。
SMALLEST = 56
# 深さの上限。1920 幅でも 5〜6 段でボタンの大きさまで来る。
MAX_DEPTH = 6
# 見せる絵の長辺。896 より 1280 のほうが当たった（5/8 と 4/8）。
SHOWN = 1280
# この差に届かない段では、それ以上割らない。
SURE = 0.7
# 1 段目だけの逃げ道。画面のどこにも無いなら、無理に選ばせない。
NOWHERE = "どの区画にも無い"
NAMES = ("1（左上）", "2（右上）", "3（左下）", "4（右下）")
LINE = "#ff00ff"
QUOTED = re.compile(r"[「『\"]([^」』\"]+)[」』\"]")


@dataclass(frozen=True)
class Box:
    """画面の上の四角（画面の px）。"""

    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def grown(self, by: float, within: "Box") -> "Box":
        """``by`` 倍に広げる（``within`` からははみ出さない）。"""
        dx, dy = int(self.w * (by - 1) / 2), int(self.h * (by - 1) / 2)
        left, top = max(within.x, self.x - dx), max(within.y, self.y - dy)
        right = min(within.right, self.right + dx)
        bottom = min(within.bottom, self.bottom + dy)
        return Box(left, top, max(1, right - left), max(1, bottom - top))


@dataclass
class Step:
    """1 段ぶんの判断。"""

    region: Box
    cells: list[Box]
    chose: int  # -1 は「どこにも無い」
    margin: float
    scores: dict[str, float] = field(default_factory=dict)


@dataclass
class Found:
    """探した結果。``box`` はいちばん深く絞れた区画。"""

    box: Box | None
    steps: list[Step] = field(default_factory=list)
    stopped: str = ""  # 途中で止まった理由（空なら最後まで絞れた）
    snapped: str = ""  # 文字で確かめられたら、その文字
    exact: tuple[int, int] | None = None  # 文字で確かめた点

    @property
    def point(self) -> tuple[int, int] | None:
        if self.exact is not None:
            return self.exact
        return self.box.center if self.box is not None else None

    @property
    def sure(self) -> bool:
        """押してよいくらい確かか。**文字で確かめたか、最後まで迷わず絞れたか。**"""
        return self.exact is not None or (self.box is not None and not self.stopped)

    def describe(self) -> str:
        if self.point is None:
            return f"見つかりませんでした（{self.stopped}）"
        path = " → ".join(NAMES[s.chose].split("（")[0] + f"(差{s.margin:.1f})"
                          for s in self.steps if s.chose >= 0)
        x, y = self.point
        head = (f"({x}, {y})　文字「{self.snapped}」で確かめました" if self.snapped else
                f"({x}, {y}) のあたり {self.box.w}×{self.box.h}px")
        tail = f"　途中で止まりました: {self.stopped}" if self.stopped else ""
        return f"{head}　道筋: {path or '（なし）'}{tail}"


def quarters(region: Box, overlap: float = OVERLAP) -> list[Box]:
    """4 つの区画。**少しずつ重ねる**（境目のボタンがどれかに丸ごと入るように）。"""
    half_w, half_h = region.w / 2, region.h / 2
    pad_w, pad_h = half_w * overlap, half_h * overlap
    out: list[Box] = []
    for row in (0, 1):
        for col in (0, 1):
            left = region.x + col * half_w - (pad_w if col else 0)
            top = region.y + row * half_h - (pad_h if row else 0)
            out.append(Box(int(round(left)), int(round(top)),
                           int(round(half_w + pad_w)), int(round(half_h + pad_h))))
    return out


def grid(image, region: Box, origin: tuple[int, int] = (0, 0)):
    """``region`` を切り出して拡大し、**十字の線と、外側の角に小さな番号**を描く。

    重なった区画の枠をそのまま描くと、線が格子状に交わって「どこが 3 か」が
    絵から読めなかった。見せるのは重ならない 4 等分で、重ねるのは選ばれた
    あとに切り出すときだけ。番号は中身を隠さないよう外側の角に小さく置く。
    """
    from PIL import Image, ImageDraw

    ox, oy = origin
    crop = image.crop((region.x - ox, region.y - oy,
                       region.right - ox, region.bottom - oy)).convert("RGB")
    scale = SHOWN / max(crop.width, crop.height, 1)
    shown = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))),
                        Image.LANCZOS)
    draw = ImageDraw.Draw(shown, "RGBA")
    w, h = shown.size
    draw.line((w // 2, 0, w // 2, h), fill=LINE, width=5)
    draw.line((0, h // 2, w, h // 2), fill=LINE, width=5)
    size = max(16, int(min(w, h) * 0.06))
    font = _font(size)
    for index in range(4):
        x = 4 if index % 2 == 0 else w - size - 14
        y = 4 if index < 2 else h - size - 14
        draw.rectangle((x, y, x + size + 10, y + size + 10), fill=LINE + "d8")
        draw.text((x + 5, y + 2), str(index + 1), fill="white", font=font)
    return shown


def _font(size: int):
    from PIL import ImageFont

    for name in ("meiryob.ttc", "meiryo.ttc", "arialbd.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def locate(judge, image, target: str, *, origin: tuple[int, int] = (0, 0),
           region: Box | None = None, context=None, smallest: int = SMALLEST,
           max_depth: int = MAX_DEPTH, sure: float = SURE, audio=(),
           on_step=None) -> Found:
    """``image``（画面）の上で ``target`` を探す。文字の確かめは :func:`snap`。

    ``target`` は人の言葉（「青い『送信』ボタン」「左の一覧のいちばん上」）。
    ``origin`` は ``image`` の左上が画面のどこか（``Frame.origin``）。
    ``on_step`` を渡すと、1 段ごとに :class:`Step` が届く（道筋を出すため）。
    """
    from r10.judge.marks import to_png

    judge = _uncalibrated(judge)
    ox, oy = origin
    here = region or Box(ox, oy, image.width, image.height)
    found = Found(None)
    for depth in range(max_depth):
        if here.w < smallest * 2 and here.h < smallest * 2:
            break  # もうボタンくらい
        cells = quarters(here)
        choices = list(NAMES) + ([NOWHERE] if depth == 0 else [])
        decision = judge.choose(
            _question(target, depth), choices, context=context,
            images=[to_png(grid(image, here, origin), limit=0)], audio=list(audio),
            allow_ask=False, kind=f"場所を探す（{depth + 1} 段目）")
        index = NAMES.index(decision.choice) if decision.choice in NAMES else -1
        step = Step(here, cells, index, decision.margin, dict(decision.scores))
        found.steps.append(step)
        if on_step is not None:
            on_step(step)
        if index < 0:
            found.stopped = "判定器が「どの区画にも無い」と答えました"
            return found
        if decision.margin < sure:
            # 迷った段。ここで選ばれた区画はまだ当てずっぽうかもしれないので、
            # **その手前（いまの区画）**を「このあたり」として返す。
            found.box = here if depth else cells[index]
            found.stopped = (f"{depth + 1} 段目で迷いました（差 {decision.margin:.2f}、"
                             f"しきい値 {sure:.2f}）")
            return found
        here = cells[index]
        found.box = here
    return found


def _uncalibrated(judge):
    """校正を切った同じ判定器。

    校正は「中身を抜いた問い」で記号の偏りを測って引く。中身を抜くと絵も
    抜けるので、ここで測れるのは**絵の無いときの**偏りで、区画選びには合わ
    ない（実測: 校正ありは 5/8、なしは 6〜7/8）。
    """
    from r10.judge.choice import Judge

    if not isinstance(judge, Judge) or not judge.calibrate:
        return judge
    return Judge(judge.backend, passes=judge.passes, margin=judge.margin,
                 calibrate=False, log=judge.log, record=judge.record)


def _question(target: str, depth: int) -> str:
    where = "画面" if depth == 0 else "拡大した画面の一部"
    return (f"{where}を十字の線で 4 つに分けてあります（1=左上、2=右上、3=左下、"
            "4=右下。角に番号）。\n"
            f"押すべきもの:「{target}」\nそれがあるのはどの区画ですか。")


def words_in(target: str) -> list[str]:
    """押すものの説明から、画面に書いてあるはずの文字を取り出す。

    「『保存』ボタン」なら「保存」。括弧が無ければ、説明の頭の言葉（ボタン・
    アイコンなどの言い方を除いたもの）。
    """
    quoted = [q.strip() for q in QUOTED.findall(target) if q.strip()]
    if quoted:
        return quoted
    bare = re.sub(r"(ボタン|アイコン|リンク|タブ|欄|を押す|を押して)$", "", target.strip())
    return [bare] if bare and len(bare) <= 12 else []


def snap(found: Found, image, target: str, ocr, *, origin: tuple[int, int] = (0, 0),
         grow: float = 1.6) -> Found:
    """判定器が絞った区画の中を OCR で読み、**書いてある文字**で場所を確かめる。

    区画を少し広げて読む（絞りすぎて文字の端が切れていることがある）。文字が
    見つかれば、その箱の真ん中を ``exact`` にする。見つからなければそのまま——
    文字の無いアイコンは、判定器の区画の真ん中が答になる。
    """
    if found.box is None or ocr is None:
        return found
    wanted = words_in(target)
    if not wanted:
        return found
    ox, oy = origin
    whole = Box(ox, oy, image.width, image.height)
    area = found.box.grown(grow, whole)
    crop = image.crop((area.x - ox, area.y - oy, area.right - ox, area.bottom - oy))
    try:
        boxes = ocr.read(crop)
    except Exception:  # noqa: BLE001 - 読めなければ判定器の答のまま
        return found
    # 文字の照合は r10 の click: と同じもの（matching.find）を使う。OCR は
    # 「変更をコミット」を「変更を」「コミッ」に割って読むことがあり、ただの
    # 部分一致では見つからなかった（実画面で確かめた）。find は隣り合う箱を
    # つないで、読み崩れも許して探す。
    hit = _match(boxes, wanted, crop.width, crop.height)
    if hit is not None:
        found.exact = (area.x + hit.x + hit.w // 2, area.y + hit.y + hit.h // 2)
        found.snapped = hit.text
        return found
    # 区画の中に無ければ、画面全体で探す。**1 つだけ**見つかったときに限る
    # （2 つ以上あるなら、どれかを決めるのは判定器の区画のほう）。
    try:
        everything = ocr.read(image)
    except Exception:  # noqa: BLE001
        return found
    hit = _match(everything, wanted, image.width, image.height)
    if hit is not None:
        found.exact = (ox + hit.x + hit.w // 2, oy + hit.y + hit.h // 2)
        found.snapped = hit.text
    return found


def _match(boxes, wanted: list[str], width: int, height: int):
    """``wanted`` のどれかに**ただ 1 つ**当たる箱。無い・2 つ以上なら None。"""
    from r10.matching import find
    from r10.types import Screen

    screen = Screen.of(list(boxes), width=width, height=height)
    for word in wanted:
        result = find(screen, word)
        if result.ok and result.box is not None:
            return result.box
    return None


def draw_path(image, found: Found, origin: tuple[int, int] = (0, 0)):
    """道筋を元の画面に描く（実験室と、人に確かめてもらう絵のため）。"""
    from PIL import ImageDraw

    colours = ("#e5484d", "#0091ff", "#30a46c", "#f5a524")
    ox, oy = origin
    shown = image.convert("RGB").copy()
    draw = ImageDraw.Draw(shown, "RGBA")
    for depth, step in enumerate(found.steps):
        if step.chose < 0:
            continue
        cell = step.cells[step.chose]
        draw.rectangle((cell.x - ox, cell.y - oy, cell.right - ox - 1, cell.bottom - oy - 1),
                       outline=colours[depth % len(colours)], width=3)
    if found.point is not None:
        x, y = found.point
        x, y = x - ox, y - oy
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline="#e5484d", width=4)
        draw.line((x - 16, y, x + 16, y), fill="#e5484d", width=2)
        draw.line((x, y - 16, x, y + 16), fill="#e5484d", width=2)
    return shown


def available(judge) -> tuple[bool, str]:
    """この判定器で場所を探せるか。**目が無ければ探せない**（Jev も）。"""
    backend = getattr(judge, "backend", judge)
    try:
        sees = bool((getattr(backend, "modalities", lambda: {})() or {}).get("vision"))
    except Exception:  # noqa: BLE001 - 分からなければ試させる
        return True, ""
    if not sees:
        return False, "この判定器は画像を受け取れません（場所を探すには目が要ります）"
    return True, ""


__all__ = ["Box", "Found", "NOWHERE", "Step", "available", "draw_path", "grid",
           "locate", "quarters", "snap", "words_in"]
