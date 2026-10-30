"""Durable one-use decisions, independent of replaceable publication JSON."""
import json
from contextlib import closing
from pathlib import Path
import os
import sqlite3

from r10.publisher.protocol import Refusal


class OwnerLedger:
    def __init__(self, path: Path):
        self.path = path
        self._expected_exists = path.exists()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def enroll(self, issuer):
        """Explicit owner enrollment action, never a submit/startup fallback."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # First creation is exclusive. Later explicit enrollments only append;
        # they never discard old authority or consumed decisions.
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            fresh = False
        else:
            os.close(fd)
            fresh = True
        try:
            with closing(self._connect()) as db, db:
                if fresh:
                    db.execute("CREATE TABLE enrollment (key_sha256 TEXT, review_fingerprint TEXT, "
                               "company_id TEXT, PRIMARY KEY(key_sha256,review_fingerprint,company_id))")
                    db.execute("CREATE TABLE decisions (decision_id TEXT PRIMARY KEY, "
                               "operation_id TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, "
                               "review_fingerprint TEXT NOT NULL, public_json TEXT NOT NULL)")
                db.execute("INSERT INTO enrollment VALUES (?,?,?)", (
                    issuer.key_sha256, issuer.review_fingerprint, issuer.company_id))
        except sqlite3.IntegrityError:
            raise FileExistsError("owner issuer is already enrolled") from None
        except sqlite3.Error:
            raise Refusal("owner_ledger_unavailable", "使用台帳を上書き・修復せず停止しました") from None
        self._expected_exists = True

    def require_issuer(self, issuer):
        if not self.path.is_file():
            raise Refusal("owner_ledger_unavailable", "本人が登録した使用台帳がありません。自動で作り直しません")
        try:
            with closing(self._connect()) as db, db:
                rows = db.execute("SELECT * FROM enrollment WHERE key_sha256=? AND "
                                  "review_fingerprint=? AND company_id=?", (
                    issuer.key_sha256, issuer.review_fingerprint, issuer.company_id)).fetchall()
                if len(rows) != 1:
                    raise Refusal("owner_ledger_unavailable", "使用台帳の登録と起動時のpinが違います")
        except sqlite3.Error:
            raise Refusal("owner_ledger_unavailable", "登録済みの使用台帳を確認できません") from None
        self._expected_exists = True

    def get(self, operation_id: str):
        if not self.path.exists():
            if self._expected_exists:
                raise Refusal("owner_ledger_unavailable", "本人決定の使用記録が失われています")
            return None
        try:
            with closing(self._connect()) as db, db:
                row = db.execute("SELECT * FROM decisions WHERE operation_id=?", (operation_id,)).fetchone()
                return dict(row) if row else None
        except sqlite3.Error:
            raise Refusal("owner_ledger_unavailable", "本人決定の使用記録を確認できません") from None

    def claim(self, record, authorization):
        if not self.path.is_file():
            raise Refusal("owner_ledger_unavailable", "本人決定の使用記録が失われています")
        payload = json.loads(authorization["approval_proof"]["receipt"]["payload"])
        try:
            with closing(self._connect()) as db, db:
                scope = db.execute("SELECT 1 FROM enrollment WHERE review_fingerprint=? AND "
                                   "company_id=? LIMIT 1", (payload["fingerprint"], payload["company_id"])).fetchone()
                if not scope:
                    raise Refusal("owner_ledger_unavailable", "登録した本人決定の対象が違います")
                db.execute("INSERT INTO decisions VALUES (?,?,?,?,?)", (
                    payload["decision_id"], record.request_id, record.request_hash,
                    payload["fingerprint"], json.dumps(record.public(), ensure_ascii=False)))
            self._expected_exists = True
            return payload["decision_id"]
        except sqlite3.IntegrityError:
            raise Refusal("owner_receipt_consumed", "この本人決定は受領済みです。別の実行は始めません") from None
        except sqlite3.Error:
            raise Refusal("owner_ledger_unavailable", "本人決定の使用を永続記録できません") from None

    def check(self, record):
        row = self.get(record.request_id)
        if (not row or row["decision_id"] != record.owner_decision_id
                or row["request_hash"] != record.request_hash):
            raise Refusal("owner_ledger_unavailable", "依頼と本人決定の使用記録が一致しません")
        return row

    def update(self, record):
        self.check(record)
        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT public_json FROM decisions WHERE operation_id=?", (record.request_id,)).fetchone()
                old = json.loads(row["public_json"])
                # Restoring an old accepted queue JSON cannot rewind a consumed
                # execution. The independent ledger only moves forward.
                if (old["status"] in {"succeeded", "failed", "manual_required", "outcome_unknown"}
                        or record.status == "accepted"
                        or (record.status == "validating" and old["status"] != "accepted")
                        or (record.status == "publishing" and old["status"] != "validating")):
                    raise Refusal("owner_receipt_consumed", "本人決定の実行記録を巻き戻せません")
                db.execute("UPDATE decisions SET public_json=? WHERE operation_id=?", (
                    json.dumps(record.public(), ensure_ascii=False), record.request_id))
        except sqlite3.Error:
            raise Refusal("owner_ledger_unavailable", "本人決定の結果を永続記録できません") from None
