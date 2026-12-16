"""Shorts を公開したあと、その run の upload.json に「出した」ことを書き足す。

Publisher も R10 も、YouTube に出したことを upload.json には書かない（YouTube の
API を使わないため）。出したあとに人が確かめた実 URL を、あとから記録に残すための
小さな道具。ほかの欄はそのまま残す。

使い方:
    python tools/mark_youtube_uploaded.py <run のフォルダ> <公開した URL> \
        [--at 2026-11-23T00:15:00+09:00] [--by リク] [--note "…"]

notUploaded を false にし、publishedUrl / publishedAt / publishedBy / publishedNote を
足す。YouTube に出したかどうかは、この道具ではなく、公開ページを見て決めること。
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", help="shorts/runs/<run> のフォルダ")
    parser.add_argument("url", help="公開ページの URL（画面で確かめたもの）")
    parser.add_argument("--at", default="", help="公開した時刻（ISO 8601、既定はいま）")
    parser.add_argument("--by", default="リク", help="出した人")
    parser.add_argument("--note", default="", help="記録に残す一言")
    args = parser.parse_args()

    path = Path(args.run) / "upload.json"
    if not path.exists():
        print(f"upload.json がありません: {path}")
        return 2
    data = json.loads(path.read_text(encoding="utf-8"))
    at = args.at or datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    data["notUploaded"] = False
    data["publishedUrl"] = args.url
    data["publishedAt"] = at
    data["publishedBy"] = args.by
    data["privacyWhenUploaded"] = "public"
    if args.note:
        data["publishedNote"] = args.note
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"記録しました: {path}")
    print(f"  {data.get('title','')[:40]} → {args.url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
