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
from r10.engine import handles_in, load_scenario, validate
from r10.types import Box, Region

X_SKILL = Path(__file__).resolve().parents[1] / "elements" / "x" / "投稿する" / "element.yaml"
# X のスキルは elements/ にある。別の PC へは本体と別の zip で運ぶ（tools/pack.py は
# elements/ を運ばない）ので、入れていない PC では、そのスキルを読むテストを飛ばす。
needs_x_skill = pytest.mark.skipif(not X_SKILL.exists(),
                                   reason="X のスキル（elements/x/投稿する）が入っていません")


@pytest.fixture
def registry(tmp_path, monkeypatch):
    where = tmp_path / "accounts.json"
    monkeypatch.setenv("R10_ACCOUNTS", str(where))
    accounts.add(accounts.Account(ref="x-openceo", platform="x", label="openceo",
                                  handle="openceo2025", profile="Profile 5"))
    accounts.add(accounts.Account(ref="x-moru", platform="x", label="moru",
                                  handle="moru", profile="Profile 1"))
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


POSTED = """
name: t.posted
title: t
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


def _run_frames(tmp_path, text, frames, *, default, **inputs):
    from tests.test_judge_steps import build, write

    runner, hands = build(lambda n: list(frames.get(n, default)))
    scenario = load_scenario(write(tmp_path, text))
    return runner.run(scenario, inputs), hands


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
