"""再生数の読み取りと、同じ日数どうしの比べ方（ネットワークなし）。"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "tools" / "shorts_views.py"
spec = importlib.util.spec_from_file_location("shorts_views", PATH)
shorts_views = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shorts_views)
JST = timezone(timedelta(hours=9))


def test_views_are_read_from_the_label():
    read = shorts_views.parse_views
    assert read("昆布は、なぜ？ 3, 260 views - play Short") == (260, True)
    assert read("題名, 1 view - play Short") == (1, True)
    assert read("題名, No views - play Short") == (0, True)
    assert read("題名, 1.2 thousand views - play Short") == (1200, False)
    assert read("題名だけ") is None


def test_snapshot_joins_the_page_and_the_posted_runs(tmp_path: Path):
    for name, posted, voice in (("a", True, "nicchi-b"), ("b", False, None)):
        run = tmp_path / name
        run.mkdir()
        (run / "upload.json").write_text(json.dumps({
            "notUploaded": not posted, "title": name, "publishedAt": "2026-12-18T07:30:00+09:00",
            "publishedUrl": "https://www.youtube.com/shorts/abcdefghijk"}), encoding="utf-8")
        (run / "handoff.json").write_text(json.dumps({"voice": voice}), encoding="utf-8")
    page = {"x": [{"shortsLockupViewModel": {
        "entityId": "shorts-shelf-item-abcdefghijk", "accessibilityText": "a, 42 views - play Short"}}]}
    html = f"<script>var ytInitialData = {json.dumps(page)};</script>"
    data = shorts_views.snapshot(html, tmp_path, datetime(2026, 12, 20, 7, 30, tzinfo=JST))
    assert [(v["title"], v["views"], v["age_days"], v["voice"]) for v in data["videos"]] == [
        ("a", 42, 2.0, "nicchi-b")]


def test_compare_uses_only_days_both_sides_have():
    def video(age, views, voice=None):
        return {"age_days": age, "views": views, "voice": voice}

    silent = {"videos": [video(1.0, 100), video(0.98, 300), video(2.0, 50), video(30, 9999)]}
    spoken = {"videos": [video(1.0, 400, "nicchi-b"), video(3.0, 800, "nicchi-b"), video(2.0, 1)]}
    result = shorts_views.compare(silent, spoken)
    assert [row["day"] for row in result["days"]] == [1]
    assert (result["silent_median"], result["spoken_median"], result["days_spoken_won"]) == (200, 400, 1)
