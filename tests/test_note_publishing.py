"""note に記事を公開する — 違うアカウントで出さない、違う中身で出さない（D-083）。

実際の Chrome も note も使わない。画面の文字とクリップボードを差し替えて、
仕組みだけを見る。

    本文の Markdown は、貼る HTML と、欄に入ったときの形の 2 つになる
    欄の中身との照合は、空行と箇条書きの印だけそろえ、字は 1 文字も寄せない
    アカウントは設定のページに出る ID だけで照合する（@ID は出ない。OCR が _ で割る）
    成功は、登録した ID の下の記事の URL と、そのページの題名を見てから
    手順は実機で確かめるまで「下書き」で、Publisher の依頼では走らせない
    画像・有料・ハッシュタグは断る（一部だけを公開しない）
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import article
from r10.engine import handles_in, load_scenario, validate
from r10.matching import narrow
from r10.publisher import protocol
from r10.publisher.executor import PROCEDURES, Desk, inputs_for, outcome, secrets_of
from r10.publisher.store import Store
from r10.types import Box

NOTE_SKILL = Path(__file__).resolve().parents[1] / "elements" / "note" / "公開する" / "element.yaml"
needs_note_skill = pytest.mark.skipif(not NOTE_SKILL.exists(),
                                      reason="note のスキル（elements/note/公開する）が入っていません")

BODY = """## はじめに

R10 から note への**テスト**です。

- 一つ目
- 二つ目

1. 手順A
2. 手順B

詳しくは[こちら](https://example.com/a)を見てください。
"""
TITLE = "R10 のテスト記事"
# Chrome が書式付きの欄を全部コピーしたときの形（の想定）: 空行が増え、
# 箇条書きに印が付き、リンクは文字だけになる。
COPIED = ("はじめに\n\nR10 から note へのテストです。\n\n• 一つ目\n• 二つ目\n\n"
          "1. 手順A\n2. 手順B\n\n詳しくはこちらを見てください。\n")


# --- 本文の形 ------------------------------------------------------------------


def test_markdown_becomes_formatted_html_and_the_text_the_screen_shows():
    fragment, text = article.render(BODY)
    assert "<h2>はじめに</h2>" in fragment
    assert "<strong>テスト</strong>" in fragment
    assert "<ul><li>一つ目</li><li>二つ目</li></ul>" in fragment
    assert "<ol><li>手順A</li><li>手順B</li></ol>" in fragment
    assert '<a href="https://example.com/a">こちら</a>' in fragment
    assert text.splitlines() == ["はじめに", "R10 から note へのテストです。", "一つ目", "二つ目",
                                 "手順A", "手順B", "詳しくはこちらを見てください。"]


def test_small_headings_quotes_code_and_rules():
    fragment, text = article.render("### 小見出し\n> 引用です\n```\nprint(1)\n```\n---\n`x` と <b>")
    assert "<h3>小見出し</h3>" in fragment
    assert "<blockquote><p>引用です</p></blockquote>" in fragment
    assert "<pre><code>print(1)</code></pre>" in fragment and "<hr>" in fragment
    assert "<code>x</code> と &lt;b&gt;" in fragment  # 本文の < は書式にしない
    assert text.splitlines() == ["小見出し", "引用です", "print(1)", "x と <b>"]


def test_the_copied_box_matches_when_only_blank_lines_and_bullets_differ():
    assert article.visible(COPIED) == article.expected(BODY)


def test_one_different_character_does_not_match():
    for changed in (COPIED.replace("テスト", "テスㇳ"), COPIED.replace("手順A", "手順Ａ"),
                    COPIED.replace("一つ目", "一つ目。"), "タイトル\n" + COPIED):
        assert article.visible(changed) != article.expected(BODY)


def test_images_in_the_body_are_refused():
    assert article.problems("見て ![図](a.png)")
    assert not article.problems(BODY)


def test_the_clipboard_html_says_where_the_fragment_is():
    data = article.cf_html("<p>日本語</p>")
    head = data.split(b"<html>")[0].decode("ascii")
    fields = dict(line.split(":", 1) for line in head.strip().splitlines())
    start, end = int(fields["StartFragment"]), int(fields["EndFragment"])
    assert data[start:end].decode("utf-8") == "<p>日本語</p>"
    assert data[int(fields["StartHTML"]):int(fields["EndHTML"])].startswith(b"<html>")
    assert int(fields["EndHTML"]) == len(data)


def test_only_a_published_article_under_the_registered_id_is_taken():
    prefix = "https://note.com/nicchi/n/"
    assert article.article_url("https://note.com/nicchi/n/n1a2b3c4d5e6f\n", prefix) \
        == "https://note.com/nicchi/n/n1a2b3c4d5e6f"
    assert article.article_url("https://note.com/nicchi/n/n1a2b3c4d5e6f/", prefix)
    assert not article.article_url("https://editor.note.com/notes/n1a2b3c4/edit/", prefix)
    assert not article.article_url("https://note.com/other/n/n1a2b3c4d5e6f", prefix)
    assert not article.article_url("https://note.com/nicchi_2/n/n1a2b3c4d5e6f", prefix)
    assert not article.article_url("https://note.com/nicchi/n/n1a2b3c4?prev_access_key=x",
                                   prefix)
    assert not article.article_url("https://note.com/nicchi/n/n1a2/b", prefix)
    assert article.article_key("https://note.com/nicchi/n/n1a2b3c4d5e6f") == "n1a2b3c4d5e6f"


# --- 手順として ----------------------------------------------------------------


def _run(tmp_path, text, *, clipboard="", screen=(), **inputs):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda _n: list(screen))
    hands.clipboard = clipboard
    return runner.run(load_scenario(write(tmp_path, text)), inputs), hands


BODY_CHECK = """
name: t.note
title: t
steps:
  - paste:
      markdown: "${input.本文}"
      as: 本文の文字
  - copy:
      name: 本文の中身
      visible: true
  - verify:
      本文の中身: "${read.本文の文字}"
  - key: ctrl+s
"""


def test_the_body_is_pasted_with_formatting_and_checked_before_going_on(tmp_path):
    outcome_, hands = _run(tmp_path, BODY_CHECK, clipboard=COPIED, 本文=BODY)
    assert outcome_.ok, outcome_.failed[0].detail if outcome_.failed else ""
    kinds = [kind for kind, _ in hands.actions]
    assert kinds[:2] == ["paste_html", "copy"] and ("key", "ctrl+s") in hands.actions


def test_a_changed_body_stops_before_the_next_step(tmp_path):
    outcome_, hands = _run(tmp_path, BODY_CHECK, clipboard=COPIED.replace("二つ目", "三つ目"),
                           本文=BODY)
    assert not outcome_.ok and outcome_.failed[0].reason == "verify_failed"
    assert ("key", "ctrl+s") not in hands.actions


def test_the_paste_log_line_does_not_carry_the_body(tmp_path):
    outcome_, _hands = _run(tmp_path, BODY_CHECK, clipboard=COPIED, 本文=BODY)
    assert all("一つ目" not in str(o.detail) for o in outcome_.outcomes)


ACCOUNT = """
name: t.note
title: t
steps:
  - verify_account:
      handle: nicchi
      area: anywhere
      prefix: note.com/
"""


def test_the_note_id_is_read_in_its_url_form(tmp_path):
    seen = [Box("https://note.com/nicchi", 400, 300, 200, 20)]
    assert _run(tmp_path, ACCOUNT, screen=seen)[0].ok
    for other in ("https://note.com/nicchi_novel", "@nicchi", "note.com/someone"):
        result = _run(tmp_path, ACCOUNT, screen=[Box(other, 400, 300, 200, 20)])[0]
        assert not result.ok and result.failed[0].reason == "wrong_account"


def test_the_url_form_is_read_anywhere_but_at_handles_stay_as_they_were():
    boxes = [Box("note.com/Nicchi", 10, 10, 100, 20), Box("@moru", 10, 900, 60, 20)]
    assert handles_in(boxes, None, "anywhere", "note.com/") == ["Nicchi"]
    assert handles_in(boxes, None, "anywhere") == ["moru"]


# 実機の設定のページ（2026-10-17）: 「note ID」の見出しの下に ID だけが出る。
BARE_ACCOUNT = """
name: t.note
title: t
steps:
  - verify_account:
      handle: joyous_fennel522
      area: anywhere
      prefix: ""
"""
SETTINGS = [Box("note ID", 600, 400, 80, 18), Box("お支払先", 100, 500, 80, 18)]


@pytest.mark.parametrize("seen", [
    [Box("joyous_fenne1522", 600, 430, 160, 18)],                  # 実測: l を 1 と読む
    [Box("joyous", 600, 430, 60, 18), Box("fenne1522", 668, 431, 90, 18)],  # 実測: _ で割れる
    [Box("joyousfennel522", 600, 430, 150, 18)],                   # _ を落とす
])
def test_the_bare_note_id_on_the_settings_page_is_matched(tmp_path, seen):
    assert _run(tmp_path, BARE_ACCOUNT, screen=SETTINGS + seen)[0].ok


@pytest.mark.parametrize("seen", [
    [Box("joyous_fennel523", 600, 430, 160, 18)],                  # 1 文字違い
    [Box("joyous_fennel522x", 600, 430, 160, 18)],                 # 長い別の ID
    [Box("joyous", 600, 430, 60, 18), Box("fennel522", 600, 600, 90, 18)],  # 別の行
    [Box("ID は joyous_fennel522 です", 600, 430, 260, 18)],         # 文の中の英数字
])
def test_another_or_unproven_note_id_stops(tmp_path, seen):
    result = _run(tmp_path, BARE_ACCOUNT, screen=SETTINGS + seen)[0]
    assert not result.ok and result.failed[0].reason == "wrong_account"


def test_the_note_id_is_read_again_until_it_appears(tmp_path):
    # 実機（2026-10-17）: 「お支払先」の直後は ID の欄がまだ無く、1 回で読むと止まった
    from tests.test_judge_steps import build, write

    late = [Box("joyous", 600, 430, 60, 18), Box("fenne1522", 668, 431, 90, 18)]

    runner, _ = build(lambda n: SETTINGS + (late if n >= 3 else []))
    assert runner.run(load_scenario(write(tmp_path, BARE_ACCOUNT)), {}).ok


def test_another_note_id_still_stops_after_waiting(tmp_path):
    from tests.test_judge_steps import build, write

    other = [Box("joyous_fennel523", 600, 430, 160, 18)]
    runner, _ = build(lambda n: SETTINGS + (other if n >= 3 else []))
    result = runner.run(load_scenario(write(tmp_path, BARE_ACCOUNT)), {})
    assert not result.ok and result.failed[0].reason == "wrong_account"


# 実機（2026-10-17）: Windows OCR は編集画面の右上の 2 つのボタンを 1 つに読む。
# かたまりの真ん中はボタンの間で、押しても何も起きなかった
EDITOR_BUTTONS = [Box("***下書き保存公園に進む", 1681, 160, 202, 18)]


@pytest.mark.parametrize("target, left, right", [
    ("公開に進む", 1800, 1883),   # 実機の「公開に進む」は x 1805〜1885
    ("下書き保存", 1712, 1792),   # 実機の「下書き保存」は x 1712〜1792
])
def test_a_button_ocr_ran_into_its_neighbour_is_pressed_on_its_own_words(
        tmp_path, target, left, right):
    text = f"name: t.note\ntitle: t\nsteps:\n  - click: {target}\n"
    result, hands = _run(tmp_path, text, screen=EDITOR_BUTTONS)
    assert result.ok
    (x, _y, _n), = [a for kind, a in hands.actions if kind == "click"]
    assert left <= x <= right


def test_a_whole_box_match_is_still_pressed_in_its_middle():
    box = Box("閉じる", 397, 160, 36, 18)
    assert narrow(box, "閉じる") == box
    assert narrow(Box("***下書き保存", 1681, 160, 110, 18), "下書き保存").text == "***下書き保存"


def test_bare_ids_are_only_whole_boxes_and_neighbours_on_a_line_are_joined():
    boxes = [Box("note ID", 600, 400, 80, 18), Box("joyous", 600, 430, 60, 18),
             Box("fenne1522", 668, 431, 90, 18), Box("ログイン中です", 600, 470, 120, 18)]
    # 見出しの「note ID」も ID の形なので拾うが、照合はかたまり全体の一致なので通らない
    assert handles_in(boxes, None, "anywhere", "") == [
        "noteID", "joyous", "fenne1522", "joyous_fenne1522"]


ARTICLE = """
name: t.note
title: t
outputs:
  記事のURL:
steps:
  - verify_article:
      url: "https://note.com/nicchi/n/"
      title: "${input.題名}"
      as: 記事のURL
    timeout: 5
"""
PAGE = [Box("R10 のテスト記事", 300, 200, 300, 30), Box("nicchi", 300, 250, 60, 16)]


def test_a_published_article_is_read_from_the_address_bar_and_seen_on_its_page(tmp_path):
    url = "https://note.com/nicchi/n/n1a2b3c4d5e6f"
    outcome_, hands = _run(tmp_path, ARTICLE, clipboard=url, screen=PAGE, 題名=TITLE)
    assert outcome_.ok, outcome_.failed[0].detail if outcome_.failed else ""
    assert outcome_.outputs == {"記事のURL": url}
    assert hands.actions[:2] == [("key", "ctrl+l"), ("copy", "escape")]
    assert hands.actions[2:5] == [("key", "ctrl+l"), ("paste", url), ("key", "enter")]


@pytest.mark.parametrize("seen", ["https://editor.note.com/notes/n1a2b3c4/edit/",
                                  "https://note.com/someone/n/n1a2b3c4d5e6f"])
def test_an_editor_or_another_accounts_url_is_not_a_success(tmp_path, seen):
    outcome_, _hands = _run(tmp_path, ARTICLE, clipboard=seen, screen=PAGE, 題名=TITLE)
    assert not outcome_.ok and outcome_.failed[0].reason == "not_confirmed"
    assert "やり直さず" in outcome_.failed[0].detail


def _run_navigating(tmp_path, text, *, address, screen, **inputs):
    """アドレス欄が、最初は ``address``、URL を貼って開いたあとはその URL になる。"""
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda _n: list(screen))
    hands.clipboard = address
    pasted = hands.paste

    def paste(text_):
        pasted(text_)
        hands.clipboard = text_

    hands.paste = paste
    return runner.run(load_scenario(write(tmp_path, text)), inputs), hands


def test_the_article_url_is_made_from_the_publish_screen_note_stays_on(tmp_path):
    # 実機（2026-10-17）: 投稿後も editor.note.com/notes/{鍵}/publish/ のまま
    outcome_, hands = _run_navigating(
        tmp_path, ARTICLE, address="https://editor.note.com/notes/n143779304d47/publish/",
        screen=PAGE, 題名=TITLE)
    assert outcome_.ok, outcome_.failed[0].detail if outcome_.failed else ""
    url = "https://note.com/nicchi/n/n143779304d47"
    assert outcome_.outputs == {"記事のURL": url}
    assert ("paste", url) in hands.actions
    # 開いたあと、もう一度アドレス欄を読んで確かめる
    assert hands.actions[-2:] == [("key", "ctrl+l"), ("copy", "escape")]


def test_an_article_page_that_moved_elsewhere_is_not_a_success(tmp_path):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda _n: list(PAGE))
    hands.clipboard = "https://editor.note.com/notes/n143779304d47/publish/"
    pasted = hands.paste

    def paste(text_):  # 開いた先が別の場所（例: 編集画面）に移された
        pasted(text_)
        hands.clipboard = "https://editor.note.com/notes/n143779304d47/edit/"

    hands.paste = paste
    outcome_ = runner.run(load_scenario(write(tmp_path, ARTICLE)), {"題名": TITLE})
    assert not outcome_.ok and outcome_.failed[0].reason == "not_confirmed"
    assert "留まっていません" in outcome_.failed[0].detail


def test_only_the_publish_screen_gives_an_article_key():
    assert article.published_key("https://editor.note.com/notes/n1a2b3c4d5e6f/publish/ ") \
        == "n1a2b3c4d5e6f"
    assert article.published_key("https://editor.note.com/notes/n1a2b3c4d5e6f/publish")
    for other in ("https://editor.note.com/notes/n1a2b3c4d5e6f/edit/",
                  "https://note.com/notes/n1a2b3c4d5e6f/publish/",
                  "https://editor.note.com/notes/n1a2/b/publish/", ""):
        assert article.published_key(other) == ""


def test_the_title_must_be_seen_on_the_article_page(tmp_path):
    outcome_, _hands = _run(tmp_path, ARTICLE, clipboard="https://note.com/nicchi/n/n1a2b3c4",
                            screen=[Box("別の記事", 300, 200, 200, 30)], 題名=TITLE)
    assert not outcome_.ok and outcome_.failed[0].reason == "not_confirmed"


# --- 作った note のスキル --------------------------------------------------------


@needs_note_skill
def test_the_note_skill_checks_account_and_content_before_the_irreversible_click():
    scenario = load_scenario(NOTE_SKILL)
    assert not [d for d in validate(scenario) if d.severity == "error"]
    verbs = [step.verb for step in scenario.steps]
    clicks = [(i, str(s.argument)) for i, s in enumerate(scenario.steps) if s.verb == "click"]
    publish = next(i for i, arg in clicks if arg == "投稿する")
    draft = next(i for i, arg in clicks if arg == "下書き保存")
    assert verbs.index("browser") < verbs.index("verify_account") < verbs.index("paste")
    checks = [i for i, v in enumerate(verbs) if v == "verify"]
    assert len(checks) == 2 and max(checks) < draft < verbs.index("confirm") < publish
    assert publish < verbs.index("verify_article") < len(verbs) - 1
    assert scenario.steps[-1].verb == "close_tab"
    assert PROCEDURES["note"].commit_step(NOTE_SKILL.parents[3]) == publish + 1


@needs_note_skill
def test_the_note_skill_follows_what_the_real_screen_showed():
    """実機（2026-10-17）: 設定のページは ID だけ、本文の欄に案内の文字は無い。"""
    steps = load_scenario(NOTE_SKILL).steps
    account = next(i for i, s in enumerate(steps) if s.verb == "verify_account")
    assert steps[account].argument["prefix"] == ""
    assert steps[account - 1].verb == "wait"
    title_check = next(i for i, s in enumerate(steps)
                       if s.verb == "verify" and "題名の中身" in s.argument)
    body = next(i for i, s in enumerate(steps)
                if s.verb == "paste" and isinstance(s.argument, dict))
    # 題名を確かめたあと、題名の欄で Enter して本文の欄に移り、すぐ本文を貼る
    assert body == title_check + 2
    assert (steps[title_check + 1].verb, str(steps[title_check + 1].argument)) == ("key", "enter")
    assert all("ご自由にどうぞ" not in str(s.argument) for s in steps)


@needs_note_skill
def test_the_note_skill_is_usable_after_publishing_once_on_the_real_screen():
    """2026-10-17、にっちの note で公開まで通したので「使える」。Publisher も走らせる。"""
    from r10 import readiness

    assert readiness.of_skill(NOTE_SKILL).status == readiness.READY
    assert PROCEDURES["note"].ready_required  # 関所は残す。下書きに戻せば人に返る


@needs_note_skill
def test_the_note_skill_waits_for_the_published_notice_on_the_settings_screen():
    """実機: 投稿しても記事のページに移らず、公開設定の画面に知らせの窓が出る。"""
    steps = load_scenario(NOTE_SKILL).steps
    publish = next(i for i, s in enumerate(steps)
                   if s.verb == "click" and str(s.argument) == "投稿する")
    notice = steps[publish + 1]
    assert notice.verb == "wait" and not notice.modifiers.get("optional")
    assert steps[publish + 2].verb == "verify_article"
    assert all("【推測】" not in str(s.modifiers.get("say", "")) for s in steps)


def _skill_step(tmp_path, index, screen):
    """スキルの 1 手だけを、差し替えた画面で走らせる。"""
    step = load_scenario(NOTE_SKILL).steps[index]
    text = (f"name: t.note\ntitle: t\nsteps:\n  - {step.verb}: "
            f"{json.dumps(step.argument, ensure_ascii=False)}\n    timeout: 1\n")
    return _run(tmp_path, text, screen=screen)[0]


def _notice(steps):
    return next(i for i, s in enumerate(steps)
                if s.verb == "click" and str(s.argument) == "投稿する") + 1


# 実機の知らせの窓（日によって言葉が違う）と、投稿する前の公開設定の画面
NOTICES = {
    "2026-10-17": [Box("記事をシェアしてみましょう", 860, 650, 200, 20),
                   Box("にっちさん、執筆おつかれさまでした！", 840, 690, 240, 16)],
    "2026-10-18": [Box("記事が公開されました", 864, 650, 178, 20),
                   Box("2日連続投稿！", 906, 680, 92, 16),
                   Box("創作が継続できていてすごい！", 855, 700, 194, 16)],
    "OCR が 2 つに読む": [Box("記事が公開されました", 864, 650, 178, 20),
                         Box("記事が公開されました", 864, 663, 178, 20)],
}
PUBLISH_SCREEN = [Box("公開設定 | note", 786, 12, 90, 14), Box("キャンセル", 30, 102, 60, 16),
                  Box("投稿する", 1828, 102, 50, 16), Box("公開設定", 528, 215, 72, 20),
                  Box("ハッシュタグ", 528, 260, 96, 18), Box("記事タイプ", 528, 305, 80, 18),
                  Box("記事の追加", 528, 349, 80, 18), Box("クーポン", 528, 393, 64, 18),
                  Box("詳細設定", 528, 437, 64, 18), Box("ハッシュタグを追加する", 808, 255, 176, 18)]


@needs_note_skill
@pytest.mark.parametrize("day", list(NOTICES))
def test_the_published_notice_is_seen_whatever_words_note_chose(tmp_path, day):
    """実機（2026-10-18）: 2 本目の知らせは「記事が公開されました」で、待つ言葉に無く止まった。"""
    steps = load_scenario(NOTE_SKILL).steps
    result = _skill_step(tmp_path, _notice(steps), PUBLISH_SCREEN + NOTICES[day])
    assert result.ok, result.failed[0].detail if result.failed else ""


@needs_note_skill
def test_the_publish_screen_before_posting_is_not_taken_for_the_notice(tmp_path):
    steps = load_scenario(NOTE_SKILL).steps
    result = _skill_step(tmp_path, _notice(steps), PUBLISH_SCREEN)
    assert not result.ok and result.failed[0].reason == "timeout"


@needs_note_skill
@pytest.mark.parametrize("seen", [
    [Box("ポイント管理", 545, 448, 96, 18)],
    [Box("お支払先", 545, 528, 64, 18), Box("お支払先", 545, 541, 64, 18)],  # 実測 2026-10-18
    [Box("ポイント管理", 545, 448, 96, 18), Box("ポイント管理", 545, 461, 96, 18)],
])
def test_the_settings_page_is_seen_even_when_ocr_reads_a_word_twice(tmp_path, seen):
    steps = load_scenario(NOTE_SKILL).steps
    account = next(i for i, s in enumerate(steps) if s.verb == "verify_account")
    result = _skill_step(tmp_path, account - 1, seen)
    assert result.ok, result.failed[0].detail if result.failed else ""


@needs_note_skill
def test_stopping_after_the_publish_click_is_outcome_unknown_and_before_it_failed():
    root = NOTE_SKILL.parents[3]
    steps = [s.verb for s in load_scenario(NOTE_SKILL).steps]
    after = steps.index("verify_article") + 1
    before = steps.index("verify", steps.index("copy") + 1) + 1
    status, error = outcome(SimpleNamespace(status="failed", failure={
        "element": "note.公開する", "step": after, "reason": "not_confirmed"}),
        PROCEDURES["note"], root)
    assert status == "outcome_unknown" and error["retryable"] is False
    status, error = outcome(SimpleNamespace(status="failed", failure={
        "element": "note.公開する", "step": before, "reason": "verify_failed"}),
        PROCEDURES["note"], root)
    assert status == "failed" and error["code"] == "content_not_verified"


# --- Publisher から --------------------------------------------------------------

APPROVED = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace(
    "+00:00", "Z")
ACCOUNTS = {"note-nicchi": SimpleNamespace(ref="note-nicchi", platform="note", handle="nicchi"),
            "x-nicchi": SimpleNamespace(ref="x-nicchi", platform="x", handle="nicchi")}
READY_SKILL = """name: note.公開する
title: t
status: {status}
steps:
  - paste: a
  - click: 投稿する
  - verify_article:
      url: "https://note.com/nicchi/n/"
      title: t
"""


def _root(tmp_path, status):
    program = tmp_path / "programs" / "note" / "公開する"
    program.mkdir(parents=True)
    (program / "program.r10").write_text('"""note に記事を公開する"""\n', encoding="utf-8")
    skill = tmp_path / "elements" / "note" / "公開する"
    skill.mkdir(parents=True)
    (skill / "element.yaml").write_text(READY_SKILL.format(status=status), encoding="utf-8")
    return tmp_path


def _desk(root, tmp_path):
    return Desk(root, store=Store(tmp_path / "store"), accounts_get=ACCOUNTS.get,
                accounts_for=lambda p: [a for a in ACCOUNTS.values() if a.platform == p])


@pytest.fixture
def desk(tmp_path):
    return _desk(_root(tmp_path, "使える"), tmp_path)


def request(*, media=None, **content_change) -> dict:
    content = {"locale": "ja", "title": TITLE, "text": BODY, "tags": [],
               "visibility": "public", "platform_options": {}}
    content.update(content_change)
    media = media or []
    return {
        "protocol_version": "1",
        "request_id": "note-0001",
        "destination": {"platform": "note", "account_ref": "note-nicchi",
                        "expected_handle": "nicchi"},
        "execution": {"mode": "execute_now", "approved_at": APPROVED, "scheduled_for": None,
                      "package_fingerprint": "pkg-1",
                      "content_fingerprint": protocol.content_fingerprint(content, media)},
        "content": content,
        "media": media,
        "approval_proof": {"scheme": "none"},
    }


def send(desk, body):
    from r10.publisher.server import refused

    try:
        return desk.submit(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except protocol.Refusal as refusal:
        return refused(refusal)


def test_a_note_article_is_accepted_and_runs_with_title_and_body(desk):
    code, answer = send(desk, request())
    assert code == 202 and answer["status"] == "accepted"
    record = desk.next()
    assert inputs_for(record) == {"アカウント": "note-nicchi", "本文": BODY, "題名": TITLE}
    assert TITLE not in json.dumps(answer, ensure_ascii=False)


def test_a_note_skill_still_a_draft_sends_it_back_to_a_person(tmp_path):
    drafty = _desk(_root(tmp_path, "下書き"), tmp_path)
    code, answer = send(drafty, request())
    assert code == 200 and answer["status"] == "manual_required"
    assert "実機" in answer["error"]["message"]
    caps = drafty.capabilities()["platforms"]["note"]
    assert caps["supported"] is False and "実機" in caps["reason"]


@pytest.mark.parametrize("change, code, error", [
    ({"title": ""}, 400, "missing_title"),
    ({"text": " "}, 400, "missing_text"),
    ({"title": "🎉🎉"}, 422, "title_unverifiable"),
    ({"platform_options": {"note_price": 300}}, 422, "paid_unsupported"),
    ({"platform_options": {"note_price": "300"}}, 400, "invalid_note_price"),
    ({"tags": ["AI"]}, 422, "unsupported_field"),
    ({"text": "図です ![図](a.png)"}, 422, "media_unsupported"),
])
def test_what_note_cannot_do_yet_is_refused_rather_than_dropped(desk, change, code, error):
    got, answer = send(desk, request(**change))
    assert (got, answer["error"]["code"]) == (code, error)
    assert desk.store.waiting() == []


def test_note_with_an_attachment_image_is_refused(desk):
    """note で扱う画像は見出し画像（role: header）だけ（D-086）。"""
    item = {"asset_id": "a1", "filename": "a.png", "mime_type": "image/png",
            "size_bytes": 10, "sha256": "a" * 64, "rights_confirmed": True,
            "role": "attachment", "path": "C:/images/a.png"}
    got, answer = send(desk, request(media=[item]))
    assert got == 422 and answer["error"]["code"] == "media_unsupported"


def test_note_with_media_in_the_old_shape_is_refused(desk):
    item = {"asset_id": "a1", "filename": "a.png", "mime_type": "image/png",
            "size_bytes": 10, "sha256": "aa", "rights_confirmed": True}
    got, answer = send(desk, request(media=[item]))
    assert got == 400 and answer["error"]["code"] == "invalid_media"


def test_an_x_account_cannot_take_a_note_article(desk):
    body = request()
    body["destination"]["account_ref"] = "x-nicchi"
    assert send(desk, body)[1]["error"]["code"] == "account_platform_mismatch"


def _published(desk, url):
    send(desk, request())
    record = desk.next()
    procedure = desk.begin(record)
    assert procedure is PROCEDURES["note"]
    return desk.end(record, SimpleNamespace(status="ok", failure={},
                                            outputs={"記事のURL": url}), procedure)


def test_a_published_article_returns_its_url(desk):
    done = _published(desk, "https://note.com/nicchi/n/n1a2b3c4d5e6f")
    public = done.public()
    assert public["status"] == "succeeded"
    assert public["public_url"] == "https://note.com/nicchi/n/n1a2b3c4d5e6f"
    assert public["provider_post_id"] == "n1a2b3c4d5e6f"
    assert public["destination"]["verified_handle"] == "nicchi"
    assert done.text == "" and done.title == ""  # 本文も題名も記録から消す


@pytest.mark.parametrize("url", ["", "https://note.com/someone/n/n1a2b3c4d5e6f"])
def test_a_run_without_the_right_url_is_not_called_a_success(desk, url):
    done = _published(desk, url)
    assert done.status == "outcome_unknown"
    assert done.error["code"] == "published_url_unverified" and done.public_url is None


def test_capabilities_say_what_note_takes_once_the_skill_is_usable(desk):
    caps = desk.capabilities()["platforms"]["note"]
    assert caps["supported"] is True and caps["operations"] == ["publish_article"]
    assert "content.title" in caps["required"]
    assert caps["media"]["supported"] is False and caps["paid"]["supported"] is False
    assert caps["accounts"] == [{"account_ref": "note-nicchi", "handle": "nicchi",
                                 "status": "registered"}]


def test_the_body_is_hidden_in_every_form_it_is_checked_in(desk):
    send(desk, request())
    hidden = secrets_of(desk.next())
    assert BODY in hidden and article.expected(BODY) in hidden
