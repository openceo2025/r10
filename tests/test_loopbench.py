"""2026-10-06、自己申告・台本・正解状態を混ぜないための試験（D-078）。"""

import json
import math
from types import SimpleNamespace

import pytest

from r10.judge.backend import Ask, Scripted
from r10.loadsets import find
from r10.loop.agent import Done
from r10.loopbench import BoundedHands, BenchWindow, TraceBackend, evaluate, memory_digest, run_case, teach, validate_resume, write_compare, write_report
from r10.loopbench_app import CASES, Sandbox


def click(app, name):
    a, b, c, d = app.controls()[name]
    app.click((a + c) // 2, (b + d) // 2)


def test_wrong_input_does_not_advance_the_screen():
    app = Sandbox(CASES[0])
    app.click(1000, 600)
    assert app.page == "勤務表" and not app.achieved()
    click(app, "day:10/1")
    assert app.page == "勤務詳細" and not app.achieved()


def test_a_reordered_row_is_scored_by_identity_not_old_coordinates():
    normal, changed = Sandbox(CASES[0]), Sandbox(CASES[0], variant=True)
    b = normal.controls()["day:10/2"]
    changed.click((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    assert not changed.achieved()
    click(changed, "day:10/2")
    assert changed.achieved()


def test_search_requires_scroll_before_the_target_is_available():
    app = Sandbox(CASES[1])
    assert "file:請求書_2026_09" not in app.controls()
    app.scroll("down", 6, at=(500, 300))
    click(app, "file:請求書_2026_09")
    assert app.achieved()


def test_saving_alone_is_not_the_complete_draft_task():
    app = Sandbox(CASES[2])
    app.type_text("meeting 10/6")
    assert app.value == ""
    click(app, "input")
    app.type_text("meeting 10/6")
    click(app, "save")
    assert not app.achieved()
    click(app, "back")
    click(app, "draft")
    assert app.achieved()


def test_a_false_done_is_not_counted_as_success():
    app = Sandbox(CASES[0])
    done = Done("done", "済んだ", 4, "id", [])
    window = BenchWindow(100)
    row = evaluate(done, app, window, [("click", (1, 2), {})], 1.5, False)
    assert row["status"] == "false_done"
    assert row["decision_iterations"] == 4 and row["actual_actions"] == 1
    assert row["human_interventions"] == 0


def test_benchmark_delivers_public_correction_once_after_actual_input(tmp_path):
    backend = Scripted(words=[json.dumps({"do": "click", "target": "(880, 206)"}),
                              json.dumps({"do": "ask", "question": "確認します"})])
    text = "10/3に変更"
    row = run_case(CASES[0], backend, find("qwen36-35b-fast"), tmp_path / "correction",
                   interventions=[{"after_actions": 1, "text": text}])
    assert row["actual_actions"] == 1
    assert row["injected_remarks"] == [text] and row["simulated_interventions"] == 1
    assert row["human_interventions"] == 0
    assert text in row["effective_request"]
    calls = [ask.text for ask in backend.asked]
    assert text not in calls[0] and any(text in prompt for prompt in calls[1:])


def test_benchmark_can_compare_an_explicit_agent_factory(tmp_path):
    from r10.loop.agent import Agent
    used = []
    def factory(**kwargs):
        used.append(kwargs)
        return Agent(**kwargs)
    row = run_case(CASES[0], Scripted(words=['{"do":"ask","question":"教えて"}']),
                   find("qwen36-35b-fast"), tmp_path / "factory", agent_factory=factory,
                   interventions=[{"after_actions": 1, "text": "まだ届かない"}])
    assert len(used) == 1 and row["agent_policy"] == "factory"
    assert row["injected_remarks"] == []


def test_timeout_and_unanswered_consultation_are_preserved():
    clock = [0.0]
    window = BenchWindow(10, clock=lambda: clock[0])
    assert window.ask("どこ？") is None
    assert not window.confirm("取り消せない操作です。送信？")
    assert not window.confirm("この場所？")
    assert window.needs_human and window.confirms[-1]["answer"] is None
    clock[0] = 11
    assert window.stopped()
    row = evaluate(Done("stopped", "停止", 2, "id", []), Sandbox(CASES[0]), window, [], 11, False)
    assert row["status"] == "timeout"
    assert row["correction_requests"] == 2 and row["approval_requests"] == 1
    assert row["human_wait_seconds"] == 0


def test_trace_keeps_token_probabilities_without_renormalising(tmp_path):
    backend = SimpleNamespace(score=lambda ask, labels: {"A": math.log(.6), "B": math.log(.2)})
    traced = TraceBackend(backend, tmp_path)
    traced.score(Ask("［選択肢］\nA: はい\nB: いいえ"), ["A", "B"])
    row = traced.calls[0]
    assert row["choice"] == "はい"
    assert sum(row["token_probabilities"].values()) == pytest.approx(.8)
    assert row["margin"] == pytest.approx(math.log(3))
    assert json.loads((tmp_path / "calls.jsonl").read_text(encoding="utf-8"))["options"]["B"] == "いいえ"


def test_failed_model_call_is_kept_and_propagated(tmp_path):
    def fail(*_args, **_kwargs):
        raise RuntimeError("通信失敗")
    traced = TraceBackend(SimpleNamespace(say=fail), tmp_path)
    with pytest.raises(RuntimeError, match="通信失敗"):
        traced.say(Ask("次は？"))
    assert "error" in traced.calls[0] and "result" not in traced.calls[0]


def test_the_real_agent_is_used_and_original_memory_is_not_written(tmp_path):
    # 先に押した場所を人が教えていても、旧座標を試験側が正解に変えない。
    backend = Scripted(words=[json.dumps({"do": "click", "was": "はじめの一手", "think": "開く",
                                          "target": "(880, 206)"}, ensure_ascii=False),
                              json.dumps({"do": "done", "was": "うまくいった", "think": "済んだ"})])
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "marker.txt").write_text("元の記憶", encoding="utf-8")
    before = set(seed.iterdir())
    row = run_case(CASES[0], backend, find("qwen36-35b-fast"), tmp_path / "trial", memory_seed=seed)
    assert set(seed.iterdir()) == before
    assert row["mode"] == "model-copy"
    assert row["achieved"] and row["completed"] and row["actual_actions"] == 1
    assert (tmp_path / "trial" / "memory" / "marker.txt").read_text(encoding="utf-8") == "元の記憶"
    write_report(tmp_path)
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["n"] == 1


def test_simulated_teaching_uses_the_existing_memory_and_keeps_its_source(tmp_path):
    from r10.loop.memory import Memory
    seed = teach("row", tmp_path / "teaching")
    entries = Memory(seed).taught()
    assert len(entries) == 1 and entries[0]["point"] == [880, 206]
    assert json.loads((seed / "teaching.json").read_text(encoding="utf-8"))["source"] == "simulated"
    assert Memory(seed).spots_for(entries[0]["target"])


def test_desktop_input_cannot_leave_the_test_copy():
    from r10.input import Hands, InputError
    real = Hands(dry=True)
    hands = BoundedHands(real, (200, 100), (1120, 700))
    with pytest.raises(InputError):
        hands.click(10, 10)
    with pytest.raises(InputError):
        hands.scroll("down", 3, at=(1500, 500))
    with pytest.raises(InputError):
        hands.key("alt+tab")
    assert not real.actions
    hands.click(400, 200)
    hands.key("ctrl+a")
    assert len(real.actions) == 2


def test_resume_does_not_mix_a_changed_brain_or_memory_condition():
    names = ("loop/agent.py", "loop/brain.py", "loop/pointer.py", "loadsets.py", "loopbench_app.py")
    old = {"source_sha256": dict.fromkeys(names, "same"), "memory_seed": None}
    new = {**old, "source_sha256": {**old["source_sha256"], "loop/brain.py": "changed"}}
    with pytest.raises(ValueError, match="brain.py"):
        validate_resume(old, new)
    with pytest.raises(ValueError, match="memory_seed"):
        validate_resume(old, {**old, "memory_seed": "taught"})
    with pytest.raises(ValueError, match="memory_seed_sha256"):
        validate_resume({**old, "memory_seed": "same-folder", "memory_seed_sha256": "before"},
                        {**old, "memory_seed": "same-folder", "memory_seed_sha256": "changed"})
    validate_resume(old, {**old, "source_sha256": {**old["source_sha256"], "loopbench.py": "extra metadata"}})


def test_reaching_the_goal_before_stopping_is_not_a_completed_run():
    app = Sandbox(CASES[0])
    click(app, "day:10/2")
    row = evaluate(Done("stopped", "停止", 1, "id", []), app, BenchWindow(100), [], 2, False)
    assert row["achieved"] and not row["completed"] and not row["claimed_done"]


def test_desktop_setup_failure_remains_a_measurement_error(tmp_path, monkeypatch):
    def cannot_activate(_sandbox):
        raise RuntimeError("前面に出せない")
    monkeypatch.setattr("r10.loopbench.DesktopApp", cannot_activate)
    row = run_case(CASES[0], Scripted(), find("qwen36-35b-fast"),
                   tmp_path / "failed-desktop", desktop=True)
    assert row["status"] == "error" and row["actual_actions"] == 0
    assert "前面に出せない" in row["measurement_error"]
    assert json.loads((tmp_path / "failed-desktop/result.json").read_text(encoding="utf-8"))["status"] == "error"


def test_comparison_finds_nested_runs_and_shows_unexecuted_trials(tmp_path):
    folder = tmp_path / "paired" / "candidate"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"label": "候補", "cases": ["row"],
        "repeats": 3, "mode": "model-copy", "variant": False, "memory_seed": None}), encoding="utf-8")
    trial = folder / "01-row"
    trial.mkdir()
    row = evaluate(Done("done", "済んだ", 1, "id", []), Sandbox(CASES[0]), BenchWindow(100), [], 3, False)
    row.update(case="row", mode="model-copy")
    (trial / "result.json").write_text(json.dumps(row), encoding="utf-8")
    content = write_compare(tmp_path).read_text(encoding="utf-8")
    assert 'href="paired/candidate/report.html"' in content
    assert "1/3" in content and "0/1" in content


def test_cli_reports_an_invalid_measurement_without_creating_files(tmp_path, capsys):
    from r10.cli import main
    absent = tmp_path / "absent"
    assert main(["loopbench", "report", "--output", str(absent)]) == 1
    assert not absent.exists()
    assert "比較する測定フォルダがありません" in capsys.readouterr().err


def test_memory_digest_detects_a_changed_taught_picture(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    seen = seed / "seen"
    seen.mkdir()
    image = seen / "target.png"
    image.write_bytes(b"before")
    first = memory_digest(seed)
    assert first == memory_digest(seed)
    image.write_bytes(b"after")
    assert first != memory_digest(seed)


def test_startup_failure_is_recorded_without_hiding_missing_trials(tmp_path, monkeypatch):
    from r10.judge.backend import JudgeUnavailable
    from r10.loopbench import measure
    stopped = []
    def fail(**_kwargs):
        raise JudgeUnavailable("モデルを起こせない")
    server = SimpleNamespace(port=lambda: 8098, command=lambda *_: ["llama-server"],
                             ensure=fail, stop=lambda: stopped.append(True))
    loadset = SimpleNamespace(backend="llama", resolve=lambda: SimpleNamespace(path="model.gguf"),
                              server=lambda *_: server, as_json=lambda: {"id": "test"})
    monkeypatch.setattr("r10.loadsets.find", lambda *_: loadset)
    monkeypatch.setattr("r10.judge.server.listener", lambda *_: (False, None))
    monkeypatch.setattr("r10.judge.server.find_exe", lambda: "llama-server")
    monkeypatch.setattr("r10.loopbench.resources", lambda *_: {})
    folder = tmp_path / "failed-start"
    args = SimpleNamespace(case="row", repeats=3, loadset="test", workspace=str(tmp_path),
                           output=str(folder), label="起動失敗", resume=False, memory_seed=None,
                           url="http://127.0.0.1:8098", desktop=False, variant=False)
    with pytest.raises(JudgeUnavailable, match="モデルを起こせない"):
        measure(args)
    assert stopped == [True]
    assert "モデルを起こせない" in json.loads((folder / "run.json").read_text(encoding="utf-8"))["run_error"]
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert summary["n"] == 0 and summary["planned"] == 3
