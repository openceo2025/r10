"""outputs の無い実行要素（Action-only element、D-070）。

窓を前に出す・最大化する・キーを押す——値を返さない操作だけの実行要素は、
outputs を書かなくてよい。最後の手順まで通れば成功。以前は「outputs が
ありません。何も返さない自動化は Capability になれません」と言われ、それを
消すためだけに足した read が OCR の読み違いで止まり、正しく最大化できていた
のに失敗になった（利用者の報告）。

    A  outputs 無し + 手順あり                       → 保存の検査を通る
    B  program.r10 から foo() と文で呼ぶ             → 走る
    C  foo() の戻り値を使う                           → 分かるエラー（走らせる前にも）
    D  outputs を書いたのに作っていない               → これまでどおり検査で止まる
    E  outputs を正しく返す実行要素                   → これまでどおり
    F  outputs 無しでも途中で見つからなければ         → 失敗（成功にしない）
    G  下書きは、一度最後まで通るまで下書き           → outputs 無しでも同じ
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from r10 import readiness
from r10.engine import load_scenario, validate
from r10.program import Call, Interpreter, ProgramError
from r10.studio.check import check_file
from r10.studio.model import PROGRAM_FILE, Workspace, write_ref

# 利用者の実物（CAD 端末のリモート画面を前面に出して最大化する）
MAXIMIZE = """name: hpremote.前面最大化
title: CAD端末リモート画面を前面最大化する

options:
  ocr: windows

steps:
  - say: CAD端末のリモート画面を前面に出す
    window: "EDS007346.i0.win.isuzu.co.jp"

  - say: ローカル側のウィンドウメニューを開く
    key: "alt+space"

  - say: CAD端末のリモートウィンドウを最大化する
    key: "x"
"""
KEYS_ONLY = """name: t.キーだけ
title: キーを押すだけ
steps:
  - say: メニューを開く
    key: "alt+space"
  - say: 最大化する
    key: "x"
"""
WITH_OUTPUT = """name: t.読む
title: 状態を読む
outputs:
  状態:
steps:
  - read:
      状態: {text: "状態", expect: [本確, 未処理]}
"""
DECLARED_NOT_MADE = """name: t.書いただけ
title: 出力を書いたのに作らない
outputs:
  状態:
steps:
  - key: enter
"""


def element(root: Path, where: str, body: str) -> Path:
    folder = root / "elements" / where
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "element.yaml").write_text(body, encoding="utf-8")
    return folder


def program(root: Path, body: str, calls: dict[str, str]) -> Path:
    folder = root / "programs" / "仕事"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PROGRAM_FILE).write_text(f'"""仕事"""\n\n{body}', encoding="utf-8")
    for name, target in calls.items():
        write_ref(folder, name, root / "elements" / target, root)
    return folder


def run_program(root: Path, returns: dict[str, dict]):
    space = Workspace.load(root)
    calls: list[str] = []

    def fake(call: Call) -> dict:
        calls.append(call.name)
        return returns.get(call.name, {})

    machine = Interpreter(workspace=space, run_element=fake)
    return machine.run(space.program(root / "programs" / "仕事")), calls


def session(root: Path):
    from r10.input import Hands
    from r10.ocr.replay import Scripted
    from r10.screen import Eyes, Frame
    from r10.session import Session

    s = Session(Workspace.load(root), shots=False)
    s._eyes_by_engine[None] = Eyes(Scripted(lambda _n: []), capturer=lambda region=None:
                                   Frame(Image.new("RGB", (200, 100), "white"), (0, 0)))
    s._hands = Hands(dry=True)
    return s


# --- A ------------------------------------------------------------------------


def test_A_an_element_without_outputs_passes_the_save_check(tmp_path: Path):
    folder = element(tmp_path, "hpremote/前面最大化", MAXIMIZE)
    scenario = load_scenario(folder / "element.yaml")
    assert scenario.outputs == {}
    assert validate(scenario) == []  # 警告も出ない
    problems = [p for p in check_file(folder / "element.yaml", Workspace.load(tmp_path))
                if "outputs" in p or "Capability" in p]
    assert problems == []


# --- B ------------------------------------------------------------------------


def test_B_calling_it_as_a_statement_runs(tmp_path: Path):
    element(tmp_path, "hpremote/前面最大化", MAXIMIZE)
    program(tmp_path, "CAD端末を前面最大化()\n", {"CAD端末を前面最大化": "hpremote/前面最大化"})
    outputs, calls = run_program(tmp_path, {})
    assert calls == ["CAD端末を前面最大化"] and outputs == {}
    assert check_file(tmp_path / "programs" / "仕事" / PROGRAM_FILE,
                      Workspace.load(tmp_path)) == []


def test_B_it_really_runs_to_the_end_and_the_report_says_done(tmp_path: Path):
    """画面操作の道（Session → エンジン）でも。結果は「成功 完了」、出力はなし。"""
    from r10.studio.app import build_report
    from r10.studio.history import RunRecord

    element(tmp_path, "t/キーだけ", KEYS_ONLY)
    program(tmp_path, "キーを押す()\n", {"キーを押す": "t/キーだけ"})
    space = Workspace.load(tmp_path)
    result = session(tmp_path).run(space.program(tmp_path / "programs" / "仕事"))
    assert result.status == "ok", result.summary
    assert result.summary == "完了"
    report = build_report(space, RunRecord.of(result))
    assert "結果      : 成功  完了" in report
    assert "出力      : なし" in report


# --- C ------------------------------------------------------------------------


@pytest.mark.parametrize("body", [
    "結果 = CAD端末を前面最大化()\n状態 = 結果.状態\n",
    "状態 = CAD端末を前面最大化().状態\n",
    "for 行 in CAD端末を前面最大化():\n    pass\n",
])
def test_C_using_its_return_value_is_a_clear_error(tmp_path: Path, body: str):
    element(tmp_path, "hpremote/前面最大化", MAXIMIZE)
    program(tmp_path, body, {"CAD端末を前面最大化": "hpremote/前面最大化"})
    with pytest.raises(ProgramError) as caught:
        run_program(tmp_path, {})
    message = str(caught.value)
    assert "「CAD端末を前面最大化」には出力がありません" in message
    assert "CAD端末を前面最大化()" in message and "3 行目" in message
    # 走らせる前（保存したとき）にも分かる
    problems = check_file(tmp_path / "programs" / "仕事" / PROGRAM_FILE,
                          Workspace.load(tmp_path))
    assert any(p.startswith("✗ 3 行目") and "出力がありません" in p for p in problems)


# --- D ------------------------------------------------------------------------


def test_D_declared_outputs_that_nothing_makes_are_still_refused(tmp_path: Path):
    folder = element(tmp_path, "t/書いただけ", DECLARED_NOT_MADE)
    errors = [d for d in validate(load_scenario(folder / "element.yaml"))
              if d.severity == "error"]
    assert errors and "outputs の 状態 を read しているステップがありません" in errors[0].message
    assert any(p.startswith("✗") for p in check_file(folder / "element.yaml",
                                                      Workspace.load(tmp_path)))
    assert not readiness.of_skill(folder).ready  # 使えるにもならない


# --- E ------------------------------------------------------------------------


def test_E_an_element_that_returns_values_works_as_before(tmp_path: Path):
    folder = element(tmp_path, "t/読む", WITH_OUTPUT)
    assert validate(load_scenario(folder / "element.yaml")) == []
    program(tmp_path, "結果 = 状態を読む()\n状態 = 結果.状態\n", {"状態を読む": "t/読む"})
    (tmp_path / "programs" / "仕事" / PROGRAM_FILE).write_text(
        '"""仕事\n\n@output 状態\n"""\n\n結果 = 状態を読む()\n状態 = 結果.状態\n',
        encoding="utf-8")
    outputs, calls = run_program(tmp_path, {"状態を読む": {"状態": "本確"}})
    assert outputs == {"状態": "本確"} and calls == ["状態を読む"]


# --- F ------------------------------------------------------------------------


def test_F_a_step_that_is_not_found_still_fails(tmp_path: Path):
    folder = element(tmp_path, "t/押す", "name: t.押す\ntitle: 押す\nsteps:\n"
                                        "  - say: 最大化を押す\n    click: 最大化\n"
                                        "    timeout: 0\n")
    result = session(tmp_path).try_element(folder, {})
    assert result.status == "failed"
    assert result.failure["reason"] == "not_found"
    assert result.failure["step"] == 1


# --- G ------------------------------------------------------------------------


def test_G_no_outputs_does_not_make_a_draft_usable_by_itself(tmp_path: Path):
    draft = KEYS_ONLY.replace("title: キーを押すだけ", "title: キーを押すだけ\nstatus: 下書き")
    folder = element(tmp_path, "t/キーだけ", draft)
    assert not readiness.of_skill(folder).ready  # 出力が無くても下書きは下書き
    failing = element(tmp_path, "t/止まる", draft.replace(
        "    key: \"x\"\n", "    click: 無い\n    timeout: 0\n"))
    assert session(tmp_path).try_element(failing, {}).status == "failed"
    assert not readiness.of_skill(failing).ready  # 途中で止まったら下書きのまま
    assert session(tmp_path).try_element(folder, {}).status == "ok"
    assert readiness.of_skill(folder).ready  # 最後まで通ったから使える
