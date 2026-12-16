"""YouTube Data API の鍵を、この PC に1回だけ登録する（社長がログインする）。

    python -X utf8 tools/setup_youtube_api.py           # ログインして登録する
    python -X utf8 tools/setup_youtube_api.py --check   # 登録した鍵で読めるかだけ見る

Google Cloud で「デスクトップ アプリ」のクライアントを作り、JSON をダウンロードして
おく（docs/YOUTUBE_API.md）。この道具がすること:
  1. ダウンロードした JSON を見つけて読む
  2. にっちの Chrome で Google のログインと許可の画面を開く
  3. 許可されたチャンネルが「にっち」だと確かめてから、鍵を DPAPI で包んで保存する

動画は送らない。鍵の中身は画面に出さない。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import youtube_api as api  # noqa: E402

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
LOGIN_SECONDS = 600


def find_client_json(folder: Path) -> Path:
    files = sorted(Path(folder).glob("client_secret*.json"), key=lambda path: path.stat().st_mtime)
    if not files:
        raise api.ApiStop(f"クライアントの JSON（client_secret….json）が {folder} にありません。")
    return files[-1]


def read_client(path: Path) -> tuple[str, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise api.ApiStop(f"クライアントの JSON を読めません: {path}") from None
    client = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(client, dict) or not client.get("client_id") or not client.get("client_secret"):
        raise api.ApiStop("この JSON は「デスクトップ アプリ」のものではありません。"
                          "クライアントを作るときの種類を「デスクトップ アプリ」にしてください。")
    return str(client["client_id"]), str(client["client_secret"])


def authorization_url(client_id: str, redirect: str, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(api.SCOPES),
        "state": state,
        "code_challenge": challenge.rstrip(b"=").decode("ascii"),
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "select_account consent",
    })


def open_browser(url: str, profile: str) -> None:
    """にっちの Chrome で開く。見つからなければ、いつものブラウザで開く。"""
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        chrome = Path(os.environ.get(base) or ".") / "Google/Chrome/Application/chrome.exe"
        if profile and chrome.is_file():
            subprocess.Popen([str(chrome), f"--profile-directory={profile}", url])
            return
    webbrowser.open(url)


class _Callback(BaseHTTPRequestHandler):
    timeout = 5  # Chrome が先につなぐだけの接続で、待ち続けない

    def do_GET(self) -> None:  # noqa: N802 - http.server の決まった名前
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        ours = query.get("state") == [self.server.expected_state]
        if ours:
            self.server.answer = {key: values[0] for key, values in query.items()}
        text = "受け取りました。この画面は閉じて、黒い画面に戻ってください。" if ours else "この画面は使いません。"
        body = f"<!doctype html><meta charset=utf-8><p>{text}</p>".encode()
        self.send_response(200 if ours else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:  # アドレスに一度きりの合言葉が入るので残さない
        pass


def ask_permission(client_id: str, profile: str, *, opener: Any = open_browser,
                   seconds: float = LOGIN_SECONDS) -> tuple[str, str, str]:
    """許可の画面を開き、(code, redirect, verifier) を返す。"""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    with HTTPServer(("127.0.0.1", 0), _Callback) as server:
        server.expected_state = state
        server.answer = None
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}"
        opener(authorization_url(client_id, redirect, state, verifier), profile)
        deadline = time.monotonic() + seconds
        while server.answer is None:
            if time.monotonic() > deadline:
                raise api.ApiStop("時間内に許可が終わりませんでした。もう一度実行してください。")
            server.handle_request()
        answer = server.answer
    if not answer.get("code"):
        raise api.ApiStop(f"許可されませんでした（{answer.get('error') or '理由なし'}）。")
    return answer["code"], redirect, verifier


def exchange(client_id: str, client_secret: str, code: str, redirect: str, verifier: str,
             *, http: api.Http = api.http_request) -> api.Credentials:
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "redirect_uri": redirect,
        "code_verifier": verifier,
    }).encode("ascii")
    try:
        reply = http("POST", api.TOKEN_URL,
                     {"Content-Type": "application/x-www-form-urlencoded"}, body)
    except api.NetworkError:
        raise api.ApiStop("Google につながりませんでした。もう一度実行してください。") from None
    data = reply.json()
    if reply.status != 200 or not data.get("refresh_token"):
        raise api.ApiStop(f"鍵を受け取れませんでした（{reply.reason()}）。")
    missing = set(api.SCOPES) - set(str(data.get("scope") or "").split())
    if missing:
        raise api.ApiStop("許可の画面で、チェックが外れている項目がありました。"
                          "もう一度実行して、2つとも許可してください。")
    return api.Credentials(client_id, client_secret, str(data["refresh_token"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="YouTube Data API の鍵を1回だけ登録する")
    parser.add_argument("--json", type=Path, help="クライアントの JSON（既定: ダウンロードの最新）")
    parser.add_argument("--check", action="store_true", help="登録した鍵で読めるかだけ見る")
    args = parser.parse_args(argv)
    try:
        config = api.load_config()
        channel = str(config["channel_id"])
        if args.check:
            api.Client(api.load_credentials()).uploads_playlist(channel)
            print("鍵は使えます。チャンネルは にっち です。動画は送っていません。")
            return 0
        source = args.json or find_client_json(Path.home() / "Downloads")
        client_id, client_secret = read_client(source)
        print("Chrome で Google の画面を開きます。にっち のアカウント（チャンネル）を選んで許可してください。")
        code, redirect, verifier = ask_permission(client_id, str(config.get("chrome_profile") or ""))
        credentials = exchange(client_id, client_secret, code, redirect, verifier)
        api.Client(credentials).uploads_playlist(channel)  # にっち でなければ、保存せずに止まる
        api.save_credentials(credentials)
    except api.ApiStop as stop:
        print(f"止めました: {stop}")
        return 2
    print("登録できました。チャンネルは にっち です。動画は送っていません。")
    print(f"ダウンロードした JSON はもう要りません。ごみ箱に入れてください: {source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
