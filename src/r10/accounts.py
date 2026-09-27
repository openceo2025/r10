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


def described_path() -> str:
    """登録簿をどこに見に行くか、人に見せる形で。

    「登録されていません」と言うときは、**どこを見てそう言ったのか**を必ず
    添える。登録してあるのに見つからないとき（環境変数 R10_ACCOUNTS が
    別のファイルを指している、など）に、その場で原因が分かる（D-067）。
    """
    where = str(path())
    if os.environ.get("R10_ACCOUNTS"):
        return f"{where}（環境変数 R10_ACCOUNTS で指定されています）"
    return where


def missing_message(platform: str) -> str:
    """そのサービスのアカウントが 1 つも無いときの、人に見せる 1 文。"""
    return (f"{platform} のアカウントが 1 つも登録されていません（見た場所: "
            f"{described_path()}）。「つなぎ先」タブで登録してください")


def _key(text: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFKC", text or "").lower().replace("@", "").replace(
        " ", "").replace("　", "")


def pick(candidates: list[Account], words: str) -> Account | None:
    """人が書いた（言った）言葉から、候補のアカウントを 1 つ選ぶ。決まらなければ None。

    ref・呼び名・@ID・選択肢の 1 行のどれかと**同じ**なら、それ。無ければ、言葉の
    中に呼び名か @ID が入っているもののうち、**いちばん長く当たったもの**
    （「moru_novel で」は moru ではなく moru_novel）。同じ長さで 2 つ当たれば
    決めない。
    """
    key = _key(words)
    if not key:
        return None
    same = [a for a in candidates
            if key in {_key(a.ref), _key(a.label), _key(a.handle), _key(a.choice)} - {""}]
    if len(same) == 1:
        return same[0]
    hits: list[tuple[int, Account]] = []
    for account in candidates:
        names = [n for n in (_key(account.handle), _key(account.label)) if n and n in key]
        if names:
            hits.append((max(len(n) for n in names), account))
    if not hits:
        return None
    longest = max(length for length, _ in hits)
    best = [account for length, account in hits if length == longest]
    return best[0] if len(best) == 1 else None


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


class WindowMixUp(AccountError):
    """開いたのと同時にほかの窓も変わり、どれが開いた窓か決められない。"""


def browser_windows() -> dict[int, str]:
    """いま開いている Chrome の窓（ハンドル → 題名）。"""
    from r10 import window as win

    return {w.handle: w.title for w in win.list_windows()
            if "chrome" in (w.process or "").lower()}


def open_window(account: Account, url: str, *, hint: str = "", timeout: float = 15.0,
                clock=None, sleep=None):
    """そのアカウントのプロファイルで ``url`` を新しいタブに開き、**その窓**を返す。

    どの窓が開いたかは、**題名が変わった窓**で見分ける（D-063）。実測: Chrome は
    そのプロファイルの窓に新しいタブを足すが、窓を前面には出さない（Windows が、
    裏のプロセスが前面を奪うのを止める）。4 つのプロファイルがどれも X を開いて
    いると、題名で探せばどれでも当たる。タブの題名は一瞬「x.com/compose/post」に
    なり、読み込み後に元の「Home / X」へ戻ることもあるので、0.1 秒ごとに見て
    **最初に変わった窓**を掴む。同時に 2 つ変わったら決めずに止める。
    """
    import time

    from r10 import window as win

    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    before = browser_windows()
    open_url(account, url)
    deadline = clock() + timeout
    while clock() < deadline:
        now = browser_windows()
        changed = [handle for handle, title in now.items()
                   if before.get(handle) != title and (not hint or hint in title or "/" in title)]
        if len(changed) > 1:
            raise WindowMixUp("開いたのと同時に、ほかの Chrome の窓も変わりました。"
                              "どれが開いた窓か決められないので止めます")
        if changed:
            found = next((w for w in win.list_windows() if w.handle == changed[0]), None)
            if found is not None:
                return found
        sleep(0.1)
    raise AccountError(f"{account.choice} の Chrome に新しいタブが開きませんでした（{url}）\n"
                       "  対処: そのプロファイルでログインしているか、Chrome が開けるかを"
                       "確かめてください")


def read_handles(profile: str, *, url: str = "https://x.com/home",
                 wait: float = 6.0) -> list[str]:
    """そのプロファイルで X を開き、**左下に出ている @ID** を読む。開いたタブは閉じる。

    登録のときに、人が @ID を打ち間違えないように使う（「つなぎ先」タブ）。
    返すのは読めた @ID（OCR のまま）。読めなければ空。
    """
    import time

    from r10 import ocr as ocr_module
    from r10 import window as win
    from r10.engine import handles_in
    from r10.screen import capture

    probe = Account(ref="probe", platform="x", label="確かめ", profile=profile)
    info = win.activate(open_window(probe, url, hint="X"))
    time.sleep(wait)
    if win.foreground_handle() != info.handle:
        return []
    frame = capture(info.region)
    try:
        engine = ocr_module.select("windows")
    except ocr_module.OcrUnavailable:
        engine = ocr_module.select(None)
    boxes = [b.shifted(*frame.origin) for b in engine.read(frame.image)]
    seen = handles_in(boxes, info.region, "left_bottom")
    if win.foreground_handle() == info.handle:
        import pyautogui

        pyautogui.hotkey("ctrl", "w")  # 開いたタブだけ閉じる
    return seen
