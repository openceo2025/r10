"""Window activation and bounds — the deliberate Win32 exception.

docs/DECISIONS.md D-007: r10 otherwise touches nothing but pixels and input
devices, but once Notes and Excel enter the picture, not knowing which window
is in front turns a misdirected click into a business incident.  The payoff is
that scoping every search to one window's rectangle makes matching both faster
and much less ambiguous.

Under a future camera build this becomes Alt+Tab plus reading the title bar.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from r10.input import _refuse_under_test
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
    process: str = ""  # 実行ファイル名。題名だけでは何のアプリか分からない

    @property
    def region(self) -> Region:
        left, top, right, bottom = self.rect
        return Region(left, top, max(1, right - left), max(1, bottom - top),
                      label=f"window:{self.title}")


def process_of(handle: int) -> str:
    """その窓を出しているプログラムの名前。

    題名だけでは何のアプリか分からないことがある。実測した例では、Codex の
    画面は「ChatGPT」という題名の ChatGPT.exe の窓だった——「Codex」で探しても
    永久に見つからない（docs/DECISIONS.md D-030）。
    """
    if sys.platform != "win32" or not handle:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        import win32process

        pid = win32process.GetWindowThreadProcessId(handle)[1]
        kernel = ctypes.windll.kernel32
        opened = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFO
        if not opened:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(260)
            size = wintypes.DWORD(260)
            if not kernel.QueryFullProcessImageNameW(opened, 0, buffer,
                                                     ctypes.byref(size)):
                return ""
            return buffer.value.replace("/", "\\").split("\\")[-1]
        finally:
            kernel.CloseHandle(opened)
    except Exception:
        return ""


def ours(handle: int) -> bool:
    """その窓が**この r10 のプロセス**のものか（管理画面・問いの窓・丸）。"""
    if sys.platform != "win32" or not handle:
        return False
    try:
        import os

        import win32process

        return win32process.GetWindowThreadProcessId(handle)[1] == os.getpid()
    except Exception:
        return False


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
        found.append(WindowInfo(handle, title, rect, process_of(handle)))

    win32gui.EnumWindows(visit, None)
    return found


def match_windows(title: str,
                  windows: list[WindowInfo] | None = None) -> list[WindowInfo]:
    """``title`` に合う窓を**全部**返す。1 つに決めるのは :func:`pick`。"""
    candidates = windows if windows is not None else list_windows()
    needle = normalize(title)
    scored: list[tuple[float, WindowInfo]] = []
    for window in candidates:
        score = contains_similarity(normalize(window.title), needle)
        if window.process and needle.casefold() in window.process.casefold():
            score = max(score, 1.0)
        if score >= MATCH_FLOOR:
            scored.append((score, window))
    if not scored:
        return []
    top = max(score for score, _ in scored)
    # 最高点に並んだものだけを候補とする。半端に似ただけのものを混ぜると
    # 「別のアプリが混ざっています」が出っぱなしになる。
    return [w for score, w in scored if score >= top - 0.001]


def find_window(title: str, windows: list[WindowInfo] | None = None) -> WindowInfo | None:
    """Best window whose title contains ``title``.

    Titles carry suffixes nobody wants to type (``勤務表 - socia とプロファイル 1
    - Microsoft\u200b Edge``), so this is a substring-tolerant fuzzy match, the same
    one used for on-screen text.
    """
    candidates = windows if windows is not None else list_windows()
    needle = normalize(title)
    best: tuple[float, WindowInfo] | None = None
    for window in candidates:
        # 題名でもプロセス名でも掴める。題名が何のアプリか表していないことが
        # あるので（「ChatGPT」という題名の Codex 画面）、逃げ道を用意する。
        #
        # ただしプロセス名は**あいまい照合しない**。ファイル名は似た綴りが
        # 多く（codex.exe と explorer.exe が閾値を超えた）、間違った窓を
        # 前面に出すのは押し間違いより悪い。部分一致だけを許す。
        score = contains_similarity(normalize(window.title), needle)
        if window.process and needle.casefold() in window.process.casefold():
            score = max(score, 1.0)
        if score >= MATCH_FLOOR and (best is None or score > best[0]):
            best = (score, window)
    return best[1] if best else None


def render_windows(limit: int = 16) -> str:
    """いま開いている窓の一覧を、そのまま貼れる文にする。

    これが無いと `window:` に何を書けばいいか分からない。人はウィンドウの
    正確なタイトルを知らないし、画面のどこにも書いていないことも多い
    （docs/DECISIONS.md D-028）。分からないから、タスクバーのアイコンを
    画像でクリックして前面化しようとする——それが二重に見つかって止まった、
    というのが実際に起きたこと。

    大きい順に並べる。ただし**小さい＝狙いではない、ではない**。この一覧を
    取るのは r10 を見ている時点なので、自動化したいアプリはたいてい最小化
    されている。それが普通の状態（docs/DECISIONS.md D-031）。
    """
    found = sorted(list_windows(), key=lambda w: -(w.rect[2] - w.rect[0])
                   * (w.rect[3] - w.rect[1]))
    if not found:
        return "# 開いているウィンドウ: （取れませんでした）"
    lines = [
        "# いま開いているウィンドウ（window: に書ける名前）",
        "# 「いまは前に出ていない」は**候補から外す理由になりません**。",
        "# この一覧を取った時点で人は r10 を見ているので、自動化したいアプリは",
        "# たいてい引っ込んでいます。window: は引っ込んだ窓も前に出せます。",
    ]
    for info in found[:limit]:
        left, top, right, bottom = info.rect
        size = f"{right - left}x{bottom - top}"
        note = "  （いまは前に出ていない）" if (right - left) < 300 else ""
        who = f"  [{info.process}]" if info.process else ""
        lines.append(f"#   「{info.title}」{who}  {size}{note}")
    return "\n".join(lines)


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
    _refuse_under_test()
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


def launch(target: str):
    """呼び名・パス・URL のいずれかで起動する。何を起動したかを返す。

    フルパスを人に書かせない（docs/DECISIONS.md D-034）。見つからなければ
    **近い候補を並べて止める**——「見つかりません」だけで終わらせない。
    """
    from r10 import apps

    app = apps.resolve(target)
    if app is None:
        near = apps.candidates(target)
        hint = ("  近いもの: " + "、".join(near) if near
                else "  インストール済みアプリにもスタートメニューにも"
                     "見当たりません")
        raise WindowError(
            f"「{target}」を起動できません（見つかりません）\n" + hint
            + "\n  すでに開いているなら launch をやめて window だけにしてください")
    apps.start(app)
    return app


def pick(matches: list[WindowInfo]) -> tuple[WindowInfo | None, str]:
    """候補の中から 1 つ選ぶ。選べないときは理由を返す。

    **別のアプリが混ざっていたら選ばない。** 間違った窓を前面に出して打ち続ける
    のは、押し間違いより悪い。同じアプリの窓が複数（Chrome を 5 枚など）なのは
    日常なので、そこは大きい方・引っ込んでいない方を選び、**選んだことを言う**
    （docs/DECISIONS.md D-034）。
    """
    if not matches:
        return None, "候補がありません"
    processes = {m.process for m in matches if m.process}
    if len(processes) > 1:
        names = "、".join(f"「{m.title}」[{m.process}]" for m in matches[:6])
        return None, ("別のアプリの窓が混ざっています: " + names
                      + "\n  もっと具体的な題名にするか、実行ファイル名で"
                        "指定してください")

    def rank(info: WindowInfo) -> tuple[int, int]:
        left, top, right, bottom = info.rect
        width, height = right - left, bottom - top
        return (1 if width >= 300 else 0, width * height)

    best = max(matches, key=rank)
    if len(matches) == 1:
        return best, ""
    return best, f"{len(matches)} 個のうち「{best.title}」を選びました"
