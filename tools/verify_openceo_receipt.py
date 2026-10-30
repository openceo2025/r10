"""Offline contract check against an explicitly selected OpenCEO checkout.

Uses synthetic content/identities and a temporary review store inside runs/.
Never starts R10, contacts a service or enrolls a real issuer.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from r10.publisher import protocol
from r10.publisher.owner_receipt import OwnerIssuer, fingerprint


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("openceo_checkout", type=Path)
    args = parser.parse_args()
    module = (args.openceo_checkout.resolve() / "packages/integrations/company/src/publication-review.ts")
    if not module.is_file(): raise SystemExit("explicit OpenCEO review module not found")
    raw_bytes = "synthetic immutable draft\n合成本文。公開しない。".encode("utf-8")
    sha = hashlib.sha256(raw_bytes).hexdigest()
    content = {"title": "合成受領検証", "text": "合成本文。公開しない。", "locale": "ja", "format": "markdown",
               "existing_draft": {"note_key": "n0123456789ab",
                   "edit_url": "https://editor.note.com/notes/n0123456789ab/edit/",
                   "title_marker": "合成受領", "body_marker": "合成本文"}}
    route = {"platform": "note", "account_ref": "note-synthetic", "expected_handle": "synthetic_note",
             "persona": "synthetic", "chrome_profile": "Profile 99"}
    target = {"request_id": "synthetic-contract", "revision": 1, "draft_sha256": sha,
              "draft_bytes_base64": base64.b64encode(raw_bytes).decode(), "title": content["title"],
              "body": content["text"], "sources": [], "route": route,
              "mode": "publish_existing_draft", "content": content,
              "content_fingerprint": protocol.content_fingerprint(content, [])}
    snapshot = {"schema_version": "openceo.publisher_review.v1", "request_id": "synthetic-contract",
                "count": 1, "targets": [target]}
    script = """let input='';for await(const chunk of process.stdin) input+=chunk;
const v=JSON.parse(input);const {PublicationReviews}=await import(v.module);
const reviews=new PublicationReviews(v.directory,'synthetic-company');
const review=reviews.create('synthetic-employee','synthetic-turn',v.snapshot);
const decision=reviews.decide('synthetic-employee',review.id,review.fingerprint,
 'synthetic-owner','synthetic-message');
process.stdout.write(JSON.stringify({key:reviews.publicKey,receipt:decision.receipt}));"""
    folder = (ROOT / "runs").resolve()
    # TemporaryDirectory creates only its own unique child of this verified root.
    with tempfile.TemporaryDirectory(prefix="synthetic-receipt-", dir=folder) as temporary:
        assert Path(temporary).resolve().is_relative_to(folder)
        result = subprocess.run(["node", "--input-type=module", "-e", script],
            input=json.dumps({"module": module.as_uri(), "directory": temporary, "snapshot": snapshot}),
            capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
        proof = json.loads(result.stdout)
        decision = json.loads(proof["receipt"]["payload"])
        issuer = OwnerIssuer(proof["key"], "sha256:" + hashlib.sha256(proof["key"].encode()).hexdigest(),
                             fingerprint(snapshot), "synthetic-company")
        package = {"protocol_version": "1", "request_id": "synthetic-contract.note." + sha[:24],
                   "destination": {k: route[k] for k in ("platform", "account_ref", "expected_handle")},
                   "execution": {"mode": target["mode"], "approved_at": decision["approved_at"],
                       "scheduled_for": None, "package_fingerprint": "sha256:" + sha,
                       "content_fingerprint": target["content_fingerprint"]},
                   "content": content, "media": [],
                   "approval_proof": {"scheme": "openceo-ed25519-v1", "receipt": proof["receipt"]}}
        protocol.check(package, owner_issuer=issuer, accounts_get=lambda _: SimpleNamespace(
            platform="note", handle="synthetic_note"))
    print(json.dumps({"passed": True, "synthetic": True, "platform": "note",
                      "mode": "publish_existing_draft", "real_sends": 0}))


if __name__ == "__main__": main()
