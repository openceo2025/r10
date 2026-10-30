"""戻れない一手を打ったかは、手を出し始めた手順の記録で見る（D-064）。

2026-10-30、Publisher の依頼で note を公開したとき、「投稿する」を押したあと
知らせの窓を待って時間切れになった。R10 はこれを「投稿の手前で止まった
（retryable）」と記録した——出し直していたら、記事が二重に公開されていた。

止まった場所の記録（failure の element）は、プログラムの中の呼び名
（.ref の名前「公開する」）で、判定は実行要素の ``name:``（note.公開する）と
比べていた。一致しないので、どこで止まっても「押す前」になっていた。

ここでは、そのときと同じ形（プログラム → .ref「公開する」→ note.公開する）を
画面なしで本当に走らせ、押したあとで止まったら outcome_unknown、押す前なら
failed になることを確かめる。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from r10.publisher.executor import PROCEDURES, committed, outcome
from r10.studio.model import PROGRAM_FILE, Workspace, write_ref
from r10.types import Box

NOTE = PROCEDURES["note"]
X = PROCEDURES["x"]

# 実物（elements/note/公開する）の終わりと同じ並び: 保存 → 投稿する → 知らせの窓を待つ
AFTER_THE_CLICK = """name: note.公開する
title: note に記事を公開する
steps:
  - say: 下書き保存する
    key: ctrl+s
  - say: 投稿する（ここから先は取り消せない）
    click: 投稿する
  - say: 公開の知らせの窓を待つ
    wait: 公開されました
    timeout: 0
"""
BEFORE_THE_CLICK = """name: note.公開する
title: note に記事を公開する
steps:
  - say: 下書き保存する
    key: ctrl+s
  - say: 公開の設定が出るまで待つ
    wait: 公開の設定
    timeout: 0
  - say: 投稿する（ここから先は取り消せない）
    click: 投稿する
"""


def workspace(root: Path, element: str, *, where: str = "note/公開する",
              called: str = "公開する") -> Path:
    folder = root / "elements" / where
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "element.yaml").write_text(element, encoding="utf-8")
    program = root / "programs" / "note" / "公開する"
    program.mkdir(parents=True, exist_ok=True)
    (program / PROGRAM_FILE).write_text(f'"""note に記事を公開する"""\n\n{called}()\n',
                                        encoding="utf-8")
    write_ref(program, called, folder, root)
    return program


def run(root: Path, program: Path):
    from r10.input import Hands
    from r10.ocr.replay import Scripted
    from r10.screen import Eyes, Frame
    from r10.session import Session

    session = Session(Workspace.load(root), shots=False)
    # 画面には「投稿する」のボタンだけがある。知らせの窓は出てこない
    session._eyes_by_engine[None] = Eyes(
        Scripted(lambda _n: [Box("投稿する", 10, 10, 60, 20)]),
        capturer=lambda region=None: Frame(Image.new("RGB", (200, 100), "white"), (0, 0)))
    session._hands = Hands(dry=True)
    return session.run(Workspace.load(root).program(program))


def test_a_timeout_after_clicking_publish_is_outcome_unknown_and_never_retried(tmp_path):
    """2026-10-30 の段階B と同じ: 押したあと、知らせの窓を待って止まる。"""
    result = run(tmp_path, workspace(tmp_path, AFTER_THE_CLICK))
    assert result.status == "failed"
    # 止まった場所の記録は、プログラムの中の呼び名で来る（これが取り違えの元）
    assert result.failure["element"] == "公開する"
    assert result.failure["element_name"] == "note.公開する"
    assert result.failure["reason"] in ("timeout", "not_found")  # 理由はどちらでも
    assert committed(result, NOTE, tmp_path)
    status, error = outcome(result, NOTE, tmp_path)
    assert status == "outcome_unknown"
    assert error["code"] == "sent_but_unconfirmed" and error["retryable"] is False


def test_a_stop_before_the_click_is_failed_and_may_be_retried(tmp_path):
    result = run(tmp_path, workspace(tmp_path, BEFORE_THE_CLICK))
    assert result.status == "failed" and result.failure["step"] == 2
    assert not committed(result, NOTE, tmp_path)
    status, error = outcome(result, NOTE, tmp_path)
    assert status == "failed" and error["retryable"] is True


def test_the_record_of_the_click_wins_over_where_the_run_stopped(tmp_path):
    """止まった場所の記録が無くても（実行要素の外の例外など）、押しかけたなら送ったかもしれない。"""
    workspace(tmp_path, AFTER_THE_CLICK)
    folder = str(tmp_path / "elements" / "note" / "公開する")
    began = [{"element": "note.公開する", "folder": folder, "step": 1, "verb": "key",
              "argument": "ctrl+s"},
             {"element": "note.公開する", "folder": folder, "step": 2, "verb": "click",
              "argument": "投稿する"}]
    for failure in ({}, {"element": "公開する", "folder": folder, "step": 1,
                         "reason": "verify_failed"}):
        status, error = outcome(SimpleNamespace(status="failed", failure=failure, begun=began),
                                NOTE, tmp_path)
        assert status == "outcome_unknown" and error["retryable"] is False
    # 押す前に止まった記録だけなら、送っていない
    status, error = outcome(SimpleNamespace(status="failed", begun=began[:1], failure={
        "element": "公開する", "folder": folder, "step": 1, "reason": "timeout"}),
        NOTE, tmp_path)
    assert status == "failed" and error["retryable"] is True


def test_the_x_post_key_is_found_by_its_place_too(tmp_path):
    """X も同じ: 呼び名「投稿する」と name「x.投稿する」は違う。場所で見分ける。"""
    folder = tmp_path / "elements" / "x" / "投稿する"
    folder.mkdir(parents=True)
    (folder / "element.yaml").write_text(
        "name: x.投稿する\ntitle: t\nsteps:\n"
        "  - paste: a\n  - key: ctrl+enter\n  - wait: 送信しました\n", encoding="utf-8")
    result = SimpleNamespace(status="failed", begun=[], failure={
        "element": "投稿する", "folder": str(folder), "step": 3, "reason": "timeout"})
    status, error = outcome(result, X, tmp_path)
    assert status == "outcome_unknown" and error["retryable"] is False
