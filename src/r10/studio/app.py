"""r10 の管理画面。

タブは 5 枚:

    業務      programs/ の木。上位層プログラム。どの階層でも実行できる
    システム   elements/ の木。実行要素。全て共有され、あちこちから呼ばれる
    予定      日付が土日込みで連続で並ぶ表。その日に走るものが見える
    要対応    止まったもの、参照先の無い呼び出し、使われていない部品
    履歴      実行の記録。1 件ずつ ChatGPT に丸ごと渡せる形で書き出せる

木はフォルダそのものなので、細かい閲覧と編集は「エクスプローラーで開く」で
Windows に投げる。専用エディタは、リンクが辿れることと画像部品が横に見える
ことだけのために置いてある。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import tkinter as tk
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Callable

from r10.control import Control
from r10.session import RunResult, Session
from r10.studio.editor import open_editor, reveal
from r10.studio.model import (
    ELEMENT_FILE,
    FILE_BUDGET,
    PROGRAM_FILE,
    REF_SUFFIX,
    WEEKDAYS,
    Program,
    Workspace,
    agenda,
    read_ref,
    reorder,
    write_meta,
)
from r10.studio.overlay import Overlay

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6b7280"
ACCENT = "#1f6feb"
OKC = "#137a3e"
WARN = "#a15c00"
BAD = "#b42318"
SIDEBAR = "#22272e"
SIDEBAR_INK = "#c9d1d9"
WEEKEND = "#b03a3a"

UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)
UI_BOLD = ("Meiryo UI", 11, "bold")


def enable_dpi() -> None:
    if sys.platform != "win32":
        return
    for call in (lambda: ctypes.windll.shcore.SetProcessDpiAwareness(2),
                 lambda: ctypes.windll.user32.SetProcessDPIAware()):
        try:
            call()
            return
        except Exception:
            continue


# ---------------------------------------------------------------------------
# 実行の記録（いまは種データ。実行エンジンと繋がったら本物に置き換わる）
# ---------------------------------------------------------------------------


@dataclass
class RunRecord:
    program: str
    when: str
    took: str
    status: str
    summary: str
    steps_done: int = 0
    steps_total: int = 0
    variables: dict[str, Any] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    shots: list[str] = field(default_factory=list)
    folder: str = ""

    @classmethod
    def of(cls, result: "RunResult") -> "RunRecord":
        return cls(
            program=result.program,
            when=result.started.strftime("%m/%d %H:%M"),
            took=f"{result.took:.0f} 秒",
            status="ok" if result.status == "ok" else "bad",
            summary=result.summary,
            steps_done=result.steps_done,
            steps_total=result.steps_total,
            variables={k: v for k, v in result.variables.items()},
            log=list(result.log),
            shots=list(result.shots),
            folder=str(result.folder or ""),
        )


SEED_RUNS = [
    RunRecord(
        "勤怠管理.日次処理", "9/5 09:12", "1分42秒", "ok", "状態 = 本確",
        14, 14,
        {"対象日": "9/5", "結果.状態": "本確", "結果.実働": "8:15"},
        ["09:12:03 run    勤怠管理/日次処理 開始",
         "09:12:04 call   socia.session.ensure",
         "09:12:09 step 1 socia のウィンドウを前面にする  OK",
         "09:12:11 step 4 メニューが表示されていることを確認する  OK",
         "09:12:31 call   socia.attendance.日次計算(日付=9/5)",
         "09:12:38 step 9 対象日を入力する  '9/5'",
         "09:12:41 step 10 日次計算を実行する  「日次計算」(529, 518)",
         "09:13:39 step 13 当日行の状態を読む  status=「本確」",
         "09:13:45 run    完了  status=本確"],
        ["runs/20260905_091203/step01.jpg", "runs/20260905_091203/step10.jpg",
         "runs/20260905_091203/step13.jpg"],
    ),
    RunRecord(
        "マネジメント.部下の勤怠エラー確認", "9/5 17:03", "48秒", "ok",
        "エラー = 2 件", 9, 9,
        {"エラー": "[{社員番号: 02287, 内容: 退勤打刻なし}, "
                   "{社員番号: 02290, 内容: 休憩未入力}]"},
        ["17:03:01 run    マネジメント/部下の勤怠エラー確認 開始",
         "17:03:44 run    完了  件数=2"],
        ["runs/20260905_170301/step01.jpg"],
    ),
    RunRecord(
        "勤怠管理.月次締め", "8/31 17:04", "2分11秒", "bad",
        "step 9 で停止", 8, 31,
        {"未処理": "[9/28, 9/29]", "日": "9/29"},
        ["17:04:02 run    勤怠管理/月次締め 開始",
         "17:05:50 call   socia.attendance.月次確定()",
         "17:06:13 step 9 確定を押す  FAILED",
         "17:06:13 error  click \"確定\" を解決できません（NOT_FOUND）",
         "17:06:13 error  画面で近かった文字: 「確認」0.67 / 「確定する」0.61",
         "17:06:13 run    停止  step 9"],
        ["runs/20260831_170402/step08.jpg", "runs/20260831_170402/failure.png"],
    ),
]


def build_report(workspace: Workspace, record: RunRecord) -> str:
    """1 回の実行を丸ごとテキストにする。ChatGPT にそのまま貼るためのもの。

    ログ、プログラムの中身、呼ばれた実行要素の中身、画像部品のパス、読み取った
    変数の中身まで全部入れる。**変数の中身も伏せない** — 開発段階では、なぜ
    止まったかを追える情報が揃っていることの方が価値が高い、という判断
    （運用に乗せる前に見直すこと）。
    """
    out: list[str] = []
    add = out.append

    add("=" * 72)
    add(f"r10 実行レポート  {record.program}  {record.when}")
    add("=" * 72)
    add("")
    add(f"結果      : {'成功' if record.status == 'ok' else '停止'}  {record.summary}")
    add(f"所要      : {record.took}")
    add(f"ステップ  : {record.steps_done} / {record.steps_total}")
    add("")

    add("-" * 72)
    add("変数の中身")
    add("-" * 72)
    for key, value in record.variables.items():
        add(f"{key} = {value}")
    if not record.variables:
        add("(なし)")
    add("")

    add("-" * 72)
    add("ログ")
    add("-" * 72)
    out.extend(record.log or ["(なし)"])
    add("")

    add("-" * 72)
    add("スクリーンショット")
    add("-" * 72)
    out.extend(record.shots or ["(なし)"])
    add("")

    program = next((p for p in workspace.programs
                    if p.address == record.program), None)
    if program is not None:
        add("-" * 72)
        add(f"プログラム  {program.file}")
        add("-" * 72)
        try:
            add(program.file.read_text(encoding="utf-8"))
        except OSError as exc:
            add(f"(読めません: {exc})")
        add("")

        for ref in program.refs:
            element = (workspace.element(
                str(ref.target.relative_to(workspace.elements_root)
                    ).replace("\\", "."))
                if ref.target is not None and ref.kind == "element" else None)
            add("-" * 72)
            if element is None:
                add(f"参照  {ref.name}  →  {ref.shown}"
                    + ("  ← 見つかりません" if ref.kind == "missing" else ""))
                add("-" * 72)
                add("")
                continue
            add(f"実行要素  {ref.name}  →  {element.address}  ({element.file})")
            add("-" * 72)
            try:
                add(element.file.read_text(encoding="utf-8"))
            except OSError as exc:
                add(f"(読めません: {exc})")
            if element.parts:
                add("")
                add("画像部品:")
                for part in element.parts:
                    add(f"  {part}")
            add("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 小道具
# ---------------------------------------------------------------------------


class Scroller(ttk.Frame):
    """縦スクロールする入れ物。

    ホイールは ``bind_all`` ではなく、マウスが乗っている間だけ結ぶ。
    ``bind_all`` だと最後に作られた Scroller が全部を横取りしてしまう。
    """

    def __init__(self, parent, bg=BG):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.body = tk.Frame(self.canvas, bg=bg)
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        for widget in (self.canvas, self.body):
            widget.bind("<Enter>", self._grab)
            widget.bind("<Leave>", self._release)

    def _grab(self, _event=None) -> None:
        self.canvas.bind_all("<MouseWheel>", self._wheel)

    def _release(self, _event=None) -> None:
        self.canvas.unbind_all("<MouseWheel>")

    def _wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")


def button(parent, text, command, primary=False):
    return tk.Button(
        parent, text=text, font=("Meiryo UI", 9, "bold") if primary else UI_SMALL,
        bg=ACCENT if primary else "#eef0f3", fg="white" if primary else INK,
        bd=0, padx=14 if primary else 10, pady=6 if primary else 5,
        command=command, cursor="hand2",
    )


# ---------------------------------------------------------------------------
# 木（業務／システム共通）
# ---------------------------------------------------------------------------


class TreeView(tk.Frame):
    """フォルダをそのまま映す木。左が木、右が中身。

    木の上でフォルダを組み替えられる。動かした結果は本物のファイルシステムに
    そのまま出るので、エクスプローラで開いても同じものが見える。
    """

    def __init__(self, parent, app: "Studio", root: Path, kind: str):
        super().__init__(parent, bg=BG)
        self.app = app
        self.root_path = root
        self.kind = kind  # "program" / "element"
        self.paths: dict[str, Path] = {}
        self.clipboard: tuple[str, Path] | None = None
        self._drag: str | None = None

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 4))
        tk.Label(head, text="業務" if kind == "program" else "システム",
                 bg=BG, fg=INK, font=("Meiryo UI", 17, "bold")).pack(side="left")
        tk.Label(head, text=f"　{root.name}/", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        button(head, "フォルダを開く", lambda: reveal(self.root_path)).pack(side="right")
        button(head, "再読み込み", self.app.refresh_all).pack(side="right", padx=6)
        button(head, "新しいグループ",
               lambda: self._new_group()).pack(side="right", padx=6)

        self.hint = tk.Label(
            self, bg=BG, fg=SUB, font=UI_SMALL, anchor="w",
            text="ドラッグで移動、Ctrl+ドラッグで複製、Alt+ドラッグで参照。"
                 "右クリックで同じことができる。")
        self.hint.pack(fill="x", padx=20, pady=(0, 6))

        split = tk.Frame(self, bg=BG)
        split.pack(fill="both", expand=True, padx=20, pady=(0, 16))

        left = tk.Frame(split, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1, width=430)
        left.pack(side="left", fill="both")
        left.pack_propagate(False)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True, padx=2, pady=2)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._select())
        self.tree.bind("<Double-1>", lambda _e: self._open_editor())
        self.tree.bind("<Button-3>", self._context)
        self.tree.bind("<ButtonPress-1>", self._drag_start)
        self.tree.bind("<B1-Motion>", self._drag_move)
        self.tree.bind("<ButtonRelease-1>", self._drag_drop)
        self.tree.bind("<F2>", lambda _e: self._rename())

        right = tk.Frame(split, bg=CARD, highlightbackground=LINE,
                         highlightthickness=1)
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.detail = Scroller(right, bg=CARD)
        self.detail.pack(fill="both", expand=True, padx=14, pady=12)

        self.refresh()
        self._placeholder()

    # -- 木を作る -----------------------------------------------------------

    def refresh(self) -> None:
        selected = self.selected_path()
        opened = {str(self.paths[node]) for node in self.paths
                  if self.tree.exists(node) and self.tree.item(node, "open")}
        self.tree.delete(*self.tree.get_children())
        self.paths.clear()
        if self.root_path.exists():
            self._insert(("", self.root_path), opened)
        if selected is not None:
            self._reselect(selected)

    def _insert(self, where: tuple[str, Path], opened: set[str]) -> None:
        parent, folder = where
        try:
            entries = sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name))
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_dir():
                if (entry / PROGRAM_FILE).exists():
                    label, expand = f"  ▸ {entry.name}", str(entry) in opened
                elif (entry / ELEMENT_FILE).exists():
                    label, expand = f"  ◆ {entry.name}", False
                else:
                    label, expand = f"  {entry.name}", True
                node = self.tree.insert(parent, "end", text=label, open=expand)
                self.paths[node] = entry
                if not (entry / ELEMENT_FILE).exists():
                    self._insert((node, entry), opened)
            elif entry.suffix.lower() == REF_SUFFIX:
                node = self.tree.insert(parent, "end",
                                        text=f"  ⇢ {entry.stem}")
                self.paths[node] = entry

    def _reselect(self, path: Path) -> None:
        for node, candidate in self.paths.items():
            if candidate == path:
                self.tree.selection_set(node)
                self.tree.see(node)
                return

    def selected_path(self) -> Path | None:
        selection = self.tree.selection()
        return self.paths.get(selection[0]) if selection else None

    def _node_path(self, node: str) -> Path | None:
        return self.paths.get(node)

    def _drop_folder(self, path: Path | None) -> Path | None:
        """ここに置く、と言われたときの実際の受け皿。"""
        if path is None:
            return self.root_path
        if path.is_dir():
            return path
        return path.parent

    # -- ドラッグ -----------------------------------------------------------

    def _drag_start(self, event) -> None:
        self._drag = self.tree.identify_row(event.y)

    def _drag_move(self, event) -> None:
        if not self._drag:
            return
        target = self.tree.identify_row(event.y)
        if target and target != self._drag:
            self.tree.selection_set(self._drag)
            self.hint.configure(text=f"{self._action_name(event.state)}: "
                                     f"{self.tree.item(target, 'text').strip()} へ")

    @staticmethod
    def _action_name(state: int) -> str:
        if state & 0x0004:
            return "複製"
        if state & 0x20000 or state & 0x0008:
            return "参照を作る"
        return "移動"

    def _drag_drop(self, event) -> None:
        source_node, self._drag = self._drag, None
        self.hint.configure(text="ドラッグで移動、Ctrl+ドラッグで複製、"
                                 "Alt+ドラッグで参照。右クリックで同じことができる。")
        if not source_node:
            return
        target_node = self.tree.identify_row(event.y)
        if not target_node or target_node == source_node:
            return
        source = self._node_path(source_node)
        into = self._drop_folder(self._node_path(target_node))
        if source is None or into is None or source.parent == into:
            return
        self._apply(self._action_name(event.state), source, into)

    # -- 右クリック ---------------------------------------------------------

    def _context(self, event) -> None:
        node = self.tree.identify_row(event.y)
        if node:
            self.tree.selection_set(node)
        path = self.selected_path()
        menu = tk.Menu(self, tearoff=0, font=UI_SMALL)

        if path is not None:
            menu.add_command(label="コピー",
                             command=lambda: self._set_clipboard("copy", path))
            menu.add_command(label="切り取り",
                             command=lambda: self._set_clipboard("cut", path))
            menu.add_separator()
        if self.clipboard is not None:
            what = self.clipboard[1].name
            menu.add_command(label=f"「{what}」を貼り付け",
                             command=lambda: self._paste("paste"))
            menu.add_command(label=f"「{what}」への参照を作る",
                             command=lambda: self._paste("ref"))
            menu.add_separator()
        menu.add_command(label="新しいグループ", command=self._new_group)
        if path is not None:
            menu.add_command(label="名前の変更  F2", command=self._rename)
            menu.add_command(label="エクスプローラーで開く",
                             command=lambda: reveal(path))
            menu.add_separator()
            menu.add_command(label="ゴミ箱へ", command=self._trash)
        menu.tk_popup(event.x_root, event.y_root)

    def _set_clipboard(self, mode: str, path: Path) -> None:
        self.clipboard = (mode, path)
        self.hint.configure(text=f"「{path.name}」を{'複製' if mode == 'copy' else '移動'}"
                                 "する準備ができました。置きたい場所で右クリック。")

    def _paste(self, how: str) -> None:
        if self.clipboard is None:
            return
        mode, source = self.clipboard
        into = self._drop_folder(self.selected_path())
        if into is None:
            return
        action = "参照を作る" if how == "ref" else ("複製" if mode == "copy" else "移動")
        if self._apply(action, source, into) and mode == "cut" and how != "ref":
            self.clipboard = None

    # -- 実際に動かす -------------------------------------------------------

    def _apply(self, action: str, source: Path, into: Path) -> bool:
        workspace = self.app.workspace
        try:
            if action == "移動":
                if not self._confirm_move(source, into):
                    return False
                notes = workspace.move(source, into)
            elif action == "複製":
                workspace.copy(source, into)
                notes = []
            else:
                if source.suffix.lower() == REF_SUFFIX:
                    raise ValueError("参照への参照は作れません")
                workspace.make_ref(source, into)
                notes = []
        except (ValueError, OSError) as exc:
            messagebox.showerror("できませんでした", str(exc), parent=self)
            return False
        self.app.refresh_all()
        if notes:
            self.hint.configure(text="　".join(notes))
        return True

    def _confirm_move(self, source: Path, into: Path) -> bool:
        holders = self.app.workspace.refs_to(source)
        lines = [f"「{source.name}」を「{into.name}」の下へ移します。"]
        if holders:
            lines.append("")
            lines.append(f"{len(holders)} 件の参照を追従させます:")
            lines += [f"  {p.name} の「{r.name}」" for p, r in holders[:8]]
        parent = self.app.workspace.program(source.parent)
        if parent is not None:
            lines.append("")
            lines.append(f"「{parent.name}」からは呼べなくなります。")
        return messagebox.askokcancel("移動", "\n".join(lines), parent=self)

    def _rename(self) -> None:
        path = self.selected_path()
        if path is None or not path.is_dir():
            return
        workspace = self.app.workspace
        holders = workspace.refs_to(path)
        parent = workspace.program(path.parent)
        note = ""
        if parent is not None or holders:
            where = []
            if parent is not None:
                where.append(f"{parent.name} の呼び出し")
            where += [f"{p.name} の参照" for p, _r in holders[:5]]
            note = "\n\n書き換わるもの:\n  " + "\n  ".join(where)

        new_name = simpledialog.askstring(
            "名前の変更", f"「{path.name}」の新しい名前{note}",
            initialvalue=path.name, parent=self)
        if not new_name or new_name == path.name:
            return
        try:
            notes = workspace.rename(path, new_name)
        except (ValueError, OSError) as exc:
            messagebox.showerror("できませんでした", str(exc), parent=self)
            return
        self.app.refresh_all()
        self.hint.configure(text="書き換えました: " + ("　".join(notes) or "なし"))

    def _new_group(self) -> None:
        into = self._drop_folder(self.selected_path()) or self.root_path
        name = simpledialog.askstring(
            "新しいグループ", f"「{into.name}」の下に作るグループの名前",
            parent=self)
        if not name:
            return
        try:
            self.app.workspace.make_group(into, name)
        except (ValueError, OSError) as exc:
            messagebox.showerror("できませんでした", str(exc), parent=self)
            return
        self.app.refresh_all()

    def _trash(self) -> None:
        path = self.selected_path()
        if path is None:
            return
        holders = self.app.workspace.refs_to(path)
        warning = ""
        if holders:
            warning = (f"\n\n{len(holders)} 件から参照されています。"
                       "参照は壊れたまま残ります:\n  "
                       + "\n  ".join(f"{p.name} の「{r.name}」" for p, r in holders[:6]))
        if not messagebox.askokcancel(
                "ゴミ箱へ",
                f"「{path.name}」を _trash/ へ移します。消しはしません。{warning}",
                parent=self):
            return
        self.app.workspace.trash(path)
        self.app.refresh_all()

    def _open_editor(self) -> None:
        path = self.selected_path()
        if path is None:
            return
        if path.is_dir():
            for name in (PROGRAM_FILE, ELEMENT_FILE):
                if (path / name).exists():
                    open_editor(self, path / name, self.app.workspace)
                    return
        elif path.suffix.lower() == REF_SUFFIX:
            self._follow_ref(path)

    def _follow_ref(self, path: Path) -> None:
        ref = read_ref(path, self.app.workspace.root)
        if ref.target is None or not ref.target.exists():
            messagebox.showinfo("参照", f"参照先が見つかりません。\n{ref.shown}",
                                parent=self)
            return
        for name in (PROGRAM_FILE, ELEMENT_FILE):
            if (ref.target / name).exists():
                open_editor(self, ref.target / name, self.app.workspace)
                return
        reveal(ref.target)

    # -- 右側 ---------------------------------------------------------------

    def _clear(self) -> tk.Frame:
        for child in self.detail.body.winfo_children():
            child.destroy()
        return self.detail.body

    def _placeholder(self) -> None:
        box = self._clear()
        if self.kind == "program":
            text = ("左から選んでください。\n\n"
                    "▸ が付いているものがプログラムで、実行できます。\n"
                    "付いていないフォルダはただのグルーピングです。\n"
                    "⇢ は参照。そのプログラムから呼べるものです。")
        else:
            text = ("左から選んでください。\n\n"
                    "◆ が実行要素です。全て共有されるので、直す前に\n"
                    "「使っているプログラム」を確かめてください。")
        tk.Label(box, text=text, bg=CARD, fg=SUB, font=UI, justify="left",
                 anchor="w", wraplength=470).pack(fill="x", pady=6)

    def _select(self) -> None:
        path = self.selected_path()
        if path is None:
            return
        if path.is_file():
            self._show_ref(path)
        elif (path / PROGRAM_FILE).exists():
            self._show_program(path)
        elif (path / ELEMENT_FILE).exists():
            self._show_element(path)
        else:
            self._show_group(path)

    def _header(self, box, title, subtitle) -> None:
        tk.Label(box, text=title, bg=CARD, fg=INK,
                 font=("Meiryo UI", 15, "bold"), anchor="w").pack(fill="x")
        tk.Label(box, text=subtitle, bg=CARD, fg=SUB, font=UI_SMALL,
                 anchor="w").pack(fill="x", pady=(2, 12))

    def _buttons(self, box, *items) -> None:
        row = tk.Frame(box, bg=CARD)
        row.pack(anchor="w", pady=16)
        for index, (text, command, primary) in enumerate(items):
            button(row, text, command, primary=primary).pack(
                side="left", padx=(0 if index == 0 else 3, 3))

    def _show_group(self, folder: Path) -> None:
        box = self._clear()
        rel = folder.relative_to(self.root_path)
        self._header(box, folder.name, str(rel))
        contents = [p for p in folder.iterdir() if p.is_dir()]
        tk.Label(box, text="これはグルーピングのフォルダです。実行はできません。",
                 bg=CARD, fg=SUB, font=UI, anchor="w", wraplength=470,
                 justify="left").pack(fill="x")
        tk.Label(box, text=f"\n中にあるもの  {len(contents)}", bg=CARD, fg=INK,
                 font=UI_BOLD, anchor="w").pack(fill="x")
        for entry in contents:
            is_program = (entry / PROGRAM_FILE).exists()
            is_element = (entry / ELEMENT_FILE).exists()
            mark = "▸" if is_program else ("◆" if is_element else "")
            tk.Label(box, text=f"　{mark} {entry.name}", bg=CARD, fg=INK,
                     font=UI, anchor="w").pack(fill="x")
        self._buttons(box,
                      ("新しいグループ", self._new_group, False),
                      ("エクスプローラーで開く", lambda: reveal(folder), False))

    def _show_ref(self, path: Path) -> None:
        box = self._clear()
        ref = read_ref(path, self.app.workspace.root)
        self._header(box, ref.name, "参照")
        tk.Label(box, text="このプログラムから、この名前で呼べます。",
                 bg=CARD, fg=SUB, font=UI, anchor="w").pack(fill="x")
        tk.Label(box, text=f"\n参照先", bg=CARD, fg=INK, font=UI_BOLD,
                 anchor="w").pack(fill="x")
        colour = BAD if ref.kind == "missing" else ACCENT
        link = tk.Label(box, text=f"　{ref.shown}", bg=CARD, fg=colour,
                        font=UI, anchor="w", cursor="hand2")
        link.pack(fill="x")
        link.bind("<Button-1>", lambda _e: self._follow_ref(path))
        tk.Label(box, text=f"　種類: {ref.kind}", bg=CARD, fg=SUB,
                 font=UI_SMALL, anchor="w").pack(fill="x", pady=(4, 0))
        self._buttons(box,
                      ("参照先を開く", lambda: self._follow_ref(path), True),
                      ("エクスプローラーで開く", lambda: reveal(path), False))

    def _show_program(self, folder: Path) -> None:
        box = self._clear()
        program = self.app.workspace.program(folder)
        if program is None:
            self._header(box, folder.name, str(folder))
            return
        self._header(box, program.title,
                     f"{program.parent_path}　{program.schedule.raw}")
        if program.description:
            tk.Label(box, text=program.description, bg=CARD, fg=INK, font=UI,
                     wraplength=470, justify="left", anchor="w").pack(
                fill="x", pady=(0, 12))

        if program.inputs:
            tk.Label(box, text="入力", bg=CARD, fg=INK, font=UI_BOLD,
                     anchor="w").pack(fill="x")
            for spec in program.inputs:
                tk.Label(box, text=f"　{spec}", bg=CARD, fg=INK, font=UI,
                         anchor="w").pack(fill="x")
            tk.Frame(box, bg=CARD, height=10).pack()

        names = program.callable_names
        tk.Label(box, text=f"呼べるもの  {len(names)}", bg=CARD, fg=INK,
                 font=UI_BOLD, anchor="w").pack(fill="x")
        tk.Label(box, text="直下にあるものだけ。孫は呼べません。",
                 bg=CARD, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x")
        for name, thing in names.items():
            row = tk.Frame(box, bg=CARD)
            row.pack(fill="x")
            used = name in program.calls
            kind = "子プログラム" if isinstance(thing, Program) else thing.kind
            target = (thing.folder if isinstance(thing, Program) else thing.target)
            label = tk.Label(row, text=f"　{name}", bg=CARD,
                             fg=ACCENT if used else SUB, font=UI,
                             cursor="hand2", anchor="w")
            label.pack(side="left")
            if target is not None:
                label.bind("<Button-1>",
                           lambda _e, t=target: self._open_target(t))
            tk.Label(row, text=f"　{kind}" + ("" if used else "　※呼ばれていない"),
                     bg=CARD, fg=SUB if used else WARN,
                     font=UI_SMALL).pack(side="left")

        if program.unresolved:
            tk.Label(box, text=f"\n呼んでいるのに直下に無いもの  {len(program.unresolved)}",
                     bg=CARD, fg=BAD, font=UI_BOLD, anchor="w").pack(fill="x")
            tk.Label(box, text="ここに参照を置くか、子プログラムを作ってください。",
                     bg=CARD, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x")
            for call in program.unresolved:
                tk.Label(box, text=f"　{call}", bg=CARD, fg=BAD, font=UI,
                         anchor="w").pack(fill="x")

        count = program.entry_count
        tk.Label(box, text=f"\nフォルダの中身  {count} / {FILE_BUDGET}", bg=CARD,
                 fg=SUB if count <= FILE_BUDGET else BAD, font=UI_SMALL,
                 anchor="w").pack(fill="x")

        self._buttons(
            box,
            ("▶ 実行", lambda: self.app.start_run([program]), True),
            ("エディタで開く",
             lambda: open_editor(self, program.file, self.app.workspace), False),
            ("エクスプローラーで開く", lambda: reveal(folder), False),
        )

    def _open_target(self, target: Path) -> None:
        for name in (PROGRAM_FILE, ELEMENT_FILE):
            if (target / name).exists():
                open_editor(self, target / name, self.app.workspace)
                return
        reveal(target)

    def _show_element(self, folder: Path) -> None:
        box = self._clear()
        element = next((e for e in self.app.workspace.elements
                        if e.folder == folder), None)
        if element is None:
            self._header(box, folder.name, str(folder))
            return
        self._header(box, element.title, element.address)
        if element.description:
            tk.Label(box, text=element.description, bg=CARD, fg=INK, font=UI,
                     wraplength=470, justify="left", anchor="w").pack(
                fill="x", pady=(0, 12))

        grid = tk.Frame(box, bg=CARD)
        grid.pack(fill="x")
        for label, value in (("入力", "、".join(element.inputs) or "—"),
                             ("出力", "、".join(element.outputs) or "—"),
                             ("手順", f"{element.steps} ステップ")):
            row = tk.Frame(grid, bg=CARD)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=label, bg=CARD, fg=SUB, width=6, anchor="w",
                     font=UI_SMALL).pack(side="left")
            tk.Label(row, text=value, bg=CARD, fg=INK, font=UI,
                     anchor="w").pack(side="left")

        holders = self.app.workspace.refs_to(folder)
        tk.Label(box, text=f"\n使っているプログラム  {len(holders)}", bg=CARD,
                 fg=INK, font=UI_BOLD, anchor="w").pack(fill="x")
        tk.Label(box, text="実行要素は共有される。直す前にここを見ること。",
                 bg=CARD, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x")
        for program, ref in holders:
            link = tk.Label(box, text=f"　{program.address}　（{ref.name} として）",
                            bg=CARD, fg=ACCENT, font=UI, cursor="hand2",
                            anchor="w")
            link.pack(fill="x")
            link.bind("<Button-1>", lambda _e, p=program: open_editor(
                self, p.file, self.app.workspace))
        if not holders:
            tk.Label(box, text="　どこからも使われていない", bg=CARD, fg=WARN,
                     font=UI, anchor="w").pack(fill="x")

        tk.Label(box, text=f"\n画像部品  {len(element.parts)}", bg=CARD, fg=INK,
                 font=UI_BOLD, anchor="w").pack(fill="x")
        strip = tk.Frame(box, bg=CARD)
        strip.pack(anchor="w", pady=(6, 0))
        self._thumbs = []
        for part in element.parts:
            cell = tk.Frame(strip, bg="#eef0f3", highlightbackground=LINE,
                            highlightthickness=1)
            cell.pack(side="left", padx=(0, 8))
            try:
                from PIL import Image, ImageTk

                with Image.open(part) as raw:
                    raw.thumbnail((130, 60))
                    photo = ImageTk.PhotoImage(raw)
                self._thumbs.append(photo)
                tk.Label(cell, image=photo, bg="#eef0f3").pack(padx=5, pady=(5, 2))
            except Exception:
                tk.Frame(cell, bg="#d8dce2", width=110, height=40).pack(
                    padx=5, pady=(5, 2))
            tk.Label(cell, text=part.stem, bg="#eef0f3", fg=INK,
                     font=("Meiryo UI", 8)).pack(padx=6, pady=(0, 5))
        if not element.parts:
            tk.Label(box, text="　まだ無い（Win+Shift+S で切り抜いて登録する）",
                     bg=CARD, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x")

        count = element.entry_count
        tk.Label(box, text=f"\nフォルダの中身  {count} / {FILE_BUDGET}", bg=CARD,
                 fg=SUB if count <= FILE_BUDGET else BAD, font=UI_SMALL,
                 anchor="w").pack(fill="x")

        self._buttons(
            box,
            ("エディタで開く",
             lambda: open_editor(self, element.file, self.app.workspace), True),
            ("エクスプローラーで開く", lambda: reveal(element.folder), False),
        )


# ---------------------------------------------------------------------------
# 予定
# ---------------------------------------------------------------------------


class AgendaView(tk.Frame):
    """日付が土日込みで連続に並ぶ表。

    その日に走るものは日付ラベルの**下に縦に**積む。横に並べると数が増えた
    ときに画面からはみ出し、目が左右に振られる。
    """

    BACK = 3
    AHEAD = 24

    def __init__(self, parent, app: "Studio"):
        super().__init__(parent, bg=BG)
        self.app = app
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 4))
        tk.Label(head, text="予定", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        button(head, "再読み込み", self.refresh).pack(side="right")
        tk.Label(self, text="時間になったら実行を促す。無人では動かさない。"
                           "　▲▼ は同じ時刻に走るものの順番で、全ての日に効く。",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=20,
                                                    pady=(0, 8))
        self.scroller = Scroller(self)
        self.scroller.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        self.refresh()

    def refresh(self) -> None:
        for child in self.scroller.body.winfo_children():
            child.destroy()
        body = self.scroller.body
        today = date.today()
        start = today - timedelta(days=self.BACK)
        for when, due in agenda(self.app.workspace, start, self.BACK + self.AHEAD):
            self._day(body, when, due, today)

    def _day(self, parent, when: date, due: list[Program], today: date) -> None:
        is_today = when == today
        weekend = when.weekday() >= 5
        block = tk.Frame(parent, bg=BG)
        block.pack(fill="x", pady=(6, 0))

        header = tk.Frame(block, bg="#dce8fb" if is_today else "#e9ebef")
        header.pack(fill="x")
        tk.Label(header, text=f"{when.month}/{when.day}",
                 bg=header["bg"], fg=WEEKEND if weekend else INK,
                 font=("Meiryo UI", 12, "bold")).pack(side="left", padx=(10, 5),
                                                      pady=3)
        tk.Label(header, text=WEEKDAYS[when.weekday()], bg=header["bg"],
                 fg=WEEKEND if weekend else SUB,
                 font=("Meiryo UI", 10)).pack(side="left")
        if is_today:
            tk.Label(header, text="　今日", bg=header["bg"], fg=ACCENT,
                     font=("Meiryo UI", 9, "bold")).pack(side="left")
        if due:
            tk.Label(header, text=f"　{len(due)} 件", bg=header["bg"], fg=SUB,
                     font=("Meiryo UI", 9)).pack(side="left")

        if not due:
            tk.Label(block, text="　—", bg=BG, fg="#c3c8d0", font=UI_SMALL,
                     anchor="w").pack(fill="x", padx=10, pady=2)
            return

        for index, program in enumerate(due):
            self._row(block, program, due, index, when, today)

    def _row(self, parent, program: Program, due: list[Program], index: int,
             when: date, today: date) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        card.pack(fill="x", padx=(16, 0), pady=1)

        past = when < today
        mark, colour = ("●", OKC) if past else ("○", "#c3c8d0")
        if past and program.name == "月次締め":
            mark, colour = "●", BAD
        tk.Label(card, text=mark, bg=CARD, fg=colour, font=UI,
                 width=2).pack(side="left", padx=(8, 2), pady=5)
        tk.Label(card, text=program.name, bg=CARD, fg=INK,
                 font=UI).pack(side="left")
        tk.Label(card, text=f"　{program.parent_path}", bg=CARD, fg=SUB,
                 font=UI_SMALL).pack(side="left")

        # 右から詰める。時刻は押すと予定ダイアログが出る（唯一の導線）
        button(card, "編集", lambda p=program: open_editor(
            self, p.path, self.app.workspace)).pack(side="right", padx=(2, 8))
        button(card, "▶ 実行",
               lambda p=program: self.app.start_run([p])).pack(side="right",
                                                               padx=2)

        arrows = tk.Frame(card, bg=CARD)
        arrows.pack(side="right", padx=(6, 6))
        siblings = [p for p in due if p.schedule.time == program.schedule.time]
        position = siblings.index(program)
        for text, delta, enabled in (("▲", -1, position > 0),
                                     ("▼", 1, position < len(siblings) - 1)):
            widget = tk.Button(
                arrows, text=text, font=("Meiryo UI", 8),
                bg=CARD, fg=INK if enabled else "#d3d7dd", bd=0, padx=4,
                cursor="hand2" if enabled else "arrow",
                command=(lambda p=program, d=delta, s=due: self._move(p, d, s))
                if enabled else (lambda: None))
            widget.pack(side="left")

        clock = tk.Label(card, text=program.schedule.time or "時刻なし",
                         bg=CARD, fg=ACCENT, font=UI_SMALL, cursor="hand2")
        clock.pack(side="right", padx=(6, 2))
        clock.bind("<Button-1>",
                   lambda _e, p=program: self.app.open_schedule(p))

    def _move(self, program: Program, delta: int, shown: list[Program]) -> None:
        if reorder(shown, program, delta):
            self.app.refresh_all()


# ---------------------------------------------------------------------------
# 要対応・履歴
# ---------------------------------------------------------------------------


class IssuesView(tk.Frame):
    def __init__(self, parent, app: "Studio"):
        super().__init__(parent, bg=BG)
        self.app = app
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 4))
        tk.Label(head, text="要対応", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        button(head, "再読み込み", self.refresh).pack(side="right")
        tk.Label(self, text="止まった理由を調べて直す。ここが空なら安心して帰れる。",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=20,
                                                    pady=(0, 8))
        self.scroller = Scroller(self)
        self.scroller.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        self.refresh()

    def count(self) -> int:
        workspace = self.app.workspace
        stops = len([r for r in self.app.runs if r.status == "bad"])
        return (stops + len(workspace.unresolved_calls())
                + len(workspace.unused_elements()))

    def refresh(self) -> None:
        for child in self.scroller.body.winfo_children():
            child.destroy()
        body = self.scroller.body
        workspace = self.app.workspace

        for record in [r for r in self.app.runs if r.status == "bad"]:
            self._card(body, "✗", BAD, f"{record.program} が停止",
                       record.when,
                       "\n".join(record.log[-3:]),
                       [("レポートを見る", lambda r=record: self.app.show_report(r))])

        unresolved = workspace.unresolved_calls()
        if unresolved:
            lines = "\n".join(f"{p.address}  →  {call}"
                              for p, call in unresolved[:8])
            self._card(body, "⚠", WARN,
                       f"参照先の無い呼び出しが {len(unresolved)} 件", "—",
                       lines + "\n\nこれから作る実行要素。ここが「まだ無いもの」"
                               "の一覧になる。",
                       [("システムの木を開く", lambda: self.app.select_tab("system"))])

        unused = workspace.unused_elements()
        if unused:
            lines = "\n".join(e.address for e in unused[:8])
            self._card(body, "⚠", WARN,
                       f"どこからも呼ばれていない実行要素が {len(unused)} 件", "—",
                       lines, [])

        fat = [e for e in workspace.elements if e.entry_count > FILE_BUDGET]
        if fat:
            self._card(body, "⚠", WARN,
                       f"ファイルが {FILE_BUDGET} を超えるフォルダが {len(fat)} 件", "—",
                       "\n".join(f"{e.address}  {e.entry_count} ファイル" for e in fat),
                       [])

        if not body.winfo_children():
            tk.Label(body, text="いまのところ何もありません。", bg=BG, fg=SUB,
                     font=UI).pack(anchor="w", pady=20)

    def _card(self, parent, mark, colour, title, when, detail, actions) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        card.pack(fill="x", pady=4)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(head, text=f"{mark} {title}", bg=CARD, fg=colour,
                 font=UI_BOLD).pack(side="left")
        tk.Label(head, text=f"　{when}", bg=CARD, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        tk.Label(card, text=detail, bg=CARD, fg=INK, font=UI_SMALL,
                 justify="left", anchor="w").pack(fill="x", padx=14, pady=(0, 8))
        if actions:
            row = tk.Frame(card, bg=CARD)
            row.pack(anchor="w", padx=12, pady=(0, 10))
            for text, command in actions:
                button(row, text, command).pack(side="left", padx=3)


class HistoryView(tk.Frame):
    def __init__(self, parent, app: "Studio"):
        super().__init__(parent, bg=BG)
        self.app = app
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(head, text="履歴", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        button(head, "詳細を表示", self._detail, primary=True).pack(side="right")

        holder = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                          highlightthickness=1)
        holder.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        self.table = ttk.Treeview(holder, columns=("when", "took", "result"),
                                  show="tree headings", selectmode="browse")
        self.table.heading("#0", text="  プログラム")
        self.table.heading("when", text="実行")
        self.table.heading("took", text="所要")
        self.table.heading("result", text="結果")
        self.table.column("#0", width=320)
        self.table.column("when", width=110)
        self.table.column("took", width=90)
        self.table.column("result", width=220)
        self.table.pack(fill="both", expand=True, padx=2, pady=2)
        self.table.bind("<Double-1>", lambda _e: self._detail())
        self.refresh()

    def refresh(self) -> None:
        self.table.delete(*self.table.get_children())
        for index, record in enumerate(self.app.runs):
            mark = "●" if record.status == "ok" else "●"
            self.table.insert("", "end", iid=str(index),
                              text=f"  {mark} {record.program}",
                              values=(record.when, record.took, record.summary))

    def _detail(self) -> None:
        selection = self.table.selection()
        if not selection:
            messagebox.showinfo("詳細", "行を選んでください。", parent=self)
            return
        self.app.show_report(self.app.runs[int(selection[0])])


class ReportWindow(tk.Toplevel):
    """1 回の実行を丸ごとテキストで出す窓。そのまま ChatGPT に貼る。"""

    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.title(f"レポート  {title}")
        self.geometry("980x720")
        self.configure(bg=BG)

        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(bar, text=title, bg=BG, fg=INK,
                 font=("Meiryo UI", 13, "bold")).pack(side="left")
        button(bar, "全部コピー", self._copy, primary=True).pack(side="right")
        tk.Label(self, text="ログ・プログラム・実行要素・画像のパス・変数の中身を"
                            "すべて含む。ChatGPT にそのまま貼れる。",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=16)

        holder = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                          highlightthickness=1)
        holder.pack(fill="both", expand=True, padx=14, pady=12)
        self.text = tk.Text(holder, wrap="none", font=("MS Gothic", 10), bd=0,
                            padx=10, pady=8, bg=CARD, fg=INK)
        bar_y = ttk.Scrollbar(holder, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=bar_y.set)
        bar_y.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        self.text.insert("1.0", text)

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.text.get("1.0", "end-1c"))
        self.title(self.title() + "  — コピーしました")


# ---------------------------------------------------------------------------
# 本体
# ---------------------------------------------------------------------------


TABS = [("業務", "business"), ("予定", "agenda"), ("システム", "system"),
        ("要対応", "issues"), ("履歴", "history")]


class ScheduleDialog(tk.Toplevel):
    """予定を決めて、プログラムのファイルに書き戻す。

    導線は予定タブの時刻をクリックすること。設定の置き場は索引ではなく
    ``.r10`` の docstring なので、フォルダごとコピーすれば予定も付いてくる。
    """

    KINDS = (("毎日", "毎日"), ("毎週", "毎週"), ("毎月", "毎月"),
             ("手動", "予定なし（手動で実行）"))

    def __init__(self, parent, program: Program, on_save):
        super().__init__(parent)
        self.program = program
        self.on_save = on_save
        self.title("予定")
        self.configure(bg=BG)
        self.geometry("420x400")
        self.transient(parent)

        tk.Label(self, text=program.title, bg=BG, fg=INK,
                 font=("Meiryo UI", 14, "bold")).pack(anchor="w", padx=22,
                                                      pady=(18, 2))
        tk.Label(self, text=program.address, bg=BG, fg=SUB,
                 font=UI_SMALL).pack(anchor="w", padx=22, pady=(0, 14))

        schedule = program.schedule
        self.kind = tk.StringVar(value=schedule.kind)
        for value, label in self.KINDS:
            tk.Radiobutton(self, text=label, value=value, variable=self.kind,
                           bg=BG, fg=INK, activebackground=BG, anchor="w",
                           font=UI, command=self._toggle).pack(fill="x",
                                                               padx=24, pady=1)

        self.extra = tk.Frame(self, bg=BG)
        self.extra.pack(fill="x", padx=24, pady=(10, 0))

        self.weekday = tk.StringVar(
            value=WEEKDAYS[schedule.weekday] if schedule.weekday is not None
            else "月")
        self.day = tk.StringVar(
            value="末日" if schedule.day == -1
            else (str(schedule.day) if schedule.day else "1"))
        self.time = tk.StringVar(value=schedule.time or "09:00")

        row = tk.Frame(self, bg=BG)
        row.pack(anchor="w", padx=24, pady=(12, 0))
        tk.Label(row, text="時刻", bg=BG, fg=SUB, font=UI_SMALL,
                 width=6, anchor="w").pack(side="left")
        tk.Entry(row, textvariable=self.time, width=8, font=UI).pack(side="left")

        tk.Label(self, text="時間になったら実行を促す通知を出す。"
                           "無人では動かさない。",
                 bg=BG, fg=SUB, font=("Meiryo UI", 8), justify="left",
                 wraplength=360).pack(anchor="w", padx=24, pady=(16, 0))

        buttons = tk.Frame(self, bg=BG)
        buttons.pack(anchor="e", padx=20, pady=18)
        button(buttons, "キャンセル", self.destroy).pack(side="left", padx=4)
        button(buttons, "保存", self._save, primary=True).pack(side="left")
        self._toggle()

    def _toggle(self) -> None:
        for child in self.extra.winfo_children():
            child.destroy()
        kind = self.kind.get()
        if kind == "毎週":
            tk.Label(self.extra, text="曜日", bg=BG, fg=SUB, font=UI_SMALL,
                     width=6, anchor="w").pack(side="left")
            for label in WEEKDAYS:
                tk.Radiobutton(self.extra, text=label, value=label,
                               variable=self.weekday, bg=BG, fg=INK,
                               activebackground=BG, font=UI_SMALL).pack(
                    side="left")
        elif kind == "毎月":
            tk.Label(self.extra, text="日", bg=BG, fg=SUB, font=UI_SMALL,
                     width=6, anchor="w").pack(side="left")
            tk.Entry(self.extra, textvariable=self.day, width=8,
                     font=UI).pack(side="left")
            tk.Label(self.extra, text="　1〜31 または 末日", bg=BG, fg=SUB,
                     font=("Meiryo UI", 8)).pack(side="left")

    def _save(self) -> None:
        kind = self.kind.get()
        clock = self.time.get().strip()
        if kind == "手動":
            raw = "手動"
        elif kind == "毎日":
            raw = f"毎日 {clock}".strip()
        elif kind == "毎週":
            raw = f"毎週 {self.weekday.get()} {clock}".strip()
        else:
            raw = f"毎月 {self.day.get()} {clock}".strip()
        write_meta(self.program.file, "schedule", raw)
        self.destroy()
        self.on_save()


class Studio(tk.Tk):
    def __init__(self, root: Path):
        super().__init__()
        self.workspace = Workspace.load(root)
        self.runs = list(SEED_RUNS)
        self.title("r10")
        self.geometry("1240x820")
        self.configure(bg=BG)

        self.overlay = Overlay(self, on_click=self.pause_run)
        self.session: Session | None = None
        self.control: Control | None = None
        self._worker: threading.Thread | None = None
        self._pause_window: tk.Toplevel | None = None

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", font=UI, rowheight=26, background=CARD,
                        fieldbackground=CARD)
        style.configure("Treeview.Heading", font=UI_SMALL)

        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True)

        side = tk.Frame(outer, bg=SIDEBAR, width=176)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Label(side, text="  r10", bg=SIDEBAR, fg="white",
                 font=("Meiryo UI", 17, "bold"), anchor="w").pack(
            fill="x", pady=(18, 16), padx=12)

        self.nav: dict[str, tk.Button] = {}
        for label, key in TABS:
            widget = tk.Button(side, text=f"  {label}", anchor="w", font=UI,
                               bg=SIDEBAR, fg=SIDEBAR_INK,
                               activebackground="#2d333b",
                               activeforeground="white", bd=0, padx=14, pady=10,
                               cursor="hand2",
                               command=lambda k=key: self.select_tab(k))
            widget.pack(fill="x")
            self.nav[key] = widget

        tk.Frame(side, bg=SIDEBAR).pack(fill="both", expand=True)
        tk.Label(side, text=f"  {self.workspace.root}", bg=SIDEBAR, fg="#6e7681",
                 font=("Meiryo UI", 8), anchor="w", wraplength=160,
                 justify="left").pack(fill="x", padx=12, pady=(0, 10))

        self.body = tk.Frame(outer, bg=BG)
        self.body.pack(side="left", fill="both", expand=True)

        self.views = {
            "business": TreeView(self.body, self, self.workspace.programs_root,
                                 "program"),
            "system": TreeView(self.body, self, self.workspace.elements_root,
                               "element"),
            "agenda": AgendaView(self.body, self),
            "issues": IssuesView(self.body, self),
            "history": HistoryView(self.body, self),
        }
        self.current: str | None = None
        self.select_tab("business")
        self._badge()

    # -- タブ ---------------------------------------------------------------

    def select_tab(self, key: str) -> None:
        if self.current is not None:
            self.views[self.current].pack_forget()
        self.views[key].pack(fill="both", expand=True)
        self.current = key
        for name, widget in self.nav.items():
            widget.configure(bg="#2d333b" if name == key else SIDEBAR,
                             fg="white" if name == key else SIDEBAR_INK)

    def _badge(self) -> None:
        count = self.views["issues"].count()
        label = "要対応" + (f"   {count}" if count else "")
        self.nav["issues"].configure(text=f"  {label}")

    def refresh_all(self) -> None:
        self.workspace.reload()
        self.views["business"].refresh()
        self.views["system"].refresh()
        self.views["agenda"].refresh()
        self.views["issues"].refresh()
        self.views["history"].refresh()
        self._badge()

    def open_schedule(self, program: Program) -> None:
        ScheduleDialog(self, program, self.refresh_all)

    def open_element(self, address: str) -> None:
        element = self.workspace.element(address)
        if element is not None:
            open_editor(self, element.file, self.workspace)

    def show_report(self, record: RunRecord) -> None:
        ReportWindow(self, record.program, build_report(self.workspace, record))

    # -- 実行 ---------------------------------------------------------------
    #
    # 実行は別のスレッドで走らせる。Tk は他のスレッドから触れないので、進捗も
    # 問い合わせも `after` で本体側へ渡す。

    def start_run(self, programs: list[Program]) -> None:
        if not programs or self.session is not None:
            return
        program = programs[0]
        self.control = Control(on_progress=self._progress)
        self.session = Session(
            self.workspace,
            control=self.control,
            ask=self._ask,
            confirm=self._confirm,
        )
        self.overlay.set_level(0.0)
        self.overlay.set_paused(False)
        self.overlay.show()
        self.iconify()
        self._worker = threading.Thread(
            target=self._run_worker, args=(program,), daemon=True)
        self._worker.start()

    def _run_worker(self, program: Program) -> None:
        assert self.session is not None
        try:
            result = self.session.run(program)
        except Exception as exc:  # 予期しないものも握って画面へ返す
            result = RunResult(program.address, datetime.now(), 0.0, "failed",
                               f"{type(exc).__name__}: {exc}")
        self.after(0, lambda: self._finished(result))

    def _progress(self, value: float) -> None:
        self.after(0, lambda: self.overlay.set_level(value))

    def _finished(self, result: RunResult) -> None:
        self._close_pause_window()
        self.overlay.hide()
        self.session = None
        self.control = None
        self.deiconify()
        self.lift()
        self.runs.insert(0, RunRecord.of(result))
        self.views["history"].refresh()
        self.refresh_all()
        Result(self, result)

    # -- 実行中に人へ聞く ---------------------------------------------------

    def _on_main(self, work) -> Any:
        """別スレッドから本体側に用事を頼み、答えが返るまで待つ。"""
        box: dict[str, Any] = {}
        done = threading.Event()

        def call() -> None:
            was_hidden = self.state() == "iconic"
            if was_hidden:
                self.deiconify()
                self.lift()
            try:
                box["value"] = work()
            finally:
                if was_hidden:
                    self.iconify()
                done.set()

        self.after(0, call)
        done.wait()
        return box.get("value")

    def _ask(self, name: str, _default: Any) -> Any:
        value = self._on_main(lambda: simpledialog.askstring(
            "入力", f"「{name}」を入れてください", parent=self))
        if value is None and self.control is not None:
            self.control.abort()
        return value

    def _confirm(self, message: str) -> bool:
        return bool(self._on_main(lambda: messagebox.askokcancel(
            "確認", message, parent=self)))

    # -- 止める -------------------------------------------------------------

    def pause_run(self) -> None:
        """丸をクリックしたとき。止めて、管理画面を前に戻す。

        キーボードの割り込みは持たない。実行中は管理画面が引っ込んでいるので
        Tk のキーバインドは届かず、届かせるには system-wide のフックが要る。
        丸を押すだけで足りると触って分かったので、その複雑さは持ち込まない。
        """
        if self.control is None or not self.overlay.visible:
            return
        self.control.pause()
        self.overlay.set_paused(True)
        self.deiconify()
        self.lift()
        self._show_pause_window()

    def _show_pause_window(self) -> None:
        if self._pause_window is not None and self._pause_window.winfo_exists():
            self._pause_window.lift()
            return
        win = tk.Toplevel(self)
        self._pause_window = win
        win.title("一時停止中")
        win.configure(bg=BG)
        win.geometry("380x180")
        win.transient(self)
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._resume)
        tk.Label(win, text="一時停止中", bg=BG, fg=WARN,
                 font=("Meiryo UI", 15, "bold")).pack(anchor="w", padx=22,
                                                      pady=(20, 4))
        tk.Label(win, text="画面はそのまま止まっています。\n"
                           "触ってから再開しても、中止しても構いません。",
                 bg=BG, fg=SUB, font=UI, justify="left").pack(anchor="w", padx=22)
        row = tk.Frame(win, bg=BG)
        row.pack(anchor="e", padx=18, pady=18)
        button(row, "中止", self._abort).pack(side="left", padx=4)
        button(row, "再開", self._resume, primary=True).pack(side="left")

    def _close_pause_window(self) -> None:
        if self._pause_window is not None and self._pause_window.winfo_exists():
            self._pause_window.destroy()
        self._pause_window = None

    def _resume(self) -> None:
        self._close_pause_window()
        if self.control is not None:
            self.control.resume()
        self.overlay.set_paused(False)
        self.iconify()

    def _abort(self) -> None:
        self._close_pause_window()
        if self.control is not None:
            self.control.abort()
        self.overlay.set_paused(False)


class Result(tk.Toplevel):
    def __init__(self, parent, result: RunResult):
        super().__init__(parent)
        self.title("実行結果")
        self.configure(bg=BG)
        self.geometry("560x380")
        self.transient(parent)

        mark, colour, title = {
            "ok": ("●", OKC, "完了しました"),
            "stopped": ("■", WARN, "中断しました"),
        }.get(result.status, ("●", BAD, "止まりました"))

        tk.Label(self, text=f"{mark} {title}", bg=BG, fg=colour,
                 font=("Meiryo UI", 15, "bold")).pack(anchor="w", padx=22,
                                                      pady=(20, 2))
        tk.Label(self, text=result.program, bg=BG, fg=SUB,
                 font=UI).pack(anchor="w", padx=22)

        card = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        card.pack(fill="x", padx=22, pady=14)
        rows = [("所要", f"{result.took:.0f} 秒"),
                ("手順", f"{result.steps_done} ステップ"),
                ("結果", result.summary)]
        for label, value in rows:
            row = tk.Frame(card, bg=CARD)
            row.pack(fill="x", padx=14, pady=5)
            tk.Label(row, text=label, bg=CARD, fg=SUB, width=6, anchor="w",
                     font=UI_SMALL).pack(side="left")
            tk.Label(row, text=str(value)[:300], bg=CARD, fg=INK, font=UI,
                     anchor="w", justify="left", wraplength=420).pack(side="left")

        if result.folder is not None:
            tk.Label(self, text=f"記録  {result.folder}", bg=BG, fg=SUB,
                     font=("Meiryo UI", 8)).pack(anchor="w", padx=22)

        row = tk.Frame(self, bg=BG)
        row.pack(anchor="w", padx=20, pady=12)
        record = RunRecord.of(result)
        button(row, "レポートを見る",
               lambda: parent.show_report(record), primary=True).pack(side="left")
        if result.folder is not None:
            button(row, "記録のフォルダを開く",
                   lambda: reveal(result.folder)).pack(side="left", padx=4)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(argv[0]) if argv and not argv[0].startswith("-") else Path.cwd()
    enable_dpi()
    app = Studio(root)
    if "--selftest" in argv:
        for _label, key in TABS:
            app.select_tab(key)
        app.update_idletasks()
        app.destroy()
        print("selftest ok")
        return 0
    app.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(argv[0]) if argv and not argv[0].startswith("-") else Path.cwd()
    enable_dpi()
    app = Studio(root)
    if "--selftest" in argv:
        for _label, key in TABS:
            app.select_tab(key)
        app.update_idletasks()
        app.destroy()
        print("selftest ok")
        return 0
    app.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
