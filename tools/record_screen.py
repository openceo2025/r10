"""Record what OCR actually returns for the current screen, as a test fixture.

    python tools/open_fixture.py --page kintai.html --zoom 5
    python tools/record_screen.py --out tests/data/kintai_before.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", default="socia")
    parser.add_argument("--ocr", default=None, help="engine name (ndl / windows / rapid)")
    parser.add_argument("--out", default="tests/data/kintai_before.json")
    args = parser.parse_args()

    from r10 import ocr as ocr_module
    from r10 import window as win
    from r10.ocr.replay import boxes_to_json
    from r10.screen import capture

    info = win.find_window(args.window)
    if info is None:
        print(f"ウィンドウ「{args.window}」が見つかりません")
        return 1
    info = win.activate(info)
    time.sleep(0.5)

    frame = capture(info.region)
    engine = ocr_module.select(args.ocr)
    boxes = [b.shifted(*frame.origin) for b in engine.read(frame.image)]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {"engine": engine.name, "region": list(info.rect),
             "frames": [boxes_to_json(boxes)]},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"{out} に {len(boxes)} 件を記録しました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
