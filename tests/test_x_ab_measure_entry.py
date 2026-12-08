"""The measurement entry point, the checked-in guard and a replacement browser."""

import importlib.util
import io
import json
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import accounts, cli, engine, window
from r10.input import Hands
from r10.types import Box, Screen


DATE = "20261201"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("measure", ROOT / "tools/x_ab_measure.py")
    measure = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(measure)
    metrics = tmp_path / "metrics"
    metrics.mkdir()
    (metrics / "posts.jsonl").write_text("\n".join(
        json.dumps({"date": DATE, "order": n, "request_id": f"r-{n}",
                    "x_url": f"https://x.com/fixture/status/{n}"})
        for n in range(1, 8)), encoding="utf-8")
    monkeypatch.setattr(measure, "METRICS", metrics)
    monkeypatch.setattr(measure, "R10_ACCOUNT", "x-fixture")
    monkeypatch.setenv("OPENCEO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("R10_X_ACCOUNT", raising=False)
    monkeypatch.delenv("R10_X_WORK_ID", raising=False)
    holds = tmp_path / "companies/default/account-holds.json"
    holds.parent.mkdir(parents=True)
    holds.write_text('{"holds":[]}', encoding="utf-8")
    registry = tmp_path / "accounts.json"
    monkeypatch.setenv("R10_ACCOUNTS", str(registry))
    accounts.save([accounts.Account(ref="x-fixture", platform="x", label="Fixture",
                                    handle="fixture")], registry)

    state = SimpleNamespace(opens=[], focuses=[], hands=[], children=[], failed_pages=set(),
                            check_after_shot="", screen="", reads=0, after_open=None)
    info = window.WindowInfo(1, "Fixture / X", (0, 0, 1000, 600), "chrome.exe")

    def open_window(account, url, **kwargs):
        assert account.ref == "x-fixture"
        state.opens.append(url)
        if state.after_open:
            state.after_open()
        if url.split("/")[-2] in state.failed_pages:
            raise accounts.WindowMixUp("fixture failed after opening")
        return info

    def focus(window_info):
        state.focuses.append(window_info.handle)
        return window_info

    def look(region, *, fresh):
        state.reads += 1
        return Screen.of([Box(state.screen or "Impressions", 50, 50, 100, 20),
                          Box("@fixture", 30, 550, 80, 18)])

    def save(path):
        path.write_bytes(b"fake screenshot" * 1_000)
        state.screen = state.check_after_shot

    eyes = SimpleNamespace(look=look, blink=lambda: None,
                           capturer=lambda _: SimpleNamespace(
                               image=SimpleNamespace(size=(1000, 600), save=save)))
    monkeypatch.setattr(accounts, "open_window", open_window)
    monkeypatch.setattr(window, "activate", focus)
    monkeypatch.setattr(window, "foreground_handle", lambda: 1)
    monkeypatch.setattr(window, "title_of", lambda _: info.title)
    monkeypatch.setattr(cli, "_build_eyes", lambda _: eyes)

    def runner(*args, **kwargs):
        made = engine.Runner(*args, **kwargs, sleeper=lambda _: None)
        state.hands.append(made.hands.actions)
        return made

    monkeypatch.setattr(cli, "Hands", lambda **_: Hands(dry=True))
    monkeypatch.setattr(cli, "Runner", runner)

    def child(command, *, env, **kwargs):
        assert command[1:5] == ["-X", "utf8", "-m", "r10.cli"]
        state.children.append(env["R10_X_WORK_ID"])
        with monkeypatch.context() as process, redirect_stdout(io.StringIO()) as stdout:
            process.setenv("R10_X_WORK_ID", env["R10_X_WORK_ID"])
            code = cli.main(command[5:])
        return subprocess.CompletedProcess(command, code, stdout.getvalue(), "")

    monkeypatch.setattr(measure.subprocess, "run", child)
    return measure, metrics, holds, state


def test_failed_page_consumes_budget_and_only_does_not_reset_it(rig, capsys):
    measure, metrics, _, state = rig
    state.failed_pages.add("2")
    assert measure.main(["--date", DATE, "--only", "r-1"]) == 0
    assert measure.main(["--date", DATE]) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["stopped"] == "page_limit"
    assert [url.split("/")[-2] for url in state.opens] == ["1", "2", "3", "4", "5"]
    assert not (metrics / "daily" / f"{DATE}-r-6.png").exists()
    assert measure.main(["--date", DATE, "--only", "r-7"]) == 0
    assert state.children == [f"x-ab-measure:{DATE}"] * 5
    assert len(state.opens) == 5


def test_two_failed_opens_stop_the_measurement(rig, capsys):
    measure, _, _, state = rig
    state.failed_pages.update({"1", "2"})
    assert measure.main(["--date", DATE]) == 1
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary["stopped"] == "failures_in_a_row"
    assert summary["failed"] == ["r-1", "r-2"] and summary["pages_opened"] == 2
    assert len(state.children) == len(state.opens) == 2


@pytest.mark.parametrize("record,reason", [
    (None, "safety_unavailable"),
    (b"\xff", "safety_unavailable"),
    (b"{}", "safety_unavailable"),
    (b'{"holds":[false]}', "safety_unavailable"),
    (b'{"holds":[{"account":"x/fixture","reason":"fixture","by":"test","since":"2026-12-08"}]}',
     "held"),
])
def test_initial_hold_record_is_checked_before_launching_a_child(rig, capsys, record, reason):
    measure, _, holds, state = rig
    if record is None:
        holds.unlink()
    else:
        holds.write_bytes(record)
    assert measure.main(["--date", DATE]) == 3
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["stopped"] == reason
    assert state.opens == state.focuses == state.children == state.hands == []
    assert state.reads == 0


def test_hold_added_during_open_blocks_focus_and_the_next_capture(rig, capsys):
    measure, _, holds, state = rig

    def add_hold():
        holds.write_text(json.dumps({"holds": [{"account": "x/fixture", "reason": "fixture",
                                               "by": "test", "since": "2026-12-08"}]}),
                         encoding="utf-8")

    state.after_open = add_hold
    assert measure.main(["--date", DATE]) == 3
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary["stopped"] == "held" and summary["pages_opened"] == 1
    assert len(state.children) == len(state.opens) == 1
    assert state.focuses == [] and state.hands == [[]]
    assert state.reads == 0


@pytest.mark.parametrize("screen", [
    "x.com/account/access", "Log in to X", "Scan code with a phone camera", "CAPTCHA",
])
def test_check_after_capture_quarantines_image_and_does_not_close_tab(rig, capsys, screen):
    measure, metrics, _, state = rig
    state.check_after_shot = screen
    assert measure.main(["--date", DATE]) == 3
    lines = capsys.readouterr().out.splitlines()
    markers = [line for line in lines if line.startswith("OPENCEO_ACCOUNT_HOLD ")]
    assert len(markers) == 1
    assert json.loads(markers[0].split(" ", 1)[1])["account"] == "x/fixture"
    assert json.loads(lines[-1])["stopped"] == "human_check"
    assert not (metrics / "daily" / f"{DATE}-r-1.png").exists()
    assert (metrics / "daily" / f"rejected-{DATE}" / f"{DATE}-r-1.png").exists()
    assert state.hands == [[]]
    assert measure.main(["--date", DATE, "--only", "r-2"]) == 3
    assert len(state.children) == len(state.opens) == 1
    assert "OPENCEO_ACCOUNT_HOLD " not in capsys.readouterr().out
