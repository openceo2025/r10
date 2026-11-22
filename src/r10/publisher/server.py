"""127.0.0.1 だけで待つ HTTP の受け口（D-064）。

    GET  /api/v1/publisher/capabilities
    POST /api/v1/publisher/publications
    GET  /api/v1/publisher/publications/{request_id}

**署名は求めない**（利用者の判断: Publisher と R10 は同じ PC で動くので、
簡単なほうがいい）。その代わり、署名なしで開いた口がいちばん狙われやすい
道——**ブラウザで開いたページからの要求**——を、Publisher に手間をかけずに
塞ぐ。

* 127.0.0.1 にだけ結びつける（外の PC からは届かない）
* ``Host`` が 127.0.0.1 / localhost でなければ断る（DNS rebinding）
* ``Origin`` ヘッダーの付いた要求は断る。ブラウザの fetch は必ず付け、
  Publisher のようなプログラムは付けない
* POST は ``application/json`` だけ。ブラウザはこの形を送る前に必ず確認の
  要求（OPTIONS）を出すが、ここはそれに答えない
* CORS のヘッダーは返さない

応答にも記録にもログにも、本文・資格情報を出さない。
"""

from __future__ import annotations

import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from r10.publisher.protocol import MAX_BYTES, Refusal

DEFAULT_PORT = 18765
PREFIX = "/api/v1/publisher"
STATUS = re.compile(rf"^{PREFIX}/publications/([A-Za-z0-9._:-]{{1,128}})$")


def port() -> int:
    try:
        return int(os.environ.get("R10_PUBLISHER_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def enabled() -> bool:
    return (os.environ.get("R10_PUBLISHER") or "on").lower() not in ("off", "0", "no")


class Intake:
    """受け口の中身。HTTP から切り離してあるので、テストで直接呼べる。"""

    def __init__(self, *, capabilities: Callable[[], dict[str, Any]],
                 submit: Callable[[bytes], tuple[int, dict[str, Any]]],
                 status: Callable[[str], dict[str, Any] | None],
                 log: Callable[[str], None] | None = None):
        self.capabilities = capabilities
        self.submit = submit
        self.status = status
        self.log = log or (lambda _m: None)


def refused(error: Refusal) -> tuple[int, dict[str, Any]]:
    return error.http, {"status": "rejected" if error.http >= 400 else error.status,
                        "error": {"code": error.code, "retryable": error.retryable,
                                  "message": error.message}}


def _handler(intake: Intake, bound_port: int):
    allowed_hosts = {f"127.0.0.1:{bound_port}", f"localhost:{bound_port}",
                     "127.0.0.1", "localhost"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "r10-publisher/1"
        sys_version = ""

        def log_message(self, fmt: str, *args) -> None:  # 標準エラーに出さない
            intake.log(f"publisher {self.command} {self.path} → {args[1] if len(args) > 1 else ''}")

        # -- 守り --
        def _guard(self) -> tuple[int, dict[str, Any]] | None:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:
                return 403, _error("host_refused", "Host は 127.0.0.1 か localhost だけです")
            if self.headers.get("Origin") is not None:
                return 403, _error("browser_origin_refused",
                                   "ブラウザからの要求は受け付けません")
            return None

        def _reply(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        # -- 道 --
        def do_GET(self) -> None:  # noqa: N802
            problem = self._guard()
            if problem:
                return self._reply(*problem)
            if self.path == f"{PREFIX}/capabilities":
                from r10.judge.lifecycle import enabled
                return self._reply(200, {**intake.capabilities(),
                                        "gpu_lifecycle": "on-demand" if enabled() else "resident"})
            match = STATUS.match(self.path)
            if match:
                record = intake.status(match.group(1))
                if record is None:
                    return self._reply(404, _error("unknown_request_id",
                                                   "その request_id の依頼はありません"))
                return self._reply(200, record)
            return self._reply(404, _error("not_found", "その道はありません"))

        def do_POST(self) -> None:  # noqa: N802
            problem = self._guard()
            if problem:
                return self._reply(*problem)
            if self.path != f"{PREFIX}/publications":
                return self._reply(404, _error("not_found", "その道はありません"))
            kind = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind != "application/json":
                return self._reply(415, _error("unsupported_media_type",
                                               "Content-Type は application/json だけです"))
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BYTES:
                return self._reply(413, _error("request_too_large", "依頼が大きすぎます"))
            body = self.rfile.read(length)
            try:
                code, answer = intake.submit(body)
            except Refusal as error:
                code, answer = refused(error)
            except Exception:  # noqa: BLE001 - 中身（本文）を出さずに断る
                intake.log("publisher 受け口で予期しない失敗")
                code, answer = 500, _error("internal_error",
                                           "R10 の中で失敗しました（投稿はしていません）")
            return self._reply(code, answer)

        def do_OPTIONS(self) -> None:  # noqa: N802
            # ブラウザの事前確認には答えない（CORS を許さない）。
            self._reply(405, _error("method_not_allowed", "OPTIONS は受け付けません"))

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS  # noqa: N815

    return Handler


def _error(code: str, message: str) -> dict[str, Any]:
    return {"status": "rejected", "error": {"code": code, "retryable": False,
                                           "message": message}}


class Server:
    """受け口を別スレッドで開く。管理画面が開いている間だけ。"""

    def __init__(self, intake: Intake, *, bound_port: int | None = None):
        self.intake = intake
        self.port = port() if bound_port is None else bound_port
        self._http: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        self._http = ThreadingHTTPServer(("127.0.0.1", self.port),
                                         _handler(self.intake, self.port))
        self._http.daemon_threads = True
        self.port = self._http.server_address[1]
        # 0 を渡したときの本当の番号で、Host の許可を作り直す
        self._http.RequestHandlerClass = _handler(self.intake, self.port)
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True,
                                        name="r10-publisher")
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
        self._http = None
        self._thread = None

    @property
    def running(self) -> bool:
        return self._http is not None
