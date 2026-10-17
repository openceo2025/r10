"""2026-10-05、座標を書けない頭を測るため、OCRの印と実画像で選ぶ（D-077）。"""
from __future__ import annotations

from r10.judge.marks import Mark, paint, to_png
from r10.types import Region

NONE = "該当する印がない（文字の無いアイコン・候補に無いもの）"


def choose_mark(judge, image, target, *, shown=1280, read=None):
    if read is None:
        from r10.ocr import select
        read = select("windows").read
    boxes = sorted(read(image), key=lambda b: (b.y, b.x))
    candidates = [{"label": str(i + 1), "text": b.text,
                   "box": [b.x, b.y, b.x1, b.y1]} for i, b in enumerate(boxes)]
    if not boxes:
        return None, candidates
    # 2026-10-05、品質の公開検証は20択まで。候補が多い画面は19個ずつに分け、
    # 該当なしを含めて20択以内にする。正解の四角は候補づくりに一切使わない。
    groups = [list(range(i, min(i + 19, len(boxes)))) for i in range(0, len(boxes), 19)]
    marks = [Mark(str(i + 1), Region(b.x, b.y, b.w, b.h)) for i, b in enumerate(boxes)]
    picture = to_png(paint(image, marks), limit=shown)
    question = f"画像の「{target}」を押すには、どの番号の印を選びますか。"
    if len(groups) > 1:
        if len(groups) > 19:
            raise ValueError("印が361個を超えました。この測定方法では選べません")
        # 2026-10-05、全OCR文を組ごとに重ねると埋め込み用の物理バッチを越える。
        # 組の目印は先頭・中央・末尾の文字にし、全番号は画面画像で見せる。
        names = [f"印{g[0]+1}〜{g[-1]+1}: " + " / ".join(
                    boxes[i].text for i in (g[0], g[len(g)//2], g[-1]))
                 for g in groups]
        got = judge.choose(question + " まず印の組を選んでください。", names + [NONE],
                           images=[picture], allow_ask=False, kind="印の組")
        if got.choice == NONE:
            return None, candidates
        group = groups[names.index(got.choice)]
    else:
        group = groups[0]
    names = [f"印{i+1}: {boxes[i].text}" for i in group]
    got = judge.choose(question, names + [NONE], images=[picture], allow_ask=False, kind="印")
    if got.choice == NONE:
        return None, candidates
    return boxes[group[names.index(got.choice)]].center, candidates
