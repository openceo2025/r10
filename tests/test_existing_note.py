"""Existing-draft contract and screen-driven guards, without desktop input."""
from copy import deepcopy
import json
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import article
from r10.engine import StepFailure, load_scenario, validate
from r10.publisher import protocol
from r10.publisher.executor import Desk, EXISTING_NOTE, inputs_for, outcome
from r10.publisher.store import Store
from r10.types import Box
from tests.test_judge_steps import build, write
from tests.test_note_publishing import request

ROOT = Path(__file__).resolve().parents[1]
KEY = "n5a679c2af292"
EDIT = f"https://editor.note.com/notes/{KEY}/edit/"
PUBLIC = f"https://note.com/nicchi/n/{KEY}"
REFERENCE = {"note_key": KEY, "edit_url": EDIT,
             "title_marker": "テスト記事", "body_marker": "はじめに"}
RESUME = {"window_title": "記事編集 | note - Google Chrome", "current_url": EDIT}
ACCOUNT = SimpleNamespace(ref="note-nicchi", platform="note", handle="nicchi")


def package():
    raw = request(existing_draft=deepcopy(REFERENCE))
    raw["execution"]["mode"] = "publish_existing_draft"
    return raw


def checked(raw):
    return protocol.check(raw, accounts_get=lambda _: ACCOUNT)


@pytest.mark.parametrize("field,value", [
    ("edit_url", "https://example.com/notes/n5a679c2af292/edit/"),
    ("edit_url", EDIT + "?preview=1"),
    ("edit_url", EDIT.replace(KEY, "n3230b3162c76")),
    ("note_key", "../../anything"), ("title_marker", "${input.本文}"),
    ("body_marker", ""), ("resume", {"window_title": "Google Chrome", "current_url": EDIT}),
    ("resume", {"window_title": RESUME["window_title"], "current_url": PUBLIC}),
    ("skip_body_check", True),
])
def test_bad_reference_is_refused_before_any_execution(field, value):
    raw = package()
    raw["content"]["existing_draft"][field] = value
    raw["execution"]["content_fingerprint"] = protocol.content_fingerprint(raw["content"], [])
    with pytest.raises(protocol.Refusal) as error:
        checked(raw)
    assert error.value.code == "invalid_existing_draft"


@pytest.mark.parametrize("change", ["body", "key", "marker"])
def test_reference_and_body_are_both_in_the_approval_fingerprint(change):
    raw = package()
    if change == "body":
        raw["content"]["text"] += "a"
    elif change == "key":
        ref = raw["content"]["existing_draft"]
        ref["note_key"] = "n3230b3162c76"
        ref["edit_url"] = EDIT.replace(KEY, ref["note_key"])
    else:
        raw["content"]["existing_draft"]["title_marker"] += "a"
    with pytest.raises(protocol.Refusal) as error:
        checked(raw)
    assert error.value.code == "content_fingerprint_mismatch"


def test_existing_reference_requires_explicit_mode_and_handle():
    raw = package()
    raw["execution"]["mode"] = "execute_now"
    with pytest.raises(protocol.Refusal) as error:
        checked(raw)
    assert error.value.code == "invalid_existing_draft"
    raw = package()
    raw["destination"]["expected_handle"] = ""
    with pytest.raises(protocol.Refusal) as error:
        checked(raw)
    assert error.value.code == "invalid_existing_draft"


def make_desk(tmp_path, *, ready=False):
    root = tmp_path / "root"
    program = root / "programs" / EXISTING_NOTE.program
    program.mkdir(parents=True)
    (program / "program.r10").write_text('"""existing"""\n', encoding="utf-8")
    skill = root / "elements" / EXISTING_NOTE.element_file
    skill.mkdir(parents=True)
    (skill / "element.yaml").write_text(
        "name: note.保存済みの下書きを公開する\nstatus: " + ("使える" if ready else "下書き")
        + "\nsteps:\n  - click: 投稿する\n", encoding="utf-8")
    runtime = root / "runs"
    runtime.mkdir()
    runtime.joinpath("note-resume-manifest.json").write_text(json.dumps({
        "schema_version": "r10.note_resume.v1", "drafts": {KEY: {
            "edit_url": EDIT, "state": "stopped", "resume": RESUME,
            "expected_sha256": hashlib.sha256(article.expected(package()["content"]["text"]).encode()).hexdigest()}}}), encoding="utf-8")
    return Desk(root, store=Store(tmp_path / "store"), accounts_get=lambda _: ACCOUNT)


def test_persisted_reference_resumes_same_tab_and_derives_body_from_approved_markdown(tmp_path):
    desk = make_desk(tmp_path, ready=True)
    raw = package()
    assert desk.submit(json.dumps(raw).encode())[0] == 202
    # Same id and body can never start a second job.
    assert desk.submit(json.dumps(raw).encode())[0] == 200
    record = desk.next()
    assert record.existing_draft == REFERENCE
    assert desk.begin(record) == EXISTING_NOTE
    inputs = inputs_for(record)
    assert inputs["本文の形"] == article.expected(raw["content"]["text"])
    assert inputs["ウィンドウ"] == RESUME["window_title"]
    assert inputs["現在URL"] == EDIT
    assert inputs["公開設定URL"] == EDIT.replace("/edit/", "/publish/")


def test_fixture_success_does_not_bypass_real_screen_readiness(tmp_path):
    desk = make_desk(tmp_path)
    code, result = desk.submit(json.dumps(package()).encode())
    assert code == 200 and result["status"] == "manual_required"
    assert desk.next() is None


def test_other_article_key_is_unknown_even_under_the_right_account(tmp_path):
    desk = make_desk(tmp_path, ready=True)
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    result = SimpleNamespace(status="ok", outputs={"記事のURL": PUBLIC.replace(KEY, "n3230b3162c76")})
    finished = desk.end(record, result, EXISTING_NOTE)
    assert finished.status == "outcome_unknown" and finished.public_url is None


def test_a_failure_at_or_after_the_single_publish_click_is_never_retryable():
    commit = EXISTING_NOTE.commit_step(ROOT)
    for step, expected in [(commit - 1, "failed"), (commit, "outcome_unknown"), (commit + 1, "outcome_unknown")]:
        result = SimpleNamespace(status="failed", failure={"element": EXISTING_NOTE.element,
                                                         "step": step, "reason": "timeout"})
        status, error = outcome(result, EXISTING_NOTE, ROOT)
        assert status == expected
        if status == "outcome_unknown":
            assert error["retryable"] is False


def test_window_selection_failure_stops_before_sending_any_input(tmp_path, monkeypatch):
    runner, hands = build(lambda _: [])
    def fail(_):
        raise StepFailure("missing window", reason="wrong_window")
    monkeypatch.setattr(runner, "_do_window", fail)
    scenario = load_scenario(write(tmp_path, "name: t\noptions:\n  window: absent\nsteps:\n  - key: ctrl+l\n  - paste: text\n"))
    result = runner.run(scenario)
    assert not result.ok and result.failed[0].reason == "wrong_window"
    assert not hands.actions


def check_public(tmp_path, screen, *, address=PUBLIC):
    runner, hands = build(lambda _: screen)
    hands.clipboard = address
    scenario = load_scenario(write(tmp_path, "name: t\nsteps:\n  - verify_unpublished:\n      url: "
        + PUBLIC + "\n      title: テスト記事の題名\n    timeout: 12\n"))
    return runner.run(scenario), hands


def test_only_an_explicit_missing_page_on_the_exact_public_url_is_unpublished(tmp_path):
    screen = [Box("ページが見つかりませんでした", 300, 250, 250, 30)]
    result, hands = check_public(tmp_path, screen)
    assert result.ok
    assert ("key", "ctrl+t") not in hands.actions
    assert not [action for action in hands.actions if action[0] == "click"]
    result, _ = check_public(tmp_path, screen, address="https://note.com/login")
    assert not result.ok


def test_authors_explicit_draft_banner_allows_title_but_never_claims_publication(tmp_path):
    screen = [Box("これは公開前の下書きです。", 860, 193, 190, 20),
              Box("テスト記事の題名", 640, 730, 400, 40)]
    result, _ = check_public(tmp_path, screen)
    assert result.ok
    result, _ = check_public(tmp_path, screen, address=PUBLIC + "?preview=1")
    assert not result.ok
    # The same words inside an article's body are not note's header banner.
    screen[0] = Box("これは公開前の下書きです。", 860, 700, 190, 20)
    result, _ = check_public(tmp_path, screen)
    assert not result.ok and result.failed[0].reason == "already_published"


def test_verify_article_refuses_a_real_draft_even_with_public_url_and_title(tmp_path):
    screen = [Box("これは公開前の下書きです。", 860, 193, 190, 20),
              Box("テスト記事の題名", 640, 730, 400, 40)]
    runner, hands = build(lambda _: screen)
    hands.clipboard = PUBLIC
    scenario = load_scenario(write(tmp_path, "name: t\nsteps:\n  - verify_article:\n      url: "
        + PUBLIC.rsplit("/", 1)[0] + "/\n      title: テスト記事の題名\n    timeout: 12\n"))
    result = runner.run(scenario)
    assert not result.ok and result.failed[0].reason == "not_confirmed"


@pytest.mark.parametrize("screen,reason", [
    ([Box("テスト記事の題名", 300, 180, 250, 30),
      Box("ページが見つかりませんでした", 300, 400, 250, 30)], "already_published"),
    ([Box("ログイン", 300, 180, 250, 30)], "publication_unverified"),
    ([Box("アクセスできません", 300, 180, 250, 30)], "publication_unverified"),
])
def test_published_or_unknown_pages_never_reach_the_publish_click(tmp_path, screen, reason):
    result, hands = check_public(tmp_path, screen)
    assert not result.ok and result.failed[0].reason == reason
    assert not [action for action in hands.actions if action[0] == "click"]


def test_new_scenarios_are_valid_and_do_not_create_an_article_or_paste_a_body():
    for name in ["保存済みの下書きを公開する"]:
        scenario = load_scenario(ROOT / "elements" / "note" / name / "element.yaml")
        assert not [d for d in validate(scenario) if d.severity == "error"]
        assert "notes/new" not in scenario.path.read_text(encoding="utf-8")
        assert not any(s.verb == "paste" and isinstance(s.argument, dict) for s in scenario.steps)


@pytest.mark.parametrize("wrong_url", [False, True])
def test_resume_browser_never_opens_a_second_tab(tmp_path, monkeypatch, wrong_url):
    from r10 import accounts
    account = accounts.Account(ref="note-nicchi", platform="note", label="にっち", handle="nicchi", profile="Default")
    monkeypatch.setattr(accounts, "get", lambda _: account)
    def no_new_window(*args, **kwargs):
        pytest.fail("Resume must not create a tab")
    monkeypatch.setattr(accounts, "open_window", no_new_window)
    runner, hands = build(lambda _: [])
    selected = []
    monkeypatch.setattr(runner, "_grab_window", lambda title, timeout: (object(), ""))
    monkeypatch.setattr(runner, "_do_window", lambda s: selected.append(s.argument))
    hands.clipboard = "https://example.com/" if wrong_url else EDIT
    scenario = load_scenario(write(tmp_path, "name: t\nsteps:\n  - browser:\n      account: note-nicchi\n"
        "      url: https://note.com/settings/account\n      resume_window: article note - Google Chrome\n"
        "      resume_url: " + EDIT + "\n"))
    result = runner.run(scenario)
    assert bool(result.ok) is not wrong_url
    assert selected == ["article note - Google Chrome"]
    if wrong_url:
        assert not [a for a in hands.actions if a[0] == "paste"]


def test_resume_window_closed_since_opens_the_registered_profile_once(tmp_path, monkeypatch):
    from r10 import accounts
    from r10.window import WindowInfo
    account = accounts.Account(ref="note-nicchi", platform="note", label="にっち", handle="nicchi", profile="Default")
    monkeypatch.setattr(accounts, "get", lambda _: account)
    opened = []
    def open_window(acc, url, **kwargs):
        opened.append((acc.ref, url))
        return WindowInfo(handle=1, title="アカウント設定｜note（ノート） - Google Chrome",
                          rect=(0, 0, 800, 600))
    monkeypatch.setattr(accounts, "open_window", open_window)
    runner, hands = build(lambda _: [])
    monkeypatch.setattr(runner, "_grab_window", lambda title, timeout: (None, ""))
    monkeypatch.setattr(runner, "_do_window", lambda s: pytest.fail("no window to reuse"))
    scenario = load_scenario(write(tmp_path, "name: t\nsteps:\n  - browser:\n      account: note-nicchi\n"
        "      url: https://note.com/settings/account\n      resume_window: article note - Google Chrome\n"
        "      resume_url: " + EDIT + "\n"))
    result = runner.run(scenario)
    assert result.ok
    assert opened == [("note-nicchi", "https://note.com/settings/account")]
    assert not [a for a in hands.actions if a[0] == "paste"]


@pytest.mark.parametrize("blank_until_reload", [False, True])
def test_a_blank_settings_page_is_reloaded_once(tmp_path, blank_until_reload):
    # 2026-10-30: the settings page of a newly opened window stayed white.
    text = (ROOT / "elements" / "note" / "保存済みの下書きを公開する" / "element.yaml").read_text(encoding="utf-8")
    head = text.split("  - key: escape", 1)[0].split("steps:\n", 1)[1].split("\n  - wait:", 1)[1]
    state = {"reloaded": False}
    settings = [Box("お支払先", 100, 180, 90, 20)]
    runner, hands = build(lambda _: settings if state["reloaded"] or not blank_until_reload else [])
    original_key = hands.key
    def key(name):
        original_key(name)
        state["reloaded"] = state["reloaded"] or name == "f5"
    hands.key = key
    result = runner.run(load_scenario(write(tmp_path, "name: t\nsteps:\n  - wait:" + head)))
    assert result.ok
    assert (("key", "f5") in hands.actions) is blank_until_reload


@pytest.mark.parametrize("wrong", [None, "account", "title", "body", "publish_url"])
def test_existing_draft_pipeline_only_commits_after_all_preconditions_match(tmp_path, monkeypatch, wrong):
    from tests.test_note_publishing import TITLE, BODY

    state = {"page": "settings", "committed": False, "closed": False}
    screens = {
        "settings": [Box("お支払先", 100, 180, 90, 20), Box("other" if wrong == "account" else "nicchi", 300, 220, 80, 20)],
        "missing": [Box("ページが見つかりませんでした", 200, 250, 260, 30)],
        "editor": [Box("下書き保存", 450, 100, 80, 20), Box("公開に進む", 550, 100, 80, 20),
                   Box(TITLE, 200, 200, 250, 35), Box("はじめに", 200, 300, 100, 25)],
        "publish": [Box("投稿する", 500, 100, 80, 20)],
        "notice": [Box("記事が公開されました", 200, 230, 240, 25)],
        "published": [Box(TITLE, 200, 200, 250, 35)],
    }
    runner, hands = build(lambda _: screens[state["page"]])
    monkeypatch.setattr(runner, "_do_browser", lambda _: "test browser")
    def close(_):
        state["closed"] = True
        return "closed"
    monkeypatch.setattr(runner, "_do_close_tab", close)
    original_click = runner._do_click
    def click(step):
        result = original_click(step)
        if step.argument == "公開に進む":
            state["page"] = "publish"
        elif step.argument == "投稿する":
            state.update(page="notice", committed=True)
        return result
    monkeypatch.setattr(runner, "_do_click", click)
    original_paste = hands.paste
    def paste(value):
        original_paste(value)
        if value == PUBLIC:
            state["page"] = "published" if state["committed"] else "missing"
        elif value == EDIT:
            state["page"] = "editor"
    monkeypatch.setattr(hands, "paste", paste)
    publish_url = EDIT.replace("/edit/", "/publish/")
    values = iter(["https://note.com/settings/account", PUBLIC, EDIT,
                   TITLE + ("a" if wrong == "title" else ""),
                   article.expected(BODY) + ("a" if wrong == "body" else ""),
                   publish_url.replace(KEY, "n3230b3162c76") if wrong == "publish_url" else publish_url,
                   publish_url, PUBLIC])
    original_copy = hands.copy_all
    def copy(**kwargs):
        hands.clipboard = next(values)
        return original_copy(**kwargs)
    monkeypatch.setattr(hands, "copy_all", copy)
    raw = checked(package())
    record, _ = Store(tmp_path / "store").admit(raw)
    scenario = load_scenario(ROOT / "elements" / EXISTING_NOTE.element_file / "element.yaml")
    result = runner.run(scenario, inputs_for(record))
    assert result.ok is (wrong is None), [f.detail for f in result.failed]
    assert state["committed"] is (wrong is None)
    assert state["closed"] is (wrong is None)


def test_program_resolves_to_one_element_and_passes_the_full_reference(tmp_path):
    from r10.program import Interpreter
    from r10.studio.model import Workspace
    workspace = Workspace.load(ROOT)
    program = workspace.program(ROOT / "programs" / EXISTING_NOTE.program)
    assert program is not None
    calls = []
    machine = Interpreter(workspace, lambda call: calls.append(call) or {"記事のURL": PUBLIC})
    record, _ = Store(tmp_path / "store").admit(checked(package()))
    record.resume_hint = RESUME
    result = machine.run(program, inputs_for(record))
    assert result == {"記事のURL": PUBLIC}
    assert len(calls) == 1 and calls[0].inputs["ウィンドウ"] == RESUME["window_title"]


@pytest.mark.parametrize("change", ["body", "url", "resume", "missing"])
def test_bad_runtime_manifest_stops_without_falling_back_to_a_new_tab(tmp_path, change):
    desk = make_desk(tmp_path, ready=True)
    path = desk.root / "runs" / "note-resume-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    entry = manifest["drafts"][KEY]
    if change == "body":
        entry["expected_sha256"] = "0" * 64
    elif change == "url":
        entry["edit_url"] = EDIT.replace(KEY, "n3230b3162c76")
    elif change == "resume":
        entry.pop("resume")
    else:
        manifest["drafts"].clear()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    assert desk.begin(record) is None
    assert record.error["code"] == "invalid_resume_manifest"


def test_a_run_stopped_on_the_settings_page_takes_the_normal_route(tmp_path):
    # 2026-10-30 job-0cae0abaa180: the window left on the account settings page
    # was still open but showed another page, so resuming it stopped with
    # wrong_window. Only a tab on this draft's own editor is reused.
    desk = make_desk(tmp_path, ready=True)
    path = desk.root / "runs" / "note-resume-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["drafts"][KEY]["resume"] = {
        "window_title": "アカウント設定｜note（ノート） - Google Chrome",
        "current_url": "https://note.com/settings/account"}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    assert desk.begin(record) == EXISTING_NOTE
    inputs = inputs_for(record)
    assert inputs["ウィンドウ"] == "" and inputs["現在URL"] == ""


def manifest_entry(desk):
    path = desk.root / "runs" / "note-resume-manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))["drafts"][KEY]


def test_a_verified_publication_marks_the_draft_published_and_drops_its_resume(tmp_path):
    from r10.publisher.existing_note import runtime_resume

    desk = make_desk(tmp_path, ready=True)
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    assert desk.begin(record) == EXISTING_NOTE
    finished = desk.end(record, SimpleNamespace(status="ok", outputs={"記事のURL": PUBLIC}),
                        EXISTING_NOTE)
    assert finished.status == "succeeded" and finished.public_url == PUBLIC
    entry = manifest_entry(desk)
    assert entry["state"] == "published" and "resume" not in entry
    assert entry["edit_url"] == EDIT and len(entry["expected_sha256"]) == 64
    with pytest.raises(protocol.Refusal) as error:
        runtime_resume(desk.root, REFERENCE, package()["content"]["text"])
    assert error.value.code == "invalid_resume_manifest"
    assert not list((desk.root / "runs").glob("*.tmp"))


def test_an_unverified_publication_leaves_the_resume_record_alone(tmp_path):
    desk = make_desk(tmp_path, ready=True)
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    desk.begin(record)
    other = PUBLIC.replace(KEY, "n3230b3162c76")
    desk.end(record, SimpleNamespace(status="ok", outputs={"記事のURL": other}), EXISTING_NOTE)
    entry = manifest_entry(desk)
    assert entry["state"] == "stopped" and entry["resume"] == RESUME


def test_a_publication_without_a_resume_entry_is_still_a_success(tmp_path):
    from r10.publisher.existing_note import mark_published

    desk = make_desk(tmp_path, ready=True)
    desk.submit(json.dumps(package()).encode())
    record = desk.next()
    desk.begin(record)
    path = desk.root / "runs" / "note-resume-manifest.json"
    path.write_text(json.dumps({"schema_version": "r10.note_resume.v1", "drafts": {}}),
                    encoding="utf-8")
    finished = desk.end(record, SimpleNamespace(status="ok", outputs={"記事のURL": PUBLIC}),
                        EXISTING_NOTE)
    assert finished.status == "succeeded"
    assert json.loads(path.read_text(encoding="utf-8"))["drafts"] == {}
    assert mark_published(tmp_path / "nowhere", REFERENCE) is False


def test_startup_canary_runs_the_unready_procedure_without_a_pin(tmp_path):
    # OpenCEO ADR 0100: Publisher verifies the owner's request; R10 trusts this
    # PC. The explicit startup canary lets the first saved-draft run start.
    from r10.publisher.owner_receipt import startup_canary

    assert startup_canary(["--existing-note-canary"])
    assert startup_canary(["--owner-existing-note-canary"])
    assert not startup_canary([])
    plain = make_desk(tmp_path / "plain")
    assert plain.capabilities()["platforms"]["note"]["existing_draft"]["supported"] is False
    desk = make_desk(tmp_path / "canary")
    desk.existing_note_canary = True
    capability = desk.capabilities()["platforms"]["note"]["existing_draft"]
    assert capability["supported"] and capability["status"] == "owner_canary"
    assert capability["screen_verified"] is False
    assert desk.capabilities()["approval_proof"] == {"schemes": ["none"]}
    assert desk.submit(json.dumps(package()).encode())[0] == 202
    assert desk.begin(desk.next()) == EXISTING_NOTE
    skill = desk.root / "elements" / EXISTING_NOTE.element_file / "element.yaml"
    assert "status: 下書き" in skill.read_text(encoding="utf-8")
