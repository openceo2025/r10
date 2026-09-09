"""画像で指す——切り抜いた絵が、いま画面のどこにあるかを探す。

`matching.py` が文字に対してやっていることの、画像版。

当初は「文字で指せないものだけの逃げ道」と位置づけていたが、実画面で
そうではないと分かった（docs/DECISIONS.md D-032）。**人がスクリーンショットを
撮って渡したものは、その人が「ここだ」と指したもの**なので、OCR がその語を
読めるかどうかに関わらず、そちらを使う方が確実になる。

OCR の精度は画面とエンジンによって変わり、これから良くもなる。だから
「OCR は当てにならない」ではなく、**その画面で測ってから決める**。文字が
信用できるのは、スキャンにその語が 1 つだけはっきり出ているときに限る。

`wait` と `scroll_until` も画像を取れる。押すのと同じ照合を通すので、
「探すときは見つかったのに押せない」が起きない。

## 判断の考え方は文字と同じ

見つからないときに近いものを押さない。同じ絵が 2 つあるなら選ばずに止まる。
「たぶんこれだろう」で押した先が「削除」かもしれない、という道具なので、
迷ったら止まる方に倒す。

## 閾値は暫定値

`MIN_SCORE = 0.90` は実物の画面で検証した数字ではない。**社内の実画面で数枚
試して、外れた例を材料に決め直すべき数字**（docs/DECISIONS.md D-021）。
だから失敗したときは必ず**実際の得点を出す**。0.2 なら別物、0.88 なら
拡大率かアンチエイリアスの違い、と人が切り分けられる。

## 拡大率が違うと一致しない

同じ倍率で撮り、同じ倍率で走らせること。150% で撮った絵は 100% の画面には
無い。倍率を変えたら撮り直す。複数の倍率を試す実装にしていないのは、
候補を増やすほど**別のものを掴む危険**が上がるため——精度を数字で盛って
実際には当てにならない、という状態を作らない。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from r10.matching import MatchStatus

MIN_SCORE = 0.90  # 暫定。実画面で決め直す
DOUBT = 0.75  # これ以上なら「惜しい」と言う。押しはしない
MAX_PEAKS = 6  # これ以上数えても人は読まない
MIN_DETAIL = 3.0  # 明るさの標準偏差。これ未満は模様が無いと見なす


@dataclass(frozen=True)
class Peak:
    score: float
    box: tuple[int, int, int, int]  # 撮った枠の中の座標

    @property
    def centre(self) -> tuple[int, int]:
        return ((self.box[0] + self.box[2]) // 2,
                (self.box[1] + self.box[3]) // 2)


@dataclass(frozen=True)
class ImageMatch:
    status: MatchStatus
    peaks: tuple[Peak, ...] = ()
    best: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status is MatchStatus.OK

    @property
    def peak(self) -> Peak | None:
        return self.peaks[0] if self.peaks else None

    @property
    def close(self) -> bool:
        """一致とは言えないが、別物とも言い切れない範囲か。"""
        return DOUBT <= self.best < MIN_SCORE


def _array(image: Any):
    import numpy as np

    return np.asarray(image.convert("RGB"), dtype=np.uint8)


def find_image(
    haystack: Any,
    needle: Any,
    *,
    min_score: float = MIN_SCORE,
    occurrence: int | None = None,
) -> ImageMatch:
    """``needle`` が ``haystack`` のどこにあるか。

    座標は ``haystack`` の左上を原点とした値で返す。画面座標に直すのは
    呼ぶ側の仕事——撮った枠の原点は (0,0) とは限らないため。
    """
    import cv2
    import numpy as np

    field = _array(haystack)
    part = _array(needle)
    height, width = part.shape[:2]
    if height > field.shape[0] or width > field.shape[1]:
        return ImageMatch(MatchStatus.NOT_FOUND)
    if height < 2 or width < 2:
        return ImageMatch(MatchStatus.NOT_FOUND)

    if not has_detail(part):
        return ImageMatch(MatchStatus.FEATURELESS)

    surface = cv2.matchTemplate(field, part, cv2.TM_CCOEFF_NORMED)
    surface = np.nan_to_num(surface, nan=-1.0, posinf=-1.0, neginf=-1.0)
    work = surface.copy()

    found: list[Peak] = []
    best = 0.0
    for _ in range(MAX_PEAKS):
        _, score, _, location = cv2.minMaxLoc(work)
        best = max(best, float(score))
        if score < min_score:
            break
        x, y = int(location[0]), int(location[1])
        found.append(Peak(float(score), (x, y, x + width, y + height)))
        # 見つけた山を、**テンプレート 1 枚ぶん丸ごと**潰す。相関の山は広い
        # ので、半分だけ潰すと 1 つの当たりを数ピクセルずらして何度も数え、
        # 「同じ絵が 6 個あります」と嘘をつく（実測でそうなった）。
        x0, y0 = max(0, x - width + 1), max(0, y - height + 1)
        x1 = min(work.shape[1], x + width)
        y1 = min(work.shape[0], y + height)
        work[y0:y1, x0:x1] = -1.0

    if not found:
        return ImageMatch(MatchStatus.NOT_FOUND, best=best)

    if occurrence is not None:
        # 上から、同じ高さなら左から。数え方を文字の occurrence と揃える
        in_order = ordered(found)
        if not 1 <= occurrence <= len(in_order):
            return ImageMatch(MatchStatus.NOT_FOUND, tuple(in_order), best)
        return ImageMatch(MatchStatus.OK, (in_order[occurrence - 1],), best)
    if len(found) > 1:
        return ImageMatch(MatchStatus.MULTIPLE, tuple(ordered(found)), best)
    return ImageMatch(MatchStatus.OK, tuple(found), best)


def has_detail(part: Any) -> bool:
    """探せるだけの模様があるか。

    真っ白な四角には手がかりが無い。正規化相関は分散で割るので、模様の無い
    絵は**画面じゅうと一致してしまう**（実測で単色ブロックが 1.00 で当たった）。
    そのまま押すと画面の隅を押す。数えるより先に断る。
    """
    import numpy as np

    grey = np.asarray(part, dtype=float)
    if grey.ndim == 3:
        grey = grey.mean(axis=2)
    return float(grey.std()) >= MIN_DETAIL


# ---------------------------------------------------------------------------
# 画像部品を探す
# ---------------------------------------------------------------------------

SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp")


def parts_in(folder: Path) -> list[Path]:
    """そのフォルダに置かれている画像部品。名前順。"""
    try:
        return sorted(p for p in Path(folder).iterdir()
                      if p.suffix.lower() in SUFFIXES)
    except OSError:
        return []


def find_part(folder: Path | None, name: str) -> Path | None:
    """名前で画像部品を引く。**探すのは自分のフォルダの中だけ**。

    上の階層まで遡らないのは、上位層の「呼べるのは直下の子だけ」と同じ理由。
    どこか遠くに置いた絵が黙って効く状態を作ると、読んで分からなくなる。
    """
    if folder is None:
        return None
    stem = str(name).strip()
    for path in parts_in(folder):
        if path.stem == stem:
            return path
    return None


def describe_miss(name: str, result: ImageMatch, folder: Path | None) -> str:
    """外したときに、人が次に何をすべきか分かる文にする。"""
    lines = [f"  画像「{name}」が画面に見つかりません",
             f"  いちばん近かった一致度: {result.best:.2f}（必要 {MIN_SCORE:.2f}）"]
    if result.close:
        lines.append(
            "  惜しいので、別物ではなく**見え方の違い**が疑わしいです。"
            "撮ったときと拡大率が同じか確かめてください（違うなら撮り直し）")
    else:
        lines.append(
            "  かなり違います。その画面が出ていないか、撮った絵が別のものです")
    if folder is not None:
        names = "、".join(p.stem for p in parts_in(folder)) or "（ありません）"
        lines.append(f"  このフォルダの画像: {names}")
    return "\n".join(lines)


def describe_many(name: str, result: ImageMatch) -> str:
    spots = "、".join(f"({p.centre[0]}, {p.centre[1]})" for p in result.peaks[:4])
    return (f"  画像「{name}」が画面に {len(result.peaks)} 個あります: {spots}\n"
            "  occurrence で何番目かを指定するか、in_section で範囲を絞るか、"
            "周囲を広めに含めて撮り直してください")


def ordered(peaks: Sequence[Peak]) -> list[Peak]:
    return sorted(peaks, key=lambda p: (p.box[1], p.box[0]))
