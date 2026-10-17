"""クリック性能テスト（D-073）と、ロードセット。

本物のモデルは使わない。台本の頭で、測る・数える・残す・表にするの流れを通す。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from r10 import clickbench as cb
from r10 import loadsets as L
from r10.judge import server as srv
from r10.judge.backend import Scripted
from r10.loop.brain import Brain


# ---------------------------------------------------------------------------
# 問題
# ---------------------------------------------------------------------------


def test_the_standard_set_is_complete_and_on_screen():
    items, tasks = cb.load(cb.STANDARD)
    spec = json.loads((cb.BENCH / "spec.json").read_text(encoding="utf-8"))
    assert len(items) == 135 and len(tasks) == 22
    assert {i.kind for i in items} <= set(spec["kinds"])
    for item in items:
        x1, y1, x2, y2 = item.box
        assert 0 <= x1 < x2 <= cb.W and 0 <= y1 < y2 <= cb.H, item.key
        assert item.image.exists()
    for task in tasks:
        assert task.boxes, task.say
    assert len({i.key for i in items}) == len(items)


def test_every_page_has_the_full_screen_size():
    seen = {i.image for i in cb.load(cb.STANDARD)[0]}
    for path in seen:
        assert Image.open(path).size == (cb.W, cb.H)


def test_the_quick_set_is_always_the_same_part():
    items, tasks = cb.load(cb.STANDARD)
    first, again = cb.quick(items, tasks), cb.quick(items, tasks)
    assert [i.key for i in first[0]] == [i.key for i in again[0]]
    assert len(first[0]) == len(items[::4])


def test_the_alignment_check_finds_a_shifted_box(tmp_path):
    picture = Image.new("RGB", (cb.W, cb.H), "white")
    pen = ImageDraw.Draw(picture)
    pen.rectangle((100, 100, 140, 130), outline=cb.MARK, width=3)  # 内側に描いた枠線
    path = tmp_path / "marked.png"
    picture.save(path)
    entry = [{"id": "ok", "box": [100, 100, 141, 131]},
             {"id": "shifted", "box": [115, 100, 156, 131]}]
    assert cb.misaligned(path, entry) == ["shifted"]


# ---------------------------------------------------------------------------
# 測る・数える・残す
# ---------------------------------------------------------------------------


def test_a_whole_run_is_counted_and_written(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs")
    items, tasks = cb.load(cb.STANDARD)
    items = [i for i in items if i.page == "dialog"]  # 5 問
    tasks = [t for t in tasks if t.page == "dialog"]
    save = next(i for i in items if i.id == "dlg_save")
    cx = (save.box[0] + save.box[2]) / 2 / cb.W * 1000
    cy = (save.box[1] + save.box[3]) / 2 / cb.H * 1000
    point = json.dumps({"x": round(cx), "y": round(cy)})
    decide = json.dumps({"was": "はじめの一手", "think": "押す", "do": "click",
                         "target": "保存しない", "risky": False}, ensure_ascii=False)
    # 捨ての問い 1 つ ＋ 5 問 ＋ 依頼 1 問（決める・場所）
    brain = Brain(Scripted(words=[point] * 6 + [decide, point]))
    loadset = L.LoadSet("test", "台本", "none", pointing="direct", check=False)
    pointer = loadset.pointer(brain)
    seen = []
    records = cb.run(brain, pointer, items, tasks, progress=lambda n, total, r: seen.append(n))
    assert seen == list(range(1, len(items) + len(tasks) + 1))
    summary = cb.summarize(records)
    standard = summary[cb.STANDARD]
    assert standard["n"] == 5 and standard["hits"] == 1  # どの問題にも「保存」の場所を答えた
    assert standard["by_page"]["dialog"]["hits"] == 1
    assert summary["依頼"]["n"] == 1 and summary["依頼"]["hits"] == 0  # 押したのは「保存」
    meta = {"bench": cb.VERSION, "quick": False, "started": "2026-10-04T12:00:00",
            "finished": "2026-10-04T12:01:00", "complete": True,
            "loadset": loadset.as_json(), "model": "scripted", "command": []}
    folder = cb.save(records, meta)
    assert (folder / "report.html").exists() and (folder / "result.json").exists()
    assert len(list((folder / "misses").glob("*.png"))) == 4
    index = (cb.RUNS / "index.html").read_text(encoding="utf-8")
    assert "台本" in index and "1/5" in index


def test_stopping_midway_keeps_what_was_measured():
    items, _ = cb.load(cb.STANDARD)
    brain = Brain(Scripted(words=['{"x": 1, "y": 1}']))
    pointer = L.LoadSet("t", "t", "none", pointing="direct", check=False).pointer(brain)
    calls = []
    records = cb.run(brain, pointer, items[:10], [], stop=lambda: len(calls) >= 3,
                     progress=lambda n, t, r: calls.append(n))
    assert len(records) == 3


def test_the_check_is_scored_when_the_loadset_uses_it():
    rows = [{"type": "point", "set": cb.STANDARD, "page": "p", "kind": "文字", "flags": [],
             "small": False, "hit": True, "near": True, "dist": 1, "sec": 1, "point": [1, 1],
             "sure": 2.0},
            {"type": "point", "set": cb.STANDARD, "page": "p", "kind": "文字", "flags": [],
             "small": False, "hit": False, "near": False, "dist": 90, "sec": 1,
             "point": [1, 1], "sure": -1.0}]
    check = cb.summarize(rows)[cb.STANDARD]["check"]
    assert check == {"hit_yes": 1.0, "miss_no": 1.0, "n_hit": 1, "n_miss": 1}


# ---------------------------------------------------------------------------
# ロードセット
# ---------------------------------------------------------------------------


def test_a_loadset_becomes_llama_server_arguments():
    fast = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b-fast")
    args = fast.server_args()
    assert args[:2] == ["--fit", "on"] and "-ngl" not in args
    assert args[args.index("-ub") + 1] == "2048" and args[args.index("-fa") + 1] == "on"
    assert args[args.index("--cache-type-k") + 1] == "q8_0"
    gemma = next(ls for ls in L.BUILTIN if ls.id == "gemma-e4b")
    assert gemma.server_args() == ["-ngl", "99"]


def test_loadsets_in_the_folder_are_added_and_override(tmp_path):
    folder = tmp_path / L.FOLDER
    folder.mkdir()
    (folder / "mine.json").write_text(json.dumps([
        {"id": "gemma-e4b", "name": "gemma（私の）", "model": "gemma-4-E4B-it", "shown": 896},
        {"id": "qwen-tiny", "name": "Qwen 小さめ", "model": "Qwen3.6-35B-A3B",
         "fit": True, "image_max_tokens": 512, "extra": ["--threads", "8"]},
        {"name": "id の無いものは読まない", "model": "x"}], ensure_ascii=False),
        encoding="utf-8")
    found = {ls.id: ls for ls in L.load_all(tmp_path)}
    assert found["gemma-e4b"].name == "gemma（私の）" and found["gemma-e4b"].shown == 896
    assert not found["gemma-e4b"].builtin
    tiny = found["qwen-tiny"]
    assert tiny.server_args()[-4:] == ["--image-max-tokens", "512", "--threads", "8"]
    assert len(found) == len(L.BUILTIN) + 1


def test_a_loadset_finds_its_model_by_name(tmp_path):
    models = [srv.Model(tmp_path / "gemma-4-E4B-it-Q4_K_M.gguf", tmp_path / "mmproj.gguf"),
              srv.Model(tmp_path / "Qwen3.6-35B-A3B-Q4_K_M.gguf", None)]
    gemma = next(ls for ls in L.BUILTIN if ls.id == "gemma-e4b")
    qwen = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b")
    assert gemma.resolve(models) is models[0]
    assert qwen.resolve(models) is None  # 目（mmproj）が無いものは使わない


def test_the_server_starts_the_loadset_way_and_restarts_when_it_differs(tmp_path, monkeypatch):
    model = tmp_path / "Qwen3.6-35B-A3B-Q4_K_M.gguf"
    model.write_bytes(b"")
    (tmp_path / "mmproj-Qwen3.6.gguf").write_bytes(b"")
    started: list[list[str]] = []
    monkeypatch.setattr(srv, "find_exe", lambda: Path("llama-server.exe"))
    monkeypatch.setattr(srv.subprocess, "Popen",
                        lambda command, **_k: started.append(command) or type("P", (), {
                            "pid": 7, "poll": lambda self: None})())
    monkeypatch.setenv("TEMP", str(tmp_path))
    fast = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b-fast")
    plain = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b")
    found = srv.Model(model, tmp_path / "mmproj-Qwen3.6.gguf")
    server = fast.server(found)
    server.start()
    command = started[-1]
    assert "-ub" in command and "--fit" in command and "-ngl" not in command
    assert server._same_start()
    assert not plain.server(found)._same_start()  # 同じモデルでも読み込み方が違う


def test_the_pointer_follows_the_loadset():
    brain = Brain(Scripted())
    pointer = next(ls for ls in L.BUILTIN if ls.id == "qwen36-35b-fast").pointer(brain)
    assert (pointer.method, pointer.shown, pointer.check) == ("zoom", 1024, True)
    flash = next(ls for ls in L.BUILTIN if ls.id == "qwen38-flash").pointer(brain)
    assert flash.method == "direct"


@pytest.mark.parametrize("loadset", L.BUILTIN, ids=lambda ls: ls.id)
def test_every_builtin_loadset_round_trips(loadset):
    again = L.LoadSet.of(loadset.as_json(), builtin=True)
    assert again == loadset


# ---------------------------------------------------------------------------
# 横並びで比べる
# ---------------------------------------------------------------------------


def _fake_run(root: Path, name: str, loadset_id: str, started: str, *, quick_only: bool,
              hit: bool) -> None:
    items, tasks = cb.load("all")
    if quick_only:
        items, tasks = cb.quick(items, tasks)
    records = [{"type": "point", "set": i.set, "page": i.page, "id": i.id, "say": i.say,
                "kind": i.kind, "flags": list(i.flags), "small": i.small, "box": list(i.box),
                "point": [1, 1], "hit": hit, "near": hit, "dist": 1.0, "sec": 2.0,
                "sure": None, "how": "", "error": ""} for i in items]
    records += [{"type": "task", "set": cb.STANDARD, "page": t.page, "say": t.say,
                 "targets": list(t.targets), "boxes": [], "do": "click", "target": "x",
                 "think": "", "point": [1, 1], "hit": hit, "sec": 3.0, "decide_sec": 1.0,
                 "error": ""} for t in tasks]
    folder = root / name
    folder.mkdir(parents=True)
    meta = {"bench": cb.VERSION, "quick": quick_only, "started": started, "finished": started,
            "complete": True, "loadset": {"id": loadset_id, "name": loadset_id, "shown": 1280,
                                          "pointing": "zoom", "check": True}, "command": []}
    (folder / "result.json").write_text(json.dumps({"meta": meta, "summary": {}}),
                                        encoding="utf-8")
    (folder / "records.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8")


def test_loadsets_line_up_side_by_side(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")  # 実画面は無いものとして
    _fake_run(tmp_path, "20261004-100000_aaa", "aaa", "2026-10-04T10:00:00",
              quick_only=False, hit=True)
    _fake_run(tmp_path, "20261004-110000_bbb_quick", "bbb", "2026-10-04T11:00:00",
              quick_only=True, hit=False)
    _fake_run(tmp_path, "20261004-090000_aaa", "aaa", "2026-10-04T09:00:00",
              quick_only=False, hit=False)  # 古い回は並べない
    full = cb.lineup(cb.FULL)
    assert [c.meta["loadset"]["id"] for c in full] == ["aaa"]  # 手早くの回は全部では比べない
    assert full[0].summary[cb.STANDARD]["rate"] == 1.0
    quick = cb.lineup(cb.QUICK)
    assert [c.meta["loadset"]["id"] for c in quick] == ["bbb", "aaa"]  # いま測ったものが先
    assert quick[0].newest and not quick[1].newest
    n_quick = len(cb.quick(*cb.load(cb.STANDARD))[0])
    assert quick[1].summary[cb.STANDARD]["n"] == n_quick  # 全部の回を手早くの問題で採点し直した
    page = cb.write_compare().read_text(encoding="utf-8")
    assert "いま測った" in page and "全部の問題で比べる" in page and "★" in page


def test_choice_only_standard_points_line_up_without_json_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    for stamp, complete in [("100000", True), ("110000", False)]:
        name = f"20261005-{stamp}_native"
        _fake_run(tmp_path, name, "native", "2026-10-05T10:00:00", quick_only=False, hit=True)
        folder = tmp_path / name
        data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        data["meta"].update(only="point", skipped_tasks=22, complete=complete)
        rows = [json.loads(s) for s in (folder / "records.jsonl").read_text(encoding="utf-8").splitlines()]
        rows = [r for r in rows if r["type"] == "point" and r["set"] == cb.STANDARD]
        if not complete:
            rows.pop()
        (folder / "result.json").write_text(json.dumps(data), encoding="utf-8")
        (folder / "records.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    columns = cb.lineup(cb.FULL)
    assert len(columns) == 1 and columns[0].folder.name == "20261005-100000_native"
    assert columns[0].summary[cb.STANDARD]["n"] == 135
    assert "依頼" not in columns[0].summary
    assert "指す力で測った" in cb.compare_table(cb.FULL)


# ---------------------------------------------------------------------------
# 済んだかの見分け・問題ごとの横並び・ブラウザで開く（D-074）
# ---------------------------------------------------------------------------


def test_the_done_cases_are_in_the_built_set():
    cases = cb.load_done()
    assert len(cases) >= 20
    assert {c.done for c in cases} == {True, False}  # 済んだ場面と、まだの場面の両方
    assert all(c.image.exists() for c in cases)
    assert len(cb.load_done(quick_only=True)) == len(cases[::3])


def test_done_cases_are_asked_with_the_screen_and_the_history():
    from r10.loop.brain import DONE_NO, DONE_YES

    cases = [c for c in cb.load_done() if c.history][:2]
    brain = Brain(Scripted(answers={DONE_YES: 0.0, DONE_NO: -1.5}))
    pointer = L.LoadSet("t", "t", "none", pointing="direct", check=False).pointer(brain)
    records = cb.run(brain, pointer, [], [], dones=cases)
    assert [r["type"] for r in records] == ["done", "done"]
    assert all(r["said"] and r["score"] > 0 for r in records)
    assert [r["hit"] for r in records] == [c.done for c in cases]
    asked = brain.backend.asked[-1].text
    assert cases[-1].say in asked and cases[-1].history[0] in asked


def test_the_finish_line_is_the_middle_of_the_best_ones():
    rows = [{"expected": True, "score": s, "hit": s > 0, "sec": 1.0} for s in (3.0, 2.5, 1.5)]
    rows += [{"expected": False, "score": s, "hit": s <= 0, "sec": 1.0} for s in (-1.0, 0.5, 1.0)]
    done = cb.done_summary(rows)
    # 1.25 と 1.5 で 6 問とも当たる。早すぎも見落としも無い
    assert done["best"] == 6 and done["recommended"] == 1.5
    assert done["early"] == 0 and done["missed"] == 0
    assert done["hits"] == 4  # 基準 0 のまま（モデルの言うまま）だと 2 問まちがえる


def test_the_measured_finish_line_is_used_for_that_loadset(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    folder = tmp_path / "20261004-120000_qwen_done"
    folder.mkdir()
    summary = {"済んだか": {"n": 21, "recommended": 0.75}}
    meta = {"bench": cb.VERSION, "loadset": {"id": "qwen"}, "only": "done"}
    (folder / "result.json").write_text(json.dumps({"meta": meta, "summary": summary}),
                                        encoding="utf-8")
    assert cb.recommended_margin("qwen") == 0.75
    assert cb.recommended_margin("gemma") is None
    summary["済んだか"]["n"] = 7  # 手早くの 7 問では決めない
    (folder / "result.json").write_text(json.dumps({"meta": meta, "summary": summary}),
                                        encoding="utf-8")
    assert cb.recommended_margin("qwen") is None


def test_each_problem_is_drawn_with_every_loadsets_point(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    _fake_run(tmp_path, "20261004-100000_aaa_quick", "aaa", "2026-10-04T10:00:00",
              quick_only=True, hit=True)
    _fake_run(tmp_path, "20261004-110000_bbb_quick", "bbb", "2026-10-04T11:00:00",
              quick_only=True, hit=False)
    path = cb.write_items(cb.QUICK)
    page = path.read_text(encoding="utf-8")
    n_items = len(cb.quick(*cb.load("all"))[0])
    assert page.count("<figure class='item diff miss'>") == n_items  # どれも差が出た
    assert len(list((tmp_path / "items_quick").glob("*.png"))) == n_items
    assert "差が出たものだけ" in page and "どれかが外れたもの" in page
    assert "1 ×" in page and "2 ○" in page  # いま測った bbb（外れ）が 1 番、aaa が 2 番
    compare = cb.write_compare().read_text(encoding="utf-8")
    assert "items_quick.html" in compare and "items_full.html" in compare


def test_pages_open_in_a_browser_not_by_the_html_association(tmp_path, monkeypatch):
    page = tmp_path / "compare.html"
    page.write_text("<p>x</p>", encoding="utf-8")
    exe = tmp_path / "browser.exe"
    exe.write_bytes(b"")
    started = []
    monkeypatch.setattr(cb, "_default_browser", lambda: exe)
    monkeypatch.setattr(cb.subprocess, "Popen", lambda command, **kw: started.append(command))
    cb.open_page(page)
    assert started == [[str(exe), page.resolve().as_uri()]]
    # ブラウザが 1 つも見つからなければ Python に任せる
    import webbrowser

    opened = []
    monkeypatch.setattr(cb, "_default_browser", lambda: None)
    monkeypatch.setattr(cb, "chrome", lambda: None)
    monkeypatch.setattr(cb, "_edge", lambda: None)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    cb.open_page(page)
    assert opened == [page.resolve().as_uri()]


def test_routing_cases_are_measured_and_lined_up(tmp_path, monkeypatch):
    from r10.loop.brain import INTENTS, TASK

    monkeypatch.setattr(cb, "RUNS", tmp_path)
    monkeypatch.setattr(cb, "LOCAL", tmp_path / "no-local")
    talks = cb.load_talk()
    assert len(talks) >= 40 and cb.count(only="talk") == len(talks)
    assert any(t.teaching for t in talks) and any("コーデックスを前面に出して" == t.say for t in talks)
    # 何を言われても「新しい作業」と言う頭
    brain = Brain(Scripted(answers={INTENTS[TASK]: 0.0}))
    pointer = L.LoadSet("t", "t", "none", pointing="direct", check=False).pointer(brain)
    records = cb.run(brain, pointer, [], [], talks=talks)
    talk = cb.summarize(records)[cb.TALK_KEY]
    tasks = sum(1 for t in talks if TASK in t.intents)
    assert talk["n"] == len(talks) and talk["hits"] == tasks
    assert talk["wrong_sure"] == len(talks) - tasks and talk["unsure"] == 0
    assert talk["by_intent"]["chat"]["hits"] == 0
    meta = {"bench": cb.VERSION, "quick": False, "only": "talk", "started": "2026-10-04T20:00:00",
            "finished": "2026-10-04T20:01:00", "complete": True,
            "loadset": {"id": "aaa", "name": "aaa", "shown": 1280, "pointing": "zoom",
                        "style": "k", "zooms": 1, "check": True}, "command": []}
    folder = cb.save(records, meta)
    assert folder.name.endswith("_aaa_talk")
    page = (folder / "report.html").read_text(encoding="utf-8")
    assert "話しかけの振り分け" in page and "迷わずに取り違えた" in page
    _fake_run(tmp_path, "20261004-100000_aaa", "aaa", "2026-10-04T10:00:00",
              quick_only=False, hit=True)
    column = cb.lineup(cb.FULL)[0]
    assert column.summary[cb.TALK_KEY]["hits"] == tasks  # 振り分けだけの回から並べる
    assert "話しかけの振り分け" in cb.write_compare().read_text(encoding="utf-8")
