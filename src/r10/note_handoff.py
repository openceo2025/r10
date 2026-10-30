"""Prepare unapproved Publisher handoffs from an explicit legacy note directory.

This module only reads local source files. It never registers, approves, posts,
or changes the legacy progress. Source retrieval dates must be supplied from
actual verification; the exporter never makes them up.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from r10 import article
from r10.publisher.existing_note import check as check_reference, check_resume

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def source_file(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f"Source file missing or outside its declared directory: {name}")
    return path


def indexed(items: Any, label: str) -> dict[str, dict]:
    if not isinstance(items, list):
        raise ValueError(f"{label} is not a list")
    out = {}
    for item in items:
        slug = item.get("slug") if isinstance(item, dict) else None
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or slug in out:
            raise ValueError(f"{label} contains an invalid or duplicate slug")
        out[slug] = item
    return out


def prepare(note: Path, evidence: Path, *, sources: dict[str, list],
            resumes: dict[str, dict] | None = None) -> dict:
    index = indexed(read(source_file(note, "articles-100.json")), "articles")
    progress = indexed(read(source_file(note, "progress-100.json")), "progress")
    markers = read(source_file(note, "markers-100.json"))
    if set(index) != set(progress):
        raise ValueError("Article index and progress do not name the same articles")
    seen = set()
    for item in progress.values():
        url = item.get("draft_url")
        if not isinstance(url, str) or url in seen:
            raise ValueError("Missing or duplicate draft URL")
        seen.add(url)
    evidence = evidence.resolve(strict=True)
    proof = {"path": str(evidence), "sha256": sha(evidence), "kind": "legacy_owner_approval"}
    result = {"schema_version": "r10.note_handoff_audit.v1", "proposals": [],
              "blocked": [], "published_skipped": [], "content_matched": [],
              "runtime_manifest": {"schema_version": "r10.note_resume.v1", "drafts": {}},
              "approval_granted": False, "publication_attempted": False}
    order = sorted(index, key=lambda s: (0 if s == "manhole-round" else
                                         1 if s == "ambulance-mirror-text" else 2))
    for slug in order:
        item = progress[slug]
        if item.get("status") == "published":
            result["published_skipped"].append(slug)
            continue
        try:
            if item.get("status") not in ("saved", "stopped") or item.get("article_url") or item.get("published_at"):
                raise ValueError("publication_state_requires_reconciliation")
            title = index[slug]["title"]
            if title != item.get("title"):
                raise ValueError("title_mismatch")
            body_file = source_file(note, slug + ".md")
            expected_file = source_file(note, slug + ".expected.txt")
            body = body_file.read_text(encoding="utf-8-sig")
            if article.expected(body) != expected_file.read_text(encoding="utf-8-sig").rstrip("\r\n"):
                raise ValueError("expected_body_mismatch")
            if article.problems(body):
                raise ValueError("unsupported_body")
            match = re.fullmatch(r"https://editor\.note\.com/notes/(n[0-9a-f]{12})/edit/", item["draft_url"])
            if not match:
                raise ValueError("invalid_edit_url")
            marker = markers.get(slug) or {}
            ref = {"note_key": match[1], "edit_url": item["draft_url"],
                   "title_marker": marker.get("title_marker"), "body_marker": marker.get("body_marker")}
            check_reference(ref)
            result["content_matched"].append(slug)
            runtime = {"edit_url": ref["edit_url"], "state": item["status"],
                       "expected_sha256": hashlib.sha256(article.expected(body).encode("utf-8")).hexdigest()}
            result["runtime_manifest"]["drafts"][ref["note_key"]] = runtime
            if slug in (resumes or {}):
                runtime["resume"] = check_resume(resumes[slug], ref["edit_url"])
            if item["status"] == "stopped" and "resume" not in runtime:
                raise ValueError("stopped_draft_requires_same_tab_selection")
            refs = sources.get(slug)
            if refs is None:
                raise ValueError("source_verification_metadata_missing")
            links = set(re.findall(r"\[[^\]]+\]\((https?://[^)\s]+)\)", body))
            if {s.get("url") for s in refs} != links:
                raise ValueError("source_links_mismatch")
            for source in refs:
                if not source.get("title") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", source.get("retrieved_at", "")):
                    raise ValueError("source_verification_metadata_invalid")
            result["proposals"].append({
                "schema_version": "openceo.handoff_proposal.v1", "account": "nicchi", "destination": "note",
                "slug": slug, "title": title, "body_path": str(body_file), "draft_sha256": sha(body_file),
                "sources": refs, "existing_draft": {"platform": "note", **ref},
                "legacy_evidence": proof, "proposer": "ツムギ"})
        except (ValueError, OSError, KeyError) as error:
            result["blocked"].append({"slug": slug, "reason": str(error)})
    return result
