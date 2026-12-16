"""YouTube Data API で動画を1本送る部品（run_youtube_upload.py から使う）。

決まり:
  - 送る前に、許可されたチャンネルが「にっち」かを確かめる。違えば送らない。
  - 題名・説明・タグ・子ども向け・AI の開示・公開範囲を、毎回はっきり書いて送る。
    （YouTube は公開範囲を書かないと「公開」にするため、既定に頼らない）
  - 途中で切れたら、同じアップロードの続きから送る。進み具合は run のフォルダの
    youtube-upload.json に残すので、別の日にもう一度走らせても続きになる。
  - 最後まで送ったかもしれないのに結果が分からないときは、送り直さない。
    チャンネルの一覧と videos.list で確かめ、分からなければ「結果不明」で止まる。
  - 鍵とアップロード先の URL は、Windows の DPAPI（この Windows のユーザーだけが
    読める形）で包んで置く。画面・ログ・例外の文に出さない。

くわしくは docs/YOUTUBE_API.md。
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
import re
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "tools" / "youtube_upload.json"
# 鍵の置き場は Publisher と同じ（git に入らない operations/ の下、同じ DPAPI の形）。
SECRET_DIR = Path(r"C:\Users\satof\sato\openceo-publisher\operations\provider-secrets")
SECRET_NAME = "OPENCEO_PROVIDER_YOUTUBE_NICCHI"

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://www.googleapis.com/youtube/v3/"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)

BACKENDS = ("r10", "api")
CHUNK_BYTES = 8 * 1024 * 1024  # 256 KiB の倍数でなければならない
MAX_FAILURES = 6  # 続けてこの回数つまずいたら、その回はあきらめる
LIST_LIMIT = 200  # 同じ題名を探す範囲（新しい順）
VERIFY_TRIES = 18
VERIFY_WAIT = 10.0

# 進み具合。続きがあるもの・送ってよいものを、ここだけで決める。
UPLOADING = "uploading"  # アップロード先の URL をもらった。続きから送れる
UPLOADED = "uploaded"  # 動画の ID が決まった。公開の確認がまだ
PUBLISHED = "published"  # 公開を確かめた
UNKNOWN = "unknown"  # 最後まで送ったかもしれないが、動画が見つからない
FAILED = "failed"  # YouTube が動画を受け取ったあとで失敗・拒否にした
REJECTED = "rejected"  # YouTube が断った。動画はできていない
IN_FLIGHT = (UPLOADING, UPLOADED, UNKNOWN, FAILED)


class ApiStop(Exception):
    """ここで止める理由。文にはそのまま人に見せてよいことだけを書く。"""


class NetworkError(Exception):
    """返事が読めなかった（届いたかどうかは分からない）。"""


class SessionGone(Exception):
    """アップロード先の URL が切れていた（404）。"""


# --------------------------------------------------------------------------- #
# 設定


def load_config(path: Path | None = None) -> dict[str, Any]:
    source = Path(path) if path is not None else CONFIG_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ApiStop(f"設定を読めません: {source}") from exc
    except ValueError as exc:
        raise ApiStop(f"設定の書き方が壊れています: {source}") from exc
    if not isinstance(data, dict) or data.get("backend") not in BACKENDS:
        raise ApiStop(f"設定の backend は r10 か api にしてください: {source}")
    return data


# --------------------------------------------------------------------------- #
# DPAPI（Publisher の scripts/windows-dpapi-secret-store.ps1 と同じ形）


def protect(text: str) -> str:
    import win32crypt

    blob = win32crypt.CryptProtectData(text.encode("utf-16-le"), None, None, None, None, 0)
    return blob.hex()


def unprotect(cipher: str) -> str:
    import win32crypt

    _, plain = win32crypt.CryptUnprotectData(bytes.fromhex(cipher.strip()), None, None, None, 0)
    return plain.decode("utf-16-le")


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


@dataclass
class Credentials:
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)


def secret_path(directory: Path | None = None) -> Path:
    return (Path(directory) if directory is not None else SECRET_DIR) / f"{SECRET_NAME}.dpapi"


def save_credentials(credentials: Credentials, directory: Path | None = None) -> Path:
    path = secret_path(directory)
    _write_atomic(path, protect(json.dumps({
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "refresh_token": credentials.refresh_token,
    })))
    return path


def load_credentials(directory: Path | None = None) -> Credentials:
    path = secret_path(directory)
    if not path.is_file():
        raise ApiStop("YouTube の鍵がまだありません。tools/setup_youtube_api.py で"
                      "1回ログインしてください（docs/YOUTUBE_API.md）。")
    try:
        data = json.loads(unprotect(path.read_text(encoding="ascii")))
        return Credentials(data["client_id"], data["client_secret"], data["refresh_token"])
    except Exception:  # 中身を例外の文に残さない
        raise ApiStop("YouTube の鍵を読めませんでした。tools/setup_youtube_api.py で"
                      "ログインし直してください。") from None


# --------------------------------------------------------------------------- #
# 通信


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes = field(default=b"", repr=False)

    def json(self) -> dict[str, Any]:
        try:
            data = json.loads(self.body.decode("utf-8"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def reason(self) -> str:
        """YouTube が返した理由の短い名前と文。"""
        error = self.json().get("error")
        if isinstance(error, str):  # 認証の窓口は {"error": "invalid_grant"} の形
            return error
        if not isinstance(error, dict):
            return f"HTTP {self.status}"
        details = error.get("errors")
        first = details[0] if isinstance(details, list) and details else {}
        name = first.get("reason") if isinstance(first, dict) else ""
        return f"HTTP {self.status} {name or ''} {error.get('message') or ''}".strip()


Http = Callable[[str, str, dict[str, str], bytes], Response]


def http_request(method: str, url: str, headers: dict[str, str], body: bytes = b"") -> Response:
    """1回だけ送る。転送は追わない（308 は「続きから」の意味で使われるため）。"""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == "googleapis.com" or host.endswith(".googleapis.com")):
        raise ApiStop("Google 以外の宛先には送りません。")
    connection = http.client.HTTPSConnection(host, parts.port, timeout=120)
    try:
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        connection.request(method, target, body=body, headers=headers)
        reply = connection.getresponse()
        return Response(reply.status, {key.lower(): value for key, value in reply.getheaders()},
                        reply.read())
    except (OSError, http.client.HTTPException) as exc:
        raise NetworkError(type(exc).__name__) from None
    finally:
        connection.close()


def _temporary(response: Response) -> bool:
    return response.status in (429, 500, 502, 503, 504)


class Client:
    """鍵を持って YouTube に聞く・送る。"""

    def __init__(self, credentials: Credentials, *, http: Http = http_request,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._credentials = credentials
        self._http = http
        self._sleep = sleep
        self._token = ""

    def wait(self, seconds: float) -> None:
        self._sleep(seconds)

    def back_off(self, failures: int, response: Response | None = None) -> None:
        asked = (response.headers.get("retry-after") or "") if response else ""
        seconds = float(asked) if asked.isdigit() else float(2 ** failures)
        self._sleep(min(seconds, 60.0))

    def _refresh(self) -> None:
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "client_id": self._credentials.client_id,
            "client_secret": self._credentials.client_secret,
            "refresh_token": self._credentials.refresh_token,
        }).encode("ascii")
        reply = self._repeat(lambda: self._http(
            "POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, body))
        token = reply.json().get("access_token") if reply.status == 200 else None
        if not token:
            raise ApiStop(f"YouTube の鍵が使えません（{reply.reason()}）。"
                          "tools/setup_youtube_api.py でログインし直してください。")
        self._token = str(token)

    def _repeat(self, call: Callable[[], Response]) -> Response:
        """何度聞いても結果が変わらない問い合わせだけに使う。"""
        for failures in range(1, MAX_FAILURES + 1):
            reply: Response | None = None
            try:
                reply = call()
            except NetworkError:
                pass
            if reply is not None and not _temporary(reply):
                return reply
            if failures < MAX_FAILURES:
                self.back_off(failures, reply)
        raise ApiStop("YouTube につながりません。")

    def send(self, method: str, url: str, headers: dict[str, str], body: bytes = b"") -> Response:
        """1回送る。アクセストークンが切れていたときだけ、取り直して同じものを送る。"""
        if not self._token:
            self._refresh()
        reply = self._http(method, url, {**headers, "Authorization": f"Bearer {self._token}"}, body)
        if reply.status == 401:
            self._refresh()
            reply = self._http(method, url,
                               {**headers, "Authorization": f"Bearer {self._token}"}, body)
        return reply

    def get(self, resource: str, params: dict[str, str]) -> dict[str, Any]:
        url = API_URL + resource + "?" + urllib.parse.urlencode(params)
        reply = self._repeat(lambda: self.send("GET", url, {}))
        if reply.status != 200:
            raise ApiStop(f"YouTube の {resource} を読めませんでした（{reply.reason()}）。")
        return reply.json()

    # ---- 読むだけ ----

    def uploads_playlist(self, channel_id: str) -> str:
        """許可されたチャンネルが channel_id かを確かめ、アップロード一覧の ID を返す。"""
        items = self.get("channels", {"part": "id,contentDetails", "mine": "true"}).get("items") or []
        if [str(item.get("id")) for item in items] != [channel_id]:
            raise ApiStop("許可されているチャンネルが にっち ではありません。送りません。"
                          "tools/setup_youtube_api.py で にっち を選び直してください。")
        playlist = ((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not playlist:
            raise ApiStop("にっち のアップロード一覧が読めません。送りません。")
        return str(playlist)

    def find_titles(self, playlist: str, title: str) -> list[str]:
        """同じ題名（ハッシュタグは外す）の動画の ID を、新しい順に返す。"""
        found: list[str] = []
        params = {"part": "snippet", "playlistId": playlist, "maxResults": "50"}
        for _ in range(LIST_LIMIT // 50):
            page = self.get("playlistItems", params)
            for item in page.get("items") or []:
                snippet = item.get("snippet") or {}
                if normalize_title(str(snippet.get("title") or "")) == normalize_title(title):
                    video_id = (snippet.get("resourceId") or {}).get("videoId")
                    if video_id:
                        found.append(str(video_id))
            if not page.get("nextPageToken"):
                break
            params = {**params, "pageToken": str(page["nextPageToken"])}
        return found

    def video(self, video_id: str) -> dict[str, Any] | None:
        items = self.get("videos", {"part": "snippet,status", "id": video_id}).get("items") or []
        return items[0] if items else None


def normalize_title(text: str) -> str:
    """run_youtube_upload.normalize_title と同じ決まり（テストで突き合わせる）。"""
    return re.sub(r"\s+", " ", re.sub(r"#[^\s#]+", " ", text or "")).strip()


# --------------------------------------------------------------------------- #
# 送る中身


def build_resource(data: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """upload.json から、YouTube に送る中身を作る。決まっていないことがあれば止める。

    nicchi_short.py が作る upload.json は madeForKids が null（未定）なので、設定の
    when_undecided で決める。privacyWhenUploaded は下書きの既定（private）と公開後の
    記録に使われている欄で、出し方の指示ではない。公開範囲を run ごとに決めるときは
    privacyStatus を書く。
    """
    undecided = config.get("when_undecided") or {}
    title = data.get("title")
    description = data.get("description")
    tags = data.get("tags")
    if not isinstance(title, str) or not title.strip() or len(title) > 100:
        raise ApiStop("題名は1〜100文字にしてください。")
    if not isinstance(description, str) or len(description) > 5000:
        raise ApiStop("説明は5000文字までにしてください。")
    if any(mark in title + description for mark in "<>"):
        raise ApiStop("題名と説明に < と > は使えません（YouTube が断ります）。")
    if not isinstance(tags, list) or not all(isinstance(tag, str) and tag for tag in tags):
        raise ApiStop("upload.json の tags を文字の一覧にしてください（無ければ []）。")
    # YouTube の数え方: 区切りで1文字、空白を含むタグは引用符で2文字増える。
    if sum(len(tag) + (2 if " " in tag else 0) for tag in tags) + max(len(tags) - 1, 0) > 500:
        raise ApiStop("タグは合わせて500文字までにしてください。")
    synthetic = data.get("containsSyntheticMedia")
    if not isinstance(synthetic, bool):
        raise ApiStop("upload.json の containsSyntheticMedia（AI の開示）を true か false にしてください。")
    kids = data.get("madeForKids")
    if kids is None:
        kids = undecided.get("madeForKids")
    if not isinstance(kids, bool):
        raise ApiStop("子ども向けかどうかが決まっていません（madeForKids）。")
    privacy = data.get("privacyStatus") or undecided.get("privacyStatus")
    if privacy != "public":
        raise ApiStop("この入口は「公開」で出すためのものです。"
                      f"公開範囲が {privacy or '未定'} なので送りません。")
    return {
        "snippet": {"title": title, "description": description, "tags": tags},
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": kids,
            "containsSyntheticMedia": synthetic,
        },
    }


def describe(resource: dict[str, Any]) -> list[str]:
    status = resource["status"]
    return [
        f"公開範囲: {status['privacyStatus']}",
        f"子ども向け: {'はい' if status['selfDeclaredMadeForKids'] else 'いいえ'}",
        f"AI の開示: {'あり' if status['containsSyntheticMedia'] else 'なし'}",
        f"タグ: {'、'.join(resource['snippet']['tags']) or 'なし'}",
    ]


# --------------------------------------------------------------------------- #
# 進み具合の記録


class Journal:
    """run のフォルダの youtube-upload.json。書き終えてから次へ進む。"""

    def __init__(self, run_dir: Path) -> None:
        self.path = Path(run_dir) / "youtube-upload.json"
        self.data: dict[str, Any] = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = None
            if not isinstance(loaded, dict) or not loaded.get("state"):
                raise ApiStop(f"アップロードの記録が読めません。送らずに止めます: {self.path}")
            self.data = loaded

    @property
    def state(self) -> str:
        return str(self.data.get("state") or "")

    def save(self, state: str, **values: Any) -> None:
        self.data.update(values, state=state,
                         updatedAt=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        _write_atomic(self.path, json.dumps(self.data, ensure_ascii=False, indent=2) + "\n")

    def item(self) -> dict[str, str]:
        """run_youtube_upload.report_published に渡す形。"""
        return {"url": str(self.data["url"]), "published": str(self.data.get("published") or "")}


@contextlib.contextmanager
def run_lock(run_dir: Path) -> Iterator[None]:
    """同じ run を2つの実行が同時に送らない。実行が落ちれば Windows が外す。"""
    import msvcrt

    with open(Path(run_dir) / "youtube-upload.lock", "a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ApiStop("同じ動画を、別の実行がいま送っています。") from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _sha256(path: Path) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# --------------------------------------------------------------------------- #
# 送る


@dataclass
class Outcome:
    item: dict[str, str]
    already: bool = False  # 同じ題名がすでにあったので、送っていない
    notes: list[str] = field(default_factory=list)


class Uploader:
    def __init__(self, run_dir: Path, video: Path, data: dict[str, Any], config: dict[str, Any],
                 client: Client, *, force: bool = False,
                 say: Callable[[str], None] = print) -> None:
        self.run_dir = Path(run_dir)
        self.video = Path(video)
        self.config = config
        self.client = client
        self.force = force
        self.say = say
        self.resource = build_resource(data, config)
        self.title = self.resource["snippet"]["title"]
        self.size = self.video.stat().st_size
        self.channel_id = str(config["channel_id"])
        if self.size <= 0:
            raise ApiStop("動画の中身が空です。")

    # ---- 入口 ----

    def check(self) -> list[str]:
        """送らずに、送れる状態かだけを見る。同じ題名の動画の ID を返す。"""
        return self.client.find_titles(self.client.uploads_playlist(self.channel_id), self.title)

    def run(self) -> Outcome:
        with run_lock(self.run_dir):
            journal = Journal(self.run_dir)
            if journal.state == PUBLISHED:
                return Outcome(journal.item())
            if journal.state == FAILED:
                raise ApiStop("YouTube がこの動画を失敗・拒否にしています。送り直しません。"
                              f"Studio で確かめてください（動画 ID {journal.data.get('videoId')}）。")
            playlist = self.client.uploads_playlist(self.channel_id)
            if journal.state == UPLOADED:
                return self._verify(journal)
            if journal.state == UNKNOWN:
                return self._look_for(journal, playlist)
            if journal.state == UPLOADING:
                if journal.data.get("sha256") != _sha256(self.video):
                    raise ApiStop("途中まで送った動画と、いまのファイルが違います。送らずに止めます。")
                self.say("途中まで送った記録があります。同じアップロードの続きから送ります。")
                try:
                    return self._finish(journal, self._send(journal, None))
                except SessionGone:
                    if journal.data.get("finalSent"):
                        return self._look_for(journal, playlist)
                    # 最後の部分を送っていないので、動画はできていない。
                    self.say("アップロード先の期限が切れていました。動画はできていないので、最初から送ります。")
            return self._start(journal, playlist)

    # ---- 新しく送る ----

    def _start(self, journal: Journal, playlist: str) -> Outcome:
        same = self.client.find_titles(playlist, self.title)
        if same and not self.force:
            return self._same_title(same)
        location = self._open_session()
        journal.data = {}
        journal.save(
            UPLOADING, videoId="", finalSent=False, session=protect(location),
            sha256=_sha256(self.video), size=self.size, request=self.resource,
            startedAt=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        try:
            return self._finish(journal, self._send(journal, 0))
        except SessionGone:
            if journal.data.get("finalSent"):
                return self._look_for(journal, playlist)
            raise ApiStop("アップロード先が途中で切れました。動画はできていません。") from None

    def _same_title(self, same: list[str]) -> Outcome:
        for video_id in same:
            video = self.client.video(video_id)
            if video and (video.get("status") or {}).get("privacyStatus") == "public":
                return Outcome(_item(video), already=True)
        raise ApiStop("同じ題名の、公開されていない動画がチャンネルにあります"
                      f"（動画 ID {same[0]}）。二重投稿を避けるため、送らずに止めます。"
                      "Studio で確かめてください。")

    def _open_session(self) -> str:
        """アップロード先の URL をもらう。動画の中身はまだ送らないので、何度でもやり直せる。"""
        url = UPLOAD_URL + "?" + urllib.parse.urlencode(
            {"uploadType": "resumable", "part": "snippet,status"})
        body = json.dumps(self.resource, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(self.size),
            "X-Upload-Content-Type": "video/mp4",
        }
        reply = self.client._repeat(lambda: self.client.send("POST", url, headers, body))
        if reply.status != 200 or not reply.headers.get("location"):
            raise ApiStop(f"YouTube が受け付けませんでした（{reply.reason()}）。動画は送っていません。")
        return reply.headers["location"]

    def _send(self, journal: Journal, offset: int | None) -> dict[str, Any]:
        """最後まで送り、できた動画の情報を返す。offset が None なら、どこまで届いたかを先に聞く。"""
        session = unprotect(str(journal.data["session"]))
        failures = 0
        reached = -1
        with open(self.video, "rb") as stream:
            while True:
                reply: Response | None = None
                asking = offset is None
                try:
                    if offset is None:
                        reply = self.client.send(
                            "PUT", session, {"Content-Range": f"bytes */{self.size}"})
                    else:
                        stream.seek(offset)
                        chunk = stream.read(CHUNK_BYTES)
                        end = offset + len(chunk)
                        if end == self.size and not journal.data.get("finalSent"):
                            # 送る前に書く。ここから先で切れたら「できたかもしれない」。
                            journal.save(UPLOADING, finalSent=True)
                        reply = self.client.send("PUT", session, {
                            "Content-Type": "video/mp4",
                            "Content-Range": f"bytes {offset}-{end - 1}/{self.size}",
                        }, chunk)
                except NetworkError:
                    pass

                if reply is not None:
                    if reply.status in (200, 201):
                        return reply.json()
                    if reply.status == 404:
                        raise SessionGone
                    if reply.status == 308:
                        offset = _next_offset(reply)
                        if offset > reached:
                            reached = offset
                            failures = 0
                            self.say(f"送っています: {offset * 100 // self.size}%")
                        elif not asking:
                            failures += 1
                        if offset < self.size and failures <= MAX_FAILURES:
                            continue
                    elif not _temporary(reply):
                        if asking and journal.data.get("finalSent"):
                            # 断られたのは「どこまで届いたか」の問い合わせ。動画はできたかもしれない。
                            journal.save(UNKNOWN, reason=reply.reason(), session="")
                            raise ApiStop(f"結果を聞けませんでした（{reply.reason()}、結果不明）。"
                                          "送り直しません。もう一度走らせると、一覧で確かめます。")
                        journal.save(REJECTED, reason=reply.reason(), session="")
                        raise ApiStop(f"YouTube が断りました（{reply.reason()}）。")
                failures += 1
                if failures > MAX_FAILURES:
                    raise ApiStop("途中でつながらなくなりました。最初からは送り直しません。"
                                  "もう一度走らせると、同じアップロードの続きから送ります。")
                self.client.back_off(failures, reply)
                offset = None  # 届いたところを YouTube に聞き直す

    # ---- 送ったあと ----

    def _finish(self, journal: Journal, created: dict[str, Any]) -> Outcome:
        if not created.get("id"):
            raise ApiStop("送り終えましたが、動画の ID が読めませんでした（結果不明）。送り直しません。")
        echoed = (created.get("status") or {}).get("containsSyntheticMedia")
        journal.save(UPLOADED, videoId=str(created["id"]), session="", syntheticEchoed=echoed)
        return self._verify(journal)

    def _look_for(self, journal: Journal, playlist: str) -> Outcome:
        """最後まで送ったかもしれない動画を、チャンネルの一覧から探す。"""
        started = datetime.fromisoformat(str(journal.data["startedAt"])) - timedelta(minutes=10)
        title = str(journal.data["request"]["snippet"]["title"])
        for video_id in self.client.find_titles(playlist, title):
            video = self.client.video(video_id)
            stamp = str(((video or {}).get("snippet") or {}).get("publishedAt") or "")
            if stamp and datetime.fromisoformat(stamp) >= started:
                journal.save(UPLOADED, videoId=video_id, session="")
                return self._verify(journal)
        journal.save(UNKNOWN, session="")
        raise ApiStop("最後まで送った可能性がありますが、チャンネルに見つかりません（結果不明）。"
                      "送り直しません。Studio の一覧で確かめてください。"
                      f"無いと確かめられたときだけ、{journal.path.name} を別の名前に変えてから出し直せます。")

    def _verify(self, journal: Journal) -> Outcome:
        """videos.list で、公開されたかを確かめる。"""
        video_id = str(journal.data["videoId"])
        video: dict[str, Any] | None = None
        for attempt in range(VERIFY_TRIES):
            if attempt:
                self.client.wait(VERIFY_WAIT)
            video = self.client.video(video_id)
            upload_status = ((video or {}).get("status") or {}).get("uploadStatus")
            if upload_status in ("processed", "failed", "rejected", "deleted"):
                break
        if video is None:
            raise ApiStop(f"送り終えましたが、動画 {video_id} がまだ見えません（結果不明）。送り直しません。"
                          "もう一度走らせると、確認だけをします。")
        status = video.get("status") or {}
        if status.get("uploadStatus") not in ("uploaded", "processed"):
            why = status.get("rejectionReason") or status.get("failureReason") or ""
            journal.save(FAILED, reason=f"{status.get('uploadStatus')} {why}".strip())
            raise ApiStop(f"YouTube が動画を {journal.data['reason']} にしました"
                          f"（動画 ID {video_id}）。送り直しません。")
        if (video.get("snippet") or {}).get("channelId") != self.channel_id:
            raise ApiStop(f"動画 {video_id} のチャンネルが にっち ではありません。すぐに Studio で確かめてください。")
        if status.get("privacyStatus") != "public":
            raise ApiStop(f"動画 {video_id} は {status.get('privacyStatus')} になっています。"
                          "公開されていません。送り直さず、Studio で確かめてください。")
        notes = []
        if status.get("uploadStatus") == "uploaded":
            notes.append("YouTube がまだ処理中です。少しあとに再生を確かめてください。")
        wanted = journal.data["request"]["status"]
        if status.get("selfDeclaredMadeForKids") not in (None, wanted["selfDeclaredMadeForKids"]):
            notes.append("子ども向けの設定が、送ったものと違います。Studio で確かめてください。")
        # videos.list は AI の開示を返さない。分かるのは、送ったときの返事だけ。
        if wanted["containsSyntheticMedia"] and journal.data.get("syntheticEchoed") is not True:
            notes.append("AI の開示が付いたか、返事からは分かりません。Studio で確かめてください。")
        journal.save(PUBLISHED, **_item(video))
        return Outcome(journal.item(), notes=notes)


def _next_offset(reply: Response) -> int:
    """308 の Range から、次に送る位置を読む。Range が無ければ、まだ何も届いていない。"""
    found = re.fullmatch(r"bytes=0-(\d+)", reply.headers.get("range") or "")
    return int(found.group(1)) + 1 if found else 0


def _item(video: dict[str, Any]) -> dict[str, str]:
    return {
        "url": f"https://www.youtube.com/shorts/{video['id']}",
        "published": str((video.get("snippet") or {}).get("publishedAt") or ""),
    }
