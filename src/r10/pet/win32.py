"""Windows の窓の扱い — 撮られない・押されても通す・1 つしか開かない。

ペットと吹き出しは、**r10 が撮る画面に映ってはいけない**。映るとモデルが
吹き出しの文字を画面の一部として読んでしまう。以前は撮る前に窓を引っ込め、
撮ったら戻していた（丸が点滅して見えた）。Windows 10 2004 以降は窓ごとに
「撮られない」を付けられる（``WDA_EXCLUDEFROMCAPTURE``）ので、それを使う。
付けられなかったときだけ、引っ込める道に戻る。
"""

from __future__ import annotations

import ctypes
import sys

WDA_EXCLUDEFROMCAPTURE = 0x11
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

_mutex = None


def hwnd_of(window) -> int:
    """Tk の窓の、Windows の窓番号（枠の外側）。"""
    window.update_idletasks()
    inner = window.winfo_id()
    if sys.platform != "win32":
        return inner
    parent = ctypes.windll.user32.GetParent(inner)
    return parent or inner


def exclude_from_capture(window) -> bool:
    """撮られない窓にする。できなければ False（呼んだ側が引っ込める）。"""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(
            hwnd_of(window), WDA_EXCLUDEFROMCAPTURE))
    except Exception:  # noqa: BLE001
        return False


def _style(window, add: int) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    hwnd = hwnd_of(window)
    get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    put(hwnd, GWL_EXSTYLE, get(hwnd, GWL_EXSTYLE) | add)


def click_through(window) -> None:
    """押されても下へ通す（押す場所の印に使う。印がクリックを奪わないように）。"""
    _style(window, WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)


def no_taskbar(window) -> None:
    """タスクバーに出さない・前に出ても入力の行き先を奪わない。"""
    _style(window, WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)


def can_type(window, on: bool) -> None:
    """吹き出しに打てるようにする／戻す。

    ふだんの吹き出しは入力の行き先を奪わない（``WS_EX_NOACTIVATE``）。奪うと、
    R10 が打つ文字が吹き出しに入ってしまう。人に答えてもらうときだけ外す。
    """
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    hwnd = hwnd_of(window)
    get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    style = get(hwnd, GWL_EXSTYLE) | WS_EX_TOOLWINDOW
    put(hwnd, GWL_EXSTYLE, (style & ~WS_EX_NOACTIVATE) if on else (style | WS_EX_NOACTIVATE))


def work_area() -> tuple[int, int, int, int]:
    """主モニタの、タスクバーを除いた四角（左, 上, 右, 下）。"""
    if sys.platform != "win32":
        return 0, 0, 1920, 1040
    from ctypes import wintypes

    rect = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


def single_instance(name: str = "r10-pet") -> bool:
    """もう 1 つ動いていれば False。"""
    global _mutex
    if sys.platform != "win32":
        return True
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def cursor() -> tuple[int, int]:
    if sys.platform != "win32":
        return 0, 0
    from ctypes import wintypes

    point = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def foreground() -> int:
    """いま入力の行き先になっている窓。"""
    if sys.platform != "win32":
        return 0
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def bring(hwnd: int) -> None:
    """``hwnd`` を前に戻す（人が吹き出しに打ったあと、元の窓へ入力を返す）。"""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass


def virtual_screen() -> tuple[int, int, int, int]:
    """全部のモニタを合わせた四角（左, 上, 右, 下）。ペットを見失わない範囲。"""
    if sys.platform != "win32":
        return 0, 0, 1920, 1080
    metric = ctypes.windll.user32.GetSystemMetrics
    left, top = metric(76), metric(77)  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN
    return left, top, left + metric(78), top + metric(79)  # SM_CXVIRTUALSCREEN, ...
