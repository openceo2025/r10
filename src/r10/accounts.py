"""つなぎ先 — どのアカウントを、どのブラウザのどのプロファイルで使うか。

X に投稿するとき、いちばん怖いのは**違うアカウントで投稿する**ことだ。
運用しているアカウントは 4〜5 個あり、それぞれが別の Chrome プロファイルで
開いている。r10 が画面から「どれがどれか」を推し量るのは危ないので、**人が
一度だけ登録し、以後はそれしか使わない**（D-063）。

    ref       不透明な ID。Publisher の account_ref と完全一致で照合する
    platform  x / youtube / tiktok / note
    label     人が呼ぶ名前（「会社の公式」）。声で選ぶときの選択肢になる
    handle    @ の後ろ。投稿前に画面で照合する
    profile   Chrome のプロファイルのフォルダ名（"Default"、"Profile 3"）

**資格情報は持たない。** パスワードも Cookie も token もここには無い。ログイン
はそのプロファイルで人が済ませておき、r10 はそのプロファイルで**普通に画面を
開く**だけ（D-063）。

置き場所は PC ごと（``%LOCALAPPDATA%\\r10\\accounts.json``）。Chrome の
プロファイルは PC ごとに違うので、zip で運ぶものに入れない。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PLATFORMS = ("x", "youtube", "tiktok", "note")
BROWSERS = ("chrome",)
REF = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")


class AccountError(ValueError):
    """登録できない・見つからない。理由は人にそのまま出す。"""


@dataclass
class Account:
    ref: str
    platform: str
    label: str
    handle: str = ""
    browser: str = "chrome"
    profile: str = ""
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def choice(self) -> str:
        """声や窓で選ぶときの 1 行。"""
        handle = f"（@{self.handle}）" if self.handle else ""
        return f"{self.label}{handle}"

    def as_read(self) -> dict[str, str]:
        """手順の中で ``${read.アカウント.handle}`` と書けるようにする形。"""
        return {"ref": self.ref, "platform": self.platform, "label": self.label,
                "handle": self.handle, "profile": self.profile}

    def problems(self) -> list[str]:
        out = []
        if not REF.match(self.ref or ""):
            out.append("ref は英数字と . _ : - だけ（80 文字まで）にしてください")
        if self.platform not in PLATFORMS:
            out.append(f"platform は {' / '.join(PLATFORMS)} のどれかです")
        if not self.label.strip():
            out.append("label（人が呼ぶ名前）がありません")
        if self.handle.startswith("@"):
            out.append("handle には @ を付けないでください")
        if self.browser not in BROWSERS:
            out.append(f"browser は {' / '.join(BROWSERS)} のどれかです")
        if not self.profile.strip():
            out.append("profile（Chrome のプロファイルのフォルダ名）がありません")
        return out


def path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".config")
    return Path(os.environ.get("R10_ACCOUNTS") or Path(base) / "r10" / "accounts.json")


def load(where: Path | None = None) -> list[Account]:
    where = where or path()
    try:
        raw = json.loads(Path(where).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = raw.get("accounts") if isinstance(raw, dict) else raw
    out: list[Account] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        known = {k: item[k] for k in Account.__dataclass_fields__ if k in item}
        try:
            out.append(Account(**known))
        except TypeError:
            continue
    return out


def save(accounts: list[Account], where: Path | None = None) -> Path:
    where = Path(where or path())
    where.parent.mkdir(parents=True, exist_ok=True)
    body = {"accounts": [asdict(a) for a in accounts]}
    where.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    return where


def get(ref: str, where: Path | None = None) -> Account | None:
    """ref の**完全一致**だけ。ハンドルや名前から推し量らない（D-063）。"""
    for account in load(where):
        if account.ref == ref:
            return account
    return None


def for_platform(platform: str, where: Path | None = None) -> list[Account]:
    return [a for a in load(where) if a.platform == platform]


def find(text: str, platform: str = "", where: Path | None = None) -> Account | None:
    """人が選んだ 1 行（``choice``）か ref から引く。どちらも完全一致。"""
    for account in load(where):
        if platform and account.platform != platform:
            continue
        if text in (account.ref, account.choice):
            return account
    return None


def add(account: Account, where: Path | None = None) -> Account:
    problems = account.problems()
    if problems:
        raise AccountError("\n".join(problems))
    accounts = [a for a in load(where) if a.ref != account.ref]
    accounts.append(account)
    save(accounts, where)
    return account


def remove(ref: str, where: Path | None = None) -> bool:
    accounts = load(where)
    kept = [a for a in accounts if a.ref != ref]
    if len(kept) == len(accounts):
        return False
    save(kept, where)
    return True


# ---------------------------------------------------------------------------
# Chrome
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChromeProfile:
    folder: str  # "Default"、"Profile 3"
    name: str  # Chrome に付けた名前
    email: str = ""  # ログインしている Google アカウント（あれば）

    @property
    def choice(self) -> str:
        email = f"・{self.email}" if self.email else ""
        return f"{self.name}（{self.folder}{email}）"


def chrome_data() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "Google" / "Chrome" / "User Data"


def chrome_profiles(data: Path | None = None) -> list[ChromeProfile]:
    """この PC の Chrome のプロファイル。``Local State`` の名前だけを読む。

    Cookie やログイン情報のファイルには触れない。読むのは、Chrome の
    プロファイル選択画面に出ているのと同じ「名前」と「フォルダ名」だけ。
    """
    state = (data or chrome_data()) / "Local State"
    try:
        raw = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    cache = ((raw.get("profile") or {}).get("info_cache") or {}) if isinstance(raw, dict) else {}
    out = [ChromeProfile(folder, str(info.get("name") or folder),
                         str(info.get("user_name") or ""))
           for folder, info in cache.items() if isinstance(info, dict)]
    return sorted(out, key=lambda p: (p.folder != "Default", p.folder))


def chrome_exe() -> Path | None:
    candidates = [os.environ.get("R10_CHROME", "")]
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("LOCALAPPDATA")):
        if base:
            candidates.append(str(Path(base) / "Google" / "Chrome" / "Application"
                                  / "chrome.exe"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def open_url(account: Account, url: str) -> list[str]:
    """そのアカウントのプロファイルで、``url`` を**新しいタブ**に開く。

    Chrome は、そのプロファイルの窓がもう開いていればそこに新しいタブを足し、
    その窓を前面に出す。**既にあるタブには触らない**——人が開いたままの
    ほかのタブ（別の人のプロフィール、書きかけの投稿）を踏まない（D-063）。
    """
    if account.browser != "chrome":
        raise AccountError(f"{account.browser} にはまだ対応していません")
    exe = chrome_exe()
    if exe is None:
        raise AccountError("Chrome が見つかりません（R10_CHROME に chrome.exe の場所を"
                           "入れてください）")
    if not url.startswith("https://"):
        raise AccountError(f"https:// で始まる URL だけを開きます: {url}")
    command = [str(exe), f"--profile-directory={account.profile}", url]
    subprocess.Popen(command, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return command
