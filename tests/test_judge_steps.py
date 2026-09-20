"""``judge:`` — 印を付けた場所だけで SLM に聞く。

判定器そのものの振る舞いは :mod:`tests.test_judge` で見ている。ここで
確かめるのは**エンジンとの噛み合わせ**:

    印の無い手順では 1 度も呼ばれないこと
    判定器が無ければ、画面に触る前に止まること
    選ばれた行を、r10 が自分の座標で押せること
    決められなかったら人に聞き、その返事ごともう一度選ぶこと
    聞く相手もいなければ、点数を見せて止まること

台本の判定器（:class:`r10.judge.Scripted`）なのでモデルは要らない。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from r10.engine import Runner, load_scenario, validate
from r10.input import Hands
from r10.judge import ASK_TEXT, Judge
from r10.judge import Scripted as ScriptedJudge
from r10.ocr.replay import Scripted as ScriptedOcr
from r10.screen import Eyes, Frame
from r10.types import Box

NOW = datetime(2026, 9, 5)


def table_screen(status_for_5: str = "未処理") -> list[Box]:
    return [
        Box("勤務表（当月）", 20, 100, 120, 22),
        Box("日付", 40, 200, 40, 20),
        Box("状態", 200, 200, 40, 20),
        Box("実働", 360, 200, 40, 20),
        Box("9/4", 30, 240, 40, 20),
        Box("本確", 190, 240, 40, 20),
        Box("8:15", 350, 240, 50, 20),
        Box("9/5", 30, 280, 40, 20),
        Box(status_for_5, 190, 280, 60, 20),
        Box("8:15", 350, 280, 50, 20),
    ]


def picture(region=None) -> Frame:
    """本物の画素。印を描くので、形だけの偽物では足りない。"""
    return Frame(Image.new("RGB", (640, 400), "white"), (0, 0))


def build(script, *, judge=None, ask=None, dry=False, **kw):
    eyes = Eyes(ScriptedOcr(script), capturer=picture)
    hands = Hands(dry=True)  # テストが本物の画面を押さないこと（D-018）
    ticks = iter(range(0, 10_000))
    runner = Runner(eyes, hands, dry=dry, clock=lambda: float(next(ticks)),
                    sleeper=lambda _: None, activate_windows=False,
                    ask=ask, now=NOW, judge=judge, **kw)
    return runner, hands


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "element.yaml"
    path.write_text(text, encoding="utf-8")
    return path


CHOOSING = """
name: socia.判断
title: 休みかどうか
outputs:
  今日の予定:
steps:
  - say: 今日やることを決める
    judge:
      今日の予定:
        question: "今日は日次処理をやる日ですか"
        choices: ["日次処理をやる", "休みなので何もしない"]
"""

ROWS = """
name: socia.今日の行
title: 今日の行を選ぶ
outputs:
  今日の行:
steps:
  - say: 今日の行を選ぶ
    judge:
      今日の行:
        question: "今日の勤務行はどれですか"
        rows: {in_table: "状態", columns: [日付, 状態]}
  - say: その行の状態を押す
    click_cell:
      in_row: {text: "${read.今日の行.日付}", column: "日付"}
      column: "状態"
"""


# --- 選ばせる -----------------------------------------------------------------


def test_a_marked_step_asks_the_judge_and_keeps_the_answer(tmp_path: Path):
    judge = Judge(ScriptedJudge(answers={"日次処理をやる": 3.0,
                                         "休みなので何もしない": 0.0}))
    runner, _ = build(lambda n: table_screen(), judge=judge)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs == {"今日の予定": "日次処理をやる"}


def test_the_screen_is_shown_to_the_judge(tmp_path: Path):
    backend = ScriptedJudge(answers={"日次処理をやる": 3.0, "休みなので何もしない": 0.0})
    runner, _ = build(lambda n: table_screen(), judge=Judge(backend))
    runner.run(load_scenario(write(tmp_path, CHOOSING)))
    real = [a for a in backend.asked if a.images]
    assert real, "画面を見せずに判断していた"


def test_look_false_keeps_the_picture_out_of_it(tmp_path: Path):
    text = CHOOSING.replace('question: "今日は日次処理をやる日ですか"',
                            'question: "今日は日次処理をやる日ですか"\n        look: false')
    backend = ScriptedJudge(answers={"日次処理をやる": 3.0, "休みなので何もしない": 0.0})
    runner, _ = build(lambda n: table_screen(), judge=Judge(backend))
    runner.run(load_scenario(write(tmp_path, text)))
    assert not any(a.images for a in backend.asked)


def test_a_step_without_the_mark_never_reaches_the_judge(tmp_path: Path):
    """**印の無いところでは 1 行も呼ばない。** それが「印を付けた場所だけ」。"""
    backend = ScriptedJudge(answers={"あ": 1.0})
    plain = """
name: socia.素
title: 素の実行要素
outputs:
  状態:
steps:
  - say: 状態を読む
    read:
      状態: {in_row: {text: "9/5", column: "日付"}, column: "状態",
             expect: [未処理, 本確]}
"""
    runner, _ = build(lambda n: table_screen(), judge=Judge(backend))
    result = runner.run(load_scenario(write(tmp_path, plain)))
    assert result.ok
    assert backend.asked == []


# --- 行に印を付ける -----------------------------------------------------------


def test_the_judge_picks_a_row_and_r10_clicks_it(tmp_path: Path):
    """選ぶのは判定器、押すのは r10。座標はモデルに言わせない。"""
    judge = Judge(ScriptedJudge(answers={"日付=9/5、状態=未処理": 3.0,
                                         "日付=9/4、状態=本確": 0.0}))
    runner, hands = build(lambda n: table_screen(), judge=judge)
    result = runner.run(load_scenario(write(tmp_path, ROWS)))
    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs == {"今日の行": {"日付": "9/5", "状態": "未処理"}}
    kinds = [kind for kind, _ in hands.actions]
    assert kinds == ["click"]
    _, (x, y, _clicks) = hands.actions[0]
    assert 190 <= x <= 260 and 280 <= y <= 300  # 9/5 の行の「状態」


def test_the_marked_picture_carries_one_tag_per_row(tmp_path: Path):
    backend = ScriptedJudge(answers={"日付=9/5、状態=未処理": 3.0,
                                     "日付=9/4、状態=本確": 0.0})
    runner, _ = build(lambda n: table_screen(), judge=Judge(backend))
    runner.run(load_scenario(write(tmp_path, ROWS)))
    shown = [a for a in backend.asked if a.images]
    assert shown
    text = shown[0].text
    assert "A: 日付=9/4、状態=本確" in text
    assert "B: 日付=9/5、状態=未処理" in text


def test_a_table_with_too_many_rows_is_refused_not_guessed(tmp_path: Path):
    from r10.engine import MAX_MARKS

    boxes = [Box("日付", 40, 200, 40, 20), Box("状態", 200, 200, 40, 20)]
    for index in range(MAX_MARKS + 1):
        y = 240 + index * 30
        boxes += [Box(f"9/{index + 1}", 30, y, 40, 20), Box("本確", 190, y, 40, 20)]
    judge = Judge(ScriptedJudge())
    runner, hands = build(lambda n: boxes, judge=judge)
    result = runner.run(load_scenario(write(tmp_path, ROWS)))
    assert not result.ok
    assert "候補が" in result.failed[0].detail
    assert "where で絞る" in result.failed[0].detail
    assert hands.actions == []


# --- 決められないとき ---------------------------------------------------------


def test_an_undecided_judge_asks_the_human_and_then_decides(tmp_path: Path):
    """迷ったら聞く。**返事は文脈として渡し、選ぶのは同じ道を通す。**"""
    backend = ScriptedJudge(answers={"日次処理をやる": 1.0, "休みなので何もしない": 0.9},
                            words=["今日は出勤日ですか？"])
    asked: list[str] = []

    def answer(question: str) -> str:
        asked.append(question)
        backend.answers = {"日次処理をやる": 5.0, "休みなので何もしない": 0.0}
        return "はい、出勤日です"

    runner, _ = build(lambda n: table_screen(), judge=Judge(backend), ask=answer)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert result.ok, [o.detail for o in result.failed]
    assert asked == ["今日は出勤日ですか？"]
    assert result.outputs == {"今日の予定": "日次処理をやる"}
    assert any("はい、出勤日です" in a.text for a in backend.asked)


def test_with_nobody_to_ask_it_stops_and_shows_its_working(tmp_path: Path):
    backend = ScriptedJudge(answers={"日次処理をやる": 1.0, "休みなので何もしない": 0.9},
                            words=["今日は出勤日ですか？"])
    runner, hands = build(lambda n: table_screen(), judge=Judge(backend), ask=None)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert not result.ok
    detail = result.failed[0].detail
    assert "聞く相手もいません" in detail
    assert "今日は出勤日ですか？" in detail
    assert "日次処理をやる" in detail  # 点数つきで並ぶ
    assert hands.actions == []


def test_the_ask_label_reaches_the_human_too(tmp_path: Path):
    backend = ScriptedJudge(answers={"日次処理をやる": 0.0, "休みなので何もしない": 0.0,
                                     ASK_TEXT: 9.0},
                            words=["この画面は初めてです。どうしますか？"])
    seen: list[str] = []

    def answer(question: str) -> str:
        seen.append(question)
        backend.answers = {"日次処理をやる": 9.0, "休みなので何もしない": 0.0}
        return "日次処理をやってください"

    runner, _ = build(lambda n: table_screen(), judge=Judge(backend), ask=answer)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert seen == ["この画面は初めてです。どうしますか？"]
    assert result.outputs == {"今日の予定": "日次処理をやる"}


# --- 判定器が無い -------------------------------------------------------------


def test_without_a_judge_the_step_stops_and_explains_how_to_get_one(tmp_path: Path):
    runner, hands = build(lambda n: table_screen(), judge=None)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert not result.ok
    detail = result.failed[0].detail
    assert "判定器" in detail
    assert "llama-server" in detail
    assert hands.actions == []


def test_a_dry_run_says_it_did_not_judge(tmp_path: Path):
    """``--dry`` は書式を見るためのもの。そのためにモデルを要求しない。"""
    runner, _ = build(lambda n: table_screen(), judge=None, dry=True)
    result = runner.run(load_scenario(write(tmp_path, CHOOSING)))
    assert result.ok
    assert any("未判断" in outcome.detail for outcome in result.outcomes)


# --- 書き方を見る -------------------------------------------------------------


def problems(tmp_path: Path, body: str) -> list[str]:
    scenario = load_scenario(write(tmp_path, body))
    return [str(d) for d in validate(scenario) if d.severity == "error"]


def test_a_judge_with_nothing_to_choose_from_is_refused(tmp_path: Path):
    body = CHOOSING.replace('        choices: ["日次処理をやる", "休みなので何もしない"]\n', "")
    assert any("choices か rows" in p for p in problems(tmp_path, body))


def test_a_judge_without_a_question_is_refused(tmp_path: Path):
    body = CHOOSING.replace('        question: "今日は日次処理をやる日ですか"\n', "")
    assert any("question がありません" in p for p in problems(tmp_path, body))


def test_one_choice_is_not_a_judgement(tmp_path: Path):
    body = CHOOSING.replace('["日次処理をやる", "休みなので何もしない"]', '["日次処理をやる"]')
    assert any("2 つ以上" in p for p in problems(tmp_path, body))


def test_choices_and_rows_cannot_both_be_written(tmp_path: Path):
    body = CHOOSING.replace('        choices: ["日次処理をやる", "休みなので何もしない"]',
                            '        choices: ["あ", "い"]\n        rows: {in_table: "状態"}')
    assert any("同時に書けません" in p for p in problems(tmp_path, body))


def test_rows_without_a_table_is_refused(tmp_path: Path):
    body = ROWS.replace('rows: {in_table: "状態", columns: [日付, 状態]}', "rows: {columns: [日付]}")
    assert any("in_table がありません" in p for p in problems(tmp_path, body))


def test_a_judged_value_counts_as_an_output(tmp_path: Path):
    """``outputs`` に書いた名前は judge でも作れる——read だけが作る訳ではない。"""
    assert problems(tmp_path, CHOOSING) == []


# --- 1 行から列を取り出す -----------------------------------------------------


def test_a_column_of_a_judged_row_can_be_pointed_at():
    from r10.variables import Context, VariableError, expand

    ctx = Context(reads={"今日の行": {"日付": "9/5", "状態": "未処理"}})
    assert expand("${read.今日の行.日付}", ctx) == "9/5"
    with pytest.raises(VariableError, match="列「曜日」がありません"):
        expand("${read.今日の行.曜日}", ctx)


# --- 決められる場所では呼ばない -----------------------------------------------


def test_one_candidate_is_taken_without_asking_the_model(tmp_path: Path):
    """``where`` で 1 行に絞れたなら、それが答。**聞けば外す目が増えるだけ。**"""
    body = ROWS.replace('rows: {in_table: "状態", columns: [日付, 状態]}',
                        'rows: {in_table: "状態", columns: [日付, 状態],\n'
                        '               where: {状態: "未処理"}}')
    backend = ScriptedJudge()
    runner, hands = build(lambda n: table_screen(), judge=Judge(backend))
    result = runner.run(load_scenario(write(tmp_path, body)))
    assert result.ok, [o.detail for o in result.failed]
    assert result.outputs == {"今日の行": {"日付": "9/5", "状態": "未処理"}}
    assert backend.asked == []  # 判定器には 1 度も聞いていない
    assert [kind for kind, _ in hands.actions] == ["click"]


def test_a_table_that_cannot_be_found_says_so(tmp_path: Path):
    """表を掴めない道でも、ちゃんと文になって返ること。

    ここは一度 `UnboundLocalError` になっていた——同じ関数の中で
    `describe` という名前を局所変数にも使っていたため。失敗の道は
    失敗したときにしか通らないので、テストで通しておく。
    """
    body = ROWS.replace('in_table: "状態"', 'in_table: "そんな列はない"')
    runner, hands = build(lambda n: table_screen(), judge=Judge(ScriptedJudge()))
    result = runner.run(load_scenario(write(tmp_path, body)))
    assert not result.ok
    assert "そんな列はない" in result.failed[0].detail
    assert hands.actions == []
