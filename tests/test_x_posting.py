"""X に投稿する — 違うアカウントで投稿しない、違う本文で投稿しない（D-063）。

実際の Chrome も X も使わない。窓の一覧・Chrome の起動・クリップボードを
差し替えて、仕組みだけを見る。

    登録簿の ref の完全一致でしかアカウントを引かない
    開いたタブの窓は「題名が変わった窓」で見分け、2 つ変わったら止まる
    @ID の照合は左下だけ、ひとかたまり全体で（@moru は @moru_novel ではない）
    投稿欄の中身は、コピーできなかったら読んだことにしない
    残っていたメンションで本文が変わっていたら、投稿の手前で止まる
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import accounts
from r10.engine import Runner, handles_in, load_scenario, validate
from r10.input import Hands
from r10.types import Box, Region

X_SKILL = Path(__file__).resolve().parents[1] / "elements" / "x" / "投稿する" / "element.yaml"
# X のスキルは elements/ にある。別の PC へは本体と別の zip で運ぶ（tools/pack.py は
# elements/ を運ばない）ので、入れていない PC では、そのスキルを読むテストを飛ばす。
needs_x_skill = pytest.mark.skipif(not X_SKILL.exists(),
                                   reason="X のスキル（elements/x/投稿する）が入っていません")


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    where = tmp_path / "accounts.json"
    monkeypatch.setenv("R10_ACCOUNTS", str(where))
    accounts.add(accounts.Account(ref="x-openceo", platform="x", label="openceo",
                                  handle="openceo2025", profile="Profile 5"))
    accounts.add(accounts.Account(ref="x-moru", platform="x", label="moru",
                                  handle="moru", profile="Profile 1"))
    monkeypatch.setenv("OPENCEO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("R10_X_WORK_ID", "posting-fixture")
    company = tmp_path / "companies" / "default"
    company.mkdir(parents=True)
    (company / "account-holds.json").write_text('{"holds":[]}', encoding="utf-8")
    # These OCR fixtures model the post matcher, not the safety OCR before each input.
    # test_x_safety.py exercises those checks with a simulated foreground window.
    monkeypatch.setattr(Runner, "_before_x_input", lambda self: None)
    return where


# --- 登録簿 --------------------------------------------------------------------


def test_an_account_is_found_only_by_its_exact_ref(registry):
    assert accounts.get("x-openceo").handle == "openceo2025"
    assert accounts.get("openceo") is None  # 名前や @ID から推し量らない
    assert accounts.find("openceo（@openceo2025）", "x").ref == "x-openceo"


def test_a_broken_entry_is_refused_with_the_reason(registry):
    with pytest.raises(accounts.AccountError) as caught:
        accounts.add(accounts.Account(ref="bad ref", platform="x", label="",
                                      handle="@x", profile=""))
    text = str(caught.value)
    assert "ref" in text and "@ を付けない" in text and "profile" in text


def test_chrome_profiles_are_read_from_local_state_names_only(tmp_path):
    (tmp_path / "Local State").write_text(
        '{"profile": {"info_cache": {"Profile 5": {"name": "openceo"},'
        ' "Default": {"name": "ユーザー 1", "user_name": "a@example.com"}}}}',
        encoding="utf-8")
    found = accounts.chrome_profiles(tmp_path)
    assert [(p.folder, p.name) for p in found] == [("Default", "ユーザー 1"),
                                                   ("Profile 5", "openceo")]


def test_only_https_urls_are_opened(registry, monkeypatch):
    monkeypatch.setattr(accounts, "chrome_exe", lambda: Path("chrome.exe"))
    with pytest.raises(accounts.AccountError):
        accounts.open_url(accounts.get("x-openceo"), "file:///C:/secret.txt")


# --- @ID の照合 ----------------------------------------------------------------


REGION = Region(0, 0, 1920, 1040)


def test_the_handle_is_read_only_from_the_account_corner():
    boxes = [Box("openceo@0PenCe02025", 392, 974, 109, 32),   # 左下（本人）
             Box("Starlink @Starlink", 700, 700, 150, 20)]    # タイムライン
    assert handles_in(boxes, REGION) == ["0PenCe02025"]


def test_lookalike_letters_match_but_a_longer_handle_does_not():
    from r10.engine import _same_handle

    assert _same_handle("openceo2025", ["0PenCe02025"])  # 実測の読み崩れ
    assert not _same_handle("openceo2024", ["0PenCe02025"])
    assert not _same_handle("moru", ["moru_novel"])  # ひとかたまり全体で比べる


# --- 手順として ----------------------------------------------------------------


def _windows(monkeypatch, frames):
    """list_windows が呼ばれるたびに、次の窓の一覧を返す。"""
    import r10.window as win

    state = {"i": 0}

    def listing():
        index = min(state["i"], len(frames) - 1)
        state["i"] += 1
        return frames[index]

    monkeypatch.setattr(win, "list_windows", listing)
    monkeypatch.setattr(win, "foreground_handle", lambda: 0)


def _window(handle, title):
    import r10.window as win

    return win.WindowInfo(handle, title, (0, 0, 1920, 1040), "chrome.exe")


def _run(tmp_path, text, *, clipboard="", screen=(), opened=None, **inputs):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda _n: list(screen))
    hands.clipboard = clipboard
    scenario = load_scenario(write(tmp_path, text))
    return runner.run(scenario, inputs), hands


BROWSER = """
name: t.x
title: t
steps:
  - browser:
      account: "${input.アカウント}"
      url: https://x.com/compose/post
"""


def test_the_window_that_changed_title_is_the_one_taken(tmp_path, registry, monkeypatch):
    opened: list = []
    monkeypatch.setattr(accounts, "open_url", lambda account, url: opened.append(
        (account.profile, url)))
    _windows(monkeypatch, [
        [_window(1, "(1) Home / X - Google Chrome"), _window(2, "nicchi / X - Google Chrome")],
        [_window(1, "x.com/compose/post - Google Chrome"),
         _window(2, "nicchi / X - Google Chrome")],
    ])
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-openceo")
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert opened == [("Profile 5", "https://x.com/compose/post")]
    assert outcome.reads["アカウント"]["handle"] == "openceo2025"


def test_two_windows_changing_at_once_stops_the_run(tmp_path, registry, monkeypatch):
    monkeypatch.setattr(accounts, "open_url", lambda account, url: None)
    _windows(monkeypatch, [
        [_window(1, "A / X - Google Chrome"), _window(2, "B / X - Google Chrome")],
        [_window(1, "C / X - Google Chrome"), _window(2, "D / X - Google Chrome")],
    ])
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-openceo")
    assert not outcome.ok and "決められない" in outcome.failed[0].detail


def test_an_unregistered_account_stops_before_opening_anything(tmp_path, registry,
                                                               monkeypatch):
    opened: list = []
    monkeypatch.setattr(accounts, "open_url", lambda *a: opened.append(a))
    outcome, _hands = _run(tmp_path, BROWSER, アカウント="x-someone")
    assert not outcome.ok and outcome.failed[0].reason == "no_account"
    assert opened == []


CHECK = """
name: t.check
title: t
steps:
  - paste: "${input.本文}"
  - copy: 入力欄の中身
  - verify:
      入力欄の中身: "${input.本文}"
  - key: ctrl+enter
"""


def test_the_text_in_the_box_must_equal_the_body_before_posting(tmp_path):
    outcome, hands = _run(tmp_path, CHECK, clipboard="投稿テスト\r\n", 本文="投稿テスト")
    assert outcome.ok  # 改行のそろえと末尾の改行は許す
    assert ("key", "ctrl+enter") in hands.actions


def test_a_leftover_mention_stops_the_post(tmp_path):
    """前の名残で「@someone 投稿テスト」になっていたら、投稿しない。"""
    outcome, hands = _run(tmp_path, CHECK, clipboard="@someone 投稿テスト",
                          本文="投稿テスト")
    assert not outcome.ok and outcome.failed[0].reason == "verify_failed"
    assert ("key", "ctrl+enter") not in hands.actions


def test_a_copy_that_did_not_happen_is_not_read_as_the_box(monkeypatch):
    """クリップボードが目印のままなら、コピーできなかったと言う。"""
    import pyperclip

    import r10.input as input_module
    from r10.input import Hands, InputError

    board = {"text": ""}
    monkeypatch.setattr(pyperclip, "copy", lambda text: board.update(text=text))
    monkeypatch.setattr(pyperclip, "paste", lambda: board["text"])
    monkeypatch.setattr(input_module, "_gui", lambda: SimpleNamespace(
        hotkey=lambda *a: None, press=lambda *a: None))
    monkeypatch.setattr(input_module.time, "sleep", lambda _s: None)
    with pytest.raises(InputError):
        Hands(dry=False).copy_all()


# --- 作った X のスキル ----------------------------------------------------------


@needs_x_skill
def test_the_x_skill_is_written_so_the_checks_pass():
    scenario = load_scenario(X_SKILL)
    assert not [d for d in validate(scenario) if d.severity == "error"]
    verbs = [step.verb for step in scenario.steps]
    # 開く → 照合 → 消す → 貼る → 読む → 確かめる → 人に確かめる → 投稿 → 確かめる
    assert verbs.index("browser") < verbs.index("verify_account") < verbs.index("paste")
    assert verbs.index("copy") < verbs.index("verify") < verbs.index("confirm")
    assert "click" not in verbs  # 「Post」は画面に 2 つある。押さずに Ctrl+Enter


def test_an_input_marked_as_account_asks_with_the_registered_choices(registry):
    from datetime import datetime

    from r10.program import AskFor, default_value

    assert default_value("アカウント(x)", datetime.now()) == AskFor("account", "x")
    assert default_value("聞く", datetime.now()) == AskFor("text")
    assert [a.choice for a in accounts.for_platform("x")] == [
        "openceo（@openceo2025）", "moru（@moru）"]


# --- 載ったかの確かめ（D-065） -------------------------------------------------
#
# 実測: 投稿は載ったのに「送信しました」の知らせを見逃し、20 秒待って止まった。
# 知らせではなく、自分のページに「いまの投稿」があるかで確かめる。


def _post(handle_text, when, body, y=598):
    """プロフィールの 1 投稿（実測の読み崩れのまま: 名前・@ID・時刻、その下に本文）。"""
    return [Box("openceo", 552, y, 50, 14), Box(handle_text, 607, y, 90, 14),
            Box("・", 700, y, 6, 14), Box(when, 710, y, 24, 14),
            Box(body, 552, y + 14, 60, 14)]


def test_the_head_skips_urls_and_emoji_that_the_screen_cannot_show_as_written():
    from r10.engine import posted_head

    assert posted_head("投稿テスト") == "投稿テスト"
    assert posted_head("🎉新作を公開しました https://example.com 見てね") == "新作を公開しました"
    assert posted_head("https://a.b/c\n今日は🍣") == "今日は"
    assert posted_head("👍") == ""  # 確かめられる字が無い
    assert len(posted_head("あ" * 100)) == 16  # 長いと折り返すので書き出しだけ


def test_a_post_is_confirmed_only_when_handle_time_and_head_all_agree():
    from r10.engine import posted_in
    from r10.types import Screen

    def seen(boxes, handle="openceo2025"):
        return posted_in(Screen.of(boxes), None, "投稿テスト", handle)

    assert seen(_post("@0PenCe02025", "59S", "投稿テス")) == (True, True)  # 実測の読み
    assert seen(_post("@openceo2025", "now", "投稿テスト")) == (True, True)
    assert seen(_post("@openceo2025", "2m", "投稿テスト")) == (True, True)
    # 前に同じ書き出しで投稿していた → いまの投稿ではない
    assert seen(_post("@openceo2025", "Sep 24", "投稿テスト")) == (False, True)
    assert seen(_post("@openceo2025", "3h", "投稿テスト")) == (False, True)
    # 他人の投稿（リポスト）
    assert seen(_post("@moru_novel", "59s", "投稿テスト")) == (False, True)
    assert seen(_post("@openceo2025", "59s", "別の話")) == (False, False)


# 実測（2026-10-30、プロフィールの先頭の投稿）: 名前・@ID・時刻の行と本文の 1 行目
# を、Windows OCR が 1 つの箱に交ぜて読んだ。書き出しが箱 1 つに続けて読めず、
# 2026-10-31 の 2 件はこれで「見つかりません」になった（D-087）。
MERGED_BODY = ("考えごとを星のように宇宙へ浮かべて、線でつなぎながら整理していくノート"
               "「Mind Atlas」を作りました。")


def _merged(when="15m", y=211):
    return [Box("openceo考えごとを@0PenCe02025星のように宇宙へ・", 668, y, 195, 35),
            Box(f"{when}浮かべて、", 857, y, 70, 35),
            Box("線でつなぎながら整理していく", 937, y + 20, 206, 15),
            Box("ノー", 1148, y + 22, 28, 12),
            Box("「MindAtlas」", 692, y + 40, 85, 15),
            Box("を作りました。", 787, y + 40, 95, 15),
            Box("ト", 672, y + 41, 9, 13),
            Box("AIと一緒に2日で作りました。", 668, y + 80, 194, 15),
            # 右下の知らせの窓（投稿の欄の外）。押す字に選ばない
            Box("やブラウザを動かす作業が", 1585, y + 25, 141, 14)]


def test_a_post_read_mixed_into_its_name_line_is_still_found():
    from r10.engine import find_posted, posted_head
    from r10.types import Screen

    head = posted_head(MERGED_BODY)

    def seen(boxes, handle="openceo2025", recent=True):
        return find_posted(Screen.of(boxes), None, head, handle, recent=recent)

    confirmed, matched, box = seen(_merged("1m"))
    assert (confirmed, matched) == (True, True)
    assert box.text == "線でつなぎながら整理していく"  # 本文の字（名前の行・@ID ではない）
    assert seen(_merged("15m"))[:2] == (False, True)  # 古い投稿はいまの投稿ではない
    assert seen(_merged("15m"), recent=False)[:2] == (True, True)  # 探し直すときは時刻を見ない
    assert seen(_merged("1m"), handle="moru")[:2] == (False, True)  # 他人の投稿
    other = find_posted(Screen.of(_merged("1m")), None, "画面の文字を読んで、マウスと",
                        "openceo2025")
    assert other == (False, False, None)


def test_a_misread_letter_does_not_hide_the_post():
    """実測: 「キーボード」を「キーポード」と読んだ。書き出しの 8 割が順に読めればよい。"""
    from r10.engine import find_posted, posted_head
    from r10.types import Screen

    head = posted_head("画面の文字を読んで、マウスとキーボードでパソコンを操作する「R10」")
    boxes = [Box("openceo画面の文字を@0PenCe02025読んで、マウ・", 668, 300, 195, 35),
             Box("nowスとキーポードでパソ", 857, 300, 120, 35),
             Box("コンを操作する「R10」", 990, 320, 150, 15)]
    assert find_posted(Screen.of(boxes), None, head, "openceo2025")[:2] == (True, True)


def test_a_time_is_read_at_the_head_of_a_box_but_not_from_english_words():
    from r10.engine import _recent

    assert _recent(["3m浮かべて、"]) and _recent(["lm"]) and _recent(["59S"])
    assert not _recent(["12m浮かべて、"])  # 5 分より前
    assert not _recent(["This is it"])  # "is" を 1 秒と読まない
    assert not _recent(["5min"])


# 実測（2026-11-09 19:24、検索 from:morusukochan の最新の投稿）: X の検索結果は
# 名前・@ID・時刻の行と本文の 1 行目が近く、Windows OCR は 2 行を 1 つの箱に
# 交ぜて読む。時刻「7分」の字の間には本文の字がはさまり「7法分案が、」に、@ID の
# 直後には本文の「8」（8% の 8）がついて「@morusukochan8」になった。19:16 の
# 投稿は載っていたのに、@ID も時刻も一致せず、60 秒で outcome_unknown になった。
MORUSUKO_BODY = (
    "食料品の消費税を8%から1%にする法案が、6日に衆院を通った。"
    "今日は自民と維新が、参院での成立に向けて連携すると確認した。"
    "来年4月から2年間だけ。政府は2年後から給付で負担は増えないと言う。"
    "でも、2年後に8%に戻すなら、減税じゃなくて先延ばしだ。ちゃんと説明してほしい。")
MORUSUKO_SEARCH = [
    Box("食もる料す品のこち消ゃ費ん税を@morusukochan8%から1%にする・",
        631, 256, 258, 40),
    Box("7法分案が、", 887, 256, 58, 40),
    Box("5日に衆院を通った。", 957, 280, 146, 16),
    Box("今日は自民", 1113, 281, 83, 15),
]


def test_a_handle_with_a_body_digit_stuck_to_it_still_matches():
    from r10.engine import _same_posted_handle

    assert _same_posted_handle("morusukochan", ["morusukochan8"])  # 実測の読み
    # 本文が「1%」で始まると「@morusukochan1」と読む（実測 2026-11-13、D-090）。
    # 寄せると 1 が l になって落としていた
    assert _same_posted_handle("morusukochan", ["morusukochan1"])
    assert _same_posted_handle("nicchi1075920", ["niCChi1075920"])
    assert _same_posted_handle("morusukochan", ["morusukochan"])
    assert not _same_posted_handle("moru", ["moru_novel"])  # 別の ID は通さない
    assert not _same_posted_handle("morusukochan", ["morusukochan2x"])


def test_a_time_with_body_letters_between_its_letters_is_recent():
    from r10.engine import _recent

    # 実測と同じ交ざり方で、投稿直後の読み（1 分・20 秒・now・たった今）
    assert _recent(["1法分案が、"])
    assert _recent(["2法0案秒が、"])
    assert _recent(["n法o案wが、"])
    assert _recent(["た法っ案たが今、"])
    # 実測そのまま（19:24 の「7分」）。5 分より前なので「いま」ではない
    assert not _recent(["7法分案が、"])
    # 本文の数字を時刻と読まない
    assert not _recent(["8%から1%にする法案が、"])
    assert not _recent(["2025年3月25日、統一会の話"])


def test_a_post_read_mixed_with_its_time_and_handle_is_found():
    from r10.engine import find_posted, posted_head
    from r10.types import Screen

    head = posted_head(MORUSUKO_BODY)
    confirmed, matched, box = find_posted(Screen.of(MORUSUKO_SEARCH), None, head,
                                          "morusukochan", recent=False)
    assert (confirmed, matched) == (True, True)
    assert box.text == "5日に衆院を通った。"  # 押すのは本文の字（時刻でも @ID でもない）

    # 投稿の直後（1 分）の読みでも、時刻まで確かめられる
    recent = [Box("1法分案が、", b.x, b.y, b.w, b.h) if b.text == "7法分案が、" else b
              for b in MORUSUKO_SEARCH]
    assert find_posted(Screen.of(recent), None, head, "morusukochan")[:2] == (True, True)
    # 別のアカウントは通さない（@morusuko は @morusukochan ではない）
    assert find_posted(Screen.of(MORUSUKO_SEARCH), None, head, "morusuko")[:2] == (False, True)


def test_only_the_accounts_own_status_page_is_a_post_url():
    from r10.engine import status_url

    url = "https://x.com/openceo2025/status/2116492204353163757"
    assert status_url(url, "openceo2025") == url
    assert status_url(url + "?s=20", "openceo2025") == url
    assert status_url("https://twitter.com/OpenCEO2025/status/2116492204353163757/",
                      "openceo2025") == url
    assert status_url("https://x.com/moru/status/2116492204353163757", "openceo2025") == ""
    assert status_url("https://x.com/openceo2025", "openceo2025") == ""
    assert status_url("https://x.com/search?q=from%3Aopenceo2025&f=live", "openceo2025") == ""


POSTED_URL = """
name: t.posted
title: t
options:
  x_account: x-openceo
outputs:
  投稿のURL:
steps:
  - verify_posted:
      text: "${input.本文}"
      handle: openceo2025
      url:
        - https://x.com/search?q=from%3Aopenceo2025&f=live
        - https://x.com/openceo2025
      as: 投稿のURL
    timeout: 20
"""
STATUS = "https://x.com/openceo2025/status/2116134159580291510"
# 開いた投稿のページ（実測 2026-10-30 の読み崩れのまま）
STATUS_PAGE = [Box("考0えShowごとtranslationを星のよう", 620, 220, 150, 38),
               Box("に宇宙へ浮かべて、", 775, 241, 139, 17)]


def _started_just_before(runner, url=STATUS, seconds=5.0):
    """実行の始まりを、``url`` の投稿の ``seconds`` 秒前にする（URL の ID の時刻と比べる）。"""
    from r10.engine import status_time

    runner.wall = lambda: status_time(url) - seconds
    return runner


def _run_opening(tmp_path, *, search, status_page=STATUS_PAGE, lands=STATUS + "?s=20"):
    """検索のページで投稿を押すと、アドレス欄が ``lands`` になり、``status_page`` が出る。"""
    from tests.test_judge_steps import build, write

    opened = {"page": ""}
    runner, hands = build(lambda _n: list(status_page if opened["page"] == "status"
                                          else search.get(opened["page"], [])))
    _started_just_before(runner)
    pasted = hands.paste

    def paste(text_):
        pasted(text_)
        hands.clipboard = text_
        opened["page"] = text_

    def click(x, y, **_kw):
        hands.actions.append(("click", (x, y)))
        hands.clipboard = lands
        opened["page"] = "status"

    hands.paste, hands.click = paste, click
    scenario = load_scenario(write(tmp_path, POSTED_URL))
    return runner.run(scenario, {"本文": MERGED_BODY}), hands


def test_the_new_post_is_opened_from_the_latest_search_and_its_url_returned(tmp_path):
    search = {"https://x.com/search?q=from%3Aopenceo2025&f=live": _merged("now")}
    outcome, hands = _run_opening(tmp_path, search=search)
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert outcome.outputs == {"投稿のURL": STATUS}
    assert hands.actions[:3] == [("key", "ctrl+l"),
                                 ("paste", "https://x.com/search?q=from%3Aopenceo2025&f=live"),
                                 ("key", "enter")]
    clicks = [a for a in hands.actions if a[0] == "click"]
    assert clicks == [("click", (1040, 238))]  # 本文の 1 行目の続き（@ID・リンクではない）


def test_when_search_is_late_the_profile_is_looked_at_too(tmp_path):
    search = {"https://x.com/openceo2025": _merged("12s", y=880)}  # 検索にはまだ無い
    outcome, hands = _run_opening(tmp_path, search=search)
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert ("paste", "https://x.com/openceo2025") in hands.actions
    assert outcome.outputs == {"投稿のURL": STATUS}


@pytest.mark.parametrize("lands", ["https://x.com/moru/status/2116134159580291510",
                                   "https://note.com/openceo/n/ncbf469312172"])
def test_a_click_that_lands_elsewhere_is_not_a_url(tmp_path, lands):
    search = {"https://x.com/search?q=from%3Aopenceo2025&f=live": _merged("now")}
    outcome, _hands = _run_opening(tmp_path, search=search, lands=lands)
    assert not outcome.ok
    failed = outcome.failed[0]
    assert failed.reason == "not_confirmed" and "投稿し直さず" in failed.detail
    assert "載っています" in failed.detail and "考えごと" not in failed.detail


def test_the_post_is_pressed_only_after_it_stops_moving(tmp_path):
    """実機 2026-11-01: 上の投稿の記事の札があとから出て、見つけた投稿が下へずれた。
    見つけてすぐ押すと、上の投稿を押してしまう。2 回続けて同じ所に見えてから押す。"""
    from tests.test_judge_steps import build, write

    frames = {1: _merged("now", y=211)}  # 札の絵が出る前
    runner, hands = build(lambda n: list(STATUS_PAGE if clicked else
                                         frames.get(n, _merged("now", y=400))))
    _started_just_before(runner)
    clicked = []
    pasted = hands.paste

    def paste(text_):
        pasted(text_)
        hands.clipboard = text_

    def click(x, y, **_kw):
        clicked.append((x, y))
        hands.clipboard = STATUS

    hands.paste, hands.click = paste, click
    outcome = runner.run(load_scenario(write(tmp_path, POSTED_URL)), {"本文": MERGED_BODY})
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert clicked == [(1040, 427)]  # ずれたあとの所


def test_a_wrong_post_opened_once_is_left_and_looked_for_again(tmp_path):
    from tests.test_judge_steps import build, write

    search = _merged("now")
    pages = {"now": "search"}
    wrong = "https://x.com/openceo2025/status/2116492204353163757"  # 上の別の投稿
    landings = [wrong, STATUS]
    other_post = [Box("画面の文字を読んで、マウスとキー", 620, 220, 300, 20)]
    runner, hands = build(lambda _n: list(
        search if pages["now"] == "search" else
        other_post if pages["now"] == wrong else STATUS_PAGE))
    _started_just_before(runner)
    pasted = hands.paste

    def paste(text_):
        pasted(text_)
        hands.clipboard = text_
        pages["now"] = "search"

    def click(x, y, **_kw):
        hands.clipboard = pages["now"] = landings.pop(0)

    hands.paste, hands.click = paste, click
    outcome = runner.run(load_scenario(write(tmp_path, POSTED_URL)), {"本文": MERGED_BODY})
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert outcome.outputs == {"投稿のURL": STATUS}
    assert [a for a in hands.actions if a[0] == "paste"].count(
        ("paste", "https://x.com/search?q=from%3Aopenceo2025&f=live")) == 2


def test_a_status_page_without_the_head_is_not_the_post_we_found(tmp_path):
    search = {"https://x.com/search?q=from%3Aopenceo2025&f=live": _merged("now")}
    outcome, _hands = _run_opening(tmp_path, search=search,
                                   status_page=[Box("別の投稿です", 620, 220, 150, 20)])
    assert not outcome.ok and outcome.failed[0].reason == "not_confirmed"


POSTED = """
name: t.posted
title: t
options:
  x_account: x-openceo
steps:
  - verify_posted:
      text: "${input.本文}"
      handle: openceo2025
      url: https://x.com/openceo2025
    timeout: 5
"""


def test_verify_posted_opens_the_page_and_waits_for_the_new_post(tmp_path):
    frames = {1: _post("@openceo2025", "Sep 24", "投稿テスト")}  # 読み込み中は前の投稿だけ
    outcome, hands = _run_frames(tmp_path, POSTED, frames,
                                 default=_post("@openceo2025", "3s", "投稿テスト"),
                                 本文="投稿テスト")
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert hands.actions[:3] == [("key", "ctrl+l"), ("paste", "https://x.com/openceo2025"),
                                 ("key", "enter")]


def test_an_unconfirmed_post_says_it_may_have_been_sent_without_the_body(tmp_path):
    outcome, _hands = _run_frames(tmp_path, POSTED, {},
                                  default=_post("@openceo2025", "Sep 24", "秘密の本文です"),
                                  本文="秘密の本文です")
    assert not outcome.ok
    failed = outcome.failed[0]
    assert failed.reason == "not_confirmed"
    assert "投稿し直さず" in failed.detail
    assert "秘密" not in failed.detail  # 本文はログに書かない


def test_a_post_below_the_fold_is_found_by_scrolling_the_list(tmp_path):
    """実機 2026-11-10 07:34: 一覧の先頭は 2025-03-25 の固定投稿（とリポスト）で、
    その日の投稿は折り返しの下に隠れていた。画面だけを見ていると、何秒待っても
    見つからない（60 秒で outcome_unknown になった）。"""
    from r10.engine import POSTED_SCROLL_NOTCHES
    from tests.test_judge_steps import build, write

    pinned = _post("@openceo2025", "2025年3月25日", "固定した投稿")
    runner, hands = build(lambda _n: list(
        _merged("now") if any(a[0] == "scroll" for a in hands.actions) else pinned))
    outcome = runner.run(load_scenario(write(tmp_path, POSTED)), {"本文": MERGED_BODY})
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    down = [a for a in hands.actions if a[0] == "scroll" and a[1][0] == "down"]
    assert down and down[0] == ("scroll", ("down", POSTED_SCROLL_NOTCHES))


def test_when_the_list_was_scrolled_to_the_bottom_it_comes_back_up(tmp_path):
    """送り切っても見つからないときは上へ戻る。検索に遅れて載った投稿を、
    下りた所を見たまま見逃さない（載ったかを待っているだけの時間に戻す）。"""
    from r10.engine import POSTED_SCROLL_NOTCHES, POSTED_SCROLLS
    from tests.test_judge_steps import build, write

    pinned = _post("@openceo2025", "2025年3月25日", "固定した投稿")
    runner, hands = build(lambda _n: list(pinned))
    long_wait = POSTED.replace("timeout: 5", "timeout: 30")
    outcome = runner.run(load_scenario(write(tmp_path, long_wait)), {"本文": MERGED_BODY})
    assert not outcome.ok
    scrolls = [a[1] for a in hands.actions if a[0] == "scroll"]
    down, up = ("down", POSTED_SCROLL_NOTCHES), ("up", POSTED_SCROLL_NOTCHES * POSTED_SCROLLS)
    assert scrolls[:POSTED_SCROLLS] == [down] * POSTED_SCROLLS
    assert scrolls[POSTED_SCROLLS] == up  # 4 回下りたら、下りた分だけ上へ戻る
    assert "一覧を下へ %d 回送って探しました" % scrolls.count(down) in outcome.failed[0].detail


def _run_frames(tmp_path, text, frames, *, default, **inputs):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda n: list(frames.get(n, default)))
    scenario = load_scenario(write(tmp_path, text))
    return runner.run(scenario, inputs), hands


# ---------------------------------------------------------------------------
# D-090: 「いま」かを URL の ID の時刻で確かめる・OCR の読み違いを寄せる
# ---------------------------------------------------------------------------

# 実測（2026-11-13 07:32 の もるすこ の投稿。スイが撮ったプロフィールの画面
# observation-profile.png を Windows OCR で読んだまま）。名前・@ID・時刻の行と
# 本文の 1 行目が字ごとに交ざり、時刻「6分」の前に本文の「、」がついて
# 「、6分今日13日から…」になった。これで時刻が読めず、4 日続けて
# outcome_unknown になった。
MORUSUKO_1113_BODY = (
    "食料品の消費税を1%にする法案が、今日13日から参院の特別委員会で質疑に入る。"
    "高市首相が出席し、3時間。所得連動型の給付の詳細は示されないまま、公明は年収の"
    "下限を53万円に下げろと要求。与党は日本保守党を足しても2議席足りない。"
    "中身を決めないまま、審議だけが進むのか。")
MORUSUKO_1113_TODAY = [
    Box("、6分今日13日から参院の持別委員会で笛疑に", 893, 347, 313, 40),
    Box("食もる料す品のこち消ゃ費ん税を@morusukochan1%にする法案が・", 639, 348, 253, 39),
    Box("高市首相が出席し、", 689, 394, 136, 16),
    Box("3時問。", 838, 394, 47, 16),
    Box("所得連動型の給付の詳細は示されないま", 895, 394, 297, 16),
    Box("入る。", 639, 395, 39, 15),
]
# 同じ画面の 2 つ下、2026-11-11 の投稿。書き出しが似ていて（食料品の消費税を
# 8%から1%にする法案が…）、書き出しの字の 8 割が順に読める。今回の投稿と
# 取り違えてはいけない（会社のやり方 P24）。
MORUSUKO_1111_PAST = [
    Box("11月1", 896, 730, 39, 15), Box("日", 949, 730, 12, 15),
    Box("もるすこちゃん", 639, 731, 115, 15), Box("@morusukochan", 760, 731, 122, 15),
    Box("・", 887, 738, 2, 2),
    Box("食高料市首品の相消が費出税席をし8、", 639, 754, 141, 39),
    Box("%実か質ら審1%議にはす13る日法の案特が別、委今員日会かからら参の院見て通審し嶬。",
        780, 754, 333, 39),
    Box("入与り党すはる参。院", 1113, 755, 88, 38),
    Box("では少数で、", 639, 800, 88, 16),
]
# 実物の URL（ID の時刻はそれぞれ 2026-11-12 22:32:41Z ごろ・2026-11-10 22:45Z ごろ
# に合わせた作りの ID）。2121733079417151654 は 2026-11-15 07:32 の実物。
MORUSUKO_REAL = "https://x.com/morusukochan/status/2121733079417151654"


def _snowflake(handle: str, when: float) -> str:
    from r10.engine import X_EPOCH_MS

    return f"https://x.com/{handle}/status/{(int(when * 1000) - X_EPOCH_MS) << 22}"


def test_the_time_inside_a_post_url_is_read_from_its_id():
    """実物（2026-11-15 07:32 JST の もるすこ の投稿）の ID から、投稿の時刻が出る。"""
    from datetime import datetime, timezone

    from r10.engine import status_time

    posted = datetime.fromtimestamp(status_time(MORUSUKO_REAL), timezone.utc)
    assert posted.strftime("%Y-%m-%d %H:%M:%S") == "2026-11-14 22:32:40"
    assert status_time(MORUSUKO_REAL + "?s=20") == status_time(MORUSUKO_REAL)
    assert status_time("https://x.com/morusukochan") is None
    assert abs(status_time(_snowflake("a", 1_800_000_000.5)) - 1_800_000_000.5) < 0.002


def test_a_post_whose_time_cannot_be_read_is_still_a_candidate():
    """時刻が読めなくても候補には上がる（開いて ID で確かめる）。ただ、時刻を見る
    find_posted は、これまでどおり「いま」とは言わない。"""
    from r10.engine import find_posted, posted_candidates, posted_head
    from r10.types import Screen

    head = posted_head(MORUSUKO_1113_BODY)
    screen = Screen.of(MORUSUKO_1113_TODAY + MORUSUKO_1111_PAST)
    seen, found = posted_candidates(screen, None, head, "morusukochan")
    assert seen and len(found) == 2
    # 上（新しい）から。どちらも時刻は「いま」と読めない
    assert [box.text for box, _fresh in found] == ["高市首相が出席し、",
                                                   "食高料市首品の相消が費出税席をし8、"]
    assert [fresh for _box, fresh in found] == [False, False]
    assert find_posted(screen, None, head, "morusukochan")[:2] == (False, True)


# 実測（2026-11-15 13:16、にっち のプロフィール。tools/nicchi-x-profile-20261115-1.png
# を Windows OCR で読んだまま）。「｜」を「ー」、「ボ」を「ホ」、「ョ」を「コ」、
# 「なぜ」を「なせ」と読み、書き出しの字の 8 割が順に読めず、投稿が見えているのに
# 「書き出しの読める投稿が、ページに見つかりません」になった。
NICCHI_1115_BODY = ("11/15｜ボジョレーヌーボーは、なぜ11月19日に解禁される？ "
                    "決めているのはフランスの法令で、日付ではなく11月の第3木曜日。")
NICCHI_1115_PROFILE = [
    Box("nicchi", 661, 830, 42, 11), Box("@niCChi1075920", 708, 830, 114, 13),
    Box("2m", 835, 830, 20, 11), Box("・", 827, 835, 3, 2),
    Box("ー", 701, 850, 1, 15), Box("なせ11月19日に解禁される", 875, 850, 176, 14),
    Box("決めているのは", 1071, 850, 104, 14), Box("ホジ", 710, 851, 28, 13),
    Box("レーヌーホーは、", 757, 851, 107, 13), Box("?", 1056, 851, 8, 12),
    Box("11/15", 660, 852, 33, 13), Box("コ", 742, 855, 9, 9),
    Box("ンスの法令で、", 692, 870, 92, 14), Box("日付ではなく", 796, 870, 84, 14),
    Box("11月の第3木曜日。", 884, 870, 117, 14),
    Box("フ", 662, 872, 11, 11), Box("ラ", 677, 872, 11, 12),
]


def test_letters_ocr_confuses_are_folded_before_the_head_is_compared():
    from r10.engine import _fold, find_posted, posted_head
    from r10.types import Screen

    assert _fold("ボジョレーヌーボー") == _fold("ホジヨレ一ヌ一ホー")
    assert _fold("なぜ二礼二拍手") == _fold("なせニ礼ニ拍手")
    assert _fold("11/15｜参拝") == _fold("1115参拝")
    head = posted_head(NICCHI_1115_BODY)
    confirmed, matched, box = find_posted(Screen.of(NICCHI_1115_PROFILE), None, head,
                                          "nicchi1075920")
    assert (confirmed, matched) == (True, True)  # 「2m」は読めている
    assert box is not None and "@" not in box.text
    # 別の投稿の書き出しは、寄せても通らない
    other = posted_head("11/15｜参拝は、なぜ二礼二拍手一礼？ 古来の作法ではなく")
    assert find_posted(Screen.of(NICCHI_1115_PROFILE), None, other,
                       "nicchi1075920")[:2] == (False, False)


def _run_morusuko(tmp_path, screens, landings, *, started):
    """もるすこの一覧で投稿を押すと、押した所ごとに ``landings`` の URL に移る。

    ``screens(押した回数)`` が、そのときの一覧の読み。
    """
    from tests.test_judge_steps import build, write

    page = {"now": "list"}
    clicks: list = []

    def look(_n):
        if page["now"] == "list":
            return list(screens(len(clicks)))
        return [Box(MORUSUKO_1113_BODY[:24], 620, 220, 300, 20)]  # 開いた投稿のページ

    runner, hands = build(look)
    runner.wall = lambda: started
    pasted = hands.paste

    def paste(text_):
        pasted(text_)
        hands.clipboard = text_
        page["now"] = "list"

    def click(x, y, **_kw):
        clicks.append((x, y))
        hit = [url for (bx, by), url in landings.items() if abs(bx - x) < 5 and abs(by - y) < 5]
        assert hit, (x, y)
        hands.clipboard = page["now"] = hit[0]

    hands.paste, hands.click = paste, click
    text = POSTED_URL.replace("openceo2025", "morusukochan").replace("timeout: 20",
                                                                     "timeout: 60")
    outcome = runner.run(load_scenario(write(tmp_path, text)), {"本文": MORUSUKO_1113_BODY})
    return outcome, clicks


# 一覧で押す所（本文の 1 行目の字。@ID・時刻の行ではない）
TODAY_SPOT = MORUSUKO_1113_TODAY[2].center   # 「高市首相が出席し、」
PAST_SPOT = MORUSUKO_1111_PAST[5].center     # 「食高料市首品の…」
STARTED = 1_794_000_000.0
NEW_URL = _snowflake("morusukochan", STARTED + 9)  # ctrl+enter は始まりの数秒あと
OLD_URL = _snowflake("morusukochan", STARTED - 2 * 86400)


def test_the_new_post_is_confirmed_by_the_time_in_its_url_when_the_screen_time_is_unread(
        tmp_path):
    """2026-11-13 の画面そのまま: 時刻は読めないが、開いた URL の ID が実行の
    始まりより後なので、今回の投稿として URL を返す（outcome_unknown にしない）。"""
    outcome, clicks = _run_morusuko(
        tmp_path, lambda _c: MORUSUKO_1113_TODAY + MORUSUKO_1111_PAST,
        {TODAY_SPOT: NEW_URL, PAST_SPOT: OLD_URL}, started=STARTED)
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert outcome.outputs == {"投稿のURL": NEW_URL}
    assert clicks == [TODAY_SPOT]


def test_a_similar_past_post_is_opened_but_never_returned(tmp_path):
    """今回の投稿がまだ一覧に無く、書き出しの似た前の投稿（2026-11-11）だけが見える。
    開いて ID の時刻が実行の始まりより前と分かったら、その URL は返さない（P24）。"""
    outcome, clicks = _run_morusuko(tmp_path, lambda _c: MORUSUKO_1111_PAST,
                                    {PAST_SPOT: OLD_URL}, started=STARTED)
    assert not outcome.ok
    failed = outcome.failed[0]
    assert failed.reason == "not_confirmed" and "投稿し直さず" in failed.detail
    assert "前の投稿" in failed.detail
    assert outcome.outputs.get("投稿のURL") is None
    assert clicks == [PAST_SPOT]  # 同じ前の投稿を何度も開き直さない


def test_after_a_past_post_the_new_post_above_it_is_taken(tmp_path):
    """前の投稿を開いて戻ったら、今回の投稿が上に載っていた。前の投稿は飛ばし、
    今回の投稿を開いて URL を返す。"""
    outcome, clicks = _run_morusuko(
        tmp_path,
        lambda c: MORUSUKO_1113_TODAY + MORUSUKO_1111_PAST if c else MORUSUKO_1111_PAST,
        {TODAY_SPOT: NEW_URL, PAST_SPOT: OLD_URL}, started=STARTED)
    assert outcome.ok, outcome.failed[0].detail if outcome.failed else ""
    assert outcome.outputs == {"投稿のURL": NEW_URL}
    assert clicks == [PAST_SPOT, TODAY_SPOT]


GONE = """
name: t.gone
title: t
steps:
  - wait_gone: ["Drafts", "下書き"]
    timeout: 20
"""


def test_gone_means_not_seen_twice_in_a_row(tmp_path):
    """OCR が 1 枚だけ読み落としても「消えた」としない（送信中にページを移らない）。"""
    looks: list[int] = []
    drafts = [Box("Drafts", 900, 150, 50, 14)]

    def script(n):
        looks.append(n)
        return drafts if n in (1, 3) else []  # 2 枚目は読み落とし

    from tests.test_judge_steps import build, write

    runner, _hands = build(script)
    outcome = runner.run(load_scenario(write(tmp_path, GONE)), {})
    assert outcome.ok
    assert looks[-1] >= 5  # 1 見える / 2 落とし / 3 見える / 4, 5 見えない


@needs_x_skill
def test_the_x_skill_checks_the_result_not_the_notice():
    scenario = load_scenario(X_SKILL)
    verbs = [step.verb for step in scenario.steps]
    keys = [str(step.argument) for step in scenario.steps if step.verb == "key"]
    post = verbs.index("key", verbs.index("confirm"))
    assert keys[-2:] == ["ctrl+enter", "ctrl+w"]
    # 投稿 → 投稿欄が閉じるのを待つ → 自分のページで確かめる → タブを閉じる
    assert post < verbs.index("wait_gone") < verbs.index("verify_posted") < len(verbs) - 1
    # 検索の新しい順を先に、プロフィールも見る。開いて URL を Publisher に返す（D-087）
    verify = scenario.steps[verbs.index("verify_posted")]
    check = verify.argument
    assert check["url"][0].startswith("https://x.com/search?q=from%3A")
    assert check["url"][0].endswith("&f=live") and check["as"] == "投稿のURL"
    # 1 ページを待つ長さ（2 ページで半分ずつ）。検索に載る遅れと、一覧を下へ
    # 送って探す 4 往復の両方が入る長さが要る（D-089）
    assert verify.timeout >= 100
    assert not any(step.verb == "wait" and "送信しました" in str(step.argument)
                   for step in scenario.steps)


@needs_x_skill
def test_a_post_that_could_not_be_confirmed_is_outcome_unknown():
    from r10.publisher.executor import PROCEDURES, outcome

    root = X_SKILL.parents[3]
    scenario = load_scenario(X_SKILL)
    step = [s.verb for s in scenario.steps].index("verify_posted") + 1
    result = SimpleNamespace(status="failed", failure={
        "element": "x.投稿する", "step": step, "reason": "not_confirmed"})
    status, error = outcome(result, PROCEDURES["x"], root)
    assert status == "outcome_unknown" and error["retryable"] is False


def test_a_written_or_spoken_name_picks_one_account_or_none(registry):
    """押さずに書いた・話した答からも選ぶ。1 つに決まらなければ選ばない（D-068）。"""
    accounts.add(accounts.Account(ref="x-moru_novel", platform="x", label="moru_novel",
                                  handle="moru_novel", profile="Profile 2"))
    mine = accounts.for_platform("x")
    assert accounts.pick(mine, "openceo").ref == "x-openceo"
    assert accounts.pick(mine, "@openceo2025").ref == "x-openceo"
    assert accounts.pick(mine, "ＯｐｅｎＣＥＯ のアカウントで").ref == "x-openceo"
    assert accounts.pick(mine, "moru_novel で").ref == "x-moru_novel"  # moru ではない
    assert accounts.pick(mine, "moru").ref == "x-moru"
    assert accounts.pick(mine, "だれか") is None
    assert accounts.pick(mine, "") is None


def test_a_key_is_not_refused_when_r10s_own_window_took_the_front(tmp_path, monkeypatch):
    """問いに答えたあと r10 の管理画面が前に残り、投稿のあとの Ctrl+L が止められた。
    r10 自身の窓なら取り返す。ほかのアプリなら止まる（D-069）。"""
    import r10.window as win
    from tests.test_judge_steps import build

    runner, _hands = build(lambda _n: [])
    runner.window_handle, runner.window_title = 7, "X - Google Chrome"
    front = {"handle": 99}
    monkeypatch.setattr(win, "foreground_handle", lambda: front["handle"])
    monkeypatch.setattr(runner, "_reclaim_window", lambda: front.update(handle=7))

    monkeypatch.setattr(win, "ours", lambda handle: True)
    assert runner._guard_for_pressing() is None  # r10 の窓 → 取り返した

    front["handle"] = 99
    monkeypatch.setattr(win, "ours", lambda handle: False)
    assert "前面にありません" in runner._guard_for_pressing()  # 人のほかのアプリ → 止まる


# --- 投稿欄の上に案内がかぶさったとき（2026-11-06） ------------------------------
#
# 広告の設定の案内（You’re in control）が投稿欄の上に出てカーソルを取り、
# Ctrl+A がページ全体を選んだ。貼った本文は行き場がなく、コピーではページ全文
# 2236 字が返った。照合で止まったので投稿はしていないが、投稿欄を読んでいなかった。

PAGE = ("To view keyboard shortcuts, press question mark\nView keyboard shortcuts\n"
        "You’re in control\nAds on X are what keep our service free.\n" + "Trending now\n" * 200)
BODY = "天気予報の「未明」は、何時から何時？\n気象庁の用語では午前0時〜3時頃。"
COMPOSE = [Box("What's happening?", 360, 108, 120, 18),
           Box("Drafts", 600, 78, 40, 14),
           Box("nicchi @nicchi1075920", 200, 990, 160, 30)]
OVERLAY = [Box("You’re in control", 384, 232, 110, 18),
           Box("Turn on personalized ads", 430, 322, 120, 16),
           Box("Keep less relevant ads", 438, 356, 110, 16)]


class _Copies(Hands):
    """コピーするたびに、台本の次の中身を返す。None は「コピーできなかった」。"""

    def __init__(self, copies):
        super().__init__(dry=True)
        self.copies = list(copies)

    def copy_all(self, *, after: str = "end") -> str:
        from r10.input import InputError

        self._record("copy", after)
        item = self.copies.pop(0)
        if item is None:
            raise InputError("欄の中身をコピーできませんでした")
        return item


def _run_x_skill(monkeypatch, registry, screen, copies, *, path=X_SKILL):
    import r10.window as win
    from r10.engine import Runner
    from r10.ocr.replay import Scripted as ScriptedOcr
    from r10.screen import Eyes
    from tests.test_judge_steps import NOW, picture

    accounts.add(accounts.Account(ref="x-nicchi", platform="x", label="にっち",
                                  handle="nicchi1075920", profile="Profile 6"))
    monkeypatch.setattr(accounts, "open_url", lambda account, url: None)
    _windows(monkeypatch, [
        [_window(1, "Home / X - Google Chrome")],
        [_window(1, "x.com/compose/post - Google Chrome")],
    ])
    monkeypatch.setattr(win, "foreground_handle", lambda: 1)
    hands = _Copies(copies)
    ticks = iter(range(0, 10_000))
    asked: list[str] = []
    runner = Runner(Eyes(ScriptedOcr(lambda _n: list(screen)), capturer=picture), hands,
                    clock=lambda: float(next(ticks)), sleeper=lambda _: None,
                    activate_windows=False, now=NOW,
                    confirm=lambda message: asked.append(message) or False)
    outcome = runner.run(load_scenario(path), {"アカウント": "x-nicchi", "本文": BODY})
    return outcome, hands, asked


def _pressed(hands):
    return [detail for kind, detail in hands.actions if kind in ("key", "paste", "click")]


@needs_x_skill
def test_an_ads_notice_over_the_box_stops_before_anything_is_pressed(monkeypatch, registry):
    """案内は選ばず閉じず、消す・貼る・投稿のどれもしない。"""
    outcome, hands, asked = _run_x_skill(monkeypatch, registry, COMPOSE + OVERLAY, [])
    assert not outcome.ok and outcome.failed[0].reason == "blocked"
    assert "Keep less relevant ads" in outcome.failed[0].detail
    assert _pressed(hands) == []
    assert asked == []


@needs_x_skill
def test_a_page_selected_instead_of_the_box_stops_before_pasting(monkeypatch, registry):
    """案内の文字が読めなくても、消したあとページの文字が残れば欄に居ない。"""
    outcome, hands, asked = _run_x_skill(monkeypatch, registry, COMPOSE, [PAGE])
    assert not outcome.ok and outcome.failed[0].reason == "no_field"
    detail = outcome.failed[0].detail
    assert "空にできませんでした" in detail and "何も投稿していません" in detail
    assert len(detail) < 600  # ページ全文を記録に流さない
    assert ("paste", BODY) not in hands.actions
    assert "ctrl+enter" not in _pressed(hands) and asked == []


@needs_x_skill
def test_the_box_is_read_only_after_it_was_shown_empty(monkeypatch, registry):
    """空の欄（コピーが空振り）→ 貼る → 欄の中身が本文と完全一致 → 人に確かめる。"""
    outcome, hands, asked = _run_x_skill(monkeypatch, registry, COMPOSE, [None, BODY + "\r\n"])
    assert outcome.failed[0].reason == "aborted"  # 確かめの窓で「いいえ」と答えた
    assert outcome.reads["入力欄の中身"] == BODY
    assert ("paste", BODY) in hands.actions
    assert len(asked) == 1 and BODY in asked[0]
    assert "ctrl+enter" not in _pressed(hands)


@needs_x_skill
def test_page_text_holding_the_body_is_still_not_the_box(monkeypatch, registry):
    """ページ全文に本文が含まれていても、欄の中身とはみなさない（部分一致にしない）。"""
    outcome, hands, _asked = _run_x_skill(monkeypatch, registry, COMPOSE,
                                          [None, PAGE + BODY + "\n" + PAGE])
    assert outcome.failed[0].reason == "verify_failed"
    assert "ctrl+enter" not in _pressed(hands)


@needs_x_skill
def test_the_x_image_skill_has_the_same_gate(monkeypatch, registry):
    image_skill = X_SKILL.parents[1] / "画像つきで投稿する" / "element.yaml"
    for path in (X_SKILL, image_skill):
        scenario = load_scenario(path)
        assert not [d for d in validate(scenario) if d.severity == "error"]
        verbs = [step.verb for step in scenario.steps]
        first_input = min(verbs.index(v) for v in ("paste", "paste_image") if v in verbs)
        assert (verbs.index("verify_account") < verbs.index("stop_if_visible")
                < verbs.index("clear_field") < first_input)
        assert not any(step.verb == "key" and "ctrl+a" in str(step.argument)
                       for step in scenario.steps)
    outcome, hands, _asked = _run_x_skill(monkeypatch, registry, COMPOSE, [PAGE],
                                          path=image_skill)
    assert outcome.failed[0].reason == "no_field"
    assert not [a for a in hands.actions if a[0] in ("paste", "paste_image")]


def test_a_stop_before_the_box_is_reported_as_not_posted_and_not_retried():
    from r10.publisher.executor import PROCEDURES, outcome

    root = X_SKILL.parents[3]
    for reason, code in (("blocked", "page_blocked"), ("no_field", "field_not_ready")):
        result = SimpleNamespace(status="failed", begun=[],
                                 failure={"reason": reason, "step": 4,
                                          "element": "x.投稿する"})
        state, error = outcome(result, PROCEDURES["x"], root)
        assert state == "failed" and error["code"] == code
        assert error["retryable"] is False and "投稿していません" in error["message"]
