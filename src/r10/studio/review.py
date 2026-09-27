"""録ったものを見直す — 提案にする前に、人が手順を直す（D-062）。

やってみせて録った手順は、そのままでは手順として成り立たないことが多い。
実際に「X に投稿する」を録ったら、23 手のうち:

    タスクバーのアイコンを押した      → 「0 を押す」（アイコンの横の数字）
    日本語で「テスト」と打った        → vk54 vk45 vk53 vk55 vk54 vk4f
    打ち間違いを直した                → backspace × 6
    アイコンを押した                  → 部品1〜5（何のボタンか分からない）

になり、承認の窓には 23 手の YAML がそのまま出ただけだった。人は承認する
しかなく、走らせると 1 手目で止まった。

ここで直してから提案にする。

* 手順ごとに、**押した瞬間の絵**（押した場所に赤丸）を見せる
* 要らない手順は外せる（打ち直し・迷ったクリック）
* 日本語を打ったところは、何と打ったかを書く（書かなければ人に打ってもらう
  手順になる）
* **始める前の状態**を書ける。「X に仕事用のアカウントで入っていること」の
  ように書くと、最初の手順で確かめる——人に聞くか、判定器に画面を見て
  確かめさせて違えば止めるか
* **終わったとき画面に出る文字**を書ける。書けば最後にそれを待って確かめる
  （前は書く場所が無いのに「ここに画面の文字を書いてください」を足していた
  ので、録ったスキルは必ず最後で止まった、D-066）

見直したものも**下書き**のまま木に入る。一度最後まで通したら「使える」になり、
頼まれて走らせる候補になる（:mod:`r10.readiness`）。
"""

from __future__ import annotations

import io
import tkinter as tk
from typing import Any, Callable

from r10.agent.record import FLAG, IME_TEXT, Draft
from r10.studio.answer import center, come_forward

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
WARN = "#9a6700"
BAD = "#cf222e"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)

HINTS = {
    "ime": "日本語を打ったところです。何と打ったかを書いてください"
           "（空のままなら、走らせるときに人に打ってもらいます）",
    "unknown_key": "何のキーか分かりませんでした。要らなければ外してください",
    "picture": "文字の無い場所です。押した場所の周りを絵にして押します",
    "unnamed": "押した場所を、文字でも絵でも 1 か所に決められませんでした"
               "（同じ文字・同じ絵が画面にいくつもある、など）。このままでは下書きの"
               "ままです。要らなければ外してください",
}
CHECK_BY_JUDGE = "判定器に画面を見て確かめさせる（違えば止まる）"
CHECK_BY_PERSON = "走らせるたびに人に聞く"


def _picture_name(step: dict[str, Any]) -> str:
    """``image: 部品1`` と ``image: {name: 部品1, offset: …}`` のどちらでも名前を。"""
    image = step.get("image")
    if isinstance(image, dict):
        image = image.get("name")
    return str(image) if isinstance(image, str) else ""


def reviewed(draft: Draft, keep: list[bool], typed: dict[int, str],
             before: str = "", by_judge: bool = False, done: str = "") -> Draft:
    """見直しの結果を Draft にする（画面なしで試せるよう、窓から分けてある）。

    ``keep`` は手順ごとに残すか。``typed`` は手順の番号 → 日本語で打った文字。
    ``before`` は始める前に確かめること（空なら何もしない）。
    ``done`` は終わったとき画面に出る文字（空なら最後に待たない）。
    """
    out = Draft(pictures={}, unnamed=0, first_window=draft.first_window,
                done=done.strip())
    if before.strip():
        what = before.strip().rstrip("。")
        if by_judge:
            out.steps.append({"say": f"始める前の状態を確かめる（{what}）",
                              "judge": {"始める前の状態": {
                                  "question": f"いまの画面は「{what}」の状態ですか",
                                  "choices": ["はい、その状態です", "いいえ、違う状態です"]}}})
            out.steps.append({"say": "違う状態なら止める",
                              "verify": {"始める前の状態": "はい、その状態です"}})
        else:
            out.steps.append({"say": "始める前の状態を確かめる",
                              "confirm": f"{what}。この状態になっていますか"})
    for index, step in enumerate(draft.steps):
        if not keep[index]:
            continue
        step = dict(step)
        flag = step.pop(FLAG, "")
        if flag == "ime":
            text = typed.get(index, "").strip()
            step = ({"say": f"「{text}」と打つ", "paste": text} if text else
                    {"say": "日本語を打つ", "confirm": "ここで日本語を打ってください。"
                                                      "打ち終わったら OK を押してください"})
        image = _picture_name(step)
        if image and image in draft.pictures:
            out.pictures[image] = draft.pictures[image]
            out.unnamed += 1
        if index in draft.shots:
            out.shots[len(out.steps)] = draft.shots[index]
        out.steps.append(step)
    return out


class RecordingReview(tk.Toplevel):
    """録った手順を 1 つずつ見せて、直してから提案にする窓。"""

    def __init__(self, app: Any, draft: Draft, name: str, want: str, *,
                 on_done: Callable[[Draft | None], None]):
        super().__init__(app)
        self.draft = draft
        self.on_done = on_done
        self._answered = False
        self._photos: list = []
        self.title(f"録った手順を見直す: {name}")
        self.configure(bg=BG)
        self.geometry("880x760")
        self.minsize(640, 480)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", lambda: self._finish(None))

        from r10.studio.app import Scroller, button

        row = tk.Frame(self, bg=BG)
        row.pack(side="bottom", fill="x", padx=16, pady=(6, 14))
        button(row, "これで提案にする", self._submit, primary=True).pack(side="right")
        tk.Button(row, text="捨てる（録り直す）", font=UI, bg=CARD, fg=BAD, bd=0,
                  padx=14, pady=7, cursor="hand2", highlightthickness=1,
                  highlightbackground=BAD, command=lambda: self._finish(None)).pack(
            side="right", padx=6)

        tk.Label(self, text=f"「{want or name}」を {len(draft.steps)} 手で録りました",
                 bg=BG, fg=INK, font=("Meiryo UI", 13, "bold"), anchor="w").pack(
            fill="x", padx=18, pady=(14, 2))
        tk.Label(self, text="要らない手順はチェックを外してください。赤丸が、そのとき"
                            "押した場所です。", bg=BG, fg=SUB, font=UI_SMALL,
                 anchor="w").pack(fill="x", padx=18)

        scroller = Scroller(self)
        scroller.pack(fill="both", expand=True, padx=12, pady=8)
        body = scroller.body

        # -- 始める前 --
        box = tk.Frame(body, bg=CARD, highlightbackground=WARN, highlightthickness=1)
        box.pack(fill="x", padx=6, pady=(4, 10))
        tk.Label(box, text="始める前の状態", bg=CARD, fg=INK,
                 font=("Meiryo UI", 11, "bold"), anchor="w").pack(
            fill="x", padx=12, pady=(8, 0))
        opening = (f"録り始めたとき前に出ていた窓: {draft.first_window}"
                   if draft.first_window else "録り始めたときの窓は分かりませんでした")
        tk.Label(box, text=opening + "\nやってみせても録れないこと（ブラウザが開いている、"
                                     "どのアカウントで入っているか、など）を書いてください。",
                 bg=CARD, fg=SUB, font=UI_SMALL, justify="left", anchor="w").pack(
            fill="x", padx=12)
        self.before = tk.Entry(box, font=UI, bg=BG, bd=0, highlightthickness=1,
                               highlightbackground=LINE)
        self.before.pack(fill="x", padx=12, pady=(4, 4), ipady=4)
        self.check = tk.StringVar(value=CHECK_BY_JUDGE)
        for text in (CHECK_BY_JUDGE, CHECK_BY_PERSON):
            tk.Radiobutton(box, text=text, variable=self.check, value=text, bg=CARD,
                           fg=INK, font=UI_SMALL, anchor="w", activebackground=CARD,
                           selectcolor=BG).pack(fill="x", padx=12)
        tk.Frame(box, bg=CARD, height=8).pack()

        # -- 終わったとき --
        end = tk.Frame(body, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        end.pack(fill="x", padx=6, pady=(0, 10))
        tk.Label(end, text="終わったとき画面に出る文字（あれば）", bg=CARD, fg=INK,
                 font=("Meiryo UI", 11, "bold"), anchor="w").pack(
            fill="x", padx=12, pady=(8, 0))
        tk.Label(end, text="「送信しました」「保存しました」など。書くと、最後にそれが出るまで"
                           "待って確かめます。空なら確かめません。",
                 bg=CARD, fg=SUB, font=UI_SMALL, justify="left", anchor="w").pack(
            fill="x", padx=12)
        self.done = tk.Entry(end, font=UI, bg=BG, bd=0, highlightthickness=1,
                             highlightbackground=LINE)
        self.done.pack(fill="x", padx=12, pady=(4, 10), ipady=4)

        # -- 手順 --
        self.keep: list[tk.BooleanVar] = []
        self.typed: dict[int, tk.Entry] = {}
        for index, step in enumerate(draft.steps):
            self._row(body, index, step)

        center(self)
        come_forward(self)

    def _row(self, parent, index: int, step: dict[str, Any]) -> None:
        flag = step.get(FLAG, "")
        card = tk.Frame(parent, bg=CARD, highlightbackground=WARN if flag else LINE,
                        highlightthickness=1)
        card.pack(fill="x", padx=6, pady=2)
        keep = tk.BooleanVar(value=flag != "unknown_key")
        self.keep.append(keep)
        left = tk.Frame(card, bg=CARD)
        left.pack(side="left", fill="both", expand=True, padx=10, pady=6)
        tk.Checkbutton(left, text=f"{index + 1}. {step.get('say', '')}", variable=keep,
                       bg=CARD, fg=INK, font=UI, anchor="w", activebackground=CARD,
                       selectcolor=BG).pack(fill="x")
        if flag in HINTS:
            tk.Label(left, text=HINTS[flag], bg=CARD, fg=WARN, font=UI_SMALL,
                     anchor="w", justify="left", wraplength=560).pack(fill="x", padx=24)
        if flag == "ime":
            entry = tk.Entry(left, font=UI, bg=BG, bd=0, highlightthickness=1,
                             highlightbackground=LINE)
            entry.pack(fill="x", padx=24, pady=(2, 2), ipady=3)
            self.typed[index] = entry
        png = self.draft.shots.get(index) or self.draft.pictures.get(_picture_name(step))
        if png:
            self._thumb(card, png)

    def _thumb(self, parent, png: bytes) -> None:
        try:
            from PIL import Image, ImageTk

            image = Image.open(io.BytesIO(png))
            image.thumbnail((200, 112))
            photo = ImageTk.PhotoImage(image)
        except Exception:  # noqa: BLE001 - 絵が出せなくても見直しはできる
            return
        self._photos.append(photo)
        tk.Label(parent, image=photo, bg=CARD).pack(side="right", padx=8, pady=4)

    def _submit(self) -> None:
        keep = [var.get() for var in self.keep]
        typed = {index: entry.get() for index, entry in self.typed.items()}
        result = reviewed(self.draft, keep, typed, self.before.get(),
                          by_judge=self.check.get() == CHECK_BY_JUDGE,
                          done=self.done.get())
        if not result.steps:
            return
        self._finish(result)

    def _finish(self, result: Draft | None) -> None:
        if self._answered:
            return
        self._answered = True
        done, self.on_done = self.on_done, lambda _d: None
        try:
            self.destroy()
        finally:
            done(result)


__all__ = ["CHECK_BY_JUDGE", "CHECK_BY_PERSON", "IME_TEXT", "RecordingReview", "reviewed"]
