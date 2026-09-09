"""The real thing: a browser, real OCR, and the real mouse.

Skipped unless ``R10_LIVE=1``.  This test takes over the pointer and the
foreground window, so it must never run by accident as part of ``pytest``.

    python -m http.server 8010 -d fixtures/socia   # in another shell
    R10_LIVE=1 python -m pytest tests/test_live.py -q

Everything it needs beyond that — closing an old window, opening a fresh one
with a session, resetting the browser zoom — is done by tools/open_fixture.py,
because the zoom matters: at 100% the engine reads the tables but not the
buttons (docs/DECISIONS.md D-013).
"""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("R10_LIVE_BASE", "http://127.0.0.1:8010")

pytestmark = pytest.mark.skipif(
    os.environ.get("R10_LIVE") != "1",
    reason="実機テスト（マウスとウィンドウを操作します）。R10_LIVE=1 で有効",
)


@pytest.fixture(autouse=True)
def allow_real_input(monkeypatch):
    """本物の入力を、このファイルの中でだけ許す。

    r10.input は pytest の中から pyautogui へ降りるのを塞いでいる
    （docs/DECISIONS.md D-018）。ここはその塞ぎを意図して開ける唯一の場所で、
    開ける範囲もテスト 1 つ分に限る。同じ pytest の実行に紛れ込んだ他の
    テストまで扉が開いたままにはしない。
    """
    monkeypatch.setenv("R10_ALLOW_INPUT", "1")


def _fixture_is_served() -> bool:
    try:
        with urllib.request.urlopen(f"{BASE}/kintai.html", timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def open_page(page: str) -> None:
    """Put the practice system on ``page`` at a zoom the OCR can read.

    Called per test rather than once per module: a run navigates, so state
    never carries over.
    """
    if not _fixture_is_served():
        pytest.skip(f"{BASE} で練習用システムが動いていません")
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "open_fixture.py"),
         "--page", page, "--zoom", "5", "--base", BASE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        pytest.skip(f"練習用システムを開けません: {done.stdout}{done.stderr}")


def test_the_daily_calculation_runs_end_to_end():
    """Press the button on a real screen and read the result back."""
    from r10.cli import main

    open_page("menu.html")
    code = main([
        "run",
        str(ROOT / "elements" / "socia" / "attendance" / "日次計算" / "element.yaml"),
        "--yes",
    ])
    assert code == 0


def test_the_buttons_are_visible_to_ocr():
    """The regression banded OCR exists for: at 100% zoom these are invisible."""
    from r10 import ocr as ocr_module
    from r10 import window as win
    from r10.matching import find
    from r10.screen import Eyes

    open_page("kintai.html")
    info = win.find_window("socia")
    assert info is not None
    win.activate(info)
    screen = Eyes(ocr_module.select()).look(info.region)

    for label in ("対象日", "日次計算", "月次確定", "状態", "実働"):
        assert find(screen, label, region=info.region).ok, label
