"""前日公開の note のうち、インプレッション上位3本を Shorts の候補として選ぶ。

Publisher の記録（読み取り専用）と、note のダッシュボードから読んだ観測
（observation JSON）を照合する。数字を推測で埋めない。3本に満たなければ止まる。

    python -X utf8 tools/pick_shorts.py --date 2026-11-28 \
        --observation operations/shorts-selection/test-20261128-observation.json \
        --out operations/shorts-selection/test-20261128.json

observation の形:
    {"date": "2026-11-28", "source": "note", "read_by": "リク",
     "articles": [{"request_id": "20261128-1300-...", "impressions": 3,
                   "page_views": 2, "likes": null}]}

照合:
  - Publisher DB C:\\Users\\satof\\sato\\openceo-publisher\\operations\\publisher-agent.sqlite3
    を読み取り専用で開き、account='nicchi' / destination='note' / state='succeeded' /
    request_id LIKE '<date>-%' の行を取る
  - 各行の draft_sha256 と operations/post-requests/<request_id>/note-r<revision>.md の
    SHA-256 を照合し、front matter の title と result_json の url を取る
  - impressions の降順（同数は page_views、次に request_id の新しい順）で上位3件
  - impressions が null の記事は順位に使わない

終了コード: 0 成功 / 2 入力 / 3 3本に満たない / 4 照合できない
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER_HOME = Path(r"C:\Users\satof\sato\openceo-publisher")
DEFAULT_DB = PUBLISHER_HOME / "operations" / "publisher-agent.sqlite3"
DEFAULT_REQUESTS = PUBLISHER_HOME / "operations" / "post-requests"

SCHEMA = "nicchi-shorts-selection/v1"
TOP = 3
JST = timezone(timedelta(hours=9))

_DATE_DASH = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_8 = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_TITLE = re.compile(r"^title\s*:\s*(.*)$")


class SelectionError(Exception):
    """止まる理由。code は運用で同じ理由に同じ言葉を使うための短い札。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def date8(value: str) -> str:
    """YYYY-MM-DD か YYYYMMDD を YYYYMMDD にする。"""
    text = str(value or "").strip()
    match = _DATE_DASH.match(text)
    if match:
        return "".join(match.groups())
    match = _DATE_8.match(text)
    if match:
        return "".join(match.groups())
    raise SelectionError("bad_date", f"日付は YYYY-MM-DD か YYYYMMDD です: {value!r}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def front_matter_title(path: Path) -> str:
    """Markdown の front matter から title を読む（本文の title: は読まない）。"""
    text = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = _TITLE.match(line)
        if match:
            value = match.group(1).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    return ""


def read_publications(db_path: Path, day: str) -> list[dict[str, Any]]:
    """Publisher DB を読み取り専用で開き、その日の note の成功した公開を返す。"""
    if not Path(db_path).is_file():
        raise SelectionError("db_missing", f"Publisher DB がありません: {db_path}")
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise SelectionError("db_unreadable", f"Publisher DB を開けません: {exc}") from exc
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT request_id, revision, draft_sha256, result_json "
            "FROM publications "
            "WHERE account = 'nicchi' AND destination = 'note' AND state = 'succeeded' "
            "AND request_id LIKE ? "
            "ORDER BY request_id",
            (f"{day}-%",),
        ).fetchall()
    except sqlite3.Error as exc:
        raise SelectionError("db_unreadable", f"Publisher DB を読めません: {exc}") from exc
    finally:
        connection.close()
    return [dict(row) for row in rows]


def publication_result(row: dict[str, Any], requests_root: Path) -> dict[str, Any]:
    """1件の公開記録を、下書きの実物と照合して確かめる。"""
    request_id = str(row.get("request_id") or "")
    revision = row.get("revision")
    if not request_id or not isinstance(revision, int):
        raise SelectionError(
            "bad_publication", f"公開の記録が不完全です: {request_id!r} revision={revision!r}")
    draft = Path(requests_root) / request_id / f"note-r{revision}.md"
    if not draft.is_file():
        raise SelectionError("draft_missing", f"下書きがありません: {draft}")
    digest = sha256_file(draft)
    if digest != (row.get("draft_sha256") or ""):
        raise SelectionError(
            "draft_mismatch",
            f"下書きが公開時のものと違います: {request_id}\n"
            f"  記録: {row.get('draft_sha256')}\n  実物: {digest}",
        )
    title = front_matter_title(draft)
    if not title:
        raise SelectionError("title_missing", f"front matter に title がありません: {draft}")
    url = ""
    raw = row.get("result_json")
    if raw:
        try:
            result = json.loads(raw)
        except (TypeError, ValueError):
            result = None
        if isinstance(result, dict):
            url = str(result.get("url") or "")
            if not url and isinstance(result.get("result"), dict):
                url = str(result["result"].get("url") or "")
    if not url:
        raise SelectionError("url_missing", f"公開の URL が記録にありません: {request_id}")
    return {
        "request_id": request_id,
        "revision": revision,
        "title": title,
        "url": url,
        "article_path": str(draft.resolve()),
        "draft_sha256": digest,
    }


def _count(value: Any, field: str, request_id: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SelectionError(
            "bad_observation",
            f"observation の {field} は 0 以上の整数か null です: "
            f"{request_id} {field}={value!r}",
        )
    return value


def load_observation(path: Path, day: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SelectionError("observation_unreadable", f"observation を読めません: {exc}") from exc
    if not isinstance(data, dict):
        raise SelectionError("bad_observation", "observation は JSON オブジェクトです")
    if str(data.get("date") or "").strip() and date8(str(data["date"])) != day:
        raise SelectionError(
            "observation_date_mismatch",
            f"observation の日付 {data.get('date')!r} が --date {day} と違います",
        )
    source = str(data.get("source") or "")
    if source not in {"note", "note_dashboard"}:
        raise SelectionError(
            "bad_observation",
            f"observation の source は note / note_dashboard です"
            f"（いま読めるのは note の数字だけ）: {source!r}",
        )
    articles = data.get("articles")
    if not isinstance(articles, list) or not articles:
        raise SelectionError("bad_observation", "observation に articles がありません")
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in articles:
        if not isinstance(item, dict):
            raise SelectionError("bad_observation", "observation の articles はオブジェクトの並びです")
        request_id = str(item.get("request_id") or "").strip()
        if not request_id:
            raise SelectionError("bad_observation", "articles に request_id が無い行があります")
        if request_id in seen:
            raise SelectionError("bad_observation", f"articles に同じ request_id が2回あります: {request_id}")
        seen.add(request_id)
        result.append(
            {
                "request_id": request_id,
                "impressions": _count(item.get("impressions"), "impressions", request_id),
                "page_views": _count(item.get("page_views"), "page_views", request_id),
                "likes": _count(item.get("likes"), "likes", request_id),
            }
        )
    return {"source": source, "read_by": str(data.get("read_by") or ""), "articles": result}


def build_selection(
    day: str,
    observation_path: Path,
    *,
    db_path: Path = DEFAULT_DB,
    requests_root: Path = DEFAULT_REQUESTS,
    created_at: str | None = None,
) -> dict[str, Any]:
    """選定の JSON を作る。3本に満たなければ SelectionError で止まる。"""
    day = date8(day)
    observation = load_observation(observation_path, day)
    rows = read_publications(db_path, day)
    if not rows:
        raise SelectionError("no_publications", f"{day} に公開できた note の記録がありません")

    by_id = {item["request_id"]: item for item in observation["articles"]}
    known = {str(row["request_id"]) for row in rows}
    unknown = sorted(set(by_id) - known)
    if unknown:
        raise SelectionError(
            "unknown_request_id",
            "observation に、その日の note の公開記録に無い request_id があります: "
            + ", ".join(unknown[:5]),
        )

    articles: list[dict[str, Any]] = []
    for row in rows:
        base = publication_result(row, requests_root)
        seen = by_id.get(base["request_id"])
        if seen is None:
            base["impressions"] = None
            base["page_views"] = None
            base["likes"] = None
        else:
            base["impressions"] = seen["impressions"]
            base["page_views"] = seen["page_views"]
            base["likes"] = seen["likes"]
        articles.append(base)

    ranked = [item for item in articles if item["impressions"] is not None]
    ranked.sort(
        key=lambda item: (
            item["impressions"],
            item["page_views"] if item["page_views"] is not None else -1,
            item["request_id"],
        ),
        reverse=True,
    )
    if len(ranked) < TOP:
        raise SelectionError(
            "not_enough_ranked",
            f"インプレッションが読めた記事が {len(ranked)} 本しかありません（{TOP} 本必要）。"
            "推測で埋めずに止まります。",
        )

    chosen: list[dict[str, Any]] = []
    for rank, item in enumerate(ranked[:TOP], start=1):
        chosen.append(
            {
                "rank": rank,
                "request_id": item["request_id"],
                "revision": item["revision"],
                "title": item["title"],
                "url": item["url"],
                "article_path": item["article_path"],
                "impressions": item["impressions"],
                "page_views": item["page_views"],
            }
        )
    return {
        "schema": SCHEMA,
        "date": day,
        "created_at": created_at
        or datetime.now(JST).isoformat(timespec="seconds"),
        "source": observation["source"],
        "articles": chosen,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="前日 note のインプレッション上位3本を Shorts の候補に選びます")
    parser.add_argument("--date", required=True, help="YYYY-MM-DD（note を公開した日）")
    parser.add_argument("--observation", required=True, help="ダッシュボードから読んだ数字の JSON")
    parser.add_argument("--out", required=True, help="選定の JSON の保存先")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Publisher DB（読み取り専用）")
    parser.add_argument("--requests-root", default=str(DEFAULT_REQUESTS),
                        help="Publisher の post-requests のフォルダ")
    args = parser.parse_args(argv)

    try:
        day = date8(args.date)
        selection = build_selection(
            day,
            Path(args.observation),
            db_path=Path(args.db),
            requests_root=Path(args.requests_root),
        )
    except SelectionError as exc:
        print(f"選びませんでした [{exc.code}]: {exc}", file=sys.stderr)
        return 4 if exc.code in {
            "db_missing", "db_unreadable", "draft_missing", "draft_mismatch",
            "title_missing", "url_missing", "bad_publication",
        } else 3 if exc.code in {
            "not_enough_ranked", "no_publications", "unknown_request_id",
        } else 2
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(selection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"選定しました: {out}")
    for item in selection["articles"]:
        print(f"  {item['rank']}. {item['title']}（インプレッション {item['impressions']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
