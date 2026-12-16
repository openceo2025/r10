"""未投稿の Shorts を1本だけ YouTube へ公開する（07:30 / 11:30 / 17:00 の入口）。

最新の *-ready.json の順位順に、upload.json が ``notUploaded: true`` で
final.mp4 がある run を1本選ぶ。無ければ openceo-publisher の runs で
いちばん古い未投稿を選ぶ。選んだら ``tools/run_youtube_upload.py`` を走らせ、
出た「公開ページ:」「公開日時:」を読んで ``tools/mark_youtube_uploaded.py`` で記録する。

    python -X utf8 tools/upload_shorts_next.py --dry-run   # 選ぶだけで出さない
    python -X utf8 tools/upload_shorts_next.py

二重投稿しない:
  - upload.json が notUploaded: true の run だけを選ぶ
  - run_youtube_upload.py 自身が、出す前に同じ題名がチャンネルに無いか RSS で見る
  - 失敗・結果不明（URL が読めない）なら再送しない
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER_HOME = Path(r"C:\Users\satof\sato\openceo-publisher")
DEFAULT_READY_DIR = ROOT / "operations" / "shorts-selection"
DEFAULT_RUN_ROOT = PUBLISHER_HOME / "shorts" / "runs"
UPLOAD_TOOL = ROOT / "tools" / "run_youtube_upload.py"
MARK_TOOL = ROOT / "tools" / "mark_youtube_uploaded.py"
JST = timezone(timedelta(hours=9))


class UploadChoiceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def latest_ready(directory: Path) -> Path | None:
    """最新の *-ready.json。created_at が読めなければ更新時刻で比べる。"""
    folder = Path(directory)
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("*-ready.json"))

    def stamp(path: Path) -> tuple[float, float]:
        created = str(_read_json(path).get("created_at") or "")
        try:
            moment = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=JST)
            value = moment.timestamp()
        except ValueError:
            value = 0.0
        return value, path.stat().st_mtime

    if not files:
        return None
    return max(files, key=stamp)


def is_unposted(run: Path) -> bool:
    data = _read_json(Path(run) / "upload.json")
    return data.get("notUploaded") is True and (Path(run) / "final.mp4").is_file()


def choose_run(ready_path: Path | None, run_root: Path) -> tuple[Path, str] | None:
    """投稿する1本を選ぶ。無ければ None。"""
    if ready_path is not None:
        ready = _read_json(ready_path)
        entries = ready.get("runs")
        if isinstance(entries, list):
            ordered = sorted(entries, key=lambda item: int(item.get("rank") or 0))
            for entry in ordered:
                if not isinstance(entry, dict) or not entry.get("run"):
                    continue
                run = Path(str(entry["run"]))
                if run.is_dir() and is_unposted(run):
                    return run, f"ready.json の {entry.get('rank')} 位"
    folder = Path(run_root)
    if folder.is_dir():
        candidates = [
            run for run in sorted(folder.iterdir())
            if run.is_dir() and is_unposted(run)
        ]
        if candidates:
            return candidates[0], "runs のいちばん古い未投稿"
    return None


def narrator(run: Path) -> str:
    """声つきか無音かの1行（handoff.json から。前の形の run は無音）。"""
    handoff = _read_json(Path(run) / "handoff.json")
    if handoff.get("voice"):
        return f"声つき（{handoff['voice']}）"
    reason = str(handoff.get("voice_error") or "")
    return "無音" + (f"（声つきにできなかった理由: {reason}）" if reason else "")


def _parse_published(stdout: str) -> tuple[str, str]:
    url = ""
    at = ""
    for line in (stdout or "").splitlines():
        text = line.strip()
        if text.startswith("公開ページ:"):
            url = text.split(":", 1)[1].strip()
        elif text.startswith("公開日時:"):
            at = text.split(":", 1)[1].strip()
    return url, at


def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def mark_uploaded(run: Path, url: str, at: str, *, note: str) -> int:
    command = [sys.executable, "-X", "utf8", str(MARK_TOOL), str(run), url,
               "--by", "リク", "--note", note]
    if at:
        command += ["--at", at]
    completed = _run(command)
    if completed.returncode != 0:
        print(completed.stdout or "", end="")
        print(completed.stderr or "", end="", file=sys.stderr)
    return int(completed.returncode or 0)


def upload(run: Path, *, uploader: Any = _run) -> int:
    """1本を公開し、読めたら記録する。結果不明なら再送しない。"""
    completed = uploader([sys.executable, "-X", "utf8", str(UPLOAD_TOOL), str(run)])
    stdout = completed.stdout or ""
    print(stdout, end="")
    if completed.stderr:
        print(completed.stderr, end="", file=sys.stderr)
    url, at = _parse_published(stdout)
    code = int(completed.returncode or 0)
    if url and code in (0, 3):
        note = "upload_shorts_next から記録"
        if code == 3:
            note = "同じ題名がすでにチャンネルにあった（RSS の URL を記録）"
        marked = mark_uploaded(run, url, at, note=note)
        if marked != 0:
            print(f"公開はされましたが、upload.json に記録できませんでした: {run}", file=sys.stderr)
            return 2
        print(f"記録しました: {run} → {url}")
        return 0
    if code == 0 and not url:
        print("要素は成功しましたが、公開ページの URL を読めませんでした（結果不明）。"
              "再送しません。Studio の一覧で確かめてください。", file=sys.stderr)
        return 2
    print(f"公開できませんでした（終了コード {code}）。再送しません。", file=sys.stderr)
    return code or 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="未投稿の Shorts を1本だけ YouTube へ公開する（失敗したら再送しない）")
    parser.add_argument("--dry-run", action="store_true", help="選ぶだけで公開しない")
    parser.add_argument("--ready", help="この ready.json を使う（既定: 最新）")
    parser.add_argument("--ready-dir", default=str(DEFAULT_READY_DIR),
                        help="ready.json を探すフォルダ")
    parser.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT),
                        help="ready に無いときの runs のフォルダ")
    args = parser.parse_args(argv)

    ready_path = Path(args.ready) if args.ready else latest_ready(Path(args.ready_dir))
    choice = choose_run(ready_path, Path(args.run_root))
    if choice is None:
        print("投稿する未投稿の Shorts はありません（既投稿の run は飛ばしました）。")
        if ready_path is not None:
            print(f"見た ready: {ready_path}")
        return 0
    run, source = choice
    print(f"選びました（{source}）: {run}")
    print(f"声: {narrator(run)}")
    if args.dry_run:
        print("--dry-run のため公開しません。")
        return 0
    return upload(run)


if __name__ == "__main__":
    raise SystemExit(main())
