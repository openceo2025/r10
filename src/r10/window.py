"""Window activation and bounds — the deliberate Win32 exception.

docs/DECISIONS.md D-007: r10 otherwise touches nothing but pixels and input
devices, but once Notes and Excel enter the picture, not knowing which window
is in front turns a misdirected click into a business incident.  The payoff is
that scoping every search to one window's rectangle makes matching both faster
and much less ambiguous.

Under a future camera build this becomes Alt+Tab plus reading the title bar.
"""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass

from r10.matching import contains_similarity
from r10.normalize import normalize
from r10.types import Region

MATCH_FLOOR = 0.6


class WindowError(RuntimeError):
    """No window matched, or it could not be brought to the front."""


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    title: str
    rect: tuple[int, int, int, int]

    @property
    def region(self) -> Region:
        left, top, right, bottom = self.rect
        return Region(left, top, max(1, right - left), max(1, bottom - top),
                      label=f"window:{self.title}")


def list_windows() -> list[WindowInfo]:
    """Every visible, titled top-level window."""
    if sys.platform != "win32":
        return []
    import win32gui

    found: list[WindowInfo] = []

    def visit(handle: int, _: object) -> None:
        if not win32gui.IsWindowVisible(handle):
            return
        title = win32gui.GetWindowText(handle)
        if not title.strip():
            return
        try:
            rect = win32gui.GetWindowRect(handle)
        except Exception:
            return
        if rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0:
            return
        found.append(WindowInfo(handle, title, rect))

    win32gui.EnumWindows(visit, None)
    return found


def find_window(title: str, windows: list[WindowInfo] | None = None) -> WindowInfo | None:
    """Best window whose title contains ``title``.

    Titles carry suffixes nobody wants to type (``勤務表 - socia とプロファイル 1
    - Microsoft​ Edge``), so this is a substring-tolerant fuzzy match, the same
    one used for on-screen text.
    """
    candidates = windows if windows is not None else list_windows()
    needle = normalize(title)
    best: tuple[float, WindowInfo] | None = None
    for window in candidates:
        score = contains_similarity(normalize(window.title), needle)
        if score >= MATCH_FLOOR and (best is None or score > best[0]):
            best = (score, window)
    return best[1] if best else None


def foreground_handle() -> int:
    """いま前面にあるウィンドウ。入力を出す前の確認に使う。"""
    if sys.platform != "win32":
        return 0
    try:
        import win32gui

        return win32gui.GetForegroundWindow()
    except Exception:
        return 0


def title_of(handle: int) -> str:
    if sys.platform != "win32" or not handle:
        return ""
    try:
        import win32gui

        return win32gui.GetWindowText(handle)
    except Exception:
        return ""


def _bring_to_front(handle: int) -> bool:
    """SetForegroundWindow を通す。Windows はこれを素直にはやらせてくれない。

    前面のウィンドウを持っていないプロセスからの奪取は既定で拒否される
    （フォアグラウンドロック）。実運用では r10 は常に他人のウィンドウを前に
    出したいので、順に強い手を試して、**最後に実際に前へ出たかを確かめる**。
    戻り値を信じないのは、成功を返しておいて前に出ていないことがあるため。
    """
    import win32api
    import win32con
    import win32gui
    import win32process

    if win32gui.IsIconic(handle):
        win32gui.ShowWindow(handle, win32con.SW_RESTORE)

    def landed() -> bool:
        return win32gui.GetForegroundWindow() == handle

    try:
        win32gui.SetForegroundWindow(handle)
    except Exception:
        pass
    if landed():
        return True

    # 前面のウィンドウのスレッドに入力状態を繋ぐと、奪取が許される
    current = win32api.GetCurrentThreadId()
    foreground = win32gui.GetForegroundWindow()
    threads = set()
    for window in (foreground, handle):
        if window:
            try:
                threads.add(win32process.GetWindowThreadProcessId(window)[0])
            except Exception:
                pass
    threads.discard(current)
    threads.discard(0)

    attached = []
    for thread in threads:
        try:
            win32process.AttachThreadInput(current, thread, True)
            attached.append(thread)
        except Exception:
            pass
    try:
        win32gui.BringWindowToTop(handle)
        win32gui.SetForegroundWindow(handle)
    except Exception:
        pass
    finally:
        for thread in attached:
            try:
                win32process.AttachThreadInput(current, thread, False)
            except Exception:
                pass
    if landed():
        return True

    # 最後の手。一瞬だけ最前面に固定してから戻す
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
    try:
        win32gui.SetWindowPos(handle, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetWindowPos(handle, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
        win32gui.SetForegroundWindow(handle)
    except Exception:
        pass
    return landed()


def activate(window: WindowInfo, *, settle: float = 0.25) -> WindowInfo:
    """ウィンドウを前面にして、実際にどこに出たかを返す。

    矩形は後から読み直す。最小化されたウィンドウは (-32000, -32000) を報告
    するので、掴んだときの矩形で撮ると、復元した窓ではなく画面の隅にある別の
    ものを撮ってしまう。
    """
    if sys.platform != "win32":  # pragma: no cover - windows only
        raise WindowError("ウィンドウ操作は Windows でのみ使えます")
    import win32gui

    if not _bring_to_front(window.handle):
        raise WindowError(
            f"ウィンドウ「{window.title}」を前面にできません。\n"
            "  他のウィンドウが前面を握っています。一度そのウィンドウを"
            "クリックしてから、もう一度実行してください")
    time.sleep(settle)
    try:
        return WindowInfo(window.handle, win32gui.GetWindowText(window.handle),
                          win32gui.GetWindowRect(window.handle))
    except Exception:
        return window


def launch(target: str) -> None:
    """Open a URL with the default browser, or run a command."""
    if target.startswith(("http://", "https://", "file://")):
        import webbrowser

        webbrowser.open(target)
        return
    subprocess.Popen(target, shell=True)
