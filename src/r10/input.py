"""Mouse and keyboard — the second of the two files that know about hardware.

When r10 becomes a device, this file is replaced by a USB or Bluetooth HID
gadget and the scenarios do not change (docs/DECISIONS.md D-003).
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable

from r10.screen import ensure_dpi_aware


class InputError(RuntimeError):
    """An action could not be performed as written."""


ALLOW_ENV = "R10_ALLOW_INPUT"


def _refuse_under_test() -> None:
    """テスト中は、本物のマウスとキーボードに絶対に届かせない。

    これは用心ではなく、実際に起きた事故への対処。``pytest`` を回すたびに
    ``test_a_whole_scenario_runs`` が画面左上を本当にクリックし、``9/5`` を
    本当に打ち込んでいた。合成した箱の座標（(30,20) や (340,162)）が、たまたま
    人の開いているアプリの上だった。テストは全部緑で、誰も気づかない。

    ここを ``Hands(dry=True)`` の徹底で守ろうとすると、いつか誰かが忘れる。
    だから**プロセスごと塞ぐ**。pytest の中から pyautogui へ降りようとしたら、
    静かに動かすのではなく、その場で失敗させる。

    本当に画面を触るテスト（tests/test_live.py）だけが
    ``R10_ALLOW_INPUT=1`` で明示的に開ける。
    """
    if os.environ.get(ALLOW_ENV) == "1":
        return
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        raise InputError(
            "テスト中に本物のマウス／キーボードを動かそうとしました。"
            "テストの手は Hands(dry=True) にしてください。\n"
            f"  本当に画面を触るテストなら {ALLOW_ENV}=1 を立ててください"
        )


# pyautogui pauses after every call by default, which adds up over a long
# scenario.  r10 does its own waiting through `wait`, so the global pause is
# small and deliberate.
DEFAULT_PAUSE = 0.05


def _gui() -> Any:
    _refuse_under_test()
    ensure_dpi_aware()
    import pyautogui

    pyautogui.FAILSAFE = True  # slam the pointer into a corner to abort
    pyautogui.PAUSE = DEFAULT_PAUSE
    return pyautogui


class WrongWindow(InputError):
    """狙った窓が前に無い。押す前に気づいた、という失敗。"""


class Hands:
    """Everything the engine is allowed to do to the machine.

    ``guard`` を持たせると、**一手ごとに**「狙った窓がまだ前面にあるか」を
    確かめる。人が使っている PC で走る道具なので、窓を取り違えたまま打ち続ける
    のが最悪の失敗になる。前面化に失敗したことに気づかず、その後のクリックと
    キー入力が別のアプリに飛んだ実例があってこれを入れた。
    """

    def __init__(self, *, dry: bool = False, log=None, guard=None) -> None:
        self.dry = dry
        self.log = log or (lambda *_: None)
        self.guard: Callable[[], str | None] | None = guard
        self.actions: list[tuple[str, Any]] = []
        # dry のとき copy_all が返す中身（テストで入力欄の中身を決めるため）
        self.clipboard = ""

    def _check(self) -> None:
        if self.dry or self.guard is None:
            return
        problem = self.guard()
        if problem:
            raise WrongWindow(problem)

    def _record(self, kind: str, detail: Any) -> None:
        self._check()
        self.actions.append((kind, detail))
        self.log(kind, detail)

    # -- pointer ------------------------------------------------------------

    def move(self, x: int, y: int) -> None:
        self._record("move", (x, y))
        if not self.dry:
            _gui().moveTo(x, y)

    def click(self, x: int, y: int, *, clicks: int = 1, button: str = "left") -> None:
        self._record("click", (x, y, clicks) if button == "left" else (x, y, clicks, button))
        if not self.dry:
            _gui().click(x, y, clicks=clicks, interval=0.08, button=button)

    def drag(self, x1: int, y1: int, x2: int, y2: int, *, seconds: float = 0.6) -> None:
        """(x1, y1) で押して (x2, y2) で離す。途中を通らせないと落とせない画面がある。"""
        self._record("drag", (x1, y1, x2, y2))
        if self.dry:
            return
        gui = _gui()
        gui.moveTo(x1, y1)
        gui.mouseDown(button="left")
        try:
            gui.moveTo(x2, y2, duration=seconds)
        finally:
            gui.mouseUp(button="left")

    def scroll(self, direction: str = "down", amount: int = 3, at=None) -> None:
        self._record("scroll", (direction, amount))
        if self.dry:
            return
        gui = _gui()
        if at is not None:
            gui.moveTo(at[0], at[1])
        steps = amount * 120
        if direction in ("down", "right"):
            steps = -steps
        if direction in ("up", "down"):
            gui.scroll(steps)
        elif direction in ("left", "right"):
            gui.hscroll(steps)
        else:
            raise InputError(f"scroll の direction が不正です: {direction!r}")

    # -- keyboard -----------------------------------------------------------

    def type_text(self, text: str) -> None:
        """Type ASCII text.

        Japanese cannot be typed through HID scancodes without driving the IME,
        so it is refused here with a message that names the fix.  Silently
        routing it to the clipboard would hide a scenario bug and clobber the
        operator's clipboard without them asking.
        """
        if not text.isascii():
            raise InputError(
                f"type では日本語を入力できません: {text!r}\n"
                "  → paste を使ってください（SPEC.md の動詞表を参照）"
            )
        self._record("type", text)
        if not self.dry:
            _gui().write(text, interval=0.01)

    def paste(self, text: str) -> None:
        self._record("paste", text)
        if self.dry:
            return
        import pyperclip

        pyperclip.copy(text)
        # A short settle before the shortcut: some applications read the
        # clipboard synchronously and lose a value written microseconds earlier.
        time.sleep(0.05)
        _gui().hotkey("ctrl", "v")

    def paste_html(self, fragment: str, text: str) -> None:
        """書式付きで貼る。クリップボードに HTML と、その文字だけの形を両方入れる。

        note の本文欄のような書式付きの欄は HTML を受け取り、見出しや箇条書きを
        そのまま残す。書式を受け取らない欄には文字だけの形が貼られる（D-083）。
        """
        self._record("paste_html", text)
        if self.dry:
            return
        _gui()  # テスト中ならここで止まる（クリップボードにも触らない）
        from r10.article import cf_html

        import win32clipboard

        data = cf_html(fragment)
        for attempt in range(10):  # 別のアプリが開いていると、少し待てば空く
            try:
                win32clipboard.OpenClipboard()
                break
            except Exception:  # noqa: BLE001 - pywintypes.error
                if attempt == 9:
                    raise InputError("クリップボードを開けませんでした") from None
                time.sleep(0.05)
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(
                win32clipboard.RegisterClipboardFormat("HTML Format"), data)
            win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
        time.sleep(0.05)
        _gui().hotkey("ctrl", "v")

    def paste_image(self, path: str) -> None:
        """画像をクリップボード経由で貼る（note の本文などへ）。

        PNG を CF_DIB（と、分かるアプリ向けに "PNG" 形式）でクリップボードに
        入れて ctrl+v を送る。ブラウザの本文欄はファイル選択を開かずに貼れる。
        パスは日本語のまま渡してよい（クリップボードに入れるのは中身だけで、
        ファイル名は使わない）。

        画像の中身はログに出さない。出すのはパスだけ。
        """
        self._record("paste_image", path)
        if self.dry:
            return
        _gui()  # テスト中ならここで止まる（クリップボードにも触らない）

        import io

        from PIL import Image

        import win32clipboard

        with Image.open(path) as opened:
            image = opened.convert("RGB")
            buf = io.BytesIO()
            image.save(buf, "BMP")
            dib = buf.getvalue()[14:]  # BITMAPFILEHEADER を外すと CF_DIB になる
            buf = io.BytesIO()
            image.save(buf, "PNG")
            png = buf.getvalue()

        for attempt in range(10):  # 別のアプリが開いていると、少し待てば空く
            try:
                win32clipboard.OpenClipboard()
                break
            except Exception:  # noqa: BLE001 - pywintypes.error
                if attempt == 9:
                    raise InputError("クリップボードを開けませんでした") from None
                time.sleep(0.05)
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
            win32clipboard.SetClipboardData(
                win32clipboard.RegisterClipboardFormat("PNG"), png)
        finally:
            win32clipboard.CloseClipboard()
        time.sleep(0.05)
        _gui().hotkey("ctrl", "v")

    def copy_all(self, *, after: str = "end") -> str:
        """いま入力の入っている欄の中身を**全部**コピーして返す（ctrl+a → ctrl+c）。

        投稿の前に「入れた本文が、そのまま欄に入っているか」を完全一致で確かめる
        ため。OCR では 1 文字の違い（全角・半角、残っていたメンション）を見落とす。
        先にクリップボードを目印で埋めておき、目印のまま戻ってきたら**コピーでき
        なかった**と言う——前にコピーしてあった別の文字を、欄の中身と取り違え
        ないように（D-063）。``after`` は選択を外すキー（既定 end）。
        """
        self._record("copy", after)
        if self.dry:
            return self.clipboard
        import pyperclip

        mark = f"<r10:{time.monotonic_ns()}>"
        pyperclip.copy(mark)
        time.sleep(0.05)
        gui = _gui()
        gui.hotkey("ctrl", "a")
        gui.hotkey("ctrl", "c")
        time.sleep(0.25)
        text = pyperclip.paste()
        if after:
            gui.press(after)
        if text == mark:
            raise InputError("欄の中身をコピーできませんでした（入力欄にカーソルが"
                             "ありません）")
        return text

    def key(self, combo: str) -> None:
        self._record("key", combo)
        if self.dry:
            return
        gui = _gui()
        for chunk in str(combo).split():
            parts = [p.strip().lower() for p in chunk.split("+") if p.strip()]
            if not parts:
                continue
            if len(parts) == 1:
                gui.press(parts[0])
            else:
                gui.hotkey(*parts)
            if parts == ["ctrl", "l"]:
                # Chrome moves focus asynchronously. Copying immediately can
                # select the page body instead of the address (live 2026-10-29).
                time.sleep(0.25)
