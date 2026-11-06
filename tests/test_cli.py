"""The command line, driven against a recorded screen so no display is needed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from r10.cli import main, render_scan
from r10.ocr.replay import boxes_from_json
from r10.types import Screen

DATA = Path(__file__).parent / "data" / "kintai_before.json"


@pytest.fixture(scope="module")
def recorded() -> Screen:
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    return Screen.of(boxes_from_json(payload["frames"][0]), source="recorded")


def test_scan_output_groups_boxes_into_rows(recorded: Screen):
    text = render_scan(recorded)
    assert "# r10 scan" in text
    lines = [line for line in text.splitlines() if line.startswith("y=")]
    assert lines
    # A header row must read as one line, which is what tells the scenario
    # author which column names exist.
    assert any("日付" in line and "状態" in line for line in lines)


def test_scan_writes_a_file_for_pasting_into_the_chat(tmp_path: Path, capsys):
    out = tmp_path / "scan.txt"
    code = main(["scan", "--replay", str(DATA), "--out", str(out)])
    assert code == 0
    assert "日次計算" in out.read_text(encoding="utf-8")


def test_scan_can_be_limited_to_a_section(capsys):
    code = main(["scan", "--replay", str(DATA), "--section", "勤務表（当月）"])
    assert code == 0
    out = capsys.readouterr().out
    assert "section:勤務表（当月）" in out


def test_check_reports_problems_and_refuses_to_run(tmp_path: Path, capsys):
    path = tmp_path / "bad.yaml"
    path.write_text(
        "name: bad\noutputs:\n  status:\nsteps:\n  - click: \"押す\"\n",
        encoding="utf-8",
    )
    code = main(["run", str(path), "--check"])
    out = capsys.readouterr().out
    assert code == 2
    assert "status" in out
    assert "実行しません" in out


def test_check_passes_a_well_formed_scenario(tmp_path: Path, capsys):
    path = tmp_path / "ok.yaml"
    path.write_text(
        'name: ok\noutputs:\n  status:\nsteps:\n'
        '  - read:\n      status:\n        in_row: {text: "9/5", column: "日付"}\n'
        '        column: "状態"\n        expect: [未処理, 本確]\n',
        encoding="utf-8",
    )
    assert main(["run", str(path), "--check"]) == 0


def test_dry_run_resolves_locators_against_the_recorded_screen(tmp_path: Path, capsys):
    path = tmp_path / "dry.yaml"
    path.write_text(
        'name: dry\noutputs:\n  status:\nsteps:\n'
        '  - say: 実行する\n    click: "日次計算"\n'
        '  - say: 読む\n    read:\n      status:\n'
        '        in_row: {text: "9/5", column: "日付"}\n'
        '        column: "状態"\n        expect: [未処理, 仮確, 本確]\n',
        encoding="utf-8",
    )
    code = main(["run", str(path), "--dry", "--replay", str(DATA)])
    out = capsys.readouterr().out
    assert code == 0
    assert "dry（操作しません）" in out
    assert "解決:" in out
    assert "dry 判定:" in out


def test_dry_run_names_a_locator_it_cannot_resolve(tmp_path: Path, capsys):
    path = tmp_path / "dry.yaml"
    path.write_text(
        'name: dry\nsteps:\n  - say: ありえない\n    click: "存在しないボタン"\n',
        encoding="utf-8",
    )
    code = main(["run", str(path), "--dry", "--replay", str(DATA)])
    out = capsys.readouterr().out
    # A dry run reports rather than fails, so the author sees every problem.
    assert code == 0
    assert "存在しないボタン" in out
    assert "未検証" in out


def test_a_broken_scenario_file_is_reported_not_raised(tmp_path: Path, capsys):
    path = tmp_path / "broken.yaml"
    path.write_text("name: x\nsteps:\n  - say: 動詞なし\n", encoding="utf-8")
    assert main(["run", str(path), "--check"]) == 2
    assert "動詞がありません" in capsys.readouterr().out


def test_missing_scenario_is_reported(tmp_path: Path, capsys):
    assert main(["run", str(tmp_path / "nope.yaml"), "--check"]) == 2
    assert "見つかりません" in capsys.readouterr().out


def test_doctor_reports_the_environment(capsys):
    main(["doctor"])
    out = capsys.readouterr().out
    assert "DPI awareness" in out
    assert "OCR エンジン" in out


# --- 短いコマンドが打てるか ---------------------------------------------------


def test_the_doctor_says_where_the_short_command_went(monkeypatch, tmp_path):
    """`pip install --user` だと、Scripts が PATH に無いことがある（実際に無かった）。

    「r10 は認識されていません」だけでは、入っていないのか PATH の問題なのか
    分からない。**在り処と、打つ 1 行を出す。**
    """
    import os

    from r10.cli import where_r10

    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / ("r10.exe" if os.name == "nt" else "r10")).write_text("", encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr("r10.cli.script_dirs", lambda: [scripts])

    said = where_r10()
    assert "PATH にありません" in said
    assert str(scripts) in said
    assert "python -m r10.cli" in said
    assert "setx PATH" in said


def test_the_doctor_is_quiet_when_the_command_works(monkeypatch):
    from r10.cli import where_r10

    monkeypatch.setattr("shutil.which", lambda _name: r"C:\somewhere\r10.exe")
    assert where_r10().startswith("OK")


def test_it_says_how_to_install_when_there_is_no_script(monkeypatch, tmp_path):
    from r10.cli import where_r10

    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr("r10.cli.script_dirs", lambda: [tmp_path / "nope"])
    said = where_r10()
    assert "python -m r10.cli" in said and "pip install -e ." in said


# --- scan --window は、前面にある 1 つの窓だけを読む（2026-11-06） -----------------
#
# 「Home / X」を指定したのに、手前の ChatGPT の画面を読んで成功として返した。
# 撮るのは窓の矩形に見えている画素なので、覆われていたら別の窓を読む。


def _desk(monkeypatch, windows, front):
    import r10.cli as cli
    import r10.window as win
    from r10.ocr.replay import Scripted
    from r10.screen import Eyes
    from r10.types import Box
    from tests.test_judge_steps import picture

    looked: list = []
    state = {"front": front}
    monkeypatch.setattr(win, "list_windows", lambda: list(windows))
    monkeypatch.setattr(win, "foreground_handle", lambda: state["front"])
    monkeypatch.setattr(win, "title_of", lambda handle: next(
        (w.title for w in windows if w.handle == handle), ""))
    monkeypatch.setattr(win, "render_windows", lambda: "# windows")

    def screen(_n):
        looked.append(_n)
        return [Box("For you", 360, 60, 50, 14)]

    monkeypatch.setattr(cli, "_build_eyes", lambda args: Eyes(Scripted(screen),
                                                             capturer=picture))
    return looked, state


def _chrome(handle, title, width=1936):
    import r10.window as win

    return win.WindowInfo(handle, title, (0, 0, width, 1048), "chrome.exe")


def test_scan_of_a_covered_window_is_refused_before_reading(monkeypatch):
    looked, _ = _desk(monkeypatch, [_chrome(1, "真偽比較とR10統合検討 - Google Chrome"),
                                    _chrome(2, "Home / X - Google Chrome")], front=1)
    with pytest.raises(SystemExit) as stopped:
        main(["scan", "--window", "Home / X"])
    text = str(stopped.value)
    assert "前面にありません" in text and "真偽比較とR10統合検討" in text
    assert "--activate" in text
    assert looked == []  # 覆われた矩形は撮らない


def test_scan_of_the_front_window_reads_it(monkeypatch, capsys):
    looked, _ = _desk(monkeypatch, [_chrome(1, "真偽比較とR10統合検討 - Google Chrome"),
                                    _chrome(2, "Home / X - Google Chrome")], front=2)
    assert main(["scan", "--window", "Home / X"]) == 0
    assert "For you" in capsys.readouterr().out and looked


def test_scan_does_not_guess_between_two_matching_windows(monkeypatch):
    looked, _ = _desk(monkeypatch, [_chrome(1, "Home / X - Google Chrome"),
                                    _chrome(2, "Home / X - Google Chrome")], front=1)
    with pytest.raises(SystemExit) as stopped:
        main(["scan", "--window", "Home / X"])
    assert "決められません" in str(stopped.value) and looked == []


def test_scan_activates_only_when_asked(monkeypatch, capsys):
    import r10.window as win

    looked, state = _desk(monkeypatch, [_chrome(1, "ChatGPT - Google Chrome"),
                                        _chrome(2, "Home / X - Google Chrome")], front=1)
    raised: list = []

    def activate(info):
        raised.append(info.handle)
        state["front"] = info.handle
        return info

    monkeypatch.setattr(win, "activate", activate)
    assert main(["scan", "--window", "Home / X", "--activate"]) == 0
    assert raised == [2] and looked


def test_a_scan_whose_window_lost_the_front_while_reading_is_discarded(monkeypatch):
    import r10.cli as cli
    from r10.screen import Eyes

    looked, state = _desk(monkeypatch, [_chrome(1, "ChatGPT"),
                                        _chrome(2, "Home / X - Google Chrome")], front=2)
    built = cli._build_eyes

    class Swapping(Eyes):
        def look(self, *a, **k):
            screen = super().look(*a, **k)
            state["front"] = 1  # 撮っている間に人が ChatGPT を前に出した
            return screen

    monkeypatch.setattr(cli, "_build_eyes",
                        lambda args: Swapping(built(args).ocr, capturer=built(args).capturer))
    with pytest.raises(SystemExit) as stopped:
        main(["scan", "--window", "Home / X"])
    assert "前面が「ChatGPT」に変わりました" in str(stopped.value)


def test_shot_of_a_covered_window_is_refused_too(monkeypatch, tmp_path):
    import r10.cli as cli

    _desk(monkeypatch, [_chrome(1, "ChatGPT"), _chrome(2, "Home / X - Google Chrome")],
          front=1)
    monkeypatch.setattr(cli, "capture", lambda region=None: pytest.fail("撮ってはいけない"))
    with pytest.raises(SystemExit) as stopped:
        main(["shot", "--window", "Home / X", "--out", str(tmp_path / "x.png")])
    assert "前面にありません" in str(stopped.value)
