"""Scenario loading, checking and running, without a screen.

The screen is supplied by a scripted OCR engine whose output changes after the
click, so a whole scenario — navigate, type, press, wait, read, verify — runs
deterministically on any machine.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10.engine import (
    Runner,
    Scenario,
    ScenarioError,
    Status,
    Step,
    flatten,
    load_scenario,
    validate,
)
from r10.input import Hands, InputError
from r10.ocr.replay import Scripted
from r10.screen import Eyes, Frame
from r10.types import Box

NOW = datetime(2026, 9, 5)


# --- a screen that changes when the button is pressed -----------------------


HEADER = [
    Box("日付", 40, 200, 40, 20),
    Box("状態", 200, 200, 40, 20),
    Box("実働", 360, 200, 40, 20),
]


def calendar(status_for_5: str, message: str | None = None) -> list[Box]:
    boxes = [
        Box("勤務表（当月）", 20, 100, 120, 22),
        Box("対象日", 30, 150, 60, 20),
        Box("日次計算", 300, 150, 80, 24),
        *HEADER,
        Box("9/4", 30, 240, 40, 20),
        Box("本確", 190, 240, 40, 20),
        Box("8:15", 350, 240, 50, 20),
        Box("9/5", 30, 280, 40, 20),
        Box(status_for_5, 190, 280, 60, 20),
        Box("8:15", 350, 280, 50, 20),
    ]
    if message:
        boxes.append(Box(message, 30, 330, 200, 20))
    return boxes


def fake_capture(region=None) -> Frame:
    return Frame(SimpleNamespace(width=800, height=600), (0, 0))


def build(script, *, dry=False, **kw) -> tuple[Runner, Hands]:
    eyes = Eyes(Scripted(script), capturer=fake_capture)
    # 手は**必ず**不活性にする。dry はランナーの意味論（未検証で通す）を切り替える
    # ためだけのもので、手の話ではない。ここを dry=dry にしていたせいで、テストを
    # 回すたびに本物の画面を押して 9/5 と打っていた（docs/DECISIONS.md D-018）。
    hands = Hands(dry=True)
    # A counted clock: waits reach their deadline after a few polls instead of
    # spending real seconds, so the suite stays fast.
    ticks = iter(range(0, 10_000))
    runner = Runner(
        eyes,
        hands,
        dry=dry,
        clock=lambda: float(next(ticks)),
        sleeper=lambda _: None,
        activate_windows=False,
        ask=lambda label: "02286",
        now=NOW,
        **kw,
    )
    return runner, hands


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


SCENARIO = """
name: attendance.daily.calculate
title: 勤怠 日次処理
inputs:
  targetDate: {type: date, default: "${today}"}
outputs:
  status:
steps:
  - say: 対象日の欄を押す
    click_near: {text: "対象日", side: right}
  - say: 日付を入れる
    type: "${input.targetDate:M/D}"
  - say: 実行する
    click: "日次計算"
  - say: 完了を待つ
    wait: "計算が完了しました"
  - say: 状態を読む
    read:
      status:
        in_row: {text: "${input.targetDate:M/D}", column: "日付"}
        column: "状態"
        expect: [未処理, 仮確, 本確]
  - say: 確認する
    verify: {status: "本確"}
"""


def test_a_whole_scenario_runs(tmp_path: Path):
    path = write(tmp_path, "daily.yaml", SCENARIO)
    # Before the click the row says 未処理; afterwards 本確 plus the message.
    script = lambda n: calendar("未処理") if n <= 3 else calendar("本確", "計算が完了しました")
    runner, hands = build(script)

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs == {"status": "本確"}
    kinds = [kind for kind, _ in hands.actions]
    assert kinds == ["click", "type", "click"]
    assert ("type", "9/5") in hands.actions


def test_verify_failure_points_at_the_business_not_the_scenario(tmp_path: Path):
    path = write(tmp_path, "daily.yaml", SCENARIO)
    # The button was pressed but the status never changed.
    script = lambda n: calendar("未処理", "計算が完了しました" if n > 3 else None)
    runner, _ = build(script)

    result = runner.run(load_scenario(path))
    assert not result.ok
    detail = result.failed[0].detail
    assert "期待「本確」" in detail and "実際「未処理」" in detail
    assert "業務処理側" in detail


def test_a_read_refuses_a_value_outside_its_catalogue(tmp_path: Path):
    path = write(tmp_path, "daily.yaml", SCENARIO)
    script = lambda n: calendar("エラー", "計算が完了しました") if n > 3 else calendar("未処理")
    runner, _ = build(script)

    result = runner.run(load_scenario(path))
    assert not result.ok
    assert "判定できません" in result.failed[0].detail


def test_dry_run_never_touches_the_machine(tmp_path: Path):
    path = write(tmp_path, "daily.yaml", SCENARIO)
    runner, hands = build(lambda n: calendar("未処理"), dry=True)

    result = runner.run(load_scenario(path))
    assert all(kind in ("click", "type") for kind, _ in hands.actions)
    assert hands.dry
    # The screen never advances in a dry run, so the wait is reported as
    # unverifiable rather than as a failure.
    statuses = {o.step.say: o.status for o in result.outcomes}
    assert statuses["完了を待つ"] is Status.UNCHECKED
    assert statuses["確認する"] is Status.UNCHECKED
    assert not result.failed


# --- fragments --------------------------------------------------------------


def test_uses_expands_a_fragment_in_place(tmp_path: Path):
    write(
        tmp_path,
        "fragments/session.yaml",
        "name: session\nsteps:\n  - say: 前面にする\n    click: \"socia\"\n",
    )
    path = write(
        tmp_path,
        "main/run.yaml",
        "name: main\nsteps:\n  - uses: fragments/session.yaml\n  - click: \"次へ\"\n",
    )
    steps = flatten(load_scenario(path))
    assert [s.verb for s in steps] == ["click", "click"]
    assert steps[0].say == "前面にする"
    assert [s.index for s in steps] == [1, 2]


def test_a_modifier_on_uses_reaches_the_fragment(tmp_path: Path):
    write(tmp_path, "fragments/f.yaml", "name: f\nsteps:\n  - click: \"a\"\n")
    path = write(
        tmp_path,
        "main.yaml",
        "name: m\nsteps:\n  - uses: fragments/f.yaml\n    in_section: \"明細\"\n",
    )
    steps = flatten(load_scenario(path))
    assert steps[0].modifiers["in_section"] == "明細"


def test_a_fragment_cycle_is_refused(tmp_path: Path):
    write(tmp_path, "a.yaml", "name: a\nsteps:\n  - uses: b.yaml\n")
    write(tmp_path, "b.yaml", "name: b\nsteps:\n  - uses: a.yaml\n")
    with pytest.raises(ScenarioError) as exc:
        flatten(load_scenario(tmp_path / "a.yaml"))
    assert "循環" in str(exc.value)


def test_a_missing_fragment_lists_where_it_looked(tmp_path: Path):
    path = write(tmp_path, "main.yaml", "name: m\nsteps:\n  - uses: nope.yaml\n")
    with pytest.raises(ScenarioError) as exc:
        flatten(load_scenario(path))
    assert "探した場所" in str(exc.value)


# --- static checks ----------------------------------------------------------


def test_a_step_without_a_verb_lists_the_verbs(tmp_path: Path):
    path = write(tmp_path, "m.yaml", "name: m\nsteps:\n  - say: なにもしない\n")
    with pytest.raises(ScenarioError) as exc:
        load_scenario(path)
    assert "動詞がありません" in str(exc.value)


def test_two_verbs_in_one_step_is_refused(tmp_path: Path):
    path = write(tmp_path, "m.yaml", "name: m\nsteps:\n  - click: a\n    type: b\n")
    with pytest.raises(ScenarioError) as exc:
        load_scenario(path)
    assert "動詞が複数" in str(exc.value)


def test_window_is_a_modifier_when_another_verb_is_present(tmp_path: Path):
    path = write(tmp_path, "m.yaml", "name: m\nsteps:\n  - click: a\n    window: W\n")
    steps = load_scenario(path).steps
    assert steps[0].verb == "click" and steps[0].modifiers["window"] == "W"


def test_outputs_must_be_produced_by_a_read(tmp_path: Path):
    path = write(
        tmp_path, "m.yaml", "name: m\noutputs:\n  status:\nsteps:\n  - click: a\n"
    )
    scenario = load_scenario(path)
    problems = validate(scenario, scenario.steps)
    assert any(d.severity == "error" and "status" in d.message for d in problems)


def test_a_dated_row_without_a_section_is_warned_about(tmp_path: Path):
    path = write(
        tmp_path,
        "m.yaml",
        'name: m\noutputs:\n  s:\nsteps:\n  - read:\n      s:\n'
        '        in_row: "${today:M/D}"\n        column: "状態"\n',
    )
    scenario = load_scenario(path)
    problems = validate(scenario, scenario.steps)
    assert any(d.severity == "warning" and "in_section" in d.message for d in problems)


def test_sleep_is_allowed_but_discouraged(tmp_path: Path):
    path = write(tmp_path, "m.yaml", "name: m\nsteps:\n  - sleep: 2\n")
    scenario = load_scenario(path)
    problems = validate(scenario, scenario.steps)
    assert any("wait" in d.message for d in problems)


def test_unknown_modifier_is_an_error(tmp_path: Path):
    path = write(tmp_path, "m.yaml", "name: m\nsteps:\n  - click: a\n    whenever: b\n")
    scenario = load_scenario(path)
    problems = validate(scenario, scenario.steps)
    assert any(d.severity == "error" and "whenever" in d.message for d in problems)


# --- modifiers --------------------------------------------------------------


def test_when_visible_skips_the_step():
    runner, hands = build(lambda n: [Box("メニュー", 10, 10, 60, 20)])
    step = Step("click", "メニュー", {"when_visible": "ログイン"}, 1)
    status, detail = runner._execute(step)
    assert status is Status.SKIPPED and not hands.actions


def test_unless_visible_runs_when_the_marker_is_absent():
    runner, hands = build(lambda n: [Box("メニュー", 10, 10, 60, 20)])
    step = Step("click", "メニュー", {"unless_visible": "ログイン"}, 1)
    status, _ = runner._execute(step)
    assert status is Status.OK and hands.actions


def test_optional_lets_the_run_continue(tmp_path: Path):
    path = write(
        tmp_path,
        "m.yaml",
        'name: m\nsteps:\n  - say: 出ないかもしれない\n    wait: "処理中"\n'
        "    optional: true\n  - click: \"次へ\"\n",
    )
    runner, hands = build(lambda n: [Box("次へ", 10, 10, 40, 20)])
    result = runner.run(load_scenario(path))
    assert result.ok
    assert result.outcomes[0].status is Status.SKIPPED
    assert ("click", (30, 20, 1)) in hands.actions


def test_retry_gives_the_screen_another_chance():
    screens = [
        [Box("待って", 10, 10, 60, 20)],
        [Box("待って", 10, 10, 60, 20)],
        [Box("完了", 10, 10, 40, 20)],
    ]
    runner, _ = build(lambda n: screens[min(n - 1, len(screens) - 1)])
    step = Step("click", "完了", {"retry": 3}, 1)
    status, _ = runner._execute(step)
    assert status is Status.OK


def test_click_relocates_a_field_that_moved_after_wait():
    # note loads its header after the title placeholder first appears. The
    # successful wait must not lend its old coordinates to the next click.
    runner, hands = build(lambda n: [Box("記事タイトル", 660, 211 if n == 1 else 321, 196, 20)])
    runner._execute(Step("wait", "記事タイトル", {}, 1))
    runner._execute(Step("click", "記事タイトル", {}, 2))
    assert hands.actions == [("click", (758, 331, 1))]


def test_click_refuses_a_target_that_disappeared_after_wait():
    runner, hands = build(lambda n: [Box("投稿する", 660, 211, 196, 20)] if n == 1 else [])
    runner._execute(Step("wait", "投稿する", {}, 1))
    with pytest.raises(Exception, match="投稿する"):
        runner._execute(Step("click", "投稿する", {}, 2))
    assert hands.actions == []


def test_confirm_can_stop_the_run():
    runner, hands = build(lambda n: [], confirm=lambda _: False)
    step = Step("confirm", "保存します", {}, 1)
    with pytest.raises(Exception) as exc:
        runner._execute(step)
    assert "中止" in str(exc.value)


# --- input ------------------------------------------------------------------


def test_typing_japanese_is_refused_with_the_fix_named():
    hands = Hands(dry=True)
    with pytest.raises(InputError) as exc:
        hands.type_text("こんにちは")
    assert "paste" in str(exc.value)


def test_ascii_typing_is_recorded():
    hands = Hands(dry=True)
    hands.type_text("9/5")
    assert hands.actions == [("type", "9/5")]


def test_paste_image_is_recorded_with_its_path(tmp_path: Path):
    image = tmp_path / "挿絵.png"
    image.write_bytes(b"dry run: the file is checked but never opened")
    path = write(tmp_path, "with-image.yaml", f"""
name: note.image
title: 画像を貼る
steps:
  - say: 本文の先頭に挿絵を貼る
    paste_image: "{image.as_posix()}"
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert hands.actions == [("paste_image", str(image))]


def test_paste_image_resolves_a_relative_path_next_to_the_scenario(tmp_path: Path):
    image = tmp_path / "illustrations" / "escalator.png"
    image.parent.mkdir()
    image.write_bytes(b"dry run")
    path = write(tmp_path, "with-image.yaml", """
name: note.image
title: 画像を貼る
steps:
  - say: 手順のファイルの隣の画像を貼る
    paste_image: {path: illustrations/escalator.png}
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert hands.actions == [("paste_image", str(image))]


def test_paste_image_refuses_a_missing_file(tmp_path: Path):
    path = write(tmp_path, "with-image.yaml", """
name: note.image
title: 画像を貼る
steps:
  - say: 無い画像を貼る
    paste_image: illustrations/missing.png
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert not result.ok
    assert result.failed[0].reason == "not_found"
    assert "ありません" in result.failed[0].detail
    assert hands.actions == []


def test_paste_image_needs_a_path():
    scenario = Scenario(
        "note.image", "画像を貼る", "", {}, {}, {},
        [
            Step("paste_image", {"path": ""}, {}, 1),
            Step("paste_image", "", {}, 2),
            Step("paste_image", {"file": "x.png"}, {}, 3),
        ],
    )
    messages = [d.message for d in validate(scenario) if d.severity == "error"]
    assert any("パス" in message for message in messages)
    assert any("不明なキー: file" in message for message in messages)


# --- タブを閉じる（close_tab）とファイルを選ぶ（choose_file） -----------------


def _browser_window():
    from r10.window import WindowInfo
    return WindowInfo(11, "記事編集 | note", (0, 0, 800, 600))


def _dialog_window():
    from r10.window import WindowInfo
    return WindowInfo(22, "このサイトを離れますか？", (100, 100, 500, 300))


def test_close_tab_closes_when_no_confirm_dialog_appears(tmp_path: Path, monkeypatch):
    from r10 import window as win

    browser = _browser_window()
    monkeypatch.setattr(win, "list_windows", lambda: [browser])
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    path = write(tmp_path, "close.yaml", """
name: note.close
title: タブを閉じる
steps:
  - say: タブを閉じる
    close_tab:
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert hands.actions == [("key", "ctrl+w")]
    assert "確認は出なかった" in result.outcomes[0].detail


def test_close_tab_presses_leave_inside_the_confirm_dialog(tmp_path: Path,
                                                           monkeypatch):
    from r10 import window as win

    browser, dialog = _browser_window(), _dialog_window()
    state = {"closed": False}

    def list_windows():
        return [browser] if state["closed"] else [browser, dialog]

    monkeypatch.setattr(win, "list_windows", list_windows)
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    monkeypatch.setattr(win, "foreground_handle", lambda: dialog.handle)
    path = write(tmp_path, "close.yaml", """
name: note.close
title: タブを閉じる
steps:
  - say: タブを閉じる（離れる確認が出る）
    close_tab:
""")
    runner, hands = build(lambda n: [
        Box("このサイトを離れますか？", 150, 130, 200, 20),
        Box("キャンセル", 300, 220, 80, 24),
        Box("離れる", 420, 220, 60, 24),
    ])
    original = hands.click

    def click(x, y, **kwargs):
        state["closed"] = True
        original(x, y, **kwargs)

    hands.click = click

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert hands.actions == [("key", "ctrl+w"), ("click", (450, 232, 1))]
    assert "「離れる」" in result.outcomes[0].detail


def test_close_tab_presses_the_real_chrome_leave_button(tmp_path: Path,
                                                        monkeypatch):
    """Chrome の日本語の確認では、ボタンは「このページを離れる」（2026-10-19）。"""
    from r10 import window as win

    browser, dialog = _browser_window(), _dialog_window()
    state = {"closed": False}

    def list_windows():
        return [browser] if state["closed"] else [browser, dialog]

    monkeypatch.setattr(win, "list_windows", list_windows)
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    monkeypatch.setattr(win, "foreground_handle", lambda: dialog.handle)
    path = write(tmp_path, "close.yaml", """
name: note.close
title: タブを閉じる
steps:
  - say: タブを閉じる（このページを離れる）
    close_tab:
""")
    runner, hands = build(lambda n: [
        Box("このサイトを離れますか?", 150, 130, 200, 20),
        Box("行った変更が保存されない可能性があります。", 150, 170, 260, 20),
        Box("キャンセル", 300, 220, 80, 24),
        Box("このページを離れる", 400, 220, 140, 24),
    ])
    original = hands.click

    def click(x, y, **kwargs):
        state["closed"] = True
        original(x, y, **kwargs)

    hands.click = click

    result = runner.run(load_scenario(path))

    assert result.ok, [o.detail for o in result.failed]
    assert hands.actions == [("key", "ctrl+w"), ("click", (470, 232, 1))]
    assert "「このページを離れる」" in result.outcomes[0].detail


def test_close_tab_stops_without_escape_when_leave_is_missing(tmp_path: Path,
                                                              monkeypatch):
    from r10 import window as win

    browser, dialog = _browser_window(), _dialog_window()
    monkeypatch.setattr(win, "list_windows", lambda: [browser, dialog])
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    monkeypatch.setattr(win, "foreground_handle", lambda: dialog.handle)
    path = write(tmp_path, "close.yaml", """
name: note.close
title: タブを閉じる
steps:
  - say: タブを閉じる（離れるが読めない）
    close_tab:
""")
    runner, hands = build(lambda n: [
        Box("このサイトを離れますか？", 150, 130, 200, 20),
        Box("キャンセル", 300, 220, 80, 24),
    ])

    result = runner.run(load_scenario(path))

    assert not result.ok
    assert result.failed[0].reason == "not_found"
    assert "タブは開いたまま" in result.failed[0].detail
    assert hands.actions == [("key", "ctrl+w")]  # Escape は押さない


def test_close_tab_in_dry_mode_touches_nothing(tmp_path: Path, monkeypatch):
    from r10 import window as win

    called: list[str] = []
    monkeypatch.setattr(win, "list_windows", lambda: called.append("list") or [])
    path = write(tmp_path, "close.yaml", """
name: note.close
title: タブを閉じる
steps:
  - say: タブを閉じる
    close_tab:
""")
    runner, hands = build(lambda n: [], dry=True)

    result = runner.run(load_scenario(path))

    assert result.ok
    assert hands.actions == []
    assert called == []
    assert "dry" in result.outcomes[0].detail


def test_choose_file_pastes_the_path_into_the_native_dialog(tmp_path: Path,
                                                            monkeypatch):
    from r10 import window as win

    image = tmp_path / "headers" / "escalator.png"
    image.parent.mkdir()
    image.write_bytes(b"dry run: the file is checked but never opened")
    browser, dialog = _browser_window(), win.WindowInfo(
        33, "ファイルを開く", (100, 100, 600, 400))
    calls = {"n": 0}

    def list_windows():
        calls["n"] += 1
        return [dialog] if calls["n"] == 1 else []

    monkeypatch.setattr(win, "foreground_handle", lambda: dialog.handle)
    monkeypatch.setattr(win, "title_of", lambda handle: dialog.title)
    monkeypatch.setattr(win, "list_windows", list_windows)
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    runner, hands = build(lambda n: [])
    runner.window_handle = browser.handle
    runner.window_title = browser.title
    runner.capture_region = browser.region
    step = Step("choose_file", "headers/escalator.png", {}, 1,
                file=tmp_path / "choose.yaml")

    status, detail = runner._dispatch(step)

    assert status is Status.OK, detail
    assert hands.actions == [
        ("key", "alt+n"), ("key", "ctrl+a"), ("paste", str(image)),
        ("key", "enter"),
    ]
    # 直前のブラウザの窓と撮る範囲に戻っている
    assert runner.window_handle == browser.handle
    assert runner.capture_region == browser.region


def test_choose_file_pastes_an_absolute_path_even_from_a_relative_scenario(
        tmp_path: Path, monkeypatch):
    """窓は自分のフォルダを基準にパスを解くので、相対パスは絶対にして貼る。

    2026-10-19 の実機で、相対パスのまま貼って「パスが存在しません」で
    止まった（窓は別のフォルダを見ていた）。
    """
    from r10 import window as win

    image = tmp_path / "headers" / "escalator.png"
    image.parent.mkdir()
    image.write_bytes(b"dry run: the file is checked but never opened")
    browser, dialog = _browser_window(), win.WindowInfo(
        33, "ファイルを開く", (100, 100, 600, 400))
    calls = {"n": 0}

    def list_windows():
        calls["n"] += 1
        return [dialog] if calls["n"] == 1 else []

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(win, "foreground_handle", lambda: dialog.handle)
    monkeypatch.setattr(win, "title_of", lambda handle: dialog.title)
    monkeypatch.setattr(win, "list_windows", list_windows)
    monkeypatch.setattr(win, "activate", lambda info, **kw: info)
    runner, hands = build(lambda n: [])
    step = Step("choose_file", "headers/escalator.png", {}, 1,
                file=Path("choose.yaml"))

    status, detail = runner._dispatch(step)

    assert status is Status.OK, detail
    pasted = next(action for action in hands.actions if action[0] == "paste")
    assert Path(pasted[1]).is_absolute()
    assert Path(pasted[1]) == image.resolve()


def test_choose_file_refuses_when_the_front_window_is_not_a_file_dialog(
        tmp_path: Path, monkeypatch):
    from r10 import window as win

    image = tmp_path / "header.png"
    image.write_bytes(b"dry run")
    browser = _browser_window()
    monkeypatch.setattr(win, "foreground_handle", lambda: browser.handle)
    monkeypatch.setattr(win, "title_of", lambda handle: browser.title)
    monkeypatch.setattr(win, "list_windows", lambda: [browser])
    path = write(tmp_path, "choose.yaml", """
name: note.choose
title: ファイルを選ぶ
steps:
  - say: 見出し画像を選ぶ
    choose_file: header.png
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert not result.ok
    assert result.failed[0].reason == "wrong_window"
    assert "ファイル選択のダイアログではありません" in result.failed[0].detail
    assert hands.actions == []  # 推測でキーを送らない


def test_choose_file_refuses_a_missing_file(tmp_path: Path):
    path = write(tmp_path, "choose.yaml", """
name: note.choose
title: ファイルを選ぶ
steps:
  - say: 無い画像を選ぶ
    choose_file: illustrations/missing.png
""")
    runner, hands = build(lambda n: [])

    result = runner.run(load_scenario(path))

    assert not result.ok
    assert result.failed[0].reason == "not_found"
    assert hands.actions == []


def test_choose_file_in_dry_mode_touches_nothing(tmp_path: Path, monkeypatch):
    from r10 import window as win

    image = tmp_path / "header.png"
    image.write_bytes(b"dry run")
    called: list[str] = []
    monkeypatch.setattr(win, "list_windows", lambda: called.append("list") or [])
    path = write(tmp_path, "choose.yaml", """
name: note.choose
title: ファイルを選ぶ
steps:
  - say: 見出し画像を選ぶ
    choose_file: header.png
""")
    runner, hands = build(lambda n: [], dry=True)

    result = runner.run(load_scenario(path))

    assert result.ok
    assert hands.actions == []
    assert called == []
    assert "dry" in result.outcomes[0].detail


def test_shot_saves_the_current_screen_beside_the_scenario(tmp_path: Path):
    from PIL import Image

    path = write(tmp_path, "shot.yaml", """
name: note.shot
title: 画面を残す
steps:
  - say: いまの画面を残す
    shot: check/画面.png
""")
    runner, hands = build(lambda n: [])
    runner.eyes.capturer = lambda region: Frame(
        Image.new("RGB", (800, 600), "white"), (0, 0))

    result = runner.run(load_scenario(path))

    assert result.ok, result.failed[0].detail if result.failed else result
    out = tmp_path / "check" / "画面.png"
    with Image.open(out) as image:
        assert image.size == (800, 600)


def test_shot_in_dry_mode_writes_nothing(tmp_path: Path):
    path = write(tmp_path, "shot.yaml", """
name: note.shot
title: 画面を残す
steps:
  - say: いまの画面を残す
    shot: check/画面.png
""")
    runner, hands = build(lambda n: [], dry=True)

    result = runner.run(load_scenario(path))

    assert result.ok
    assert not (tmp_path / "check" / "画面.png").exists()
    assert "dry" in result.outcomes[0].detail


def test_the_new_verbs_check_their_arguments():
    scenario = Scenario(
        "note.close", "閉じる", "", {}, {}, {},
        [
            Step("close_tab", "ctrl+w", {}, 1),
            Step("choose_file", "", {}, 2),
            Step("choose_file", {"file": "x.png"}, {}, 3),
            Step("shot", "", {}, 4),
            Step("shot", {"file": "x.png"}, {}, 5),
        ],
    )
    messages = [d.message for d in validate(scenario) if d.severity == "error"]
    assert any("close_tab は引数を取りません" in message for message in messages)
    assert any("パス" in message for message in messages)
    assert any("不明なキー: file" in message for message in messages)



# --- 狙った窓が前に無ければ手を出さない -------------------------------------


def test_hands_refuse_when_the_wrong_window_is_in_front():
    """前面化に失敗したまま打つと、別のアプリに入力が飛ぶ。

    実際に起きた。開発中に socia を前に出せていないことに気づかず、続く
    クリックとキー入力が人の開いていたアプリに入った。押す前に確かめる。
    """
    from r10.input import Hands, WrongWindow

    hands = Hands(guard=lambda: "「socia」が前面にありません")
    with pytest.raises(WrongWindow) as exc:
        hands.click(100, 100)
    assert "前面" in str(exc.value)
    assert hands.actions == []


def test_hands_act_when_the_guard_is_satisfied():
    from r10.input import Hands

    hands = Hands(dry=True, guard=lambda: None)
    hands.click(10, 20)
    hands.type_text("9/6")
    assert [kind for kind, _ in hands.actions] == ["click", "type"]


def test_a_dry_run_needs_no_window():
    """--dry は何も押さないので、窓の確認で止める理由がない。"""
    from r10.input import Hands

    hands = Hands(dry=True, guard=lambda: "前面ではありません")
    hands.click(10, 20)
    assert hands.actions


def test_every_action_is_guarded(monkeypatch):
    """一手ごとに確かめる。最初の一回だけでは足りない。

    見張りは dry でない手にしか働かないので、ここだけは dry にできない。
    代わりに pyautogui への降り口を差し替えて、本物の画面には届かせない。
    """
    from r10.input import Hands, WrongWindow

    moved: list[tuple[int, int]] = []
    monkeypatch.setattr(
        "r10.input._gui",
        lambda: SimpleNamespace(moveTo=lambda x, y: moved.append((x, y))),
    )

    calls = {"n": 0}

    def guard():
        calls["n"] += 1
        return None if calls["n"] < 3 else "窓が変わりました"

    hands = Hands(guard=guard)
    hands.move(1, 1)
    hands.move(2, 2)
    with pytest.raises(WrongWindow):
        hands.move(3, 3)
    assert moved == [(1, 1), (2, 2)]  # 3 手目は見張りに止められて届いていない


def test_looking_at_a_covered_window_says_so_instead_of_reporting_no_text():
    """覆われた窓の矩形を撮ると、別のアプリのピクセルを読んでしまう。

    直す前は「文字が見つかりません」を 30 秒待ってから出していた。読み手には
    OCR の失敗に見えるが、本当の理由は窓が前に無いこと。
    """
    from r10.engine import StepFailure

    runner, _hands = build(lambda n: calendar("未処理"))
    runner.window_handle = 12345
    runner.window_title = "socia"
    runner.dry = False
    runner.hands.dry = False

    import r10.window as win

    original = win.foreground_handle
    win.foreground_handle = lambda: 99999
    win.title_of = lambda handle: "メモ帳"
    try:
        with pytest.raises(StepFailure) as exc:
            runner._look()
    finally:
        win.foreground_handle = original
    assert "前面にありません" in str(exc.value)
    assert "メモ帳" in str(exc.value)


def test_launch_drops_the_window_watch():
    """起動すると前面が変わる。次に window: で掴み直すまでは見張らない。"""
    import r10.window as win

    runner, hands = build(lambda n: [])
    runner.window_handle = 111
    hands.guard = lambda: "だめ"

    from r10.apps import AppTarget

    opened: list[str] = []
    original = win.launch

    def fake(target):
        opened.append(target)
        return AppTarget(target, "url", target)

    win.launch = fake
    try:
        runner._do_launch(Step("launch", "http://example.invalid", {}, 1))
    finally:
        win.launch = original

    assert opened == ["http://example.invalid"]
    assert runner.window_handle is None
    assert hands.guard is None


# --- read: rows -------------------------------------------------------------


TABLE = [
    Box("勤務表（当月）", 20, 100, 120, 22),
    Box("日付", 40, 200, 40, 20),
    Box("状態", 200, 200, 40, 20),
    Box("実働", 360, 200, 40, 20),
    Box("9/3", 30, 240, 40, 20),
    Box("本確", 190, 240, 40, 20),
    Box("8:00", 350, 240, 50, 20),
    Box("9/4", 30, 280, 40, 20),
    Box("未処理", 190, 280, 60, 20),
    Box("8:15", 350, 280, 50, 20),
    Box("9/5", 30, 320, 40, 20),
    Box("未処理", 190, 320, 60, 20),
    Box("8:30", 350, 320, 50, 20),
]

ROWS_SCENARIO = """
name: attendance.pending
title: 未処理の一覧
outputs:
  未処理:
steps:
  - say: 未処理の行を読む
    read:
      未処理:
        rows: true
        in_table: "日付"
        columns:
          日付: "日付"
          状態: "状態"
        expect:
          状態: [未処理, 仮確, 本確]
        where:
          状態: "未処理"
"""


def test_rows_returns_the_filtered_table(tmp_path):
    path = write(tmp_path, "element.yaml", ROWS_SCENARIO)
    runner, _ = build(lambda n: TABLE)
    result = runner.run(load_scenario(path))
    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs["未処理"] == [
        {"日付": "9/4", "状態": "未処理"},
        {"日付": "9/5", "状態": "未処理"},
    ]


def test_rows_reports_how_many_it_found(tmp_path):
    """The count belongs in the log: an empty table is otherwise invisible."""
    path = write(tmp_path, "element.yaml", ROWS_SCENARIO)
    runner, _ = build(lambda n: TABLE)
    result = runner.run(load_scenario(path))
    assert "2 行" in result.outcomes[-1].detail


def test_rows_stops_on_a_cell_that_fits_no_candidate(tmp_path):
    """A mangled status must not be quietly filtered out of the result."""
    broken = [b for b in TABLE if not (b.text == "未処理" and b.y == 280)]
    broken.append(Box("木処王里", 190, 280, 60, 20))
    path = write(tmp_path, "element.yaml", ROWS_SCENARIO)
    runner, _ = build(lambda n: broken)
    result = runner.run(load_scenario(path))
    assert not result.ok
    detail = result.failed[0].detail
    assert "2 行目" in detail
    assert "木処王里" in detail


def test_rows_refuses_a_where_without_a_catalogue(tmp_path):
    path = write(tmp_path, "element.yaml", """
name: x
outputs: {未処理:}
steps:
  - read:
      未処理:
        rows: true
        in_table: "日付"
        columns: {日付: "日付", 状態: "状態"}
        where: {状態: "未処理"}
""")
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("expect の候補一覧が要ります" in p for p in problems)


def test_rows_refuses_a_flat_expect_list(tmp_path):
    path = write(tmp_path, "element.yaml", """
name: x
outputs: {未処理:}
steps:
  - read:
      未処理:
        rows: true
        in_table: "日付"
        columns: {日付: "日付"}
        expect: [未処理, 本確]
""")
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("列ごと" in p for p in problems)


def test_rows_refuses_a_column_it_cannot_find(tmp_path):
    path = write(tmp_path, "element.yaml", """
name: x
outputs: {一覧:}
steps:
  - read:
      一覧:
        rows: true
        in_table: "日付"
        columns: {残業: "残業時間"}
""")
    runner, _ = build(lambda n: TABLE)
    result = runner.run(load_scenario(path))
    assert not result.ok
    detail = result.failed[0].detail
    assert "残業時間" in detail
    assert "表にある列" in detail


# --- the block that stops a test from touching the machine ------------------


def test_a_test_cannot_reach_the_real_mouse():
    """この番人が消えたら、また人の PC を勝手にクリックし始める。

    実際に起きたことなので、消えていないことを毎回確かめる。テストを回すたびに
    画面左上が押され、`9/5` が人の開いているアプリに打ち込まれていた
    （docs/DECISIONS.md D-018）。
    """
    from r10.input import InputError, _gui

    with pytest.raises(InputError) as exc:
        _gui()
    assert "テスト中" in str(exc.value)


def test_the_block_can_be_opened_on_purpose(monkeypatch):
    """実機テストだけが開けられる。開けたことは env に残るので追える。"""
    from r10.input import ALLOW_ENV, _refuse_under_test

    monkeypatch.setenv(ALLOW_ENV, "1")
    _refuse_under_test()  # 例外が出なければ通っている


def test_inert_hands_still_record_what_they_would_have_done():
    """止めても記録は残る。だからテストは押した内容を検査できる。"""
    from r10.input import Hands

    hands = Hands(dry=True)
    hands.click(340, 162)
    hands.type_text("9/5")
    assert hands.actions == [("click", (340, 162, 1)), ("type", "9/5")]


# --- image: 画像で指す ------------------------------------------------------


def painted():
    """ボタンが 1 つある、動かない画面。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (800, 600), (240, 240, 245))
    draw = ImageDraw.Draw(image)
    draw.rectangle((300, 200, 380, 230), fill=(30, 110, 220))
    draw.text((312, 208), "OK", fill=(255, 255, 255))
    return image


def image_runner(screen_image, script=lambda n: []):
    """画素を返す目を持つランナー。手は不活性のまま座標を記録する。"""
    from r10.screen import Frame

    eyes = Eyes(Scripted(script),
                capturer=lambda region=None: Frame(screen_image, (0, 0)))
    hands = Hands(dry=True)
    ticks = iter(range(10_000))
    runner = Runner(eyes, hands, clock=lambda: float(next(ticks)),
                    sleeper=lambda _: None, activate_windows=False, now=NOW)
    return runner, hands


def with_part(tmp_path: Path, name: str, image, steps: str) -> Path:
    folder = tmp_path / "elements" / "t"
    folder.mkdir(parents=True, exist_ok=True)
    image.save(folder / f"{name}.png")
    return write(folder, "element.yaml", f"name: t\ntitle: t\nsteps:\n{steps}")


def test_an_image_step_clicks_the_middle_of_the_match(tmp_path: Path):
    screen = painted()
    path = with_part(tmp_path, "確定ボタン", screen.crop((300, 200, 381, 231)),
                     '  - say: 確定を押す\n    image: "確定ボタン"\n')
    runner, hands = image_runner(screen)
    result = runner.run(load_scenario(path))
    assert result.ok, [o.detail for o in result.outcomes]
    assert hands.actions == [("click", (340, 215, 1))]


def test_an_image_step_reports_the_score(tmp_path: Path):
    screen = painted()
    path = with_part(tmp_path, "確定ボタン", screen.crop((300, 200, 381, 231)),
                     '  - say: 確定を押す\n    image: "確定ボタン"\n')
    runner, _ = image_runner(screen)
    assert "一致度 1.00" in runner.run(load_scenario(path)).outcomes[0].detail


def test_a_missing_part_is_caught_before_the_run(tmp_path: Path):
    """撮り忘れは実行時ではなく保存時に分かるべき。"""
    folder = tmp_path / "elements" / "t"
    folder.mkdir(parents=True)
    path = write(folder, "element.yaml",
                 'name: t\ntitle: t\nsteps:\n  - image: "まだ撮っていない"\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("がフォルダにありません" in p for p in problems)


def test_an_image_that_is_not_on_screen_stops_with_its_score(tmp_path: Path):
    from PIL import Image, ImageDraw

    absent = Image.new("RGB", (40, 20), (255, 255, 255))
    ImageDraw.Draw(absent).line((0, 0, 39, 19), fill=(0, 0, 0), width=2)
    path = with_part(tmp_path, "無いもの", absent,
                     '  - say: 無いものを押す\n    image: "無いもの"\n')
    runner, hands = image_runner(painted())
    result = runner.run(load_scenario(path))
    assert not result.ok
    assert "いちばん近かった一致度" in result.failed[0].detail
    assert hands.actions == []  # 近いからといって押さない


def test_a_featureless_part_is_refused_rather_than_clicked(tmp_path: Path):
    from PIL import Image

    path = with_part(tmp_path, "のっぺら", Image.new("RGB", (50, 25), (240, 240, 245)),
                     '  - say: のっぺらを押す\n    image: "のっぺら"\n')
    runner, hands = image_runner(painted())
    result = runner.run(load_scenario(path))
    assert not result.ok
    assert "模様がありません" in result.failed[0].detail
    assert hands.actions == []


def test_the_same_picture_twice_stops_unless_told_which(tmp_path: Path):
    from PIL import ImageDraw

    screen = painted()
    draw = ImageDraw.Draw(screen)
    draw.rectangle((300, 400, 380, 430), fill=(30, 110, 220))
    draw.text((312, 408), "OK", fill=(255, 255, 255))

    part = screen.crop((300, 200, 381, 231))
    path = with_part(tmp_path, "確定ボタン", part,
                     '  - say: 確定を押す\n    image: "確定ボタン"\n')
    runner, hands = image_runner(screen)
    result = runner.run(load_scenario(path))
    assert not result.ok and "2 個あります" in result.failed[0].detail
    assert hands.actions == []

    path = with_part(tmp_path, "確定ボタン", part,
                     '  - say: 2 つ目を押す\n'
                     '    image: {name: "確定ボタン", occurrence: 2}\n')
    runner, hands = image_runner(screen)
    assert runner.run(load_scenario(path)).ok
    assert hands.actions == [("click", (340, 415, 1))]


def test_read_can_take_the_text_itself(tmp_path: Path):
    """「その語が画面に出たか」を値として持ち帰る形。

    表でもラベルの隣でもない読み方が無かったので、ChatGPT が
    `left_of: "実行"` のような苦しい書き方に逃げた（実際に起きた）。
    """
    path = write(tmp_path, "e.yaml",
                 'name: t\ntitle: t\noutputs:\n  スキル名:\nsteps:\n'
                 '  - say: スキル名を読む\n    read:\n      スキル名:\n'
                 '        text: "mind-atlas-service-report"\n'
                 '        expect: [mind-atlas-service-report]\n')
    boxes = [Box("mind-atlas-service-report", 100, 100, 300, 20),
             Box("実行", 450, 100, 40, 20)]
    runner, _ = build(lambda n: boxes)
    result = runner.run(load_scenario(path))
    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs == {"スキル名": "mind-atlas-service-report"}


def test_a_read_without_any_anchor_says_what_the_choices_are(tmp_path: Path):
    path = write(tmp_path, "e.yaml",
                 'name: t\ntitle: t\noutputs:\n  x:\nsteps:\n'
                 '  - read:\n      x: {expect: [あ, い]}\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("in_row + column" in p and "text" in p for p in problems)


def test_waiting_can_be_told_to_watch_for_a_picture(tmp_path: Path):
    """探すのと押すのを同じ目でやるための土台（D-032）。"""
    screen = painted()
    path = with_part(tmp_path, "確定ボタン", screen.crop((300, 200, 381, 231)),
                     '  - say: 出るまで待つ\n    wait: {image: "確定ボタン"}\n'
                     '  - say: 見えるまでスクロール\n'
                     '    scroll_until: {image: "確定ボタン"}\n')
    runner, hands = image_runner(screen)
    result = runner.run(load_scenario(path))
    assert result.ok, [o.detail for o in result.outcomes]
    assert "一致度 1.00" in result.outcomes[0].detail
    assert "0 回スクロール" in result.outcomes[1].detail
    assert hands.actions == []  # 待つ・探すだけでは押さない


def test_scrolling_for_a_picture_gives_up_and_says_how_close_it_got(tmp_path: Path):
    from PIL import Image, ImageDraw

    absent = Image.new("RGB", (40, 20), (255, 255, 255))
    ImageDraw.Draw(absent).line((0, 0, 39, 19), fill=(0, 0, 0), width=2)
    path = with_part(tmp_path, "無いもの", absent,
                     '  - say: 見えるまでスクロール\n'
                     '    scroll_until: {image: "無いもの"}\n    retry: 2\n')
    runner, hands = image_runner(painted())
    result = runner.run(load_scenario(path))
    assert not result.ok
    detail = result.failed[0].detail
    assert "スクロールしても見えませんでした" in detail
    assert "いちばん近かった一致度" in detail
    assert any(kind == "scroll" for kind, _ in hands.actions)


def test_a_locator_cannot_be_text_and_picture_at_once(tmp_path: Path):
    """文字で探して画素で押す、が事故の形だった。同じ指定に混ぜさせない。"""
    screen = painted()
    path = with_part(tmp_path, "確定ボタン", screen.crop((300, 200, 381, 231)),
                     '  - wait: {text: "OK", image: "確定ボタン"}\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("同時に書けません" in p for p in problems)


def test_a_picture_locator_needs_the_picture_to_exist(tmp_path: Path):
    folder = tmp_path / "elements" / "t"
    folder.mkdir(parents=True)
    path = write(folder, "element.yaml",
                 'name: t\ntitle: t\nsteps:\n  - wait: {image: "まだ撮ってない"}\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("がフォルダにありません" in p for p in problems)


def test_scrolls_is_the_scroll_count_and_retry_is_not(tmp_path: Path):
    """同じ名前を 2 つの意味で使っていた。retry: 3 が 12 回スクロールしていた。"""
    screen = painted()
    part = screen.crop((300, 200, 381, 231))
    blank = painted()
    from PIL import ImageDraw

    ImageDraw.Draw(blank).rectangle((300, 200, 381, 231), fill=(245, 245, 248))

    path = with_part(tmp_path, "確定ボタン", part,
                     '  - say: 探す\n    scroll_until: {image: "確定ボタン"}\n'
                     '    scrolls: 3\n')
    runner, hands = image_runner(blank)
    runner.run(load_scenario(path))
    assert len([a for a in hands.actions if a[0] == "scroll"]) == 3


def test_retry_on_scroll_until_is_warned_about(tmp_path: Path):
    screen = painted()
    path = with_part(tmp_path, "確定ボタン", screen.crop((300, 200, 381, 231)),
                     '  - say: 探す\n    scroll_until: {image: "確定ボタン"}\n'
                     '    retry: 3\n')
    warnings = [str(d) for d in validate(load_scenario(path))
                if d.severity == "warning"]
    assert any("scrolls で指定します" in w and "掛け算" in w for w in warnings)


def test_an_image_can_be_read_as_a_fixed_value(tmp_path: Path):
    """文字がまったく読めない画面でも、実行要素が値を返せるように（D-036）。

    outputs を持てないと Capability として成立しない。画像が出ていたこと自体が
    答えなので、返すのは作者が決めた値でよい。
    """
    screen = painted()
    folder = tmp_path / "elements" / "t"
    folder.mkdir(parents=True, exist_ok=True)
    screen.crop((300, 200, 381, 231)).save(folder / "勤務入力.png")
    path = write(folder, "element.yaml",
                 'name: t\ntitle: t\noutputs:\n  状態:\nsteps:\n'
                 '  - say: 出たことを読む\n    read:\n      状態:\n'
                 '        image: "勤務入力"\n        value: "ログイン済み"\n'
                 '  - say: 確認する\n    verify: {状態: "ログイン済み"}\n')
    runner, _ = image_runner(screen)
    result = runner.run(load_scenario(path))
    assert result.ok, [o.detail for o in result.outcomes]
    assert result.outputs == {"状態": "ログイン済み"}


def test_reading_an_image_that_is_absent_stops(tmp_path: Path):
    from PIL import Image, ImageDraw

    absent = Image.new("RGB", (40, 20), (255, 255, 255))
    ImageDraw.Draw(absent).line((0, 0, 39, 19), fill=(0, 0, 0), width=2)
    path = with_part(tmp_path, "無いもの", absent,
                     '  - read:\n      状態:\n        image: "無いもの"\n'
                     '        value: "出た"\n')
    runner, _ = image_runner(painted())
    result = runner.run(load_scenario(path))
    assert not result.ok
    assert "いちばん近かった一致度" in result.failed[0].detail


def test_reading_an_image_needs_a_value(tmp_path: Path):
    screen = painted()
    path = with_part(tmp_path, "勤務入力", screen.crop((300, 200, 381, 231)),
                     '  - read:\n      状態:\n        image: "勤務入力"\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("value" in p and "要ります" in p for p in problems)


def test_reading_cannot_mix_an_image_with_a_text_anchor(tmp_path: Path):
    screen = painted()
    path = with_part(tmp_path, "勤務入力", screen.crop((300, 200, 381, 231)),
                     '  - read:\n      状態:\n        image: "勤務入力"\n'
                     '        value: "出た"\n        text: "OK"\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("同時に書けません" in p for p in problems)


# --- 画像クリックのオフセット -----------------------------------------------


def marked(twice: bool = False):
    """模様のある目印がある画面。無地だと照合が拒否される。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (600, 400), (245, 245, 248))
    draw = ImageDraw.Draw(image)

    def mark(x: int, y: int) -> None:
        draw.rectangle((x, y, x + 80, y + 30), fill=(30, 110, 220))
        for i in range(4, 80, 9):
            draw.line((x + i, y + 2, x + i + 4, y + 28), fill=(250, 250, 60), width=2)

    mark(100, 100)
    if twice:
        mark(100, 250)
    return image


def offset_run(tmp_path: Path, step: str, screen=None):
    screen = screen if screen is not None else marked()
    source = marked()  # 目印そのものは常に同じ絵から切り出す
    folder = tmp_path / "elements" / "t"
    folder.mkdir(parents=True, exist_ok=True)
    source.crop((100, 100, 181, 131)).save(folder / "目印.png")
    path = write(folder, "element.yaml", "name: t\ntitle: t\nsteps:\n" + step)
    runner, hands = image_runner(screen)
    return runner.run(load_scenario(path)), hands, path


def test_without_an_offset_the_centre_is_clicked(tmp_path: Path):
    """既定は今まで通り。既存の element.yaml を壊さない。"""
    result, hands, _ = offset_run(tmp_path, '  - image: "目印"\n')
    assert result.ok
    assert hands.actions == [("click", (140, 115, 1))]


def test_a_positive_offset_moves_right_and_down(tmp_path: Path):
    """「いままで押していたところから右に 20、下に 10」がそのまま書ける。"""
    result, hands, _ = offset_run(
        tmp_path, '  - image: {name: "目印", offset: [20, 10]}\n')
    assert result.ok
    assert hands.actions == [("click", (160, 125, 1))]


def test_a_negative_offset_moves_left_and_up(tmp_path: Path):
    result, hands, _ = offset_run(
        tmp_path, '  - image: {name: "目印", offset: [-30, -25]}\n')
    assert result.ok
    assert hands.actions == [("click", (110, 90, 1))]


def test_an_offset_works_with_occurrence(tmp_path: Path):
    result, hands, _ = offset_run(
        tmp_path, '  - image: {name: "目印", occurrence: 2, offset: [0, 40]}\n',
        screen=marked(twice=True))
    assert result.ok
    assert hands.actions == [("click", (140, 305, 1))]


def test_an_offset_that_leaves_the_view_is_refused(tmp_path: Path):
    """ずらした先が見ている範囲の外なら押さない。別のアプリを触ってしまう。"""
    result, hands, _ = offset_run(
        tmp_path, '  - image: {name: "目印", offset: [9000, 0]}\n')
    assert not result.ok
    assert "範囲の外" in result.failed[0].detail
    assert hands.actions == []


def test_no_match_means_no_click_even_with_an_offset(tmp_path: Path):
    from PIL import Image

    blank = Image.new("RGB", (600, 400), (245, 245, 248))
    result, hands, _ = offset_run(
        tmp_path, '  - image: {name: "目印", offset: [20, 10]}\n', screen=blank)
    assert not result.ok
    assert hands.actions == []


def test_the_log_shows_the_rectangle_the_centre_and_the_offset(tmp_path: Path):
    """あとで追えるように、押した理由が 1 行に揃っていること。"""
    result, _, _ = offset_run(
        tmp_path, '  - image: {name: "目印", offset: [20, 10]}\n')
    detail = result.outcomes[0].detail
    assert "矩形" in detail and "中心 (140, 115)" in detail
    assert "offset (20, 10) → (160, 125)" in detail
    assert "一致度" in detail


def test_an_offset_is_refused_where_nothing_is_clicked(tmp_path: Path):
    """wait や scroll_until は探すだけ。書けると「効くのかも」と思わせる。"""
    _, _, path = offset_run(
        tmp_path, '  - wait: {image: "目印", offset: [10, 10]}\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("image（押す）にだけ書けます" in p for p in problems)


@pytest.mark.parametrize("written", ["20", "[1, 2, 3]", "{z: 1}"])
def test_a_malformed_offset_is_named(tmp_path: Path, written: str):
    _, _, path = offset_run(
        tmp_path, f'  - image: {{name: "目印", offset: {written}}}\n')
    problems = [str(d) for d in validate(load_scenario(path))]
    assert any("offset" in p for p in problems)
