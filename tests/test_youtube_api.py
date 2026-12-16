"""YouTube Data API の送り方 — 偽の YouTube だけで確かめる（通信・本物の鍵・実投稿なし）。"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("DPAPI とファイルの鍵は Windows だけ", allow_module_level=True)

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import setup_youtube_api as setup  # noqa: E402
import youtube_api as api  # noqa: E402

_spec = importlib.util.spec_from_file_location("run_youtube_upload", TOOLS / "run_youtube_upload.py")
run_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_tool)

NICCHI = "UC4bSE89_-3JGK3HmBcSXtNw"
CONFIG = {
    "backend": "api",
    "channel_id": NICCHI,
    "when_undecided": {"privacyStatus": "public", "madeForKids": False},
}
SECRETS = ("client-secret-x", "refresh-token-x", "access-token-x", "upload_id=secret-session")
SESSION = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=secret-session"
KIB256 = 256 * 1024


def reply(status: int, body: dict | None = None, **headers: str) -> api.Response:
    return api.Response(status, headers, json.dumps(body or {}).encode())


class FakeYouTube:
    """公式の説明どおりに返事をする、にせの YouTube。

    trouble に「何番目の PUT で・どうなるか」を入れると、そこでつまずく。
    """

    def __init__(self) -> None:
        self.channel = NICCHI
        self.videos: dict[str, dict] = {}
        self.listed = True  # できた動画が一覧に出るか
        self.sessions = 0
        self.session_alive = False
        self.received = b""
        self.total = 0
        self.resource: dict = {}
        self.made = ""
        self.puts: list[str] = []
        self.calls: list[str] = []
        self.trouble: dict[int, object] = {}
        self.upload_status = "processed"
        self.privacy: str | None = None
        self.start_reply: api.Response | None = None
        self.token_reply = reply(200, {"access_token": "access-token-x"})

    def add(self, video_id: str, title: str, *, privacy: str = "public",
            at: str = "2026-12-01T00:00:00Z") -> None:
        self.videos[video_id] = {
            "id": video_id,
            "snippet": {"title": title, "publishedAt": at, "channelId": self.channel},
            "status": {"privacyStatus": privacy, "uploadStatus": "processed"},
        }

    def __call__(self, method, url, headers, body=b""):
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.calls.append(f"{method} {parts.path}")
        if url == api.TOKEN_URL:
            return self.token_reply
        assert headers["Authorization"] == "Bearer access-token-x"
        if method == "GET":
            return self._read(parts.path.rsplit("/", 1)[1], query)
        if method == "POST":
            if self.start_reply is not None:
                return self.start_reply
            assert query == {"uploadType": "resumable", "part": "snippet,status"}
            self.sessions += 1
            self.session_alive = True
            self.received = b""
            self.total = int(headers["X-Upload-Content-Length"])
            self.resource = json.loads(body)
            return reply(200, location=SESSION)
        assert url == SESSION
        return self._put(headers["Content-Range"], body)

    def _read(self, resource, query):
        if resource == "channels":
            return reply(200, {"items": [{
                "id": self.channel,
                "contentDetails": {"relatedPlaylists": {"uploads": "UU-uploads"}}}]})
        if resource == "playlistItems":
            videos = list(reversed(self.videos.values()))
            return reply(200, {"items": [
                {"snippet": {"title": video["snippet"]["title"],
                             "resourceId": {"videoId": video["id"]}}}
                for video in videos if self.listed or video["id"] != self.made]})
        assert resource == "videos"
        video = self.videos.get(query["id"])
        return reply(200, {"items": [video] if video else []})

    def _put(self, content_range, body):
        self.puts.append(content_range)
        trouble = self.trouble.get(len(self.puts))
        if trouble == "lost-before":
            raise api.NetworkError("ConnectionResetError")
        if isinstance(trouble, api.Response):
            return trouble
        if not self.session_alive:
            return reply(404)
        if not content_range.startswith("bytes */"):
            first, last, total = map(int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range).groups())
            assert first == len(self.received) and last - first + 1 == len(body) and total == self.total
            if last + 1 < total:
                assert len(body) % KIB256 == 0
            self.received += body[:trouble] if isinstance(trouble, int) else body
        if len(self.received) == self.total and not self.made:
            self._make()
        if trouble == "lost-after" or isinstance(trouble, int):
            raise api.NetworkError("TimeoutError")
        if self.made:
            status = {key: value for key, value in self.resource["status"].items()}
            return reply(201, {"id": self.made, "status": status})
        if not self.received:
            return reply(308)
        return reply(308, range=f"bytes=0-{len(self.received) - 1}")

    def _make(self):
        self.made = "newVideo001"
        self.add(self.made, self.resource["snippet"]["title"],
                 privacy=self.privacy or self.resource["status"]["privacyStatus"],
                 at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.videos[self.made]["status"].update(
            uploadStatus=self.upload_status,
            selfDeclaredMadeForKids=self.resource["status"]["selfDeclaredMadeForKids"])


@pytest.fixture
def youtube():
    return FakeYouTube()


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "CHUNK_BYTES", KIB256)
    run = tmp_path / "20261217-030000-sample-note"
    run.mkdir()
    (run / "final.mp4").write_bytes(bytes(range(256)) * 1024 * 2 + b"tail" * 100)  # 512KiB + 400
    write_upload(run)
    return run


def write_upload(run: Path, **changes) -> None:
    data = {
        "schema": "nicchi-short-upload/v1", "video": "final.mp4",
        "title": "昆布は、なぜ正月に食べる？ #Shorts", "description": "説明です。\n\n映像はAIで生成しています。",
        "tags": ["にっち", "Shorts"], "containsSyntheticMedia": True,
        "madeForKids": None, "privacyWhenUploaded": "private", "notUploaded": True,
    }
    data.update(changes)
    (run / "upload.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def uploader(run: Path, youtube: FakeYouTube, **options) -> api.Uploader:
    client = api.Client(api.Credentials("client-id-x", "client-secret-x", "refresh-token-x"),
                        http=youtube, sleep=lambda seconds: None)
    data = json.loads((run / "upload.json").read_text(encoding="utf-8"))
    return api.Uploader(run, run / "final.mp4", data, options.pop("config", CONFIG), client, **options)


def state(run: Path) -> dict:
    return json.loads((run / "youtube-upload.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# ふつうに1本


def test_uploads_once_with_every_setting_written(run_dir, youtube):
    outcome = uploader(run_dir, youtube).run()
    assert outcome.item["url"] == "https://www.youtube.com/shorts/newVideo001"
    assert outcome.notes == [] and outcome.already is False
    assert youtube.resource == {
        "snippet": {"title": "昆布は、なぜ正月に食べる？ #Shorts",
                    "description": "説明です。\n\n映像はAIで生成しています。", "tags": ["にっち", "Shorts"]},
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False,
                   "containsSyntheticMedia": True},
    }
    assert youtube.received == (run_dir / "final.mp4").read_bytes()
    assert youtube.puts == ["bytes 0-262143/524688", "bytes 262144-524287/524688",
                            "bytes 524288-524687/524688"]
    assert state(run_dir)["state"] == "published"


def test_second_run_reports_the_same_video_without_any_request(run_dir, youtube):
    first = uploader(run_dir, youtube).run()
    youtube.calls.clear()
    assert uploader(run_dir, youtube).run().item == first.item
    assert youtube.calls == []


def test_secrets_never_reach_the_screen_or_the_journal(run_dir, youtube, capsys):
    youtube.trouble = {number: "lost-before" for number in range(2, 40)}
    with pytest.raises(api.ApiStop) as stop:
        uploader(run_dir, youtube).run()
    seen = capsys.readouterr()
    journal = (run_dir / "youtube-upload.json").read_text(encoding="utf-8")
    shown = seen.out + seen.err + str(stop.value) + journal
    shown += repr(api.Credentials("client-id-x", "client-secret-x", "refresh-token-x"))
    assert not [secret for secret in SECRETS if secret in shown]


# --------------------------------------------------------------------------- #
# 途中で切れる


@pytest.mark.parametrize("trouble", ["lost-before", KIB256, 100_000, "lost-after", reply(503)])
@pytest.mark.parametrize("number", [1, 2, 3])
def test_a_broken_connection_resumes_the_same_upload(run_dir, youtube, trouble, number):
    youtube.trouble = {number: trouble}
    assert uploader(run_dir, youtube).run().item["url"].endswith("newVideo001")
    assert youtube.sessions == 1 and len(youtube.videos) == 1
    assert youtube.received == (run_dir / "final.mp4").read_bytes()


def test_a_later_run_continues_where_the_first_one_stopped(run_dir, youtube):
    youtube.trouble = {number: "lost-before" for number in range(2, 40)}
    with pytest.raises(api.ApiStop, match="続きから"):
        uploader(run_dir, youtube).run()
    assert state(run_dir)["state"] == "uploading"
    youtube.trouble, youtube.puts = {}, []
    uploader(run_dir, youtube).run()
    assert youtube.puts[:2] == ["bytes */524688", "bytes 262144-524287/524688"]
    assert youtube.sessions == 1 and len(youtube.videos) == 1


def test_a_changed_video_file_is_not_joined_to_the_old_upload(run_dir, youtube):
    youtube.trouble = {number: "lost-before" for number in range(2, 40)}
    with pytest.raises(api.ApiStop):
        uploader(run_dir, youtube).run()
    (run_dir / "final.mp4").write_bytes(b"other" * 100_000)
    with pytest.raises(api.ApiStop, match="ファイルが違います"):
        uploader(run_dir, youtube).run()


def test_an_expired_session_restarts_only_when_no_video_can_exist(run_dir, youtube):
    youtube.trouble = {number: "lost-before" for number in range(2, 40)}
    with pytest.raises(api.ApiStop):
        uploader(run_dir, youtube).run()
    youtube.trouble, youtube.session_alive = {}, False
    uploader(run_dir, youtube).run()
    assert youtube.sessions == 2 and len(youtube.videos) == 1


def _lose_the_answer(run_dir, youtube):
    """動画はできたのに、返事を一度も受け取れなかった。"""
    youtube.trouble = {3: "lost-after", **{number: "lost-before" for number in range(4, 40)}}
    with pytest.raises(api.ApiStop):
        uploader(run_dir, youtube).run()
    youtube.trouble, youtube.session_alive = {}, False
    assert state(run_dir)["finalSent"] is True


def test_a_lost_answer_is_settled_from_the_channel(run_dir, youtube):
    _lose_the_answer(run_dir, youtube)
    assert uploader(run_dir, youtube).run().item["url"].endswith("newVideo001")
    assert youtube.sessions == 1


def test_an_unknown_result_is_never_sent_again(run_dir, youtube):
    _lose_the_answer(run_dir, youtube)
    youtube.listed = False
    for _ in range(3):
        with pytest.raises(api.ApiStop, match="結果不明"):
            uploader(run_dir, youtube, force=True).run()
    assert state(run_dir)["state"] == "unknown" and youtube.sessions == 1
    youtube.listed = True  # 一覧に遅れて出てきたら、記録だけする
    uploader(run_dir, youtube).run()
    assert youtube.sessions == 1 and state(run_dir)["state"] == "published"


def test_an_older_video_with_the_same_title_is_not_taken_for_this_one(run_dir, youtube):
    youtube.add("oldVideo", "昆布は、なぜ正月に食べる？")
    youtube.trouble = {3: "lost-after", **{number: "lost-before" for number in range(4, 40)}}
    with pytest.raises(api.ApiStop):
        uploader(run_dir, youtube, force=True).run()
    youtube.trouble, youtube.session_alive, youtube.listed = {}, False, False
    with pytest.raises(api.ApiStop, match="結果不明"):
        uploader(run_dir, youtube).run()


def test_a_refused_question_after_the_last_part_is_unknown(run_dir, youtube):
    youtube.trouble = {3: "lost-after", 4: reply(403, {"error": {"message": "no"}})}
    with pytest.raises(api.ApiStop, match="結果不明"):
        uploader(run_dir, youtube).run()
    assert state(run_dir)["state"] == "unknown"


# --------------------------------------------------------------------------- #
# 送らずに止める


def test_another_channel_is_refused_before_sending(run_dir, youtube):
    youtube.channel = "UCsomebodyElse"
    with pytest.raises(api.ApiStop, match="にっち ではありません"):
        uploader(run_dir, youtube).run()
    assert youtube.sessions == 0


def test_the_same_title_is_not_sent_twice(run_dir, youtube):
    youtube.add("oldVideo", "昆布は、なぜ正月に食べる？ #shortstory")
    outcome = uploader(run_dir, youtube).run()
    assert outcome.already and outcome.item["url"].endswith("/oldVideo")
    assert youtube.sessions == 0


def test_a_private_video_with_the_same_title_stops_the_upload(run_dir, youtube):
    youtube.add("draft", "昆布は、なぜ正月に食べる？", privacy="private")
    with pytest.raises(api.ApiStop, match="公開されていない動画"):
        uploader(run_dir, youtube).run()
    assert youtube.sessions == 0


@pytest.mark.parametrize("changes", [
    {"title": ""}, {"title": "あ" * 101}, {"title": "a<b"}, {"description": "あ" * 5001},
    {"description": None}, {"tags": "にっち"}, {"tags": ["あ" * 251, "い" * 251]},
    {"containsSyntheticMedia": None}, {"madeForKids": "no"},
    {"privacyStatus": "private"}, {"privacyStatus": "unlisted"},
])
def test_undecided_or_invalid_contents_are_refused(run_dir, youtube, changes):
    write_upload(run_dir, **changes)
    with pytest.raises(api.ApiStop):
        uploader(run_dir, youtube)


def test_nothing_is_guessed_when_the_settings_are_missing(run_dir, youtube):
    bare = {key: value for key, value in CONFIG.items() if key != "when_undecided"}
    with pytest.raises(api.ApiStop, match="子ども向け"):
        uploader(run_dir, youtube, config=bare)
    write_upload(run_dir, madeForKids=True)
    with pytest.raises(api.ApiStop, match="未定"):
        uploader(run_dir, youtube, config=bare)


def test_a_refusal_at_the_start_leaves_no_journal(run_dir, youtube):
    youtube.start_reply = reply(403, {"error": {
        "message": "quota", "errors": [{"reason": "quotaExceeded"}]}})
    with pytest.raises(api.ApiStop, match="quotaExceeded.*送っていません"):
        uploader(run_dir, youtube).run()
    assert not (run_dir / "youtube-upload.json").exists()


def test_an_expired_key_asks_for_a_new_login(run_dir, youtube):
    youtube.token_reply = reply(400, {"error": "invalid_grant"})
    with pytest.raises(api.ApiStop, match="ログインし直し"):
        uploader(run_dir, youtube).run()


def test_a_broken_journal_stops_the_upload(run_dir, youtube):
    (run_dir / "youtube-upload.json").write_text("{", encoding="utf-8")
    with pytest.raises(api.ApiStop, match="記録が読めません"):
        uploader(run_dir, youtube).run()
    assert youtube.calls == []


def test_two_runs_cannot_send_the_same_video_together(run_dir, youtube):
    with api.run_lock(run_dir), pytest.raises(api.ApiStop, match="別の実行"):
        uploader(run_dir, youtube).run()
    uploader(run_dir, youtube).run()


# --------------------------------------------------------------------------- #
# 公開の確認


def test_a_video_that_ended_up_private_is_not_reported_as_published(run_dir, youtube):
    youtube.privacy = "private"
    with pytest.raises(api.ApiStop, match="公開されていません"):
        uploader(run_dir, youtube).run()
    youtube.videos["newVideo001"]["status"]["privacyStatus"] = "public"
    uploader(run_dir, youtube).run()
    assert youtube.sessions == 1


def test_a_rejected_video_is_not_sent_again(run_dir, youtube):
    youtube.upload_status = "rejected"
    for _ in range(2):
        with pytest.raises(api.ApiStop, match="送り直しません"):
            uploader(run_dir, youtube).run()
    assert youtube.sessions == 1


def test_a_video_still_processing_is_published_with_a_note(run_dir, youtube):
    youtube.upload_status = "uploaded"
    assert "処理中" in uploader(run_dir, youtube).run().notes[0]


# --------------------------------------------------------------------------- #
# 入口（run_youtube_upload.py）


@pytest.fixture
def entry(run_dir, youtube, monkeypatch, tmp_path):
    """入口を、にせの YouTube と、押されたら失敗する画面の操作につなぐ。"""
    config = tmp_path / "youtube_upload.json"
    config.write_text(json.dumps(CONFIG), encoding="utf-8")
    monkeypatch.setattr(api, "CONFIG_PATH", config)
    monkeypatch.setattr(api, "SECRET_DIR", tmp_path / "secrets")
    api.save_credentials(api.Credentials("client-id-x", "client-secret-x", "refresh-token-x"))
    real = api.Client
    monkeypatch.setattr(api, "Client",
                        lambda credentials: real(credentials, http=youtube, sleep=lambda s: None))
    monkeypatch.setattr(run_tool, "run_element", lambda *a: pytest.fail("画面の操作で出した"))
    monkeypatch.setattr(run_tool, "find_by_title", lambda title: pytest.fail("RSS を読んだ"))
    return lambda *options: run_tool.main(["run_youtube_upload.py", str(run_dir), *options])


def test_entry_prints_the_lines_the_next_tool_reads(entry, capsys):
    spec = importlib.util.spec_from_file_location("upload_next", TOOLS / "upload_shorts_next.py")
    upload_next = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upload_next)
    assert entry() == 0
    url, at = upload_next._parse_published(capsys.readouterr().out)
    assert url == "https://www.youtube.com/shorts/newVideo001"
    assert datetime.fromisoformat(at).utcoffset().total_seconds() == 9 * 3600


def test_entry_returns_three_for_a_title_already_there(entry, youtube, capsys):
    youtube.add("oldVideo", "昆布は、なぜ正月に食べる？")
    assert entry() == 3
    assert "公開ページ: https://www.youtube.com/shorts/oldVideo" in capsys.readouterr().out


def test_entry_returns_two_without_a_url_when_unknown(entry, youtube, capsys):
    youtube.trouble = {number: "lost-before" for number in range(1, 40)}
    assert entry() == 2
    assert "公開ページ:" not in capsys.readouterr().out


def test_entry_check_reads_only(entry, youtube, run_dir):
    assert entry("--check") == 0
    assert not [call for call in youtube.calls if call.startswith(("POST /upload", "PUT"))]
    assert not (run_dir / "youtube-upload.json").exists()


def test_the_screen_never_sends_what_the_api_started(entry, youtube, capsys):
    youtube.trouble = {number: "lost-before" for number in range(2, 40)}
    assert entry() == 2
    assert entry("--backend", "r10") == 2
    youtube.trouble = {}
    assert entry() == 0
    capsys.readouterr()
    assert entry("--backend", "r10") == 0
    assert "公開ページ: https://www.youtube.com/shorts/newVideo001" in capsys.readouterr().out


def test_the_shipped_setting_keeps_the_screen_way(run_dir, monkeypatch):
    config = api.load_config(TOOLS / "youtube_upload.json")
    assert config["backend"] == "r10" and config["channel_id"] == run_tool.CHANNEL_ID
    used = []
    item = {"url": "https://www.youtube.com/shorts/r10", "title": "t", "published": ""}
    monkeypatch.setattr(run_tool, "find_by_title", lambda title: item if used else None)
    monkeypatch.setattr(run_tool, "run_element", lambda element, inputs: used.append(inputs) or (0, ""))
    assert run_tool.main(["run_youtube_upload.py", str(run_dir)]) == 0
    assert used[0]["題名"] == "昆布は、なぜ正月に食べる？ #Shorts"


def test_an_unknown_backend_stops(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"backend": "apii"}', encoding="utf-8")
    with pytest.raises(api.ApiStop):
        api.load_config(path)


@pytest.mark.parametrize("title", ["昆布は？ 「よろこぶ」だけ #Shorts", "  a　b  #x #y ", "", "#Shorts"])
def test_both_ways_compare_titles_the_same(title):
    assert api.normalize_title(title) == run_tool.normalize_title(title)


# --------------------------------------------------------------------------- #
# 鍵とログイン


def test_the_key_file_holds_no_plain_text(tmp_path):
    path = api.save_credentials(api.Credentials("client-id-x", "client-secret-x", "refresh-token-x"), tmp_path)
    text = path.read_text(encoding="ascii")
    assert re.fullmatch(r"[0-9a-f]+", text) and "x".encode("utf-16-le").hex() * 2 not in text
    assert api.load_credentials(tmp_path).refresh_token == "refresh-token-x"
    path.write_text("00", encoding="ascii")
    with pytest.raises(api.ApiStop, match="ログインし直し"):
        api.load_credentials(tmp_path)


def test_only_google_gets_the_request():
    for url in ("http://www.googleapis.com/x", "https://googleapis.com.example.net/x"):
        with pytest.raises(api.ApiStop):
            api.http_request("GET", url, {})


def _browser(answer: dict):
    """許可の画面を押したつもりで、戻り先を開く。"""
    seen = {}

    def opener(url, profile):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        seen.update(query, profile=profile)

        def visit():
            for state_value in ("wrong", query["state"]):
                back = query["redirect_uri"] + "/?" + urllib.parse.urlencode({**answer, "state": state_value})
                try:
                    urllib.request.urlopen(back, timeout=5).read()
                except urllib.error.HTTPError as error:
                    assert error.code == 404 and state_value == "wrong"
        threading.Thread(target=visit, daemon=True).start()

    return opener, seen


def test_login_takes_only_the_answer_to_its_own_question():
    opener, seen = _browser({"code": "one-time-code"})
    code, redirect, verifier = setup.ask_permission("client-id-x", "Profile 6", opener=opener, seconds=20)
    assert code == "one-time-code" and redirect.startswith("http://127.0.0.1:")
    assert seen["code_challenge_method"] == "S256" and verifier not in seen.values()
    assert seen["scope"].split() == list(api.SCOPES) and seen["profile"] == "Profile 6"


def test_login_reports_a_refusal():
    opener, _ = _browser({"error": "access_denied"})
    with pytest.raises(api.ApiStop, match="access_denied"):
        setup.ask_permission("client-id-x", "", opener=opener, seconds=20)


def test_login_needs_both_permissions():
    def http(*args):
        return reply(200, {"refresh_token": "r", "scope": api.SCOPES[0]})
    with pytest.raises(api.ApiStop, match="チェック"):
        setup.exchange("id", "secret", "code", "http://127.0.0.1:1", "v", http=http)


def test_login_saves_nothing_for_another_channel(tmp_path, youtube, monkeypatch, capsys):
    client = tmp_path / "client_secret_x.json"
    client.write_text(json.dumps({"installed": {"client_id": "client-id-x",
                                                "client_secret": "client-secret-x"}}), encoding="utf-8")
    monkeypatch.setattr(api, "SECRET_DIR", tmp_path / "secrets")
    monkeypatch.setattr(setup, "ask_permission", lambda *a, **k: ("code", "http://127.0.0.1:1", "v"))
    monkeypatch.setattr(setup, "exchange", lambda *a, **k: api.Credentials(
        "client-id-x", "client-secret-x", "refresh-token-x"))
    real = api.Client
    monkeypatch.setattr(api, "Client", lambda credentials: real(credentials, http=youtube))
    youtube.channel = "UCsomebodyElse"
    assert setup.main(["--json", str(client)]) == 2
    assert not (tmp_path / "secrets").exists()
    youtube.channel = NICCHI
    assert setup.main(["--json", str(client)]) == 0
    assert setup.main(["--check"]) == 0
    assert not [secret for secret in SECRETS if secret in capsys.readouterr().out]


def test_a_web_client_is_refused(tmp_path):
    path = tmp_path / "client_secret_web.json"
    path.write_text(json.dumps({"web": {"client_id": "a", "client_secret": "b"}}), encoding="utf-8")
    with pytest.raises(api.ApiStop, match="デスクトップ"):
        setup.read_client(setup.find_client_json(tmp_path))
