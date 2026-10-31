"""Publisher → R10 投稿実行プロトコル（D-064）。

実際のサービスには通信しない・投稿しない。投稿の実行は結果だけを差し替える。
依頼元の契約が求めるテスト:

    各状態 / 認証失敗 / 誤った account_ref / 承認ハッシュ不一致 /
    同一 request_id 再送 / 同一 ID で内容変更 / メディアハッシュ不一致 /
    タイムアウト後の outcome_unknown / manual_required /
    ログに token・Cookie・投稿本文全文が漏れないこと
"""

from __future__ import annotations

import http.client
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from r10.publisher import protocol
from r10.publisher.executor import Desk, PROCEDURES, outcome
from r10.publisher.server import Intake, Server
from r10.publisher.store import Store

BODY = "R10 からのテスト投稿です\n2 行目"
# 再送は「同じ依頼」でなければならない。時刻もその場で作らず固定する。
APPROVED = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace(
    "+00:00", "Z")


@pytest.fixture
def root(tmp_path):
    """X の手順があるワークスペース。"""
    program = tmp_path / "programs" / "X" / "投稿する"
    program.mkdir(parents=True)
    (program / "program.r10").write_text('"""X に投稿する"""\n', encoding="utf-8")
    skill = tmp_path / "elements" / "x" / "投稿する"
    skill.mkdir(parents=True)
    (skill / "element.yaml").write_text(
        "name: x.投稿する\ntitle: t\nsteps:\n"
        "  - paste: a\n  - copy: b\n  - key: ctrl+enter\n  - wait: 送信しました\n",
        encoding="utf-8")
    return tmp_path


ACCOUNTS = {"x-openceo": SimpleNamespace(ref="x-openceo", platform="x",
                                         handle="openceo2025"),
            "yt-openceo": SimpleNamespace(ref="yt-openceo", platform="youtube",
                                          handle="openceo")}


@pytest.fixture
def desk(root, tmp_path):
    woke: list = []
    made = Desk(root, store=Store(tmp_path / "store"), accounts_get=ACCOUNTS.get,
                accounts_for=lambda p: [a for a in ACCOUNTS.values() if a.platform == p],
                wake=lambda: woke.append(1))
    made.woke = woke
    return made


def request(**change) -> dict:
    content = {"locale": "ja", "text": BODY, "tags": [], "visibility": "public",
               "platform_options": {}}
    media: list = []
    body = {
        "protocol_version": "1",
        "request_id": "pub-0001",
        "destination": {"platform": "x", "account_ref": "x-openceo",
                        "expected_handle": "openceo2025"},
        "execution": {"mode": "execute_now",
                      "approved_at": APPROVED,
                      "scheduled_for": None, "package_fingerprint": "pkg-1",
                      "content_fingerprint": protocol.content_fingerprint(content, media)},
        "content": content,
        "media": media,
        "approval_proof": {"scheme": "none"},
    }
    for path, value in change.items():
        target = body
        keys = path.split("__")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return body


def send(desk, body) -> tuple[int, dict]:
    try:
        return desk.submit(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except protocol.Refusal as refusal:
        from r10.publisher.server import refused

        return refused(refusal)


# --- 受け付け -------------------------------------------------------------------


def test_a_good_request_is_accepted_and_queued(desk):
    code, answer = send(desk, request())
    assert code == 202 and answer["status"] == "accepted" and answer["job_id"]
    assert desk.woke == [1]
    assert answer["provider_post_id"] is None  # まだ送っていない
    assert BODY not in json.dumps(answer, ensure_ascii=False)  # 応答に本文を入れない


def test_the_same_request_again_returns_the_same_record_without_a_second_job(desk):
    first = send(desk, request())[1]
    code, again = send(desk, request())
    assert code == 200 and again["job_id"] == first["job_id"]
    assert len(desk.store.waiting()) == 1


def test_the_same_id_with_different_content_is_refused(desk):
    send(desk, request())
    changed = request(content__text="別の本文")
    changed["execution"]["content_fingerprint"] = protocol.content_fingerprint(
        changed["content"], changed["media"])
    code, answer = send(desk, changed)
    assert code == 409 and answer["error"]["code"] == "request_id_conflict"


def test_an_unknown_account_ref_is_refused_before_anything(desk):
    code, answer = send(desk, request(destination__account_ref="x-somebody"))
    assert code == 422 and answer["error"]["code"] == "unknown_account_ref"
    assert desk.store.waiting() == []


def test_the_account_is_never_guessed_from_the_handle(desk):
    code, answer = send(desk, request(destination__account_ref="openceo2025"))
    assert answer["error"]["code"] == "unknown_account_ref"


def test_an_expected_handle_that_differs_is_refused(desk):
    code, answer = send(desk, request(destination__expected_handle="@someone"))
    assert answer["error"]["code"] == "handle_mismatch"


def test_content_that_does_not_match_the_approved_fingerprint_is_refused(desk):
    """承認されたあとで本文が変わった（承認ハッシュ不一致）。"""
    code, answer = send(desk, request(content__text=BODY + "（追記）"))
    assert code == 422 and answer["error"]["code"] == "content_fingerprint_mismatch"


IMAGE_ITEM = {"asset_id": "a1", "filename": "a.png", "mime_type": "image/png",
              "size_bytes": 10, "sha256": "a" * 64, "rights_confirmed": True,
              "role": "attachment", "path": "C:/images/a.png"}


def test_a_media_hash_that_differs_is_refused(desk):
    """メディアの sha256 は指紋に入る。すり替わったら一致しない。"""
    item = dict(IMAGE_ITEM)
    body = request(media=[item])
    body["execution"]["content_fingerprint"] = protocol.content_fingerprint(
        body["content"], [dict(item, sha256="b" * 64)])
    code, answer = send(desk, body)
    assert answer["error"]["code"] == "content_fingerprint_mismatch"


def test_x_with_an_image_but_no_image_procedure_goes_to_a_person_not_text_alone(desk):
    """画像の手順が無ければ、本文だけを投稿せず人に回す（D-086）。"""
    body = request(media=[dict(IMAGE_ITEM)])
    body["execution"]["content_fingerprint"] = protocol.content_fingerprint(
        body["content"], body["media"])
    code, answer = send(desk, body)
    assert code == 200 and answer["status"] == "manual_required"
    assert answer["error"]["code"] == "no_procedure" and desk.store.waiting() == []


def test_x_with_two_images_is_refused_rather_than_dropping_one(desk):
    body = request(media=[dict(IMAGE_ITEM), dict(IMAGE_ITEM, asset_id="a2")])
    body["execution"]["content_fingerprint"] = protocol.content_fingerprint(
        body["content"], body["media"])
    code, answer = send(desk, body)
    assert code == 422 and answer["error"]["code"] == "media_unsupported"


def test_platforms_without_a_procedure_are_manual_required(desk):
    body = request(destination__platform="youtube", destination__account_ref="yt-openceo",
                   destination__expected_handle="openceo")
    code, answer = send(desk, body)
    assert code == 200 and answer["status"] == "manual_required"
    assert answer["error"]["code"] == "no_procedure"
    assert send(desk, body)[1]["status"] == "manual_required"  # 再送でも同じ


def test_an_account_for_another_service_is_refused(desk):
    code, answer = send(desk, request(destination__account_ref="yt-openceo",
                                      destination__expected_handle=None))
    assert answer["error"]["code"] == "account_platform_mismatch"


def test_an_unverifiable_approval_proof_is_refused(desk):
    code, answer = send(desk, request(approval_proof={"scheme": "hmac-sha256",
                                                      "value": "x"}))
    assert answer["error"]["code"] == "approval_unverifiable"


def test_an_approval_in_the_future_is_refused(desk):
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    code, answer = send(desk, request(execution__approved_at=later))
    assert answer["error"]["code"] == "approval_in_future"


def test_x_text_that_is_too_long_is_refused(desk):
    body = request(content__text="あ" * 141)  # 重み 282
    body["execution"]["content_fingerprint"] = protocol.content_fingerprint(
        body["content"], body["media"])
    assert send(desk, body)[1]["error"]["code"] == "text_too_long"


def test_the_weighted_length_follows_x():
    assert protocol.weighted_length("abc") == 3
    assert protocol.weighted_length("あい") == 4
    assert protocol.weighted_length("見て https://example.com/very/long/path") == 4 + 1 + 23


# --- 走らせた結果 ---------------------------------------------------------------


def _result(status, **failure):
    return SimpleNamespace(status=status, failure=failure)


def test_a_finished_run_is_succeeded_with_the_verified_handle(desk):
    send(desk, request())
    record = desk.next()
    procedure = desk.begin(record)
    assert desk.store.get("pub-0001").status == "publishing"
    run = SimpleNamespace(status="ok", failure={}, outputs={
        "投稿のURL": "https://x.com/openceo2025/status/2116492204353163757"})
    done = desk.end(record, run, procedure)
    assert done.status == "succeeded" and done.verified_handle == "openceo2025"
    assert done.public_url == "https://x.com/openceo2025/status/2116492204353163757"
    assert done.provider_post_id == "2116492204353163757"
    assert done.text == "" and done.text_length == len(BODY)  # 本文は記録から消す


@pytest.mark.parametrize("seen", [
    "",  # 投稿は確かめたが URL を読めなかった
    "https://x.com/someone_else/status/2116492204353163757",  # 別のアカウントの投稿
    "https://x.com/openceo2025",  # 投稿のページではない
])
def test_an_x_post_without_its_own_status_url_is_not_called_succeeded(desk, seen):
    """X も、投稿のページの URL を返せたときだけ成功（D-087）。作品集は URL で載せる。"""
    send(desk, request())
    record = desk.next()
    procedure = desk.begin(record)
    run = SimpleNamespace(status="ok", failure={}, outputs={"投稿のURL": seen})
    done = desk.end(record, run, procedure)
    assert done.status == "outcome_unknown" and done.public_url is None
    assert done.error["retryable"] is False


def test_a_failure_before_posting_is_failed_and_says_nothing_was_sent(desk, root):
    status, error = outcome(_result("failed", element="x.投稿する", step=2,
                                    reason="verify_failed"), PROCEDURES["x"], root)
    assert status == "failed" and error["code"] == "content_not_verified"
    assert not error["retryable"] and "投稿していません" in error["message"]


def test_a_timeout_after_the_post_key_is_outcome_unknown_and_not_retried(desk, root):
    """Ctrl+Enter のあと「送信しました」を待って時間切れ → 送ったかもしれない。"""
    status, error = outcome(_result("failed", element="x.投稿する", step=4,
                                    reason="timeout"), PROCEDURES["x"], root)
    assert status == "outcome_unknown" and error["retryable"] is False


def test_a_window_mix_up_before_posting_may_be_retried(desk, root):
    status, error = outcome(_result("failed", element="x.投稿する", step=1,
                                    reason="wrong_window"), PROCEDURES["x"], root)
    assert status == "failed" and error["retryable"] is True


def test_a_run_interrupted_by_a_crash_becomes_outcome_unknown(desk, tmp_path):
    send(desk, request())
    record = desk.next()
    desk.begin(record)  # publishing のまま落ちた
    fresh = Store(tmp_path / "store")
    recovered = fresh.recover()
    assert [r.status for r in recovered] == ["outcome_unknown"]
    assert fresh.waiting() == []  # 自動で投稿し直さない


def test_a_removed_account_closes_the_job_without_running(desk):
    send(desk, request())
    record = desk.next()
    desk.accounts_get = lambda ref: None
    assert desk.begin(record) is None
    assert desk.store.get("pub-0001").status == "failed"


# --- HTTP ----------------------------------------------------------------------


@pytest.fixture
def served(desk):
    server = Server(Intake(capabilities=desk.capabilities, submit=desk.submit,
                           status=desk.status), bound_port=0)
    port = server.start()
    yield port
    server.stop()


def call(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    base = {"Content-Type": "application/json"} if body is not None else {}
    connection.request(method, path, body=data, headers={**base, **(headers or {})})
    answer = connection.getresponse()
    return answer.status, json.loads(answer.read().decode("utf-8"))


def test_over_http_submit_then_read_the_status(served):
    code, answer = call(served, "POST", "/api/v1/publisher/publications", request())
    assert code == 202
    code, state = call(served, "GET", "/api/v1/publisher/publications/pub-0001")
    assert code == 200 and state["status"] == "accepted"
    assert call(served, "GET", "/api/v1/publisher/publications/nope")[0] == 404


def test_capabilities_do_not_claim_what_is_not_supported(served):
    code, caps = call(served, "GET", "/api/v1/publisher/capabilities")
    assert code == 200 and caps["platforms"]["x"]["supported"] is True
    assert caps["platforms"]["x"]["media"]["supported"] is False
    for other in ("youtube", "tiktok", "note"):
        assert caps["platforms"][other]["supported"] is False


def test_a_request_from_a_browser_page_is_refused(served):
    """署名なしの受け口を、開いたウェブページから叩かせない。"""
    code, answer = call(served, "POST", "/api/v1/publisher/publications", request(),
                        headers={"Origin": "https://evil.example"})
    assert code == 403 and answer["error"]["code"] == "browser_origin_refused"


def test_a_foreign_host_header_is_refused(served):
    code, answer = call(served, "GET", "/api/v1/publisher/capabilities",
                        headers={"Host": "attacker.example"})
    assert code == 403 and answer["error"]["code"] == "host_refused"


def test_a_non_json_post_is_refused(served):
    connection = http.client.HTTPConnection("127.0.0.1", served, timeout=5)
    connection.request("POST", "/api/v1/publisher/publications", body=b"x",
                       headers={"Content-Type": "text/plain"})
    assert connection.getresponse().status == 415


def test_the_browser_preflight_is_not_answered(served):
    connection = http.client.HTTPConnection("127.0.0.1", served, timeout=5)
    connection.request("OPTIONS", "/api/v1/publisher/publications")
    answer = connection.getresponse()
    assert answer.status == 405 and answer.getheader("Access-Control-Allow-Origin") is None


# --- ログに本文を書かない ---------------------------------------------------------


def test_the_body_never_reaches_the_run_log_or_the_record(tmp_path):
    from r10.session import Journal, RunResult

    journal = Journal(tmp_path, "X.投稿する", datetime.now())
    journal.hide(BODY)
    journal.write(f"run    X.投稿する  アカウント=x-openceo 本文={BODY}")
    journal.write(f"✓ step 5 「本文を貼る」: {BODY!r}")
    result = RunResult("X.投稿する", datetime.now(), 1.0, "failed",
                       f"入力欄の中身: 期待「{BODY}」 実際「@a {BODY}」",
                       failure={"detail": f"期待「{BODY}」"})
    journal.close(result)
    written = (journal.folder / "log.txt").read_text(encoding="utf-8")
    written += (tmp_path / "logs" / "r10.log").read_text(encoding="utf-8")
    written += (journal.folder / "run.json").read_text(encoding="utf-8")
    assert "R10 からのテスト投稿です" not in written
    assert "<本文" in written


def test_the_desk_log_names_length_and_fingerprint_only(desk):
    lines: list[str] = []
    desk.log = lines.append
    send(desk, request())
    assert lines and all(BODY.splitlines()[0] not in line for line in lines)
    assert "文字" in lines[0]
