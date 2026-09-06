"""操作中を示す丸。円の中に水が溜まるように下から満ちる。

録画ソフトの Rec マークと同じ役目で、目的は 1 つだけ——**人がうっかり触らない
ようにすること**。だから文字は出さない（シナリオの語がここに出ると、r10 自身の
OCR がそれを拾ってしまう）。

クリックすると止まる。キーボードの割り込みは持たない: 実行中は管理画面が引っ込む
ので Tk のキーバインドは届かず、届かせるには system-wide のフックが要る。丸を
押すだけで足りると分かったので、その複雑さは持ち込まない。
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
    def __init__(self, root: tk.Misc, on_click: Callable[[], None] | None = None):
        self.root = root
        self.on_click = on_click
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self.level = 0.0
        self.paused = False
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
        canvas.bind("<Button-1>", lambda _e: self._clicked())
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
        ring = RING_PAUSED if self.paused else RING_RUN
        water = WATER_PAUSED if self.paused else WATER_RUN

        canvas.create_oval(c - r, c - r, c + r, c + r, fill=FACE, outline="")
        points = water_polygon(c, c, r, self.level)
        if points:
            canvas.create_polygon(points, fill=water, outline="")
        canvas.create_oval(c - r, c - r, c + r, c + r, outline=ring, width=3)

        if self.paused:
            canvas.create_rectangle(c - 5, c - 6, c - 2, c + 6,
                                    fill="#4b5058", outline="")
            canvas.create_rectangle(c + 2, c - 6, c + 5, c + 6,
                                    fill="#4b5058", outline="")

    def set_level(self, level: float) -> None:
        self.level = max(0.0, min(1.0, level))
        self.draw()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.draw()

    def _clicked(self) -> None:
        if self.on_click is not None:
            self.on_click()
