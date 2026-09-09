"""定期実行の判断と、実行記録の保存・読み直し。時計も画面も使わない。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from r10.studio.history import (
    RunRecord,
    last_run_of,
    load_records,
    read_run,
    write_run,
)
from r10.studio.model import PROGRAM_FILE, Workspace
from r10.studio.timer import GRACE, describe_late, due_now, slot_on


# ---------------------------------------------------------------------------
# 足場
# ---------------------------------------------------------------------------


def make(tmp_path: Path, programs: dict[str, str]) -> Workspace:
    for name, source in programs.items():
        folder = tmp_path / "programs" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / PROGRAM_FILE).write_text(source.lstrip("\n"), encoding="utf-8")
    (tmp_path / "elements").mkdir(exist_ok=True)
    return Workspace.load(tmp_path)


def program(title: str, schedule: str, order: int | None = None) -> str:
    lines = [f'"""{title}', "", f"@schedule {schedule}"]
    if order is not None:
        lines.append(f"@order {order}")
    lines += ['"""', ""]
    return "\n".join(lines)


def ran(address: str, when: datetime, status: str = "ok") -> RunRecord:
    return RunRecord(program=address, when=when.strftime("%m/%d %H:%M"),
                     took="10 秒", status=status, summary="", started=when)


# ---------------------------------------------------------------------------
# 時刻の解釈
# ---------------------------------------------------------------------------


def test_a_clock_becomes_a_moment_on_that_day():
    assert slot_on(datetime(2026, 9, 7).date(), "09:00") == datetime(2026, 9, 7, 9, 0)


@pytest.mark.parametrize("clock", ["", "毎日", "25:00", "9時"])
def test_an_unreadable_clock_is_no_slot(clock: str):
    assert slot_on(datetime(2026, 9, 7).date(), clock) is None


# ---------------------------------------------------------------------------
# 走らせるかどうか
# ---------------------------------------------------------------------------


def test_nothing_runs_before_its_time(tmp_path: Path):
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    run, late = due_now(workspace.programs, [], datetime(2026, 9, 7, 8, 59))
    assert run == [] and late == []


def test_it_runs_once_the_time_has_passed(tmp_path: Path):
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    run, late = due_now(workspace.programs, [], datetime(2026, 9, 7, 9, 0))
    assert [p.title for p in run] == ["朝の処理"]
    assert late == []


def test_it_does_not_run_twice_for_the_same_slot(tmp_path: Path):
    """一番大事な性質。二重に走らせたら業務が壊れる。"""
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    history = [ran("朝の処理", datetime(2026, 9, 7, 9, 0, 30))]
    run, late = due_now(workspace.programs, history, datetime(2026, 9, 7, 9, 30))
    assert run == [] and late == []


def test_yesterdays_run_does_not_count_for_today(tmp_path: Path):
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    history = [ran("朝の処理", datetime(2026, 9, 6, 9, 0, 30))]
    run, _ = due_now(workspace.programs, history, datetime(2026, 9, 7, 9, 5))
    assert [p.title for p in run] == ["朝の処理"]


def test_a_run_that_failed_still_counts_as_having_run(tmp_path: Path):
    """止まったものを自動で走らせ直さない。人が理由を見てから ▶ を押す。"""
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    history = [ran("朝の処理", datetime(2026, 9, 7, 9, 0, 30), status="bad")]
    run, late = due_now(workspace.programs, history, datetime(2026, 9, 7, 9, 40))
    assert run == [] and late == []


def test_something_long_overdue_is_reported_instead_of_run(tmp_path: Path):
    """夕方に管理画面を開いたら朝の締めが黙って走った、を起こさない。

    後戻りできない操作を含むものが多いので、遅れたら人に判断を返す。
    """
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    now = datetime(2026, 9, 7, 9, 0) + GRACE + timedelta(minutes=1)
    run, late = due_now(workspace.programs, [], now)
    assert run == []
    assert [p.title for p in late] == ["朝の処理"]


def test_inside_the_grace_window_it_still_runs(tmp_path: Path):
    workspace = make(tmp_path, {"朝の処理": program("朝の処理", "毎日 09:00")})
    now = datetime(2026, 9, 7, 9, 0) + GRACE - timedelta(minutes=1)
    run, late = due_now(workspace.programs, [], now)
    assert [p.title for p in run] == ["朝の処理"]
    assert late == []


def test_a_manual_program_is_never_due(tmp_path: Path):
    workspace = make(tmp_path, {"手で回す": program("手で回す", "手動")})
    run, late = due_now(workspace.programs, [], datetime(2026, 9, 7, 23, 59))
    assert run == [] and late == []


def test_a_weekly_program_only_on_its_weekday(tmp_path: Path):
    workspace = make(tmp_path, {"週次": program("週次", "毎週 金 16:00")})
    friday = datetime(2026, 9, 4, 16, 30)   # 金
    saturday = datetime(2026, 9, 5, 16, 30)  # 土
    assert friday.weekday() == 4 and saturday.weekday() == 5
    assert [p.title for p in due_now(workspace.programs, [], friday)[0]] == ["週次"]
    assert due_now(workspace.programs, [], saturday)[0] == []


def test_two_due_at_once_come_back_in_order(tmp_path: Path):
    """同時刻の順序は @order で決まる。日によって入れ替わらない。"""
    workspace = make(tmp_path, {
        "あと": program("あと", "毎日 09:00", order=200),
        "さき": program("さき", "毎日 09:00", order=50),
    })
    run, _ = due_now(workspace.programs, [], datetime(2026, 9, 7, 9, 10))
    assert [p.title for p in run] == ["さき", "あと"]


def test_the_late_message_names_the_program_and_the_time(tmp_path: Path):
    workspace = make(tmp_path, {"締め": program("締め", "毎日 09:00")})
    text = describe_late(workspace.programs[0], datetime(2026, 9, 7, 18, 0))
    assert "締め" in text and "09:00" in text and "▶" in text


# ---------------------------------------------------------------------------
# 記録の保存と読み直し
# ---------------------------------------------------------------------------


class FakeResult:
    def __init__(self, folder: Path, started: datetime, **kw):
        self.program = kw.get("program", "勤怠管理.日次処理")
        self.started = started
        self.took = kw.get("took", 102.0)
        self.status = kw.get("status", "ok")
        self.summary = kw.get("summary", "状態 = 本確")
        self.variables = kw.get("variables", {"対象日": "9/5"})
        self.log = kw.get("log", ["09:12 run 開始"])
        self.shots = kw.get("shots", ["runs/x/step01.jpg"])
        self.folder = folder
        self.steps_done = 14
        self.steps_total = 14


def test_a_run_survives_a_restart(tmp_path: Path):
    """管理画面を閉じても記録が残ること。ここが空だと予定も組めない。"""
    folder = tmp_path / "runs" / "20260905_091203_日次処理"
    folder.mkdir(parents=True)
    started = datetime(2026, 9, 5, 9, 12, 3)
    assert write_run(folder, FakeResult(folder, started)) is not None

    records = load_records(tmp_path)
    assert len(records) == 1
    assert records[0].program == "勤怠管理.日次処理"
    assert records[0].started == started
    assert records[0].variables == {"対象日": "9/5"}


def test_records_come_back_newest_first(tmp_path: Path):
    for day, hour in ((5, 9), (7, 9), (6, 9)):
        folder = tmp_path / "runs" / f"2026090{day}_0{hour}0000_x"
        folder.mkdir(parents=True)
        write_run(folder, FakeResult(folder, datetime(2026, 9, day, hour)))
    days = [r.started.day for r in load_records(tmp_path)]
    assert days == [7, 6, 5]


def test_a_table_in_the_variables_survives_the_round_trip(tmp_path: Path):
    folder = tmp_path / "runs" / "20260907_090000_x"
    folder.mkdir(parents=True)
    rows = [{"日付": "9/6", "状態": "未処理"}, {"日付": "9/7", "状態": "未処理"}]
    write_run(folder, FakeResult(folder, datetime(2026, 9, 7, 9), variables={"未処理": rows}))
    assert load_records(tmp_path)[0].variables["未処理"] == rows


def test_a_value_json_cannot_hold_becomes_text(tmp_path: Path):
    """記録を落とすより、形を崩してでも残す。"""
    folder = tmp_path / "runs" / "20260907_090000_x"
    folder.mkdir(parents=True)
    write_run(folder, FakeResult(folder, datetime(2026, 9, 7, 9),
                                 variables={"謎": object()}))
    assert "object object" in load_records(tmp_path)[0].variables["謎"]


def test_a_broken_record_does_not_stop_the_others(tmp_path: Path):
    good = tmp_path / "runs" / "20260907_090000_x"
    good.mkdir(parents=True)
    write_run(good, FakeResult(good, datetime(2026, 9, 7, 9)))
    bad = tmp_path / "runs" / "20260906_090000_y"
    bad.mkdir(parents=True)
    (bad / "run.json").write_text("{ こわれている", encoding="utf-8")

    records = load_records(tmp_path)
    assert len(records) == 1
    assert read_run(bad / "run.json") is None


def test_no_runs_folder_is_not_an_error(tmp_path: Path):
    assert load_records(tmp_path) == []


def test_the_last_run_is_found_by_address():
    history = [ran("b", datetime(2026, 9, 7, 10)),
               ran("a", datetime(2026, 9, 7, 9)),
               ran("a", datetime(2026, 9, 6, 9))]
    assert last_run_of(history, "a").started == datetime(2026, 9, 7, 9)
    assert last_run_of(history, "c") is None


# ---------------------------------------------------------------------------
# 丸の満ち方（オーバーレイの進捗）
# ---------------------------------------------------------------------------


def picture(with_pattern: bool = True):
    """模様のある小さな絵。無地だと r10 が照合を拒否する。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (140, 30), (30, 110, 220))
    if with_pattern:
        draw = ImageDraw.Draw(image)
        for x in range(4, 140, 9):
            draw.line((x, 2, x + 4, 28), fill=(250, 250, 60), width=2)
    return image


def workspace_with(tmp_path: Path, elements: dict[str, int], body: str) -> tuple:
    """スキルとプログラムを 1 組作る。``elements`` は名前→手順数。"""
    from r10.studio.model import PROGRAM_FILE, Workspace, write_ref

    (tmp_path / "programs").mkdir(exist_ok=True)
    (tmp_path / "elements").mkdir(exist_ok=True)
    mark = picture()
    for name, count in elements.items():
        folder = tmp_path / "elements" / name
        folder.mkdir()
        mark.save(folder / "印.png")
        folder.joinpath("element.yaml").write_text(
            "name: t\ntitle: t\nsteps:\n" + "".join(
                f'  - say: {name}{i}\n    wait: {{image: "印"}}\n'
                for i in range(count)), encoding="utf-8")
    program = tmp_path / "programs" / "仕事"
    program.mkdir()
    (program / PROGRAM_FILE).write_text(body, encoding="utf-8")
    workspace = Workspace.load(tmp_path)
    for name in elements:
        write_ref(program, name, tmp_path / "elements" / name, tmp_path)
    workspace.reload()
    return workspace, program, mark


def session_on(workspace, screen):
    """画面を触らないセッション。目は決め打ちの絵を返す。"""
    from r10.input import Hands
    from r10.ocr.replay import Scripted
    from r10.screen import Eyes, Frame
    from r10.session import Session

    session = Session(workspace, shots=False)
    session._eyes_by_engine[None] = Eyes(
        Scripted(lambda n: []), capturer=lambda region=None: Frame(screen, (0, 0)))
    session._hands = Hands(dry=True)
    return session


def screen_with(mark):
    from PIL import Image

    screen = Image.new("RGB", (400, 300), (245, 245, 248))
    screen.paste(mark, (60, 60))
    return screen


def test_the_circle_fills_across_a_skills_steps(tmp_path: Path):
    """1 本 80 秒かかることもあるのに、丸がまったく動かなかった（D-038）。"""
    from r10.control import Control

    workspace, program, mark = workspace_with(tmp_path, {"A": 5}, '"""仕事"""\n\nA()\n')
    seen: list[float] = []
    session = session_on(workspace, screen_with(mark))
    session.control = Control(on_progress=lambda v: seen.append(round(v, 2)))
    result = session.try_element(tmp_path / "elements" / "A", {})

    assert result.status == "ok", result.summary
    assert seen[0] == 0.0 and seen[-1] == 1.0
    # 5 手なので 5 分の 1 ずつ
    assert 0.2 in seen and 0.6 in seen


def test_each_skill_gets_its_share_of_the_circle(tmp_path: Path):
    """4 手のスキルが前半、2 手のスキルが後半。手数ではなく文の数で割る。"""
    from r10.control import Control

    workspace, program, mark = workspace_with(
        tmp_path, {"A": 4, "B": 2}, '"""仕事"""\n\nA()\nB()\n')
    seen: list[float] = []
    session = session_on(workspace, screen_with(mark))
    session.control = Control(on_progress=lambda v: seen.append(round(v, 2)))
    result = session.run(workspace.program(program))

    assert result.status == "ok", result.summary
    assert 0.5 in seen  # A が終わったところ
    assert seen[-1] == 1.0


def test_the_docstring_is_not_a_step(tmp_path: Path):
    """先頭の説明文はメタ情報。数に入れると何もせずに丸が満ち始める。"""
    from r10.control import Control

    workspace, program, mark = workspace_with(tmp_path, {"A": 2}, '"""仕事"""\n\nA()\n')
    seen: list[float] = []
    session = session_on(workspace, screen_with(mark))
    session.control = Control(on_progress=lambda v: seen.append(round(v, 2)))
    session.run(workspace.program(program))

    assert seen[0] == 0.0
    assert seen[1] == 0.0  # docstring では動かない


def test_the_circle_never_goes_backwards(tmp_path: Path):
    """満ちていたものが減るのは、見ている人には「やり直している」に見える。"""
    from r10.control import Control

    workspace, program, mark = workspace_with(
        tmp_path, {"A": 3, "B": 3}, '"""仕事"""\n\nA()\nB()\n')
    seen: list[float] = []
    session = session_on(workspace, screen_with(mark))
    session.control = Control(on_progress=lambda v: seen.append(v))
    session.run(workspace.program(program))

    assert seen == sorted(seen)
