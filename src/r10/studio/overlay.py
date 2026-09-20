"""画面の隅の丸。r10 がそこに居ることと、いま何をしているかを示す。

3 つの顔を持つ。

``run``     実行中。円の中に水が溜まるように下から満ちる。押すと止まる
``idle``    常駐して待っている。マイクの形。**押している間だけ声を聞く**
``listen``  いま聞いている。赤い輪
``record``  やってみせてもらっている。赤い丸。押すと録り終わる

録画ソフトの Rec マークと同じ役目で、いちばんの目的は**人がうっかり触らない
ようにすること**。だから文字は出さない（シナリオの語がここに出ると、r10 自身の
OCR がそれを拾ってしまう）。

常駐しても出しっぱなしにするのは利用者の指示。**いつでも話しかけられる場所が
1 つある**ことが、常駐の実体になる（docs/DECISIONS.md D-049）。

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
RING_RUN = "#1aa24a"
RING_PAUSED = "#8a8f98"
WATER_RUN = "#2ec46a"
WATER_PAUSED = "#b9bec6"
FACE = "#ffffff"
RING_IDLE = "#1f6feb"  # 待っている
RING_LISTEN = "#d1242f"  # 聞いている
MIC = "#3d444d"

RUN, IDLE, LISTEN, REC = "run", "idle", "listen", "record"
# 押すと止まる顔。押している間だけ聞く顔と分けてある。
CLICK_TO_STOP = (RUN, REC)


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
                 on_release: Callable[[], None] | None = None):
        self.root = root
        self.on_click = on_click
        # 押しボタン（プッシュトーク）。待っているときだけ効く。
        self.on_press = on_press
        self.on_release = on_release
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self.level = 0.0
        self.paused = False
        self.mode = RUN
        self.slot = 0  # 0=右上 1=右下

    # -- 表示 ---------------------------------------------------------------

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
        canvas = tk.Canvas(win, width=SIZE, height=SIZE, bg=KEY_COLOUR,
                           highlightthickness=0, cursor="hand2")
        canvas.pack()
        canvas.bind("<ButtonPress-1>", lambda _e: self._pressed())
        canvas.bind("<ButtonRelease-1>", lambda _e: self._released())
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

    def place(self) -> None:
        if self.win is None:
            return
        width = self.root.winfo_screenwidth()
        height = self.root.winfo_screenheight()
        margin = 20
        x = width - SIZE - margin
        y = margin if self.slot == 0 else height - SIZE - margin - 56
        self.win.geometry(f"{SIZE}x{SIZE}+{x}+{y}")

    def rect(self) -> tuple[int, int, int, int] | None:
        """自分の占める矩形。OCR と画像照合から除外するために使う。"""
        if self.win is None:
            return None
        self.win.update_idletasks()
        x, y = self.win.winfo_x(), self.win.winfo_y()
        return (x, y, x + SIZE, y + SIZE)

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
        canvas.create_oval(c - r, c - r, c + r, c + r, fill=FACE, outline="")

        if self.mode == REC:
            canvas.create_oval(c - 8, c - 8, c + 8, c + 8, fill=RING_LISTEN,
                               outline="")
            ring = RING_LISTEN
        elif self.mode == RUN:
            water = WATER_PAUSED if self.paused else WATER_RUN
            points = water_polygon(c, c, r, self.level)
            if points:
                canvas.create_polygon(points, fill=water, outline="")
            ring = RING_PAUSED if self.paused else RING_RUN
        else:
            # 聞いている間は、声の大きさではなく**押している間ずっと**満ちる。
            # 声の大きさを映すと、黙っていると止まって見える。
            if self.mode == LISTEN and self.level > 0:
                points = water_polygon(c, c, r, self.level)
                if points:
                    canvas.create_polygon(points, fill="#ffd8d8", outline="")
            self._mic(canvas, c, r)
            ring = RING_LISTEN if self.mode == LISTEN else RING_IDLE

        canvas.create_oval(c - r, c - r, c + r, c + r, outline=ring, width=3)

        if self.mode == RUN and self.paused:
            canvas.create_rectangle(c - 5, c - 6, c - 2, c + 6,
                                    fill="#4b5058", outline="")
            canvas.create_rectangle(c + 2, c - 6, c + 5, c + 6,
                                    fill="#4b5058", outline="")

    def _mic(self, canvas, c: float, r: float) -> None:
        """マイクの形。文字は使わない——r10 自身の OCR が拾うため。"""
        colour = RING_LISTEN if self.mode == LISTEN else MIC
        canvas.create_oval(c - 4, c - 10, c + 4, c + 2, fill=colour, outline="")
        canvas.create_rectangle(c - 4, c - 6, c + 4, c - 1, fill=colour, outline="")
        canvas.create_arc(c - 8, c - 7, c + 8, c + 7, start=200, extent=140,
                          style="arc", outline=colour, width=2)
        canvas.create_line(c, c + 6, c, c + 10, fill=colour, width=2)

    def set_mode(self, mode: str) -> None:
        """``run`` / ``idle`` / ``listen``。"""
        self.mode = mode
        self.draw()

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, level))
        self.draw()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.draw()

    def _pressed(self) -> None:
        if self.mode in CLICK_TO_STOP:
            return
        if self.on_press is not None:
            self.on_press()

    def _released(self) -> None:
        if self.mode in CLICK_TO_STOP:
            if self.on_click is not None:
                self.on_click()
            return
        if self.on_release is not None:
            self.on_release()
