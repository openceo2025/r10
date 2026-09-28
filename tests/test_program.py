"""上位層のインタプリタ。実行要素は呼ばずに、呼ばれた記録だけを取る。"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from r10.control import Aborted, Control
from r10.program import Call, Interpreter, ProgramError, Record, default_value
from r10.studio.model import PROGRAM_FILE, Workspace, write_ref

NOW = datetime(2026, 9, 6, 9, 0)


# ---------------------------------------------------------------------------
# 足場
# ---------------------------------------------------------------------------


def make(tmp_path: Path, programs: dict[str, str],
         elements: dict[str, dict] | None = None) -> Workspace:
    for relative, source in programs.items():
        folder = tmp_path / "programs" / relative
        folder.mkdir(parents=True, exist_ok=True)
        (folder / PROGRAM_FILE).write_text(source.lstrip("\n"), encoding="utf-8")
    for relative, spec in (elements or {}).items():
        folder = tmp_path / "elements" / relative
        folder.mkdir(parents=True, exist_ok=True)
        # outputs を書かなければ Action-only element（値を返さない、D-070）
        outputs = "".join(f"  {name}:\n" for name in (spec or {}).get("outputs", []))
        (folder / "element.yaml").write_text(
            f"name: {relative.replace('/', '.')}\n"
            + (f"outputs:\n{outputs}" if outputs else "") + "steps: []\n",
            encoding="utf-8")
    (tmp_path / "elements").mkdir(exist_ok=True)
    return Workspace.load(tmp_path)


def ref(workspace: Workspace, holder: str, name: str, target: str) -> None:
    write_ref(workspace.programs_root / holder, name,
              workspace.root / target, workspace.root)
    workspace.reload()


class Fake:
    """呼ばれた実行要素を記録し、決めておいた値を返す。"""

    def __init__(self, returns: dict[str, dict] | None = None):
        self.calls: list[Call] = []
        self.returns = returns or {}

    def __call__(self, call: Call) -> dict:
        self.calls.append(call)
        return self.returns.get(call.name, {})

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.calls]


def interpreter(workspace: Workspace, fake: Fake, **kw) -> Interpreter:
    kw.setdefault("now", NOW)
    return Interpreter(workspace=workspace, run_element=fake, **kw)


def run(workspace: Workspace, address: str, fake: Fake, inputs=None, **kw):
    program = workspace.program(workspace.programs_root / address)
    assert program is not None, address
    return interpreter(workspace, fake, **kw).run(program, inputs or {})


# ---------------------------------------------------------------------------
# 呼び出し
# ---------------------------------------------------------------------------


def test_calls_an_element_beneath_it(tmp_path: Path):
    workspace = make(tmp_path,
                     {"仕事": '"""仕事"""\n\nログイン()\n'},
                     {"socia/session/ensure": {}})
    ref(workspace, "仕事", "ログイン", "elements/socia/session/ensure")
    fake = Fake()
    run(workspace, "仕事", fake)
    assert fake.names == ["ログイン"]
    assert fake.calls[0].folder.name == "ensure"


def test_keyword_arguments_become_the_elements_inputs(tmp_path: Path):
    workspace = make(tmp_path,
                     {"仕事": '"""仕事\n\n@input 対象日\n"""\n\n計算(日付=対象日)\n'},
                     {"a": {}})
    ref(workspace, "仕事", "計算", "elements/a")
    fake = Fake()
    run(workspace, "仕事", fake, {"対象日": "9/6"})
    assert fake.calls[0].inputs == {"日付": "9/6"}


def test_what_an_element_returns_is_readable_by_name(tmp_path: Path):
    workspace = make(tmp_path, {
        "仕事": '"""仕事\n\n@output 状態\n"""\n\n結果 = 計算()\n状態 = 結果.状態\n'},
        {"a": {"outputs": ["状態"]}})
    ref(workspace, "仕事", "計算", "elements/a")
    fake = Fake({"計算": {"状態": "本確"}})
    assert run(workspace, "仕事", fake) == {"状態": "本確"}


def test_a_child_program_is_callable_and_returns_its_outputs(tmp_path: Path):
    workspace = make(tmp_path, {
        "親": '"""親\n\n@output 答え\n"""\n\nもの = 子(値=3)\n答え = もの.倍\n',
        "親/子": '"""子\n\n@input 値\n@output 倍\n"""\n\n倍 = 値\n',
    })
    assert run(workspace, "親", Fake()) == {"答え": 3}


def test_a_ref_can_point_at_a_program(tmp_path: Path):
    """流用。よそのプログラムを直下に置いて呼ぶ。"""
    workspace = make(tmp_path, {
        "呼ぶ側": '"""呼ぶ側"""\n\nよそ()\n',
        "よそ": '"""よそ"""\n\n仕上げ()\n',
    }, {"a": {}})
    ref(workspace, "呼ぶ側", "よそ", "programs/よそ")
    ref(workspace, "よそ", "仕上げ", "elements/a")
    fake = Fake()
    run(workspace, "呼ぶ側", fake)
    assert fake.names == ["仕上げ"]


def test_calling_something_not_beneath_it_says_what_is(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nよそ()\n'}, {"a": {}})
    ref(workspace, "仕事", "ログイン", "elements/a")
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "よそ" in str(exc.value) and "ログイン" in str(exc.value)


def test_dotted_calls_are_refused(tmp_path: Path):
    """名前空間で辿る書き方は、規則が 1 本でなくなるので通さない。"""
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nsocia.session.ensure()\n'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "直下の子" in str(exc.value)


def test_positional_arguments_are_refused(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\n計算("9/6")\n'}, {"a": {}})
    ref(workspace, "仕事", "計算", "elements/a")
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "名前=値" in str(exc.value)


# ---------------------------------------------------------------------------
# 条件と繰り返し
# ---------------------------------------------------------------------------


def test_if_runs_only_the_branch_that_holds(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事"""\n\n結果 = 見る()\n'
        'if 結果.状態 != "本確":\n    直す()\nelse:\n    喜ぶ()\n')},
        {"a": {"outputs": ["状態"]}, "b": {}, "c": {}})
    for name, target in (("見る", "a"), ("直す", "b"), ("喜ぶ", "c")):
        ref(workspace, "仕事", name, f"elements/{target}")

    fake = Fake({"見る": {"状態": "未処理"}})
    run(workspace, "仕事", fake)
    assert fake.names == ["見る", "直す"]

    fake = Fake({"見る": {"状態": "本確"}})
    run(workspace, "仕事", fake)
    assert fake.names == ["見る", "喜ぶ"]


def test_for_walks_a_list_from_an_element(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事"""\n\n一覧 = 取る()\nfor 件 in 一覧.行:\n    処理(日付=件.日付)\n')},
        {"a": {"outputs": ["行"]}, "b": {}})
    ref(workspace, "仕事", "取る", "elements/a")
    ref(workspace, "仕事", "処理", "elements/b")
    fake = Fake({"取る": {"行": [Record({"日付": "9/1"}), Record({"日付": "9/2"})]}})
    run(workspace, "仕事", fake)
    assert [c.inputs for c in fake.calls[1:]] == [{"日付": "9/1"}, {"日付": "9/2"}]


def test_for_walks_the_dicts_that_a_rows_read_produces(tmp_path: Path):
    """``read: {rows: true}`` returns plain dicts; ``件.日付`` must still work."""
    workspace = make(tmp_path, {"仕事": (
        '"""仕事"""\n\n一覧 = 取る()\nfor 件 in 一覧.行:\n    処理(日付=件.日付)\n')},
        {"a": {"outputs": ["行"]}, "b": {}})
    ref(workspace, "仕事", "取る", "elements/a")
    ref(workspace, "仕事", "処理", "elements/b")
    fake = Fake({"取る": {"行": [{"日付": "9/4", "状態": "未処理"},
                                {"日付": "9/5", "状態": "未処理"}]}})
    run(workspace, "仕事", fake)
    assert [c.inputs for c in fake.calls[1:]] == [{"日付": "9/4"}, {"日付": "9/5"}]


def test_a_one_output_element_can_be_looped_directly(tmp_path: Path):
    """``for 日 in 未処理一覧():`` — no need to name the output twice."""
    workspace = make(tmp_path, {"仕事": (
        '"""仕事"""\n\n未処理 = 取る()\nfor 件 in 未処理:\n    処理(日付=件.日付)\n')},
        {"a": {"outputs": ["未処理"]}, "b": {}})
    ref(workspace, "仕事", "取る", "elements/a")
    ref(workspace, "仕事", "処理", "elements/b")
    fake = Fake({"取る": {"未処理": [{"日付": "9/4"}]}})
    run(workspace, "仕事", fake)
    assert [c.inputs for c in fake.calls[1:]] == [{"日付": "9/4"}]


def test_the_loop_limit_stops_a_runaway(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事\n\n@limit 3\n"""\n\n一覧 = 取る()\nfor 件 in 一覧.行:\n    処理()\n')},
        {"a": {"outputs": ["行"]}, "b": {}})
    ref(workspace, "仕事", "取る", "elements/a")
    ref(workspace, "仕事", "処理", "elements/b")
    fake = Fake({"取る": {"行": [Record({}) for _ in range(10)]}})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", fake)
    assert "上限" in str(exc.value)


def test_iterating_something_that_is_not_a_list_says_so(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事"""\n\n件 = 取る()\nfor x in 件.名前:\n    処理()\n')}, {"a": {"outputs": ["名前"]}, "b": {}})
    ref(workspace, "仕事", "取る", "elements/a")
    ref(workspace, "仕事", "処理", "elements/b")
    fake = Fake({"取る": {"名前": 7}})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", fake)
    assert "繰り返せるもの" in str(exc.value)


# ---------------------------------------------------------------------------
# 断ること
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source,expected", [
    ("while True:\n    処理()\n", "while"),
    ("import os\n", "import"),
    ("def f():\n    pass\n", "関数定義"),
    ("try:\n    処理()\nexcept:\n    pass\n", "try"),
    ("x = [処理() for _ in range(3)]\n", "内包表記"),
])
def test_refused_constructs_explain_themselves(tmp_path: Path, source, expected):
    workspace = make(tmp_path, {"仕事": f'"""仕事"""\n\n{source}'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert expected in str(exc.value)


def test_a_syntax_error_reports_the_line(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nログイン(\n'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "書き方" in str(exc.value)


def test_an_unknown_name_lists_what_exists(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事\n\n@input 対象日\n"""\n\nx = 別の名前\n'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake(), {"対象日": "9/6"})
    assert "対象日" in str(exc.value)


def test_reading_a_field_that_is_not_there_lists_what_is(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nr = 取る()\nx = r.無い\n'},
                     {"a": {"outputs": ["状態"]}})
    ref(workspace, "仕事", "取る", "elements/a")
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake({"取る": {"状態": "本確"}}))
    assert "状態" in str(exc.value)


# ---------------------------------------------------------------------------
# 入力
# ---------------------------------------------------------------------------


def test_a_default_input_is_used_when_none_is_given(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事\n\n@input 対象日 = 今日\n@output 対象日\n"""\n\nなにか = 1\n')})
    assert run(workspace, "仕事", Fake()) == {"対象日": date(2026, 9, 6)}


@pytest.mark.parametrize("text,expected", [
    ("今日", date(2026, 9, 6)),
    ("昨日", date(2026, 9, 5)),
    ("今日 - 1 日", date(2026, 9, 5)),
    ("今日 + 1 月", date(2026, 10, 6)),
    ('"私用のため"', "私用のため"),
    ("7", 7),
])
def test_default_values(text, expected):
    assert default_value(text, NOW) == expected


def test_a_missing_input_is_asked_for(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事\n\n@input 機種\n@output 機種\n"""\n\nなにか = 1\n')})
    asked: list[str] = []

    def ask(name, _default):
        asked.append(name)
        return "ZE1"

    assert run(workspace, "仕事", Fake(), ask=ask) == {"機種": "ZE1"}
    assert asked == ["機種"]


def test_without_a_way_to_ask_it_says_which_input_is_missing(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事\n\n@input 機種\n"""\n\nx = 1\n'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "機種" in str(exc.value)


def test_an_output_that_never_gets_made_is_an_error(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事\n\n@output 状態\n"""\n\nx = 1\n'})
    with pytest.raises(ProgramError) as exc:
        run(workspace, "仕事", Fake())
    assert "状態" in str(exc.value)


def test_an_f_string_formats_a_date(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": (
        '"""仕事\n\n@input 日 = 今日\n"""\n\n送る(件名=f"{日:M/D} の報告")\n')},
        {"a": {}})
    ref(workspace, "仕事", "送る", "elements/a")
    fake = Fake()
    run(workspace, "仕事", fake)
    assert fake.calls[0].inputs == {"件名": "9/6 の報告"}


# ---------------------------------------------------------------------------
# 止める
# ---------------------------------------------------------------------------


def test_abort_stops_between_calls(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\n一(）=1\n'.replace("（", "(").replace("）", ")")})
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nA()\nB()\nC()\n'},
                     {"a": {}, "b": {}, "c": {}})
    for name, target in (("A", "a"), ("B", "b"), ("C", "c")):
        ref(workspace, "仕事", name, f"elements/{target}")

    control = Control()
    fake = Fake()

    def stopping(call: Call) -> dict:
        fake(call)
        if call.name == "B":
            control.abort()
        return {}

    program = workspace.program(workspace.programs_root / "仕事")
    machine = Interpreter(workspace=workspace, run_element=stopping,
                          control=control, now=NOW)
    with pytest.raises(Aborted):
        machine.run(program, {})
    assert fake.names == ["A", "B"]


def test_progress_climbs_and_never_goes_backwards(tmp_path: Path):
    workspace = make(tmp_path, {"仕事": '"""仕事"""\n\nA()\nB()\nC()\n'},
                     {"a": {}, "b": {}, "c": {}})
    for name, target in (("A", "a"), ("B", "b"), ("C", "c")):
        ref(workspace, "仕事", name, f"elements/{target}")

    seen: list[float] = []
    control = Control(on_progress=seen.append)
    program = workspace.program(workspace.programs_root / "仕事")
    Interpreter(workspace=workspace, run_element=Fake(), control=control,
                now=NOW).run(program, {})

    assert seen == sorted(seen)
    assert seen[-1] == pytest.approx(1.0)


def test_pause_and_resume(tmp_path: Path):
    control = Control()
    control.pause()
    assert control.paused
    control.resume()
    assert not control.paused
    control.checkpoint()  # 止まらずに戻る


def test_nesting_is_bounded(tmp_path: Path):
    workspace = make(tmp_path, {"わ": '"""わ"""\n\n自分()\n'})
    ref(workspace, "わ", "自分", "programs/わ")
    with pytest.raises(ProgramError) as exc:
        run(workspace, "わ", Fake())
    assert "入れ子" in str(exc.value)
