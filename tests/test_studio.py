"""ワークスペースの読み取り。画面は起動しないので、モデルだけを見る。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from r10.studio.model import Schedule, Workspace, agenda, parse_program

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def workspace() -> Workspace:
    return Workspace.load(ROOT)


# --- 予定 -------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,kind,occurs,misses",
    [
        ("毎日 09:00", "毎日", date(2026, 9, 6), None),
        ("毎週 月 08:30", "毎週", date(2026, 9, 7), date(2026, 9, 8)),
        ("毎月 15日 10:00", "毎月", date(2026, 9, 15), date(2026, 9, 16)),
        ("毎月 末日 17:00", "毎月", date(2026, 9, 30), date(2026, 9, 29)),
        ("手動", "手動", None, date(2026, 9, 6)),
    ],
)
def test_schedule(raw, kind, occurs, misses):
    schedule = Schedule.parse(raw)
    assert schedule.kind == kind
    if occurs:
        assert schedule.occurs_on(occurs)
    if misses:
        assert not schedule.occurs_on(misses)


def test_weekend_is_a_normal_day():
    """予定タブは土日も畳まずに並べる。毎日のものは土日にも出る。"""
    daily = Schedule.parse("毎日 09:00")
    assert daily.occurs_on(date(2026, 9, 5))  # 土
    assert daily.occurs_on(date(2026, 9, 6))  # 日


# --- プログラム -------------------------------------------------------------


def test_program_metadata_comes_from_the_docstring(tmp_path: Path):
    path = tmp_path / "試し.r10"
    path.write_text(
        '"""試しの仕事\n\n説明の行。\n\n@schedule 毎週 水 09:00\n'
        "@input 対象日 = 今日\n@limit 40\n\"\"\"\n\n"
        "socia.session.ensure()\n"
        "結果 = socia.attendance.日次計算(日付=対象日)\n",
        encoding="utf-8",
    )
    program = parse_program(path, tmp_path)
    assert program.title == "試しの仕事"
    assert program.description == "説明の行。"
    assert program.schedule.kind == "毎週"
    assert program.schedule.weekday == 2
    assert program.inputs == ["対象日 = 今日"]
    assert program.limit == 40
    assert program.calls == ["socia.session.ensure", "socia.attendance.日次計算"]


def test_japanese_identifiers_are_found_as_calls(tmp_path: Path):
    """日本語の名前空間を許したので、単語文字だけの正規表現では拾えない。"""
    path = tmp_path / "x.r10"
    path.write_text('"""x"""\nplm.図番.採番(機種="A")\n', encoding="utf-8")
    assert parse_program(path, tmp_path).calls == ["plm.図番.採番"]


def test_a_call_inside_a_word_is_not_picked_up(tmp_path: Path):
    path = tmp_path / "x.r10"
    path.write_text('"""x"""\n値 = 1\n', encoding="utf-8")
    assert parse_program(path, tmp_path).calls == []


# --- ワークスペース ---------------------------------------------------------


def test_the_seeded_workspace_loads(workspace: Workspace):
    assert workspace.programs
    assert workspace.elements
    assert any(p.name == "日次処理" for p in workspace.programs)
    assert workspace.element("socia.attendance.日次計算") is not None


def test_element_address_follows_the_folder_path(workspace: Workspace):
    element = workspace.element("socia.session.ensure")
    assert element is not None
    assert element.folder.name == "ensure"
    assert element.file.name == "element.yaml"


def test_callers_are_found_because_elements_are_shared(workspace: Workspace):
    """共有される部品を直す前に、誰が呼んでいるか見えないと触れない。"""
    callers = workspace.callers_of("socia.session.ensure")
    assert len(callers) >= 2
    assert any(c.name == "日次処理" for c in callers)


def test_unresolved_calls_are_the_todo_list(workspace: Workspace):
    """まだ書いていない実行要素が「要対応」に積まれる、という設計。"""
    missing = {call for _program, call in workspace.unresolved_calls()}
    assert missing  # 種データには未実装の呼び出しがある
    assert all(workspace.element(call) is None for call in missing)


def test_programs_under_a_folder_is_what_makes_folders_runnable(workspace: Workspace):
    folder = workspace.programs_root / "勤怠管理"
    under = workspace.programs_under(folder)
    assert len(under) >= 3
    assert all(str(folder) in str(p.path) for p in under)


def test_agenda_covers_every_day_including_weekends(workspace: Workspace):
    days = agenda(workspace, date(2026, 9, 5), 7)
    assert len(days) == 7
    assert days[0][0] == date(2026, 9, 5)
    daily = [p for p in workspace.programs if p.schedule.kind == "毎日"]
    for _when, due in days:
        assert all(p in due for p in daily)


def test_report_contains_the_program_and_its_elements(workspace: Workspace):
    from r10.studio.app import SEED_RUNS, build_report

    text = build_report(workspace, SEED_RUNS[0])
    assert "r10 実行レポート" in text
    assert "変数の中身" in text
    assert "socia.session.ensure" in text
    # 呼ばれた実行要素の中身そのものが入っていること
    assert "steps:" in text


# --- 予定と順序をファイルに書き戻す ----------------------------------------


def a_program(tmp_path: Path, name: str, body: str = "") -> Path:
    path = tmp_path / f"{name}.r10"
    path.write_text(
        f'"""{name}\n\n説明。\n\n@schedule 毎日 09:00\n"""\n\n{body}',
        encoding="utf-8",
    )
    return path


def test_write_meta_replaces_in_place(tmp_path: Path):
    from r10.studio.model import write_meta

    path = a_program(tmp_path, "試し", "socia.session.ensure()\n")
    write_meta(path, "schedule", "毎週 水 08:15")
    program = parse_program(path, tmp_path)
    assert program.schedule.raw == "毎週 水 08:15"
    assert program.schedule.weekday == 2
    # 本文はそのまま
    assert "socia.session.ensure()" in path.read_text(encoding="utf-8")


def test_write_meta_adds_a_key_that_was_not_there(tmp_path: Path):
    from r10.studio.model import write_meta

    path = a_program(tmp_path, "試し")
    write_meta(path, "order", "30")
    assert parse_program(path, tmp_path).order == 30
    # 既存の @行 の並びに入る
    text = path.read_text(encoding="utf-8")
    assert text.index("@schedule") < text.index("@order")


def test_write_meta_can_remove(tmp_path: Path):
    from r10.studio.model import DEFAULT_ORDER, write_meta

    path = a_program(tmp_path, "試し")
    write_meta(path, "order", "30")
    write_meta(path, "order", None)
    assert parse_program(path, tmp_path).order == DEFAULT_ORDER


def test_write_meta_creates_a_docstring_when_there_is_none(tmp_path: Path):
    from r10.studio.model import write_meta

    path = tmp_path / "素.r10"
    path.write_text("socia.session.ensure()\n", encoding="utf-8")
    write_meta(path, "schedule", "毎日 07:00")
    program = parse_program(path, tmp_path)
    assert program.schedule.raw == "毎日 07:00"
    assert program.calls == ["socia.session.ensure"]


# --- 同時刻の並び替え -------------------------------------------------------


def three_at_nine(tmp_path: Path) -> list:
    from r10.studio.model import parse_program

    return [parse_program(a_program(tmp_path, name), tmp_path)
            for name in ("あ", "い", "う")]


def test_same_time_programs_start_in_name_order(tmp_path: Path):
    programs = three_at_nine(tmp_path)
    from r10.studio.model import sort_key

    assert [p.name for p in sorted(programs, key=sort_key)] == ["あ", "い", "う"]


def test_moving_one_up_swaps_it_with_its_neighbour(tmp_path: Path):
    from r10.studio.model import parse_program, reorder, sort_key

    programs = three_at_nine(tmp_path)
    moving = next(p for p in programs if p.name == "う")
    assert reorder(programs, moving, -1)

    reloaded = [parse_program(p.path, tmp_path) for p in programs]
    assert [p.name for p in sorted(reloaded, key=sort_key)] == ["あ", "う", "い"]


def test_the_order_is_written_into_the_file_so_it_holds_for_every_day(tmp_path: Path):
    """順序はプログラムの属性。日ごとに違う順序は持てない、という設計。"""
    from r10.studio.model import reorder

    programs = three_at_nine(tmp_path)
    reorder(programs, programs[2], -1)
    for program in programs:
        assert "@order" in program.path.read_text(encoding="utf-8")


def test_moving_past_the_end_does_nothing(tmp_path: Path):
    from r10.studio.model import reorder

    programs = three_at_nine(tmp_path)
    first = sorted(programs, key=lambda p: p.name)[0]
    assert not reorder(programs, first, -1)


def test_reordering_ignores_programs_at_a_different_time(tmp_path: Path):
    """▲▼ が意味を持つのは同じ時刻の組の中だけ。"""
    from r10.studio.model import parse_program, reorder

    early = tmp_path / "早.r10"
    early.write_text('"""早\n\n@schedule 毎日 07:00\n"""\n', encoding="utf-8")
    programs = three_at_nine(tmp_path) + [parse_program(early, tmp_path)]
    moving = next(p for p in programs if p.name == "う")
    assert reorder(programs, moving, -1)
    assert "@order" not in early.read_text(encoding="utf-8")


def test_due_on_returns_time_then_order(tmp_path: Path):
    from r10.studio.model import Workspace, reorder

    (tmp_path / "programs" / "d").mkdir(parents=True)
    for name, schedule in (("朝", "毎日 07:00"), ("あ", "毎日 09:00"),
                           ("い", "毎日 09:00")):
        (tmp_path / "programs" / "d" / f"{name}.r10").write_text(
            f'"""{name}\n\n@schedule {schedule}\n"""\n', encoding="utf-8")
    workspace = Workspace.load(tmp_path)
    assert [p.name for p in workspace.due_on(date(2026, 9, 6))] == ["朝", "あ", "い"]

    moving = next(p for p in workspace.programs if p.name == "い")
    reorder(workspace.programs, moving, -1)
    workspace.reload()
    assert [p.name for p in workspace.due_on(date(2026, 9, 6))] == ["朝", "い", "あ"]
