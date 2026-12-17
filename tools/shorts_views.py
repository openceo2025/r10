"""にっち Shorts の再生数を1回だけ読み、声つきと無音を「公開から同じ日数」で比べる。

    python -X utf8 tools/shorts_views.py snapshot
        チャンネルのショート一覧（だれでも見られるページ）を1回だけ開き、
        operations/metrics/youtube-nicchi/<日付>.json に残す。
    python -X utf8 tools/shorts_views.py compare --silent <json> --spoken <json>
        公開からの日数が同じ動画どうしで、再生数の中央値を比べる。

比べ方: 無音は 2026-12-17 に読んだ 12/3〜12/16 公開ぶん、声つきは 2027-01-01 に読んだ
12/18〜12/31 公開ぶん。どちらも公開から 1〜14 日なので、古い動画ほど再生数が多い
という差が消える。読む時刻もそろえる。
一覧の数字は、1000回を超えると「1.2 thousand」と丸められる（exact: false）。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUN_ROOT = Path(r"C:\Users\satof\sato\openceo-publisher\shorts\runs")
OUT_DIR = ROOT / "operations" / "metrics" / "youtube-nicchi"
PAGE = "https://www.youtube.com/channel/UC4bSE89_-3JGK3HmBcSXtNw/shorts"
JST = timezone(timedelta(hours=9))
_VIEWS = re.compile(r", ([\d.,]+|No)( thousand| million)? views? - play Short$")


def parse_views(text: str) -> tuple[int, bool] | None:
    """「…, 1.2 thousand views - play Short」→ (1200, False)。読めなければ None。"""
    match = _VIEWS.search(text or "")
    if not match:
        return None
    if match.group(1) == "No":
        return 0, True
    scale = {None: 1, " thousand": 1_000, " million": 1_000_000}[match.group(2)]
    return round(float(match.group(1).replace(",", "")) * scale), scale == 1


def read_page(html: str) -> dict[str, tuple[int, bool]]:
    found = re.search(r"var ytInitialData = (\{.*?\});</script>", html, re.S)
    if not found:
        raise ValueError("ショート一覧を読めませんでした（ページの形が変わったかもしれません）")
    views: dict[str, tuple[int, bool]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            item = node.get("shortsLockupViewModel")
            if isinstance(item, dict):
                number = parse_views(str(item.get("accessibilityText") or ""))
                if number is not None:
                    video = str(item.get("entityId") or "").removeprefix("shorts-shelf-item-")
                    views[video] = number
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(found.group(1)))
    return views


def posted_runs(run_root: Path) -> list[dict[str, Any]]:
    """公開済みの run の動画ID・公開日時・声（upload.json と handoff.json から）。"""
    items = []
    for path in sorted(Path(run_root).glob("*/upload.json")):
        upload = json.loads(path.read_text(encoding="utf-8"))
        video = re.search(r"(?:shorts/|v=)([\w-]{11})", str(upload.get("publishedUrl") or ""))
        if upload.get("notUploaded") is not False or not video or not upload.get("publishedAt"):
            continue
        handoff = path.with_name("handoff.json")
        extra = json.loads(handoff.read_text(encoding="utf-8")) if handoff.is_file() else {}
        items.append({"video": video.group(1), "title": upload.get("title"),
                      "published_at": upload["publishedAt"], "voice": extra.get("voice")})
    return items


def snapshot(html: str, run_root: Path, now: datetime) -> dict[str, Any]:
    views = read_page(html)
    videos = []
    for item in posted_runs(run_root):
        published = datetime.fromisoformat(item["published_at"])
        if published.tzinfo is None:
            published = published.replace(tzinfo=JST)
        count, exact = views.get(item["video"], (None, False))
        videos.append({**item, "age_days": round((now - published).total_seconds() / 86400, 2),
                       "views": count, "exact": exact})
    return {"schema": "nicchi-shorts-views/v1", "read_at": now.isoformat(timespec="seconds"),
            "source": PAGE, "videos": videos}


def compare(silent: dict[str, Any], spoken: dict[str, Any], max_days: int = 14) -> dict[str, Any]:
    """公開から何日目かで組にする。両方にある日だけを使う。"""
    def by_day(data: dict[str, Any], voiced: bool) -> dict[int, list[int]]:
        days: dict[int, list[int]] = {}
        for item in data["videos"]:
            day = round(item["age_days"])
            if bool(item["voice"]) == voiced and item["views"] is not None and 1 <= day <= max_days:
                days.setdefault(day, []).append(item["views"])
        return days

    before, after = by_day(silent, False), by_day(spoken, True)
    rows = [{"day": day, "silent": statistics.median(before[day]), "silent_count": len(before[day]),
             "spoken": statistics.median(after[day]), "spoken_count": len(after[day])}
            for day in sorted(before.keys() & after.keys())]
    result: dict[str, Any] = {"days": rows}
    if rows:
        result["silent_median"] = statistics.median(row["silent"] for row in rows)
        result["spoken_median"] = statistics.median(row["spoken"] for row in rows)
        result["days_spoken_won"] = sum(row["spoken"] > row["silent"] for row in rows)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="にっち Shorts の再生数を読む・比べる")
    sub = parser.add_subparsers(dest="mode", required=True)
    take = sub.add_parser("snapshot")
    take.add_argument("--run-root", default=str(RUN_ROOT))
    take.add_argument("--out-dir", default=str(OUT_DIR))
    match = sub.add_parser("compare")
    match.add_argument("--silent", required=True)
    match.add_argument("--spoken", required=True)
    args = parser.parse_args(argv)

    if args.mode == "compare":
        data = [json.loads(Path(path).read_text(encoding="utf-8")) for path in (args.silent, args.spoken)]
        print(json.dumps(compare(*data), ensure_ascii=False, indent=2))
        return 0
    request = urllib.request.Request(PAGE, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"})
    with urllib.request.urlopen(request, timeout=30) as response:
        html = response.read().decode("utf-8", "replace")
    now = datetime.now(JST)
    try:
        data = snapshot(html, Path(args.run_root), now)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    path = Path(args.out_dir) / f"{now:%Y-%m-%d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    known = [item for item in data["videos"] if item["views"] is not None]
    print(f"{path}: 公開済み {len(data['videos'])} 本のうち {len(known)} 本の再生数を読みました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
