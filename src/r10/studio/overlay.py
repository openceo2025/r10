"""画面の隅の丸。r10 がそこに居ることと、いま何をしているかを示す。

顔は 6 つ。

``idle``     待機。青。**丸が 2 つ並ぶ**——🎤 は押している間だけ聞き、
             📷 は押すと画面を 1 枚撮る
``waiting``  回答待ち。琥珀。並びは待機と同じ
``listen``   いま聞いている。赤い丸 1 つ
``count``    「押すべきところは？」の 3・2・1。赤い丸に数字
``run``      実行中。水が下から満ちる。押すと止まる
``record``   やってみせてもらっている。赤い丸。押すと録り終わる

丸を 2 つにしたのは、46px の中にボタンを 2 つ入れられなかったから。待機と
回答待ちのときだけ横に伸び、それ以外は丸 1 つに戻る。

**文字は出さない。** シナリオの語がここに出ると、r10 自身の OCR がそれを
拾ってしまう。数字の 1 文字だけは例外にした——業務の語ではないので誤読の
種にならない。

いちばんの目的は、録画ソフトの Rec マークと同じく**人がうっかり触らない
ようにすること**。そして常駐する以上、**いつでも話しかけられる場所が 1 つ
ある**ことが常駐の実体になる（docs/DECISIONS.md D-049）。

キーボードの割り込みは持たない: 実行中は管理画面が引っ込むので Tk のキー
バインドは届かず、届かせるには system-wide のフックが要る。丸を押すだけで
足りると分かったので、その複雑さは持ち込まない。
"""

from __future__ import annotations

import math
import tkinter as tk
from typing import Callable

KEY_COLOUR = "#ff00fe"  # 透過色。これで丸く見せる
SIZE = 46
GAP = 6
WIDE = SIZE * 2 + GAP

RING_RUN = "#1aa24a"
RING_PAUSED = "#8a8f98"
RING_IDLE = "#1f6feb"  # 待っている
RING_WAIT = "#bf8700"  # 人の返事を待っている
RING_LISTEN = "#d1242f"  # 聞いている・数えている・録っている
WATER_RUN = "#2ec46a"
WATER_PAUSED = "#b9bec6"
WATER_LISTEN = "#ffd8d8"
FACE = "#ffffff"
GLYPH = "#3d444d"

RUN, IDLE, WAITING, LISTEN, COUNT, REC = (
    "run", "idle", "waiting", "listen", "count", "record")
# 丸が 2 つ並ぶ顔。ここだけ 🎤 と 📷 を押し分ける。
TWO = (IDLE, WAITING)
# 押すと止まる顔。押している間だけ聞く顔と分けてある。
CLICK_TO_STOP = (RUN, REC)
MIC, CAMERA = "mic", "camera"

RING_OF = {IDLE: RING_IDLE, WAITING: RING_WAIT, LISTEN: RING_LISTEN,
           COUNT: RING_LISTEN, REC: RING_LISTEN}


def water_polygon(cx: float, cy: float, r: float, level: float,
                  steps: int = 28) -> list[float]:
    """円の内側で、下から ``level``（0..1）まで満ちた領域の輪郭。

    Canvas に切り抜きが無いので、水面の弦から円弧を辿る多角形を自前で作る。
    """
    level = max(0.0, min(1.0, level))
    if level <= 0:
        return []
    surface = cy + r - 2 * r * level
    if level >= 1:
        surface = cy - r
    dy = surface - cy
    dx = math.sqrt(max(0.0, r * r - dy * dy))
    start = math.asin(max(-1.0, min(1.0, dy / r)))  # 右側の交点
    end = math.pi - start  # 左側の交点（下を通る）

    points: list[float] = [cx + dx, surface]
    for i in range(steps + 1):
        angle = start + (end - start) * i / steps
        points.extend([cx + r * math.cos(angle), cy + r * math.sin(angle)])
    points.extend([cx - dx, surface])
    return points


class Overlay:
    def __init__(self, root: tk.Misc, on_click: Callable[[], None] | None = None,
                 on_press: Callable[[], None] | None = None,
                 on_release: Callable[[], None] | None = None,
                 on_camera: Callable[[], None] | None = None):
        self.root = root
        self.on_click = on_click  # 実行中・録画中に押された（止める）
        self.on_press = on_press  # 🎤 を押した
        self.on_release = on_release  # 🎤 を離した
        self.on_camera = on_camera  # 📷 を押した
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self.level = 0.0
        self.paused = False
        self.mode = IDLE
        self.count = 0
        self.slot = 0  # 0=右上 1=右下
        self._on: str = ""  # いま押さえているボタン

    # -- 表示 ---------------------------------------------------------------

    @property
    def width(self) -> int:
        return WIDE if self.mode in TWO else SIZE

    def show(self) -> None:
        if self.win is not None:
            return
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-transparentcolor", KEY_COLOUR)
        except tk.TclError:
            pass
        win.configure(bg=KEY_COLOUR)
        canvas = tk.Canvas(win, width=WIDE, height=SIZE, bg=KEY_COLOUR,
                           highlightthickness=0, cursor="hand2")
        canvas.pack()
        canvas.bind("<ButtonPress-1>", self._pressed)
        canvas.bind("<ButtonRelease-1>", self._released)
        self.win, self.canvas = win, canvas
        self.place()
        self.draw()

    def hide(self) -> None:
        if self.win is not None:
            self.win.destroy()
        self.win = None
        self.canvas = None

    @property
    def visible(self) -> bool:
        return self.win is not None

    def contains(self, x: int, y: int, margin: int = 6) -> bool:
        """画面の (x, y) が丸の上か。**録るときに、丸を押したことを録らない**ため。

        座標は録る側（``GetCursorPos``）と同じ物差しで測る。Tk の座標は
        DPI の扱いしだいで論理座標になるので、窓の四隅も Windows に聞く。
        """
        if self.win is None:
            return False
        try:
            import win32gui

            hwnd = win32gui.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        except Exception:  # noqa: BLE001 - Windows 以外・取れないとき
            try:
                left, top = self.win.winfo_rootx(), self.win.winfo_rooty()
                right, bottom = left + self.win.winfo_width(), top + self.win.winfo_height()
            except tk.TclError:
                return False
        return (left - margin <= x <= right + margin
                and top - margin <= y <= bottom + margin)

    def place(self) -> None:
        if self.win is None:
            return
        width = self.root.winfo_screenwidth()
        height = self.root.winfo_screenheight()
        margin = 20
        x = width - self.width - margin
        y = margin if self.slot == 0 else height - SIZE - margin - 56
        self.win.geometry(f"{self.width}x{SIZE}+{x}+{y}")

    def rect(self) -> tuple[int, int, int, int] | None:
        """自分の占める矩形。OCR と画像照合から除外するために使う。"""
        if self.win is None:
            return None
        self.win.update_idletasks()
        x, y = self.win.winfo_x(), self.win.winfo_y()
        return (x, y, x + self.width, y + SIZE)

    def toggle_slot(self) -> None:
        """操作対象が真下に来たときに反対側へ逃がす。

        止めるのではなく避ける。人が「知らないうちに止まっていた」となるより、
        制御された挙動として動く方がいい、という判断（設計 B）。
        """
        self.slot = 1 - self.slot
        self.place()

    # -- 描画 ---------------------------------------------------------------

    def draw(self) -> None:
        if self.canvas is None:
            return
        canvas = self.canvas
        canvas.delete("all")
        r = SIZE / 2 - 3
        c = SIZE / 2

        if self.mode in TWO:
            ring = RING_OF[self.mode]
            self._face(canvas, c, c, r, ring)
            self._mic(canvas, c, c)
            right = SIZE + GAP + c
            self._face(canvas, right, c, r, ring)
            self._camera(canvas, right, c)
            return

        if self.mode == RUN:
            ring = RING_PAUSED if self.paused else RING_RUN
            water = WATER_PAUSED if self.paused else WATER_RUN
        else:
            ring = RING_OF.get(self.mode, RING_RUN)
            water = WATER_LISTEN
        self._face(canvas, c, c, r, ring, level=self.level, water=water)

        if self.mode == COUNT:
            canvas.create_text(c, c, text=str(self.count), fill=RING_LISTEN,
                               font=("Meiryo UI", 18, "bold"))
        elif self.mode == LISTEN:
            self._mic(canvas, c, c, colour=RING_LISTEN)
        elif self.mode == REC:
            canvas.create_oval(c - 8, c - 8, c + 8, c + 8, fill=RING_LISTEN,
                               outline="")
        elif self.mode == RUN and self.paused:
            canvas.create_rectangle(c - 5, c - 6, c - 2, c + 6,
                                    fill="#4b5058", outline="")
            canvas.create_rectangle(c + 2, c - 6, c + 5, c + 6,
                                    fill="#4b5058", outline="")

    def _face(self, canvas, cx: float, cy: float, r: float, ring: str, *,
              level: float = 0.0, water: str = WATER_RUN) -> None:
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=FACE, outline="")
        points = water_polygon(cx, cy, r, level)
        if points:
            canvas.create_polygon(points, fill=water, outline="")
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=ring, width=3)

    def _mic(self, canvas, cx: float, cy: float, colour: str = GLYPH) -> None:
        canvas.create_oval(cx - 4, cy - 10, cx + 4, cy + 2, fill=colour, outline="")
        canvas.create_rectangle(cx - 4, cy - 6, cx + 4, cy - 1, fill=colour,
                                outline="")
        canvas.create_arc(cx - 8, cy - 7, cx + 8, cy + 7, start=200, extent=140,
                          style="arc", outline=colour, width=2)
        canvas.create_line(cx, cy + 6, cx, cy + 10, fill=colour, width=2)

    def _camera(self, canvas, cx: float, cy: float, colour: str = GLYPH) -> None:
        canvas.create_rectangle(cx - 9, cy - 5, cx + 9, cy + 7, outline=colour,
                                width=2)
        canvas.create_rectangle(cx - 5, cy - 8, cx + 1, cy - 5, fill=colour,
                                outline="")
        canvas.create_oval(cx - 4, cy - 3, cx + 4, cy + 5, outline=colour, width=2)

    # -- 状態 ---------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        """``run`` / ``idle`` / ``waiting`` / ``listen`` / ``count`` / ``record``。"""
        widened = (mode in TWO) != (self.mode in TWO)
        self.mode = mode
        if widened:
            self.place()  # 横幅が変わる
        self.draw()

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, level))
        self.draw()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.draw()

    def set_count(self, value: int) -> None:
        self.count = value
        if self.mode != COUNT:
            self.set_mode(COUNT)
        else:
            self.draw()

    # -- 押された -----------------------------------------------------------

    def which(self, x: float) -> str:
        """横のどちらを押したか。丸 1 つの顔では常に ``mic`` 扱い。"""
        if self.mode not in TWO:
            return MIC
        return MIC if x < SIZE else CAMERA

    def _pressed(self, event) -> None:
        self._on = self.which(event.x)
        if self.mode in TWO and self._on == MIC and self.on_press is not None:
            self.on_press()

    def _released(self, event) -> None:
        where, self._on = self._on, ""
        if self.mode == LISTEN:
            if self.on_release is not None:
                self.on_release()
            return
        if self.mode in TWO:
            if where == CAMERA and self.on_camera is not None:
                self.on_camera()
            return
        if self.mode in CLICK_TO_STOP and self.on_click is not None:
            self.on_click()
