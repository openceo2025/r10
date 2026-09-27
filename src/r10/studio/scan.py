"""画面から取り込む——ボタンの切り抜きと、OCR の読み上げ。

Win+Shift+S を管理画面の中に引き取るためのもの。外でやると、保存先も名前も
形式も人任せになり、置き場所を間違えたら r10 からは見えない。ここから取れば
**選んでいたフォルダに、規則どおりの名前で、PNG で**入る。

## 画面を止めてから選ぶ

押した瞬間に画面を丸ごと撮り、その**静止画**を全面に敷いてから範囲を選ばせる。
生きた画面の上に半透明の窓を置く作り方だと、こちらが前面を取った時点で相手の
アプリが再描画してしまう。止めた絵の上で選べば、選んでいる間に中身が動かない。

それでも限界はある。**押した瞬間に消えるもの**（プルダウン、パスワードの候補、
メニュー）は、操作盤を押した時点で閉じてしまう。そのために「3 秒後」を置いた。
押してから開き直す時間を渡す、という素朴な解決で、Snipping Tool の遅延と同じ。

## 操作盤は前面に残る

管理画面は引っ込めるが、代わりに小さな操作盤が最前面に残る。人はその間に窓を
出したり消したり最大化したりできる。実行中の緑の丸と同じ作りで、掴んで動かせる
——選びたいものの上に居座らないように。
"""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import simpledialog
from typing import Callable

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

from r10.studio.model import check_name

PANEL_BG = "#1b1f24"
PANEL_INK = "#ffffff"
PANEL_SUB = "#9aa0a6"
ACCENT = "#1f6feb"
HINT_BG = "#1b1f24"
MARK = "#2ec46a"

IMAGE_SUFFIX = ".png"
SETTLE_MS = 140  # 自分の窓が消えて Windows が描き直すまで
MIN_SIDE = 6  # これ未満は押し間違い。選択と見なさない


# ---------------------------------------------------------------------------
# 範囲を選ぶ
# ---------------------------------------------------------------------------


def to_screen(box, origin) -> tuple[int, int, int, int]:
    """撮った枠の中の座標を、画面の座標に直す。

    仮想デスクトップの原点は (0,0) とは限らない。主モニタの左や上に別の
    モニタがあると負になるので、原点を足さないと保存だけ合って座標が狂う。
    """
    left, top = origin
    return (box[0] + left, box[1] + top, box[2] + left, box[3] + top)


def is_selection(box: tuple[int, int, int, int]) -> bool:
    """選んだと見なせる大きさか。

    掴み損ねた 1 ピクセルを保存させない。小さすぎるときは「やめた」ではなく
    「まだ選んでいない」として扱い、その場で選び直させる。
    """
    return box[2] - box[0] >= MIN_SIDE and box[3] - box[1] >= MIN_SIDE


class RegionPicker(tk.Toplevel):
    """止めた画面を全面に敷いて、ドラッグで矩形を選ばせる。"""

    def __init__(self, parent: tk.Misc, frame, on_done: Callable):
        super().__init__(parent)
        self.frame = frame
        self.on_done = on_done
        self.start: tuple[int, int] | None = None
        self.shape = None

        origin_x, origin_y = frame.origin
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.geometry(f"{frame.width}x{frame.height}+{origin_x}+{origin_y}")
        self.configure(bg="black", cursor="crosshair")

        from PIL import ImageTk

        self.photo = ImageTk.PhotoImage(frame.image)
        self.canvas = tk.Canvas(self, width=frame.width, height=frame.height,
                                highlightthickness=0, bd=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")

        middle = frame.width // 2
        self.hint_bg = self.canvas.create_rectangle(
            middle - 270, 16, middle + 270, 54, fill=HINT_BG, outline="")
        self.hint = self.canvas.create_text(
            middle, 35,
            text="ドラッグで囲む　　Esc でやめる　　（画面は止まっています）",
            fill=PANEL_INK, font=("Meiryo UI", 13, "bold"))

        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.bind("<Escape>", lambda _e: self._finish(None))
        self.focus_force()

    def _press(self, event) -> None:
        self.canvas.delete(self.hint)
        self.canvas.delete(self.hint_bg)
        self.start = (event.x, event.y)
        if self.shape is not None:
            self.canvas.delete(self.shape)
        self.shape = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline=MARK, width=2)

    def _drag(self, event) -> None:
        if self.start is None or self.shape is None:
            return
        self.canvas.coords(self.shape, self.start[0], self.start[1],
                           event.x, event.y)

    def _release(self, event) -> None:
        if self.start is None:
            return
        x0, y0 = self.start
        x1, y1 = event.x, event.y
        box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if not is_selection(box):
            self.start = None
            return  # 押し間違い。まだ選ばせる
        self._finish(box)

    def _finish(self, box) -> None:
        self.destroy()
        self.on_done(box)


# ---------------------------------------------------------------------------
# 保存
# ---------------------------------------------------------------------------


def image_path(folder: Path, name: str) -> Path:
    return Path(folder) / f"{name}{IMAGE_SUFFIX}"


def save_image(image, folder: Path, name: str) -> Path:
    """PNG で置く。**非可逆にしない**——後で照合に使う絵を劣化させない。"""
    target = image_path(folder, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return target


# ---------------------------------------------------------------------------
# 操作盤
# ---------------------------------------------------------------------------


class ScanPanel(tk.Toplevel):
    """管理画面が引っ込んだあと、最前面に残る小さな操作盤。"""

    WIDTH, HEIGHT = 520, 104

    def __init__(self, app, folder: Path, on_close: Callable[[], None]):
        super().__init__(app)
        self.app = app
        self.folder = Path(folder)
        self.on_close = on_close
        self._drag_from: tuple[int, int] | None = None
        self._engine: str | None = None

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=PANEL_BG)

        head = tk.Frame(self, bg=PANEL_BG)
        head.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(head, text="r10 スキャン", bg=PANEL_BG, fg=PANEL_INK,
                 font=("Meiryo UI", 10, "bold")).pack(side="left")
        tk.Label(head, text=f"　保存先 {self._shown()}", bg=PANEL_BG,
                 fg=PANEL_SUB, font=("Meiryo UI", 8)).pack(side="left")

        row = tk.Frame(self, bg=PANEL_BG)
        row.pack(fill="x", padx=12, pady=(8, 4))
        for text, command, primary in (
            ("範囲を選ぶ", lambda: self.pick(0), True),
            ("3 秒後に選ぶ", lambda: self.pick(3), False),
            ("画面を読む", lambda: self.read_screen(None), False),
            ("読み比べる", self.compare, False),
            ("やめる", self.finish, False),
        ):
            tk.Button(row, text=text, command=command, cursor="hand2", bd=0,
                      bg=ACCENT if primary else "#333a42", fg=PANEL_INK,
                      font=("Meiryo UI", 9, "bold" if primary else "normal"),
                      padx=12, pady=5).pack(side="left", padx=3)

        self.status = tk.Label(
            self, text="窓を並べてから押してください（この盤は掴んで動かせます）",
            bg=PANEL_BG, fg=PANEL_SUB, font=("Meiryo UI", 8), anchor="w")
        self.status.pack(fill="x", padx=15, pady=(0, 8))

        for widget in (self, head, self.status):
            widget.bind("<ButtonPress-1>", self._grab)
            widget.bind("<B1-Motion>", self._move)

        self.place()

    def _shown(self) -> str:
        try:
            return str(self.folder.relative_to(self.app.workspace.root))
        except (ValueError, AttributeError):
            return self.folder.name

    def place(self) -> None:
        width = self.winfo_screenwidth()
        height = self.winfo_screenheight()
        self.geometry(f"{self.WIDTH}x{self.HEIGHT}+"
                      f"{(width - self.WIDTH) // 2}+{height - self.HEIGHT - 90}")

    # -- 掴んで動かす -------------------------------------------------------

    def _grab(self, event) -> None:
        self._drag_from = (event.x_root - self.winfo_x(),
                           event.y_root - self.winfo_y())

    def _move(self, event) -> None:
        if self._drag_from is None:
            return
        self.geometry(f"+{event.x_root - self._drag_from[0]}"
                      f"+{event.y_root - self._drag_from[1]}")

    # -- 撮る ---------------------------------------------------------------

    def _capture_then(self, delay: int, then: Callable) -> None:
        """自分を消してから撮る。操作盤が絵に写り込まないように。"""
        self.withdraw()

        def go() -> None:
            from r10.screen import capture

            then(capture())

        self.after(SETTLE_MS + delay * 1000, go)

    def pick(self, delay: int) -> None:
        if delay:
            self._say(f"{delay} 秒後に止めます。いま開いてください")
            self.update_idletasks()
        self._capture_then(delay, self._show_picker)

    def _show_picker(self, frame) -> None:
        RegionPicker(self, frame, lambda box: self._picked(frame, box))

    def _picked(self, frame, box) -> None:
        self.deiconify()
        self.lift()
        if box is None:
            self._say("やめました")
            return
        image = frame.image.crop(box)
        name = self._ask_name(image)
        if not name:
            self._say("名前を付けなかったので保存していません")
            return
        target = save_image(image, self.folder, name)
        self._say(f"保存しました  {target.name}  （{image.width}×{image.height}）")
        self.app.refresh_all()

    def _ask_name(self, image) -> str | None:
        while True:
            name = simpledialog.askstring(
                "名前を付ける",
                f"切り抜き {image.width}×{image.height} の名前\n"
                "（element.yaml からこの名前で指します）",
                parent=self)
            if not name:
                return None
            problem = check_name(name)
            if problem:
                messagebox.showerror("その名前は使えません", problem, parent=self)
                continue
            target = image_path(self.folder, name)
            if target.exists() and not messagebox.askokcancel(
                    "上書きしますか", f"{target.name} は既にあります。", parent=self):
                continue
            return name

    # -- 読む ---------------------------------------------------------------

    def read_screen(self, engine: str | None) -> None:
        self._engine = engine
        self._say("画面を止めています…")
        self.update_idletasks()
        self._capture_then(0, self._read)

    def compare(self) -> None:
        """エンジンを読み比べる。**どちらが得意かは画面による。**

        密な表なら NDLOCR、アプリの UI なら Windows OCR が強い、という傾向が
        あるが、決めつけずにその画面で測る（docs/DECISIONS.md D-023）。
        """
        self._engine = "__compare__"
        self._say("画面を止めています…")
        self.update_idletasks()
        self._capture_then(0, self._read)

    def _read(self, frame) -> None:
        self.deiconify()
        self.lift()
        self._say("読んでいます…（初回はモデルの読み込みで数秒かかります）")

        def work() -> None:
            try:
                if self._engine == "__compare__":
                    text = compare_engines(frame)
                else:
                    text = read_text(frame, self._engine)
            except Exception as exc:  # OCR は外部依存。理由を人に見せる
                message = f"読めませんでした: {exc}"
                self.after(0, lambda: self._say(message))
                return
            self.after(0, lambda: self._read_done(text))

        threading.Thread(target=work, daemon=True).start()

    def _read_done(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()  # クリップボードを Windows に渡す
        self._say(f"{count_lines(text)} 行をクリップボードに入れました。"
                  "ChatGPT に貼れます")

    # -- 終わる -------------------------------------------------------------

    def _say(self, text: str) -> None:
        self.status.configure(text=text)

    def finish(self) -> None:
        self.destroy()
        self.on_close()


# ---------------------------------------------------------------------------
# OCR（画面を止めたあとの、画面に依らない部分）
# ---------------------------------------------------------------------------


def read_text(frame, engine: str | None = None, *, windows: bool = True) -> str:
    """止めた絵を OCR にかけ、``r10 scan`` と同じ形の文字列にする。

    形を CLI と揃えるのは、ChatGPT に渡すものが 2 種類あると説明が倍になる
    ため。貼る側から見て違いが無い方がいい。
    """
    from r10.cli import render_scan
    from r10.ocr import select
    from r10.types import Screen

    reader = select(engine)
    boxes = reader.read(frame.image)
    dx, dy = frame.origin
    if dx or dy:
        boxes = [b.shifted(dx, dy) for b in boxes]
    screen = Screen.of(boxes, width=frame.width, height=frame.height,
                       source=getattr(reader, "name", "ocr"))
    body = render_scan(screen)
    if not windows:
        # 読み比べでは 1 回だけ出す。3 回繰り返すと比較が読めなくなる
        return body
    # 窓の名前を先に置く。`window:` に何を書けばいいかが、これでしか分からない
    from r10.window import render_windows

    return render_windows() + "\n\n" + body


def count_lines(text: str) -> int:
    return len([line for line in text.splitlines() if line.startswith("y=")])


def compare_engines(frame, names=("windows", "rapid", "ndl")) -> str:
    """同じ絵を各エンジンで読んで、並べて返す。

    「どちらが良いか」は画面によって逆転する。決めつけを配るより、その場で
    測れる道具を配る方が確かだと判断した。
    """
    import time

    from r10.window import render_windows

    # 窓の一覧は 1 回だけ。エンジンごとに繰り返すと読み比べが読めなくなる
    out: list[str] = ["# r10 読み比べ", "", render_windows(), ""]
    for name in names:
        started = time.time()
        try:
            body = read_text(frame, name, windows=False)
        except Exception as exc:
            # **使えないエンジンがあっても、他の比較は続ける。**
            out += [f"## {name}: 使えません（{exc}）", ""]
            continue
        out += [f"## {name}  {count_lines(body)} 行 / "
                f"{time.time() - started:.1f} 秒", "", body, ""]
    return "\n".join(out)
