"""P61 checks against a fake browser, a fake hold record and a temporary ledger."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import accounts, window, x_safety
from r10.engine import Runner, load_scenario
from r10.input import Hands
from r10.publisher.executor import PROCEDURES, outcome, x_work_for
from r10.types import Box, Screen


class Browser:
    def __init__(self):
        self.opens = []
        self.focus = []
        self.reads = 0
        self.text = []
        self.log = []
        self.on_key = lambda key: None
        self.info = window.WindowInfo(1, "Home / X", (0, 0, 1000, 600), "chrome.exe")

    def open(self, account, url, **_):
        self.opens.append((account.ref, url))
        return self.info

    def activate(self, info):
        self.focus.append(info.handle)
        return info

    def look(self, region, *, fresh):
        self.reads += 1
        return Screen.of([Box(text, 10, 10 + 20 * i, 150, 18) for i, text in enumerate(self.text)])

    def blink(self):
        pass

    def runner(self, work):
        hands = Hands(dry=True)
        key = hands.key

        def press(combo):
            key(combo)
            self.on_key(combo)

        hands.key = press
        return Runner(self, hands, x_work_id=work, log=self.log.append, assume_yes=True)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    directory = tmp_path / "companies" / "default"
    directory.mkdir(parents=True)
    holds = directory / "account-holds.json"
    holds.write_text('{"holds":[]}', encoding="utf-8")
    monkeypatch.setenv("OPENCEO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("R10_X_WORK_ID", raising=False)
    monkeypatch.delenv("R10_X_ACCOUNT", raising=False)
    registry = tmp_path / "accounts.json"
    monkeypatch.setenv("R10_ACCOUNTS", str(registry))
    accounts.save([accounts.Account(ref="x-fixture", platform="x", label="test", handle="fixture"),
                   accounts.Account(ref="x-another", platform="x", label="test", handle="another"),
                   accounts.Account(ref="note-fixture", platform="note", label="test")], registry)
    browser = Browser()
    monkeypatch.setattr(accounts, "open_window", browser.open)
    monkeypatch.setattr(window, "activate", browser.activate)
    monkeypatch.setattr(window, "foreground_handle", lambda: 1)
    monkeypatch.setattr(window, "title_of", lambda _: browser.info.title)
    monkeypatch.setattr(window, "match_windows", lambda _: [browser.info])
    return browser, holds


def scenario(tmp_path, steps, *, head="name: fixture\n"):
    path = tmp_path / "fixture.yaml"
    path.write_text(head + "steps:\n" + steps, encoding="utf-8")
    return load_scenario(path)


OPEN = "  - browser: {account: x-fixture, url: 'https://x.com/fixture'}\n"


def test_child_runners_and_restarts_use_the_original_work_budget(tmp_path, setup):
    browser, _ = setup
    for _ in range(5):
        assert browser.runner("measurement:fixture").run(scenario(tmp_path, OPEN)).ok
    stopped = browser.runner("measurement:fixture").run(scenario(tmp_path, OPEN))
    assert stopped.failed[0].reason == "x_page_limit"
    assert len(browser.opens) == len(browser.focus) == 5
    assert browser.runner("measurement:fixture").run(
        scenario(tmp_path, OPEN.replace("x-fixture", "x-another"))).ok


def test_concurrent_children_cannot_spend_the_same_slot(setup):
    def reserve(_):
        try:
            x_safety.PageBudget("x-fixture", "concurrent-fixture").reserve()
        except x_safety.SafetyStop as exc:
            return exc.reason
        return "opened"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(reserve, range(10)))
    assert results.count("opened") == results.count("x_page_limit") == 5


def test_cli_reports_one_hold_line_and_reuses_the_parent_work_id(tmp_path, setup,
                                                           monkeypatch, capsys):
    from r10 import cli

    browser, _ = setup
    monkeypatch.setenv("R10_X_WORK_ID", "measurement:fixture")
    monkeypatch.setattr(cli, "_build_eyes", lambda _: browser)
    monkeypatch.setattr(cli, "Hands", lambda **_: Hands(dry=True))
    source = scenario(tmp_path, OPEN)
    command = ["run", str(source.path), "--yes"]
    assert cli.main(command) == 0
    capsys.readouterr()
    browser.text = ["CAPTCHA"]
    assert cli.main(command) == 1
    assert capsys.readouterr().out.count(x_safety.HOLD_MARK + " ") == 1
    assert cli.main(command) == 1
    assert x_safety.HOLD_MARK not in capsys.readouterr().out
    assert len(browser.opens) == 2


@pytest.mark.parametrize("record,reason", [
    ({"holds": [{"account": "x/fixture", "reason": "test hold",
                 "since": "2026-12-08T00:00:00Z", "by": "fixture"}]}, "account_held"),
    ({"holds": [{"account": "broken"}]}, "x_safety_unavailable"),
    ("{broken", "x_safety_unavailable"),
    (None, "x_safety_unavailable"),
])
def test_preflight_stops_before_choosing_a_window(tmp_path, setup, record, reason):
    browser, holds = setup
    if record is None:
        holds.unlink()
    else:
        holds.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    source = scenario(tmp_path, OPEN, head="name: x.fixture\noptions: {window: X}\n")
    runner = browser.runner("fixture")
    result = runner.run(source)
    assert result.failed[0].reason == reason
    assert browser.opens == browser.focus == runner.hands.actions == []
    assert browser.reads == 0 and not any(line.startswith(x_safety.HOLD_MARK) for line in browser.log)


def test_missing_work_id_cannot_open_an_x_page(tmp_path, setup):
    browser, _ = setup
    assert browser.runner(None).run(scenario(tmp_path, OPEN)).failed[0].reason == "x_safety_unavailable"
    assert browser.opens == []


@pytest.mark.parametrize("title", ["fixture (@fixture) / X - Google Chrome", "fixture on X:"])
def test_handwritten_x_window_without_account_stops_before_focus(tmp_path, setup, title):
    browser, _ = setup
    source = scenario(tmp_path, '  - click: "example post"\n',
                      head=f"name: fixture.read\noptions: {{window: '{title}'}}\n")
    runner = browser.runner("fixture")
    assert runner.run(source).failed[0].reason == "x_safety_unavailable"
    assert browser.opens == browser.focus == runner.hands.actions == []
    assert browser.reads == 0


def test_failing_open_also_uses_a_page_and_handwritten_keys_stop_at_five(tmp_path, setup, monkeypatch):
    browser, _ = setup

    def fail_open(*args, **kwargs):
        browser.open(*args, **kwargs)
        raise accounts.WindowMixUp("fixture")

    monkeypatch.setattr(accounts, "open_window", fail_open)
    failed = browser.runner("fixture").run(scenario(tmp_path, OPEN))
    assert failed.failed[0].reason == "wrong_window"
    monkeypatch.setattr(accounts, "open_window", browser.open)
    runner = browser.runner("fixture")
    yaml = scenario(tmp_path, OPEN + """  - scroll: 3
  - key: f5 alt+left ctrl+r enter
    retry: 2
    optional: true
  - key: f5
""")
    stopped = runner.run(yaml)
    assert stopped.failed[0].reason == "x_page_limit"
    assert [value for kind, value in runner.hands.actions if kind == "key"] == ["f5", "alt+left", "ctrl+r"]


def test_search_and_status_click_charge_separately_before_input(tmp_path, setup, monkeypatch):
    from r10 import engine

    browser, _ = setup
    guard = x_safety.PageBudget("x-fixture", "fixture")
    for _ in range(3):
        guard.reserve()
    browser.look = lambda *_args, **_kw: Screen.of([Box("fixture", 40, 12, 60, 20)])
    source = scenario(tmp_path, OPEN + """  - verify_posted:
      text: example post
      handle: fixture
      url: https://x.com/search?q=example
      as: post
""")
    # Make the target stable; only the page transition is under test. With ``as``
    # the runner picks the candidates itself (D-090), so patch that instead.
    monkeypatch.setattr(engine, "posted_candidates",
                        lambda *_args, **_kw: (True, [(Box("example post", 30, 50, 90, 18), True)]))
    runner = browser.runner("fixture")
    result = runner.run(source)
    assert result.failed[0].reason == "x_page_limit"
    assert runner.hands.actions == [
        ("key", "ctrl+l"), ("paste", "https://x.com/search?q=example"), ("key", "enter"),
    ]


@pytest.mark.parametrize("text", [
    "x.com/account/access", "Log in to X", "Scan code with a phone camera", "CAPTCHA",
    "私はロボットではありません",
])
def test_challenge_after_send_stops_optional_retry_and_is_reported_once(tmp_path, setup, text):
    browser, _ = setup
    browser.on_key = lambda key: browser.text.append(text) if key == "ctrl+enter" else None
    runner = browser.runner("fixture")
    source = scenario(tmp_path, OPEN + """  - key: ctrl+enter
  - key: ctrl+w
    optional: true
    retry: 2
  - key: enter
""")
    result = runner.run(source)
    assert result.failed[0].reason == "human_check"
    assert runner.hands.actions == [("key", "ctrl+enter")]
    messages = [line for line in browser.log if line.startswith(x_safety.HOLD_MARK + " ")]
    assert len(messages) == 1
    assert json.loads(messages[0].split(" ", 1)[1])["account"] == "x/fixture"
    before = len(browser.opens)
    assert browser.runner("fixture").run(source).failed[0].reason == "account_held"
    assert len(browser.opens) == before

    root = Path(__file__).resolve().parents[1]
    procedure = PROCEDURES["x"]
    fake = SimpleNamespace(status="failed",
                           failure={"element": procedure.element,
                                    "step": procedure.commit_step(root) + 1,
                                    "reason": "human_check", "hold_mark": messages[0]})
    state, error = outcome(fake, procedure, root)
    assert state == "outcome_unknown" and not error["retryable"]
    assert error["message"].splitlines().count(messages[0]) == 1


def test_note_is_exempt_even_if_the_body_contains_an_x_link(tmp_path, setup):
    browser, holds = setup
    holds.write_text("invalid", encoding="utf-8")
    opened = OPEN.replace("x-fixture", "note-fixture").replace("x.com/fixture", "note.com/fixture")
    source = scenario(tmp_path, opened * 6 + "  - paste: 'https://x.com/example'\n")
    assert browser.runner(None).run(source).ok
    assert len(browser.opens) == 6


def test_publisher_retries_retain_the_work_id_and_aliases_share_holds():
    assert x_work_for(SimpleNamespace(platform="x", request_id="operation.try2")) == "publisher:operation"
    assert x_work_for(SimpleNamespace(platform="note", request_id="operation")) is None
    assert x_safety.account_key("x-openceo") == x_safety.account_key("x-openceo2025")
