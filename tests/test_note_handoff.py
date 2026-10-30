import json

import pytest

from r10 import article
from r10.note_handoff import prepare, sha


def corpus(tmp_path, *, status="saved"):
    note = tmp_path / "note"
    note.mkdir()
    slug = "manhole-round"
    title = "マンホールの蓋は、なぜ丸い？"
    body = "本文です。\n\n## 出どころ\n\n- [公式](https://example.com/official)\n"
    (note / (slug + ".md")).write_text(body, encoding="utf-8")
    (note / (slug + ".expected.txt")).write_text(article.expected(body), encoding="utf-8")
    data = {"articles-100.json": [{"slug": slug, "title": title}],
            "progress-100.json": [{"slug": slug, "title": title, "status": status,
                                   "draft_url": "https://editor.note.com/notes/n5a679c2af292/edit/"}],
            "markers-100.json": {slug: {"title_marker": "マンホール", "body_marker": "本文です"}}}
    for name, value in data.items():
        (note / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    evidence = tmp_path / "legacy.md"
    evidence.write_text("Old approval evidence; not a Sites approval.", encoding="utf-8")
    sources = {slug: [{"title": "公式", "url": "https://example.com/official", "retrieved_at": "2026-10-28"}]}
    return note, evidence, sources


def test_handoff_binds_existing_body_and_evidence_without_changing_source(tmp_path):
    note, evidence, sources = corpus(tmp_path)
    before = {p.name: p.read_bytes() for p in note.iterdir()}
    result = prepare(note, evidence, sources=sources)
    proposal, = result["proposals"]
    assert not result["approval_granted"] and not result["publication_attempted"]
    assert proposal["draft_sha256"] == sha(note / "manhole-round.md")
    assert proposal["legacy_evidence"]["sha256"] == sha(evidence)
    assert before == {p.name: p.read_bytes() for p in note.iterdir()}


def test_a_published_article_is_never_exported(tmp_path):
    note, evidence, sources = corpus(tmp_path, status="published")
    result = prepare(note, evidence, sources=sources)
    assert result["published_skipped"] == ["manhole-round"]
    assert not result["proposals"]


def test_a_body_mismatch_is_not_granted_a_legacy_exception(tmp_path):
    note, evidence, sources = corpus(tmp_path)
    (note / "manhole-round.md").write_text("変更された本文", encoding="utf-8")
    result = prepare(note, evidence, sources=sources)
    assert not result["proposals"]
    assert result["blocked"][0]["reason"] == "expected_body_mismatch"


def test_a_stopped_draft_requires_a_same_tab_reference(tmp_path):
    note, evidence, sources = corpus(tmp_path, status="stopped")
    result = prepare(note, evidence, sources=sources)
    assert not result["proposals"]
    assert result["blocked"][0]["reason"] == "stopped_draft_requires_same_tab_selection"


def test_no_source_dates_or_evidence_are_invented(tmp_path):
    note, evidence, sources = corpus(tmp_path)
    assert not prepare(note, evidence, sources={})["proposals"]
    sources["manhole-round"][0].pop("retrieved_at")
    assert not prepare(note, evidence, sources=sources)["proposals"]
    with pytest.raises(FileNotFoundError):
        prepare(note, tmp_path / "missing.md", sources=sources)


def test_duplicate_article_ids_fail_before_creating_any_proposals(tmp_path):
    note, evidence, sources = corpus(tmp_path)
    path = note / "articles-100.json"
    values = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(values + values), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        prepare(note, evidence, sources=sources)
