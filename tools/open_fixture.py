"""Put the practice system into a known state so a run can be repeated.

Closes any socia window, opens a fresh one at a chosen page with a session
already established, and sets the browser zoom.

The zoom is not cosmetic.  Windows OCR needs roughly 20px glyphs; the fixture
renders at 12px like the system it imitates, and at 100% the engine silently
drops button labels while still reading the tables — the worst kind of failure,
because it looks like it is working.  See docs/DECISIONS.md D-011.

    python tools/open_fixture.py --page menu.html --zoom 5
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
TITLES = ("勤務表 - socia", "メニュー - socia", "ログイン - socia", "有給申請 - socia")


def close_existing() -> int:
    import win32con
    import win32gui

    from r10 import window as win

    closed = 0
    for info in win.list_windows():
        if info.title in TITLES:
            win32gui.PostMessage(info.handle, win32con.WM_CLOSE, 0, 0)
            closed += 1
    if closed:
        time.sleep(1.5)
    return closed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", default="menu.html")
    parser.add_argument("--base", default="http://127.0.0.1:8010")
    parser.add_argument("--zoom", type=int, default=5, help="Ctrl+ presses (5 ≈ 200%%)")
    parser.add_argument("--size", default="1500,1000")
    args = parser.parse_args()

    import pyautogui

    from r10 import window as win

    close_existing()

    exe = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None)
    if exe is None:
        print("Microsoft Edge が見つかりません")
        return 1

    url = f"{args.base}/login.html?auto=1&next={args.page}"
    subprocess.Popen(
        [exe, f"--app={url}", f"--window-size={args.size}", "--window-position=60,40"]
    )

    info = None
    for _ in range(30):
        time.sleep(0.5)
        info = win.find_window("socia")
        if info is not None:
            break
    if info is None:
        print("socia のウィンドウが開きませんでした")
        return 1

    # 前面化に失敗したままキーを押すと、それは別のアプリに飛ぶ。
    # activate は前に出たことを確かめてから返す（出なければ例外）。
    info = win.activate(info)
    time.sleep(0.5)
    if win.foreground_handle() != info.handle:
        print("前面にできませんでした。キー操作は行いません。")
        return 1
    # The first paint of an --app window after a redirect is sometimes blank;
    # a reload settles it.
    pyautogui.press("f5")
    time.sleep(2.0)
    # Edge remembers zoom per origin, so presses accumulate across runs unless
    # the level is reset first.  Ctrl+0 then N presses is reproducible;
    # 5 presses is 100 -> 110 -> 125 -> 150 -> 175 -> 200%.
    pyautogui.hotkey("ctrl", "0")
    time.sleep(0.4)
    for _ in range(args.zoom):
        pyautogui.hotkey("ctrl", "+")
        time.sleep(0.25)
    time.sleep(1.0)

    info = win.find_window("socia")
    print(f"ready: 「{info.title}」 {info.rect}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
