"""開発 PC に入れて測る道具（tools/inkling/pc.py、D-095）。ネットにも GPU にも出ない。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import clickbench as cb
from r10 import loadsets as L
from r10.judge.backend import JudgeUnavailable

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("inkling_pc", ROOT / "tools" / "inkling" / "pc.py")
pc = importlib.util.module_from_spec(_spec)
sys.modules["inkling_pc"] = pc
_spec.loader.exec_module(pc)

BODY = bytes(range(256)) * 400


@pytest.fixture
def shelf():
    """続きから渡せる、小さな配布元。渡した範囲を控える。"""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ranged = self.headers.get("Range", "")
            asked.append(ranged)
            start = int(ranged[6:-1]) if ranged else 0
            self.send_response(206 if ranged else 200)
            self.send_header("Content-Length", str(len(BODY) - start))
            self.end_headers()
            self.wfile.write(BODY[start:])

        def log_message(self, *_a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/x", asked
    server.shutdown()


def item(url: str, to: Path, sha: str = "") -> pc.Item:
    return pc.Item(url, to, len(BODY), sha or hashlib.sha256(BODY).hexdigest())


def test_a_download_is_checked_and_can_continue(tmp_path, shelf):
    url, asked = shelf
    to = tmp_path / "models" / "m.gguf"
    to.parent.mkdir()
    (to.parent / "m.gguf.part").write_bytes(BODY[:1000])
    pc.fetch(item(url, to), log=lambda _m: None)
    assert to.read_bytes() == BODY and asked == ["bytes=1000-"]
    pc.fetch(item(url, to), log=lambda _m: None)  # もうあるなら、落とさない
    assert len(asked) == 1


def test_a_wrong_file_is_thrown_away_and_never_overwrites(tmp_path, shelf):
    url, _ = shelf
    with pytest.raises(SystemExit, match="SHA-256"):
        pc.fetch(item(url, tmp_path / "m.gguf", "0" * 64), log=lambda _m: None)
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "mine.gguf").write_bytes(b"someone else's")
    with pytest.raises(SystemExit, match="上書きしません"):
        pc.fetch(item(url, tmp_path / "mine.gguf"), log=lambda _m: None)
    assert (tmp_path / "mine.gguf").read_bytes() == b"someone else's"


def _zip(path: Path, **files: str) -> Path:
    with zipfile.ZipFile(path, "w") as box:
        for name, text in files.items():
            box.writestr(name.replace("__", "."), text)
    return path


def test_the_new_llama_cpp_goes_into_its_own_folder(tmp_path):
    zips = [_zip(tmp_path / "a.zip", **{"llama-server__exe": "x"}),
            _zip(tmp_path / "b.zip", **{"cudart__dll": "y"})]
    to = tmp_path / "llama.cpp-v1.2.0"
    pc.unpack(zips, to)
    assert sorted(p.name for p in to.iterdir()) == ["cudart.dll", "llama-server.exe"]
    with pytest.raises(SystemExit, match="上書きしません"):
        pc.unpack(zips, to)
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as box:
        box.writestr("../outside.txt", "x")
    with pytest.raises(SystemExit, match="外へ出る名前"):
        pc.unpack([tmp_path / "bad.zip"], tmp_path / "other")
    assert not (tmp_path / "outside.txt").exists() and not (tmp_path / "other").exists()


def test_nothing_is_downloaded_without_the_users_word(capsys, monkeypatch):
    monkeypatch.setattr(pc, "wanted", lambda: pytest.fail("聞きに行った"))
    assert pc.cmd_get(SimpleNamespace(yes=False)) == 2
    assert "許可" in capsys.readouterr().out


def test_the_files_named_here_are_the_ones_the_loadsets_look_for():
    from r10.judge.server import Model

    model = Model(pc.MODEL_DIR / pc.MODEL, pc.MODEL_DIR / pc.EYES)
    for variant in pc.VARIANTS:
        assert L.find(variant).matches(model.path), variant
        assert L.find(variant).llama_dir == pc.LLAMA_DIR.name
    for rival in pc.RIVALS[1:]:
        assert L.find(rival) is not None and not L.find(rival).matches(model.path)


def test_the_faster_of_the_equally_good_ways_is_picked():
    scores = {"a": {"hits": 16, "sec_mean": 20.0}, "b": {"hits": 15, "sec_mean": 6.0},
              "c": {"hits": 13, "sec_mean": 2.0}}
    assert pc.pick(scores) == "b"  # 1 問差は同じとみなし、速いほう。2 問以上負けは採らない


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """測ると、決めた点の結果ファイルができる PC。"""
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    monkeypatch.setattr(L.LoadSet, "resolve", lambda self, models=None: SimpleNamespace(path=self.id))
    monkeypatch.setattr(pc, "room", lambda log=print: True)
    awake: list[str] = []
    monkeypatch.setattr(pc, "wake", lambda ls: awake.append(ls.id) or "白")
    monkeypatch.setattr(cb, "write_index", lambda: None)
    measured: list[tuple] = []

    def measure(loadset, *, which, only, quick_only, log, url):
        assert url.endswith(":8098")  # ペットの頭（8089）と分ける
        measured.append((loadset.id, which, quick_only))
        folder = tmp_path / f"{len(measured):03}_{loadset.id}"
        folder.mkdir()
        n = 17 if quick_only else 66 if which == cb.POSTING else 135
        slow = 9.0 if "think" in loadset.id else 4.0
        (folder / "result.json").write_text(json.dumps({
            "meta": {"bench": cb.VERSION, "complete": True, "quick": quick_only, "set": which,
                     "set_version": cb.POSTING_VERSION, "loadset": loadset.as_json()},
            "summary": {which: {"n": n, "hits": n - 1, "sec_mean": slow}}}), encoding="utf-8")
        return folder

    monkeypatch.setattr(cb, "measure", measure)
    return measured, awake, monkeypatch


def test_everything_is_measured_once_and_can_be_continued(bench, capsys):
    measured, awake, _ = bench
    assert pc.main(["measure"]) == 0
    assert measured[:4] == [(v, cb.POSTING, True) for v in pc.VARIANTS]
    assert (measured[4][0], measured[4][2]) == ("inkling2-mini", False)
    assert {m[0] for m in measured if m[1] == cb.POSTING and not m[2]} == {
        "inkling2-mini", *pc.RIVALS}
    assert [m[0] for m in measured if m[1] == cb.STANDARD] == ["inkling2-mini"]
    assert cb.OCR not in awake
    count = len(measured)
    assert pc.main(["measure"]) == 0 and len(measured) == count  # 2 回目は、もう測らない
    assert "測定済み" in capsys.readouterr().out


def test_earlier_results_on_the_pc_are_reused(bench, tmp_path_factory):
    measured, _, _ = bench
    old = tmp_path_factory.mktemp("old")
    folder = old / "runs" / "clickbench" / "20261004-120000_qwen38-flash"
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({
        "meta": {"bench": cb.VERSION, "complete": True, "quick": False,
                 "loadset": {"id": "qwen38-flash"}},
        "summary": {cb.STANDARD: {"n": 135, "hits": 130, "sec_mean": 17.0}}}), encoding="utf-8")
    (folder / "report.html").write_text("大きい", encoding="utf-8")
    assert pc.main(["measure", "--reuse", str(old)]) == 0
    assert ("qwen38-flash", cb.STANDARD, False) not in measured
    assert [p.name for p in (cb.RUNS / folder.name).iterdir()] == ["result.json"]


def dies(measured, monkeypatch, when):
    """``when(id, 読み込み方)`` が真の回だけ、測り終えたあとに答えないモデル。"""
    waking: list[str] = []

    def wake(ls):
        waking.append(ls.id)
        after = measured and measured[-1][0] == ls.id and waking[-2:] == [ls.id, ls.id]
        if after:
            waking.clear()
            if when(ls.id, " ".join(ls.extra)):
                raise JudgeUnavailable("落ちた")

    monkeypatch.setattr(pc, "wake", wake)
    monkeypatch.setattr(pc, "last_words", lambda *_a: None)


def test_a_model_that_died_gets_more_room_and_all_are_measured_again(bench, tmp_path_factory):
    measured, _, monkeypatch = bench
    monkeypatch.setattr(pc, "ROOT", tmp_path_factory.mktemp("r10"))
    dies(measured, monkeypatch, lambda i, extra: i == "inkling2-mini-zoom" and "1[89]" in extra)
    assert pc.main(["measure"]) == 0
    quick = [m[0] for m in measured if m[2]]
    # 1 つ目は通り、2 つ目で落ちたので、GPU を空けて 4 つとも測り直した
    assert quick == ["inkling2-mini", "inkling2-mini-zoom", *pc.VARIANTS]
    line = " ".join(L.find("inkling2-mini", pc.ROOT).server_args())
    assert "1[7-9]" in line and "-fa off" in line and "-fa on" not in line


def test_a_way_that_keeps_dying_is_left_out_and_the_rest_goes_on(bench, tmp_path_factory, capsys):
    measured, _, monkeypatch = bench
    monkeypatch.setattr(pc, "ROOT", tmp_path_factory.mktemp("r10"))
    dies(measured, monkeypatch, lambda i, extra: i == "inkling2-mini-zoom")
    assert pc.main(["measure"]) == 0
    assert "外した動かし方: inkling2-mini-zoom" in capsys.readouterr().out
    assert ("inkling2-mini", cb.STANDARD, False) in measured
    assert not any(d["meta"]["loadset"]["id"] == "inkling2-mini-zoom" for _f, d in cb.runs())


def test_the_rivals_are_measured_even_when_inkling_keeps_dying(bench, tmp_path_factory, capsys):
    """PC を使った回を無駄にしない。相手の数字は、Inkling が落ちても残る。"""
    measured, _, monkeypatch = bench
    monkeypatch.setattr(pc, "ROOT", tmp_path_factory.mktemp("r10"))
    dies(measured, monkeypatch, lambda i, extra: "inkling" in i)
    assert pc.main(["measure"]) == 1
    assert {m[0] for m in measured if m[1:] == (cb.POSTING, False)} == set(pc.RIVALS)
    assert "測りきれませんでした" in capsys.readouterr().out


def test_dying_in_the_long_run_moves_on_to_the_next_way(bench, tmp_path_factory):
    measured, _, monkeypatch = bench
    monkeypatch.setattr(pc, "ROOT", tmp_path_factory.mktemp("r10"))
    dies(measured, monkeypatch, lambda i, extra: i == "inkling2-mini" and not measured[-1][2])
    assert pc.main(["measure"]) == 0
    assert ("inkling2-mini-zoom", cb.STANDARD, False) in measured


def test_a_way_written_before_the_fix_is_put_aside(tmp_path):
    """9 時 37 分に止まった回が書いた読み込み方が残っていると、対策が効かない。"""
    path = pc.write_safe(tmp_path, pc.careful)
    pc.drop_old_ways(tmp_path)
    assert path.exists()  # 対策を持つものは、そのまま使う
    path.write_text(path.read_text(encoding="utf-8").replace("--no-cache-prompt", "--no-mmap"),
                    encoding="utf-8")
    pc.drop_old_ways(tmp_path)
    assert not path.exists() and L.find("inkling2-mini", tmp_path) == L.find("inkling2-mini")


def test_windows_own_record_of_the_crash_becomes_one_line():
    xml = ("<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>"
           "<TimeCreated SystemTime='2026-12-26T00:37:38.1234567Z'/></System><EventData>"
           "<Data Name='AppName'>llama-server.exe</Data><Data Name='AppVersion'>0.0.0.0</Data>"
           "<Data Name='AppTimeStamp'>1</Data><Data Name='ModuleName'>ggml-cuda.dll</Data>"
           "<Data Name='ModuleVersion'>0.0.0.0</Data><Data Name='ModuleTimeStamp'>2</Data>"
           "<Data Name='ExceptionCode'>c0000005</Data><Data Name='FaultingOffset'>1c620</Data>"
           "<Data>1234</Data></EventData></Event>")
    line, = pc.windows_events(xml * 1)
    assert line.startswith("2026-12-26T00:37:38 llama-server.exe") and "ggml-cuda.dll" in line
    assert line.endswith("c0000005 1c620") and pc.windows_events("") == []


def test_numbers_from_another_way_of_loading_are_not_reused(bench):
    was = L.find("inkling2-mini").as_json()
    assert pc.same_way(was)
    assert not pc.same_way({**was, "ubatch": 0})  # 12 月 26 日に落ちたときの読み込み方


def test_why_it_died_is_shown_and_kept(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setattr(cb, "RUNS", tmp_path / "runs")
    log = tmp_path / "r10" / "llama-server-8098.log"
    log.parent.mkdir()
    log.write_text("始まり\n" * 40 + "CUDA error: out of memory\n", encoding="utf-8")
    pc.last_words("前の回")
    assert "out of memory" in capsys.readouterr().out
    assert len(list((tmp_path / "runs" / "server-logs").iterdir())) == 1


def test_a_model_that_does_not_start_is_said_plainly(bench, capsys):
    _, _, monkeypatch = bench

    def wake(_ls):
        raise JudgeUnavailable("メモリが足りません")

    monkeypatch.setattr(pc, "wake", wake)
    assert pc.main(["measure"]) == 1
    assert "メモリが足りません" in capsys.readouterr().out and cb.runs() == []


@pytest.mark.parametrize("clock, until", [
    ("07:50", None), ("07:56", "09:30"), ("09:29", "09:30"), ("09:30", None),
    ("12:24", None), ("12:25", "14:00"), ("02:30", "04:00"), ("23:00", None)])
def test_the_daily_jobs_get_the_gpu_first(clock, until):
    hour, minute = map(int, clock.split(":"))
    found = pc.busy_until(datetime(2026, 12, 26, hour, minute))
    assert (found and f"{found:%H:%M}") == until


def test_waiting_ends_when_the_job_is_over_and_the_gpu_is_free(monkeypatch):
    clock = [datetime(2026, 12, 26, 8, 0)]
    monkeypatch.setattr(pc, "room", lambda log=print: clock[0] >= datetime(2026, 12, 26, 9, 45))

    def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)

    assert pc.turn(SimpleNamespace(wait=True), sleep=sleep, now=lambda: clock[0])
    assert clock[0] == datetime(2026, 12, 26, 9, 45)


def test_one_command_goes_from_download_to_the_table(monkeypatch, tmp_path):
    done: list[str] = []
    works = {"way": 0}

    def attempt(args):
        done.append("try-safe" if args.safe else "try")
        return int(done.count("try") + done.count("try-safe") <= works["way"])

    monkeypatch.setattr(pc, "ROOT", tmp_path)
    monkeypatch.setattr(pc, "last_words", lambda *_a: None)
    monkeypatch.setattr(pc, "cmd_get", lambda a: done.append("get") or 0)
    monkeypatch.setattr(pc, "cmd_try", attempt)
    monkeypatch.setattr(pc, "cmd_measure", lambda a: done.append(
        "rivals" if getattr(a, "rivals_only", False) else "measure") or 0)
    for way, expected in enumerate([["get", "try", "measure"], ["get", "try", "try", "measure"],
                                    ["get", "try", "try", "try-safe", "measure"],
                                    ["get", "try", "try", "try-safe", "rivals"]]):
        done.clear()
        works["way"] = way
        assert pc.main(["all", "--yes"]) == 0
        assert done == expected
    monkeypatch.setattr(pc, "cmd_get", lambda a: 2)
    done.clear()
    assert pc.main(["all"]) == 2 and done == []


def test_the_short_trial_repeats_what_killed_it(monkeypatch, capsys):
    """長い測定の前に、落ちた並び（同じ画像を続けて聞く）を繰り返す。"""
    asked: list[tuple] = []

    def pointer(dies_at):
        asked.clear()

        def say(_ask, limit=0):
            if len(asked) == dies_at:
                raise JudgeUnavailable("つながりません")

        # PC では available() がいつも「頼まれたら起こす」と答える。生死はそれでは分からない
        backend = SimpleNamespace(say=say, available=lambda: (False, "on demand"))
        return SimpleNamespace(brain=SimpleNamespace(backend=backend),
                               confirm=lambda *a: asked.append(a))

    monkeypatch.setattr(pc, "last_words", lambda *_a: None)
    item = cb.load(cb.POSTING)[0][0]
    assert pc.survives(pointer(0), item, rounds=3) and len(asked) == 3
    assert not pc.survives(pointer(2), item, rounds=3)
    assert "2 回目で落ちました" in capsys.readouterr().out


def test_the_safe_way_covers_every_variant(tmp_path):
    path = pc.write_safe(tmp_path)
    assert path.parent.name == L.FOLDER
    for variant in pc.VARIANTS:
        assert L.find(variant, tmp_path).extra[-1] == "--no-op-offload"
        assert "--no-op-offload" not in L.find(variant).extra
