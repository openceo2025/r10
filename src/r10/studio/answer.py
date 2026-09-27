"""人に聞く窓 — 依頼の途中で、r10 が分からなくなったときに出る 1 枚。

判定器が決められなかったとき、失敗のあと次をどうするか決めるとき、木を
書き換えてよいか確かめるとき。**聞き方は 1 つに揃えてある**——出る場所も
ボタンの並びも同じなら、人は毎回読み直さずに済む。

答え方は 4 つあり、**好きに混ぜられる**。

``選択肢``    r10 が用意した道。押せばそれで決まる
``打つ``      自由に書く
``話す``      押している間だけ録る。**音のまま**判定器に渡る
``見せる``    いま画面に出ているものを 1 枚撮って渡す

音も画像も、**書き起こさずにそのまま**渡す（docs/DECISIONS.md D-048）。
撮るときは r10 の窓を引っ込めるので、自分の質問文を読み返すことはない。

そして**どの窓にも強制終了がある**。依頼は 1 件しか生きないので、間違った
依頼に入ったまま抜けられないのがいちばん困る（利用者の指示）。
"""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from typing import Any, Callable, Sequence

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
BAD = "#cf222e"
GOOD = "#1a7f37"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)


@dataclass
class Reply:
    """人が返したもの。**空でも「答えなかった」という答え**として扱う。"""

    text: str = ""
    wav: bytes | None = None
    png: bytes | None = None
    choice: str = ""  # 選択肢を押したなら、その文
    index: int = -1  # 選択肢の何番目か
    stopped: bool = False  # 強制終了

    @property
    def empty(self) -> bool:
        return not (self.text or self.wav or self.png or self.choice)

    def describe(self) -> str:
        """記録と、判定器に渡す文脈のための 1 行。"""
        if self.stopped:
            return "（強制終了）"
        bits = []
        if self.choice:
            bits.append(f"「{self.choice}」を選んだ")
        if self.text:
            bits.append(f"「{self.text}」と書いた")
        if self.wav:
            bits.append("声で答えた")
        if self.png:
            bits.append("画面を見せた")
        return "、".join(bits) or "（何も答えなかった）"


# 最前面の印を付けておく時間（ミリ秒）。出た瞬間だけ前に出し、すぐ外す。
FORWARD_MS = 400


def come_forward(window: Any, *, bell: bool = True) -> None:
    """**いま使っている窓より前に出す。ただし一瞬だけ。** 音も 1 回鳴らす。

    実行中の r10 は、操作している業務の窓の裏にいる。問いの窓をただ出すと
    その裏に出て、人は気づかずに待ち、r10 も答を待ち続けた（利用者の報告）。
    Windows は別のアプリが前にいると ``lift`` だけでは前に出してくれないので、
    **最前面の印を付けてから**持ち上げる。

    印は**すぐ外す**。付けたままにしていたころは、答えるまで r10 が全部の窓の
    上に居座り、タスクバーで他のアプリに切り替えられなかった。押す場所を
    教えてもらう場面でも、その業務の画面を r10 が覆い隠していた（D-062）。
    """
    try:
        window.deiconify()
        window.attributes("-topmost", True)
        window.lift()
        window.focus_force()
        if bell:
            window.bell()
        window.after(FORWARD_MS, lambda: _let_go(window))
    except tk.TclError:
        pass


def _let_go(window: Any) -> None:
    try:
        window.attributes("-topmost", False)
    except tk.TclError:
        pass


def center(window: Any) -> None:
    """窓をメインモニタの真ん中に置く。

    置き場所を決めていなかったので、問いの窓は左上に出て、プログラムの木と
    重なった。木と帯を見ながら答えられるよう、真ん中に出す（D-062）。
    """
    try:
        window.update_idletasks()
        width = max(window.winfo_width(), window.winfo_reqwidth())
        height = max(window.winfo_height(), window.winfo_reqheight())
        screen_w, screen_h = window.winfo_screenwidth(), window.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 40)
        window.geometry(f"+{x}+{y}")
    except tk.TclError:
        pass


class FrontBox:
    """``tkinter.messagebox`` の代わり。**出す前に、親の窓を前に出す。**

    質問・確認・結果の窓だけ前に出していたので、ほかの約 20 か所の
    メッセージ（「何も録れませんでした」「進められません」…）は業務の窓の
    裏に出て、人は気づかなかった（D-062）。全部この入口を通す。
    """

    def __getattr__(self, name: str):
        from tkinter import messagebox as boxes

        real = getattr(boxes, name)
        if not callable(real) or not name.startswith(("show", "ask")):
            return real

        def shown(*args, **kwargs):
            parent = kwargs.get("parent")
            if parent is not None:
                come_forward(parent.winfo_toplevel(), bell=False)
            return real(*args, **kwargs)

        return shown


front_box = FrontBox()


class _Lines(tk.Text):
    """複数行の欄。``get()`` と ``insert(0, …)`` を 1 行の欄と同じ形で使える。

    **前後の空白も改行も削らない**——投稿の本文は 1 文字も変えずに使う（D-063）。
    """

    def get(self, *args):  # noqa: D102
        if args:
            return super().get(*args)
        return super().get("1.0", "end-1c")

    def insert(self, index, chars, *args):  # noqa: D102
        return super().insert("1.0" if index == 0 else index, chars, *args)


class AnswerDialog(tk.Toplevel):
    """1 つの問いと、その答え方ぜんぶ。

    ``on_done`` は必ず 1 度だけ呼ばれる。窓を閉じられたときも
    ``Reply(stopped=True)`` で呼ぶ——**呼ばれないまま待ち続ける道を作らない**。
    """

    def __init__(self, app: Any, question: str, choices: Sequence[str] = (),
                 *, on_done: Callable[[Reply], None], note: str = "",
                 picture: bytes | None = None, multiline: bool = False,
                 initial: str = ""):
        super().__init__(app)
        self.app = app
        self.on_done = on_done
        self.choices = [str(c) for c in choices]
        self.wav: bytes | None = None
        self.png: bytes | None = None
        self._answered = False

        self.title("r10 から質問")
        self.configure(bg=BG)
        # 大きさは中身に合わせる。選択肢の数は場面で変わり、決め打ちの高さだと
        # 下の「送る」「強制終了」が押し出されて見えなくなる。
        self.minsize(560, 0)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", self.stop)

        tk.Label(self, text=question, bg=BG, fg=INK, font=("Meiryo UI", 12),
                 wraplength=510, justify="left", anchor="w").pack(
            fill="x", padx=18, pady=(16, 6))
        if note:
            tk.Label(self, text=note, bg=BG, fg=SUB, font=UI_SMALL,
                     wraplength=510, justify="left", anchor="w").pack(
                fill="x", padx=18, pady=(0, 6))
        self._photo = None
        if picture:
            # 録ったときの絵。「どこの操作のことか分からない」を無くす（D-062）。
            try:
                import io

                from PIL import Image, ImageTk

                shown = Image.open(io.BytesIO(picture))
                shown.thumbnail((520, 300))
                self._photo = ImageTk.PhotoImage(shown)
                tk.Label(self, image=self._photo, bg=BG).pack(padx=18, pady=(0, 6))
            except Exception:  # noqa: BLE001 - 絵が出せなくても答えられる
                self._photo = None

        from r10.studio.app import button

        self._button = button
        if self.choices:
            box = tk.Frame(self, bg=BG)
            box.pack(fill="x", padx=18, pady=(2, 8))
            for index, text in enumerate(self.choices):
                tk.Button(box, text=text, font=UI, bg=CARD, fg=INK, bd=0,
                          anchor="w", padx=12, pady=8, cursor="hand2",
                          highlightthickness=1, highlightbackground=LINE,
                          wraplength=500, justify="left",
                          command=lambda i=index: self.pick(i)).pack(
                    fill="x", pady=2)

        tk.Label(self, text="自由に書く / 話す / 画面を見せる（混ぜて使えます）",
                 bg=BG, fg=SUB, font=UI_SMALL, anchor="w").pack(
            fill="x", padx=18, pady=(6, 2))
        if multiline:
            # 投稿の本文のように、改行ごと 1 文字も変えずに使う文章を聞くとき。
            self.entry = _Lines(self, font=UI, bg=CARD, fg=INK, bd=0, height=6,
                                wrap="word", highlightthickness=1,
                                highlightbackground=LINE)
            self.entry.pack(fill="x", padx=18)
        else:
            self.entry = tk.Entry(self, font=UI, bg=CARD, fg=INK, bd=0,
                                  highlightthickness=1, highlightbackground=LINE)
            self.entry.pack(fill="x", padx=18, ipady=6)
            self.entry.bind("<Return>", lambda _e: self.send())
        if initial:
            self.entry.insert(0, initial)
        self.entry.focus_set()

        self.extra = tk.Label(self, text="", bg=BG, fg=GOOD, font=UI_SMALL,
                              anchor="w")
        self.extra.pack(fill="x", padx=18, pady=(4, 0))

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=16, pady=(10, 14))
        self.talk = tk.Button(row, text="押しながら話す", font=UI, bg=CARD, fg=INK,
                              bd=0, padx=14, pady=7, cursor="hand2",
                              highlightthickness=1, highlightbackground=LINE)
        self.talk.pack(side="left", padx=3)
        self.talk.bind("<ButtonPress-1>", lambda _e: self.talk_start())
        self.talk.bind("<ButtonRelease-1>", lambda _e: self.talk_stop())
        button(row, "画面を見せる", self.shoot).pack(side="left", padx=3)
        button(row, "送る", self.send, primary=True).pack(side="right", padx=3)
        tk.Button(row, text="強制終了", font=UI, bg=CARD, fg=BAD, bd=0,
                  padx=14, pady=7, cursor="hand2", highlightthickness=1,
                  highlightbackground=BAD, command=self.stop).pack(
            side="right", padx=3)
        center(self)
        come_forward(self)

    # -- 答える ------------------------------------------------------------

    def _text(self) -> str:
        text = self.entry.get()
        return text if isinstance(self.entry, _Lines) else text.strip()

    def pick(self, index: int) -> None:
        self._finish(Reply(text=self._text(), wav=self.wav,
                           png=self.png, choice=self.choices[index],
                           index=index))

    def send(self) -> None:
        self._finish(Reply(text=self._text(), wav=self.wav, png=self.png))

    def stop(self) -> None:
        self._finish(Reply(stopped=True))

    def _finish(self, reply: Reply) -> None:
        if self._answered:
            return
        self._answered = True
        done, self.on_done = self.on_done, lambda _r: None
        try:
            self.destroy()
        finally:
            done(reply)

    # -- 話す・見せる ------------------------------------------------------

    def talk_start(self) -> None:
        if self.app.start_listening():
            self.talk.config(text="聞いています…", fg=BAD)

    def talk_stop(self) -> None:
        self.talk.config(text="押しながら話す", fg=INK)
        wav = self.app.stop_listening()
        if wav:
            from r10.audio import seconds_of

            self.wav = wav
            self._note(f"声 {seconds_of(wav):.1f} 秒")

    def shoot(self) -> None:
        """いまの画面を 1 枚。**この窓は撮る間だけ引っ込む。**"""
        self.withdraw()
        self.update_idletasks()
        try:
            self.png = self.app.look()
        finally:
            self.deiconify()
            self.lift()
        self._note("画面を 1 枚")

    def _note(self, added: str) -> None:
        had = [t for t in (self.extra.cget("text") or "").split("、") if t]
        if added not in had:
            had.append(added)
        self.extra.config(text="、".join(had) + " を添えます")


class ApproveDialog(tk.Toplevel):
    """木を変える前の 1 回の承認。**何が変わるかを全部見せてから押させる。**

    1 操作 1 承認（利用者の指示）。フォルダ → プロジェクト → スキルなら 3 回
    出る。閉じたら却下と同じ——**黙って作る道を作らない**。
    """

    def __init__(self, app: Any, title: str, detail: str, *,
                 on_done: Callable[[bool], None]):
        super().__init__(app)
        self.on_done = on_done
        self._answered = False
        self.title(f"承認: {title}")
        self.configure(bg=BG)
        self.geometry("620x460")
        self.minsize(480, 300)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", lambda: self._finish(False))

        from r10.studio.app import button

        tk.Label(self, text=title, bg=BG, fg=INK, font=("Meiryo UI", 13, "bold"),
                 anchor="w").pack(fill="x", padx=18, pady=(16, 4))
        tk.Label(self, text="これを木に入れてよければ「承認」を押してください。",
                 bg=BG, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x", padx=18)
        row = tk.Frame(self, bg=BG)
        row.pack(side="bottom", fill="x", padx=16, pady=(8, 14))
        button(row, "承認", lambda: self._finish(True), primary=True).pack(
            side="right", padx=3)
        tk.Button(row, text="却下", font=UI, bg=CARD, fg=BAD, bd=0, padx=14, pady=7,
                  cursor="hand2", highlightthickness=1, highlightbackground=BAD,
                  command=lambda: self._finish(False)).pack(side="right", padx=3)
        text = tk.Text(self, font=("Consolas", 10), bg=CARD, fg=INK, bd=0,
                       highlightthickness=1, highlightbackground=LINE, wrap="word",
                       padx=8, pady=6)
        text.pack(fill="both", expand=True, padx=18, pady=(8, 0))
        text.insert("1.0", detail)
        text.config(state="disabled")
        center(self)
        come_forward(self)

    def _finish(self, yes: bool) -> None:
        if self._answered:
            return
        self._answered = True
        done, self.on_done = self.on_done, lambda _y: None
        try:
            self.destroy()
        finally:
            done(yes)


class SpotCheck(tk.Toplevel):
    """判定器が見つけた場所を絵で見せて、「ここですか」と聞く（D-059）。

    絵には、選んだ区画を段ごとの色の枠で、押す点を赤い十字で描いてある。
    閉じたら「違う」と同じ——**確かめていない場所は押さない**。
    """

    def __init__(self, app: Any, picture, text: str, *,
                 on_done: Callable[[bool], None]):
        super().__init__(app)
        self.on_done = on_done
        self._answered = False
        self.title("r10 から質問: ここですか？")
        self.configure(bg=BG)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", lambda: self._finish(False))

        from r10.studio.app import button

        tk.Label(self, text="判定器が見つけた場所です。赤い十字のところを押します。",
                 bg=BG, fg=INK, font=("Meiryo UI", 12), anchor="w").pack(
            fill="x", padx=18, pady=(14, 4))
        tk.Label(self, text=text, bg=BG, fg=SUB, font=UI_SMALL, anchor="w",
                 justify="left", wraplength=860).pack(fill="x", padx=18)
        self._photo = None
        try:
            from PIL import ImageTk

            shown = picture.copy()
            shown.thumbnail((900, 520))
            self._photo = ImageTk.PhotoImage(shown)
            tk.Label(self, image=self._photo, bg=BG).pack(padx=18, pady=8)
        except Exception:  # noqa: BLE001 - 絵が出せなくても文で確かめられる
            pass
        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=16, pady=(4, 14))
        button(row, "ここを押す", lambda: self._finish(True), primary=True).pack(
            side="right", padx=3)
        tk.Button(row, text="違う", font=UI, bg=CARD, fg=BAD, bd=0, padx=14, pady=7,
                  cursor="hand2", highlightthickness=1, highlightbackground=BAD,
                  command=lambda: self._finish(False)).pack(side="right", padx=3)
        center(self)
        come_forward(self)

    def _finish(self, yes: bool) -> None:
        if self._answered:
            return
        self._answered = True
        done, self.on_done = self.on_done, lambda _y: None
        try:
            self.destroy()
        finally:
            done(yes)
