"""アプリを人の呼び名で引く。窓を 1 つに決める。"""

from __future__ import annotations

import pytest

from r10 import apps
from r10.window import WindowInfo, pick


# --- 呼び名から引く ---------------------------------------------------------


def test_a_url_is_left_alone():
    got = apps.resolve("http://example.invalid/x")
    assert got is not None and got.kind == "url"


def test_a_real_path_is_used_as_is(tmp_path):
    exe = tmp_path / "app.exe"
    exe.write_bytes(b"")
    got = apps.resolve(str(exe))
    assert got is not None and got.kind == "file" and got.target == str(exe)


def test_an_installed_app_is_found_by_the_name_a_person_uses(monkeypatch):
    """表示名が違っても、人の呼び名で引けること。

    実測: Codex は表示名「ChatGPT」、AppID `OpenAI.Codex_...`。人は Codex と
    しか呼ばないので、そちらから引けないと届かない（D-034）。
    """
    monkeypatch.setattr(apps, "_installed",
                        [("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App")])
    monkeypatch.setattr(apps, "shortcuts", lambda: [])
    got = apps.resolve("Codex")
    assert got is not None and got.kind == "appid"
    assert got.label == "ChatGPT"
    assert "OpenAI.Codex" in got.target


def test_the_display_name_works_too(monkeypatch):
    monkeypatch.setattr(apps, "_installed", [("ChatGPT", "OpenAI.Codex_x!App")])
    monkeypatch.setattr(apps, "shortcuts", lambda: [])
    assert apps.resolve("ChatGPT").kind == "appid"


def test_nothing_matching_returns_nothing(monkeypatch):
    monkeypatch.setattr(apps, "_installed", [])
    monkeypatch.setattr(apps, "shortcuts", lambda: [])
    assert apps.resolve("ぜんぜん無いもの") is None


def test_near_misses_are_offered(monkeypatch):
    monkeypatch.setattr(apps, "_installed",
                        [("ChatGPT", "OpenAI.Codex_x!App"), ("メモ帳", "Notepad")])
    monkeypatch.setattr(apps, "shortcuts", lambda: [])
    assert "ChatGPT" in apps.candidates("codex いろいろ")


# --- 窓を 1 つに決める -------------------------------------------------------


def window(title: str, process: str, width: int = 1900, height: int = 1000):
    return WindowInfo(hash(title) & 0xFFFF, title, (0, 0, width, height), process)


def test_one_candidate_is_taken():
    got, note = pick([window("Codex", "ChatGPT.exe")])
    assert got is not None and note == ""


def test_windows_of_different_apps_are_refused():
    """間違った窓を前面に出して打ち続けるのは、押し間違いより悪い。"""
    got, note = pick([window("Codex", "ChatGPT.exe"),
                      window("Codex - Chrome", "chrome.exe")])
    assert got is None
    assert "別のアプリの窓が混ざっています" in note


def test_several_windows_of_one_app_pick_the_biggest_and_say_so():
    """Chrome を 5 枚開いているのは日常。ここで止めると使えない。"""
    got, note = pick([window("小さい", "chrome.exe", 800, 600),
                      window("大きい", "chrome.exe", 1900, 1000)])
    assert got.title == "大きい"
    assert "2 個のうち" in note


def test_a_minimised_window_loses_to_a_visible_one_of_the_same_app():
    got, _ = pick([window("引っ込んでいる", "chrome.exe", 160, 28),
                   window("見えている", "chrome.exe", 900, 600)])
    assert got.title == "見えている"


def test_a_minimised_window_is_still_taken_when_it_is_the_only_one():
    """r10 を見ている時点で対象が引っ込んでいるのは普通のこと（D-031）。"""
    got, _ = pick([window("引っ込んでいる", "ChatGPT.exe", 160, 28)])
    assert got is not None


def test_nothing_to_pick_says_so():
    got, note = pick([])
    assert got is None and "候補がありません" in note
