"""インストールされているアプリを、**人が知っている名前**で引く。

`launch:` にフルパスを書かせる設計は、実機で破綻した。Codex は exe も PATH も
スタートメニューのショートカットも持たないパッケージアプリで、起動するには
`OpenAI.Codex_2p2nqsd0c76g0!App` という文字列が要る。それを人に書かせるのは
無理だし、ChatGPT にも書けない（docs/DECISIONS.md D-034）。

人が知っているのは「Codex」という呼び名だけ。だから**呼び名から引く**。

探す順に意味がある。上ほど確実で、下ほど当てにいく。

1. URL           → 既定のブラウザ
2. 実在するパス   → そのまま
3. PATH 上のコマンド
4. スタートメニューのショートカット（`.lnk`）
5. インストール済みアプリの一覧（`Get-StartApps`）

5 が効くのが今回の要点。**表示名が「ChatGPT」でも、パッケージ名に Codex が
入っているので「Codex」で引ける。** 人の呼び名の方が、画面に出ている名前より
正しいことがある。
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

SHORTCUT_ROOTS = (
    r"%APPDATA%\Microsoft\Windows\Start Menu\Programs",
    r"%ProgramData%\Microsoft\Windows\Start Menu\Programs",
)
URL_PREFIXES = ("http://", "https://", "file://")
LIST_TIMEOUT = 15  # PowerShell の起動込み


@dataclass(frozen=True)
class AppTarget:
    """起動できるもの 1 つ。``label`` は人に見せる名前。"""

    label: str
    kind: str  # "url" | "file" | "appid"
    target: str

    def describe(self) -> str:
        if self.kind == "appid":
            return f"{self.label}（インストール済みアプリ）"
        if self.kind == "url":
            return self.label
        return f"{self.label}  {self.target}"


_installed: list[tuple[str, str]] | None = None


def installed_apps(refresh: bool = False) -> list[tuple[str, str]]:
    """``(表示名, AppID)`` の一覧。PowerShell が要るので 1 度だけ引く。"""
    global _installed
    if _installed is not None and not refresh:
        return _installed
    _installed = []
    if sys.platform != "win32":
        return _installed
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-StartApps | ForEach-Object { $_.Name + '\t' + $_.AppID }"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=LIST_TIMEOUT,
        )
    except Exception:
        return _installed
    for line in done.stdout.splitlines():
        name, _, app_id = line.partition("\t")
        if name.strip() and app_id.strip():
            _installed.append((name.strip(), app_id.strip()))
    return _installed


def shortcuts() -> list[tuple[str, Path]]:
    """スタートメニューにある ``(名前, .lnk のパス)``。"""
    found: list[tuple[str, Path]] = []
    if sys.platform != "win32":
        return found
    for root in SHORTCUT_ROOTS:
        base = Path(os.path.expandvars(root))
        if not base.is_dir():
            continue
        try:
            for path in base.rglob("*.lnk"):
                found.append((path.stem, path))
        except OSError:
            continue
    return found


def _hit(needle: str, hay: str) -> bool:
    return needle.casefold() in hay.casefold()


def resolve(name: str) -> AppTarget | None:
    """呼び名から起動できるものを 1 つ選ぶ。見つからなければ None。"""
    name = str(name).strip()
    if not name:
        return None
    if name.startswith(URL_PREFIXES):
        return AppTarget(name, "url", name)

    direct = Path(name)
    if direct.exists():
        return AppTarget(direct.name, "file", str(direct))

    import shutil

    found = shutil.which(name)
    if found:
        return AppTarget(name, "file", found)

    for label, path in shortcuts():
        if _hit(name, label):
            return AppTarget(label, "file", str(path))

    # 表示名でも、パッケージ名でも引ける。「Codex」で「ChatGPT」が出るのは
    # AppID が OpenAI.Codex_... だから——人の呼び名の方が正しいことがある。
    for label, app_id in installed_apps():
        if _hit(name, label) or _hit(name, app_id):
            return AppTarget(label, "appid", app_id)
    return None


def candidates(name: str, limit: int = 8) -> list[str]:
    """近いものを並べる。見つからなかったときに人へ返すため。"""
    name = str(name).strip()
    out: list[str] = []
    parts = [p for p in name.replace("-", " ").replace("_", " ").split() if p]
    for label, app_id in installed_apps():
        if any(_hit(p, label) or _hit(p, app_id) for p in parts or [name]):
            out.append(label)
    for label, _ in shortcuts():
        if any(_hit(p, label) for p in parts or [name]):
            out.append(label)
    seen: list[str] = []
    for item in out:
        if item not in seen:
            seen.append(item)
    return seen[:limit]


def start(app: AppTarget) -> None:
    """実際に起動する。**投げっぱなしにしない**（D-030）。"""
    if app.kind == "url":
        import webbrowser

        webbrowser.open(app.target)
        return
    if app.kind == "appid":
        # パッケージアプリは explorer 経由でしか開けない
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.target}"])
        return
    if app.target.lower().endswith(".lnk"):
        os.startfile(app.target)  # noqa: S606 - ショートカットは Windows に任せる
        return
    subprocess.Popen(app.target, shell=True)
