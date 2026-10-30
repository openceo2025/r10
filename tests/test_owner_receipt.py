"""Synthetic signatures, real receiver and durable queue; no screen or SNS I/O."""
from copy import deepcopy
import base64
import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from dataclasses import replace

import pytest

from r10.publisher import protocol
from r10.publisher.executor import Desk
from r10.publisher.owner_receipt import OwnerIssuer, fingerprint, startup_issuer
from r10.publisher.store import Store
from tests.test_publisher import ACCOUNTS, request as x_request, root


@pytest.fixture
def signed(request):
    variant = getattr(request, "param", "x")
    raw = x_request()
    if variant == "note":
        from tests.test_existing_note import package
        raw = package()
    now = datetime.now(timezone.utc)
    approved = (now - timedelta(minutes=1)).isoformat()
    draft = b"synthetic exact draft bytes"
    sha = hashlib.sha256(draft).hexdigest()
    review = {"schema_version": "openceo.publisher_review.v1", "request_id": "synthetic",
              "count": 1, "targets": [{
                  "request_id": "synthetic", "revision": 1, "draft_sha256": sha,
                  "draft_bytes_base64": base64.b64encode(draft).decode(),
                  "title": raw["content"].get("title", ""), "body": raw["content"]["text"], "sources": [],
                  "route": {**raw["destination"], "persona": "synthetic", "chrome_profile": "Profile 99"},
                  "content": deepcopy(raw["content"]), "mode": raw["execution"]["mode"],
                  "content_fingerprint": raw["execution"]["content_fingerprint"]}]}
    payload = {"decision": "publish", "company_id": "synthetic-company",
               "owner_id": "synthetic-owner", "review_id": "synthetic-review",
               "decision_id": "synthetic-decision", "display_message_id": "synthetic-display",
               "decision_message_id": "synthetic-input", "approved_at": approved,
               "expires_at": (now + timedelta(minutes=59)).isoformat(),
               "fingerprint": fingerprint(review), "snapshot": review}
    script = """const c=require('node:crypto');let s='';
process.stdin.on('data',x=>s+=x);process.stdin.on('end',()=>{
const k=c.generateKeyPairSync('ed25519');process.stdout.write(JSON.stringify({
key:k.publicKey.export({type:'spki',format:'pem'}),
receipt:{payload:s,signature:c.sign(null,Buffer.from(s),k.privateKey).toString('base64')}}))});"""
    proof = json.loads(subprocess.run(["node", "-e", script], input=json.dumps(payload),
                                     text=True, encoding="utf-8", capture_output=True, check=True).stdout)
    issuer = OwnerIssuer(proof["key"], "sha256:" + hashlib.sha256(proof["key"].encode()).hexdigest(),
                         fingerprint(review), "synthetic-company")
    raw["request_id"] = "synthetic." + raw["destination"]["platform"] + "." + sha[:24]
    raw["execution"].update(approved_at=approved, package_fingerprint="sha256:" + sha)
    raw["approval_proof"] = {"scheme": "openceo-ed25519-v1", "receipt": proof["receipt"]}
    return raw, issuer, now


def checked(raw, issuer):
    return protocol.check(raw, accounts_get=ACCOUNTS.get, owner_issuer=issuer)


def enrolled_desk(root, *, owner_issuer, store, **kwargs):
    # Synthetic fixture enrollment is an explicit action, separate from startup.
    assert owner_issuer.company_id == "synthetic-company"
    if not store.owner_ledger.path.exists(): store.owner_ledger.enroll(owner_issuer)
    return Desk(root, owner_issuer=owner_issuer, store=store, **kwargs)


def test_exact_signed_scope_and_capability(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "store"),
                accounts_get=ACCOUNTS.get, accounts_for=lambda _: [])
    code, result = desk.submit(protocol.canonical(raw))
    assert code == 202 and result["status"] == "accepted"
    assert desk.capabilities()["approval_proof"] == issuer.capabilities()
    record = desk.next()
    assert desk.begin(record) is not None
    desk.store.finish(record, "succeeded", verified_handle="openceo2025")
    assert desk.submit(protocol.canonical(raw))[0] == 200
    assert desk.next() is None
    assert "synthetic exact draft bytes" not in json.dumps(desk.status(raw["request_id"]))
    assert desk.store.get(raw["request_id"]).owner_authorization == {}
    assert raw["content"]["text"] not in desk.store.path(record.request_id).read_text(encoding="utf-8")


@pytest.mark.parametrize("mutation", ["body", "title", "route", "mode", "id", "package",
                                    "approved", "media", "signature", "payload", "none", "missing"])
def test_changed_package_signature_or_downgrade_refused(signed, mutation):
    raw, issuer, _ = signed
    changed = deepcopy(raw)
    if mutation == "body": changed["content"]["text"] += "!"
    elif mutation == "title": changed["content"]["title"] = "another"
    elif mutation == "route": changed["destination"]["account_ref"] = "another"
    elif mutation == "mode": changed["execution"]["mode"] = "publish_existing_draft"
    elif mutation == "id": changed["request_id"] += "-replay"
    elif mutation == "package": changed["execution"]["package_fingerprint"] = "sha256:" + "0" * 64
    elif mutation == "approved": changed["execution"]["approved_at"] = "2026-01-01T00:00:00Z"
    elif mutation == "media": changed["media"] = [{"sha256": "another"}]
    elif mutation == "signature": changed["approval_proof"]["receipt"]["signature"] = "AA=="
    elif mutation == "payload": changed["approval_proof"]["receipt"]["payload"] += " "
    elif mutation == "none": changed["approval_proof"] = {"scheme": "none"}
    else: changed.pop("approval_proof")
    with pytest.raises(protocol.Refusal): checked(changed, issuer)


def test_expiry_and_independent_pins(signed, tmp_path, monkeypatch):
    raw, issuer, now = signed
    with pytest.raises(protocol.Refusal): issuer.verify(raw, now + timedelta(hours=2))
    with pytest.raises(protocol.Refusal): issuer.verify(raw, now - timedelta(hours=2))
    other = OwnerIssuer(issuer.public_key, issuer.key_sha256, "sha256:" + "0" * 64, issuer.company_id)
    with pytest.raises(protocol.Refusal): checked(raw, other)
    other_company = OwnerIssuer(issuer.public_key, issuer.key_sha256, issuer.review_fingerprint, "another")
    with pytest.raises(protocol.Refusal): checked(raw, other_company)
    monkeypatch.setenv("OPENCEO_PUBLISHER_VERIFY_KEY", "attacker")
    monkeypatch.setenv("R10_OWNER_ISSUER_KEY", "attacker")
    monkeypatch.setenv("NODE_OPTIONS", "--require=synthetic-missing-preload")
    checked(raw, issuer)  # Runtime environment cannot replace the frozen key.
    assert startup_issuer([]) is None
    pem = tmp_path / "issuer.pem"
    pem.write_bytes(issuer.public_key.encode())
    args = ["--owner-issuer-key", str(pem), "--owner-issuer-sha256", issuer.key_sha256,
            "--owner-review-fingerprint", issuer.review_fingerprint,
            "--owner-company-id", issuer.company_id]
    assert startup_issuer(args) == issuer
    pem.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError): startup_issuer(args)
    with pytest.raises(ValueError): startup_issuer(args[:2])
    with pytest.raises(protocol.Refusal): checked(raw, None)


@pytest.mark.parametrize("mutation", ["text", "title", "account", "key", "expired", "unpinned"])
def test_recheck_durable_queue_before_screen_work(signed, root, tmp_path, mutation, monkeypatch):
    raw, issuer, now = signed
    store = Store(tmp_path / "store")
    desk = enrolled_desk(root, owner_issuer=issuer, store=store, accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    record = desk.next()
    if mutation == "text": record.text += "!"
    elif mutation == "title": record.title = "changed"
    elif mutation == "account": record.account_ref = "other"
    elif mutation == "key": record.existing_draft = {"note_key": "nother"}
    elif mutation == "unpinned": desk.owner_issuer = None
    else:
        class ExpiredClock(datetime):
            @classmethod
            def now(cls, tz=None): return now + timedelta(hours=2)
        monkeypatch.setattr("r10.publisher.protocol.datetime", ExpiredClock)
    store._write(record)  # Simulate damage to replaceable JSON, not the ledger.
    assert desk.begin(store.get(record.request_id)) is None
    assert store.get(record.request_id).status == ("accepted" if mutation == "unpinned" else "failed")


def test_restart_observes_same_id_without_resend(signed, root, tmp_path):
    raw, issuer, _ = signed
    store = Store(tmp_path / "store")
    desk = enrolled_desk(root, owner_issuer=issuer, store=store, accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    record = desk.next()
    desk.begin(record)
    restarted = Desk(root, store=Store(store.where), accounts_get=ACCOUNTS.get)
    assert restarted.store.recover()[0].status == "outcome_unknown"
    assert restarted.submit(protocol.canonical(raw))[1]["status"] == "outcome_unknown"
    assert restarted.next() is None


@pytest.mark.parametrize("signed", ["note"], indirect=True)
def test_existing_note_scope_and_key_are_signed(signed):
    raw, issuer, _ = signed
    account = SimpleNamespace(platform="note", handle=raw["destination"]["expected_handle"])
    assert protocol.check(raw, accounts_get=lambda _: account, owner_issuer=issuer).content == raw["content"]
    for field in ("note_key", "edit_url", "title_marker", "body_marker"):
        changed = deepcopy(raw)
        changed["content"]["existing_draft"][field] += "x"
        with pytest.raises(protocol.Refusal):
            protocol.check(changed, accounts_get=lambda _: account, owner_issuer=issuer)


@pytest.mark.parametrize("signed", ["note"], indirect=True)
def test_signed_existing_note_does_not_raise_readiness(signed, root, tmp_path):
    raw, issuer, _ = signed
    account = SimpleNamespace(platform="note", handle=raw["destination"]["expected_handle"])
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "note-store"),
                accounts_get=lambda _: account, accounts_for=lambda _: [])
    code, result = desk.submit(protocol.canonical(raw))
    assert code == 200 and result["status"] == "manual_required"
    assert desk.next() is None
    assert desk.capabilities()["platforms"]["note"]["existing_draft"]["supported"] is False


@pytest.mark.parametrize("signed", ["note"], indirect=True)
def test_explicit_single_review_canary_never_promotes_screen_readiness(signed, tmp_path):
    from tests.test_existing_note import make_desk, EXISTING_NOTE

    raw, issuer, _ = signed
    desk = make_desk(tmp_path)
    desk.store.owner_ledger.enroll(issuer)
    desk.owner_issuer = replace(issuer, existing_note_canary=True)
    capability = desk.capabilities()["platforms"]["note"]["existing_draft"]
    assert capability["supported"] and capability["status"] == "owner_canary"
    assert capability["screen_verified"] is False
    assert desk.submit(protocol.canonical(raw))[0] == 202
    assert desk.begin(desk.next()) == EXISTING_NOTE
    skill = desk.root / "elements" / EXISTING_NOTE.element_file / "element.yaml"
    assert "status: 下書き" in skill.read_text(encoding="utf-8")
    # The canary alone is not an issuer pin (OpenCEO ADR 0100).
    assert startup_issuer(["--owner-existing-note-canary"]) is None


@pytest.mark.parametrize("queue", ["missing", "corrupt"])
def test_used_decision_survives_loss_of_replaceable_queue(signed, root, tmp_path, queue):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "durable"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    path = desk.store.path(raw["request_id"])
    assert path.resolve().is_relative_to(tmp_path.resolve())
    if queue == "missing": path.unlink()
    else: path.write_text("corrupt", encoding="utf-8")
    restarted = Desk(root, owner_issuer=issuer, store=Store(desk.store.where), accounts_get=ACCOUNTS.get)
    with pytest.raises(protocol.Refusal) as error: restarted.submit(protocol.canonical(raw))
    assert error.value.code == "owner_receipt_consumed"
    assert restarted.next() is None
    assert restarted.status(raw["request_id"])["status"] == "outcome_unknown"


def test_confirmed_result_survives_queue_loss(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "confirmed"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    record = desk.next()
    desk.store.finish(record, "succeeded", public_url="https://example.com/synthetic-confirmed")
    desk.store.path(record.request_id).unlink()
    assert desk.status(record.request_id)["public_url"] == "https://example.com/synthetic-confirmed"
    with pytest.raises(protocol.Refusal): desk.submit(protocol.canonical(raw))


def test_exclusive_pin_preserves_other_waiting_authority_lanes(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = Desk(root, store=Store(tmp_path / "lanes"), accounts_get=ACCOUNTS.get)
    legacy = x_request()
    legacy["request_id"] = "synthetic-sites-waiting"
    desk.submit(protocol.canonical(legacy))
    desk.store.owner_ledger.enroll(issuer)
    desk.owner_issuer = issuer
    desk.submit(protocol.canonical(raw))
    assert desk.next().request_id == raw["request_id"]
    assert desk.begin(desk.store.get(legacy["request_id"])) is None
    assert desk.store.get(legacy["request_id"]).status == "accepted"
    desk.owner_issuer = None
    assert desk.begin(desk.store.get(raw["request_id"])) is None
    assert desk.store.get(raw["request_id"]).status == "accepted"
    assert desk.next().request_id == legacy["request_id"]


def test_lost_used_decision_ledger_cannot_be_reinitialized_in_running_receiver(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "lost-ledger"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    desk.store.owner_ledger.path.unlink()
    with pytest.raises(protocol.Refusal) as error: desk.begin(desk.next())
    assert error.value.code == "owner_ledger_unavailable"


def test_missing_enrollment_cannot_be_created_by_receiver_startup(signed, root, tmp_path):
    raw, issuer, _ = signed
    store = Store(tmp_path / "missing")
    with pytest.raises(protocol.Refusal): Desk(root, owner_issuer=issuer, store=store)
    assert not store.owner_ledger.path.exists()
    store.owner_ledger.enroll(issuer)
    with pytest.raises(FileExistsError): store.owner_ledger.enroll(issuer)
    with pytest.raises(protocol.Refusal):
        Desk(root, owner_issuer=replace(issuer, review_fingerprint="sha256:" + "0" * 64), store=store)
    desk = Desk(root, owner_issuer=issuer, store=store, accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    store.path(raw["request_id"]).unlink()
    store.owner_ledger.path.unlink()
    with pytest.raises(protocol.Refusal): Desk(root, owner_issuer=issuer, store=Store(store.where))


def test_restoring_old_queue_never_rewinds_consumed_execution(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "rollback"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    old = desk.store.path(raw["request_id"]).read_bytes()
    record = desk.next()
    desk.begin(record)
    desk.store.finish(record, "succeeded")
    desk.store.path(raw["request_id"]).write_bytes(old)
    assert desk.status(raw["request_id"])["status"] == "succeeded"
    assert desk.next() is None
    with pytest.raises(protocol.Refusal) as error: desk.begin(desk.store.get(raw["request_id"]))
    assert error.value.code == "owner_receipt_consumed"


def test_crash_after_ledger_finish_restores_result_without_a_second_send(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "finish-crash"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    record = desk.next()
    desk.begin(record)
    publishing = desk.store.path(record.request_id).read_bytes()
    desk.store.finish(record, "succeeded", public_url="https://example.com/synthetic-observed")
    desk.store.path(record.request_id).write_bytes(publishing)
    restarted = Desk(root, owner_issuer=issuer, store=Store(desk.store.where), accounts_get=ACCOUNTS.get)
    assert restarted.store.recover() == []
    assert restarted.status(record.request_id)["public_url"] == "https://example.com/synthetic-observed"
    assert restarted.next() is None


def test_damaged_owner_ledger_does_not_block_the_sites_lane(signed, root, tmp_path):
    _, issuer, _ = signed
    desk = Desk(root, store=Store(tmp_path / "independent-sites"), accounts_get=ACCOUNTS.get)
    legacy = x_request()
    desk.submit(protocol.canonical(legacy))
    desk.store.owner_ledger.enroll(issuer)
    desk.store.owner_ledger.path.write_bytes(b"synthetic corrupt ledger")
    assert desk.status(legacy["request_id"])["status"] == "accepted"
    record = desk.next()
    assert record.request_id == legacy["request_id"]
    assert desk.begin(record) is not None


def test_new_enrollment_appends_without_erasing_prior_used_decisions(signed, root, tmp_path):
    raw, issuer, _ = signed
    desk = enrolled_desk(root, owner_issuer=issuer, store=Store(tmp_path / "append-enrollment"), accounts_get=ACCOUNTS.get)
    desk.submit(protocol.canonical(raw))
    other = replace(issuer, review_fingerprint="sha256:" + "1" * 64)
    desk.store.owner_ledger.enroll(other)
    desk.store.owner_ledger.require_issuer(other)
    desk.store.owner_ledger.require_issuer(issuer)
    desk.store.path(raw["request_id"]).unlink()
    with pytest.raises(protocol.Refusal) as error: desk.submit(protocol.canonical(raw))
    assert error.value.code == "owner_receipt_consumed"
