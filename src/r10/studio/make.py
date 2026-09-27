"""新しいスキルを作る — 作り方を 3 つ並べ、判定器におすすめを言わせる。

「これも自動化して」に対する入口。押すところは 1 つで、そこから先の道が
3 本ある（:mod:`r10.agent.authoring`）。

* **記録** — やってみせる。押した場所と打った文字がそのまま手順になる
* **ChatGPT** — 指示書を渡して、返ってきた YAML を貼る（いまの主な道）
* **SLM** — 手元のモデルに下書きを書かせる（短いものだけ）

判定器が選ぶのは**おすすめ**で、決めるのは人。だから 3 つとも押せる形で
並べ、おすすめに印を付けるだけにしてある（D-047）。

記録と SLM の出口は同じ。**提案**になって「きょう」に積まれ、人が承認した
ときだけ木に入る（D-046）。
"""

from __future__ import annotations

import threading
import tkinter as tk
from typing import Any

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

from r10.agent import authoring
from r10.agent.proposals import Book, Proposal

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
GOOD = "#1a7f37"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)
UI_BOLD = ("Meiryo UI", 11, "bold")


class MakeDialog(tk.Toplevel):
    """何を自動化したいかを聞き、作り方を選ばせる。"""

    def __init__(self, app: Any):
        super().__init__(app)
        self.app = app
        self.wav: bytes | None = None
        self.title("新しいスキルを作る")
        self.geometry("640x700")
        self.minsize(560, 480)
        self.configure(bg=BG)
        self.transient(app)
        self.recommended: authoring.Route | None = None

        from r10.studio.app import Scroller, button

        self.button = button
        # 道は**下にも続く**。窓に収まりきらないと、いちばん下の道（SLM）が
        # 隠れて「2 つしかない」ように見える。実際にそう見えた（利用者の指摘）。
        scroller = Scroller(self)
        scroller.pack(fill="both", expand=True)
        body = scroller.body

        tk.Label(body, text="何を自動化しますか", bg=BG, fg=INK,
                 font=("Meiryo UI", 14, "bold")).pack(anchor="w", padx=18,
                                                      pady=(16, 2))
        tk.Label(body, text="いつもの言葉で書いてください。"
                           "例: Socia にログインして日次処理を押す",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=18)
        self.want = tk.Entry(body, font=UI, bg=CARD, fg=INK,
                             highlightthickness=1, highlightbackground=LINE, bd=0)
        self.want.pack(fill="x", padx=18, pady=(8, 4), ipady=6)
        self.want.focus_set()

        voice = tk.Frame(body, bg=BG)
        voice.pack(fill="x", padx=18, pady=(0, 6))
        self.talk = tk.Button(voice, text="押しながら話す", font=UI, bg=CARD,
                              fg=INK, bd=0, padx=14, pady=6, cursor="hand2",
                              highlightthickness=1, highlightbackground=LINE)
        self.talk.pack(side="left")
        self.talk.bind("<ButtonPress-1>", lambda _e: self.talk_start())
        self.talk.bind("<ButtonRelease-1>", lambda _e: self.talk_stop())
        self.heard = tk.Label(voice, text="", bg=BG, fg=GOOD, font=UI_SMALL)
        self.heard.pack(side="left", padx=8)

        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", padx=18, pady=(4, 8))
        tk.Label(row, text="スキルの名前（フォルダ名になります）", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        self.name = tk.Entry(row, font=UI, bg=CARD, fg=INK, width=24,
                             highlightthickness=1, highlightbackground=LINE, bd=0)
        self.name.pack(side="left", padx=8, ipady=4)
        tk.Label(body, text="※ いまは実行要素（スキル）だけを作れます。"
                           "プロジェクト（スキルの集まり）を作る道は、まだ"
                           "ありません。",
                 bg=BG, fg=SUB, font=UI_SMALL, wraplength=560, justify="left",
                 anchor="w").pack(fill="x", padx=18, pady=(0, 6))

        button(body, "判定器におすすめを聞く", self.recommend,
               primary=True).pack(anchor="w", padx=18)

        self.note = tk.Label(body, text="", bg=BG, fg=SUB, font=UI_SMALL,
                             justify="left", anchor="w", wraplength=560)
        self.note.pack(fill="x", padx=18, pady=(8, 4))

        self.routes = tk.Frame(body, bg=BG)
        self.routes.pack(fill="both", expand=True, padx=18, pady=(4, 16))
        self._draw_routes()

    # -- 話す --------------------------------------------------------------

    def talk_start(self) -> None:
        if self.app.start_listening():
            self.talk.config(text="聞いています…", fg="#d1242f")

    def talk_stop(self) -> None:
        """離したら、聞こえた言葉を欄に入れる。**音はそのまま取っておく。**

        欄に入れるのは人が直せるようにするため。判定器に渡すのは音のほうで、
        そこは書き起こしを挟まない（docs/DECISIONS.md D-048）。
        """
        self.talk.config(text="押しながら話す", fg=INK)
        wav = self.app.stop_listening()
        if not wav:
            return
        self.wav = wav
        self.heard.config(text="聞き取っています…")
        threading.Thread(target=self._write_down, args=(wav,),
                         daemon=True).start()

    def _write_down(self, wav: bytes) -> None:
        from r10.judge.hearing import transcribe

        judge = self.app.judging()
        said = ""
        if judge is not None:
            # 「何を自動化したいと言っていますか」と聞くと、聞いたことより
            # 思いついたことを書く。起こすだけにさせる（r10.judge.hearing）。
            try:
                said = transcribe(judge, wav)
            except Exception as exc:
                # except を抜けると exc は消える。lambda に持ち込まない。
                message = f"聞き取れませんでした: {type(exc).__name__}: {exc}"
                self.after(0, lambda: self.heard.config(text=message, fg=SUB))
                return
        self.after(0, lambda: self._heard(said))

    def _heard(self, said: str) -> None:
        from r10.audio import seconds_of

        self.heard_text = said
        if said:
            self.want.delete(0, "end")
            self.want.insert(0, said)
        self.heard.config(
            text=f"声 {seconds_of(self.wav or b''):.1f} 秒も一緒に渡します",
            fg=GOOD)

    # -- おすすめ ----------------------------------------------------------

    def recommend(self) -> None:
        want = self.want.get().strip()
        if not want:
            messagebox.showinfo("何を作りますか",
                                "自動化したいことを書いてください", parent=self)
            return
        judge = self.app.judging()
        if judge is None:
            return
        self.note.config(text="判定器に聞いています…")
        # 欄の文字が**書き起こしのまま**なら、人が打った文字ではない。声だけで
        # 聞く。人が直していれば、それは人の文字なので渡す（D-055）。
        if self.wav and want == getattr(self, "heard_text", None):
            want = ""
        threading.Thread(target=self._ask, args=(judge, want),
                         daemon=True).start()

    def _ask(self, judge, want: str) -> None:
        try:
            decision = authoring.pick(judge, want, context=self.app.situation(),
                                      audio=[self.wav] if self.wav else ())
        except Exception as exc:  # 判定器が落ちても、3 つの道は押せるまま
            message = f"聞けませんでした: {type(exc).__name__}: {exc}"
            self.after(0, lambda: self.note.config(text=message))
            return
        self.after(0, lambda: self._recommended(decision))

    def _recommended(self, decision) -> None:
        self.recommended = authoring.route_of(decision)
        if self.recommended is None:
            self.note.config(
                text=f"判定器は決めかねています（{decision.reason}）。"
                     f"{decision.question or 'どれでも押せます'}")
        else:
            self.note.config(
                text=f"おすすめ: {self.recommended.name}　（{decision.reason}）"
                     "　決めるのはあなたです")
        self._draw_routes()

    # -- 3 つの道 ----------------------------------------------------------

    def _draw_routes(self) -> None:
        from r10.studio.app import button

        for child in self.routes.winfo_children():
            child.destroy()
        for route in authoring.ROUTES:
            best = self.recommended is not None and route.name == self.recommended.name
            card = tk.Frame(self.routes, bg=CARD,
                            highlightbackground=GOOD if best else LINE,
                            highlightthickness=2 if best else 1)
            card.pack(fill="x", pady=4)
            head = tk.Frame(card, bg=CARD)
            head.pack(fill="x", padx=12, pady=(8, 0))
            tk.Label(head, text=route.name + ("　★おすすめ" if best else ""),
                     bg=CARD, fg=GOOD if best else INK, font=UI_BOLD).pack(side="left")
            button(head, "これで作る",
                   lambda r=route: self._go(r), primary=best).pack(side="right")
            tk.Label(card, text=route.hint.replace("**", ""), bg=CARD, fg=SUB,
                     font=UI_SMALL, justify="left", anchor="w",
                     wraplength=520).pack(fill="x", padx=12, pady=(2, 10))

    def _go(self, route: authoring.Route) -> None:
        want = self.want.get().strip()
        name = self.name.get().strip() or _name_from(want)
        if not want:
            messagebox.showinfo("何を作りますか", "自動化したいことを書いてください",
                                parent=self)
            return
        self.destroy()
        if route.name == authoring.RECORD:
            self.app.start_recording(name, want)
        elif route.name == authoring.SLM:
            draft_with_slm(self.app, name, want)
        else:
            open_for_chatgpt(self.app, name)


def _name_from(want: str) -> str:
    from r10.studio.model import ILLEGAL_NAME

    head = want.strip().splitlines()[0][:20]
    return ILLEGAL_NAME.sub("", head) or "新しいスキル"


# ---------------------------------------------------------------------------
# 3 つの出口
# ---------------------------------------------------------------------------


def open_for_chatgpt(app: Any, name: str) -> None:
    """空の実行要素を作って、エディタを開く。あとはいまの道のまま。"""
    from r10.studio.editor import open_editor

    target = app.workspace.make_item(app.workspace.elements_root, name, "element")
    app.refresh_all()
    open_editor(app, target, app.workspace)
    app.trail.add("note", f"{name} を ChatGPT で作り始めました")


def draft_with_slm(app: Any, name: str, want: str) -> None:
    """手元のモデルに下書きを書かせ、**提案として**積む。"""
    judge = app.judging()
    if judge is None:
        return
    app.trail.add("note", f"{name} の下書きを SLM に頼みました")

    def work() -> None:
        try:
            body = authoring.draft(judge, want, context=app.situation())
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            app.after(0, lambda: messagebox.showwarning(
                "下書きを作れません", message, parent=app))
            return
        app.after(0, lambda: _propose(app, name, want, body, "SLM の下書き"))

    threading.Thread(target=work, daemon=True).start()


def _propose(app: Any, name: str, want: str, body: str, how: str) -> None:
    target = f"elements/{name}"
    Book(app.workspace.root).propose(
        Proposal("new_element", target, f"{name}（{how}）",
                 why=f"「{want}」のために作りました。承認すると木に入ります。",
                 body=body),
        trail=app.trail)
    app.select_tab("today")
    app.refresh_all()
