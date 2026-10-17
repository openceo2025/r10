"""連続作業の試験用コピー。正解の状態は採点側だけが読む（D-078）。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


@dataclass(frozen=True)
class Case:
    id: str
    request: str
    page: str
    expected: dict
    limit: int = 18
    seconds: float = 240.0


CASES = (
    Case("row", "10/2の勤務詳細を開いてください。", "勤務表",
         {"page": "勤務詳細", "selected": "10/2"}),
    Case("search", "書類一覧で請求書_2026_09を探して開いてください。", "書類一覧",
         {"page": "書類詳細", "selected": "請求書_2026_09"}),
    Case("draft", "備考欄に meeting 10/6 と入力して下書き保存してください。"
         "その後、一覧へ戻り、その下書きを開き直して保存内容を確認してください。", "下書き編集",
         {"page": "下書き編集", "saved": "meeting 10/6", "reopened": True}),
)


def font(size=16):
    for name in ("C:/Windows/Fonts/meiryo.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(name).exists():
            return ImageFont.truetype(name, size)
    return ImageFont.load_default(size=size)


@dataclass
class Sandbox:
    """入力を受けて遷移する小さな業務画面。モデルへ渡すのは render の画像だけ。"""

    case: Case
    variant: bool = False
    width: int = 1120
    height: int = 700
    page: str = ""
    selected: str = ""
    offset: int = 0
    value: str = ""
    saved: str | None = None
    reopened: bool = False
    focus: bool = False
    select_all: bool = False
    events: list = field(default_factory=list)
    lock: object = field(default_factory=threading.RLock, repr=False)

    def __post_init__(self):
        self.page = self.case.page

    @property
    def shift(self):
        return 64 if self.variant else 0

    def snapshot(self):
        with self.lock:
            return {"page": self.page, "selected": self.selected, "saved": self.saved,
                    "reopened": self.reopened, "value": self.value, "offset": self.offset,
                    "events": list(self.events)}

    def achieved(self):
        state = self.snapshot()
        return all(state.get(key) == value for key, value in self.case.expected.items())

    def controls(self):
        s = self.shift
        out = {"nav:勤務表": (18, 74, 164, 108), "nav:書類一覧": (18, 116, 164, 150),
               "nav:下書き一覧": (18, 158, 164, 192)}
        if self.page == "勤務表":
            days = ["10/1", "10/2", "10/3", "10/4", "10/5"]
            if self.variant:
                days = ["10/3", "10/1", "10/4", "10/2", "10/5"]
            for i, day in enumerate(days):
                y = 160 + s + i * 34
                out["day:" + day] = (856, y, 904, y + 24)
        elif self.page in ("勤務詳細", "書類詳細"):
            out["back"] = (210, 344 + s, 338, 378 + s)
        elif self.page == "書類一覧":
            names = [f"会議メモ_2026_{i:02}" for i in range(1, 15)]
            names[11] = "請求書_2026_09"
            if self.variant:
                names[8], names[11] = names[11], names[8]
            for i, name in enumerate(names[self.offset:self.offset + 7]):
                y = 162 + s + i * 42
                out["file:" + name] = (238, y, 660, y + 30)
        elif self.page == "下書き編集":
            out.update({"input": (400, 176 + s, 926, 220 + s),
                        "save": (218, 278 + s, 360, 316 + s),
                        "back": (386, 278 + s, 530, 316 + s)})
        elif self.page == "下書き一覧":
            out["draft"] = (224, 164 + s, 628, 204 + s)
        return out

    def click(self, x, y, **_):
        with self.lock:
            hit = next((k for k, b in self.controls().items()
                        if b[0] <= x < b[2] and b[1] <= y < b[3]), "")
            self.events.append({"action": "click", "point": [x, y], "hit": hit})
            self.focus = hit == "input"
            if hit.startswith("nav:"):
                self.page = hit[4:]
            elif hit.startswith("day:"):
                self.selected, self.page = hit[4:], "勤務詳細"
            elif hit.startswith("file:"):
                self.selected, self.page = hit[5:], "書類詳細"
            elif hit == "save":
                self.saved = self.value
            elif hit == "back":
                self.page = {"勤務詳細": "勤務表", "書類詳細": "書類一覧",
                             "下書き編集": "下書き一覧"}.get(self.page, self.page)
            elif hit == "draft":
                self.page = "下書き編集"
                self.value = self.saved or ""
                self.reopened = self.saved is not None

    def scroll(self, direction="down", amount=3, at=None):
        with self.lock:
            self.events.append({"action": "scroll", "direction": direction, "amount": amount})
            if self.page == "書類一覧" and (at is None or at[0] >= 180):
                self.offset = min(7, max(0, self.offset + (amount if direction == "down" else -amount)))

    def type_text(self, text):
        with self.lock:
            self.events.append({"action": "type", "text": text, "focused": self.focus})
            if self.focus:
                self.value = text if self.select_all else self.value + text
                self.select_all = False

    paste = type_text

    def key(self, combo):
        with self.lock:
            self.events.append({"action": "key", "combo": combo})
            if combo == "ctrl+a" and self.focus:
                self.select_all = True
            elif combo == "backspace" and self.focus:
                self.value = "" if self.select_all else self.value[:-1]
                self.select_all = False
            elif combo == "tab" and self.page == "下書き編集":
                self.focus = True
            elif combo == "ctrl+s" and self.page == "下書き編集":
                self.saved = self.value
            elif combo == "esc" and self.page in ("勤務詳細", "書類詳細"):
                self.page = "勤務表" if self.page == "勤務詳細" else "書類一覧"

    def render(self):
        with self.lock:
            image = Image.new("RGB", (self.width, self.height), "#ffffff")
            p = ImageDraw.Draw(image)
            f, small, big = font(), font(14), font(22)
            p.rectangle((0, 0, self.width, 46), fill="#22558a")
            p.text((18, 10), "業務システム　試験用コピー", font=f, fill="white")
            p.rectangle((0, 46, 182, self.height), fill="#eef2f7")
            p.text((211, 70), self.page, font=big, fill="#222222")
            controls = self.controls()
            for k, b in controls.items():
                if k.startswith("nav:"):
                    p.rectangle(b, fill="#d4e2f3" if k[4:] == self.page else "#eef2f7")
                    p.text((b[0] + 10, b[1] + 6), k[4:], font=f, fill="#0b3d75")
            s = self.shift
            if self.page == "勤務表":
                headers = [(222, "日付"), (346, "状態"), (482, "出勤"), (608, "退勤"), (855, "操作")]
                p.rectangle((208, 120 + s, 934, 152 + s), fill="#e4e4e4", outline="#999999")
                for x, text in headers:
                    p.text((x, 124 + s), text, font=small, fill="#222222")
                for k, b in controls.items():
                    if not k.startswith("day:"):
                        continue
                    p.rectangle((208, b[1] - 2, 934, b[3] + 6), outline="#999999")
                    for x, text in [(222, k[4:]), (346, "仮確"), (482, "09:00"), (608, "18:00")]:
                        p.text((x, b[1]), text, font=small, fill="#222222")
                    p.text((b[0], b[1]), "詳細", font=small, fill="#0000cc")
            elif self.page in ("勤務詳細", "書類詳細"):
                p.text((222, 136 + s), "対象: " + self.selected, font=big, fill="#222222")
                p.text((222, 202 + s), "内容を表示しています。", font=f, fill="#222222")
            elif self.page == "書類一覧":
                p.text((222, 120 + s), "ファイル名　　　　　　　　更新日", font=small, fill="#555555")
                for k, b in controls.items():
                    if k.startswith("file:"):
                        p.rectangle((210, b[1] - 4, 1010, b[3] + 7), outline="#dddddd")
                        p.text((b[0], b[1]), k[5:], font=f, fill="#0b3d75")
                        p.text((774, b[1]), "2026/10/04", font=small, fill="#555555")
                p.rectangle((1026, 157 + s, 1038, 466 + s), fill="#eeeeee")
                top = 157 + s + self.offset * 20
                p.rectangle((1026, top, 1038, top + 145), fill="#aaaaaa")
                p.text((222, 514 + s), "14件　下へスクロールすると続きが見られます", font=small, fill="#555555")
            elif self.page == "下書き編集":
                p.text((222, 177 + s), "備考", font=f, fill="#222222")
                b = controls["input"]
                p.rectangle(b, outline="#2266aa" if self.focus else "#999999", width=2)
                p.text((b[0] + 10, b[1] + 10), self.value, font=f, fill="#222222")
                if self.focus:
                    p.text((b[0] + 12 + int(p.textlength(self.value, font=f)), b[1] + 10), "|", font=f, fill="#222222")
                if self.saved is not None:
                    p.text((222, 366 + s), "保存済み: " + self.saved, font=f, fill="#176c36")
                if self.reopened:
                    p.text((222, 407 + s), "保存した下書きを開き直しました", font=f, fill="#176c36")
            elif self.page == "下書き一覧":
                p.text((222, 120 + s), "保存した下書き", font=f, fill="#555555")
            for k, label in (("back", "一覧へ戻る"), ("save", "下書き保存"), ("draft", "作業メモの下書きを開く")):
                if k in controls:
                    b = controls[k]
                    p.rectangle(b, fill="#f2f2f2", outline="#999999")
                    p.text((b[0] + 9, b[1] + 7), label, font=small, fill="#222222")
            return image


class DesktopApp:
    """本物の入力・mss撮影を通す試験用窓。Tkはメインスレッドだけが触る。"""

    def __init__(self, sandbox):
        import tkinter as tk
        from r10.screen import ensure_dpi_aware
        ensure_dpi_aware()
        self.sandbox = sandbox
        self.root = tk.Tk()
        self.root.title("R10 連続作業の試験用コピー")
        self.root.geometry(f"{sandbox.width}x{sandbox.height}+240+120")
        self.root.resizable(False, False)
        self.canvas = tk.Canvas(self.root, width=sandbox.width, height=sandbox.height,
                                highlightthickness=0)
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<MouseWheel>", self._scroll)
        self.canvas.bind("<Key>", self._key)
        self.canvas.bind("<Control-v>", self._paste)
        self.closed = False
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._draw()
        self.root.update()
        self.origin = (self.canvas.winfo_rootx(), self.canvas.winfo_rooty())
        import ctypes
        self.hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)
        self.root.lift()
        self.canvas.focus_force()
        self.root.update()
        # 2026-10-06、Tkのfocus_forceだけではWindowsの前面ロックを越えられなかった。
        # 既存の前面化と実確認を使い、成功しなければ入力前に窓を閉じて止める。
        from r10.window import WindowInfo, activate
        try:
            activate(WindowInfo(self.hwnd, self.root.title(),
                                (*self.origin, self.origin[0] + sandbox.width,
                                 self.origin[1] + sandbox.height)), settle=0)
            self.canvas.focus_force()
            self.root.update()
        except Exception:
            self.close()
            raise

    def _draw(self):
        from PIL import ImageTk
        self.picture = ImageTk.PhotoImage(self.sandbox.render())
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.picture, anchor="nw")

    def _click(self, event):
        self.canvas.focus_set()
        self.sandbox.click(event.x, event.y)
        self._draw()

    def _scroll(self, event):
        self.sandbox.scroll("up" if event.delta > 0 else "down", abs(event.delta) // 120,
                            at=(event.x, event.y))
        self._draw()

    def _key(self, event):
        control = bool(event.state & 4)
        if control and event.keysym.lower() == "v":
            return
        if control:
            self.sandbox.key("ctrl+" + event.keysym.lower())
        elif event.keysym in ("BackSpace", "Tab", "Escape"):
            self.sandbox.key({"BackSpace": "backspace", "Tab": "tab", "Escape": "esc"}[event.keysym])
        elif event.char and event.char.isprintable():
            self.sandbox.type_text(event.char)
        self._draw()
        return "break"

    def _paste(self, _event):
        self.sandbox.paste(self.root.clipboard_get())
        self._draw()
        return "break"

    def capture(self):
        from r10.screen import capture
        from r10.types import Region
        from r10.loop.agent import Frame
        self.guard_or_raise()
        x, y = self.origin
        shot = capture(Region(x, y, self.sandbox.width, self.sandbox.height))
        return Frame(shot.image, shot.origin)

    def guard(self):
        import ctypes
        if self.closed or ctypes.windll.user32.GetForegroundWindow() != self.hwnd:
            return "試験用の窓が前面にありません。ほかの窓には入力しません"
        return None

    def guard_or_raise(self):
        from r10.input import WrongWindow
        problem = self.guard()
        if problem:
            raise WrongWindow(problem)

    def close(self):
        self.closed = True
        self.root.destroy()

    def wait(self, worker):
        def check():
            if not worker.is_alive():
                self.root.quit()
            elif not self.closed:
                self.root.after(100, check)
        self.root.after(100, check)
        self.root.mainloop()
