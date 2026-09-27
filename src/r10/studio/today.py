"""きょう — 常駐している r10 が、その日に何をしていたかの 1 枚。

判定器に渡しているのと**同じパンくず**を、人にもそのまま見せる。中身を
変えて見せると、「なぜそう判断したのか」を人が追えなくなる（D-045）。

この画面でできることは 3 つ。

* その日の流れを読む（実行・判断・質問・返事・教えたこと）
* SLM が書いた提案を 1 件ずつ承認する、または捨てる（D-046）
* 画面を囲んで教える（D-044）

判断の行を開くと、そのとき何を比べて何点だったかまで出る。**当たったか
外れたかではなく、どれくらい迷ったかを見られる**ようにしてある。
"""

from __future__ import annotations

import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import simpledialog
from typing import Any

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

from r10.agent import knowledge
from r10.agent.proposals import Book, Refused
from r10.agent.trail import Trail, days

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
ACCENT = "#1f6feb"
WARN = "#9a6700"
GOOD = "#1a7f37"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)
UI_BOLD = ("Meiryo UI", 11, "bold")
MONO = ("Consolas", 10)

COLOUR = {"run": ACCENT, "done": GOOD, "failed": "#cf222e", "judge": "#8250df",
          "ask": WARN, "answer": INK, "teach": "#0969da", "propose": WARN,
          "approve": GOOD, "reject": SUB}


class TodayView(tk.Frame):
    def __init__(self, parent, app: Any):
        super().__init__(parent, bg=BG)
        self.app = app
        self.day = date.today()

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 4))
        self.title = tk.Label(head, text="きょう", bg=BG, fg=INK,
                              font=("Meiryo UI", 17, "bold"))
        self.title.pack(side="left")
        self._button(head, "再読み込み", self.refresh).pack(side="right")
        self._button(head, "画面を囲んで教える", self.teach).pack(side="right", padx=4)
        self._button(head, "ここのナレッジを初期化",
                     lambda: reset_here(self.app)).pack(side="right")
        self.picker = tk.Frame(head, bg=BG)
        self.picker.pack(side="right", padx=10)

        self.status = tk.Label(self, text="", bg=BG, fg=SUB, font=UI_SMALL,
                               justify="left", anchor="w")
        self.status.pack(fill="x", padx=20, pady=(0, 8))

        from r10.studio.app import Scroller

        self.scroller = Scroller(self)
        self.scroller.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        self.refresh()

    # -- 道具 --------------------------------------------------------------

    def _button(self, parent, text, command, primary=False):
        from r10.studio.app import button

        return button(parent, text, command, primary=primary)

    @property
    def trail(self) -> Trail:
        return Trail(self.app.workspace.root, self.day)

    @property
    def book(self) -> Book:
        return Book(self.app.workspace.root)

    def waiting(self) -> int:
        return len(self.book.pending())

    # -- 描く --------------------------------------------------------------

    def refresh(self) -> None:
        trail = self.trail
        self.title.config(text=f"きょう　{trail.heading()}")
        self.status.config(text=self._status())
        for child in self.picker.winfo_children():
            child.destroy()
        for when in days(self.app.workspace.root, limit=7):
            mark = "●" if when == self.day else "○"
            tk.Button(self.picker, text=f"{mark} {when:%m/%d}", font=UI_SMALL,
                      bg=BG, fg=INK if when == self.day else SUB, bd=0,
                      cursor="hand2", activebackground=BG,
                      command=lambda w=when: self._go(w)).pack(side="left")

        body = self.scroller.body
        for child in body.winfo_children():
            child.destroy()

        for proposal in self.book.pending():
            self._proposal(body, proposal)

        entries = trail.entries()
        if not entries:
            tk.Label(body, text="まだ何も起きていません。", bg=BG, fg=SUB,
                     font=UI).pack(anchor="w", pady=20)
            return
        for entry in reversed(entries):  # 新しいものが上
            self._entry(body, entry)

    def _status(self) -> str:
        judge = getattr(self.app, "judge_state", "")
        mic = getattr(self.app, "mic_state", "")
        bits = [b for b in (judge, mic) if b]
        return "　".join(bits) or "常駐していません"

    def _go(self, when: date) -> None:
        self.day = when
        self.refresh()

    def teach(self) -> None:
        teach_here(self.app)

    # -- 1 行 --------------------------------------------------------------

    def _entry(self, parent, entry) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        card.pack(fill="x", pady=2)
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", padx=12, pady=8)
        tk.Label(row, text=entry.clock, bg=CARD, fg=SUB, font=MONO,
                 width=6, anchor="w").pack(side="left")
        tk.Label(row, text=entry.mark, bg=CARD, fg=COLOUR.get(entry.kind, INK),
                 font=UI_SMALL, width=6, anchor="w").pack(side="left")
        tk.Label(row, text=entry.text, bg=CARD, fg=INK, font=UI,
                 anchor="w", justify="left", wraplength=760).pack(side="left")
        if entry.kind == "judge" and entry.detail:
            self._button(row, "根拠", lambda e=entry: self._why(e)).pack(side="right")
        if entry.kind == "teach" and entry.detail.get("folder") and entry.detail.get("at"):
            self._button(row, "このナレッジを消す",
                         lambda e=entry: self._forget(e)).pack(side="right")

    def _forget(self, entry) -> None:
        """覚えたことを 1 件だけ消す（``archive.yaml`` に退かす）。

        判定器が**正しい枝を誤って捨てた**ときも、それはそのまま覚えられる。
        木が静かに汚れていくので、人が 1 件ずつ消せる（AGENT_PLAN の 5）。
        """
        folder = Path(entry.detail["folder"])
        if not messagebox.askokcancel(
                "ナレッジを消す",
                f"{_shown(self.app, folder)} で覚えたこの 1 件を消します。\n\n"
                f"{entry.text}\n\n消しはせず {knowledge.ARCHIVE} に退かします。",
                parent=self.app):
            return
        gone = knowledge.remove(folder, str(entry.detail["at"]))
        if gone is None:
            messagebox.showinfo("見つかりません",
                                "もう消されているか、圧縮されてまとめられています。",
                                parent=self.app)
            return
        self.app.trail.add("note", f"{_shown(self.app, folder)} のナレッジを 1 件消しました:"
                                   f" {gone.text}")
        self.refresh()

    def _why(self, entry) -> None:
        """その判断の中身。**迷い具合を数字のまま見せる。**"""
        detail = entry.detail or {}
        lines = [entry.text, ""]
        if detail.get("question"):
            lines += [f"聞いたこと: {detail['question']}", ""]
        scores = detail.get("scores") or {}
        if scores:
            lines.append("選択肢と点数（大きいほうが選ばれる）:")
            for name, value in scores.items():
                lines.append(f"    {float(value):+.2f}  {name}")
            lines.append("")
        labels = detail.get("labels") or {}
        if labels:
            lines.append("最後に配った記号: "
                         + "、".join(f"{k}={v}" for k, v in labels.items()))
        lines.append(f"モデル: {detail.get('model', '？')}　"
                     f"{detail.get('latency_ms', 0)} ms")
        from r10.studio.app import ReportWindow

        ReportWindow(self, "この判断の根拠", "\n".join(lines))

    # -- 提案 --------------------------------------------------------------

    def _proposal(self, parent, proposal) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=WARN,
                        highlightthickness=1)
        card.pack(fill="x", pady=4)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(head, text=f"承認待ち　{proposal.headline}", bg=CARD, fg=WARN,
                 font=UI_BOLD).pack(side="left")
        tk.Label(head, text=f"　{proposal.target}", bg=CARD, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        if proposal.why:
            tk.Label(card, text=proposal.why, bg=CARD, fg=INK, font=UI_SMALL,
                     justify="left", anchor="w", wraplength=780).pack(
                fill="x", padx=14, pady=(0, 4))
        if proposal.body:
            preview = tk.Text(card, height=min(12, proposal.body.count("\n") + 2),
                              font=MONO, bg="#fafbfc", fg=INK, bd=0,
                              highlightthickness=1, highlightbackground=LINE,
                              wrap="none")
            preview.insert("1.0", proposal.body)
            preview.config(state="disabled")
            preview.pack(fill="x", padx=14, pady=(0, 6))
        row = tk.Frame(card, bg=CARD)
        row.pack(anchor="w", padx=12, pady=(0, 10))
        self._button(row, "承認して木に入れる",
                     lambda p=proposal: self._approve(p), primary=True).pack(
            side="left", padx=3)
        self._button(row, "却下", lambda p=proposal: self._reject(p)).pack(
            side="left", padx=3)

    def _approve(self, proposal) -> None:
        try:
            changed = self.book.approve(proposal, workspace=self.app.workspace,
                                        trail=self.trail)
        except Refused as exc:
            messagebox.showerror("入れられません", str(exc), parent=self)
            return
        self.app.workspace.reload()
        self.app.refresh_all()
        messagebox.showinfo("承認しました", "\n".join(changed) or "変更はありません",
                            parent=self)

    def _reject(self, proposal) -> None:
        why = simpledialog.askstring("却下", "理由（空でも可）", parent=self)
        self.book.reject(proposal, why or "", trail=self.trail)
        self.refresh()


# ---------------------------------------------------------------------------
# 教える
# ---------------------------------------------------------------------------


def teach_here(app: Any, folder: Path | None = None) -> None:
    """画面を囲んで、言葉で教える。

    囲んだ絵と言葉は**その節**（いま選んでいるプログラムか実行要素）に残る。
    判定器がその場所を通るたびに文脈へ入る。

    **どこの話か決まっていないなら、教わらない。** 根に置いた知識は、どの
    業務にも効くように見えて、実際にはどこからも探されない場所に溜まる。
    """
    where = Path(folder) if folder else _current_node(app)
    if where is None:
        messagebox.showinfo(
            "どこの話ですか",
            "どの業務（プログラム）か、どのスキル（実行要素）の話かを、\n"
            "「プログラム」タブで選んでから教えてください。",
            parent=app)
        app.select_tab("work")
        return
    refusal = knowledge.refusal(app.workspace.root, where)
    if refusal:
        messagebox.showinfo("そこには覚えられません", refusal, parent=app)
        return
    app.iconify()
    app.after(220, lambda: _pick(app, where))


def _pick(app: Any, where: Path) -> None:
    from r10.screen import capture
    from r10.studio.scan import RegionPicker

    frame = capture()

    def done(box) -> None:
        app.deiconify()
        app.lift()
        if box is None:
            return
        _explain(app, where, frame, box)

    RegionPicker(app, frame, done)


def _explain(app: Any, where: Path, frame, box) -> None:
    from r10.judge.marks import to_png

    said = simpledialog.askstring(
        "教える", "囲んだところについて、分かるように書いてください", parent=app)
    if not said:
        return
    crop = frame.image.crop(box)
    ox, oy = frame.origin
    region = {"x": box[0] + ox, "y": box[1] + oy,
              "w": box[2] - box[0], "h": box[3] - box[1]}

    judge = None
    try:
        judge = app.judging()
    except Exception:  # 判定器が無くても覚える。言い換えないだけ
        judge = None

    if judge is not None:
        note = knowledge.teach(judge, where, said, png=to_png(crop),
                               region=region, context=app.situation())
    else:
        note = knowledge.add(where, said, said, png=to_png(crop), region=region)
    app.trail.add("teach", f"{_shown(app, where)}: {note.text}",
                  said=said, region=region, folder=str(where),
                  at=note.at.isoformat(timespec="seconds"))
    knowledge.compact(app.judging(wake=False), where)
    messagebox.showinfo("覚えました", f"{_shown(app, where)} に覚えました。\n\n{note.text}",
                        parent=app)
    app.refresh_all()


def reset_here(app: Any, folder: Path | None = None) -> int:
    """その場所のナレッジだけを空にする。**人が押したときだけ。**

    場所は、渡されたもの → いま歩いている依頼の階層 → 「プログラム」タブで
    選んでいるもの → 木の根（programs/）の順に決める。上の階層や下の階層の
    ナレッジには触らない。中身は ``archive.yaml`` に退かすだけで消さない。
    """
    where = Path(folder) if folder else None
    resident = getattr(app, "resident", None)
    if where is None and resident is not None and resident.busy:
        where = resident.folder_at()
    if where is None:
        where = _current_node(app) or app.workspace.programs_root
    notes = knowledge.load(where)
    shown = _shown(app, where)
    if not notes:
        messagebox.showinfo("ナレッジはありません",
                            f"{shown} には、覚えていることがありません。", parent=app)
        return 0
    listing = "\n".join(f"・{note.text[:60]}" for note in notes[-8:])
    more = f"\n…ほか {len(notes) - 8} 件" if len(notes) > 8 else ""
    if not messagebox.askokcancel(
            "ナレッジを初期化",
            f"{shown} で覚えていること {len(notes)} 件を初期化します。\n\n"
            f"{listing}{more}\n\n"
            f"消しはしません（{knowledge.ARCHIVE} に退かします）。"
            "上や下の階層のナレッジには触りません。",
            parent=app):
        return 0
    moved = knowledge.reset(where)
    app.trail.add("note", f"{shown} のナレッジ {moved} 件を初期化しました"
                          f"（{knowledge.ARCHIVE} に退避）")
    app.refresh_all()
    return moved


def _current_node(app: Any) -> Path | None:
    """いま選んでいる節。選んでいなければ ``None``。

    教わったことは**その場所**に置く。場所が決まらないなら覚えない。
    """
    view = getattr(app, "views", {}).get("work")
    for name in ("programs", "elements"):
        tree = getattr(view, name, None) if view is not None else None
        path = tree.selected_path() if tree is not None else None
        if path is not None:
            return path if path.is_dir() else path.parent
    return None


def _shown(app: Any, where: Path) -> str:
    try:
        return str(Path(where).relative_to(app.workspace.root)).replace("\\", "/")
    except ValueError:
        return str(where)
