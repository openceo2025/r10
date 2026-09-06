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
    hands = Hands(dry=dry)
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


def test_every_action_is_guarded():
    """一手ごとに確かめる。最初の一回だけでは足りない。"""
    from r10.input import Hands, WrongWindow

    calls = {"n": 0}

    def guard():
        calls["n"] += 1
        return None if calls["n"] < 3 else "窓が変わりました"

    hands = Hands(guard=guard)
    hands.move(1, 1)
    hands.move(2, 2)
    with pytest.raises(WrongWindow):
        hands.move(3, 3)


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

    opened: list[str] = []
    original = win.launch
    win.launch = opened.append
    try:
        runner._do_launch(Step("launch", "http://example.invalid", {}, 1))
    finally:
        win.launch = original

    assert opened == ["http://example.invalid"]
    assert runner.window_handle is None
    assert hands.guard is None
