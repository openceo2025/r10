"""P61: persistent X page budget and OpenCEO's account-hold contract."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

PAGE_LIMIT = 5
WORK_ENV = "R10_X_WORK_ID"
ACCOUNT_ENV = "R10_X_ACCOUNT"
HOLD_MARK = "OPENCEO_ACCOUNT_HOLD"
STOP_REASONS = frozenset({"x_page_limit", "x_safety_unavailable", "account_held", "human_check"})
_ACCOUNT = re.compile(r"x[-/]([a-z0-9][a-z0-9._-]*)\Z")
_HOLD_ACCOUNT = re.compile(r"[a-z0-9]+/[a-z0-9][a-z0-9._-]*\Z")
_WORK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}\Z")
X_URL = re.compile(r"(?<![A-Za-z0-9.-])(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com(?:[/?#]|$)", re.I)
# Existing tabs can be read, scrolled and closed without opening a new page.
SAME_PAGE_KEYS = frozenset({
    "ctrl+a", "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+w", "escape", "tab", "shift+tab",
    "backspace", "delete", "left", "right", "up", "down", "home", "end", "pageup", "pagedown",
})
ADDRESS_KEYS = frozenset({"ctrl+l", "alt+d", "f6"})
ACCOUNT_ALIASES = {"x/openceo": "x/openceo2025", "x/nicchi1075920": "x/nicchi",
                   "x/morusuko": "x/morusukochan"}


class SafetyStop(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def account_key(ref: str) -> str:
    name = ref.strip().lower()
    match = _ACCOUNT.fullmatch(name)
    if not match or len(name) > 60:
        raise SafetyStop("x_safety_unavailable", "X の登録参照名を x-名前 の形で指定してください")
    key = f"x/{match[1]}"
    return ACCOUNT_ALIASES.get(key, key)


def company_dir() -> Path:
    data = os.environ.get("OPENCEO_DATA_DIR", "").strip()
    return (Path(data) if data else Path.home() / ".openceo") / "companies" / "default"


def check_hold(directory: Path, account: str) -> None:
    try:
        payload = json.loads((directory / "account-holds.json").read_text(encoding="utf-8"))
        holds = payload["holds"]
        if not isinstance(holds, list):
            raise ValueError("holds must be a list")
        for hold in holds:
            key = hold["account"]
            if (not isinstance(key, str) or len(key) > 60 or not _HOLD_ACCOUNT.fullmatch(key)
                    or not isinstance(hold["reason"], str) or not isinstance(hold["by"], str)):
                raise ValueError("invalid hold")
            datetime.fromisoformat(hold["since"])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise SafetyStop("x_safety_unavailable", "OpenCEO の停止記録を確認できないため停止しました") from exc
    if any(ACCOUNT_ALIASES.get(hold["account"], hold["account"]) == account for hold in holds):
        raise SafetyStop("account_held", f"{account} は OpenCEO で人の確認待ちです")


def hold_line(account: str, reason: str) -> str:
    return HOLD_MARK + " " + json.dumps({"account": account, "reason": reason,
                                         "evidence": "R10 の X 手順"}, ensure_ascii=False)


def human_check(lines: list[str]) -> str:
    text = " ".join(" ".join(lines).casefold().replace("’", "'").split())
    compact = text.replace(" ", "")
    if any(line.strip().casefold() in {"captcha", "recaptcha", "hcaptcha", "qr code", "qrコード"}
           for line in lines) or any(phrase in text for phrase in (
        "account/access", "let's confirm you", "scan code with a phone camera",
        "scan the qr code", "verify you are human", "verify you are a human",
        "i'm not a robot", "i am not a robot", "security verification", "captcha challenge",
        "complete the captcha", "press and hold to confirm",
    )) or any(phrase in compact for phrase in (
        "人間であることを確認", "私はロボットではありません", "セキュリティ検証",
        "cloudflareによる", "cloudfiareによる", "qrコードをスキャン", "qrコードを読み取",
    )):
        return "X の人間確認・セキュリティ検証の画面が出ました"
    if any(phrase in text for phrase in (
        "i/flow/login", "sign in to x", "log in to x", "log in to twitter", "sign in to twitter",
    )) or any(phrase in compact for phrase in ("xにログイン", "twitterにログイン")):
        return "X のログイン画面が出ました"
    return ""


class PageBudget:
    def __init__(self, reference: str, work_id: str | None):
        self.account = account_key(reference)
        self.directory = company_dir()
        self.work_id = work_id or os.environ.get(WORK_ENV, "")
        self.check()
        if not _WORK.fullmatch(self.work_id):
            raise SafetyStop("x_safety_unavailable", f"元の作業 ID を {WORK_ENV} に指定してください")

    def check(self) -> None:
        check_hold(self.directory, self.account)

    def _record(self, *, count: bool = False, check_room: bool = False,
                blocked: bool = False) -> None:
        try:
            with closing(sqlite3.connect(self.directory / "r10-x-pages.sqlite3")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS pages (
                    account TEXT NOT NULL, work TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
                    blocked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (account, work))""")
                key = (self.account, self.work_id)
                db.execute("INSERT OR IGNORE INTO pages (account, work) VALUES (?, ?)", key)
                used, stopped = db.execute("SELECT used, blocked FROM pages WHERE account=? AND work=?",
                                           key).fetchone()
                if blocked:
                    db.execute("UPDATE pages SET blocked=1 WHERE account=? AND work=?", key)
                elif stopped:
                    raise SafetyStop("account_held", "この作業は X の人間確認で停止済みです")
                elif check_room:
                    if used >= PAGE_LIMIT:
                        raise SafetyStop("x_page_limit", "X_PAGE_LIMIT: この作業では5ページを開きました")
                    if count:
                        db.execute("UPDATE pages SET used=used+1 WHERE account=? AND work=?", key)
        except sqlite3.Error as exc:
            raise SafetyStop("x_safety_unavailable", "X のページ上限の記録を更新できません") from exc

    def preflight(self) -> None:
        self.check()
        self._record()

    def reserve(self, *, check_only: bool = False) -> None:
        self.check()
        self._record(count=not check_only, check_room=True)
        self.check()

    def block_work(self) -> None:
        self._record(blocked=True)
