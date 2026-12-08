"""Publisher からの画像 1 枚（D-086）。

X は投稿に付ける 1 枚、note は見出し画像 1 枚。画像の中身は依頼に入れず、同じ PC の
ファイルを path と sha256 で指す。実際のサービスには通信しない・投稿しない。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10.publisher import protocol
from r10.publisher.executor import PROCEDURES, WITH_IMAGE, Desk, inputs_for, outcome
from r10.publisher.server import refused
from r10.publisher.store import Store

APPROVED = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace(
    "+00:00", "Z")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
ACCOUNTS = {"x-openceo": SimpleNamespace(ref="x-openceo", platform="x", handle="openceo2025"),
            "note-openceo": SimpleNamespace(ref="note-openceo", platform="note",
                                            handle="openceo")}
SKILLS = {
    ("X", "投稿する", "x", "投稿する"): "  - paste: a\n  - key: ctrl+enter\n",
    ("X", "画像つきで投稿する", "x", "画像つきで投稿する"):
        "  - paste_image: a.png\n  - paste: a\n  - shot: b.png\n  - key: ctrl+enter\n",
    ("note", "公開する", "note", "公開する"): "  - paste: a\n  - click: 投稿する\n",
    ("note", "見出し画像つきで公開する", "note", "見出し画像つきで公開する"):
        "  - paste: a\n  - choose_file: a.png\n  - click: 投稿する\n",
}


def make_root(tmp_path: Path, image_status: str = "下書き") -> Path:
    root = tmp_path / "ws"
    for (folder, program, platform, element), steps in SKILLS.items():
        (root / "programs" / folder / program).mkdir(parents=True)
        (root / "programs" / folder / program / "program.r10").write_text(
            '"""t"""\n', encoding="utf-8")
        status = image_status if "画像" in element else "使える"
        (root / "elements" / platform / element).mkdir(parents=True)
        (root / "elements" / platform / element / "element.yaml").write_text(
            f"name: {platform}.{element}\ntitle: t\nstatus: {status}\nsteps:\n{steps}",
            encoding="utf-8")
    return root


def make_desk(tmp_path: Path, *, image_status: str = "下書き", canary: bool = False) -> Desk:
    return Desk(make_root(tmp_path, image_status), store=Store(tmp_path / "store"),
                accounts_get=ACCOUNTS.get,
                accounts_for=lambda p: [a for a in ACCOUNTS.values() if a.platform == p],
                image_canary=canary)


@pytest.fixture
def image(tmp_path) -> Path:
    path = tmp_path / "publisher" / "x-card.png"
    path.parent.mkdir()
    path.write_bytes(PNG)
    return path


def item_for(file: Path, role: str = "attachment", **change) -> dict:
    data = file.read_bytes()
    item = {"asset_id": "x-card", "filename": file.name, "mime_type": "image/png",
            "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "rights_confirmed": True, "role": role, "path": str(file)}
    item.update(change)
    return item


def request(platform: str = "x", media: list | None = None, **content_change) -> dict:
    content = {"locale": "ja", "text": "画像つきの告知です https://note.com/openceo/n/n1"}
    if platform == "note":
        content.update(title="見出し画像つきの記事", format="markdown")
    content.update(content_change)
    media = media or []
    return {
        "protocol_version": "1",
        "request_id": f"pub-{platform}-image",
        "destination": {"platform": platform, "account_ref": f"{platform}-openceo",
                        "expected_handle": "openceo2025" if platform == "x" else "openceo"},
        "execution": {"mode": "execute_now", "approved_at": APPROVED, "scheduled_for": None,
                      "package_fingerprint": "sha256:" + "0" * 64,
                      "content_fingerprint": protocol.content_fingerprint(content, media)},
        "content": content,
        "media": media,
        "approval_proof": {"scheme": "none"},
    }


def send(desk: Desk, body: dict) -> tuple[int, dict]:
    try:
        return desk.submit(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except protocol.Refusal as refusal:
        return refused(refusal)


# --- 受け付け -------------------------------------------------------------------


def test_an_image_procedure_still_a_draft_goes_to_a_person(tmp_path, image):
    desk = make_desk(tmp_path)
    code, answer = send(desk, request(media=[item_for(image)]))
    assert code == 200 and answer["status"] == "manual_required"
    assert "画像つきで投稿する" in answer["error"]["message"]
    assert desk.store.waiting() == []


def test_the_image_canary_accepts_one_image_for_x(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    code, answer = send(desk, request(media=[item_for(image)]))
    assert code == 202 and answer["status"] == "accepted"
    assert desk.store.get("pub-x-image").media[0]["sha256"] == item_for(image)["sha256"]


def test_a_usable_image_procedure_needs_no_canary(tmp_path, image):
    desk = make_desk(tmp_path, image_status="使える")
    assert send(desk, request(media=[item_for(image)]))[0] == 202


def test_text_only_requests_keep_the_text_procedure(tmp_path):
    desk = make_desk(tmp_path, canary=True)
    assert send(desk, request())[0] == 202
    record = desk.next()
    assert desk.begin(record) is PROCEDURES["x"]
    assert "画像" not in inputs_for(record)


@pytest.mark.parametrize("change, code, error", [
    ({"sha256": "f" * 64}, 422, "media_changed"),
    ({"size_bytes": 1}, 422, "media_changed"),
    ({"rights_confirmed": False}, 422, "media_rights_unconfirmed"),
    ({"mime_type": "image/gif"}, 422, "media_unsupported"),
    ({"role": "header"}, 422, "media_unsupported"),
    ({"size_bytes": protocol.IMAGE_MAX_BYTES + 1}, 422, "media_too_large"),
    ({"path": "images/x-card.png"}, 400, "invalid_media"),
    ({"sha256": "AA"}, 400, "invalid_media"),
])
def test_an_image_that_is_not_the_approved_one_is_refused(tmp_path, image, change, code, error):
    desk = make_desk(tmp_path, canary=True)
    got, answer = send(desk, request(media=[item_for(image, **change)]))
    assert (got, answer["error"]["code"]) == (code, error)
    assert desk.store.waiting() == []


def test_a_missing_image_file_is_refused(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    item = item_for(image)
    image.unlink()
    got, answer = send(desk, request(media=[item]))
    assert (got, answer["error"]["code"]) == (422, "media_missing")


def test_a_file_that_is_not_a_png_is_refused(tmp_path, image):
    image.write_bytes(b"GIF89a" + b"\x00" * 64)
    desk = make_desk(tmp_path, canary=True)
    got, answer = send(desk, request(media=[item_for(image)]))
    assert (got, answer["error"]["code"]) == (422, "media_changed")


def test_an_extra_media_field_is_refused(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    got, answer = send(desk, request(media=[item_for(image, alt="説明")]))
    assert (got, answer["error"]["code"]) == (400, "invalid_media")


# --- 走らせる直前 ---------------------------------------------------------------


def test_the_run_uses_a_checked_copy_of_the_image(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    send(desk, request(media=[item_for(image)]))
    record = desk.next()
    assert desk.begin(record) is WITH_IMAGE["x"]
    inputs = inputs_for(record)
    copy = Path(inputs["画像"])
    assert copy != image and copy.parent == tmp_path / "store" / "media"
    assert copy.read_bytes() == PNG
    assert inputs["確認の画像"].endswith("pub-x-image-before.png")
    assert inputs["本文"].startswith("画像つきの告知です")


def test_an_image_replaced_after_acceptance_is_never_posted(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    send(desk, request(media=[item_for(image)]))
    image.write_bytes(PNG + b"changed")
    record = desk.next()
    assert desk.begin(record) is None
    done = desk.store.get("pub-x-image")
    assert done.status == "failed" and done.error["code"] == "media_changed"


def test_the_post_key_of_the_image_procedure_decides_sent_or_not(tmp_path):
    root = make_root(tmp_path)
    procedure = WITH_IMAGE["x"]
    assert procedure.commit_step(root) == 4
    before = SimpleNamespace(status="failed", failure={
        "element": procedure.element, "step": 3, "reason": "not_found"})
    after = SimpleNamespace(status="failed", failure={
        "element": procedure.element, "step": 4, "reason": "timeout"})
    assert outcome(before, procedure, root)[0] == "failed"
    assert outcome(after, procedure, root)[0] == "outcome_unknown"


# --- note の見出し画像 -----------------------------------------------------------


def test_a_note_header_image_runs_the_header_procedure(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    code, _ = send(desk, request("note", media=[item_for(image, "header")]))
    assert code == 202
    record = desk.next()
    assert desk.begin(record) is WITH_IMAGE["note"]
    inputs = inputs_for(record)
    assert Path(inputs["見出し画像"]).read_bytes() == PNG
    assert inputs["題名"] == "見出し画像つきの記事"
    assert inputs["公開の画像"].endswith("pub-note-image-after.png")
    done = desk.end(record, SimpleNamespace(status="ok", failure={}, outputs={
        "記事のURL": "https://note.com/openceo/n/n1a2b3c4d5e6f"}), WITH_IMAGE["note"])
    assert done.status == "succeeded"
    assert done.public_url == "https://note.com/openceo/n/n1a2b3c4d5e6f"


def test_a_saved_note_draft_never_takes_a_new_image(tmp_path, image):
    desk = make_desk(tmp_path, canary=True)
    body = request("note", media=[item_for(image, "header")], existing_draft={
        "note_key": "n1a2b3c4d5e6f", "edit_url": "https://editor.note.com/notes/n1a2b3c4d5e6f/edit/",
        "title_marker": "見出し", "body_marker": "画像つき"})
    body["execution"]["mode"] = "publish_existing_draft"
    got, answer = send(desk, body)
    assert got == 422 and answer["error"]["code"] == "media_unsupported"


# --- できること -----------------------------------------------------------------


def test_capabilities_say_whether_one_image_is_taken(tmp_path):
    draft = make_desk(tmp_path / "a").capabilities()["platforms"]
    assert draft["x"]["media"]["supported"] is False
    assert draft["x"]["media"]["status"] == "manual_required"
    canary = make_desk(tmp_path / "b", canary=True).capabilities()["platforms"]
    assert canary["x"]["media"]["supported"] is True
    assert canary["x"]["media"]["status"] == "image_canary"
    assert canary["x"]["media"]["screen_verified"] is False
    assert canary["x"]["media"]["roles"] == ["attachment"]
    assert canary["note"]["media"]["roles"] == ["header"]
    assert canary["x"]["media"]["max_items"] == 1
    ready = make_desk(tmp_path / "c", image_status="使える").capabilities()["platforms"]
    assert ready["note"]["media"]["status"] == "ready"
    assert ready["note"]["media"]["screen_verified"] is True


def test_the_real_workspace_has_both_image_procedures():
    """リポジトリの手順が読めて、検査に通ること（使えるかは readiness が決める）。"""
    from r10 import readiness

    root = Path(__file__).resolve().parents[1]
    for procedure in WITH_IMAGE.values():
        assert (root / "programs" / procedure.program / "program.r10").is_file()
        state = readiness.of_skill(root / "elements" / procedure.element_file)
        assert state.problems == ()
    note = root / "elements" / WITH_IMAGE["note"].element_file
    assert (note / "note-header-icon.png").is_file() and (note / "note-crop-save.png").is_file()
    assert WITH_IMAGE["note"].commit_step(root) > 1
    assert WITH_IMAGE["x"].commit_step(root) > 1
