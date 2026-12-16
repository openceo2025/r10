"""Shorts の 1 本を R10 の YouTube 手順に渡す小さな入口。

upload.json（schema: nicchi-short-upload/v1）から題名・説明・動画のパスを読み、
R10 の要素を --input で走らせる。題名や説明に改行や引用符が入っていても
そのまま渡せるよう、コマンドラインではなく Python の subprocess から渡す。

この入口は、出したかどうかを YouTube のチャンネル RSS でも確かめる（2026-11-27 追加）:
 ・出す前に、同じ題名の動画がすでにチャンネルに無いかを見る（二重投稿しない）
 ・出したあと、RSS に新しい 1 本が出たかを見て、公開ページの URL と公開日時を返す
 ・要素が公開の窓を見失って止まっても、RSS に新しい 1 本があれば成功として扱う
   （2026-11-27、公開後に「動画の公開日時」の窓が出ず、要素が step 36 で止まった。
    動画は公開されていた。出し直すと二重投稿になるところだった）

送り方は2つあり、tools/youtube_upload.json の backend で選ぶ（既定は r10）:
 ・r10 … いままでどおり、画面の操作で出す
 ・api … 公式の YouTube Data API で出す（tools/youtube_api.py、docs/YOUTUBE_API.md）
どちらでも、最後に出す「公開ページ:」「公開日時:」の行と終了コードの意味は同じ。
 0 = 公開を確かめた ／ 3 = 同じ題名がすでにある ／ それ以外 = 公開を確かめられていない

使い方:
    python tools/run_youtube_upload.py <run のフォルダ> [要素の yaml]
    python tools/run_youtube_upload.py <run のフォルダ> --backend api --check
                                        # API で送れる状態かだけを見る（送らない）

要素の既定は elements/youtube/動画をアップロードする/element.yaml。
--yes を付けて confirm を飛ばす（Publisher で承認済みのときと同じ扱い）。
--force を付けると、題名が同じ動画がすでにある場合でも止まらない（前の動画を
消した場合など。二重投稿になるので、ふだんは使わない）。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import youtube_api  # noqa: E402

DEFAULT_ELEMENT = ROOT / "elements" / "youtube" / "動画をアップロードする" / "element.yaml"

CHANNEL_ID = "UC4bSE89_-3JGK3HmBcSXtNw"
RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL_ID
NS_ATOM = "{http://www.w3.org/2005/Atom}"
NS_YT = "{http://www.youtube.com/xml/schemas/2015}"
JST = timezone(timedelta(hours=9))


def normalize_title(text: str) -> str:
    """題名からハッシュタグを外し、空白を詰める。

    YouTube は 2026-11-25 以降の Shorts で `#Shorts` を `#shortstory` と
    表示する（RSS も同じ）。タグを外して比べれば、入力した題名のままで照合できる。
    """
    without_tags = re.sub(r"#[^\s#]+", " ", text or "")
    return re.sub(r"\s+", " ", without_tags).strip()


def fetch_entries(timeout: int = 20) -> list[dict]:
    """チャンネル RSS の動画一覧を読む（新しい順）。"""
    request = urllib.request.Request(
        RSS_URL, headers={"User-Agent": "r10-youtube-upload/1.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        feed = response.read()
    root = ET.fromstring(feed)
    items: list[dict] = []
    for entry in root.findall(NS_ATOM + "entry"):
        video_id = (entry.findtext(NS_YT + "videoId") or "").strip()
        link = entry.find(NS_ATOM + "link[@rel='alternate']")
        url = link.get("href") if link is not None and link.get("href") else ""
        if not url and video_id:
            url = f"https://www.youtube.com/shorts/{video_id}"
        items.append(
            {
                "title": (entry.findtext(NS_ATOM + "title") or "").strip(),
                "videoId": video_id,
                "published": (entry.findtext(NS_ATOM + "published") or "").strip(),
                "url": url,
            }
        )
    return items


def find_by_title(title: str) -> dict | None:
    wanted = normalize_title(title)
    for item in fetch_entries():
        if normalize_title(item["title"]) == wanted:
            return item
    return None


def published_jst(item: dict) -> str:
    """RSS の公開日時（UTC）を日本時間の ISO 8601 にする。読めなければ空。"""
    try:
        when = datetime.fromisoformat(item["published"])
    except (KeyError, ValueError):
        return ""
    return when.astimezone(JST).isoformat(timespec="seconds")


def report_published(item: dict, run_dir: Path) -> None:
    print("")
    print("公開ページ:", item["url"])
    print("公開日時:", published_jst(item) or item["published"])
    print("記録するには:")
    at = published_jst(item)
    at_arg = f' --at "{at}"' if at else ""
    print(
        f'  python tools/mark_youtube_uploaded.py "{run_dir}" '
        f'"{item["url"]}"{at_arg} --by リク'
    )


def run_element(element: Path, inputs: dict[str, str]) -> tuple[int, str]:
    command = [sys.executable, "-m", "r10.cli", "run", str(element), "--yes"]
    for key, value in inputs.items():
        command += ["--input", f"{key}={value}"]
    completed = subprocess.run(
        command,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.stdout:
        print(completed.stdout, end="")
    if completed.stderr:
        print(completed.stderr, end="", file=sys.stderr)
    return int(completed.returncode or 0), completed.stdout or ""


def element_url(output: str) -> str:
    """要素が最後に返した「動画のURL」（outputs の JSON）を読む。"""
    found = re.search(r'"動画のURL"\s*:\s*"(https?://[^"]+)"', output or "")
    return found.group(1) if found else ""


def verify_public(url: str, title: str) -> dict | None:
    """RSS に載る前に、公開ページそのもので公開を確かめる（P50、2026-12-02 追加）。

    oEmbed で題名とにっち名義、公開ページの HTML で isUnlisted=false と
    uploadDate を読む。確かめられたら RSS の1本と同じ形（url/published/title）で返し、
    題名が違う・非公開・読めないときは None（結果不明のまま）を返す。
    ここで返すのは確認だけで、出し直しはしない（二重投稿しない）。
    """
    agent = {"User-Agent": "r10-youtube-upload/1.0"}
    try:
        oembed = (
            "https://www.youtube.com/oembed?format=json&url="
            + urllib.parse.quote(url, safe="")
        )
        request = urllib.request.Request(oembed, headers=agent)
        with urllib.request.urlopen(request, timeout=20) as response:
            meta = json.loads(response.read().decode("utf-8"))
        if normalize_title(str(meta.get("title") or "")) != normalize_title(title):
            return None
        author = str(meta.get("author_name") or "")
        if "にっち" not in author and "nicchi" not in author.lower():
            return None
        request = urllib.request.Request(url, headers=agent)
        with urllib.request.urlopen(request, timeout=20) as response:
            html = response.read().decode("utf-8", "replace")
        if not re.search(r'"isUnlisted"\s*:\s*false', html):
            return None
        found = re.search(r'"uploadDate"\s*:\s*"([^"]+)"', html)
        return {
            "url": url,
            "title": str(meta.get("title") or ""),
            "published": found.group(1) if found else "",
        }
    except Exception:
        return None


def upload_with_api(
    run_dir: Path, video: Path, data: dict, config: dict, *, force: bool, check: bool
) -> int:
    """公式の API で1本出す。画面は使わない。"""
    client = youtube_api.Client(youtube_api.load_credentials())
    uploader = youtube_api.Uploader(run_dir, video, data, config, client, force=force)
    for line in youtube_api.describe(uploader.resource):
        print(line)
    if check:
        same = uploader.check()
        if same:
            print(f"同じ題名の動画がすでにあります（動画 ID {'、'.join(same)}）。")
            return 3
        print("鍵・チャンネル・中身に問題はありません。送っていません。")
        return 0
    outcome = uploader.run()
    if outcome.already:
        print("同じ題名の動画がすでにチャンネルにあります。二重投稿しないため、出さずに止めます。")
    for note in outcome.notes:
        print("注意:", note)
    report_published(outcome.item, run_dir)
    return 3 if outcome.already else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", help="shorts/runs/<run> のフォルダ")
    parser.add_argument("element", nargs="?", default=str(DEFAULT_ELEMENT))
    parser.add_argument(
        "--force",
        action="store_true",
        help="題名が同じ動画がすでにチャンネルにあっても出す（二重投稿になるのでふだんは使わない）",
    )
    parser.add_argument(
        "--backend",
        choices=youtube_api.BACKENDS,
        help="送り方（既定: tools/youtube_upload.json の backend）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="api のとき、送れる状態かだけを見て終わる（送らない）",
    )
    args = parser.parse_args(argv[1:])

    run_dir = Path(args.run)
    element = Path(args.element)
    upload = run_dir / "upload.json"
    if not upload.exists():
        print(f"upload.json がありません: {upload}")
        return 2
    data = json.loads(upload.read_text(encoding="utf-8"))
    video = run_dir / str(data.get("video") or "final.mp4")
    if not video.exists():
        print(f"動画がありません: {video}")
        return 2
    title = str(data.get("title") or "")

    try:
        config = youtube_api.load_config()
        backend = args.backend or config["backend"]
        if args.check and backend != "api":
            parser.error("--check は --backend api と一緒に使ってください")
        if backend == "api":
            print("送り方: YouTube Data API")
            print("動画:", video)
            print("題名:", title)
            return upload_with_api(
                run_dir, video, data, config, force=args.force, check=args.check
            )
        # API で送りかけた・送った動画を、画面の操作で重ねて出さない。
        journal = youtube_api.Journal(run_dir)
        if journal.state == youtube_api.PUBLISHED:
            print("この動画は API で公開済みです。")
            report_published(journal.item(), run_dir)
            return 0
        if journal.state in youtube_api.IN_FLIGHT:
            print("この動画は API で送った途中です。二重投稿を避けるため、画面の操作では出しません。")
            return 2
    except youtube_api.ApiStop as stop:
        print(f"止めました: {stop}")
        return 2

    shots = run_dir / "check"
    shots.mkdir(exist_ok=True)
    inputs = {
        "アカウント": "youtube-nicchi",
        "アカウント名": "にっち（YouTube @nicchi-f2s）",
        "動画": str(video),
        "題名": title,
        "説明": str(data.get("description") or ""),
        "確認の画像": str(shots / "upload-details.png"),
        "公開設定の画像": str(shots / "upload-visibility.png"),
        "公開後の画像": str(shots / "upload-published.png"),
    }

    print("要素:", element)
    print("動画:", video)
    print("題名:", title)

    # 出す前の見張り: 同じ題名の動画がすでにチャンネルにあるなら出さない（二重投稿しない）。
    try:
        existing = find_by_title(title)
    except Exception as exc:  # ネットワーク・RSS の形の失敗
        if not args.force:
            print(f"チャンネルの RSS を読めませんでした（{exc}）。")
            print("二重投稿を避けるため、出さずに止めます。")
            return 2
        existing = None
    if existing and not args.force:
        print("同じ題名の動画がすでにチャンネルにあります。二重投稿しないため、出さずに止めます。")
        report_published(existing, run_dir)
        print("upload.json がまだ notUploaded: true なら、上の URL を mark_youtube_uploaded.py で記録してください。")
        return 3

    started = datetime.now(timezone.utc)
    returncode, element_output = run_element(element, inputs)

    # 出したあとの見張り: RSS にこの題名の新しい 1 本が出たか（最大 3 分待つ）。
    published: dict | None = None
    deadline = time.time() + 180
    while True:
        try:
            item = find_by_title(title)
        except Exception:
            item = None
        if item:
            try:
                when = datetime.fromisoformat(item["published"])
            except ValueError:
                when = None
            if when is None or when >= started - timedelta(minutes=10):
                published = item
                break
        if time.time() >= deadline:
            break
        time.sleep(15)

    # RSS が遅い日は、要素が読んだ公開ページの URL で公開を確かめる（P50）。
    # 確かめられたときだけ、その URL を RSS の1本と同じ形で記録に回す。
    if published is None:
        url = element_url(element_output)
        if url:
            verified = verify_public(url, title)
            if verified:
                published = verified
                print("")
                print("RSS には3分以内に出ませんでしたが、公開ページで公開を確かめました（P50）。")

    if returncode == 0:
        if published:
            report_published(published, run_dir)
        else:
            print("")
            print("要素は成功しましたが、RSS に新しい 1 本が見えません。Studio の一覧で題名と「公開」を確かめてください。")
        return 0

    if published:
        print("")
        print("要素は公開の窓を見失って止まりましたが、RSS に新しい 1 本が出ています（公開は済んでいます）。")
        report_published(published, run_dir)
        print("出し直さないでください（二重投稿になります）。")
        return 0

    print("")
    print("要素が止まり、RSS にも新しい 1 本が出ていません（結果不明）。")
    print("出し直さず、Studio の一覧（videos/short）で題名と「公開」を確かめてください。")
    return returncode or 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
