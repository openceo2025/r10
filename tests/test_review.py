"""録ったものを見直す（D-062）。窓は出さず、見直しの結果の作り方だけを見る。"""

from __future__ import annotations

from r10.agent.record import FLAG, IME_TEXT, Draft
from r10.studio.review import reviewed


def recorded() -> Draft:
    return Draft(steps=[
        {"say": "X - Google Chrome を前面に出す", "window": {"title": "X - Google Chrome"}},
        {"say": "部品1 を押す", "image": "部品1", FLAG: "picture"},
        {"say": "日本語を打つ", "paste": IME_TEXT, FLAG: "ime"},
        {"say": "vk58 を押す", "key": "vk58", FLAG: "unknown_key"},
        {"say": "「ポストする」を押す", "click": "ポストする"},
    ], pictures={"部品1": b"PNG1", "部品2": b"unused"}, shots={1: b"S1", 4: b"S4"},
        first_window="X - Google Chrome")


def test_steps_left_out_are_gone_and_pictures_follow_what_is_kept():
    out = reviewed(recorded(), [True, False, True, False, True], {2: "テスト"})
    assert [s["say"] for s in out.steps] == [
        "X - Google Chrome を前面に出す", "「テスト」と打つ", "「ポストする」を押す"]
    assert out.steps[1] == {"say": "「テスト」と打つ", "paste": "テスト"}
    assert out.pictures == {}  # 外した手順の絵は持っていかない
    assert out.shots == {2: b"S4"}  # 押した瞬間の絵は、新しい番号に付け替える
    assert all(FLAG not in step for step in out.steps)


def test_japanese_left_empty_asks_a_person_when_running():
    out = reviewed(recorded(), [False, False, True, False, False], {})
    assert out.steps == [{"say": "日本語を打つ",
                          "confirm": "ここで日本語を打ってください。打ち終わったら OK を押してください"}]


def test_the_starting_state_is_checked_by_the_judge_and_stops_when_wrong():
    out = reviewed(recorded(), [True] * 5, {2: "テスト"},
                   before="X に仕事用のアカウントで入っている", by_judge=True)
    judge, verify = out.steps[0], out.steps[1]
    assert "仕事用のアカウント" in judge["judge"]["始める前の状態"]["question"]
    assert verify["verify"] == {"始める前の状態": "はい、その状態です"}


def test_the_starting_state_can_be_asked_of_a_person_instead():
    out = reviewed(recorded(), [True] * 5, {}, before="ブラウザが開いている")
    assert out.steps[0]["confirm"].startswith("ブラウザが開いている")


def test_the_reviewed_draft_passes_the_checks(tmp_path):
    """見直した結果は、そのまま検査を通る（承認で弾かれない）。"""
    from r10.engine import load_scenario, validate

    out = reviewed(recorded(), [True, True, True, False, True], {2: "テスト"},
                   before="X に入っている", by_judge=True)
    folder = tmp_path / "x"
    folder.mkdir()
    out.save(folder)
    (folder / "element.yaml").write_text(out.yaml("x", "x"), encoding="utf-8")
    problems = [d for d in validate(load_scenario(folder / "element.yaml"))
                if d.severity == "error"]
    assert not problems, problems
