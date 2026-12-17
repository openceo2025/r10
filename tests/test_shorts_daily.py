"""にっち Shorts 3本ルーチンの道具（選択・生成・投稿）— ネットワーク/GPU/実投稿なし。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
JST = timezone(timedelta(hours=9))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pick_shorts = _load("pick_shorts", "pick_shorts.py")
run_shorts_selection = _load("run_shorts_selection", "run_shorts_selection.py")
upload_shorts_next = _load("upload_shorts_next", "upload_shorts_next.py")


# --------------------------------------------------------------------------- #
# pick_shorts: Publisher DB の照合と順位


def _make_day(tmp_path: Path, count: int = 16):
    day = "20261128"
    requests = tmp_path / "requests"
    db = tmp_path / "publisher.sqlite3"
    connection = sqlite3.connect(db)
    connection.execute(
        "CREATE TABLE publications (request_id TEXT, destination TEXT, revision INTEGER,"
        " draft_sha256 TEXT, state TEXT, result_json TEXT, account TEXT)"
    )
    articles = []
    for index in range(count):
        slot = "1300" if index % 2 == 0 else "1900"
        request_id = f"{day}-{slot}-nicchi-sample{index:02d}-note"
        folder = requests / request_id
        folder.mkdir(parents=True)
        draft = folder / "note-r1.md"
        draft.write_text(
            "---\n"
            f"request_id: {request_id}\n"
            f"title: ためしの記事 {index}\n"
            "---\n"
            "本文\n",
            encoding="utf-8",
        )
        digest = hashlib.sha256(draft.read_bytes()).hexdigest()
        url = f"https://note.com/joyous_fennel522/n/n{index:03d}"
        connection.execute(
            "INSERT INTO publications VALUES (?, ?, ?, ?, ?, ?, ?)",
            (request_id, "note", 1, digest, "succeeded",
             json.dumps({"status": "succeeded", "url": url}), "nicchi"),
        )
        articles.append({"request_id": request_id, "impressions": None,
                         "page_views": None, "likes": None})
    connection.commit()
    connection.close()
    return db, requests, articles


def _write_observation(tmp_path: Path, articles: list[dict], day: str = "2026-11-28") -> Path:
    path = tmp_path / "observation.json"
    path.write_text(
        json.dumps({"date": day, "source": "note_dashboard", "read_by": "リク",
                    "articles": articles}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_pick_shorts_orders_by_impressions_then_page_views(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    # 7位: 12/3、5番: 12/0、9番: 11/9。同数の 1 番と 2 番はページビューで決める。
    articles[7].update(impressions=12, page_views=3)
    articles[5].update(impressions=12, page_views=0)
    articles[9].update(impressions=11, page_views=9)
    articles[1].update(impressions=4, page_views=1)
    articles[2].update(impressions=4, page_views=2)
    observation = _write_observation(tmp_path, articles)

    selection = pick_shorts.build_selection(
        "20261128", observation, db_path=db, requests_root=requests,
        created_at="2026-11-29T21:05:00+09:00",
    )

    assert selection["schema"] == "nicchi-shorts-selection/v1"
    assert selection["date"] == "20261128"
    assert [item["request_id"] for item in selection["articles"]] == [
        articles[7]["request_id"], articles[5]["request_id"], articles[9]["request_id"],
    ]
    assert [item["rank"] for item in selection["articles"]] == [1, 2, 3]
    assert selection["articles"][0]["title"] == "ためしの記事 7"
    assert selection["articles"][0]["url"].endswith("n007")
    assert selection["articles"][0]["article_path"].endswith("note-r1.md")


def test_pick_shorts_breaks_a_full_tie_with_the_newer_request_id(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    # 同じ数字なら request_id の新しい順（1900 の枠が 1300 より新しい）
    articles[0].update(impressions=5, page_views=1)   # 1300
    articles[1].update(impressions=5, page_views=1)   # 1900
    articles[2].update(impressions=5, page_views=1)   # 1300
    observation = _write_observation(tmp_path, articles)
    selection = pick_shorts.build_selection(
        "2026-11-28", observation, db_path=db, requests_root=requests)
    assert [item["request_id"] for item in selection["articles"]] == [
        articles[1]["request_id"], articles[2]["request_id"], articles[0]["request_id"],
    ]


def test_pick_shorts_does_not_use_null_impressions(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    articles[0].update(impressions=3)
    articles[1].update(impressions=2)
    articles[2].update(impressions=1)
    articles[3].update(impressions=None)
    observation = _write_observation(tmp_path, articles)
    selection = pick_shorts.build_selection(
        "2026-11-28", observation, db_path=db, requests_root=requests)
    assert [item["request_id"] for item in selection["articles"]] == [
        articles[0]["request_id"], articles[1]["request_id"], articles[2]["request_id"],
    ]


def test_pick_shorts_stops_with_fewer_than_three_numbers(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    articles[0].update(impressions=3)
    articles[1].update(impressions=2)
    observation = _write_observation(tmp_path, articles)
    with pytest.raises(pick_shorts.SelectionError) as caught:
        pick_shorts.build_selection(
            "2026-11-28", observation, db_path=db, requests_root=requests)
    assert caught.value.code == "not_enough_ranked"


def test_pick_shorts_stops_when_the_draft_changed(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    articles[0].update(impressions=3)
    articles[1].update(impressions=2)
    articles[2].update(impressions=1)
    observation = _write_observation(tmp_path, articles)
    draft = requests / articles[0]["request_id"] / "note-r1.md"
    draft.write_text(draft.read_text(encoding="utf-8") + "追記\n", encoding="utf-8")
    with pytest.raises(pick_shorts.SelectionError) as caught:
        pick_shorts.build_selection(
            "2026-11-28", observation, db_path=db, requests_root=requests)
    assert caught.value.code == "draft_mismatch"


def test_pick_shorts_stops_on_a_date_mismatch(tmp_path: Path):
    db, requests, articles = _make_day(tmp_path)
    articles[0].update(impressions=3)
    observation = _write_observation(tmp_path, articles, day="2026-11-27")
    with pytest.raises(pick_shorts.SelectionError) as caught:
        pick_shorts.build_selection(
            "2026-11-28", observation, db_path=db, requests_root=requests)
    assert caught.value.code == "observation_date_mismatch"


# --------------------------------------------------------------------------- #
# run_shorts_selection: GPU・期限・冪等


def _make_selection(tmp_path: Path, count: int = 3) -> Path:
    articles = []
    for index in range(count):
        request_id = f"20261128-1900-nicchi-sample{index}-note"
        article = tmp_path / "requests" / request_id / "note-r1.md"
        article.parent.mkdir(parents=True, exist_ok=True)
        article.write_text("---\ntitle: ためし\n---\n本文\n", encoding="utf-8")
        articles.append({
            "rank": index + 1,
            "request_id": request_id,
            "revision": 1,
            "title": f"ためし {index}",
            "url": f"https://note.com/x/n/n{index}",
            "article_path": str(article),
            "impressions": 10 - index,
            "page_views": 1,
        })
    path = tmp_path / "20261128.json"
    path.write_text(json.dumps({
        "schema": "nicchi-shorts-selection/v1",
        "date": "20261128",
        "created_at": (datetime.now(JST) - timedelta(hours=2)).isoformat(timespec="seconds"),
        "source": "note",
        "articles": articles,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _completed(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=stdout, stderr="")


def _plan_json(article: str, prompts: list[str] | None = None) -> dict:
    prompts = ["A quiet room, no text.", "A warm hand, no text."] if prompts is None else prompts
    return {
        "schema": "nicchi-short-plan/v1",
        "article": {"path": article, "sha256": "x", "title": "ためし", "answer_heading": ""},
        "lines": [
            {"id": f"line-{index + 1:02d}", "text": "", "detail": "", "visual_prompt": prompt}
            for index, prompt in enumerate(prompts)
        ],
    }


def _make_plan_run(run_dir: Path, article: str, prompts: list[str] | None = None) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "plan.json").write_text(
        json.dumps(_plan_json(article, prompts), ensure_ascii=False), encoding="utf-8")
    return run_dir


def test_run_selection_plan_only_makes_three_plans_without_gpu(tmp_path: Path):
    selection = _make_selection(tmp_path)
    calls: list[tuple[str, str, Path]] = []

    def runner(mode, article, run_root):
        calls.append((mode, article, Path(run_root)))
        run_dir = Path(run_root) / f"20261129-030000-{Path(article).parent.name}"
        return _completed(f"run: {run_dir}\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=True,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
        measure=lambda: pytest.fail("plan-only で GPU を測らない"),
        release=lambda **kwargs: pytest.fail("plan-only で解放しない"),
    )

    assert [call[0] for call in calls] == ["plan", "plan", "plan"]
    assert [item["status"] for item in ready["runs"]] == ["planned", "planned", "planned"]
    assert ready["status"] == "ok"
    assert ready["plan_only"] is True
    assert all(item["run"] for item in ready["runs"])
    handoff = Path(ready["runs"][0]["run"]) / "handoff.json"
    data = json.loads(handoff.read_text(encoding="utf-8"))
    assert data["request_id"] == ready["runs"][0]["request_id"]
    assert data["rank"] == 1
    assert data["article_url"] == "https://note.com/x/n/n0"
    saved = json.loads((tmp_path / "20261128-ready.json").read_text(encoding="utf-8"))
    assert saved["runs"][0]["status"] == "planned"


def test_run_selection_resolves_a_relative_run_root(tmp_path: Path, monkeypatch):
    selection = _make_selection(tmp_path)
    monkeypatch.chdir(tmp_path)
    seen: list[Path] = []

    def runner(mode, article, run_root):
        seen.append(Path(run_root))
        return _completed(f"run: {Path(run_root) / 'one'}\n")

    run_shorts_selection.make_ready(
        selection,
        run_root=Path("runs"),
        out_path=tmp_path / "out-ready.json",
        plan_only=True,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
    )
    assert seen and all(path.is_absolute() for path in seen)
    assert seen[0] == (tmp_path / "runs").resolve()


def test_run_selection_blocks_when_the_gpu_stays_below_the_floor(tmp_path: Path):
    selection = _make_selection(tmp_path)
    releases: list[str] = []

    def release(**kwargs):
        releases.append("free")
        return {"freed": True, "gpu": {"after": {"free_mib": 5000}}}

    def runner(mode, article, run_root):
        run_dir = _make_plan_run(Path(run_root) / f"run-{Path(article).parent.name}", article)
        return _completed(f"run: {run_dir}\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
        measure=lambda: {"used_mib": 10000, "total_mib": 16000, "free_mib": 5000},
        release=release,
        run_runner=lambda *args: pytest.fail("GPU が足りないのに作り始めた"),
    )

    assert releases == ["free"]
    assert ready["status"] == "blocked"
    assert ready["runs"][0]["status"] == "blocked"
    assert ready["runs"][0]["error"] == "gpu_low"
    assert [item["status"] for item in ready["runs"][1:]] == ["skipped", "skipped"]


def test_run_selection_frees_models_then_proceeds_when_space_returns(tmp_path: Path):
    selection = _make_selection(tmp_path)
    measurements = iter([
        {"used_mib": 9000, "total_mib": 16000, "free_mib": 7000},   # 開始前（<9000）
        {"used_mib": 9000, "total_mib": 16000, "free_mib": 7000},   # /free のあと
        {"used_mib": 2000, "total_mib": 16000, "free_mib": 14000},  # 1本目のあと
    ])

    def measure():
        try:
            return next(measurements)
        except StopIteration:
            return {"used_mib": 2000, "total_mib": 16000, "free_mib": 14000}

    def release(**kwargs):
        return {"freed": True, "gpu": {"after": {"used_mib": 9000, "total_mib": 16000,
                                                 "free_mib": 7000}}}

    def runner(mode, article, run_root):
        run_dir = _make_plan_run(Path(run_root) / f"run-{Path(article).parent.name}", article)
        return _completed(f"run: {run_dir}\n")

    modes: list[str] = []

    def run_runner(mode, run_dir):
        modes.append(mode)
        return _completed("ok\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
        run_runner=run_runner,
        measure=measure,
        release=release,
    )

    assert ready["status"] == "ok"
    assert [item["status"] for item in ready["runs"]] == ["created", "created", "created"]
    assert ready["runs"][0]["release_mode"] == "reused_freed"
    assert modes == ["generate", "render"] * 3


def test_run_selection_does_not_start_a_video_that_would_pass_the_deadline(tmp_path: Path):
    selection = _make_selection(tmp_path)
    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        deadline="05:00",
        now=datetime(2026, 11, 29, 4, 50, tzinfo=JST),
        runner=lambda *args: pytest.fail("期限を超える見込みで作り始めた"),
        measure=lambda: {"used_mib": 1000, "total_mib": 16000, "free_mib": 15000},
        release=lambda **kwargs: {"freed": True},
    )
    assert ready["status"] == "deadline"
    assert [item["status"] for item in ready["runs"]] == ["skipped", "skipped", "skipped"]


def test_run_selection_does_not_rebuild_an_existing_run(tmp_path: Path):
    selection = _make_selection(tmp_path)
    first = json.loads(selection.read_text(encoding="utf-8"))["articles"][0]
    existing = tmp_path / "runs" / f"20261128-203101-{first['request_id']}"
    existing.mkdir(parents=True)
    (existing / "final.mp4").write_bytes(b"mp4")
    (existing / "upload.json").write_text(json.dumps({"notUploaded": True}), encoding="utf-8")

    made: list[str] = []

    def runner(mode, article, run_root):
        made.append(article)
        run_dir = _make_plan_run(Path(run_root) / f"run-{Path(article).parent.name}", article)
        return _completed(f"run: {run_dir}\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
        run_runner=lambda mode, run_dir: _completed("ok\n"),
        measure=lambda: {"used_mib": 1000, "total_mib": 16000, "free_mib": 15000},
        release=lambda **kwargs: {"freed": True},
    )

    assert ready["runs"][0]["status"] == "existing"
    assert Path(ready["runs"][0]["run"]) == existing
    assert len(made) == 2
    assert [item["status"] for item in ready["runs"][1:]] == ["created", "created"]


def test_run_selection_stops_for_missing_visual_prompts_without_gpu(tmp_path: Path):
    selection = _make_selection(tmp_path)

    def runner(mode, article, run_root):
        run_dir = _make_plan_run(
            Path(run_root) / f"run-{Path(article).parent.name}", article, prompts=[""])
        return _completed(f"run: {run_dir}\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=runner,
        measure=lambda: pytest.fail("visual_prompt が空なのに GPU を測った"),
        release=lambda **kwargs: pytest.fail("visual_prompt が空なのに解放した"),
        run_runner=lambda *args: pytest.fail("visual_prompt が空なのに作った"),
    )

    assert ready["status"] == "needs_prompts"
    assert [item["status"] for item in ready["runs"]] == [
        "needs_prompts", "needs_prompts", "needs_prompts"]
    assert all(item["run"] for item in ready["runs"])
    assert "visual_prompt" in ready["runs"][0]["error"]
    handoff = Path(ready["runs"][0]["run"]) / "handoff.json"
    data = json.loads(handoff.read_text(encoding="utf-8"))
    assert data["status"] == "needs_prompts"


def test_run_selection_resumes_a_plan_whose_prompts_are_filled(tmp_path: Path):
    selection = _make_selection(tmp_path, count=1)
    first = json.loads(selection.read_text(encoding="utf-8"))["articles"][0]
    plan_run = _make_plan_run(
        tmp_path / "runs" / "20261129-030000-20261128-1900-nicchi-sample0-note",
        first["article_path"],
    )
    modes: list[str] = []

    def run_runner(mode, run_dir):
        modes.append(mode)
        assert Path(run_dir) == plan_run
        return _completed("ok\n")

    ready = run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        plan_only=False,
        now=datetime(2026, 11, 29, 3, 0, tzinfo=JST),
        runner=lambda *args: pytest.fail("用意した plan を作り直した"),
        run_runner=run_runner,
        measure=lambda: {"used_mib": 1000, "total_mib": 16000, "free_mib": 15000},
        release=lambda **kwargs: {"freed": True},
    )

    assert ready["status"] == "ok"
    assert ready["runs"][0]["status"] == "created"
    assert Path(ready["runs"][0]["run"]) == plan_run
    assert modes == ["generate", "render"]


def _spoken_plan(tmp_path: Path, selection: Path, **blank: str) -> Path:
    """1位の記事の、声つき用に書き終えた plan（blank で1行目の欄を空にできる）。"""
    first = json.loads(selection.read_text(encoding="utf-8"))["articles"][0]
    run = _make_plan_run(tmp_path / "runs" / f"20261217-210000-{first['request_id']}",
                         first["article_path"])
    plan = json.loads((run / "plan.json").read_text(encoding="utf-8"))
    for line in plan["lines"]:
        line.update(caption="画面の文。", narration="がめんのぶん。")
    plan["lines"][0].update(blank)
    (run / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return run


def _make_spoken(tmp_path: Path, selection: Path, run_runner, **options):
    options.setdefault("now", datetime(2026, 12, 18, 3, 0, tzinfo=JST))
    return run_shorts_selection.make_ready(
        selection,
        run_root=tmp_path / "runs",
        out_path=tmp_path / "20261128-ready.json",
        count=1,
        voice="nicchi-b",
        runner=lambda *args: pytest.fail("用意した plan を作り直した"),
        run_runner=run_runner,
        measure=lambda: {"used_mib": 1000, "total_mib": 16000, "free_mib": 15000},
        release=lambda **kwargs: {"freed": True},
        **options,
    )


def _fake_steps(calls: list, fail: dict | None = None):
    fail = fail or {}

    def run_runner(mode, run_dir, *, voice=None):
        calls.append((mode, voice))
        message = fail.get((mode, voice))
        if message:
            return subprocess.CompletedProcess([], 7, stdout="", stderr=message + "\n")
        return _completed("ok\n")

    return run_runner


def test_daily_run_makes_only_the_first_article_with_the_voice(tmp_path: Path):
    selection = _make_selection(tmp_path)
    run = _spoken_plan(tmp_path, selection)
    calls: list = []
    ready = _make_spoken(tmp_path, selection, _fake_steps(calls))

    assert calls == [("generate", None), ("voice", "nicchi-b"), ("render", "nicchi-b")]
    assert ready["status"] == "ok"
    assert [(item["rank"], item["status"], item["voice"]) for item in ready["runs"]] == [
        (1, "created", "nicchi-b")]
    handoff = json.loads((run / "handoff.json").read_text(encoding="utf-8"))
    assert handoff["voice"] == "nicchi-b" and handoff["voice_error"] == ""
    assert upload_shorts_next.narrator(run) == "声つき（nicchi-b）"


@pytest.mark.parametrize("blank", ["caption", "narration"])
def test_daily_run_stops_before_the_gpu_without_the_words(tmp_path: Path, blank: str):
    selection = _make_selection(tmp_path)
    _spoken_plan(tmp_path, selection, **{blank: " "})
    ready = _make_spoken(tmp_path, selection,
                         lambda *args, **kwargs: pytest.fail("文がないのに作り始めた"))
    assert ready["status"] == "needs_prompts"
    assert ready["runs"][0]["error"] == f"{blank} が空: line-01"


@pytest.mark.parametrize("step", ["voice", "render"])
def test_a_failed_voice_leaves_one_silent_short_and_the_reason(tmp_path: Path, step: str):
    selection = _make_selection(tmp_path)
    run = _spoken_plan(tmp_path, selection)
    calls: list = []
    ready = _make_spoken(tmp_path, selection, _fake_steps(
        calls, {(step, "nicchi-b"): "読み間違いが残りました: line-02"}))

    assert calls[0] == ("generate", None) and calls[-1] == ("render", None)
    record = ready["runs"][0]
    assert (ready["status"], record["status"], record["voice"]) == ("ok", "created", None)
    assert "line-02" in record["voice_error"]
    assert upload_shorts_next.narrator(run).startswith("無音（声つきにできなかった理由: 読み間違い")


def test_the_voice_counts_toward_the_deadline(tmp_path: Path):
    selection = _make_selection(tmp_path)
    _spoken_plan(tmp_path, selection)
    late = datetime(2026, 12, 18, 4, 32, tzinfo=JST)  # 無音なら間に合う時刻
    ready = _make_spoken(tmp_path, selection, now=late, run_runner=lambda *args, **kwargs:
                         pytest.fail("間に合わないのに作り始めた"))
    assert ready["status"] == "deadline"


def test_the_voice_is_skipped_when_the_video_took_too_long(tmp_path: Path, monkeypatch):
    selection = _make_selection(tmp_path)
    _spoken_plan(tmp_path, selection)
    passed = [0.0]
    monkeypatch.setattr(run_shorts_selection.time, "monotonic", lambda: passed[0])
    calls: list = []
    steps = _fake_steps(calls)

    def slow(mode, run_dir, *, voice=None):
        passed[0] += 3300 if mode == "generate" else 1
        return steps(mode, run_dir, voice=voice)

    ready = _make_spoken(tmp_path, selection, slow, now=datetime(2026, 12, 18, 4, 2, tzinfo=JST))
    assert calls == [("generate", None), ("render", None)]
    assert "期限" in ready["runs"][0]["voice_error"]


def test_command_line_defaults_are_one_short_with_the_chosen_voice(tmp_path: Path, monkeypatch):
    selection = _make_selection(tmp_path)
    seen: list[dict] = []

    def fake(path, **options):
        seen.append(options)
        return {"status": "ok", "runs": []}

    monkeypatch.setattr(run_shorts_selection, "make_ready", fake)
    common = ["--selection", str(selection), "--out-dir", str(tmp_path)]
    assert run_shorts_selection.main(common) == 0
    assert run_shorts_selection.main([*common, "--silent", "--count", "3"]) == 0
    assert [(item["count"], item["voice"]) for item in seen] == [(1, "nicchi-b"), (3, None)]


def test_latest_selection_stops_when_the_choice_is_stale(tmp_path: Path):
    old = datetime(2026, 11, 29, 3, 0, tzinfo=JST)
    selection = _make_selection(tmp_path)
    data = json.loads(selection.read_text(encoding="utf-8"))
    data["created_at"] = (old - timedelta(hours=19)).isoformat(timespec="seconds")
    selection.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(run_shorts_selection.ShortsError) as caught:
        run_shorts_selection.latest_selection(tmp_path, now=old)
    assert caught.value.code == "selection_stale"


# --------------------------------------------------------------------------- #
# upload_shorts_next: 既投稿を飛ばす・選ぶ・再送しない


def _make_run(root: Path, name: str, *, unposted: bool, video: bool = True) -> Path:
    run = root / name
    run.mkdir(parents=True)
    (run / "upload.json").write_text(
        json.dumps({"notUploaded": unposted, "title": name}), encoding="utf-8")
    if video:
        (run / "final.mp4").write_bytes(b"mp4")
    return run


def test_upload_choice_skips_posted_and_videoless_runs(tmp_path: Path):
    runs = tmp_path / "runs"
    _make_run(runs, "20261128-203101-old-note", unposted=False)
    _make_run(runs, "20261127-203128-old2-note", unposted=True, video=False)
    chosen = _make_run(runs, "20261126-203052-old3-note", unposted=True)
    ready = tmp_path / "20261128-ready.json"
    ready.write_text(json.dumps({"created_at": "2026-11-29T03:50:00+09:00", "runs": [
        {"rank": 1, "run": str(runs / "20261128-203101-old-note")},
        {"rank": 2, "run": str(runs / "20261127-203128-old2-note")},
        {"rank": 3, "run": str(runs / "20261126-203052-old3-note")},
    ]}), encoding="utf-8")

    assert upload_shorts_next.choose_run(ready, runs) == (chosen, "ready.json の 3 位")


def test_upload_choice_falls_back_to_the_oldest_unposted_run(tmp_path: Path):
    runs = tmp_path / "runs"
    _make_run(runs, "20261128-203101-new-note", unposted=True)
    oldest = _make_run(runs, "20261120-190000-old-note", unposted=True)
    _make_run(runs, "20261121-113810-posted-note", unposted=False)
    ready = tmp_path / "20261128-ready.json"
    ready.write_text(json.dumps({"runs": []}), encoding="utf-8")
    assert upload_shorts_next.choose_run(ready, runs) == (
        oldest, "runs のいちばん古い未投稿")


def test_upload_choice_takes_todays_narrated_short_before_older_silent_ones(tmp_path: Path):
    runs = tmp_path / "runs"
    _make_run(runs, "20261201-030000-silent-old-note", unposted=True)
    _make_run(runs, "20261217-030000-silent-yesterday-note", unposted=True)
    today = _make_run(runs, "20261217-210000-spoken-note", unposted=True)
    (tmp_path / "20261215-ready.json").write_text(json.dumps({
        "created_at": "2026-12-17T03:00:00+09:00",
        "runs": [{"rank": 1, "run": str(runs / "20261217-030000-silent-yesterday-note")}],
    }), encoding="utf-8")
    newest = tmp_path / "20261216-ready.json"
    newest.write_text(json.dumps({
        "created_at": "2026-12-18T03:00:30+09:00",
        "runs": [{"rank": 1, "run": str(today)}],
    }), encoding="utf-8")
    ready = upload_shorts_next.latest_ready(tmp_path)
    assert ready == newest
    assert upload_shorts_next.choose_run(ready, runs) == (today, "ready.json の 1 位")


def test_upload_choice_is_none_when_everything_is_posted(tmp_path: Path):
    runs = tmp_path / "runs"
    _make_run(runs, "20261121-113810-one-note", unposted=False)
    _make_run(runs, "20261125-203044-two-note", unposted=False)
    assert upload_shorts_next.choose_run(None, runs) is None


def test_upload_records_the_url_and_time(tmp_path: Path, monkeypatch):
    run = _make_run(tmp_path / "runs", "20261129-030000-sample-note", unposted=True)
    tested: list[tuple[Path, str, str, str]] = []

    def fake_mark(run_path, url, at, *, note):
        tested.append((Path(run_path), url, at, note))
        return 0

    monkeypatch.setattr(upload_shorts_next, "mark_uploaded", fake_mark)

    def uploader(command):
        return _completed(
            "公開ページ: https://www.youtube.com/shorts/abc123\n"
            "公開日時: 2026-11-30T07:31:00+09:00\n",
            returncode=0,
        )

    code = upload_shorts_next.upload(run, uploader=uploader)
    assert code == 0
    assert tested == [(run, "https://www.youtube.com/shorts/abc123",
                       "2026-11-30T07:31:00+09:00", "upload_shorts_next から記録")]


def test_upload_does_not_retry_or_mark_an_unknown_result(tmp_path: Path, monkeypatch):
    run = _make_run(tmp_path / "runs", "20261129-030000-sample-note", unposted=True)
    monkeypatch.setattr(upload_shorts_next, "mark_uploaded",
                        lambda *args, **kwargs: pytest.fail("結果不明で記録した"))
    calls: list[list[str]] = []

    def uploader(command):
        calls.append(command)
        return _completed("要素が止まりました\n", returncode=7)

    code = upload_shorts_next.upload(run, uploader=uploader)
    assert code == 7
    assert len(calls) == 1


def test_upload_marks_a_title_already_on_the_channel(tmp_path: Path, monkeypatch):
    run = _make_run(tmp_path / "runs", "20261129-030000-sample-note", unposted=True)
    tested: list[str] = []
    monkeypatch.setattr(upload_shorts_next, "mark_uploaded",
                        lambda run_path, url, at, *, note: tested.append(url) or 0)

    def uploader(command):
        return _completed(
            "同じ題名の動画がすでにチャンネルにあります。\n"
            "公開ページ: https://www.youtube.com/shorts/old999\n"
            "公開日時: 2026-11-29T21:40:00+09:00\n",
            returncode=3,
        )

    assert upload_shorts_next.upload(run, uploader=uploader) == 0
    assert tested == ["https://www.youtube.com/shorts/old999"]


def test_upload_dry_run_never_calls_upload(tmp_path: Path, monkeypatch, capsys):
    runs = tmp_path / "runs"
    _make_run(runs, "20261129-030000-sample-note", unposted=True)
    monkeypatch.setattr(upload_shorts_next, "upload",
                        lambda *args, **kwargs: pytest.fail("dry-run で公開した"))
    code = upload_shorts_next.main(["--dry-run", "--run-root", str(runs),
                                    "--ready-dir", str(tmp_path / "none")])
    assert code == 0
    assert "公開しません" in capsys.readouterr().out
