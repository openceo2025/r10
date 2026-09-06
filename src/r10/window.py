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


def activate(window: WindowInfo, *, settle: float = 0.25) -> WindowInfo:
    """Bring a window to the front and return where it actually ended up.

    The rectangle has to be re-read afterwards.  A minimised window reports
    itself at (-32000, -32000) — Windows parks them off-screen — so capturing
    with the rectangle we matched on would grab whatever happens to be drawn
    at that corner of the desktop instead of the window we just restored.
    """
    if sys.platform != "win32":  # pragma: no cover - windows only
        raise WindowError("ウィンドウ操作は Windows でのみ使えます")
    import win32con
    import win32gui

    handle = window.handle
    try:
        if win32gui.IsIconic(handle):
            win32gui.ShowWindow(handle, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(handle)
    except Exception as exc:
        # Windows refuses SetForegroundWindow from a process that does not own
        # the current foreground window.  Nudging with a key press releases the
        # lock in the common case; if it still fails the caller is told plainly
        # rather than the run continuing against the wrong window.
        try:
            import pyautogui

            pyautogui.press("alt")
            win32gui.SetForegroundWindow(handle)
        except Exception:
            raise WindowError(
                f"ウィンドウ「{window.title}」を前面にできません: {exc}"
            ) from exc
    time.sleep(settle)
    try:
        return WindowInfo(handle, win32gui.GetWindowText(handle),
                          win32gui.GetWindowRect(handle))
    except Exception:
        return window


def launch(target: str) -> None:
    """Open a URL with the default browser, or run a command."""
    if target.startswith(("http://", "https://", "file://")):
        import webbrowser

        webbrowser.open(target)
        return
    subprocess.Popen(target, shell=True)
