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
from tkinter import messagebox
from typing import Any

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
        self.title("新しいスキルを作る")
        self.geometry("620x460")
        self.configure(bg=BG)
        self.transient(app)
        self.recommended: authoring.Route | None = None

        tk.Label(self, text="何を自動化しますか", bg=BG, fg=INK,
                 font=("Meiryo UI", 14, "bold")).pack(anchor="w", padx=18,
                                                      pady=(16, 2))
        tk.Label(self, text="いつもの言葉で書いてください。"
                            "例: Socia にログインして日次処理を押す",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=18)
        self.want = tk.Entry(self, font=UI, bg=CARD, fg=INK,
                             highlightthickness=1, highlightbackground=LINE, bd=0)
        self.want.pack(fill="x", padx=18, pady=(8, 4), ipady=6)
        self.want.focus_set()

        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", padx=18, pady=(4, 8))
        tk.Label(row, text="名前", bg=BG, fg=SUB, font=UI_SMALL).pack(side="left")
        self.name = tk.Entry(row, font=UI, bg=CARD, fg=INK, width=24,
                             highlightthickness=1, highlightbackground=LINE, bd=0)
        self.name.pack(side="left", padx=8, ipady=4)

        from r10.studio.app import button

        button(self, "判定器におすすめを聞く", self.recommend,
               primary=True).pack(anchor="w", padx=18)

        self.note = tk.Label(self, text="", bg=BG, fg=SUB, font=UI_SMALL,
                             justify="left", anchor="w", wraplength=560)
        self.note.pack(fill="x", padx=18, pady=(8, 4))

        self.routes = tk.Frame(self, bg=BG)
        self.routes.pack(fill="both", expand=True, padx=18, pady=(4, 16))
        self._draw_routes()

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
        threading.Thread(target=self._ask, args=(judge, want),
                         daemon=True).start()

    def _ask(self, judge, want: str) -> None:
        try:
            decision = authoring.pick(judge, want, context=self.app.situation())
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
