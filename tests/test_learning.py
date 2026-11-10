import json
import importlib.util
from pathlib import Path

import pytest

from r10.judge.backend import Scripted
from r10.loop.dream import dream, rollback_dream
from r10.loop.learning import retrieve, unread_records
from r10.loop.memory import Memory, Tree, Node


def test_batches_keep_oldest_records_and_same_timestamp(tmp_path, monkeypatch):
    import r10.loop.dream as module
    monkeypatch.setattr(module, "JOURNAL_BUDGET", 95)
    memory = Memory(tmp_path)
    for n in range(6):
        memory.write("note", text=f"record-{n}" + "x" * 25)
    seen = []
    while unread_records(memory):
        backend = Scripted(words=['{"ops":[]}'])
        got = dream(memory, backend)
        assert got.promoted and got.read
        seen.append(backend.asked[0].text)
    assert all(any(f"record-{n}" in text for text in seen) for n in range(6))
    memory.write("note", text="same second, later physical line")
    assert len(unread_records(memory)) == 1


def test_invalid_response_and_oversize_do_not_advance(tmp_path, monkeypatch):
    memory = Memory(tmp_path)
    memory.write("note", text="keep me")
    got = dream(memory, Scripted(words=['broken']))
    assert got.skipped and not memory.state().get("dream_cursor")
    assert len(unread_records(memory)) == 1
    import r10.loop.dream as module
    monkeypatch.setattr(module, "JOURNAL_BUDGET", 2)
    backend = Scripted(words=[])
    got = dream(memory, backend)
    assert got.unread == 1 and not backend.asked


def test_invalid_operation_is_candidate_not_partial_promotion(tmp_path):
    memory = Memory(tmp_path)
    memory.write("note", text="source")
    got = dream(memory, Scripted(words=[json.dumps({"ops": [
        {"op": "add", "parent": "root", "title": "new"},
        {"op": "move", "id": "missing", "parent": "root"}]})]))
    assert not got.promoted and got.candidate and got.skipped
    assert not memory.tree().root.children
    assert len(unread_records(memory)) == 1


def test_provenance_rollback_and_cursor_survive_restart(tmp_path):
    memory = Memory(tmp_path)
    memory.save_tree(Tree(Node("root", "root", notes=["original"])))
    memory.write("note", text="source")
    got = dream(memory, Scripted(words=['{"ops":[{"op":"note","id":"root","text":"candidate"}]}']))
    assert got.promoted
    record = json.loads((tmp_path / "dream-candidates" / (got.candidate + ".json")).read_text(encoding="utf-8"))
    assert record["sources"] and record["verified_execution"] is False
    rollback_dream(Memory(tmp_path), got.candidate)
    assert memory.tree().root.notes == ["original"]
    assert unread_records(memory) == []
    with pytest.raises(ValueError):
        rollback_dream(memory, got.candidate)


def test_missing_cursor_and_concurrent_dream_fail_closed(tmp_path):
    memory = Memory(tmp_path)
    memory.set_state(dream_cursor="deleted")
    assert dream(memory, Scripted(words=[])).skipped
    (tmp_path / "dream.lock").write_text("another process")
    assert dream(memory, Scripted(words=[])).skipped


def test_retrieval_budget_includes_source_and_ancestors():
    tree = Tree(Node("root", "root", notes=["global rule"], children=[
        Node("a", "勤怠", children=[Node("b", "日次計算", notes=["not monthly"])]),
        Node("x", "unrelated", notes=["secret irrelevant payload"])]))
    text = retrieve(tree, "勤怠をつけて", budget=500)
    assert "[b]" in text and "not monthly" in text and "global rule" in text
    assert "secret irrelevant payload" not in text and len(text) <= 500


def test_mcp_tools_are_read_only_and_do_not_create_memory(tmp_path):
    path = Path(__file__).parents[1] / "tools" / "r10_memory_mcp.py"
    spec = importlib.util.spec_from_file_location("memory_mcp", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    memory = Memory(tmp_path / "not_created")
    assert module.call(memory, "r10_memory_status", {})["can_execute"] is False
    assert module.call(memory, "r10_memory_search", {"query": "work"})["can_execute"] is False
    with pytest.raises(ValueError):
        module.call(memory, "execute", {})
    assert not memory.folder.exists()


def test_unknown_journal_kinds_are_actually_shown_before_cursor_advances(tmp_path):
    memory = Memory(tmp_path)
    memory.write("future_kind", outcome="do not silently lose this record")
    backend = Scripted(words=['{"ops":[]}'])
    got = dream(memory, backend)
    assert got.promoted and got.read == 1
    assert "do not silently lose this record" in backend.asked[0].text


@pytest.mark.parametrize("operation", [
    {"op": "note", "text": "missing id"},
    {"op": "how", "id": "root", "steps": "not a list"},
    {"op": "add", "title": "missing parent"},
])
def test_malformed_operation_shapes_do_not_change_knowledge_or_cursor(tmp_path, operation):
    memory = Memory(tmp_path)
    memory.write("note", text="source")
    got = dream(memory, Scripted(words=[json.dumps({"ops": [operation]})]))
    assert not got.promoted and not memory.state().get("dream_cursor")


def test_compact_decision_context_is_default_with_explicit_legacy_override(tmp_path, monkeypatch):
    from test_loop import agent, say
    monkeypatch.setenv("R10_COMPACT_MEMORY", "0")
    classic, _, _ = agent(tmp_path / "classic", [say(was="はじめの一手", do="done", report="done")])
    assert classic.compact_memory is False
    monkeypatch.delenv("R10_COMPACT_MEMORY", raising=False)
    compact, backend, memory = agent(tmp_path / "compact", [say(was="はじめの一手", do="done", report="done")])
    tree = memory.tree()
    tree.root.children.append(Node("wanted", "勤怠", notes=["reference procedure"]))
    tree.root.children.append(Node("other", "unrelated", notes=["do not include unrelated content"]))
    memory.save_tree(tree)
    compact.run("勤怠をつけて")
    assert compact.compact_memory is True
    assert '"schema_version": 1' in backend.asked[0].text
    assert "reference procedure" in backend.asked[0].text
    assert "do not include unrelated content" not in backend.asked[0].text


def test_checkpoint_preserves_a_late_correction_in_a_long_request():
    from r10.loop.learning import compact_state
    goal = "initial request " * 200 + "終わりの訂正は必ず保持する"
    state = json.loads(compact_state(goal, 9, ["old"] * 8, "screen.png", 4))
    assert state["goal"] == goal
    assert state["request_revision"] == 9 and len(state["recent"]) == 5


def test_retrieval_keeps_complete_root_rules_or_explicitly_refuses_the_budget():
    from r10.loop.learning import RetrievalBudgetExceeded
    tree = Tree(Node("root", "rules", notes=["x" * 650, "late global correction"],
                     how=["root procedure must also remain"]))
    text = retrieve(tree, "anything", budget=1000)
    assert "late global correction" in text and "root procedure must also remain" in text
    assert len(text) <= 1000
    with pytest.raises(RetrievalBudgetExceeded):
        retrieve(tree, "anything", budget=500)


def test_oversized_root_rules_fall_back_to_classic_context_with_a_record(tmp_path, monkeypatch):
    from test_loop import agent, say
    monkeypatch.setenv("R10_COMPACT_MEMORY", "1")
    runner, backend, memory = agent(tmp_path, [say(was="はじめの一手", do="done", report="done")])
    memory.save_tree(Tree(Node("root", "rules", notes=["x" * 3100, "late root correction"])))
    runner.run("short request")
    assert "late root correction" in backend.asked[0].text
    assert any(record.get("kind") == "compact_context_fallback" for record in unread_records(memory))
