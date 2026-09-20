"""練習用の勤務表に印を付けて、判定器に「今日の行」を選ばせてみる。

**画面は押さない。** 見て、印を描いて、選ばせて、結果を出すだけ。1 本目の
`judge: rows:` を、本物の画面・本物の OCR・本物のモデルで確かめるための道具。

    python -m http.server 8010 -d fixtures/socia      # 別のシェルで
    python tools/open_fixture.py --page kintai.html --zoom 5
    python tools/try_judge_rows.py

``--save`` を付けると、判定器に見せた絵をそのまま書き出す。**モデルに何を
見せたのかを人が見られる**ようにしておく（docs/DECISIONS.md D-045）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", default="勤務表 - socia")
    parser.add_argument("--table", default="状態", help="表を指す列見出し")
    parser.add_argument("--section", default="勤務表（当月）")
    parser.add_argument("--columns", default="日付,曜日,状態")
    parser.add_argument("--ocr", default="windows")
    parser.add_argument("--save", default="", help="見せた絵の書き出し先")
    parser.add_argument("--question", default="", help="聞き方を変えて試す")
    args = parser.parse_args()

    from r10 import layout, ocr, window
    from r10.agent.trail import now_line
    from r10.judge import ALPHABET, JudgeUnavailable, open_judge
    from r10.judge.marks import paint, rows_as_marks, to_png
    from r10.judge.prompt import Context
    from r10.screen import Eyes, capture

    found, note = window.pick(window.match_windows(args.window))
    if found is None:
        print(f"「{args.window}」を掴めません: {note}")
        print("  tools/open_fixture.py --page kintai.html --zoom 5 で開いてください")
        return 1
    found = window.activate(found)
    region = found.region
    print(f"窓: {found.title}  {region}")

    eyes = Eyes(ocr.select(args.ocr))
    screen = eyes.look(region)
    if args.section:
        # 節で絞る。月ぶんの表を丸ごと候補にすると 30 行を超えて断られる
        # ——**人が確かめられない数の選択肢は、判定器にも選ばせない**。
        narrowed, hit = layout.section_region(screen, args.section, region=region)
        if narrowed is None:
            print(f"節「{args.section}」が見つかりません: {hit.status}")
        else:
            region = narrowed
            print(f"節: {args.section}  {region}")
    table = layout.table(screen, in_table=args.table, region=region)
    if not table.ok:
        print(f"表を掴めません: {table.status}")
        print(layout.explain_table(screen, args.table, region))
        return 1

    columns = [c.strip() for c in args.columns.split(",") if c.strip()]
    rows = [r for r in table.rows if not r.blank]
    print(f"表「{args.table}」  列: {[c.name for c in table.columns]}  "
          f"行: {len(rows)}")
    if len(rows) > len(ALPHABET):
        print(f"行が多すぎます（{len(rows)}）。窓を狭めるか where で絞ってください")
        return 1

    frame = capture(region)
    left = min([e.row.x0 for e in rows] + [table.header.x0])
    right = max([e.row.x1 for e in rows] + [table.header.x1])
    marks = rows_as_marks(rows, ALPHABET, left=left, right=right,
                          describe=lambda e: "、".join(
                              f"{c}={e.cells.get(c, '')}" for c in columns))
    marked = paint(frame.image, marks, origin=frame.origin)
    png = to_png(marked)
    if args.save:
        Path(args.save).write_bytes(png)
        print(f"見せた絵: {args.save}")

    try:
        judge = open_judge(log=lambda m: print(f"  {m}"))
    except JudgeUnavailable as exc:
        print(exc)
        return 1

    asked = args.question or (
        f"日付が {datetime.now().month}/{datetime.now().day} の行はどれですか。"
        "赤い印と記号を見て選んでください。この中に無ければ、無いと答えてください。")
    print(f"聞いたこと: {asked}")
    decision = judge.choose(
        asked,
        [m.note for m in marks],
        context=Context(now=now_line(), where="Socia/勤務表（当月）"),
        images=[png], kind="今日の行")

    print()
    if decision.ask:
        print(f"決められませんでした: {decision.reason}")
        print(f"人に聞くなら: {decision.question}")
    else:
        print(f"選んだ行: {decision.choice}")
        chosen = marks[decision.index]
        print(f"その行の矩形: {chosen.region}")
    print(f"差 {decision.margin:.2f}　{decision.latency_ms} ms　{decision.model}")
    for name, value in list(decision.scores.items())[:8]:
        print(f"    {value:+.2f}  {name}")
    print(f"\n（今日は {datetime.now():%-m/%-d} です）"
          if sys.platform != "win32" else
          f"\n（今日は {datetime.now().month}/{datetime.now().day} です）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
