"""ワークスペースの読み取りと組み替え。画面は起動せず、モデルだけを見る。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from r10.studio.model import (
    DEFAULT_ORDER,
    PROGRAM_FILE,
    REF_SUFFIX,
    Schedule,
    Workspace,
    agenda,
    check_name,
    parse_program,
    read_ref,
    reorder,
    write_meta,
    write_ref,
)

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 種データ（本物のワークスペース）
# ---------------------------------------------------------------------------


# 本物のワークスペース（programs/ elements/）は空から始まる。作り話を混ぜない
# ためで、例はここに置いてある（docs/DECISIONS.md D-022）。
SEED = ROOT / "tests" / "data" / "workspace"


@pytest.fixture(scope="module")
def seeded() -> Workspace:
    return Workspace.load(SEED)


def test_the_seeded_workspace_loads(seeded: Workspace):
    assert seeded.programs
    assert seeded.elements
    assert any(p.name == "日次処理" for p in seeded.programs)


def test_a_folder_without_program_r10_is_not_a_program(seeded: Workspace):
    """勤怠管理 は器。実行できるのはその下のプログラムだけ。"""
    assert seeded.program(seeded.programs_root / "勤怠管理") is None
    assert seeded.program(seeded.programs_root / "勤怠管理" / "日次処理") is not None


def test_a_child_program_is_nested_and_addressed_by_its_path(seeded: Workspace):
    child = seeded.program(
        seeded.programs_root / "勤怠管理" / "日次処理" / "エラー記録")
    assert child is not None
    assert child.address == "勤怠管理.日次処理.エラー記録"


def test_a_ref_can_point_at_a_program(seeded: Workspace):
    """流用の実体。月次締めは日次処理を .ref で直下に置いて呼ぶ。"""
    monthly = seeded.program(seeded.programs_root / "勤怠管理" / "月次締め")
    assert monthly is not None
    ref = next(r for r in monthly.refs if r.name == "日次処理")
    assert ref.kind == "program"


def test_a_ref_can_point_at_an_element(seeded: Workspace):
    daily = seeded.program(seeded.programs_root / "勤怠管理" / "日次処理")
    assert daily is not None
    ref = next(r for r in daily.refs if r.name == "ログイン")
    assert ref.kind == "element"


def test_refs_to_finds_every_program_that_holds_one(seeded: Workspace):
    """共有される要素を直す前に、誰が持っているか見えないと触れない。"""
    login = seeded.elements_root / "socia" / "session" / "ensure"
    holders = seeded.refs_to(login)
    assert len(holders) >= 3
    assert all(ref.name == "ログイン" for _p, ref in holders)


# ---------------------------------------------------------------------------
# 呼べるのは直下の子だけ
# ---------------------------------------------------------------------------


def build(tmp_path: Path, layout: dict[str, str | dict]) -> Workspace:
    """``{"勤怠/日次": "<program.r10 の中身>", "勤怠/日次/子": {...}}`` から作る。"""
    for relative, content in layout.items():
        folder = tmp_path / "programs" / relative
        folder.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            (folder / PROGRAM_FILE).write_text(content.lstrip("\n"), encoding="utf-8")
    (tmp_path / "elements").mkdir(exist_ok=True)
    return Workspace.load(tmp_path)


ONE = '"""ひとつ\n\n@schedule 毎日 09:00\n"""\n\n子を呼ぶ()\n'


def test_only_direct_children_are_callable(tmp_path: Path):
    workspace = build(tmp_path, {
        "親": '"""親"""\n\n子()\n孫()\n',
        "親/子": '"""子"""\n\n孫()\n',
        "親/子/孫": '"""孫"""\n\nなにもしない\n',
    })
    parent = workspace.program(workspace.programs_root / "親")
    assert parent is not None
    assert set(parent.callable_names) == {"子"}
    # 孫は呼び出しに書いてあるが、直下にいないので未解決
    assert parent.unresolved == ["孫"]

    child = workspace.program(workspace.programs_root / "親" / "子")
    assert child is not None and set(child.callable_names) == {"孫"}


def test_a_ref_makes_something_callable(tmp_path: Path):
    workspace = build(tmp_path, {
        "呼ぶ側": '"""呼ぶ側"""\n\nよそ()\n',
        "よそ": '"""よそ"""\n\nなにもしない\n',
    })
    caller = workspace.programs_root / "呼ぶ側"
    assert workspace.program(caller).unresolved == ["よそ"]

    write_ref(caller, "よそ", workspace.programs_root / "よそ", tmp_path)
    workspace.reload()
    assert workspace.program(caller).unresolved == []


def test_a_ref_can_rename_what_it_points_at(tmp_path: Path):
    """同じ実体を、プログラムごとに違う呼び名で持てる。"""
    workspace = build(tmp_path, {
        "呼ぶ側": '"""呼ぶ側"""\n\nログイン()\n',
        "実体": '"""実体"""\n\nなにもしない\n',
    })
    write_ref(workspace.programs_root / "呼ぶ側", "ログイン",
              workspace.programs_root / "実体", tmp_path)
    workspace.reload()
    assert workspace.program(workspace.programs_root / "呼ぶ側").unresolved == []


def test_a_broken_ref_is_reported(tmp_path: Path):
    workspace = build(tmp_path, {"孤独": '"""孤独"""\n\nどこか()\n'})
    (workspace.programs_root / "孤独" / f"どこか{REF_SUFFIX}").write_text(
        "elements/存在しない\n", encoding="utf-8")
    workspace.reload()
    broken = workspace.broken_refs()
    assert len(broken) == 1 and broken[0][1].name == "どこか"


def test_lnk_files_are_ignored(tmp_path: Path):
    """エクスプローラで Alt+ドラッグしても、r10 はそれを見ない。"""
    workspace = build(tmp_path, {"親": '"""親"""\n\nよそ()\n'})
    (workspace.programs_root / "親" / "よそ.lnk").write_bytes(b"binary junk")
    workspace.reload()
    parent = workspace.program(workspace.programs_root / "親")
    assert parent.callable_names == {}
    assert parent.unresolved == ["よそ"]


def test_keywords_are_not_mistaken_for_calls(tmp_path: Path):
    workspace = build(tmp_path, {
        "分岐": '"""分岐"""\n\nもの = 取る()\nif もの.状態 != "本確":\n    記録(理由=もの.状態)\n',
    })
    program = workspace.program(workspace.programs_root / "分岐")
    assert set(program.calls) == {"取る", "記録"}


# ---------------------------------------------------------------------------
# 名前と構造の変更
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,ok", [
    ("日次処理", True), ("socia", True), ("a.b", False), ("a/b", False),
    ("", False), ("_予約", False), ("だめ?", False),
])
def test_check_name(name, ok):
    assert (check_name(name) is None) is ok


def test_rename_rewrites_the_parents_call(tmp_path: Path):
    """呼べるのが直下の子だけなので、波及先は親 1 つに閉じる。"""
    workspace = build(tmp_path, {
        "親": '"""親"""\n\n子(値=1)\n',
        "親/子": '"""子"""\n\nなにもしない\n',
    })
    notes = workspace.rename(workspace.programs_root / "親" / "子", "新しい子")
    assert notes
    text = (workspace.programs_root / "親" / PROGRAM_FILE).read_text(encoding="utf-8")
    assert "新しい子(値=1)" in text
    assert workspace.program(workspace.programs_root / "親").unresolved == []


def test_rename_follows_every_ref(tmp_path: Path):
    workspace = build(tmp_path, {
        "呼ぶ側": '"""呼ぶ側"""\n\n実体()\n',
        "実体": '"""実体"""\n\nなにもしない\n',
    })
    write_ref(workspace.programs_root / "呼ぶ側", "実体",
              workspace.programs_root / "実体", tmp_path)
    workspace.reload()
    workspace.rename(workspace.programs_root / "実体", "別名")

    ref = read_ref(workspace.programs_root / "呼ぶ側" / f"実体{REF_SUFFIX}", tmp_path)
    assert ref.target == (workspace.programs_root / "別名").resolve()
    assert workspace.program(workspace.programs_root / "呼ぶ側").unresolved == []


def test_rename_refuses_an_illegal_name(tmp_path: Path):
    workspace = build(tmp_path, {"もの": '"""もの"""\n\nなにもしない\n'})
    with pytest.raises(ValueError):
        workspace.rename(workspace.programs_root / "もの", "だめ.な名前")


def test_move_takes_refs_with_it(tmp_path: Path):
    workspace = build(tmp_path, {
        "呼ぶ側": '"""呼ぶ側"""\n\n実体()\n',
        "実体": '"""実体"""\n\nなにもしない\n',
        "置き場": '"""置き場"""\n\nなにもしない\n',
    })
    write_ref(workspace.programs_root / "呼ぶ側", "実体",
              workspace.programs_root / "実体", tmp_path)
    workspace.reload()
    workspace.move(workspace.programs_root / "実体",
                   workspace.programs_root / "置き場")

    ref = read_ref(workspace.programs_root / "呼ぶ側" / f"実体{REF_SUFFIX}", tmp_path)
    assert ref.target == (workspace.programs_root / "置き場" / "実体").resolve()
    assert ref.kind == "program"


def test_move_into_itself_is_refused(tmp_path: Path):
    workspace = build(tmp_path, {"親": '"""親"""\n\nなにもしない\n',
                                 "親/子": '"""子"""\n\nなにもしない\n'})
    with pytest.raises(ValueError):
        workspace.move(workspace.programs_root / "親",
                       workspace.programs_root / "親" / "子")


def test_copy_is_a_separate_thing(tmp_path: Path):
    workspace = build(tmp_path, {"もと": '"""もと"""\n\nなにもしない\n',
                                 "先": '"""先"""\n\nなにもしない\n'})
    made = workspace.copy(workspace.programs_root / "もと",
                          workspace.programs_root / "先")
    assert made.exists() and (made / PROGRAM_FILE).exists()
    assert (workspace.programs_root / "もと").exists()


def test_make_group_and_trash(tmp_path: Path):
    workspace = build(tmp_path, {"もの": '"""もの"""\n\nなにもしない\n'})
    group = workspace.make_group(workspace.programs_root, "新しい束")
    assert group.is_dir()
    assert workspace.program(group) is None  # 器なので実行できない

    gone = workspace.trash(workspace.programs_root / "もの")
    assert gone.parent.name == "_trash"
    assert not (workspace.programs_root / "もの").exists()


def test_trash_does_not_delete(tmp_path: Path):
    """取り返しのつく操作にしておく。"""
    workspace = build(tmp_path, {"もの": '"""もの"""\n\nなにもしない\n'})
    gone = workspace.trash(workspace.programs_root / "もの")
    assert (gone / PROGRAM_FILE).exists()


# ---------------------------------------------------------------------------
# 予定と順序
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw,kind,occurs,misses", [
    ("毎日 09:00", "毎日", date(2026, 9, 6), None),
    ("毎週 月 08:30", "毎週", date(2026, 9, 7), date(2026, 9, 8)),
    ("毎月 15日 10:00", "毎月", date(2026, 9, 15), date(2026, 9, 16)),
    ("毎月 末日 17:00", "毎月", date(2026, 9, 30), date(2026, 9, 29)),
    ("手動", "手動", None, date(2026, 9, 6)),
])
def test_schedule(raw, kind, occurs, misses):
    schedule = Schedule.parse(raw)
    assert schedule.kind == kind
    if occurs:
        assert schedule.occurs_on(occurs)
    if misses:
        assert not schedule.occurs_on(misses)


def test_weekend_is_a_normal_day():
    """予定タブは土日も畳まずに並べる。"""
    daily = Schedule.parse("毎日 09:00")
    assert daily.occurs_on(date(2026, 9, 5)) and daily.occurs_on(date(2026, 9, 6))


def test_metadata_comes_from_the_docstring(tmp_path: Path):
    workspace = build(tmp_path, {"試し": (
        '"""試しの仕事\n\n説明の行。\n\n@schedule 毎週 水 09:00\n'
        '@input 対象日 = 今日\n@limit 40\n"""\n\nログイン()\n')})
    program = workspace.program(workspace.programs_root / "試し")
    assert program.title == "試しの仕事"
    assert program.description == "説明の行。"
    assert program.schedule.weekday == 2
    assert program.inputs == ["対象日 = 今日"]
    assert program.limit == 40


def three_at_nine(tmp_path: Path) -> Workspace:
    return build(tmp_path, {
        name: f'"""{name}\n\n@schedule 毎日 09:00\n"""\n\nなにもしない\n'
        for name in ("あ", "い", "う")})


def test_same_time_starts_in_name_order(tmp_path: Path):
    workspace = three_at_nine(tmp_path)
    assert [p.name for p in workspace.due_on(date(2026, 9, 6))] == ["あ", "い", "う"]


def test_moving_up_swaps_with_the_neighbour_for_every_day(tmp_path: Path):
    workspace = three_at_nine(tmp_path)
    programs = workspace.due_on(date(2026, 9, 6))
    assert reorder(programs, programs[2], -1)
    workspace.reload()
    assert [p.name for p in workspace.due_on(date(2026, 9, 6))] == ["あ", "う", "い"]
    # 日が変わっても同じ順序。順序はプログラムの属性であって日の属性ではない。
    assert [p.name for p in workspace.due_on(date(2026, 9, 20))] == ["あ", "う", "い"]


def test_reordering_leaves_other_times_alone(tmp_path: Path):
    workspace = three_at_nine(tmp_path)
    early = workspace.programs_root / "朝"
    early.mkdir()
    (early / PROGRAM_FILE).write_text(
        '"""朝\n\n@schedule 毎日 07:00\n"""\n\nなにもしない\n', encoding="utf-8")
    workspace.reload()
    due = workspace.due_on(date(2026, 9, 6))
    moving = next(p for p in due if p.name == "う")
    reorder(due, moving, -1)
    assert "@order" not in (early / PROGRAM_FILE).read_text(encoding="utf-8")


def test_moving_past_the_end_does_nothing(tmp_path: Path):
    workspace = three_at_nine(tmp_path)
    due = workspace.due_on(date(2026, 9, 6))
    assert not reorder(due, due[0], -1)


# ---------------------------------------------------------------------------
# ファイルへの書き戻し
# ---------------------------------------------------------------------------


def one_program(tmp_path: Path) -> Path:
    workspace = build(tmp_path, {"試し": ONE})
    return workspace.programs_root / "試し" / PROGRAM_FILE


def test_write_meta_replaces_in_place(tmp_path: Path):
    path = one_program(tmp_path)
    write_meta(path, "schedule", "毎週 水 08:15")
    program = parse_program(path.parent, path.parent.parent)
    assert program.schedule.weekday == 2
    assert "子を呼ぶ()" in path.read_text(encoding="utf-8")


def test_write_meta_adds_and_removes(tmp_path: Path):
    path = one_program(tmp_path)
    write_meta(path, "order", "30")
    assert parse_program(path.parent, path.parent.parent).order == 30
    text = path.read_text(encoding="utf-8")
    assert text.index("@schedule") < text.index("@order")

    write_meta(path, "order", None)
    assert parse_program(path.parent, path.parent.parent).order == DEFAULT_ORDER


def test_write_meta_creates_a_docstring_when_there_is_none(tmp_path: Path):
    workspace = build(tmp_path, {"素": "ログイン()\n"})
    path = workspace.programs_root / "素" / PROGRAM_FILE
    write_meta(path, "schedule", "毎日 07:00")
    program = parse_program(path.parent, workspace.programs_root)
    assert program.schedule.raw == "毎日 07:00"
    assert program.calls == ["ログイン"]


def test_agenda_covers_every_day(seeded: Workspace):
    days = agenda(seeded, date(2026, 9, 5), 7)
    assert len(days) == 7 and days[0][0] == date(2026, 9, 5)


def a_record(**kw):
    """レポート用の 1 件。作り話の種データはもう置いていないので、ここで作る。"""
    from r10.studio.history import RunRecord

    fields = dict(
        program="勤怠管理.日次処理", when="9/5 09:12", took="102 秒",
        status="ok", summary="状態 = 本確", steps_done=14, steps_total=14,
        variables={"対象日": "9/5", "結果.状態": "本確"},
        log=["09:12:03 run    開始", "09:13:45 run    完了"],
        shots=["runs/20260905_091203/step01.jpg"],
        folder="runs/20260905_091203",
    )
    fields.update(kw)
    return RunRecord(**fields)


def test_report_contains_the_program_and_what_it_calls(seeded: Workspace):
    from r10.studio.app import build_report

    text = build_report(seeded, a_record())
    assert "r10 実行レポート" in text and "変数の中身" in text
    assert "steps:" in text  # 呼ばれた実行要素の中身そのもの


def test_report_writes_a_table_one_row_per_line(seeded: Workspace):
    """A 30-row table on one line is unreadable in the chat window."""
    from r10.studio.app import build_report

    text = build_report(seeded, a_record(
        variables={"未処理": [{"日付": "9/6", "状態": "未処理"},
                              {"日付": "9/7", "状態": "未処理"}]}))
    assert "未処理 = 2 行" in text
    assert "1. {'日付': '9/6', '状態': '未処理'}" in text
    assert "2. {'日付': '9/7', '状態': '未処理'}" in text


# ---------------------------------------------------------------------------
# 新しく作る／貼り替える
# ---------------------------------------------------------------------------


@pytest.fixture
def empty(tmp_path: Path) -> Workspace:
    (tmp_path / "programs").mkdir()
    (tmp_path / "elements").mkdir()
    return Workspace.load(tmp_path)


def test_a_new_program_is_born_with_a_file_not_an_empty_folder(empty: Workspace):
    """空のフォルダを作って終わりだと、最初の 1 ファイルを作る手段が無い。"""
    created = empty.make_item(empty.programs_root, "朝の確認", "program")
    assert created.name == PROGRAM_FILE
    text = created.read_text(encoding="utf-8")
    assert text.startswith('"""朝の確認')
    assert "@schedule" in text
    program = empty.program(created.parent)
    assert program is not None and program.title == "朝の確認"


def test_a_new_element_names_itself_after_where_it_sits(empty: Workspace):
    folder = empty.make_group(empty.elements_root, "codex")
    created = empty.make_item(folder, "朝の確認", "element")
    assert created.name == "element.yaml"
    assert "name: codex.朝の確認" in created.read_text(encoding="utf-8")


def test_a_new_item_refuses_a_name_with_a_period(empty: Workspace):
    with pytest.raises(ValueError):
        empty.make_item(empty.programs_root, "a.b", "program")


@pytest.mark.parametrize(
    "pasted, expected",
    [
        ("```yaml\nname: a\n```", "name: a\n"),
        ("```\nname: a\n```", "name: a\n"),
        ("name: a", "name: a\n"),
        ("\n\n```python\nログイン()\n```\n\n", "ログイン()\n"),
        ("name: a\r\nsteps: []\r\n", "name: a\nsteps: []\n"),
    ],
)
def test_the_fence_comes_off_however_it_was_copied(pasted: str, expected: str):
    from r10.studio.model import strip_fence

    assert strip_fence(pasted) == expected


# ---------------------------------------------------------------------------
# 保存したものをその場で検査する
# ---------------------------------------------------------------------------


def test_the_checker_names_a_call_that_is_not_a_child(empty: Workspace):
    from r10.studio.check import check_file

    created = empty.make_item(empty.programs_root, "仕事", "program")
    created.write_text('"""仕事"""\n\nログイン()\n', encoding="utf-8")
    empty.reload()
    problems = check_file(created, empty)
    assert any("「ログイン」は直下にありません" in p for p in problems)


def test_the_checker_names_a_refused_construct(empty: Workspace):
    from r10.studio.check import check_file

    created = empty.make_item(empty.programs_root, "仕事", "program")
    created.write_text('"""仕事"""\n\nwhile True:\n    pass\n', encoding="utf-8")
    empty.reload()
    assert any("while は使えません" in p for p in check_file(created, empty))


def test_the_checker_reports_broken_yaml_without_raising(empty: Workspace):
    from r10.studio.check import check_file

    folder = empty.make_group(empty.elements_root, "x")
    created = empty.make_item(folder, "y", "element")
    created.write_text("name: [unclosed\n", encoding="utf-8")
    problems = check_file(created, empty)
    assert problems and problems[0].startswith("✗")


def test_the_checker_passes_a_good_element(empty: Workspace):
    from r10.studio.check import check_file

    folder = empty.make_group(empty.elements_root, "x")
    created = empty.make_item(folder, "y", "element")
    created.write_text(
        "name: x.y\ntitle: y\noutputs:\n  状態:\nsteps:\n"
        '  - say: 読む\n    read:\n      状態: {in_row: "9/5", column: "状態",'
        " expect: [済, 未]}\n",
        encoding="utf-8",
    )
    assert check_file(created, empty) == []


def test_the_checker_ignores_files_it_has_no_opinion_about(empty: Workspace, tmp_path: Path):
    from r10.studio.check import check_file

    other = tmp_path / "memo.txt"
    other.write_text("なんでもない", encoding="utf-8")
    assert check_file(other, empty) == []


# ---------------------------------------------------------------------------
# 予定の推測（画面を出さずに確かめられる部分）
# ---------------------------------------------------------------------------


def test_a_weekday_becomes_a_weekly_schedule():
    """予定はプログラムの属性なので「この日に 1 回」は表せない。

    落とした日を繰り返し方に読み替える。読み替えた結果は必ず人に見せてから
    保存する（docs/DECISIONS.md D-026）。
    """
    from r10.studio.app import suggest_schedule

    wednesday = date(2026, 9, 9)
    assert wednesday.weekday() == 2
    got = suggest_schedule(wednesday)
    assert got.kind == "毎週" and got.weekday == 2
    assert got.raw == "毎週 水 09:00"


def test_the_last_day_of_a_month_becomes_a_monthly_schedule():
    got = suggest_schedule_at(date(2026, 9, 30))
    assert got.kind == "毎月" and got.day == -1


def suggest_schedule_at(when):
    from r10.studio.app import suggest_schedule

    return suggest_schedule(when)


def test_a_day_that_is_not_month_end_stays_weekly():
    assert suggest_schedule_at(date(2026, 9, 29)).kind == "毎週"


def test_the_suggestion_round_trips_through_the_parser():
    """推測した文字列を、そのまま Schedule.parse が読めること。"""
    for when in (date(2026, 9, 7), date(2026, 9, 30)):
        raw = suggest_schedule_at(when).raw
        assert Schedule.parse(raw).occurs_on(when), raw


# ---------------------------------------------------------------------------
# 足りないものを、押す前に言う
# ---------------------------------------------------------------------------


def test_the_install_command_is_in_the_message():
    """「依存関係を入れてください」では何を打てばいいか分からない。"""
    from r10.needs import INSTALL, Need, report

    text = report([Need("mss", "mss", "画面を撮る")])
    assert "mss" in text and "画面を撮る" in text
    assert INSTALL in text


def test_nothing_missing_says_nothing():
    from r10.needs import report

    assert report([]) == ""


def test_a_module_that_is_not_installed_is_reported():
    from r10.needs import Need, missing

    gaps = missing([Need("そんなモジュールはない", "nope", "ためし")])
    assert [g.package for g in gaps] == ["nope"]


def test_what_r10_actually_needs_is_installed_here():
    """この環境で揃っていること。揃っていなければテストも通らないはず。"""
    from r10.needs import missing

    assert missing() == []


def test_a_broken_run_record_is_skipped(tmp_path: Path):
    from r10.studio.history import read_run

    bad = tmp_path / "result.json"
    bad.write_text("[1]", encoding="utf-8")
    assert read_run(bad) is None
    odd = tmp_path / "odd.json"
    odd.write_text('{"program": "a", "steps_done": "x"}', encoding="utf-8")
    assert read_run(odd).steps_done == 0
