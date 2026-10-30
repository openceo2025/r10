"""依頼 1 件ごとの記録。**request_id が冪等キー**（二重投稿を防ぐ）。

1 件 1 ファイル（``%LOCALAPPDATA%\\r10\\publisher\\<request_id>.json``）。

* 同じ request_id が同じ中身で来たら、記録をそのまま返す（もう一度走らせない）
* 同じ request_id で中身が違えば断る
* 走らせている途中（publishing）のまま管理画面が落ちたら、次に開いたとき
  outcome_unknown にする。**勝手に投稿し直さない**

本文は走らせ終えたら記録から消す（指紋と文字数だけ残す）。応答には最初から
本文を入れない。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from r10.publisher.protocol import FINAL, Publication, Refusal


def folder() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".config")
    return Path(os.environ.get("R10_PUBLISHER_DIR") or Path(base) / "r10" / "publisher")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class Record:
    request_id: str
    job_id: str
    status: str
    platform: str
    account_ref: str
    verified_handle: str = ""
    content_fingerprint: str = ""
    request_hash: str = ""
    text: str = ""  # 走らせるまでだけ持つ。終わったら消す
    text_length: int = 0
    title: str = ""  # note の題名。本文と同じく、終わったら消す
    existing_draft: dict[str, Any] = field(default_factory=dict)
    # 画像 1 枚の指し方（D-086）。中身は持たない。走らせる直前に確かめて写した先が media_copy
    media: list[dict[str, Any]] = field(default_factory=list)
    media_copy: str = ""
    expected_handle: str = ""
    resume_hint: dict[str, Any] = field(default_factory=dict)
    owner_authorization: dict[str, Any] = field(default_factory=dict)
    owner_decision_id: str = ""
    provider_post_id: str | None = None
    public_url: str | None = None
    error: dict[str, Any] | None = None
    accepted_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    completed_at: str | None = None

    def public(self) -> dict[str, Any]:
        """Publisher に返す形。**本文も資格情報も入れない。**"""
        return {
            "request_id": self.request_id,
            "job_id": self.job_id,
            "status": self.status,
            "destination": {"platform": self.platform, "account_ref": self.account_ref,
                            "verified_handle": self.verified_handle or None},
            "content_fingerprint": self.content_fingerprint,
            "provider_post_id": self.provider_post_id if self.status == "succeeded" else None,
            "public_url": self.public_url if self.status == "succeeded" else None,
            "completed_at": self.completed_at,
            "error": self.error,
        }


class Store:
    def __init__(self, where: Path | None = None):
        self.where = Path(where or folder())
        self._lock = threading.Lock()
        from r10.publisher.owner_ledger import OwnerLedger

        self.owner_ledger = OwnerLedger(self.where / "owner-receipts.sqlite3")

    def path(self, request_id: str) -> Path:
        return self.where / f"{request_id}.json"

    def get(self, request_id: str) -> Record | None:
        try:
            raw = json.loads(self.path(request_id).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        known = {k: raw[k] for k in Record.__dataclass_fields__ if k in raw}
        try:
            return Record(**known)
        except TypeError:
            return None

    def _write(self, record: Record) -> Record:
        record.updated_at = _now()
        self.where.mkdir(parents=True, exist_ok=True)
        path = self.path(record.request_id)
        scratch = path.with_suffix(".tmp")
        scratch.write_text(json.dumps(asdict(record), ensure_ascii=False, indent=2),
                           encoding="utf-8")
        scratch.replace(path)  # 途中で落ちても、半端なファイルを残さない
        return record

    def admit(self, publication: Publication) -> tuple[Record, bool]:
        """受け付ける。すでにあれば (その記録, False)。中身が違えば断る。"""
        with self._lock:
            known = self.get(publication.request_id)
            if known is not None:
                if known.request_hash != publication.request_hash:
                    raise Refusal("request_id_conflict",
                                  "同じ request_id で、中身の違う依頼がすでに届いています",
                                  http=409)
                return known, False
            record = Record(publication.request_id, "job-" + uuid.uuid4().hex[:12],
                            "accepted", publication.platform, publication.account_ref,
                            content_fingerprint=publication.content_fingerprint,
                            request_hash=publication.request_hash,
                            text=publication.text, text_length=len(publication.text),
                            title=publication.title,
                            existing_draft=publication.content.get("existing_draft") or {},
                            media=[dict(item) for item in publication.media],
                            expected_handle=publication.expected_handle,
                            owner_authorization=publication.owner_authorization)
            if publication.owner_authorization:
                # Commit the one-use claim BEFORE queue creation or waking the
                # executor. A lost/corrupt queue file can never spend it again.
                record.owner_decision_id = self.owner_ledger.claim(record, publication.owner_authorization)
            return self._write(record), True

    def keep_media(self, record: Record, data: bytes) -> Path:
        """確かめた画像のバイト列を、この記録の横に写す（走らせる手順はこれを使う）。"""
        item = record.media[0]
        suffix = ".png" if item["mime_type"] == "image/png" else ".jpg"
        folder = self.where / "media"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{record.request_id}{suffix}"
        scratch = path.with_suffix(suffix + ".tmp")
        scratch.write_bytes(data)
        scratch.replace(path)
        return path

    def remember_refusal(self, publication: Publication, refusal: Refusal) -> Record:
        """受け付けたうえで人に回す／断るものも、記録として残す（冪等のため）。"""
        record, fresh = self.admit(publication)
        if fresh:
            record.text = ""
            record.title = ""
            record.owner_authorization = {}
            self.finish(record, refusal.status, error=_error(refusal))
        return self.get(publication.request_id) or record

    def move(self, record: Record, status: str) -> Record:
        with self._lock:
            record.status = status
            if record.owner_decision_id:
                self.owner_ledger.update(record)
            return self._write(record)

    def finish(self, record: Record, status: str, *, error: dict[str, Any] | None = None,
               verified_handle: str = "", provider_post_id: str | None = None,
               public_url: str | None = None) -> Record:
        """終わりの状態にする。本文は消す（指紋と文字数だけ残す）。"""
        assert status in FINAL, status
        with self._lock:
            record.status = status
            record.error = error
            record.text = ""
            record.title = ""
            record.owner_authorization = {}
            record.verified_handle = verified_handle or record.verified_handle
            record.provider_post_id = provider_post_id
            record.public_url = public_url
            record.completed_at = _now()
            if record.owner_decision_id:
                self.owner_ledger.update(record)
            return self._write(record)

    def waiting(self) -> list[Record]:
        """走らせる順（受け付けた順）に、まだ走らせていないもの。"""
        out = []
        for path in sorted(self.where.glob("*.json"), key=lambda p: p.stat().st_mtime):
            record = self.get(path.stem)
            if record is not None and record.status == "accepted":
                out.append(record)
        return out

    def recover(self) -> list[Record]:
        """前に落ちたとき走らせかけていたものを outcome_unknown にする。"""
        out = []
        if not self.where.exists():
            return out
        for path in self.where.glob("*.json"):
            record = self.get(path.stem)
            if record is not None and record.status in ("validating", "publishing"):
                if record.owner_decision_id:
                    row = self.owner_ledger.check(record)
                    public = json.loads(row["public_json"])
                    if public["status"] in FINAL:
                        # Ledger finish committed before queue replacement.
                        # Restore the observed result, never downgrade/re-send.
                        record.status = public["status"]
                        record.error = public["error"]
                        record.public_url = public["public_url"]
                        record.provider_post_id = public["provider_post_id"]
                        record.completed_at = public["completed_at"]
                        record.verified_handle = public["destination"]["verified_handle"] or ""
                        record.text = record.title = ""
                        record.owner_authorization = {}
                        self._write(record)
                        continue
                out.append(self.finish(record, "outcome_unknown", error={
                    "code": "interrupted", "retryable": False,
                    "message": "実行中に R10 が止まりました。投稿されたかどうか、"
                               "画面で確かめてください（自動で投稿し直しません）"}))
        return out

    def recent(self, limit: int = 20) -> list[Record]:
        if not self.where.exists():
            return []
        paths = sorted(self.where.glob("*.json"), key=lambda p: p.stat().st_mtime,
                       reverse=True)[:limit]
        return [r for r in (self.get(p.stem) for p in paths) if r is not None]


def _error(refusal: Refusal) -> dict[str, Any]:
    return {"code": refusal.code, "retryable": refusal.retryable,
            "message": refusal.message}
