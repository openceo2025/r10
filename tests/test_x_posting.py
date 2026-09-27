"""X に投稿する — 違うアカウントで投稿しない、違う本文で投稿しない（D-063）。

実際の Chrome も X も使わない。窓の一覧・Chrome の起動・クリップボードを
差し替えて、仕組みだけを見る。

    登録簿の ref の完全一致でしかアカウントを引かない
    開いたタブの窓は「題名が変わった窓」で見分け、2 つ変わったら止まる
    @ID の照合は左下だけ、ひとかたまり全体で（@moru は @moru_novel ではない）
    投稿欄の中身は、コピーできなかったら読んだことにしない
    残っていたメンションで本文が変わっていたら、投稿の手前で止まる
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import accounts
from r10.engine import handles_in, load_scenario, validate
from r10.types import Box, Region

X_SKILL = Path(__file__).resolve().parents[1] / "elements" / "x" / "投稿する" / "element.yaml"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    where = tmp_path / "accounts.json"
    monkeypatch.setenv("R10_ACCOUNTS", str(where))
    accounts.add(accounts.Account(ref="x-openceo", platform="x", label="openceo",
                                  handle="openceo2025", profile="Profile 5"))
    accounts.add(accounts.Account(ref="x-moru", platform="x", label="moru",
                                  handle="moru", profile="Profile 1"))
    return where


# --- 登録簿 --------------------------------------------------------------------


def test_an_account_is_found_only_by_its_exact_ref(registry):
    assert accounts.get("x-openceo").handle == "openceo2025"
    assert accounts.get("openceo") is None  # 名前や @ID から推し量らない
    assert accounts.find("openceo（@openceo2025）", "x").ref == "x-openceo"


def test_a_broken_entry_is_refused_with_the_reason(registry):
    with pytest.raises(accounts.AccountError) as caught:
        accounts.add(accounts.Account(ref="bad ref", platform="x", label="",
                                      handle="@x", profile=""))
    text = str(caught.value)
    assert "ref" in text and "@ を付けない" in text and "profile" in text


def test_chrome_profiles_are_read_from_local_state_names_only(tmp_path):
    (tmp_path / "Local State").write_text(
        '{"profile": {"info_cache": {"Profile 5": {"name": "openceo"},'
        ' "Default": {"name": "ユーザー 1", "user_name": "a@example.com"}}}}',
        encoding="utf-8")
    found = accounts.chrome_profiles(tmp_path)
    assert [(p.folder, p.name) for p in found] == [("Default", "ユーザー 1"),
                                                   ("Profile 5", "openceo")]


def test_only_https_urls_are_opened(registry, monkeypatch):
    monkeypatch.setattr(accounts, "chrome_exe", lambda: Path("chrome.exe"))
    with pytest.raises(accounts.AccountError):
        accounts.open_url(accounts.get("x-openceo"), "file:///C:/secret.txt")


# --- @ID の照合 ----------------------------------------------------------------


REGION = Region(0, 0, 1920, 1040)


def test_the_handle_is_read_only_from_the_account_corner():
    boxes = [Box("openceo@0PenCe02025", 392, 974, 109, 32),   # 左下（本人）
             Box("Starlink @Starlink", 700, 700, 150, 20)]    # タイムライン
    assert handles_in(boxes, REGION) == ["0PenCe02025"]


def test_lookalike_letters_match_but_a_longer_handle_does_not():
    from r10.engine import _same_handle

    assert _same_handle("openceo2025", ["0PenCe02025"])  # 実測の読み崩れ
    assert not _same_handle("openceo2024", ["0PenCe02025"])
    assert not _same_handle("moru", ["moru_novel"])  # ひとかたまり全体で比べる


# --- 手順として ----------------------------------------------------------------


def _windows(monkeypatch, frames):
    """list_windows が呼ばれるたびに、次の窓の一覧を返す。"""
    import r10.window as win

    state = {"i": 0}

    def listing():
        index = min(state["i"], len(frames) - 1)
        state["i"] += 1
        return frames[index]

    monkeypatch.setattr(win, "list_windows", listing)
    monkeypatch.setattr(win, "foreground_handle", lambda: 0)


def _window(handle, title):
    import r10.window as win

    return win.WindowInfo(handle, title, (0, 0, 1920, 1040), "chrome.exe")


def _run(tmp_path, text, *, clipboard="", screen=(), opened=None, **inputs):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda _n: list(screen))
    hands.clipboard = clipboard
    scenario = load_scenario(write(tmp_path, text))
    return runner.run(scenario, inputs), hands


BROWSER = """
name: t.x
title: t
steps:
  - browser:
      account: "${input.アカウント}"
      url: https://x.com/compose/post
"""


def test_the_window_that_changed_title_is_the_one_taken(tmp_path, registry, monkeypatch):
    opened: list = []
    monkeypatch.setattr(accounts, "open_url", lambda account, url: opened.append(
        (account.profile, url)))
    _windows(monkeypatch, [
        [_window(1, "(1) Home / X - Google Chrome"), _window(2, "nicchi / X - Google Chrome")],
        [_window(1, "x.com/compose/post - Google Chrome"),
         _window(2, "nicchi / X - Google Chrome")],
    ])
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-openceo")
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert opened == [("Profile 5", "https://x.com/compose/post")]
    assert outcome.reads["アカウント"]["handle"] == "openceo2025"


def test_two_windows_changing_at_once_stops_the_run(tmp_path, registry, monkeypatch):
    monkeypatch.setattr(accounts, "open_url", lambda account, url: None)
    _windows(monkeypatch, [
        [_window(1, "A / X - Google Chrome"), _window(2, "B / X - Google Chrome")],
        [_window(1, "C / X - Google Chrome"), _window(2, "D / X - Google Chrome")],
    ])
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-openceo")
    assert not outcome.ok and "決められない" in outcome.failed[0].detail


def test_an_unregistered_account_stops_before_opening_anything(tmp_path, registry,
                                                               monkeypatch):
    opened: list = []
    monkeypatch.setattr(accounts, "open_url", lambda *a: opened.append(a))
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-someone")
    assert not outcome.ok and outcome.failed[0].reason == "no_account"
    assert opened == []


CHECK = """
name: t.check
title: t
steps:
  - paste: "${input.本文}"
  - copy: 入力欄の中身
  - verify:
      入力欄の中身: "${input.本文}"
  - key: ctrl+enter
"""


def test_the_text_in_the_box_must_equal_the_body_before_posting(tmp_path):
    outcome, hands = _run(tmp_path, CHECK, clipboard="投稿テスト\r\n", 本文="投稿テスト")
    assert outcome.ok  # 改行のそろえと末尾の改行は許す
    assert ("key", "ctrl+enter") in hands.actions


def test_a_leftover_mention_stops_the_post(tmp_path):
    """前の名残で「@someone 投稿テスト」になっていたら、投稿しない。"""
    outcome, hands = _run(tmp_path, CHECK, clipboard="@someone 投稿テスト",
                          本文="投稿テスト")
    assert not outcome.ok and outcome.failed[0].reason == "verify_failed"
    assert ("key", "ctrl+enter") not in hands.actions


def test_a_copy_that_did_not_happen_is_not_read_as_the_box(monkeypatch):
    """クリップボードが目印のままなら、コピーできなかったと言う。"""
    import pyperclip

    import r10.input as input_module
    from r10.input import Hands, InputError

    board = {"text": ""}
    monkeypatch.setattr(pyperclip, "copy", lambda text: board.update(text=text))
    monkeypatch.setattr(pyperclip, "paste", lambda: board["text"])
    monkeypatch.setattr(input_module, "_gui", lambda: SimpleNamespace(
        hotkey=lambda *a: None, press=lambda *a: None))
    monkeypatch.setattr(input_module.time, "sleep", lambda _s: None)
    with pytest.raises(InputError):
        Hands(dry=False).copy_all()


# --- 作った X のスキル ----------------------------------------------------------


def test_the_x_skill_is_written_so_the_checks_pass():
    scenario = load_scenario(X_SKILL)
    assert not [d for d in validate(scenario) if d.severity == "error"]
    verbs = [step.verb for step in scenario.steps]
    # 開く → 照合 → 消す → 貼る → 読む → 確かめる → 人に確かめる → 投稿 → 確かめる
    assert verbs.index("browser") < verbs.index("verify_account") < verbs.index("paste")
    assert verbs.index("copy") < verbs.index("verify") < verbs.index("confirm")
    assert "click" not in verbs  # 「Post」は画面に 2 つある。押さずに Ctrl+Enter


def test_an_input_marked_as_account_asks_with_the_registered_choices(registry):
    from datetime import datetime

    from r10.program import AskFor, default_value

    assert default_value("アカウント(x)", datetime.now()) == AskFor("account", "x")
    assert default_value("聞く", datetime.now()) == AskFor("text")
    assert [a.choice for a in accounts.for_platform("x")] == [
        "openceo（@openceo2025）", "moru（@moru）"]
