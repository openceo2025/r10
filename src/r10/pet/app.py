"""ペット — 画面の隅に住む R10。話しかけると、画面を見ながら一緒に仕事をする（D-072）。

    python pet.py                 # 入れていなくても動く入口
    python -m r10.cli pet

触り方:

* **クリック**: 聞きはじめる。**もう一度クリック**で聞き終わって送る（声で頼む・
  仕事中の一言・問いへの答え。どれも同じ）
* **ドラッグ**: 置き場所を変える
* **右クリック**: 文字で頼む・クリックで教える・止める・頭（モデル）の切り替え・
  見守りの速さ・記憶・夢・隠す・終わる

見失ったら、タスクバー右の「隠れているインジケーター」にある R10 のアイコン
（:mod:`r10.pet.tray`）から、隠す／表示する・右下に呼び戻す・終わる、ができる。
もう一度 ``python pet.py`` を打っても、動いているペットが右下に戻ってくる。

吹き出しは 2 つ。下がペット（R10）の言葉、その上が**あなたが直前に言ったこと**
（声なら聞き取った文字）。聞き間違いをその場で確かめられるよう、次に話すまで残る。

押してほしい場所は**クリックで指せる**。問いの吹き出しの「クリックで指す」、仕事中の
「クリックで教える」を押すと画面が少し暗くなる。押してほしいところを、押してほしい
押し方（クリック・右クリック・ダブルクリック）で指すと、R10 がそのとおりに押し、
その場所を絵で覚える。

ペットと吹き出しは**撮られない窓**にしてある（:mod:`r10.pet.win32`）。
r10 が画面を撮っても映らないので、モデルが吹き出しの文字を画面の一部として
読むことはない。

ループ（:mod:`r10.loop.agent`）は別の糸で回る。ここにある「窓口」の関数は
どれもその糸から呼ばれるので、Tk には必ず :meth:`Pet.post` を通して触る。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from dataclasses import asdict, dataclass
from pathlib import Path
from tkinter import scrolledtext
from typing import Any, Callable

from r10.loop.agent import (ACT, ASKING, DOUBLE_CLICK, HAPPY, IDLE, OOPS, RIGHT_CLICK, THINK,
                            Agent, Frame, Pointed)
from r10.loop.brain import UNSURE  # 話しかけの振り分けに迷ったら人に選んでもらう差
from r10.loop.memory import Memory
from r10.identity import CHARACTER_NAME
from r10.judge.lifecycle import enabled as on_demand, model_job
from r10.loop.pointer import Spot
from r10.pet import sprite, win32

KEY = "#ff00fe"  # 透過色
SCALE = 5  # 1 ドットの大きさ（px）
SIDE = 16 * SCALE
DRAG = 6  # これ以上動いたら「動かす」
LISTEN_LIMIT = 30  # 聞きっぱなしの上限（秒）。2 回目を押し忘れても、ここで送る
DOUBLE_WAIT = 330  # クリックで指したとき、ダブルクリックの 2 回目を待つ（ミリ秒）
FONT = ("Yu Gothic UI", 10)
SMALL = ("Yu Gothic UI", 8)
INK = "#1f2328"
PAPER = "#ffffff"
EDGE = "#c9d1d9"
HEARD_PAPER = "#eaf6ee"  # あなたの言葉の吹き出し
HEARD_EDGE = "#9fd3ad"
NOTE = "#8b949e"
ACCENT = "#1f6feb"
VOICE_ANSWER = "（声で答えることもできます）"
VOICE_REQUEST = "（声で頼むこともできます）"
SPEEDS = (("ゆっくり（2.5 秒見せる）", 2.5), ("ふつう（1.2 秒）", 1.2), ("はやい（0.5 秒）", 0.5))
TALK_KEEP = 30  # 覚えておく「人とのさっきまでの話」の行数
# 仕事中の「止めて」「待って」は、モデルに回さずその場で効かせる（モデルは仕事で手一杯）。
# 長い言葉（「保存してから止めて」など）は一言として次の一手に渡す
STOP_SAID = ("止めて", "とめて", "止まって", "とまって", "ストップ", "やめて", "中止")
WAIT_SAID = ("待って", "まって", "一時停止", "ちょっと待")
SHORT = 10

# 頭が声を聞けないときに、声を起こすだけに立てるモデル（CPU）と、その置き場所
EARS = ("gemma-4-e4b", "gemma-4-e2b", "gemma-3n-e4b")
EARS_URL = "http://127.0.0.1:8092"


def prefs_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".config")
    return Path(base) / "r10" / "pet.json"


def said(text: str, words: tuple[str, ...]) -> bool:
    """短い言葉で、どれかを言ったか（句読点や「ください」は気にしない）。"""
    bare = "".join(ch for ch in text if ch not in " 　、。！!？?…・").replace("ください", "")
    return len(bare) <= SHORT and any(word in bare for word in words)


@dataclass
class Prefs:
    x: int = -1
    y: int = -1
    preview: float = 1.2  # 押す場所を見せる秒
    auto_dream: int = 10  # 暇がこの分だけ続いたら夢を見る（0 は見ない）
    loadset: str = ""  # 選んだロードセットの id（D-073）
    step_mode: bool = False  # 一手ずつ確かめる（人が「やって」と言うまで待つ。D-074）
    steplog: bool = True  # 一手の記録帳を出す

    @classmethod
    def load(cls) -> "Prefs":
        try:
            raw = json.loads(prefs_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        found = cls()
        for key, value in (raw if isinstance(raw, dict) else {}).items():
            if hasattr(found, key):
                setattr(found, key, value)
        return found

    def save(self) -> None:
        path = prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")


class _Wait:
    """糸をまたいで答えを 1 つ待つ。"""

    def __init__(self):
        self.event = threading.Event()
        self.value: Any = None

    def give(self, value: Any) -> None:
        if not self.event.is_set():
            self.value = value
            self.event.set()

    def take(self, timeout: float | None = None) -> Any:
        self.event.wait(timeout)
        return self.value


class Pet:
    def __init__(self, workspace: Path | str):
        self.workspace = Path(workspace)
        self.memory = Memory(self.workspace / "memory")
        self.prefs = Prefs.load()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(f"{CHARACTER_NAME}（R10）")
        self.inbox: queue.Queue[Callable[[], None]] = queue.Queue()
        self.mood, self.tick = "load", 0
        self.text = ""
        # 状態
        self.brain = None
        self.pointer = None
        self.model = ""
        self.busy = False  # 依頼が走っている
        self.dreaming = False
        self.picking = False  # 押してほしい場所をクリックで指しているところ
        self.hidden = False  # 通知領域のアイコンから隠した
        self.tray = None
        self.loadset = None  # いまの頭のロードセット
        self.benching = False  # クリック性能テストの最中
        self._models = None
        # 一手ずつ見せる・会話としてつなぐ（D-074）
        self.paused = False  # 一時停止（止めずに待たせている）
        self.step_mode = bool(self.prefs.step_mode)  # 一手ずつ確かめる
        self.verdict: _Wait | None = None  # 予告への人の答えを待っている
        self.announcing = None  # 予告して、人の答えを待っている一手（Plan）
        self.talk: list[str] = []  # 人とのさっきまでの話（「人: …」「R10: …」）
        self.last_request = ""  # 前の依頼（「続き」のため）
        self.last_history: list[str] = []
        self.teaching: dict | None = None  # 教える時間（始めた時刻・教わった依頼）
        self.debug_visible = bool(os.environ.get("R10_PET_VISIBLE"))
        self.stop = threading.Event()
        self.remarks_lock = threading.Lock()
        self.pending_remarks: list[str] = []
        self.waiting: _Wait | None = None  # 人の答えを待っている
        self.last_active = time.monotonic()
        self.before_input = 0  # 吹き出しに打つ前に前にいた窓
        self.heard_text = ""  # あなたが直前に言ったこと
        self.entry: tk.Entry | None = None
        self.sizes: dict[tk.Toplevel, tuple[int, int]] = {}
        self._photos: dict[tk.Toplevel, Any] = {}
        # 触っている間・聞いている間
        self._press: tuple[int, int] | None = None
        self._dragging = False
        self._listening = False
        self._listen_job = None
        self._mood_before = IDLE
        self._mic = None
        self._build()
        # R10_PET_VISIBLE=1 なら撮られる窓のままにする（見た目を撮って確かめる用）。
        # そのときは撮る前に引っ込める道を使う。
        self.capturable = not self.debug_visible and all(
            win32.exclude_from_capture(w) for w in (self.body, self.bubble, self.heard))
        self._start_tray()
        self.root.after(50, self._pump)
        self.root.after(250, self._animate)
        self.root.after(60_000, self._maybe_dream)
        self.say("load", "目を覚ましています…")
        threading.Thread(target=self._wake, daemon=True).start()

    # ------------------------------------------------------------------
    # 窓を作る
    # ------------------------------------------------------------------

    def _floating(self) -> tk.Toplevel:
        window = tk.Toplevel(self.root)
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.attributes("-transparentcolor", KEY)
        window.configure(bg=KEY)
        return window

    def _build(self) -> None:
        body = self._floating()
        canvas = tk.Canvas(body, width=SIDE, height=SIDE + SCALE, bg=KEY,
                           highlightthickness=0, cursor="hand2")
        canvas.pack()
        canvas.bind("<ButtonPress-1>", self._pressed)
        canvas.bind("<B1-Motion>", self._moved)
        canvas.bind("<ButtonRelease-1>", self._released)
        canvas.bind("<Button-3>", self._menu)
        self.body, self.canvas = body, canvas
        x, y = self.prefs.x, self.prefs.y
        left, top, right, bottom = win32.virtual_screen()
        # 前に置いた場所が、いまのどのモニタからも外れていたら（モニタを外した、など）
        # 右下に戻す。外れたまま出すと、どこにもいないペットになる。
        if x < 0 or y < 0 or not (left <= x <= right - SIDE and top <= y <= bottom - SIDE):
            x, y = self._home()
        body.geometry(f"+{x}+{y}")
        win32.no_taskbar(body)
        self.shown: dict[tk.Toplevel, bool] = {body: True}

        # 吹き出し（ペットの言葉・あなたの言葉）と印は**消さずに透明にする**。消した
        # ものを出し直すと（deiconify）Windows はその窓に入力の行き先を移し、R10 が
        # 打つ文字が吹き出しに入る。
        self.bubble = self._floating()
        self.heard = self._floating()
        self.heard.bind("<Button-1>", lambda _e: self._dismiss_heard())
        for window in (self.bubble, self.heard):
            window.geometry("1x1+0+0")
            window.update_idletasks()
            win32.no_taskbar(window)
            self.shown[window] = True
            self._hide(window)

        # 画面全体に重ねる透明な板（一手の形・見ている範囲を描く）と、一手の記録帳
        from r10.pet.stage import Stage
        from r10.pet.steplog import StepLog

        self.stage = Stage(self.root, hidden_from_capture=not self.debug_visible)
        self.steplog = StepLog(self.root, on_object=self.object_to,
                               on_close=lambda: self.set_steplog(False),
                               hidden_from_capture=not self.debug_visible)

    # ------------------------------------------------------------------
    # 糸をまたぐ
    # ------------------------------------------------------------------

    def post(self, call: Callable[[], None]) -> None:
        """Tk に触る仕事を、Tk の糸に渡す。"""
        self.inbox.put(call)

    def call(self, call: Callable[[], Any], timeout: float = 10.0) -> Any:
        """Tk の糸で ``call`` を走らせ、終わるまで待つ。"""
        if threading.current_thread() is threading.main_thread():
            return call()
        wait = _Wait()
        cancelled = threading.Event()
        def deliver():
            if cancelled.is_set():
                return
            try:
                wait.give((True, call()))
            except Exception as exc:  # UIの失敗をループへ返し、入力へ進ませない
                wait.give((False, exc))
        self.post(deliver)
        # 2026-10-06、「やって」後の入力前処理が失敗しても、Noneで続けない（D-081）。
        if not wait.event.wait(timeout):
            cancelled.set()
            raise TimeoutError("ペットの画面処理が終わらず、操作を止めました")
        ok, value = wait.value
        if not ok:
            raise value
        return value

    def _show(self, window: tk.Toplevel) -> None:
        # 隠しているあいだは出さない（出すつもりは覚えておき、表示するときに出す）。
        # 画面全体の板（一手の形）は隠していても出す——R10 がどこを押すかは見えたほうがいい
        window.attributes("-alpha", 0.0 if self.hidden else 1.0)
        self.shown[window] = True

    def _hide(self, window: tk.Toplevel) -> None:
        window.attributes("-alpha", 0.0)
        self.shown[window] = False
        if window is not self.body:
            window.geometry("+-4000+-4000")  # 透明でも押せてしまわないよう、画面の外へ

    def hide_marker(self) -> None:
        self.stage.clear("point")

    def _pump(self) -> None:
        try:
            while True:
                job = self.inbox.get_nowait()
                try:
                    job()
                except Exception:  # noqa: BLE001 - 1 つの失敗でペットを止めない
                    self._log(traceback.format_exc())
        except queue.Empty:
            pass
        self.root.after(50, self._pump)

    # ------------------------------------------------------------------
    # 顔と吹き出し
    # ------------------------------------------------------------------

    def _animate(self) -> None:
        self.tick += 1
        rows, bob = sprite.frame(self.mood, self.tick)
        light = sprite.light(self.mood, self.tick)
        c = self.canvas
        c.delete("all")
        top = SCALE - bob * SCALE
        for r, row in enumerate(rows):
            for col, mark in enumerate(row):
                if mark == ".":
                    continue
                colour = light if mark == "L" else sprite.PALETTE.get(mark, "#000")
                x, y = col * SCALE, top + r * SCALE
                c.create_rectangle(x, y, x + SCALE, y + SCALE, fill=colour, width=0)
        if self.mood == "sleep":
            c.create_text(SIDE - 10, 10 + (self.tick % 3) * 2, text="z", fill="#a78bfa",
                          font=("Consolas", 10, "bold"))
        self.root.after(250, self._animate)

    def say(self, mood: str, text: str = "", *, buttons=(), entry: bool = False,
            note: str = "", picture=None) -> None:
        """顔を変え、ペットの吹き出しを出す（Tk の糸で呼ぶ）。

        ``picture``（PIL の絵）を渡すと、文の下に小さく載せる（見ている画面など）。
        """
        if self._listening:
            self._mood_before = mood  # 聞き終わったら戻る顔
        else:
            self.mood = mood
        self.text = text
        if not text and not buttons and not entry:
            self.entry = None
            self._hide(self.bubble)
            self._layout()
            return
        head = f"{CHARACTER_NAME}・{self.model}" if self.model else CHARACTER_NAME
        if self.paused:
            head += "　⏸ 一時停止中"
        elif self.teaching is not None:
            head += "　● 教わっている"
        self.entry = self._paint(self.bubble, PAPER, EDGE, head, text, buttons=buttons,
                                 entry=entry, note=note, picture=picture)
        self._show(self.bubble)
        self._layout()
        if self.entry is not None:
            if not self.before_input:
                self.before_input = win32.foreground()
            win32.can_type(self.bubble, True)
            self.bubble.focus_force()
            self.entry.focus_set()
        else:
            win32.can_type(self.bubble, False)

    def hear(self, text: str, *, buttons=()) -> None:
        """あなたの言葉の吹き出し（ペットの吹き出しの上）。空なら消す。"""
        if not text:
            self._hide(self.heard)
            self._layout()
            return
        self._paint(self.heard, HEARD_PAPER, HEARD_EDGE, "あなた", text, buttons=buttons)
        self._show(self.heard)
        self._layout()

    def _dismiss_heard(self) -> None:
        if not self._listening:
            self.hear("")

    def _paint(self, window: tk.Toplevel, paper: str, edge: str, head: str, text: str, *,
               buttons=(), entry: bool = False, note: str = "",
               picture=None) -> tk.Entry | None:
        """角の丸い吹き出しを描く。打つ欄を作ったら、それを返す。"""
        for child in window.winfo_children():
            child.destroy()
        canvas = tk.Canvas(window, bg=KEY, highlightthickness=0)
        canvas.pack()
        inner = tk.Frame(canvas, bg=paper)
        tk.Label(inner, text=head, bg=paper, fg=NOTE, font=SMALL).pack(anchor="w")
        if text:
            tk.Label(inner, text=text, bg=paper, fg=INK, font=FONT, justify="left",
                     wraplength=300).pack(anchor="w")
        if picture is not None:
            try:
                from PIL import ImageTk

                photo = ImageTk.PhotoImage(picture)
                self._photos[window] = photo  # 持っていないと Tk の絵は消える
                tk.Label(inner, image=photo, bg=paper, bd=1, relief="solid").pack(
                    anchor="w", pady=(4, 0))
            except Exception:  # noqa: BLE001 - 絵が出せなくても吹き出しは出す
                pass
        box = None
        if entry:
            box = tk.Entry(inner, font=FONT, width=34, relief="solid", bd=1)
            box.pack(fill="x", pady=(6, 2))
            box.bind("<Return>", lambda _e: self._sent())
            box.bind("<Escape>", lambda _e: self._cancel_entry())
        if buttons or note:
            row = tk.Frame(inner, bg=paper)
            row.pack(fill="x", pady=(6, 0))
            if note:
                tk.Label(row, text=note, bg=paper, fg=NOTE, font=SMALL).pack(side="left",
                                                                              anchor="s")
            for label, action in reversed(list(buttons)):
                tk.Button(row, text=label, font=FONT, relief="flat", bg="#eef2f7",
                          activebackground="#dbe4f0", padx=8, pady=1, cursor="hand2",
                          command=action).pack(side="right", padx=2)
        inner.update_idletasks()
        w, h = inner.winfo_reqwidth() + 24, inner.winfo_reqheight() + 18
        canvas.configure(width=w, height=h)
        _rounded(canvas, 1, 1, w - 2, h - 2, 12, fill=paper, outline=edge)
        canvas.create_window(12, 9, window=inner, anchor="nw")
        self.sizes[window] = (w, h)
        return box

    def _layout(self) -> None:
        """ペットの上に、ペットの吹き出し、その上にあなたの吹き出しを積む。

        上に場所が無ければ（ペットを画面の上のほうに置いたとき）、下に積む。
        """
        stack = [w for w in (self.bubble, self.heard) if self.shown.get(w)]
        if self.hidden:
            return
        self._place_steplog(stack)
        if not stack:
            return
        bx, by = self.body.winfo_x(), self.body.winfo_y()
        left, top, right, bottom = win32.work_area()
        need = sum(self.sizes[w][1] + 6 for w in stack)
        above = by - need > top
        y = by - 4 if above else by + SIDE + 8
        for window in stack:
            w, h = self.sizes[window]
            x = min(max(left + 4, bx + SIDE - w), right - w - 4)
            if above:
                y -= h
                window.geometry(f"{w}x{h}+{x}+{y}")
                y -= 6
            else:
                window.geometry(f"{w}x{h}+{x}+{y}")
                y += h + 6

    def _place_steplog(self, stack) -> None:
        """一手の記録帳は、ペットと吹き出しの左に、下をペットに揃えて置く（吹き出しを隠さない）。"""
        if not self.steplog.visible:
            return
        bx, by = self.body.winfo_x(), self.body.winfo_y()
        left, _top, right, _bottom = win32.work_area()
        edge = bx
        for window in stack:
            w, _h = self.sizes[window]
            edge = min(edge, min(max(left + 4, bx + SIDE - w), right - w - 4))
        self.steplog.place(edge - 8, by + SIDE)

    # ------------------------------------------------------------------
    # 隠す・表示する・呼び戻す（通知領域のアイコンから）
    # ------------------------------------------------------------------

    def _home(self) -> tuple[int, int]:
        left, top, right, bottom = win32.work_area()
        return right - SIDE - 24, bottom - SIDE - 16

    def _start_tray(self) -> None:
        try:
            from r10.pet.tray import Tray, icon_file

            self.tray = Tray(icon_file(), on_toggle=lambda: self.post(self.toggle_hidden),
                             on_recall=lambda: self.post(self.recall),
                             menu=lambda: self.menu_items(tray=True))
            self.tray.start()
        except Exception:  # noqa: BLE001 - アイコンが出せなくてもペットは動く
            self._log(traceback.format_exc())
            self.tray = None

    def toggle_hidden(self) -> None:
        if self.hidden:
            self.show_pet()
        else:
            self.hide_pet()

    def hide_pet(self) -> None:
        """ペットと吹き出しを隠す。仕事は止めない（聞かれたら出てくる）。"""
        if self._listening:
            self._listen_end(send=False)
        self.hidden = True
        self._spot = (self.body.winfo_x(), self.body.winfo_y())
        for window in (self.body, self.bubble, self.heard):
            window.attributes("-alpha", 0.0)
            window.geometry("+-4000+-4000")  # 透明のまま押せてしまわないよう、画面の外へ
        if self.steplog.visible:
            self.steplog.hide()
            self._steplog_was_shown = True

    def show_pet(self) -> None:
        if not self.hidden:
            return
        self.hidden = False
        x, y = getattr(self, "_spot", self._home())
        self.body.geometry(f"+{x}+{y}")
        self.body.attributes("-alpha", 1.0)
        for window in (self.bubble, self.heard):
            if self.shown.get(window):
                window.attributes("-alpha", 1.0)
        if getattr(self, "_steplog_was_shown", False):
            self._steplog_was_shown = False
            self.steplog.show()
        self._layout()

    def recall(self) -> None:
        """右下に呼び戻す（見失ったとき）。"""
        x, y = self._home()
        self._spot = (x, y)
        self.prefs.x, self.prefs.y = x, y
        self.prefs.save()
        if self.hidden:
            self.show_pet()
        else:
            self.body.geometry(f"+{x}+{y}")
            self._layout()

    def running_buttons(self):
        pause = ("▶ 続ける", self.resume) if self.paused else ("⏸ 一時停止", self.pause)
        return (pause, ("クリックで教える", self.teach_by_click), ("■ 止める", self.halt))

    # ------------------------------------------------------------------
    # 一時停止・一手ずつ確かめる・記録帳（D-074）
    # ------------------------------------------------------------------

    def pause(self) -> None:
        """止めずに待たせる。話しかけたり、クリックで教えたりできる。"""
        if not self.busy:
            return
        self.paused = True
        self.say(ASKING, "一時停止しています。話しかけたり、クリックで教えたりできます。"
                 "「続ける」で再開します", buttons=self.running_buttons())

    def resume(self) -> None:
        self.paused = False
        if self.announcing is not None:
            self.show_plan()  # 予告の途中だった。「やって」「違う」をもう一度出す
        elif self.busy:
            self.say(THINK, "続けます", buttons=self.running_buttons())

    def set_step_mode(self, on: bool) -> None:
        self.step_mode = on
        self.prefs.step_mode = on
        self.prefs.save()
        note = ("一手ずつ確かめます（「やって」と言うまで動きません）" if on
                else "一手ずつの確かめをやめます（予告を見せてから動きます）")
        if self.announcing is not None and not self.paused:
            self.show_plan(note)  # 予告の吹き出しを消さずに、ボタンを入れ替える
        else:
            self.say(self.mood, note, buttons=self.running_buttons() if self.busy else ())

    def show_plan(self, note: str = "") -> None:
        """待っている一手の予告を吹き出しに出す（一手ずつ確かめるなら「やって」つき）。"""
        from r10.loop.agent import GO, SKIP

        plan, wait = self.announcing, self.verdict
        if plan is None or wait is None:
            return
        text = f"次: {plan.line}"
        if plan.why and plan.by != "人":
            text += f"\n（{plan.why}）"
        if self.step_mode:
            text += "\nよければ「やって」を押してください"
        if note:
            text = f"{note}\n{text}"
        buttons = ((("▶ やって", lambda: wait.give(GO)),) if self.step_mode else ()) + (
            ("✋ 違う", lambda: wait.give(SKIP)),
            ("⏸ 一時停止", self.pause), ("■ 止める", self.halt))
        self.say(ACT, text, buttons=buttons)

    def set_steplog(self, on: bool) -> None:
        self.prefs.steplog = on
        self.prefs.save()
        if on:
            self.steplog.show()
            self._layout()
        else:
            self.steplog.hide()

    def object_to(self, step) -> None:
        """記録帳の「ここから違う」。一時停止して、どうすればいいか聞く。"""
        was_paused = self.paused
        if self.busy:
            self.paused = True
        line = f"{step.n} 番目の一手（{step.line}）"

        def answered(text: str | None) -> None:
            if not text:  # やめた: 言う前の様子に戻す
                self.paused = was_paused
                if self.announcing is not None and not was_paused:
                    self.show_plan()
                elif self.busy:
                    self.say(ASKING if was_paused else THINK,
                             "一時停止しています" if was_paused else "続けます",
                             buttons=self.running_buttons())
                return
            note = f"{line}から違う: {text}"
            self.add_talk("人", note)
            if self.busy:
                with self.remarks_lock:
                    self.pending_remarks.append(note)
                self.paused = False
                if self.verdict is not None:
                    # 予告していた一手もやめて、人の言葉を聞いてから考え直す
                    from r10.loop.agent import RETHINK

                    self.verdict.give(RETHINK)
                self.say(THINK, "わかりました。次の一手で直します",
                         buttons=self.running_buttons())
            else:
                self.memory.write("heard", text=note)
                self.say(IDLE, "わかりました。覚えておきます")

        self.ask_text(f"{line}から違うんですね。どうすればいいですか？", answered)

    def ask_text(self, question: str, done: Callable[[str | None], Any]) -> None:
        """文字（か声）で 1 つ答えてもらう、ペット自身の問い（ループの問いとは別）。"""
        wait = _Wait()
        self.waiting = wait
        self.say(ASKING, question, entry=True, note=VOICE_ANSWER,
                 buttons=(("送る", self._sent), ("やめる", lambda: wait.give(None))))

        def over(value) -> None:
            if self.waiting is wait:
                self.waiting = None
            self._give_back_focus()
            done(value)

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            value = wait.take()
            self.post(lambda: over(value))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # 触る
    # ------------------------------------------------------------------

    def _pressed(self, event) -> None:
        self._press = (event.x_root, event.y_root)
        self._dragging = False
        self._origin = (self.body.winfo_x(), self.body.winfo_y())

    def _moved(self, event) -> None:
        if not self._press:
            return
        x0, y0 = self._press
        dx, dy = event.x_root - x0, event.y_root - y0
        if not self._dragging and abs(dx) + abs(dy) < DRAG:
            return
        self._dragging = True
        ox, oy = self._origin
        self.body.geometry(f"+{ox + dx}+{oy + dy}")
        self._layout()

    def _released(self, _event) -> None:
        press, self._press = self._press, None
        if self._dragging:
            self._dragging = False
            self.prefs.x, self.prefs.y = self.body.winfo_x(), self.body.winfo_y()
            self.prefs.save()
            return
        if press is not None:
            self._clicked()

    def _clicked(self) -> None:
        """クリック: 聞きはじめる／聞き終わって送る。"""
        if self.picking:
            return
        if self.brain is None:
            self.say(self.mood, "まだ起きていません。もう少し待ってください")
            return
        if self._listening:
            self._listen_end()
        else:
            self._listen_start()

    def typed_request(self) -> None:
        """文字で頼む・言う（右クリックから）。"""
        if self.brain is None:
            return
        if self.busy:
            self.say(self.mood, "なんでしょう？（いまの仕事への一言）", entry=True,
                     buttons=(("送る", self._sent), *self.running_buttons()))
        else:
            self.say("ask", "何をしましょう？", entry=True, note=VOICE_REQUEST,
                     buttons=(("送る", self._sent), ("やめる", self._cancel_entry)))

    def _sent(self) -> None:
        text = self.entry.get().strip() if self.entry is not None else ""
        if not text:
            return
        self._give_back_focus()
        self.route(text)

    def _cancel_entry(self) -> None:
        self._give_back_focus()
        if self.waiting is not None:
            return
        if self.busy:
            self.say(ACT, "仕事をしています", buttons=self.running_buttons())
        else:
            self.say(IDLE, "")

    def _give_back_focus(self) -> None:
        win32.can_type(self.bubble, False)
        hwnd, self.before_input = self.before_input, 0
        win32.bring(hwnd)

    # ------------------------------------------------------------------
    # 声（クリックで聞きはじめ、もう一度クリックで送る）
    # ------------------------------------------------------------------

    def _listen_start(self) -> None:
        if not self.brain.hears:
            self.say("ask", f"いまの頭（{self.model}）は声を聞けず、声を聞く係（gemma）も"
                     "まだ起きていません。文字で書いてください。",
                     entry=True, buttons=(("送る", self._sent), ("やめる", self._cancel_entry)))
            return
        from r10.audio import Microphone, NoMicrophone

        try:
            self._mic = self._mic or Microphone()
            self._mic.start()
        except NoMicrophone as exc:
            self.say(OOPS, str(exc).splitlines()[0])
            return
        self._listening = True
        self._mood_before, self.mood = self.mood, "listen"
        self.hear("（聞いています… 話し終わったら、もう一度わたしをクリックしてください）",
                  buttons=(("やめる", lambda: self._listen_end(send=False)),))
        self._listen_job = self.root.after(LISTEN_LIMIT * 1000, self._listen_end)

    def _listen_end(self, *, send: bool = True) -> None:
        if not self._listening:
            return
        self._listening = False
        if self._listen_job is not None:
            self.root.after_cancel(self._listen_job)
            self._listen_job = None
        wav = self._mic.stop() if self._mic else b""
        self.mood = self._mood_before
        if not send:
            self.hear(f"「{self.heard_text}」" if self.heard_text else "")
            return
        self.hear("（聞き取っています…）")

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            text = self.brain.transcribe(wav)
            if text:
                self.post(lambda: self.route(text))
            else:
                self.post(lambda: self.hear("（聞き取れませんでした。もう一度わたしをクリックして"
                                            "話してください）"))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # 言われたこと・指されたことの行き先
    # ------------------------------------------------------------------

    def route(self, text: str) -> None:
        """人の言葉。答え待ちなら答え、仕事中なら一言、暇なら新しい依頼。"""
        self.last_active = time.monotonic()
        self._give_back_focus()
        self.heard_text = text
        self.hear(f"「{text}」")
        self.add_talk("人", text)
        if self.waiting is not None:
            wait, self.waiting = self.waiting, None
            self.say(THINK, "わかりました")
            wait.give(text)
            return
        if self.busy:
            if said(text, STOP_SAID):
                self.halt()
                return
            if said(text, WAIT_SAID):
                if not self.paused:
                    self.pause()
                return
            with self.remarks_lock:
                self.pending_remarks.append(text)
            self.say(self.mood, "わかりました。次の一手で考えます", buttons=self.running_buttons())
            return
        if self.dreaming:
            self.say("sleep", "記憶を整理しているところです。終わったら呼んでください")
            return
        if self.benching:
            self.say(self.mood, "クリック性能テストの最中です。終わってから頼んでください")
            return
        self.understand(text)

    # ------------------------------------------------------------------
    # 会話としてつなぐ（D-074）
    # ------------------------------------------------------------------

    def add_talk(self, who: str, text: str) -> None:
        """人とのさっきまでの話に 1 行足す（次の依頼・振り分け・返事に渡す）。"""
        if not text:
            return
        self.talk.append(f"{who}: {text}")
        del self.talk[:-TALK_KEEP]

    def understand(self, text: str) -> None:
        """話しかけを振り分ける: 新しい作業／続き／話／メモ／教え始め／覚えて／止めて。"""
        from r10.loop.brain import TASK

        if self.brain is None:
            self.say(self.mood, "まだ起きていません。もう少し待ってください")
            return
        self.say(THINK, "どういうことか考えています")

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            from r10.judge.backend import JudgeGone

            try:
                intent = self.brain.classify(text, self.talk[:-1],
                                             teaching=self.teaching is not None)
            except JudgeGone as exc:  # 頭が落ちて、立て直せなかった
                first = (str(exc).splitlines() or [""])[0]
                self.post(lambda: self.say(
                    OOPS, "頭（モデル）につながりません。右クリックの「頭（ロードセット）」から"
                          f"起こし直してください（{first}）"))
                return
            except Exception:  # noqa: BLE001 - 振り分けられなければ作業として受ける
                self._log(traceback.format_exc())
                intent = None
            self.post(lambda: self._dispatch(intent.kind if intent else TASK, text,
                                             intent.margin if intent else 9.0))

        threading.Thread(target=work, daemon=True).start()

    def _dispatch(self, kind: str, text: str, margin: float = 9.0) -> None:
        from r10.loop import brain as B

        self.memory.write("said", text=text, intent=kind, margin=round(margin, 2))
        if margin < UNSURE and kind in (B.TASK, B.CHAT, B.NOTE, B.CONTINUE):
            # 作業か話かで迷った。当てずっぽうで画面を触らず、人に選んでもらう
            self.say(ASKING, "作業として頼んでいますか？",
                     buttons=(("作業として", lambda: self._dispatch(B.TASK, text)),
                              ("さっきの続き", lambda: self._dispatch(B.CONTINUE, text)),
                              ("話として", lambda: self._dispatch(B.CHAT, text)),
                              ("メモとして", lambda: self._dispatch(B.NOTE, text))))
            return
        if kind == B.TASK:
            self.start_errand(text)
        elif kind == B.CONTINUE:
            if self.last_request:
                self.start_errand(f"{self.last_request}（続き: {text}）",
                                  earlier=self.last_history)
            else:
                self.start_errand(text)
        elif kind == B.CHAT:
            self.chat(text)
        elif kind == B.NOTE:
            self.memory.write("note", text=text)
            self.say(HAPPY, "メモしました。あとで記憶を整理するときに読みます")
            self.add_talk(CHARACTER_NAME, "メモしました")
        elif kind == B.TEACH_START:
            self.begin_teaching()
        elif kind == B.TEACH_END:
            self.finish_teaching()
        else:  # 止めて（何も走っていない）
            self.say(IDLE, "いまは何もしていません")

    def chat(self, text: str) -> None:
        """作業ではない話しかけに、画面を触らずに答える。"""
        self.say(THINK, "考えています")

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            from r10.loop.pointer import png_of

            try:
                frame = self.eyes()
                screen = png_of(frame.image, getattr(self.pointer, "shown", 0) or 1280)
            except Exception:  # noqa: BLE001 - 画面が撮れなくても答える
                screen = None
            reply = self.brain.reply(text, self.talk[:-1], self.memory.tree().render(), screen)
            answer = reply.text or "（うまく答えられませんでした）"

            def over():
                from r10.loop.brain import TASK

                if reply.work:
                    # 話と振り分けたが、返事を作る段で作業の頼みだと分かった。返事だけして
                    # 何もしないのではなく、作業として受け直す（D-076）
                    self.memory.write("chat", text=text, answer="", rerouted=True)
                    self._dispatch(TASK, text)
                    return
                self.add_talk(CHARACTER_NAME, answer)
                self.memory.write("chat", text=text, answer=answer)
                self.say(IDLE, answer)

            self.post(over)

        threading.Thread(target=work, daemon=True).start()

    # -- 教える時間 ------------------------------------------------------------

    def begin_teaching(self) -> None:
        """教える時間: 一手ずつ確かめながら進め、最後に名前を付けた手順として覚える。"""
        self.teaching = {"started": datetime.now().isoformat(timespec="seconds"),
                         "errands": [], "step_mode": self.step_mode}
        self.step_mode = True
        self.memory.write("teach_start")
        self.say(HAPPY, "教える時間です。やってほしいことを一つずつ言ってください。"
                 "一手ずつ確かめながら進めます。終わったら「覚えて」と言ってください")
        self.add_talk(CHARACTER_NAME, "教える時間を始めました")

    def finish_teaching(self) -> None:
        if self.teaching is None:
            self.say(IDLE, "いまは教わっていません。「今から教えるね」で始められます")
            return
        steps = [line for _request, did in self.teaching["errands"] for line in did]
        if not steps:
            def keep() -> None:
                self.say(IDLE, "続けます。やってほしいことを言ってください")

            self.say(ASKING, "まだ何も教わっていません。教える時間をやめますか？",
                     buttons=(("やめる", self._end_teaching), ("続ける", keep)))
            return
        first = self.teaching["errands"][0][0]

        def named(name: str | None) -> None:
            if not name:
                self.say(ASKING, "名前が無いと覚えられません。もう一度「覚えて」と言ってください")
                return
            count = self.memory.learn_procedure(
                name, steps, note=f"{self.teaching['started'][:10]} に教わった（最初の依頼: {first}）")
            self.memory.write("procedure", name=name, steps=steps)
            self._end_teaching(silent=True)
            self.say(HAPPY, f"「{name}」として覚えました（{count} 手）。次からは名前で頼めます")
            self.add_talk(CHARACTER_NAME, f"「{name}」として覚えました")

        self.ask_text(f"教わった {len(steps)} 手に名前を付けてください（例: {first}）", named)

    def _end_teaching(self, silent: bool = False) -> None:
        if self.teaching is not None:
            self.step_mode = self.teaching["step_mode"]
        self.teaching = None
        self.memory.write("teach_end")
        if not silent:
            self.say(IDLE, "教える時間を終えました")

    def point_at(self, point: Pointed) -> None:
        """クリックで指された場所と押し方。答え待ちなら答えに、仕事中なら次の一手の前に押す。"""
        self.last_active = time.monotonic()
        answer = point.text()
        how = point.kind or "クリック"
        self.hear(f"（{how}で指しました {point.point}）")
        if self.waiting is not None:
            wait, self.waiting = self.waiting, None
            self.say(THINK, "そこですね")
            wait.give(answer)
            return
        if self.busy:
            with self.remarks_lock:
                self.pending_remarks.append(answer)
            self.say(self.mood, f"そこを{how}します", buttons=self.running_buttons())

    def teach_by_click(self) -> None:
        self.pick_point(lambda point: point is not None and self.point_at(point))

    def pick_point(self, done: Callable[[Pointed | None], Any]) -> None:
        """画面を少し暗くして、押してほしいところを**押してほしい押し方で**指してもらう。

        左クリックなら左クリック、右クリックなら右クリック、ダブルクリックなら
        ダブルクリックを R10 がする。やめるのは Esc か、上の帯の「やめる」。

        前は 3・2・1 と数えてカーソルの場所を取っていた。数えている間カーソルを
        動かせず、どこを取られたかも分からなかった（2026-10-04 の利用者の声）。
        右クリックを「やめる」にしていたので、右クリックを教えられなかった（同）。
        """
        if self.picking:
            return
        self.picking = True
        if not self.before_input:
            self.before_input = win32.foreground()
        width, height = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        veil = tk.Toplevel(self.root)
        veil.overrideredirect(True)
        veil.attributes("-topmost", True)
        veil.attributes("-alpha", 0.25)
        veil.configure(bg="#000000", cursor="crosshair")
        veil.geometry(f"{width}x{height}+0+0")
        banner = self._floating()
        strip = tk.Frame(banner, bg=ACCENT)
        strip.pack()
        tk.Label(strip, text="押してほしいところを、押してほしい押し方で指してください"
                 "（クリック・右クリック・ダブルクリック）", bg=ACCENT, fg="white",
                 font=("Yu Gothic UI", 12, "bold"), padx=16, pady=8).pack(side="left")
        cancel = tk.Button(strip, text="やめる（Esc）", font=FONT, relief="flat", bg="#eef2f7",
                           cursor="hand2")
        cancel.pack(side="left", padx=(0, 10))
        banner.update_idletasks()
        banner.geometry(f"+{(width - banner.winfo_reqwidth()) // 2}+40")
        win32.no_taskbar(banner)
        if self.capturable:
            for window in (veil, banner):
                win32.exclude_from_capture(window)
        pending: dict[str, Any] = {}

        def finish(point: Pointed | None) -> None:
            if not self.picking:
                return
            self.picking = False
            if pending.get("job"):
                self.root.after_cancel(pending["job"])
            veil.destroy()
            banner.destroy()
            self._give_back_focus()
            if point is not None:
                self.show_marker(point.point)
                self.root.after(900, self.hide_marker)
            done(point)

        def single(event) -> None:
            # ダブルクリックの 1 回目かもしれないので、少し待ってから決める
            if pending.get("job"):
                return
            spot = Pointed(event.x_root, event.y_root)
            pending["job"] = self.root.after(DOUBLE_WAIT, lambda: finish(spot))

        def double(event) -> None:
            finish(Pointed(event.x_root, event.y_root, DOUBLE_CLICK))

        cancel.configure(command=lambda: finish(None))
        veil.bind("<ButtonRelease-1>", single)
        veil.bind("<Double-Button-1>", double)
        veil.bind("<ButtonRelease-3>", lambda e: finish(Pointed(e.x_root, e.y_root, RIGHT_CLICK)))
        veil.bind("<Escape>", lambda _e: finish(None))
        veil.focus_force()

    def start_errand(self, request: str, *, earlier: list[str] | None = None) -> None:
        self.busy = True
        self.paused = False
        self.stop.clear()
        with self.remarks_lock:
            self.pending_remarks.clear()
        from r10.input import Hands

        self.steplog.clear()
        if self.prefs.steplog and not self.hidden:
            self.steplog.show()
            self._layout()
        agent = Agent(brain=self.brain, pointer=self.pointer, memory=self.memory,
                      window=Bridge(self), eyes=self.eyes, hands=Hands(),
                      finished_margin=self.finished_margin())
        talk = list(self.talk)

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            try:
                done = agent.run(request, earlier=earlier or (), talk=talk)
            except Exception as exc:  # noqa: BLE001
                self._log(traceback.format_exc())
                done, message = None, f"止まりました: {exc}"
                self.post(lambda: self.say(OOPS, message))
            self.post(lambda: self._errand_over(done, request))

        threading.Thread(target=work, daemon=True).start()

    def finished_margin(self) -> float:
        """「済んだか」の基準: クリック性能テストで測った値があればそれ、無ければロードセットの値。"""
        from r10 import clickbench
        from r10.loop.agent import FINISHED

        if self.loadset is None:
            return FINISHED
        measured = clickbench.recommended_margin(self.loadset.id)
        return measured if measured is not None else self.loadset.finished_margin

    def _errand_over(self, done, request: str = "") -> None:
        Pet._restore_input(self)
        self.busy = False
        self.paused = False
        self.waiting = None
        self.verdict = self.announcing = None
        self.stage.clear()
        self.last_active = time.monotonic()
        if done is not None:
            mood = {"done": HAPPY, "stopped": IDLE}.get(done.status, OOPS)
            self.say(mood, done.report)
            self.add_talk(CHARACTER_NAME, done.report)
            # 2026-10-06、仕事中に対象を訂正しても「続き」で最初の対象へ戻る道を直す（D-079）。
            self.last_request = getattr(done, "request", "") or request
            self.last_history = list(done.history)
            if self.teaching is not None:
                did = [line for line in done.history if line[:1].isdigit() or
                       line.startswith("人が教えた場所")]
                self.teaching["errands"].append((self.last_request, did))
                self.say(mood, done.report + "\n（教わっています。次を言うか、終わったら「覚えて」）")
        self.root.after(12_000, lambda: (not self.busy and self.waiting is None
                                         and self.mood in (HAPPY, IDLE, OOPS)
                                         and self.say(IDLE, "")))

    def halt(self) -> None:
        self.stop.set()
        Pet._restore_input(self)
        self.paused = False
        wait, self.waiting = self.waiting, None
        if wait is not None:
            wait.give(None)
        verdict, self.verdict, self.announcing = self.verdict, None, None
        if verdict is not None:
            verdict.give("stop")
        self.stage.clear()
        self._give_back_focus()
        self.say(IDLE, "止めます")

    # ------------------------------------------------------------------
    # 目
    # ------------------------------------------------------------------

    def eyes(self) -> Frame:
        from r10.screen import capture

        if self.capturable:
            got = capture()
            return Frame(got.image, got.origin)
        self.call(self._hide_all)
        time.sleep(0.15)
        try:
            got = capture()
        finally:
            self.call(self._show_all)
        return Frame(got.image, got.origin)

    def _hide_all(self) -> None:
        self._was_shown = [w for w in (self.body, self.bubble, self.heard) if self.shown.get(w)]
        self._was_shown.append(self.stage.win)  # 一手の印も撮らない
        if self.steplog.visible:
            self._was_shown.append(self.steplog.win)
        self._alpha = {w: float(w.attributes("-alpha")) for w in self._was_shown}
        for w in self._was_shown:
            w.attributes("-alpha", 0.0)

    def _show_all(self) -> None:
        for w in getattr(self, "_was_shown", []):
            w.attributes("-alpha", self._alpha.get(w, 1.0))

    def show_marker(self, point: tuple[int, int]) -> None:
        self._keep_clear(point)
        self.stage.point(point)

    def show_look(self, frame, area, note: str) -> None:
        """見ているもの: 吹き出しに画面の縮小（注目範囲を赤枠）、画面に青い破線の枠。"""
        self._restore_input()
        self.stage.area(area, note if area else "")
        if area is None:
            self.stage.clear("plan")  # 新しい画面を見始めたら、前の一手の印は消す
        picture = None
        try:
            from PIL import ImageDraw

            picture = frame.image.convert("RGB")
            picture.thumbnail((280, 158))
            if area is not None:
                scale = picture.width / frame.image.width
                ox, oy = frame.origin
                x1, y1, x2, y2 = area
                ImageDraw.Draw(picture).rectangle(
                    ((x1 - ox) * scale, (y1 - oy) * scale, (x2 - ox) * scale,
                     (y2 - oy) * scale), outline="#e5484d", width=2)
        except Exception:  # noqa: BLE001 - 縮小が作れなくても文は出す
            picture = None
        self.say(THINK, note, picture=picture, buttons=self.running_buttons())

    def _keep_clear(self, point: tuple[int, int]) -> None:
        """押す場所にペットや吹き出し・記録帳が重なっていたら、反対の隅へ逃げる。"""
        x, y = point
        windows = [self.body, self.bubble, self.heard]
        if self.steplog.visible:
            windows.append(self.steplog.win)
        for w in windows:
            if w is not self.steplog.win and not self.shown.get(w):
                continue
            if w.winfo_x() - 8 <= x <= w.winfo_x() + w.winfo_width() + 8 and \
               w.winfo_y() - 8 <= y <= w.winfo_y() + w.winfo_height() + 8:
                left, top, right, bottom = win32.work_area()
                bx = left + 24 if self.body.winfo_x() > (left + right) // 2 else right - SIDE - 24
                self.body.geometry(f"+{bx}+{bottom - SIDE - 16}")
                self._layout()
                return

    def _prepare_input(self, plan) -> None:
        """承認した後だけ、R10の表示を入力先から外す（Tkの糸）。"""
        self._restore_input()
        self.stage.hide_for_input()
        self._input_heard = bool(self.shown.get(self.heard))
        self._input_steplog = self.steplog.visible
        self._hide(self.bubble)
        self._hide(self.heard)
        if self._input_steplog:
            self.steplog.hide()
        self._give_back_focus()
        self.root.update_idletasks()
        self._log(f"一手{plan.step}: 入力前に予告と吹き出しを退避しました ({plan.do})")

    def _restore_input(self) -> None:
        """記録・見直し・終了のどの道でも、一時退避した表示を戻す。"""
        # 2026-10-06、承認後の訂正では入力も記録も行わないため、記録だけで戻さない。
        if self.__dict__.pop("_input_steplog", False):
            if not self.hidden and self.prefs.steplog:
                self.steplog.show()
        if self.__dict__.pop("_input_heard", False):
            self._show(self.heard)

    # ------------------------------------------------------------------
    # 頭（ロードセット: どのモデルを、どう読み込んで、どう使うか。D-073）
    # ------------------------------------------------------------------

    def loadsets(self) -> list:
        from r10 import loadsets as L

        return [ls for ls in L.load_all(self.workspace) if ls.pet_compatible and ls.backend == "llama"]

    def models(self) -> list:
        """この PC にあるモデル（献立を開くたびに探さないよう、覚えておく）。"""
        from r10.judge.server import find_models

        if self._models is None:
            try:
                self._models = find_models()
            except Exception:  # noqa: BLE001
                self._models = []
        return self._models

    def _chosen(self):
        """起こすロードセット: 前に選んだもの → すすめる順（Qwen3.6 速さ優先から）→
        前の r10 の設定のモデルに合うもの（自分で足した組だけの PC）→ 先頭。"""
        from r10 import loadsets as L
        from r10.judge.server import Settings

        usable = [ls for ls in self.loadsets() if ls.resolve(self.models())]
        chosen = next((ls for ls in usable if ls.id == self.prefs.loadset), None)
        return chosen or L.recommended(usable) or L.default_for(Settings.load().model, usable) \
            or (usable[0] if usable else None)

    def _wake(self, loadset=None) -> None:
        from r10.judge import use_server
        from r10.judge.backend import JudgeUnavailable
        from r10.loop.brain import Brain

        chosen = loadset or self._chosen()
        if chosen is None:
            self.post(lambda: self.say(OOPS, "使えるロードセットがありません（目のあるモデルが"
                                       "見つかりません）"))
            return
        model = chosen.resolve(self.models())
        if model is None:
            self.post(lambda: self.say(OOPS, f"「{chosen.name}」のモデル（{chosen.model}）が"
                                       "この PC に見つかりません"))
            return
        try:
            server = use_server(chosen.server(model))
            self.post(lambda: self.say("load", f"{chosen.name} を読み込んでいます…"
                                       "（大きなモデルは数分）"))
            # 聞いている最中に頭（llama-server）が落ちたら、立て直して同じ問いを聞き直す。
            # そのあいだ黙っていると止まったように見えるので、吹き出しで知らせる（D-075）
            server.on_revive = lambda: self.post(lambda: self.say(
                "load", f"頭（{chosen.name}）が落ちたので、立て直しています…（1 分ほど）"
                "\n立て直したら、同じところから続けます",
                buttons=self.running_buttons() if self.busy else ()))
            backend = server.ensure(log=self._log)
        except JudgeUnavailable as exc:
            message = str(exc).splitlines()[0]
            self.post(lambda: self.say(OOPS, f"頭（{chosen.name}）を起こせませんでした: {message}"))
            return
        brain = Brain(backend)
        if not brain.hears:
            threading.Thread(target=self._grow_ears, args=(brain,), daemon=True).start()
        else:
            self._drop_ears()
        pointer = chosen.pointer(brain)

        def ready():
            self.brain, self.pointer, self.loadset = brain, pointer, chosen
            self.model = chosen.name
            self.prefs.loadset = chosen.id
            self.prefs.save()
            ears = "" if brain.hears else "（この頭は声を聞けないので、声を聞く係を CPU で起こしています）"
            self.say(IDLE, "お待たせしました。わたしをクリックすると聞きはじめ、もう一度クリック"
                     "すると送ります。右クリックから文字でも頼めます。" + ears)
            self.root.after(9000, lambda: self.mood == IDLE and not self.busy
                            and self.waiting is None and self.say(IDLE, ""))

        self.post(ready)

    def _grow_ears(self, brain) -> None:
        """耳の無い頭のために、声を起こすだけの gemma を CPU で立てる。

        GPU は頭（大きなモデル）が使い切っているので、耳は GPU を見ないで動かす
        （``CUDA_VISIBLE_DEVICES=-1``）。数秒の声なら CPU で間に合う。
        """
        from r10.judge.backend import JudgeUnavailable
        from r10.judge.server import Server, Settings

        found = next((m for m in self.models() if m.sees and any(
            key in m.path.name.lower() for key in EARS)), None)
        if found is None:
            return
        settings = Settings(url=EARS_URL, model=str(found.path), mmproj=str(found.mmproj),
                            layers=0, context=4096)
        server = Server(settings, env={"CUDA_VISIBLE_DEVICES": "-1"})
        try:
            ears = server.ensure(timeout=600, log=self._log)
        except JudgeUnavailable as exc:
            self._log(f"耳を立てられませんでした: {exc}")
            return
        self.ears_server = server
        brain.ears = ears
        self._log(f"耳: {found.name}（CPU）")

    def _drop_ears(self) -> None:
        server, self.ears_server = getattr(self, "ears_server", None), None
        if server is not None:
            server.stop()

    def switch_loadset(self, loadset) -> None:
        """頭を、別のロードセット（モデルと読み込み方）に替える。"""
        if self.busy or self.benching:
            self.say(self.mood, "仕事（かテスト）が終わってから切り替えます")
            return
        self.brain = self.pointer = None
        self.model = ""
        self.say("load", f"{loadset.name} に切り替えています…")
        threading.Thread(target=self._wake, args=(loadset,), daemon=True).start()

    def open_loadsets(self) -> None:
        from r10 import loadsets as L

        folder = self.workspace / L.FOLDER
        folder.mkdir(exist_ok=True)
        sample = folder / "例.json.txt"
        if not sample.exists():
            sample.write_text(json.dumps(next(ls for ls in L.BUILTIN
                                              if ls.id == "qwen36-35b-fast").as_json()
                                         | {"id": "my-qwen", "name": "Qwen（自分の設定）"},
                                         ensure_ascii=False, indent=1)
                              + "\n// 名前を「○○.json」にすると、献立に並びます\n",
                              encoding="utf-8")
        self._models = None  # 新しいモデルを置いたかもしれない
        os.startfile(folder)  # noqa: S606 - 手元のフォルダを開くだけ

    # ------------------------------------------------------------------
    # クリック性能テスト（D-073）
    # ------------------------------------------------------------------

    def run_clickbench(self, *, quick: bool = False, every: bool = False, only: str = "") -> None:
        """いまの頭で（``every`` ならこの PC の全部のロードセットで順に）押す力を測る。

        ``only="done"`` なら、済んだかの見分けだけを測る（終わりどきの基準を決める。D-074）。
        """
        from r10 import clickbench

        if self.benching or self.busy or self.dreaming:
            self.say(self.mood, "いまは測れません（仕事・夢・テストの最中です）")
            return
        if not every and (self.brain is None or self.loadset is None):
            self.say(self.mood, "頭が起きてから測ります")
            return
        if self.hidden:
            self.show_pet()
        self.benching = True
        self.stop.clear()
        original = self.loadset
        chosen = [ls for ls in self.loadsets() if ls.resolve(self.models())] if every \
            else [self.loadset]
        total = clickbench.count(quick, only)
        if not total:
            self.benching = False
            self.say(OOPS, "測る問題がありません（標準の画面を描き直してください: "
                           "python -m r10.cli clickbench build）")
            return
        state = {"hits": 0, "points": 0, "dones": 0, "right": 0}

        def progress(n, all_, record, name):
            if record["type"] == "point" and record["set"] == clickbench.STANDARD:
                state["points"] += 1
                state["hits"] += int(record["hit"])
            if record["type"] in ("done", "talk"):
                state["dones"] += 1
                state["right"] += int(record["hit"])
            part = {"done": "済んだかの見分け", "talk": "話しかけの振り分け"}.get(only, "")
            score = (f"{part} {state['right']}/{state['dones']}" if only
                     else f"指す力（標準）{state['hits']}/{state['points']}")
            text = (f"クリック性能テスト（{name}{'・手早く' if quick else ''}"
                    f"{'・' + part + 'だけ' if only else ''}）\n{n}/{all_} 問　{score}")
            self.post(lambda: self.say("act", text, buttons=(("■ 止める", self.halt),)))

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            folders = []
            try:
                for index, loadset in enumerate(chosen):
                    if self.stop.is_set():
                        break
                    state.update(hits=0, points=0, dones=0, right=0)
                    name = f"{loadset.name}" + (f" {index + 1}/{len(chosen)}" if every else "")
                    self.post(lambda n=name: self.say("load", f"{n} を用意しています…"))
                    if every:
                        self.brain = self.pointer = None
                    folders.append(clickbench.measure(
                        loadset, brain=None if every else self.brain, quick_only=quick,
                        only=only, progress=lambda n, a, r, nm=name: progress(n, a, r, nm),
                        stop=self.stop.is_set, log=self._log))
            except Exception as exc:  # noqa: BLE001
                self._log(traceback.format_exc())
                message = f"テストが止まりました: {exc}"
                self.post(lambda: self.say(OOPS, message))
            self.post(lambda: self._bench_over(folders, total, every, original))

        threading.Thread(target=work, daemon=True).start()

    def _bench_over(self, folders, total, every, original) -> None:
        from r10 import clickbench

        self.benching = False
        lines = []
        for folder in folders:
            data = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            standard = data["summary"].get(clickbench.STANDARD, {})
            task = data["summary"].get("依頼", {})
            done = data["summary"].get("済んだか", {})
            name = data["meta"]["loadset"]["name"]
            if standard:
                lines.append(f"{name}: 指す力 {standard.get('hits')}/"
                             f"{standard.get('n')}・依頼から押す {task.get('hits', '—')}/"
                             f"{task.get('n', '—')}・1 か所 {standard.get('sec_mean')} 秒")
            if done:
                lines.append(f"{name}: 済んだかの見分け {done.get('hits')}/{done.get('n')}"
                             f"・終わりどきの基準 {done.get('recommended')}（次の依頼から使います）")
            talk = data["summary"].get(clickbench.TALK_KEY, {})
            if talk:
                lines.append(f"{name}: 話しかけの振り分け {talk.get('hits')}/{talk.get('n')}"
                             f"・迷わずに取り違えた {talk.get('wrong_sure')}")
        if folders:
            # 測った回を、ほかのロードセットの結果と横並びにした表を開く
            self.say(HAPPY, "測りました。ほかの頭と比べた表を開きます\n" + "\n".join(lines))
            clickbench.open_page(clickbench.write_compare())
        if every and original is not None:
            self.switch_loadset(original)  # 元の頭に戻す

    def open_bench_results(self) -> None:
        from r10 import clickbench

        clickbench.open_page(clickbench.write_compare())

    # ------------------------------------------------------------------
    # 献立（通知領域のアイコンの右クリック・ペットの右クリックで同じもの）
    # ------------------------------------------------------------------

    def menu_items(self, *, tray: bool) -> list:
        """献立の中身。``tray`` のときは、押されたら Tk の糸へ渡すように包む。"""
        from r10 import clickbench
        from r10.pet.tray import SEPARATOR, MenuItem

        wrap = (lambda fn: (lambda: self.post(fn))) if tray else (lambda fn: fn)
        ready = self.brain is not None and not self.busy and not self.benching
        heads = []
        groups = {}
        available_groups = set()
        models = self.models()
        for ls in self.loadsets():
            usable = ls.resolve(models) is not None
            group_name = ls.menu_group
            label = (ls.preset if group_name and ls.builtin else ls.name) + \
                ("" if usable else "（この PC にモデルがありません）")
            item = MenuItem(label, wrap(lambda x=ls: self.switch_loadset(x)),
                            checked=self.loadset is not None and ls.id == self.loadset.id,
                            enabled=usable and not self.busy and not self.benching)
            if not group_name:
                heads.append(item)
                continue
            # 2026-10-06、量子化と運用設定を取り違えないよう、ペットと通知領域で同じ入れ子にする。
            if group_name not in groups:
                groups[group_name] = MenuItem(group_name, children=[], enabled=False)
                heads.append(groups[group_name])
            group = groups[group_name]
            if usable:
                available_groups.add(group_name)
            group.children.append(item)
            group.checked = group.checked or item.checked
            group.enabled = group.enabled or item.enabled
        for name, group in groups.items():
            if name not in available_groups:
                group.label += "（この PC にモデルがありません）"
        heads += [SEPARATOR, MenuItem("ロードセットのフォルダを開く（自分の組を足す）",
                                      wrap(self.open_loadsets))]

        def guess(quick: bool) -> str:
            minutes = clickbench.estimate_minutes(self.loadset.id, quick) \
                if self.loadset is not None else None
            return f"約 {minutes:g} 分" if minutes else "時間は初回に分かります"

        bench = [
            MenuItem(f"いまの頭で測る（{clickbench.count()} 問・{guess(False)}）",
                     wrap(lambda: self.run_clickbench()), enabled=ready),
            MenuItem(f"手早く測る（{clickbench.count(True)} 問・{guess(True)}）",
                     wrap(lambda: self.run_clickbench(quick=True)), enabled=ready),
            MenuItem("この PC の全部のロードセットで順に測る（時間がかかります）",
                     wrap(lambda: self.run_clickbench(every=True)),
                     enabled=not self.busy and not self.benching),
            MenuItem(f"済んだかの見分けだけ測る（{clickbench.count(only='done')} 問・"
                     "終わりどきの基準を決める）",
                     wrap(lambda: self.run_clickbench(only="done")),
                     enabled=ready and clickbench.count(only="done") > 0),
            MenuItem(f"話しかけの振り分けだけ測る（{clickbench.count(only='talk')} 問・1 分ほど）",
                     wrap(lambda: self.run_clickbench(only="talk")),
                     enabled=ready and clickbench.count(only="talk") > 0),
            SEPARATOR,
            MenuItem("結果を見る（ロードセットを横並びで比べる）", wrap(self.open_bench_results)),
            MenuItem("■ 測るのを止める", wrap(self.halt), enabled=self.benching),
        ]
        items = []
        if tray:
            items += [MenuItem("表示する" if self.hidden else "隠す", wrap(self.toggle_hidden)),
                      MenuItem("右下に呼び戻す", wrap(self.recall)), SEPARATOR]
        else:
            if self.busy:
                items += [MenuItem("■ 止める", self.halt), MenuItem("文字で言う", self.typed_request),
                          MenuItem("クリックで教える（そこを押してもらう）", self.teach_by_click)]
            else:
                items += [MenuItem("文字で頼む", self.typed_request,
                                   enabled=self.brain is not None and not self.benching)]
            items.append(SEPARATOR)
        if self.busy:
            items.append(MenuItem("▶ 続ける" if self.paused else "⏸ 一時停止",
                                  wrap(self.resume if self.paused else self.pause)))
        # 一手ずつ見せる・教える（D-074）
        teaching = self.teaching is not None
        items += [
            MenuItem("一手ずつ確かめる（「やって」と言うまで動かない）",
                     wrap(lambda: self.set_step_mode(not self.step_mode)),
                     checked=self.step_mode, enabled=not teaching),
            MenuItem("一手の記録を出す", wrap(lambda: self.set_steplog(not self.prefs.steplog)),
                     checked=self.prefs.steplog),
            MenuItem("教える時間を終える（覚えて）" if teaching else "教える時間を始める",
                     wrap(self.finish_teaching if teaching else self.begin_teaching),
                     enabled=self.brain is not None and not self.busy and not self.benching),
            SEPARATOR]
        head_name = self.loadset.name if self.loadset is not None else "（起きていません）"
        items += [MenuItem(f"頭（ロードセット）: {head_name}", children=heads),
                  MenuItem("クリック性能テスト", children=bench)]
        if not tray:
            speeds = [MenuItem(label, (lambda s=seconds: self._speed(s)),
                               checked=abs(self.prefs.preview - seconds) < 0.01)
                      for label, seconds in SPEEDS]
            items += [MenuItem("押す前に見せる時間", children=speeds), SEPARATOR,
                      MenuItem("覚えていることを見る", self.show_memory),
                      MenuItem("夢を見る（記憶を整理する）", self.dream_now),
                      MenuItem("前の R10 のスキルを記憶に入れる", self.seed), SEPARATOR,
                      MenuItem(f"隠す（通知領域の{CHARACTER_NAME}のアイコンから戻せます）", self.hide_pet)]
        items += [SEPARATOR, MenuItem("終わる", wrap(self.quit))]
        return items

    def _menu(self, event) -> None:
        """ペットの右クリック。通知領域のアイコンと同じ献立を Tk で出す。"""
        menu = self._tk_menu(self.menu_items(tray=False))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _tk_menu(self, items, parent=None) -> tk.Menu:
        menu = tk.Menu(parent or self.root, tearoff=False, font=FONT)
        for item in items:
            if not item.label:
                menu.add_separator()
            elif item.children:
                menu.add_cascade(label=("● " if item.checked else "") + item.label,
                                 menu=self._tk_menu(item.children, menu),
                                 state="normal" if item.enabled else "disabled")
            else:
                menu.add_command(label=("● " if item.checked else "　 ") + item.label,
                                 command=item.action,
                                 state="normal" if item.enabled else "disabled")
        return menu

    def _speed(self, seconds: float) -> None:
        self.prefs.preview = seconds
        self.prefs.save()
        self.say(IDLE, f"押す前に {seconds} 秒見せます")

    def show_memory(self) -> None:
        tree = self.memory.tree()
        win = tk.Toplevel(self.root)
        win.title(f"{CHARACTER_NAME}が覚えていること（読むだけ）")
        win.geometry("640x560")
        win.attributes("-topmost", True)
        head = tk.Frame(win)
        head.pack(fill="x", padx=10, pady=(10, 4))
        count = tree.root.count() - 1
        dreamed = self.memory.dreamed_at()
        tk.Label(head, font=FONT, justify="left", anchor="w", text=(
            f"節 {count} 個。最後に整理したのは "
            f"{dreamed:%m/%d %H:%M}" if dreamed else f"節 {count} 個。まだ整理していません")
            + "\nここは読むだけです。直したいことは、ペットに話しかけて教えてください。"
        ).pack(side="left")
        tk.Button(head, text="フォルダを開く", font=FONT,
                  command=lambda: os.startfile(self.memory.folder)
                  if self.memory.folder.exists() else None).pack(side="right")
        body = scrolledtext.ScrolledText(win, font=("Yu Gothic UI", 10), wrap="word")
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        body.insert("1.0", tree.render(budget=200_000) if count else "（まだ何も覚えていません）")
        body.configure(state="disabled")
        win32.exclude_from_capture(win)

    def dream_now(self, *, quiet: bool = False) -> None:
        from r10.loop.dream import dream

        if self.brain is None or self.busy or self.dreaming:
            if not quiet:
                self.say(self.mood, "いまは整理できません（仕事中か、頭が起きていません）")
            return
        self.dreaming = True
        self.say("sleep", "日誌を読み返して、記憶を整理しています…")

        @model_job(cancelled=lambda: self.stop.is_set())
        def work():
            try:
                got = dream(self.memory, self.brain.backend)
                text = got.describe()
                if got.changes:
                    text += "\n" + "\n".join(f"・{c}" for c in got.changes[:6])
                    if len(got.changes) > 6:
                        text += f"\n…ほか {len(got.changes) - 6} か所"
            except Exception as exc:  # noqa: BLE001
                self._log(traceback.format_exc())
                text = f"整理の途中で止まりました: {exc}"

            def over():
                self.dreaming = False
                self.last_active = time.monotonic()
                self.say(IDLE, text)

            self.post(over)

        threading.Thread(target=work, daemon=True).start()

    def _maybe_dream(self) -> None:
        self.root.after(60_000, self._maybe_dream)
        if on_demand():
            return  # An idle company never wakes the GPU for housekeeping.
        minutes = int(self.prefs.auto_dream or 0)
        if not minutes or self.busy or self.dreaming or self.waiting is not None:
            return
        if time.monotonic() - self.last_active < minutes * 60:
            return
        if not self.memory.entries(since=self.memory.dreamed_at(), limit=1):
            return
        self.dream_now(quiet=True)

    def seed(self) -> None:
        from r10.loop.dream import seed_from_old

        added = seed_from_old(self.memory, self.workspace)
        self.say(IDLE, f"前の R10 のスキル {added} 個を記憶に入れました" if added
                 else "入れるものがありませんでした（もう入っています）")

    def quit(self) -> None:
        self.stop.set()
        wait, self.waiting = self.waiting, None
        if wait is not None:
            wait.give(None)
        self._drop_ears()
        if self.tray is not None:
            self.tray.stop()
        self.root.after(200, self.root.destroy)

    def _log(self, text: str) -> None:
        try:
            folder = Path(os.environ.get("TEMP") or Path.home()) / "r10"
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "pet.log").open("a", encoding="utf-8") as sink:
                sink.write(f"{time.strftime('%H:%M:%S')} {text}\n")
        except OSError:
            pass

    def run(self) -> None:
        self.root.mainloop()


class Bridge:
    """ループから見た人の窓口（:class:`r10.loop.agent.Window`）。ループの糸から呼ばれる。"""

    def __init__(self, pet: Pet):
        self.pet = pet

    def show(self, mood: str, text: str = "") -> None:
        pet = self.pet
        def show_():
            pet._restore_input()
            pet.say(mood, text, buttons=pet.running_buttons() if mood in (THINK, ACT) else ())
        pet.post(show_)

    def ask(self, question: str, *, can_point: bool = False) -> str | None:
        """問いの吹き出し。打つ・クリックで指す・声（キャラクターをクリック）で答えられる。"""
        pet = self.pet
        wait = _Wait()

        def open_():
            pet._restore_input()
            pet.show_pet()  # 隠していても、聞くときは出てくる
            pet.waiting = wait
            pet.say(ASKING, question, entry=True, note=VOICE_ANSWER,
                    buttons=(("送る", pet._sent), ("クリックで指す", pet.teach_by_click),
                             ("■ 止める", pet.halt)))

        pet.post(open_)
        while not wait.event.is_set():
            if pet.stop.is_set():
                return None
            wait.event.wait(0.2)
        return wait.value

    def confirm(self, text: str, spot: Spot | None = None) -> bool:
        pet = self.pet
        wait = _Wait()

        def open_():
            pet._restore_input()
            pet.show_pet()
            pet.waiting = None
            if spot is not None:
                pet.show_marker(spot.point)
            pet.say(ASKING, text, buttons=(("はい", lambda: wait.give(True)),
                                           ("いいえ", lambda: wait.give(False))))

        pet.post(open_)
        while not wait.event.is_set():
            if pet.stop.is_set():
                wait.give(False)
            wait.event.wait(0.2)
        pet.post(pet.hide_marker)
        return bool(wait.value)

    def look(self, frame, area=None, note: str = "") -> None:
        pet = self.pet
        pet.post(lambda: pet.show_look(frame, area, note))

    def announce(self, plan) -> str:
        """一手を予告する（画面に一手の形・吹き出しに何をなぜ）。人の答えを返す。

        ふだんは見せる時間（既定 1.2 秒）が過ぎたらやる。そのあいだに「違う」「止める」
        「一時停止」を押せる。一手ずつ確かめるモードなら、「やって」を押すまで待つ。
        """
        from r10.loop.agent import GO, HALT

        pet = self.pet
        wait = _Wait()

        def open_():
            if pet.stop.is_set():
                wait.give(HALT)
                return
            pet._restore_input()
            pet.verdict, pet.announcing = wait, plan
            pet.stage.clear("area")  # 探し終えた。見ていた枠より、これからやる一手を目立たせる
            pet.stage.plan(plan)
            pet.show_plan()
            # 2026-10-06、承認ボタンを足す前の小さな吹き出しだけを避けていた（D-081）。
            # 最終的な表示位置で、押す場所が隠れていないか確かめる。
            pet.root.update_idletasks()
            if plan.point is not None:
                pet._keep_clear(plan.point)

        pet.call(open_)
        preview = max(0.0, float(pet.prefs.preview))
        deadline = time.monotonic() + preview
        stepwise = pet.step_mode
        while not wait.event.is_set():
            if pet.stop.is_set():
                wait.give(HALT)
                break
            if pet.step_mode != stepwise:  # 予告の途中で一手ずつ確かめるを入れた・切った
                stepwise = pet.step_mode
                deadline = time.monotonic() + preview
            if pet.paused or pet.picking:  # 一時停止・指している間は時間を数えない
                deadline = time.monotonic() + preview
            elif not stepwise and time.monotonic() >= deadline:
                wait.give(GO)
                break
            wait.event.wait(0.05)
        verdict = wait.value or HALT
        while verdict == GO and (pet.paused or pet.picking) and not pet.stop.is_set():
            time.sleep(0.05)
        if pet.stop.is_set():
            verdict = HALT
        def close_():
            pet.verdict = pet.announcing = None
            pet._log(f"一手{plan.step}: 予告への返答 {verdict} ({plan.do})")
            if verdict == GO and not pet.stop.is_set() and plan.do != "wait":
                # 2026-10-06、クリック時にも表示板を残していた。透過の成否に頼らず
                # Tkの糸で退避を終えてから、承認を入力の糸へ返す（D-081）。
                pet._prepare_input(plan)
            elif verdict != GO or pet.stop.is_set():
                pet.stage.clear("plan")
        pet.call(close_)
        time.sleep(0.05)
        return HALT if pet.stop.is_set() else verdict

    def record(self, step) -> None:
        pet = self.pet
        def record_():
            pet.steplog.put(step)
            pet._restore_input()
            pet._layout()
            # 2026-10-06、入力されたかと次の判断待ちを記録で区別できるようにする。
            # 同じ行の結果更新でも呼ばれるので、予告の吹き出しは書き換えない。
            pet._log(f"記録{step.n}: {step.do} {step.point} 結果={step.outcome or '未確認'}")
        pet.post(record_)

    def hold(self) -> bool:
        """一時停止のあいだ待つ。止められたら False。"""
        pet = self.pet
        while pet.paused and not pet.stop.is_set():
            time.sleep(0.2)
        return not pet.stop.is_set()

    def stopped(self) -> bool:
        return self.pet.stop.is_set()

    def remarks(self) -> list[str]:
        with self.pet.remarks_lock:
            out, self.pet.pending_remarks = list(self.pet.pending_remarks), []
        return out


def _rounded(canvas: tk.Canvas, x1, y1, x2, y2, r, **kw) -> None:
    points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
              x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    canvas.create_polygon(points, smooth=True, **kw)


def main(argv: list[str] | None = None) -> int:
    from r10.screen import ensure_dpi_aware

    argv = list(argv or [])
    workspace = Path(argv[0]) if argv else Path.cwd()
    if not win32.single_instance():
        from r10.pet.tray import recall_running

        if recall_running():
            print(f"{CHARACTER_NAME}はもう動いています。右下に呼び戻しました。")
        else:
            print(f"{CHARACTER_NAME}はもう動いています。")
        return 1
    ensure_dpi_aware()
    Pet(workspace).run()
    return 0
