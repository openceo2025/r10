"""Strict, fingerprinted reference to an existing note draft. No desktop I/O."""
from __future__ import annotations

import re
import hashlib
import json
from pathlib import Path
from typing import Any

from r10.publisher.protocol import Refusal

MODE = "publish_existing_draft"
SETTINGS_URL = "https://note.com/settings/account"
KEY = re.compile(r"n[0-9a-f]{12}\Z")


def check(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {
            "note_key", "edit_url", "title_marker", "body_marker"}:
        raise Refusal("invalid_existing_draft", "既存下書きの参照の形が違います")
    key = value.get("note_key")
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise Refusal("invalid_existing_draft", "既存下書きの記事キーが違います")
    url = f"https://editor.note.com/notes/{key}/edit/"
    if value.get("edit_url") != url:
        raise Refusal("invalid_existing_draft", "編集URLと記事キーが一致しません")
    for field in ("title_marker", "body_marker"):
        text = value.get(field)
        if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 80
                or any(ord(c) < 32 for c in text) or "${" in text):
            raise Refusal("invalid_existing_draft", f"{field} がありません、または不正です")
    return value


def check_resume(resume: Any, edit_url: str) -> dict:
    if not isinstance(resume, dict) or set(resume) != {"window_title", "current_url"}:
        raise Refusal("invalid_resume_manifest", "再開する窓と現在URLが要ります")
    title = resume["window_title"]
    if (not isinstance(title, str) or not title.strip() or len(title) > 240
            or not title.endswith(" - Google Chrome") or "note" not in title
            or any(ord(c) < 32 for c in title) or "${" in title):
        raise Refusal("invalid_resume_manifest", "再開するChromeの窓の題名が不正です")
    if resume["current_url"] not in (edit_url, SETTINGS_URL):
        raise Refusal("invalid_resume_manifest", "再開元は同じ記事かアカウント設定に限ります")
    return resume


def manifest_path(root: Path) -> Path:
    return root / "runs" / "note-resume-manifest.json"


def runtime_resume(root: Path, reference: dict, text: str) -> dict:
    """Local execution state never changes the approved body or draft reference."""
    from r10 import article

    try:
        manifest = json.loads(manifest_path(root).read_text(encoding="utf-8"))
        if manifest["schema_version"] != "r10.note_resume.v1":
            raise ValueError("version")
        entry = manifest["drafts"][reference["note_key"]]
        expected_sha = hashlib.sha256(article.expected(text).encode("utf-8")).hexdigest()
        if entry["edit_url"] != reference["edit_url"] or entry["expected_sha256"] != expected_sha:
            raise ValueError("reference/body")
        if entry["state"] == "published":
            raise Refusal("invalid_resume_manifest", "この下書きは公開済みと記録されています。もう一度は公開しません")
        if entry["state"] == "stopped":
            resume = check_resume(entry.get("resume"), reference["edit_url"])
            # Only a tab left on this draft's own editor is worth reusing. A
            # run that stopped earlier (on the account settings page) left a
            # window that may since show any page; reusing it stopped the
            # 2026-10-30 run with wrong_window. Take the normal route instead:
            # the registered profile, opened once.
            return resume if resume["current_url"] == reference["edit_url"] else {}
        if entry["state"] == "saved" and not entry.get("resume"):
            return {}
        raise ValueError("state")
    except (OSError, ValueError, TypeError, KeyError):
        raise Refusal("invalid_resume_manifest", "同じ記事と本文の再開情報を確認できません。新しいタブは開きません") from None


def mark_published(root: Path, reference: dict) -> bool:
    """Record a verified publication so the draft is never resumed or published again.

    Only the one entry changes: its state becomes ``published`` and its resume
    window is dropped. The file is replaced whole, never left half written.
    Returns False when there is no matching entry to update.
    """
    import os
    import tempfile

    path = manifest_path(root)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        entry = manifest["drafts"][reference["note_key"]]
        if manifest["schema_version"] != "r10.note_resume.v1" or entry["edit_url"] != reference["edit_url"]:
            return False
    except (OSError, ValueError, TypeError, KeyError):
        return False
    entry["state"] = "published"
    entry.pop("resume", None)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return True
