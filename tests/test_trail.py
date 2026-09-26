"""パンくずと、教わったこと。

常駐する r10 が 1 日じゅう持ち歩くもの。ここで効くのは中身より**壊れ方**:
記録が壊れても実行は止めない、読めない行は飛ばす、書けなくても進む。
記録のために業務が止まるのは本末転倒（Journal と同じ立場）。
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from r10.agent import knowledge
from r10.agent.trail import Entry, Trail, days, now_line
from r10.judge import Judge, Scripted


# --- パンくず -----------------------------------------------------------------


def test_what_happened_today_comes_back_in_order(tmp_path: Path):
    trail = Trail(tmp_path)
    trail.add("run", "勤怠管理/日次処理 を始めた")
    trail.add("done", "勤怠管理/日次処理: 状態=本確")
    assert [e.kind for e in trail.entries()] == ["run", "done"]
    assert "勤怠管理/日次処理: 状態=本確" in trail.lines()[-1]


def test_a_fresh_reader_sees_what_another_process_wrote(tmp_path: Path):
    Trail(tmp_path).add("note", "おはよう")
    assert [e.text for e in Trail(tmp_path).entries()] == ["おはよう"]


def test_a_broken_line_is_skipped_rather_than_fatal(tmp_path: Path):
    trail = Trail(tmp_path)
    trail.add("note", "1 行目")
    with trail.path.open("a", encoding="utf-8") as handle:
        handle.write("{これは JSON ではない\n\n")
    trail.add("note", "3 行目")
    assert [e.text for e in Trail(tmp_path).entries()] == ["1 行目", "3 行目"]


def test_only_the_recent_lines_go_to_the_judge(tmp_path: Path):
    trail = Trail(tmp_path)
    for index in range(50):
        trail.add("note", f"{index}")
    assert len(trail.lines(limit=5)) == 5
    assert trail.lines(limit=5)[-1].endswith("49")


def test_each_day_is_its_own_file(tmp_path: Path):
    Trail(tmp_path, date(2026, 9, 19)).add("note", "きのう")
    Trail(tmp_path, date(2026, 9, 20)).add("note", "きょう")
    assert days(tmp_path) == [date(2026, 9, 20), date(2026, 9, 19)]
    assert [e.text for e in Trail(tmp_path, date(2026, 9, 19)).entries()] == ["きのう"]


def test_the_day_is_named_with_its_weekday(tmp_path: Path):
    assert Trail(tmp_path, date(2026, 9, 20)).heading() == "2026-09-20（日）"


def test_now_carries_the_weekday_because_holidays_depend_on_it():
    """曜日を渡さないと、モデルは曜日を自分で計算して外す。"""
    assert now_line(datetime(2026, 9, 20, 9, 31)) == "2026-09-20（日）09:31"


def test_a_judgement_is_written_with_its_working(tmp_path: Path):
    trail = Trail(tmp_path)
    judge = Judge(Scripted(answers={"やる": 3.0, "やらない": 0.0}), record=trail.judged)
    judge.choose("どうする", ["やる", "やらない"], kind="今日の一手")
    entry = trail.entries()[-1]
    assert entry.kind == "judge"
    assert "「やる」を選んだ" in entry.text
    assert entry.detail["chose"] == "やる"
    assert entry.detail["margin"] == 3.0
    assert set(entry.detail["labels"]) >= {"A", "B"}


def test_an_undecided_judgement_says_so(tmp_path: Path):
    trail = Trail(tmp_path)
    judge = Judge(Scripted(answers={"あ": 1.0, "い": 0.95}, words=["どっち？"]),
                  record=trail.judged)
    judge.choose("q", ["あ", "い"])
    assert "人に聞く" in trail.entries()[-1].text


def test_a_line_reads_as_a_sentence_for_the_judge(tmp_path: Path):
    entry = Entry(datetime(2026, 9, 20, 9, 31), "done", "日次処理: 状態=本確")
    assert entry.line() == "09:31 完了 日次処理: 状態=本確"


def test_writing_into_an_impossible_place_does_not_raise(tmp_path: Path):
    """記録できないことで業務を止めない。"""
    trail = Trail(tmp_path / "file")
    (tmp_path / "file").write_text("私はフォルダではない", encoding="utf-8")
    trail.add("note", "書けないはず")
    assert trail.entries() == [] or True  # 例外が出ないことが全部


# --- 教わったこと -------------------------------------------------------------


def test_what_a_person_taught_is_kept_where_they_taught_it(tmp_path: Path):
    note = knowledge.add(tmp_path, "この列の「未」は未処理のこと",
                         "状況列の「未」は未処理を表す")
    assert note.text == "状況列の「未」は未処理を表す"
    assert knowledge.lines(tmp_path) == ("状況列の「未」は未処理を表す",)
    assert knowledge.path_of(tmp_path).exists()


def test_the_persons_own_words_are_kept_too(tmp_path: Path):
    """言い換えた文だけ残すと、あとで人が直せない。"""
    knowledge.add(tmp_path, "ここは押しちゃだめ", "月次確定ボタンは押さない")
    assert knowledge.load(tmp_path)[0].said == "ここは押しちゃだめ"


def test_the_drawn_box_is_kept_next_to_the_note(tmp_path: Path):
    note = knowledge.add(tmp_path, "ここ", "ここ", png=b"\x89PNG\r\n\x1a\n",
                         region={"x": 10, "y": 20, "w": 30, "h": 40})
    assert note.image == "knowledge/001.png"
    assert (tmp_path / note.image).exists()
    assert note.region["w"] == 30


def test_knowledge_is_gathered_from_the_node_and_everything_above_it(tmp_path: Path):
    """業務に教えたことは、その下の実行要素でも効く。"""
    element = tmp_path / "elements" / "socia" / "日次処理"
    element.mkdir(parents=True)
    knowledge.add(tmp_path, "土日は動かさない", "土日は業務を動かさない")
    knowledge.add(element, "「未」は未処理", "状況列の「未」は未処理")
    got = knowledge.gather(tmp_path, element)
    assert got == ("土日は業務を動かさない", "状況列の「未」は未処理")


def test_a_broken_knowledge_file_is_ignored_not_fatal(tmp_path: Path):
    knowledge.path_of(tmp_path).write_text("[[[ これは YAML ではない", encoding="utf-8")
    assert knowledge.load(tmp_path) == []


def test_the_judge_boils_a_persons_words_into_one_sentence(tmp_path: Path):
    judge = Judge(Scripted(words=["状況列の「未」は未処理を表す。"]))
    note = knowledge.teach(judge, tmp_path, "ここの「未」って未処理って意味ね")
    assert note.learned == "状況列の「未」は未処理を表す。"
    assert note.said == "ここの「未」って未処理って意味ね"


def test_if_the_judge_cannot_boil_it_down_the_words_are_kept_as_they_are(tmp_path: Path):
    """覚えないより、そのまま覚えるほうがいい。"""
    judge = Judge(Scripted(words=[]))
    note = knowledge.teach(judge, tmp_path, "ここは押しちゃだめ")
    assert note.text == "ここは押しちゃだめ"


# --- ワークスペースの直下には置かない -----------------------------------------


def test_the_workspace_root_is_not_a_place_to_remember_things(tmp_path: Path):
    """根に置いた知識は、どこからも探されない場所に溜まる（実際に起きた）。"""
    reason = knowledge.refusal(tmp_path, tmp_path)
    assert reason and "直下には覚えられません" in reason


def test_a_node_inside_the_tree_is_fine(tmp_path: Path):
    node = tmp_path / "programs" / "勤怠管理"
    node.mkdir(parents=True)
    assert knowledge.refusal(tmp_path, node) is None
    assert knowledge.refusal(tmp_path, tmp_path / "elements") is None


def test_somewhere_else_under_the_workspace_is_refused(tmp_path: Path):
    (tmp_path / "runs").mkdir()
    reason = knowledge.refusal(tmp_path, tmp_path / "runs")
    assert reason and "programs/ か elements/" in reason


def test_outside_the_workspace_is_refused(tmp_path: Path):
    reason = knowledge.refusal(tmp_path / "space", tmp_path / "elsewhere")
    assert reason and "外には覚えられません" in reason


def test_broken_lines_are_skipped_not_fatal(tmp_path: Path):
    from r10.agent.trail import Trail

    trail = Trail(tmp_path)
    trail.folder.mkdir(parents=True)
    trail.path.write_text('[1, 2]\n"text"\n{"at": "2026-09-27T10:00:00", "kind": "note", '
                          '"text": "ok", "detail": [1]}\n', encoding="utf-8")
    entries = trail.entries()
    assert [e.text for e in entries] == ["ok"] and entries[0].detail == {}
