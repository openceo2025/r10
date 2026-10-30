"""Process-pinned OpenCEO authority. No enrollment endpoint or environment key.

The owner supplies an independently checked PEM digest and one review digest
at Studio startup. A writable key file alone never establishes trust. This is
an exclusive, single-review receiver while enabled (no scheme:none downgrade).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from r10.publisher.protocol import Refusal, canonical, content_fingerprint

SCHEME = "openceo-ed25519-v1"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def fingerprint(value) -> str:
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def refuse() -> Refusal:
    return Refusal("owner_receipt_invalid", "本人の公開決定と、この依頼の一致を確認できません")


@dataclass(frozen=True)
class OwnerIssuer:
    public_key: str
    key_sha256: str
    review_fingerprint: str
    company_id: str
    existing_note_canary: bool = False
    node: str = field(init=False, repr=False)

    def __post_init__(self):
        # No key read from a request, local approval file or environment.
        if (not DIGEST.fullmatch(self.key_sha256)
                or not DIGEST.fullmatch(self.review_fingerprint)
                or not self.company_id.strip()
                or not self.public_key.startswith("-----BEGIN PUBLIC KEY-----\n")
                or len(self.public_key) > 1024
                or "sha256:" + hashlib.sha256(self.public_key.encode("utf-8")).hexdigest()
                != self.key_sha256):
            raise ValueError("owner_issuer_pin_mismatch")
        node = shutil.which("node")
        if not node:
            raise ValueError("owner_issuer_node_unavailable")
        object.__setattr__(self, "node", node)
        checked = subprocess.run(
            [node, str(Path(__file__).with_name("verify_owner_receipt.mjs"))],
            input=json.dumps({"key": self.public_key, "check_key": True}),
            text=True, encoding="utf-8", capture_output=True, timeout=10,
            env={k: v for k, v in os.environ.items()
                 if k.upper() not in {"NODE_OPTIONS", "NODE_PATH"}},
        )
        if checked.returncode:
            raise ValueError("owner_issuer_invalid_public_key")

    def capabilities(self) -> dict:
        return {"schemes": [SCHEME], "issuer_key_sha256": self.key_sha256,
                "review_fingerprint": self.review_fingerprint,
                "company_id": self.company_id}

    def verify(self, raw: dict, now: datetime | None = None) -> None:
        try:
            proof = raw["approval_proof"]
            if set(proof) != {"scheme", "receipt"} or proof["scheme"] != SCHEME:
                raise refuse()
            receipt = proof["receipt"]
            if set(receipt) != {"payload", "signature"} or not all(
                    isinstance(receipt[k], str) for k in receipt):
                raise refuse()
            verified = subprocess.run(
                [self.node, str(Path(__file__).with_name("verify_owner_receipt.mjs"))],
                input=json.dumps({"key": self.public_key, **receipt}),
                text=True, encoding="utf-8", capture_output=True, timeout=10,
                env={k: v for k, v in os.environ.items()
                     if k.upper() not in {"NODE_OPTIONS", "NODE_PATH"}},
            )
            if verified.returncode:
                raise refuse()
            decision = json.loads(receipt["payload"])
            snapshot = decision["snapshot"]
            clock = now or datetime.now(timezone.utc)
            approved = datetime.fromisoformat(decision["approved_at"].replace("Z", "+00:00"))
            expires = datetime.fromisoformat(decision["expires_at"].replace("Z", "+00:00"))
            if (decision["decision"] != "publish" or decision["company_id"] != self.company_id
                    or not all(isinstance(decision.get(k), str) and decision[k].strip()
                               for k in ("owner_id", "review_id", "decision_id",
                                         "display_message_id", "decision_message_id"))
                    or not approved.tzinfo or not expires.tzinfo
                    or not approved <= clock < expires
                    or (expires - approved).total_seconds() > 3600
                    or decision["fingerprint"] != self.review_fingerprint
                    or fingerprint(snapshot) != self.review_fingerprint
                    or snapshot["schema_version"] != "openceo.publisher_review.v1"
                    or type(snapshot["count"]) is not int or snapshot["count"] != 1
                    or len(snapshot["targets"]) != 1):
                raise refuse()
            target = snapshot["targets"][0]
            route = target["route"]
            execution = raw["execution"]
            draft = base64.b64decode(target["draft_bytes_base64"], validate=True)
            sha = hashlib.sha256(draft).hexdigest()
            expected_id = f"{snapshot['request_id']}.{route['platform']}.{sha[:24]}"
            if (target["request_id"] != snapshot["request_id"]
                    or type(target["revision"]) is not int or target["revision"] < 1
                    or target["draft_sha256"] != sha or raw["request_id"] != expected_id
                    or raw["destination"] != {k: route[k] for k in (
                        "platform", "account_ref", "expected_handle")}
                    or raw["content"] != target["content"] or raw.get("media") != []
                    or target["body"] != raw["content"]["text"]
                    or (route["platform"] == "note" and target["title"] != raw["content"]["title"])
                    or execution["mode"] != target["mode"]
                    or execution.get("scheduled_for") is not None
                    or execution["approved_at"] != decision["approved_at"]
                    or execution["package_fingerprint"] != "sha256:" + sha
                    or execution["content_fingerprint"] != target["content_fingerprint"]
                    or content_fingerprint(raw["content"], []) != target["content_fingerprint"]):
                raise refuse()
        except Refusal:
            raise
        except (KeyError, ValueError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
            raise refuse() from None


def startup_canary(argv: list[str]) -> bool:
    """`--existing-note-canary`: run the saved-draft procedure before it is ready."""
    return any(one in ("--existing-note-canary", "--owner-existing-note-canary")
               for one in argv)


def startup_image_canary(argv: list[str]) -> bool:
    """`--image-canary`: run the with-image procedures (D-086) before they are ready."""
    return "--image-canary" in argv


def startup_issuer(argv: list[str]) -> OwnerIssuer | None:
    """Explicit owner-controlled startup only; never called from a posting API."""
    import argparse

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--owner-issuer-key")
    parser.add_argument("--owner-issuer-sha256")
    parser.add_argument("--owner-review-fingerprint")
    parser.add_argument("--owner-company-id")
    parser.add_argument("--owner-existing-note-canary", action="store_true")
    args, _ = parser.parse_known_args(argv)
    values = (args.owner_issuer_key, args.owner_issuer_sha256,
              args.owner_review_fingerprint, args.owner_company_id)
    if not any(values):
        return None  # The canary alone is startup_canary's, not a pin.
    if not all(values):
        raise ValueError("owner_issuer_startup_incomplete")
    # Bytes, including newlines, must match the independently confirmed digest.
    key = Path(args.owner_issuer_key).read_bytes().decode("utf-8")
    return OwnerIssuer(key, args.owner_issuer_sha256,
                       args.owner_review_fingerprint, args.owner_company_id,
                       args.owner_existing_note_canary)
