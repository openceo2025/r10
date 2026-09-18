"""走る前の点検。画面に触る前に分かることは、触る前に言う。

社内 PC で実際に起きたことの再現が中心。

    Socia.日次処理 = ログイン() → 日次処理()
    ログイン は ocr: windows、日次処理 は ocr: ndl
    NDLOCR-Lite は入っていない

点検が無いと、ログインを 8 手ぶん本当に済ませてから 2 本目で止まった
（docs/DECISIONS.md D-041）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from r10.studio.model import PROGRAM_FILE, Workspace, write_ref


def socia(tmp_path: Path, *, daily_ocr: str = "ndl", missing_image: bool = False):
    """社内 PC の構成をそのまま写したワークスペース。"""
    (tmp_path / "programs").mkdir()
    elements = tmp_path / "elements" / "Socia"
    elements.mkdir(parents=True)

    login = elements / "ログイン"
    login.mkdir()
    (login / "element.yaml").write_text(
        "name: socia.ログイン\ntitle: t\noutputs:\n  状態:\n"
        "options:\n  ocr: windows\n"
        "steps:\n  - say: 新しいタブ\n    key: \"ctrl+t\"\n"
        "  - read:\n      状態: {text: \"勤務入力\", expect: [勤務入力]}\n",
        encoding="utf-8")

    daily = elements / "日次処理"
    daily.mkdir()
    body = ("name: socia.単一日次処理\ntitle: t\noutputs:\n  状態:\n"
            f"options:\n  ocr: {daily_ocr}\n"
            "steps:\n  - click_cell:\n      in_row: {text: \"8\", column: \"日\"}\n"
            "      column: \"勤務\"\n"
            "  - read:\n      状態:\n        in_row: {text: \"8\", column: \"日\"}\n"
            "        column: \"状況\"\n        expect: [未, 本確]\n")
    if missing_image:
        body += "  - image: \"工数入力欄\"\n"
    (daily / "element.yaml").write_text(body, encoding="utf-8")

    program = tmp_path / "programs" / "Socia" / "日次処理"
    program.mkdir(parents=True)
    (program / PROGRAM_FILE).write_text(
        '"""日次処理"""\n\nログイン()\n日次処理()\n', encoding="utf-8")
    workspace = Workspace.load(tmp_path)
    write_ref(program, "ログイン", login, tmp_path)
    write_ref(program, "日次処理", daily, tmp_path)
    workspace.reload()
    return workspace, workspace.program(program)


@pytest.fixture
def no_ndl(monkeypatch, tmp_path_factory):
    """NDLOCR-Lite の無い PC にする。探し先を空のフォルダだけにする。"""
    import r10.ocr as module

    monkeypatch.setenv("R10_NDLOCR_DIR", str(tmp_path_factory.mktemp("nothing")))
    monkeypatch.setattr(module, "_engines", {})
    yield
    module._engines.clear()


def session_for(workspace):
    from r10.input import Hands
    from r10.session import Session

    session = Session(workspace, shots=False)
    session._hands = Hands(dry=True)
    return session


# --- 辿る ---------------------------------------------------------------------


def test_every_element_a_program_calls_is_found(tmp_path: Path):
    workspace, program = socia(tmp_path)
    found = session_for(workspace).reachable(program)
    assert [name for name, _ in found] == ["ログイン", "日次処理"]


# --- 社内 PC の再現 -----------------------------------------------------------


def test_a_missing_engine_stops_the_run_before_the_login(tmp_path: Path, no_ndl):
    """**ログインを済ませてから止まる、が起きないこと。**"""
    workspace, program = socia(tmp_path)
    session = session_for(workspace)
    result = session.run(program)

    assert result.status == "failed"
    assert "走る前に止めました（画面には何もしていません）" in result.summary
    assert session._hands.actions == []  # ctrl+t すら打っていない
    assert result.steps_done == 0


def test_the_stop_names_the_element_and_both_ways_out(tmp_path: Path, no_ndl):
    """入れるか、エンジンを替えるか。どちらを選ぶかの材料まで出す。"""
    workspace, program = socia(tmp_path)
    summary = session_for(workspace).run(program).summary

    assert "「日次処理」は ocr: ndl を指定していますが" in summary
    assert "ocr: windows にしてください" in summary
    assert "1 文字のセル" in summary  # なぜ ndl が合わないか
    assert 'pip install -e ".[ocr-ndl]"' in summary
    assert "requirements.txt は使わないでください" in summary


def test_the_same_program_runs_once_the_element_uses_windows(tmp_path: Path, no_ndl):
    """推奨どおり ocr: windows にすれば点検は通る。"""
    workspace, program = socia(tmp_path, daily_ocr="windows")
    session = session_for(workspace)
    assert session.preflight(session.reachable(program)) == []


def test_trying_one_element_is_checked_the_same_way(tmp_path: Path, no_ndl):
    workspace, _ = socia(tmp_path)
    session = session_for(workspace)
    result = session.try_element(tmp_path / "elements" / "Socia" / "日次処理", {"対象日": "8"})
    assert result.status == "failed"
    assert "画面には何もしていません" in result.summary
    assert session._hands.actions == []


def test_a_missing_picture_is_also_caught_before_the_login(tmp_path: Path):
    """撮り忘れた画像が 2 本目にあっても、1 本目を走らせる前に分かる。"""
    workspace, program = socia(tmp_path, daily_ocr="windows", missing_image=True)
    session = session_for(workspace)
    result = session.run(program)
    assert result.status == "failed"
    assert "工数入力欄" in result.summary
    assert session._hands.actions == []


def test_the_refusal_is_recorded_in_the_history(tmp_path: Path, no_ndl):
    """止めたことも実行の記録として残す。要対応に出すため。"""
    from r10.studio.history import load_records

    workspace, program = socia(tmp_path)
    session_for(workspace).run(program)
    records = load_records(tmp_path)
    assert records and records[0].status == "bad"
    assert "走る前に止めました" in records[0].summary


# --- 書いた時点で分かる -------------------------------------------------------


def test_the_editor_warns_about_an_engine_this_pc_does_not_have(tmp_path: Path, no_ndl):
    from r10.studio.check import check_file

    workspace, _ = socia(tmp_path)
    problems = check_file(tmp_path / "elements" / "Socia" / "日次処理" / "element.yaml",
                          workspace)
    assert any("ocr: ndl" in p and "走らせると止まります" in p for p in problems)


# --- 見つけ方 -----------------------------------------------------------------


def test_ndl_is_looked_for_next_to_the_r10_folder(monkeypatch):
    """環境変数を立てなくても、r10 の隣の tools/ndlocr-lite で見つかる。"""
    from r10.ocr.ndl import DEFAULT_DIRS, suggested_dir

    monkeypatch.delenv("R10_NDLOCR_DIR", raising=False)
    assert suggested_dir().parts[-2:] == ("tools", "ndlocr-lite")
    assert str(suggested_dir()) not in DEFAULT_DIRS  # 固定の場所とは別に探す


def test_the_ndl_extra_carries_what_the_ocr_path_imports():
    """ndl_parser が lxml を import する。extra に無いと入れても動かない。"""
    import tomllib

    root = Path(__file__).resolve().parents[1]
    extras = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    names = " ".join(extras["project"]["optional-dependencies"]["ocr-ndl"])
    for needed in ("onnxruntime", "opencv", "numpy", "networkx", "tqdm", "PyYAML", "lxml"):
        assert needed in names, needed
