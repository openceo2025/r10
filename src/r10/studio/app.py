"""r10 の管理画面。

タブは 5 枚:

    プログラム  programs/ と elements/ の木を左右に並べる。組み立てる場所
    予定      日付が土日込みで連続で並ぶ表。その日に走るものが見える
    きょう    常駐している r10 が今日やったこと。判断の根拠と承認待ちも
    要対応    止まったもの、参照先の無い呼び出し、使われていない部品
    履歴      実行の記録。1 件ずつ ChatGPT に丸ごと渡せる形で書き出せる

閉じている間は常駐も止まる。r10 は人の PC を借りて動く道具で、画面が要る
（docs/DECISIONS.md D-049）。

木はフォルダそのものなので、細かい閲覧と編集は「エクスプローラーで開く」で
Windows に投げる。専用エディタは、リンクが辿れることと画像部品が横に見える
ことだけのために置いてある。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import simpledialog, ttk
from typing import Any

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

from r10.agent.trail import Trail
from r10.control import Control
from r10.session import RunResult, Session
from r10.studio.editor import hide_editors, open_editor, reveal, show_editors
from r10.studio.model import (
    ELEMENT_FILE,
    FILE_BUDGET,
    PROGRAM_FILE,
    REF_SUFFIX,
    WEEKDAYS,
    Program,
    Schedule,
    Workspace,
    agenda,
    read_ref,
    reorder,
    write_meta,
)
from r10.studio.history import RunRecord, load_records
from r10.studio.overlay import Overlay
from r10.studio.scan import ScanPanel
from r10.studio.timer import INTERVAL_MS, describe_late, due_now
from r10.studio.lab import LabView
from r10.studio.connections import ConnectionsView
from r10.studio.today import TodayView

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
# 窓を引っ込めてから撮るまでの間。短すぎると r10 自身が写り込む。
GRAB_SETTLE = 0.18
# 判定器を起こせなかったあと、次に試すまでの秒数（同じ警告を連打しない）。
RETRY_JUDGE = 30.0
# 実行結果の窓を出しておく長さ（ミリ秒）。過ぎたら閉じる。結果は「履歴」に
# 残っている。閉じずに置くと、実行のたびに窓が重なって影が分厚くなった
# （社長の報告 2026-11-15、D-091）。
RESULT_LINGER_MS = 120_000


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
    if record.status == "ok" and not record.variables:
        # 出力の無い実行要素（Action-only element）は、最後まで通れば完了。
        # 出力が無いことは失敗ではない（D-070）
        add("出力      : なし")
    add("")

    add("-" * 72)
    add("変数の中身")
    add("-" * 72)
    for key, value in record.variables.items():
        # 一覧（rows で読んだ表）は 1 行ずつ。30 行の表が 1 行になると読めない。
        if isinstance(value, list):
            add(f"{key} = {len(value)} 行")
            for index, item in enumerate(value, start=1):
                add(f"  {index:>3}. {item}")
        else:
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

    HINT = {
        "program": "スキルをここへドラッグすると、呼べるようになります。",
        "element": "画面を操作する手順。左へドラッグして使わせます。",
    }
    NEW_LABEL = {"program": "＋ プログラム", "element": "＋ スキル"}
    TITLE = {"program": "プログラム", "element": "スキル"}
    WIDTH = {"program": 380, "element": 380}

    def __init__(self, parent, app: "Studio", root: Path, kind: str, *,
                 detail_host=None, width: int | None = None):
        super().__init__(parent, bg=BG)
        self.app = app
        self.root_path = root
        self.kind = kind  # "program" / "element"
        self.paths: dict[str, Path] = {}
        self.clipboard: tuple[str, Path] | None = None
        self._drag: str | None = None
        # 相手の列。スキル → プログラムのドラッグでショートカットを作るため
        self.partner: "TreeView | None" = None

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", pady=(12, 4))
        tk.Label(head, text=self.TITLE[kind], bg=BG, fg=INK,
                 font=("Meiryo UI", 14, "bold")).pack(side="left")
        tk.Label(head, text=f"　{root.name}/", bg=BG, fg=SUB,
                 font=("Meiryo UI", 8)).pack(side="left")

        tools = tk.Frame(self, bg=BG)
        tools.pack(fill="x", pady=(0, 4))
        button(tools, self.NEW_LABEL[kind], lambda: self._new_item(),
               primary=True).pack(side="left")

        # 高さを固定する。文の長さで列の頭がずれると、2 本の木が揃わない。
        self.hint = tk.Label(self, bg=BG, fg=SUB, font=("Meiryo UI", 8),
                             anchor="nw", wraplength=(width or self.WIDTH[kind]) - 8,
                             justify="left", height=2, text=self.HINT[kind])
        self.hint.pack(fill="x", pady=(0, 4))

        box = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                       highlightthickness=1)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True, padx=2, pady=2)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._select())
        self.tree.bind("<Double-1>", lambda _e: self._open_editor())
        self.tree.bind("<Button-3>", self._context)
        self.tree.bind("<ButtonPress-1>", self._drag_start)
        self.tree.bind("<B1-Motion>", self._drag_move)
        self.tree.bind("<ButtonRelease-1>", self._drag_drop)
        self.tree.bind("<F2>", lambda _e: self._rename())

        # 詳細は共有できる。2 本の木が同じ右半分を使い、選んだ方が映る。
        self.owns_detail = detail_host is None
        if detail_host is None:
            right = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                             highlightthickness=1)
            right.pack(fill="both", expand=True, pady=(8, 0))
            self.detail = Scroller(right, bg=CARD)
            self.detail.pack(fill="both", expand=True, padx=14, pady=12)
        else:
            self.detail = detail_host

        self.refresh()
        if self.owns_detail:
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
                    if not self._usable_program(entry):
                        label += "（下書き）"
                elif (entry / ELEMENT_FILE).exists():
                    label, expand = f"  ◆ {entry.name}", False
                    if not _usable_skill(entry):
                        label += "（下書き）"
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

    def _usable_program(self, folder: Path) -> bool:
        """頼まれて走らせる候補になるプログラムか（木に「下書き」と出すため）。"""
        workspace = self.app.workspace
        program = workspace.program(folder)
        return program is None or readiness_of_program(workspace, program).ready

    def _reselect(self, path: Path) -> None:
        for node, candidate in self.paths.items():
            if candidate == path:
                self.tree.selection_set(node)
                self.tree.see(node)
                return

    def reveal(self, path: Path) -> bool:
        """その場所まで木を開いて選ぶ。見つからなければ読み直してもう一度。"""
        path = Path(path)
        for _ in range(2):
            for node, candidate in self.paths.items():
                if candidate == path:
                    self.tree.see(node)
                    self.tree.selection_set(node)
                    self.tree.focus(node)
                    return True
            self.refresh()
        return False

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

    def _pane_under(self, event) -> "TreeView | None":
        """指を離した場所にある列。列をまたいだドラッグを拾うため。"""
        try:
            widget = self.winfo_toplevel().winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            return None
        while widget is not None:
            if isinstance(widget, TreeView):
                return widget
            widget = getattr(widget, "master", None)
        return None

    def _drag_drop(self, event) -> None:
        source_node, self._drag = self._drag, None
        self.hint.configure(text=self.HINT[self.kind])
        if not source_node:
            return
        source = self._node_path(source_node)
        if source is None:
            return

        pane = self._pane_under(event)
        if pane is not None and pane is not self:
            self._drop_across(pane, source, event)
            return

        target_node = self.tree.identify_row(event.y)
        if not target_node or target_node == source_node:
            return
        into = self._drop_folder(self._node_path(target_node))
        if into is None or source.parent == into:
            return
        self._apply(self._action_name(event.state), source, into)

    def _drop_across(self, pane: "TreeView", source: Path, event) -> None:
        """列をまたいだドラッグ。**スキル → プログラムの一方向だけ**。

        逆を許すと、プログラム（業務の流れ）がスキルの下に入り込む。上位層は
        画面を触らない・下位層は変数を知らない、という 2 層の向きが崩れるので、
        ここで断る。断り方は「できません」ではなく、何が正しいのかを言う。
        """
        if not (self.kind == "element" and pane.kind == "program"):
            pane.hint.configure(
                text="プログラムはスキルの下に置けません。"
                     "スキルをプログラム側へドラッグしてください（逆向きです）。")
            return
        y = event.y_root - pane.tree.winfo_rooty()
        into = pane._drop_folder(pane._node_path(pane.tree.identify_row(y)))
        if into is None:
            into = pane.root_path
        if pane._apply("参照を作る", source, into):
            pane.hint.configure(
                text=f"「{into.name}」から {source.name} を呼べるようになりました。")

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
        menu.add_command(label=self.NEW_LABEL[self.kind].replace("＋ ", "新しい"),
                         command=self._new_item)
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
        self.hint.configure(text=f"「{path.name}」を"
                                 f"{'複製' if mode == 'copy' else '移動'}"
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

    def _new_item(self) -> None:
        """作って、すぐ開く。空のフォルダを置いて終わりにしない。

        ここで開いたエディタには「ChatGPT の返事を貼る」がある。木で作って、
        開いて、貼って、保存する — それが 1 本の線になるようにしている。
        """
        into = self._drop_folder(self.selected_path()) or self.root_path
        what = "プログラム" if self.kind == "program" else "実行要素"
        name = simpledialog.askstring(
            f"新しい{what}", f"「{into.name}」の下に作る{what}の名前", parent=self)
        if not name:
            return
        try:
            created = self.app.workspace.make_item(into, name, self.kind)
        except (ValueError, OSError) as exc:
            messagebox.showerror("できませんでした", str(exc), parent=self)
            return
        self.app.refresh_all()
        open_editor(self, created, self.app.workspace)

    def _scan(self) -> None:
        """選んでいるフォルダを保存先にして、画面から取り込む。"""
        into = self._drop_folder(self.selected_path()) or self.root_path
        self.app.start_scan(into)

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
        tk.Label(box, text="\n参照先", bg=CARD, fg=INK, font=UI_BOLD,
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

        self._readiness_line(box, readiness_of_program(self.app.workspace, program))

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

    def _readiness_line(self, box, state) -> None:
        """「使える / 下書き」と、下書きならその理由。"""
        from r10 import readiness

        if state.ready:
            text, colour = f"状態: {readiness.READY}（頼まれたら走らせる候補になります）", OKC
        else:
            text = (f"状態: {readiness.DRAFT}　頼まれても走らせません。"
                    f"理由: {state.why()}")
            colour = WARN
        tk.Label(box, text=text, bg=CARD, fg=colour, font=UI_SMALL, wraplength=470,
                 justify="left", anchor="w").pack(fill="x", pady=(0, 6))

    def _set_status(self, folder: Path, status: str) -> None:
        from r10 import readiness

        problems = readiness.of_skill(folder).problems
        if status == readiness.READY and problems:
            messagebox.showwarning(
                "まだ使えません",
                "次のところを直すまで「使える」にはなりません。\n\n" + "、".join(problems),
                parent=self)
            return
        readiness.mark(folder, status)
        self.app.trail.add("note", f"{folder.name} を「{status}」にしました（人が切り替え）")
        self.app.refresh_all()
        self._show_element(folder)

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
        from r10 import readiness

        state = readiness.of_skill(folder)
        self._readiness_line(box, state)
        # 人が状態を切り替えられる。試せないもの（実際に投稿してしまう、など）は
        # 見て確かめたうえで「使える」にする（D-066）。
        flip = ((f"「{readiness.READY}」にする", readiness.READY) if not state.ready else
                (f"「{readiness.DRAFT}」に戻す", readiness.DRAFT))
        tk.Button(box, text=flip[0], font=UI_SMALL, bg=CARD, fg=ACCENT, bd=0,
                  cursor="hand2", anchor="w",
                  command=lambda: self._set_status(folder, flip[1])).pack(
            anchor="w", pady=(0, 10))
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


class Workbench(tk.Frame):
    """プログラムとスキルを**同じ画面に**並べる。

    別のタブに分かれていると、スキルをプログラムへドラッグできない——それが
    2 つを繋ぐ唯一の操作なのに。左にプログラム、右隣にスキル、右半分に選んだ
    ものの詳細。詳細は 1 つを共有し、最後に触った木のものが映る。

    ドラッグは**スキル → プログラムの一方向だけ**通す（`_drop_across`）。
    """

    def __init__(self, parent, app: "Studio"):
        super().__init__(parent, bg=BG)
        self.app = app

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 0))
        tk.Label(head, text="プログラム", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        tk.Label(head, text="　スキルを組み立てて、業務にする",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(side="left")
        button(head, "新しいスキルを作る", self.app.make_skill,
               primary=True).pack(side="right")

        split = tk.Frame(self, bg=BG)
        split.pack(fill="both", expand=True, padx=20, pady=(0, 16))

        right = tk.Frame(split, bg=CARD, highlightbackground=LINE,
                         highlightthickness=1)
        right.pack(side="right", fill="both", expand=True, padx=(12, 0))
        self.detail = Scroller(right, bg=CARD)
        self.detail.pack(fill="both", expand=True, padx=14, pady=12)

        columns = tk.Frame(split, bg=BG)
        columns.pack(side="left", fill="y")

        self.programs = self._column(columns, self.app.workspace.programs_root,
                                     "program")
        self.elements = self._column(columns, self.app.workspace.elements_root,
                                     "element", pad=(14, 0))
        self.programs.partner = self.elements
        self.elements.partner = self.programs
        self.programs._placeholder()

    def _column(self, parent, root: Path, kind: str, pad=(0, 0)) -> TreeView:
        holder = tk.Frame(parent, bg=BG, width=TreeView.WIDTH[kind])
        holder.pack(side="left", fill="y", padx=pad)
        holder.pack_propagate(False)
        pane = TreeView(holder, self.app, root, kind, detail_host=self.detail,
                        width=TreeView.WIDTH[kind])
        pane.pack(fill="both", expand=True)
        return pane

    def refresh(self) -> None:
        self.programs.refresh()
        self.elements.refresh()

    def focus_tree(self, kind: str) -> None:
        pane = self.programs if kind == "program" else self.elements
        pane.tree.focus_set()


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
        tk.Label(self, text="管理画面を開いている間、時刻が来たら走らせる。"
                           "　▲▼ は同じ時刻に走るものの順番で、全ての日に効く。"
                           "　右のプログラムを日付へドラッグすると予定に入る。",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(anchor="w", padx=20,
                                                    pady=(0, 8))

        split = tk.Frame(self, bg=BG)
        split.pack(fill="both", expand=True, padx=20, pady=(0, 16))

        # 右にプログラムの木。予定は**プログラムの属性**なので、入れる操作は
        # 「どれを」から始まる。木がここに無いと、一度別のタブへ行って名前を
        # 覚えて戻る、という往復になる。
        side = tk.Frame(split, bg=BG, width=TreeView.WIDTH["program"])
        side.pack(side="right", fill="y", padx=(14, 0))
        side.pack_propagate(False)
        self.picker = TreeView(side, app, app.workspace.programs_root,
                               "program", detail_host=None,
                               width=TreeView.WIDTH["program"])
        self.picker.pack(fill="both", expand=True)
        self.picker.hint.configure(text="日付へドラッグすると予定に入ります。")
        self.picker.tree.bind("<ButtonRelease-1>", self._dropped, add="+")

        self.scroller = Scroller(split)
        self.scroller.pack(side="left", fill="both", expand=True)
        self._days: list[tuple[tk.Widget, date]] = []
        self.refresh()

    def refresh(self) -> None:
        for child in self.scroller.body.winfo_children():
            child.destroy()
        self._days = []
        body = self.scroller.body
        today = date.today()
        start = today - timedelta(days=self.BACK)
        for when, due in agenda(self.app.workspace, start, self.BACK + self.AHEAD):
            self._day(body, when, due, today)
        if hasattr(self, "picker"):
            self.picker.refresh()

    def _dropped(self, event) -> None:
        """木から日付の上で指を離したら、その日に合う予定を用意して聞く。

        予定はプログラムの属性なので、落とした日そのものが保存されるわけでは
        ない。落とした日から**繰り返し方を推測**して（平日なら毎週その曜日、
        月末なら毎月末日）、ダイアログに入れて人に確かめてもらう。
        """
        program = self.app.workspace.program(self.picker.selected_path() or Path("."))
        if program is None:
            return
        when = self._day_under(event)
        if when is None:
            return
        self.app.open_schedule(program, suggest=suggest_schedule(when))

    def _day_under(self, event) -> "date | None":
        for widget, when in self._days:
            try:
                x, y = widget.winfo_rootx(), widget.winfo_rooty()
                if (x <= event.x_root < x + widget.winfo_width()
                        and y <= event.y_root < y + widget.winfo_height()):
                    return when
            except tk.TclError:
                continue
        return None

    def _day(self, parent, when: date, due: list[Program], today: date) -> None:
        is_today = when == today
        weekend = when.weekday() >= 5
        block = tk.Frame(parent, bg=BG)
        block.pack(fill="x", pady=(6, 0))
        self._days.append((block, when))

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
        return (stops + len(getattr(self.app, "late", []))
                + len(workspace.unresolved_calls())
                + len(workspace.unused_elements()))

    def refresh(self) -> None:
        for child in self.scroller.body.winfo_children():
            child.destroy()
        body = self.scroller.body
        workspace = self.app.workspace

        # 予定を過ぎたものが最初。走らなかったことは、止まったことより気づき
        # にくい——画面には何も起きないので。
        for message in getattr(self.app, "late", []):
            self._card(body, "⏰", WARN, "予定の時刻を過ぎています", "—", message,
                       [("予定を見る", lambda: self.app.select_tab("agenda"))])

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
                       [("スキルの木を開く", lambda: self.app.select_tab("work"))])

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


TABS = [("プログラム", "work"), ("予定", "agenda"), ("きょう", "today"),
        ("要対応", "issues"), ("履歴", "history"), ("実験室", "lab"),
        ("つなぎ先", "connections")]


def _front_title() -> str:
    """いま前面にある窓の題。録画の 1 手目にする。"""
    try:
        from r10 import window as win

        return win.title_of(win.foreground_handle())
    except Exception:
        return ""


def suggest_schedule(when: date) -> Schedule:
    """落とした日から、繰り返し方を推測する。

    予定は日ではなくプログラムの属性なので、「この日に 1 回」は表せない。
    落とした日が月末なら毎月末日、それ以外は毎週その曜日、と読み替える。
    土日に落とされたらそのまま毎週土（日）にする——直したければダイアログで
    直せばいい。**推測は必ず人に見せてから保存する。**
    """
    if (when + timedelta(days=1)).day == 1:
        return Schedule("毎月", day=-1, time="09:00", raw="毎月 末日 09:00")
    return Schedule("毎週", weekday=when.weekday(), time="09:00",
                    raw=f"毎週 {WEEKDAYS[when.weekday()]} 09:00")


class ScheduleDialog(tk.Toplevel):
    """予定を決めて、プログラムのファイルに書き戻す。

    導線は予定タブの時刻をクリックすること。設定の置き場は索引ではなく
    ``.r10`` の docstring なので、フォルダごとコピーすれば予定も付いてくる。
    """

    KINDS = (("毎日", "毎日"), ("毎週", "毎週"), ("毎月", "毎月"),
             ("手動", "予定なし（手動で実行）"))

    def __init__(self, parent, program: Program, on_save, suggest=None):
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

        # 木からドラッグして来たときは、落とした日から推測したものを見せる
        schedule = suggest or program.schedule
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
        self.runs = load_records(self.workspace.root)
        self.title("r10")
        self.geometry("1240x820")
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self.close)

        # 常駐の持ちもの。パンくずは 1 日 1 本、判定器は要るまで作らない。
        self.trail = Trail(self.workspace.root)
        self._judge: Any = None
        self._judge_tried = False
        self._judge_tried_at = 0.0
        self.judge_state = "判定器: まだ起こしていません"
        self.mic_state = ""
        self.mic: Any = None
        self.resident: Any = None
        self._talk_started = 0.0
        self._watcher: Any = None
        self._recorder: Any = None
        # 録っているもの: (名前, 頼まれたこと, 埋める骨組みのフォルダ か None)
        self._recording: tuple[str, str, Path | None] = ("", "", None)
        self._talk_back = ""  # 話し終わったら戻る顔
        self._band_out = False  # 帯を出しているか
        # 依頼の話が終わってから出す実行結果（D-066）
        self._result_after_talk: RunResult | None = None
        # 出している実行結果の窓。新しい結果を出す前に、前のものを閉じる（D-091）
        self._result_windows: list[tk.Toplevel] = []
        self._shown_png: bytes | None = None  # 📷 で見せてもらった画面

        self.overlay = Overlay(self, on_click=self.pause_run,
                               on_press=self.talk_start,
                               on_release=self.talk_stop,
                               on_camera=self.camera)
        self.session: Session | None = None
        self.control: Control | None = None
        self._worker: threading.Thread | None = None
        self._pause_window: tk.Toplevel | None = None
        self._scan_panel: ScanPanel | None = None
        self.late: list[str] = []  # 遅れて走らせなかったもの。要対応に出す
        self._hidden_editors: list = []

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

        # 柱の右は縦に 2 段。上が帯（依頼中だけ出る）、下が本体。
        main = tk.Frame(outer, bg=BG)
        main.pack(side="left", fill="both", expand=True)
        self.band = self._make_band(main)
        self.body = tk.Frame(main, bg=BG)
        self.body.pack(fill="both", expand=True)

        self.views = {
            "work": Workbench(self.body, self),
            "agenda": AgendaView(self.body, self),
            "today": TodayView(self.body, self),
            "issues": IssuesView(self.body, self),
            "history": HistoryView(self.body, self),
            "lab": LabView(self.body, self),
            "connections": ConnectionsView(self.body, self),
        }
        self.current: str | None = None
        self.select_tab("work")
        self._badge()
        self.after(200, self._check_needs)
        # 常駐。丸は出しっぱなしにして、**いつでも話しかけられる場所**を
        # 1 つ作る（docs/DECISIONS.md D-049）。
        self.after(400, self.start_resident)

    # -- 帯（依頼中だけ出る） -----------------------------------------------

    def _make_band(self, parent) -> tk.Frame:
        """いまの依頼と、いまいる階層と、強制終了。

        **どのタブを見ていても見える場所**に置く。木を降りるたびに右側が
        書き換わるので、r10 がどの枝にいるかを見ていられる。出すのは依頼が
        生きている間だけ（docs/DECISIONS.md D-050）。
        """
        band = tk.Frame(parent, bg="#fff8e6", highlightbackground=WARN,
                        highlightthickness=1)
        self.band_said = tk.Label(band, text="", bg="#fff8e6", fg=INK,
                                  font=UI_BOLD, anchor="w")
        self.band_said.pack(side="left", padx=(14, 10), pady=8)
        self.band_where = tk.Label(band, text="", bg="#fff8e6", fg=SUB,
                                   font=UI_SMALL, anchor="w")
        self.band_where.pack(side="left")
        tk.Button(band, text="強制終了", font=UI_SMALL, bg="#fff8e6", fg=BAD,
                  bd=0, padx=12, pady=4, cursor="hand2", highlightthickness=1,
                  highlightbackground=BAD, command=self.force_stop).pack(
            side="right", padx=12, pady=6)
        tk.Button(band, text="この階層のナレッジを初期化", font=UI_SMALL,
                  bg="#fff8e6", fg=INK, bd=0, padx=12, pady=4, cursor="hand2",
                  highlightthickness=1, highlightbackground=LINE,
                  command=self._reset_knowledge_here).pack(side="right", pady=6)
        return band

    def _reset_knowledge_here(self) -> None:
        """いま歩いている階層のナレッジだけを初期化する（利用者の指示）。"""
        from r10.studio.today import reset_here

        reset_here(self)

    # -- 足りないもの -------------------------------------------------------

    def _check_needs(self) -> None:
        """押す前に、足りないものを画面で言う。

        別のマシンで動かすと、スキャンを押した瞬間に ModuleNotFoundError が
        出て、コンソールにしか出ないので画面は無反応に見えた（D-035）。
        """
        from r10 import needs

        gaps = needs.missing()
        if gaps:
            messagebox.showwarning("足りないものがあります", needs.report(gaps),
                                   parent=self)

    def report_callback_exception(self, kind, value, trace) -> None:
        """Tk のコールバックで落ちたものを、**画面に出す**。

        既定では標準エラーへ流れて終わりなので、GUI しか見ていない人には
        「押しても何も起きない」に見える。何が起きたかを必ず見せる。
        """
        import traceback

        from r10 import needs

        traceback.print_exception(kind, value, trace)
        if isinstance(value, ModuleNotFoundError):
            # **落ちた名前をそのまま言う。** r10 本体に要るもの（CORE）が揃って
            # いても、NDLOCR-Lite のような外の道具が要るものは足りないことが
            # ある。そこで「pip install -e .」と言うと、何度打っても直らない。
            gaps = [needs.of_missing(str(value.name))]
            messagebox.showerror("足りないものがあります", needs.report(gaps),
                                 parent=self)
            return
        messagebox.showerror(
            "エラー",
            f"{kind.__name__}: {value}\n\n"
            "詳しい内容はコンソールに出ています。",
            parent=self)

    def close(self) -> None:
        """管理画面を閉じる。**走っているものは止めてから。**

        閉じる手当てが無かったころは、実行の途中で閉じると、画面を押している
        途中のまま Python ごと終わり、録画やマイクも開いたまま捨てられた。
        走っているなら聞いてから止める。llama-server は残す——次に開いたとき
        10 秒待たずに済み、違うモデルなら開いたときに立て直す（D-054）。
        """
        if self.session is not None:
            if not messagebox.askokcancel(
                    "実行中です",
                    "プログラムが実行中です。止めて閉じますか？\n"
                    "（画面はその場で止まります）", parent=self):
                return
            if self.control is not None:
                self.control.abort()
        if self._watcher is not None:
            try:
                self._watcher.stop()
            except Exception:  # noqa: BLE001 - 閉じるのを止めない
                pass
            self._watcher = None
        if self.mic is not None and getattr(self.mic, "recording", False):
            try:
                self.mic.stop()
            except Exception:  # noqa: BLE001
                pass
        if self.resident is not None and self.resident.busy:
            self.resident.stop()
        server = getattr(self, "publisher", None)
        if server is not None:
            server.stop()
        try:
            self.overlay.hide()
        finally:
            self.destroy()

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
        # 承認待ちは**見えていないと溜まる**。タブの横で数える（D-046）。
        waiting = self.views["today"].waiting()
        self.nav["today"].configure(
            text="  きょう" + (f"   {waiting}" if waiting else ""))

    # -- 定期実行 -----------------------------------------------------------

    def start_timer(self) -> None:
        """予定の点検を始める。管理画面が開いている間だけ動く。"""
        self._tick()

    def _tick(self) -> None:
        try:
            self.check_schedule()
        finally:
            self.after(INTERVAL_MS, self._tick)

    def check_schedule(self, now: datetime | None = None) -> None:
        """走らせるべきものがあれば 1 本走らせ、遅れたものは知らせる。

        1 本ずつなのは、r10 が画面を占有するから。同じ時刻に 2 つ予定が
        あっても順番に走る。次の点検で 2 本目が拾われる。
        """
        now = now or datetime.now()
        run, late = due_now(self.workspace.programs, self.runs, now)

        names = [describe_late(p, now) for p in late]
        if names != self.late:
            self.late = names
            self.views["issues"].refresh()
            self._badge()

        busy = (self.session is not None or self._scan_panel is not None
                or self._watcher is not None
                or (self.resident is not None and self.resident.busy))
        if not busy and self.publish_next():
            return  # Publisher の依頼を 1 件走らせた。予定は次の点検で
        if run and not busy:
            # 依頼の途中（人が問いに答えている）や録画の最中には走らせない。
            # 走らせると、録っている画面を r10 が押し、その結果が依頼の答として
            # 判定器に渡っていた（D-060）。次の点検でまた拾う。
            self.start_run([run[0]])

    # -- Publisher の受け口（D-064） -----------------------------------------

    def start_publisher(self, owner_issuer=None, existing_note_canary: bool = False,
                        image_canary: bool = False) -> None:
        """Publisher からの依頼を 127.0.0.1 で受け付け始める。"""
        from r10.publisher import server as publisher_server
        from r10.publisher.executor import Desk
        from r10.publisher.protocol import Refusal

        try:
            self.desk = Desk(self.workspace.root,
                         owner_issuer=owner_issuer,
                         existing_note_canary=existing_note_canary,
                         image_canary=image_canary,
                         wake=lambda: self.after(0, self._publish_soon),
                         log=lambda message: self.after(0, lambda: self.trail.add(
                             "note", message)))
        except Refusal:
            if owner_issuer is None:
                raise
            self.desk = None
            self._publication = None
            self.publisher = None
            self.publisher_state = "Publisher の受け口: 本人が登録した使用台帳を確認できません"
            self.trail.add("failed", self.publisher_state)
            return
        self._publication = None
        self.publisher_state = "Publisher の受け口: 止まっています"
        for record in self.desk.store.recover():
            self.trail.add("failed", f"Publisher の依頼 {record.request_id} は実行中に"
                                     "止まっていました。outcome_unknown にしました"
                                     "（自動で投稿し直しません）")
        if not publisher_server.enabled():
            self.publisher_state = "Publisher の受け口: 切ってあります（R10_PUBLISHER=off）"
            return
        intake = publisher_server.Intake(capabilities=self.desk.capabilities,
                                         submit=self.desk.submit, status=self.desk.status)
        self.publisher = publisher_server.Server(intake)
        try:
            bound = self.publisher.start()
        except OSError as exc:
            self.publisher = None
            self.publisher_state = f"Publisher の受け口: 開けません（{exc}）"
            self.trail.add("failed", self.publisher_state)
            return
        self.publisher_state = f"Publisher の受け口: http://127.0.0.1:{bound}/api/v1/publisher/"

    def _publish_soon(self) -> None:
        """依頼が届いた。空いていればすぐ走らせる（次の点検を待たない）。"""
        busy = (self.session is not None or self._scan_panel is not None
                or self._watcher is not None
                or (self.resident is not None and self.resident.busy))
        if not busy:
            self.publish_next()

    def publish_next(self) -> bool:
        """受け付けた Publisher の依頼を 1 件走らせる。走らせたら True。"""
        desk = getattr(self, "desk", None)
        if desk is None or self.session is not None:
            return False
        record = desk.next()
        if record is None:
            return False
        procedure = desk.begin(record)
        if procedure is None:
            return False
        program = self.workspace.program(self.workspace.programs_root / procedure.program)
        if program is None:
            desk.store.finish(record, "manual_required", error={
                "code": "no_procedure", "retryable": False,
                "message": "投稿する手順（プログラム）が読めませんでした"})
            return False
        from r10.publisher.executor import inputs_for, secrets_of, x_work_for

        inputs = inputs_for(record)
        self._publication = (record, procedure)
        self.trail.add("run", f"Publisher の依頼 {record.request_id} を走らせます"
                              f"（{record.platform}・{record.account_ref}・"
                              f"本文 {record.text_length} 文字）")
        self.start_job(program.address, lambda session: session.run(
            program, inputs, x_work_id=x_work_for(record)),
                       assume_yes=True, redact=secrets_of(record))
        return True

    def start_scan(self, folder: Path) -> None:
        """管理画面を退かせて、画面の上に操作盤だけを残す。

        引っ込めるのは、取り込みたいものが管理画面の裏にあるから。ただ最小化
        するだけだと「いつ撮るか」を人が指示できないので、最前面に小さな盤を
        残して、窓を並べ終えてから押してもらう。
        """
        if self._scan_panel is not None and self._scan_panel.winfo_exists():
            self._scan_panel.lift()
            return
        self.iconify()
        self._scan_panel = ScanPanel(self, folder, self._scan_finished)

    def _scan_finished(self) -> None:
        self._scan_panel = None
        self.deiconify()
        self.lift()
        self.refresh_all()

    def refresh_all(self) -> None:
        self.workspace.reload()
        self.views["work"].refresh()
        self.views["agenda"].refresh()
        self.views["today"].refresh()
        self.views["issues"].refresh()
        self.views["history"].refresh()
        self._badge()

    def open_schedule(self, program: Program, suggest=None) -> None:
        ScheduleDialog(self, program, self.refresh_all, suggest)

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
        if not programs:
            return
        program = programs[0]
        self.start_job(program.address, lambda session: session.run(program))

    def start_element(self, folder: Path, inputs: dict[str, Any]) -> None:
        """実行要素を 1 つだけ試す。上位層を作らずに動作を確かめるための道。"""
        self.start_job(f"（試し）{Path(folder).name}",
                       lambda session: session.try_element(folder, inputs))

    def start_job(self, label: str, work, *, assume_yes: bool = False,
                  redact: tuple[str, ...] = ()) -> None:
        """1 回の実行。走らせるものが何であれ、周りの世話はここで同じにする。

        丸を出し、管理画面を引っ込め、別スレッドで走らせ、終わったら画面へ戻す。
        プログラムでも実行要素でも同じ扱いにするのは、**試し撃ちも実行だから**
        ——記録の残り方が違うと、あとで履歴が読めなくなる。
        """
        if self.session is not None:
            return
        self.control = Control(on_progress=self._progress)
        self.session = Session(
            self.workspace,
            control=self.control,
            ask=self._ask,
            confirm=self._confirm,
            # 判定器とパンくずは常駐のものをそのまま渡す。実行の中で下した
            # 判断も、同じ 1 日の記録に並ぶ（D-045）。
            judge=self.judging(wake=False),
            trail=self.trail,
            # Publisher の依頼: 人は Publisher で最終承認している。本文はログに
            # 書かない（D-064）。人が頼んだ実行ではどちらも既定のまま。
            assume_yes=assume_yes,
            redact=redact,
        )
        from r10.studio.overlay import RUN

        self.overlay.set_level(0.0)
        self.overlay.set_paused(False)
        self.overlay.set_mode(RUN)
        self.overlay.show()
        self.iconify()
        # エディタも引っ込める。脇に画像部品が原寸で並んでいるので、出したまま
        # 走らせると画像照合が自分のサムネイルを掴む（D-029）。
        self._hidden_editors = hide_editors()
        self._worker = threading.Thread(
            target=self._run_worker, args=(label, work), daemon=True)
        self._worker.start()

    def _run_worker(self, label: str, work) -> None:
        assert self.session is not None
        try:
            result = work(self.session)
        except Exception as exc:  # 予期しないものも握って画面へ返す
            result = RunResult(label, datetime.now(), 0.0, "failed",
                               f"{type(exc).__name__}: {exc}")
        self.after(0, lambda: self._finished(result))

    def _progress(self, value: float) -> None:
        self.after(0, lambda: self.overlay.set_level(value))

    def _finished(self, result: RunResult) -> None:
        from r10.studio.overlay import IDLE
        from r10.x_safety import STOP_REASONS

        self._close_pause_window()
        # 丸は消さない。**常駐しているのだから、終わっても居る**。
        # 消えると「もう話しかけられない」に見える（D-049）。
        self.overlay.set_level(0.0)
        self.overlay.set_mode(IDLE)
        publication, self._publication = getattr(self, "_publication", None), None
        # 依頼から走らせたもので、このあと判定器と人が「済んだか」を話すなら、
        # 結果の窓はその話が終わってから出す。同時に出すと、問いの窓を前に
        # 出すたびに結果の窓が裏に回り、1 秒ほど見えて消え、あとで急に出て
        # きた（利用者の報告、D-066）。
        safety_stop = result.failure.get("reason") in STOP_REASONS
        talk_follows = (not safety_stop and publication is None and self.resident is not None
                        and getattr(self, "_run_for_errand", False)
                        and self.resident.busy and self.judging(wake=False) is not None)
        if publication is not None:
            record, procedure = publication
            self.desk.end(record, result, procedure)
            self.trail.add("note", f"Publisher の依頼 {record.request_id}: "
                                   f"{self.desk.store.get(record.request_id).status}")
        elif self.resident is not None:
            self._close_errand(result)
        show_editors(getattr(self, "_hidden_editors", []))
        self._hidden_editors = []
        self.session = None
        self.control = None
        self.deiconify()
        self.lift()
        self.runs.insert(0, RunRecord.of(result))
        self.views["history"].refresh()
        self.refresh_all()
        self._refresh_today()
        # 終わったことも**前に出して**知らせる。業務の窓の裏に出ると、人は
        # まだ走っていると思って待ち続ける。前に出すのは一瞬だけで、ずっと
        # 最前面に居座らせはしない。
        if talk_follows:
            self._result_after_talk = result
            return
        # Publisher の依頼で走らせたもの（人が待っていない）は、窓を出さない。
        # 結果は Publisher に返し、「履歴」に残してある。出すと、投稿のたびに
        # 「完了しました」が重なって残った（D-091）
        self._show_result(result, quiet=publication is not None)

    def _show_result(self, result: RunResult, *, quiet: bool = False) -> None:
        """実行結果の窓。真ん中に出し、一瞬だけ前に出して知らせる。

        **窓は 1 枚だけ。** 前の結果の窓は閉じてから出し、出した窓も
        RESULT_LINGER_MS で閉じる。完了でも、止まっても、中断でも同じ（D-091）。
        ``quiet`` なら前の窓を閉じるだけで、新しい窓は出さない。
        """
        from r10.studio.answer import center, come_forward

        self.close_results()
        if quiet:
            return
        shown = Result(self, result)
        self._result_windows.append(shown)
        center(shown)
        come_forward(shown)
        shown.after(1500, lambda: _let_go(shown))
        shown.after(RESULT_LINGER_MS, lambda: _close_quietly(shown))

    def close_results(self) -> int:
        """出ている実行結果の窓を全部閉じる。閉じた数を返す（D-091）。"""
        windows, self._result_windows = list(getattr(self, "_result_windows", [])), []
        windows += [child for child in self.winfo_children()
                    if _is_result(child) and child not in windows]
        closed = 0
        for window in windows:
            closed += _close_quietly(window)
        return closed

    def _close_errand(self, result: RunResult) -> None:
        """実行が終わった。**依頼から走らせたものなら、済んだかを判定器に聞く。**

        聞くのは別スレッド（判定器も人も待つので）。済んでいなければ、
        判定器が選んだ直し方（道を間違えた／押せなかった）に入る
        （:mod:`r10.agent.aftermath`、docs/AGENT_PLAN.md の 4〜6）。
        依頼なしで走らせた実行では何もしない。
        """
        from r10.agent import aftermath
        from r10.x_safety import STOP_REASONS

        assert self.resident is not None
        mine, self._run_for_errand = getattr(self, "_run_for_errand", False), False
        if not self.resident.busy or not mine:
            return  # 依頼から走らせたものでなければ、依頼の答にしない（D-060）
        if result.failure.get("reason") in STOP_REASONS:
            self.resident.finish(result.summary, kind="failed")
            return
        if self.judging() is None:
            kind = {"ok": "done", "failed": "failed"}.get(result.status, "note")
            self.resident.finish(f"{result.program} を実行しました（{result.status}）",
                                 kind=kind)
            return
        self._agent(lambda: aftermath.settle(self.resident, result))

    # -- 実行中に人へ聞く ---------------------------------------------------

    def _on_main(self, work) -> Any:
        """別スレッドから本体側に用事を頼み、答えが返るまで待つ。

        **本体スレッドから呼ばれたら、その場でやる。** 待ちに入ると、自分が
        処理するはずの用事を自分で待つことになって固まる（丸の 📷 が
        `look()` を本体側から呼ぶ）。
        """
        if threading.current_thread() is threading.main_thread():
            return work()
        box: dict[str, Any] = {}
        done = threading.Event()

        def call() -> None:
            try:
                box["value"] = work()
            finally:
                done.set()

        self.after(0, call)
        done.wait()
        return box.get("value")

    def _in_front(self, work) -> Any:
        """人に聞く窓を、**いま前にいる業務の窓より前に**出して、答を待つ。

        実行中の r10 は裏に引っ込んでいる。そのまま問いを出すと問いも裏に
        出て、人は気づかずに待ち、r10 も答を待ち続けた（利用者の報告）。
        本体に最前面の印を付けておくと、その子である問いの窓も前に出る。
        丸も「答え待ち」の色にする。終わったら全部もとに戻す。
        """
        from r10.studio.answer import come_forward
        from r10.studio.overlay import WAITING

        was_hidden = self.state() in ("iconic", "withdrawn")
        was_mode = getattr(self.overlay, "mode", None)
        self.overlay.set_mode(WAITING)
        come_forward(self)
        try:
            return work()
        finally:
            try:
                self.attributes("-topmost", False)
            except tk.TclError:
                pass
            if was_mode is not None:
                self.overlay.set_mode(was_mode)
            self._idle_if_free()  # 問いの間に依頼が閉じていたら、待機に戻す
            if was_hidden and self.control is not None:
                self.iconify()

    def _ask(self, name: str, hint: Any = None) -> Any:
        """実行の途中で、入力を人に聞く。

        ``@input アカウント = アカウント(x)`` なら**登録したアカウントから選ばせる**。
        ``@input 本文 = 聞く`` なら文章を書くか話してもらう（D-063）。
        """
        from r10.program import Aborted, AskFor, InputMissing

        # 依頼から走らせたものなら、依頼の言葉から作った案を最初から入れておく
        # （「本文はテスト 2 回目です」と言ったのに、空の欄で聞き直していた、D-066）。
        # 案は人が確かめてから使う。ここは実行のスレッドなので判定器を呼べる。
        proposal = None
        if (isinstance(hint, AskFor) and getattr(self, "_run_for_errand", False)
                and self.resident is not None and self.resident.busy):
            try:
                proposal = self.resident.proposal(name)
            except Exception as exc:  # noqa: BLE001 - 案が無くても聞ける
                self.trail.add("note", f"入力「{name}」の案を作れませんでした: {exc}")
        suggested = getattr(proposal, "value", "") or ""
        if isinstance(hint, AskFor) and hint.kind == "account":
            work = lambda: self._ask_account(name, hint.arg, suggested)  # noqa: E731
        elif isinstance(hint, AskFor) and hint.kind == "text":
            work = lambda: self._ask_text(name, suggested)  # noqa: E731
        else:
            work = lambda: simpledialog.askstring(  # noqa: E731
                "入力", f"「{name}」を入れてください", parent=self)
        self._ask_why = ""
        value = self._on_main(lambda: self._in_front(work))
        if value is None or value == "":
            why, self._ask_why = self._ask_why, ""
            if why:
                # 聞く前から決まらないと分かっていた（登録が無い、など）。
                # 窓は出さずに、理由を持って止まる。理由は結果と依頼の話で言う。
                raise InputMissing(name, why)
            # 人が窓を閉じた・強制終了した → 止めた（失敗ではない）
            if self.control is not None:
                self.control.abort()
            self.trail.add("answer", f"入力「{name}」の窓が閉じられました")
            raise Aborted(f"入力「{name}」の窓が閉じられたので止めました。画面はそのままです")
        return value

    def _ask_account(self, name: str, platform: str, suggested: str = "") -> str | None:
        """登録したアカウントから選ばせる。返すのは ref（名前ではない）。

        ``suggested`` は依頼から聞き取った案（ref）。いちばん上に置いて、そうと
        書く。**選ぶのは人**——案のまま黙って進めない。
        """
        from r10 import accounts

        mine = accounts.for_platform(platform)
        if not mine:
            # **どこを見て「無い」と言ったか**まで言う（D-067）。登録したのに
            # 見つからないときも、その場で原因が分かる。
            self._ask_why = accounts.missing_message(platform)
            return None
        first = next((a for a in mine if a.ref == suggested), None)
        ordered = ([first] if first else []) + [a for a in mine if a is not first]
        note = ("登録してあるアカウントです。押すか、名前・@ID を書くか、話してください。"
                "ここに無いものは「つなぎ先」タブで登録してください。")
        if first is not None:
            note = (f"依頼では「{first.choice}」と聞き取りました（いちばん上）。"
                    "そのままでよければ押すか「送る」、違っていたら選び直してください。\n"
                    + note)
        while True:
            reply = self._open_answer(f"「{name}」はどれですか？",
                                      [a.choice for a in ordered], note)
            if reply.stopped:
                return None
            chosen = self._account_from(reply, ordered, first, name)
            if chosen is not None:
                self.trail.add("answer", f"入力「{name}」: {chosen.choice}")
                self._refresh_today()
                return chosen.ref
            # **決められなかったら、止めずに聞き直す。** 選択肢を押さずに「送る」
            # や声で答えたのを「人が止めた」として実行を終えていた（D-068）。
            self.trail.add("answer", f"入力「{name}」: 答から 1 つに決められませんでした"
                                     f"（{reply.describe()}）")
            note = ("どのアカウントか決められませんでした。一覧から 1 つ押してください。\n"
                    + note)

    def _account_from(self, reply, ordered: list, first, name: str):
        """窓の答から、アカウントを 1 つ。押した・書いた・話した・送っただけ、の順に見る。"""
        from r10 import accounts

        chosen = next((a for a in ordered if a.choice == getattr(reply, "choice", "")), None)
        if chosen is not None:
            return chosen
        text = (getattr(reply, "text", "") or "").strip()
        if text:
            return accounts.pick(ordered, text)
        if getattr(reply, "wav", None):
            judge = self.judging()
            if judge is None:
                return None
            decision = judge.choose(
                f"利用者は声で「{name}」を答えました（音声をよく聞いてください）。"
                "どのアカウントのことですか。", [a.choice for a in ordered],
                audio=[reply.wav], margin=1.0, kind=f"入力: {name}")
            if decision.ask:
                return None
            return next((a for a in ordered if a.choice == decision.choice), None)
        # 何も選ばず・書かずに「送る」 → 聞き取った案のまま（窓にそう書いてある）
        return first

    def _ask_text(self, name: str, suggested: str = "") -> str | None:
        """文章を聞く。**書いたとおりに（1 文字も変えずに）使う。**

        話して答えたら、聞き取った文字を欄に入れて見せ直す。声の書き起こしを
        そのまま投稿に使うと、聞き違いがそのまま世に出る。
        """
        from r10.studio.answer import AnswerDialog, Reply

        def ask(note: str, initial: str = "") -> Reply:
            box: dict[str, Any] = {}
            dialog = AnswerDialog(self, f"「{name}」を書いてください（話してもよい）", (),
                                  note=note, multiline=True, initial=initial,
                                  on_done=lambda reply: box.setdefault("reply", reply))
            self._asking = dialog
            try:
                self.wait_window(dialog)
            finally:
                self._asking = None
            return box.get("reply") or Reply(stopped=True)

        if suggested:
            note = ("依頼から聞き取った言葉を入れてあります。聞き違いがあれば直して"
                    "から「送る」を押してください。このとおりに、1 文字も変えずに使います。")
        else:
            note = "書いたとおりに、1 文字も変えずに使います。"
        initial = suggested
        while True:
            reply = ask(note, initial=initial)
            if reply.stopped:
                return None
            if reply.text.strip():
                self.trail.add("answer", f"入力「{name}」: {len(reply.text)} 文字を受け取りました")
                self._refresh_today()
                return reply.text
            if reply.wav:
                from r10.judge.hearing import transcribe

                initial = transcribe(self.judging(), reply.wav)
                note = ("聞き取った文字です。直してから「送る」を押してください。"
                        "このとおりに使います。")
                continue
            # 空のまま「送る」 → 止めずに聞き直す（D-068）
            note = f"「{name}」が空です。書くか話してから「送る」を押してください。"
            initial = ""

    def _confirm(self, message: str) -> bool:
        return bool(self._on_main(lambda: self._in_front(lambda: messagebox.askokcancel(
            "確認", message, parent=self))))

    # -- 常駐 ---------------------------------------------------------------

    def start_resident(self) -> None:
        """丸を出して待つ。**判定器はまだ起こさない。**

        起こすのに 10 秒かかるので、開いた瞬間に 10 秒固まるのは割に合わない。
        最初に話しかけられたとき、または判断の印に当たったときに起こす。
        """
        from r10.agent.resident import Resident
        from r10.studio.overlay import IDLE

        self.resident = Resident(
            self.workspace, trail=self.trail, log=lambda _m: None,
            look=self.look, ask=self.ask_human, show=self.show_errand,
            tell=self.tell_human, approve=self.approve_human,
            point=self.point_human, seek=self.seek_spot,
            hand_over=self.hand_to_chatgpt)
        self.overlay.set_mode(IDLE)
        self.overlay.show()
        self.trail.add("start", "管理画面を開きました")
        self._refresh_today()

    def judging(self, *, wake: bool = True):
        """判定器を 1 つだけ作って使い回す。無ければ入れ方を画面に出す。

        **どのスレッドから呼んでもよい。** 実験室や依頼の流れは別スレッドから
        呼ぶ。起こす（10 秒ほど）のは呼んだスレッドでやり、画面に触るところ
        （状態の行・警告の窓）だけを本体側に回す。別スレッドから Tk に触ると、
        固まったり落ちたりすることがある（D-060）。

        起こせなかったら、しばらく（RETRY_JUDGE 秒）は同じ警告を繰り返さない。
        そのあとはまた試す——llama-server を入れ直したあと、管理画面を開き
        直さなくても使えるように。
        """
        from r10.judge import JudgeUnavailable, open_judge

        if self._judge is not None or not wake:
            return self._judge
        now = time.monotonic()
        if self._judge_tried and now - self._judge_tried_at < RETRY_JUDGE:
            return None
        self._judge_tried, self._judge_tried_at = True, now
        self._ui(lambda: self._judge_state("判定器: 起こしています…"))
        try:
            judge = open_judge(record=self.trail.judged)
        except JudgeUnavailable as exc:
            message = str(exc)  # except を抜けると exc は消える
            self._ui(lambda: (self._judge_state("判定器: 使えません"),
                              messagebox.showwarning("判定器を使えません", message,
                                                     parent=self)))
            return None
        self._judge = judge
        _usable, detail = judge.available()
        if self.resident is not None:
            self.resident.judge = judge
        self._ui(lambda: self._judge_state(f"判定器: {detail}"))
        return judge

    def _judge_state(self, text: str) -> None:
        self.judge_state = text
        self._refresh_today()

    def _ui(self, work) -> Any:
        """画面に触る用事。本体スレッドならその場で、別スレッドなら本体に頼む。"""
        if threading.current_thread() is threading.main_thread():
            return work()
        return self._on_main(work)

    def forget_judge(self):
        """いまの判定器を手放す。モデルを替えたあと、次に呼ぶとき作り直す。"""
        self._judge = None
        self._judge_tried = False
        self.judge_state = "判定器: 切り替えました"
        if self.resident is not None:
            self.resident.judge = None

    def situation(self):
        """判定器に渡す周りの事情。常駐側と同じものを使う。"""
        if self.resident is not None:
            return self.resident.context()
        from r10.agent.trail import now_line
        from r10.judge.prompt import Context as JudgeContext

        return JudgeContext(now=now_line(), trail=self.trail.lines())

    def say(self, text: str) -> None:
        """人に言う。いまは画面に出すだけ（声は後で）。"""
        self._in_front(lambda: messagebox.showinfo("r10", text, parent=self))

    def _refresh_today(self) -> None:
        view = self.views.get("today") if hasattr(self, "views") else None
        if view is not None:
            view.refresh()

    # -- 帯（いまの依頼と、いまいる階層） -----------------------------------

    def show_errand(self, errand) -> None:
        """依頼の帯を出す・消す・書き換える。

        **人が監視できる場所を 1 つ決める。** 木を降りるたびにここが変わる
        ので、r10 がどの枝にいるかを見ていられる（利用者の指示）。
        """
        self._on_main(lambda: self._draw_band(errand))

    def _draw_band(self, errand) -> None:
        if errand is None:
            if self._band_out:
                self.band.pack_forget()
                self._band_out = False
            self._idle_if_free()
            # 依頼の話が終わった。止まった実行なら、ここで結果の窓を出す
            # （記録とレポートへの入り口）。済んだものは「済みました」で言ってある。
            waiting, self._result_after_talk = getattr(self, "_result_after_talk", None), None
            touched = waiting is not None and (
                waiting.steps_done or (waiting.failure or {}).get("step"))
            if waiting is not None and waiting.status != "ok" and touched:
                # 画面に触ったものだけ（記録とレポートへの入り口）。始める前に
                # 止めたものは、話の中で理由を言ってある（D-067）。
                self.after(0, lambda: self._show_result(waiting))
            return
        where = self.resident.where() if self.resident else ""
        self.band_said.config(text=f"依頼: {errand.said}")
        target = getattr(errand, "ran", None)
        if target is not None:
            # 走らせるものが決まった。**最後に選んだものまで**帯に出す。
            # 階層だけ出していたころは「Socia」までしか見えず、日次処理を選んだ
            # ことが分からなかった（外部のレビューの指摘、D-057）。
            shown = self._under_programs(Path(target))
            self.band_where.config(text=f"いま: {where or 'いちばん上'}　→ 実行するもの: {shown}")
        else:
            self.band_where.config(text="いま: " + (where or "いちばん上"))
        self._reveal_in_tree(Path(target) if target is not None else
                             (Path(errand.at) if getattr(errand, "at", None) else None))
        if not self._band_out:
            # `winfo_ismapped` は窓を引っ込めている間ずっと 0 を返す。撮る
            # たびに引っ込めるので、出ているかは自分で覚えておく。
            self.band.pack(fill="x", side="top", before=self.body)
            self._band_out = True

    def _idle_if_free(self) -> None:
        """依頼も実行も録画も無いなら、丸を待機（青）に戻す。

        丸の色は依頼の生き死にと結びついていなかった。問いを出すたびに
        「回答待ち（琥珀）」にし、依頼が閉じても誰も戻さなかったので、実行が
        失敗して依頼が終わったあとも琥珀のままだった（利用者の報告、D-058）。
        """
        from r10.studio.overlay import IDLE

        if self.session is None and self._watcher is None and not (
                self.resident is not None and self.resident.busy):
            self.overlay.set_mode(IDLE)

    def _under_programs(self, folder: Path) -> str:
        try:
            return " / ".join(folder.relative_to(self.workspace.programs_root).parts)
        except ValueError:
            return folder.name

    def _reveal_in_tree(self, folder: Path | None) -> None:
        """プログラムの木を、常駐がいる場所まで開いて選ぶ。

        帯の 1 行だけでは、どの枝を降りているのかを木の形で追えない。
        木の上でも同じ場所が選ばれていれば、人は違うと気づいて止められる。
        """
        if folder is None:
            return
        view = self.views.get("work") if hasattr(self, "views") else None
        tree = getattr(view, "programs", None)
        if tree is None:
            return
        try:
            tree.reveal(folder)
        except Exception:  # noqa: BLE001 - 木が古くても依頼は止めない
            pass

    # -- 画面を見る ---------------------------------------------------------

    def look(self) -> bytes | None:
        """メインモニタを 1 枚。**r10 の窓が前にいたら、撮る間だけ引っ込める。**

        引っ込めないと、判定器は自分の質問文や管理画面を読む。出たり引っ込ん
        だりするのは煩わしいが、**画面を見たことが人に分かる**ほうを取った
        （利用者の指示）。丸だけは消さない——消すと状態を見失う。
        """
        return self._on_main(self._grab)

    def _grab(self) -> bytes | None:
        from r10.judge.marks import to_png
        from r10.screen import capture

        hidden = self.state() == "normal"
        if hidden:
            self.withdraw()
            self.update_idletasks()
            time.sleep(GRAB_SETTLE)
        try:
            return to_png(capture().image)
        except Exception as exc:
            self.trail.add("failed", f"画面を撮れませんでした: {exc}")
            return None
        finally:
            if hidden:
                self.deiconify()
                self.lift()

    # -- 人に聞く -----------------------------------------------------------

    def ask_human(self, question: str, choices=(), note: str = "",
                  picture: bytes | None = None):
        """別スレッドから人に聞く。答えが返るまで待つ。

        窓は 1 つだけ出す。**どの窓にも強制終了がある**ので、間違った依頼に
        入ったまま抜けられない、ということが起きない。
        """
        from r10.studio.answer import Reply

        reply = self._on_main(lambda: self._in_front(
            lambda: self._open_answer(question, choices, note, picture)))
        if reply is None:
            reply = Reply(stopped=True)
        self.trail.add("ask", question)
        self.trail.add("answer", reply.describe())
        self._on_main(self._refresh_today)
        return reply

    def tell_human(self, text: str) -> None:
        """別スレッドから人に言う。窓を前に出し、読んだら閉じてもらう。"""
        self._on_main(lambda: self._in_front(
            lambda: messagebox.showinfo("r10", text, parent=self)))

    def approve_human(self, title: str, detail: str) -> bool:
        """木を変える前の承認。**1 操作 1 承認**（利用者の指示）。"""
        from r10.studio.answer import ApproveDialog

        def show() -> bool:
            box: dict[str, bool] = {}
            dialog = ApproveDialog(self, title, detail,
                                   on_done=lambda yes: box.setdefault("yes", yes))
            self.wait_window(dialog)
            return bool(box.get("yes"))

        approved = bool(self._on_main(lambda: self._in_front(show)))
        self.trail.add("approve" if approved else "reject",
                       f"{title}: {'承認' if approved else '却下'}")
        self._on_main(self._refresh_today)
        return approved

    def point_human(self, why: str):
        """丸の中で 3・2・1 と数え、数え終わった瞬間のカーソルの場所を撮る。

        **カーソルが動いていなければ None**（常駐がもう一度数える）。数え始め
        と同じ場所のままなら、人はまだ動かしていない——その場所を押す場所と
        して覚えると、窓の閉じるボタンなどを覚えてしまう。

        撮った場所は記録（:mod:`r10.agent.record`）にそのまま渡す。点に文字が
        あれば ``click:``、無ければ周り 132×56 を切り取って ``image:``。
        """
        from r10.agent.record import Moment, Recorder
        from r10.screen import Eyes

        start = _cursor()
        self._on_main(lambda: self.trail.add("note", f"{why}を数えて教わります"))
        for count in (3, 2, 1):
            self._on_main(lambda c=count: self.overlay.set_count(c))
            time.sleep(1.0)
        at = _cursor()
        self._on_main(lambda: self.overlay.set_mode(self._talk_back_mode()))
        if at is None or at == start:
            self._on_main(lambda: self._in_front(lambda: messagebox.showinfo(
                "カーソルが動いていません",
                "数え終わったとき、カーソルが数え始めと同じ場所でした。\n"
                "押すべきところにマウスを動かしてから、もう一度どうぞ。",
                parent=self)))
            return None
        frame = self._on_main(self._grab_frame)
        if frame is None:
            return None
        try:
            from r10 import ocr as ocr_module

            try:
                engine = ocr_module.select("windows")
            except ocr_module.OcrUnavailable:
                engine = ocr_module.select(None)
            recorder = Recorder(Eyes(engine))
        except Exception as exc:
            message = str(exc)  # except を抜けると exc は消える。lambda に持ち込まない
            self._on_main(lambda: messagebox.showwarning("OCR がありません", message,
                                                         parent=self))
            return None
        recorder.add(Moment("click", time.time(), at[0], at[1], frame=frame))
        return recorder.draft()

    def seek_spot(self, what: str):
        """判定器に ``what`` の場所を探させ、絵で見せて「ここですか」と聞く。

        画面を 4 つに割って選ばせ、絞った区画の中の文字で確かめる
        （:mod:`r10.judge.locate`）。人が「ここを押す」と言えば、その点を記録
        の名前づけ（文字なら click:、無ければ絵で image:）に渡す。
        """
        from r10.agent.record import Moment, Recorder
        from r10.judge.locate import available, draw_path, locate, snap
        from r10.screen import Eyes
        from r10.studio.answer import SpotCheck

        judge = self._on_main(self.judging)
        if judge is None:
            return None
        usable, why = available(judge)
        if not usable:
            self.tell_human(why)
            return None
        frame = self._on_main(self._grab_frame)
        if frame is None or frame.image is None:
            return None
        try:
            from r10 import ocr as ocr_module

            try:
                engine = ocr_module.select("windows")
            except ocr_module.OcrUnavailable:
                engine = ocr_module.select(None)
        except Exception:  # noqa: BLE001 - OCR が無くても判定器だけで探せる
            engine = None
        found = locate(judge, frame.image, what, origin=frame.origin)
        found = snap(found, frame.image, what, engine, origin=frame.origin)
        self.trail.add("note", f"場所を探しました: {what} → {found.describe()}")
        if found.point is None:
            self.tell_human(f"見つけられませんでした。\n{found.describe()}")
            return None
        picture = draw_path(frame.image, found, frame.origin)

        def ask() -> bool:
            box: dict[str, bool] = {}
            dialog = SpotCheck(self, picture, found.describe(),
                               on_done=lambda yes: box.setdefault("yes", yes))
            self.wait_window(dialog)
            return bool(box.get("yes"))

        if not self._on_main(lambda: self._in_front(ask)):
            return None
        x, y = found.point
        recorder = Recorder(Eyes(engine)) if engine is not None else None
        if recorder is None:
            return None
        recorder.add(Moment("click", time.time(), x, y, frame=frame))
        return recorder.draft()

    def hand_to_chatgpt(self, file: Path, text: str) -> None:
        """直してもらう 1 通をクリップボードに入れ、そのスキルをエディタで開く。"""
        def show() -> None:
            from r10.studio.editor import open_editor

            self.clipboard_clear()
            self.clipboard_append(text)
            self.update()
            open_editor(self, Path(file), self.workspace)

        self._on_main(show)
        self.trail.add("note", f"{Path(file).parent.name} を ChatGPT に直してもらう準備"
                               "をしました（記録とスキルをクリップボードに入れました）")

    def _talk_back_mode(self) -> str:
        from r10.studio.overlay import IDLE, WAITING

        return WAITING if self.resident is not None and self.resident.busy else IDLE

    def _grab_frame(self):
        """メインモニタを 1 枚、Frame のまま。r10 の窓は撮る間だけ引っ込める。"""
        from r10.screen import capture

        hidden = self.state() == "normal"
        if hidden:
            self.withdraw()
            self.update_idletasks()
            time.sleep(GRAB_SETTLE)
        try:
            return capture()
        except Exception as exc:
            self.trail.add("failed", f"画面を撮れませんでした: {exc}")
            return None
        finally:
            if hidden:
                self.deiconify()
                self.lift()

    def _open_answer(self, question: str, choices, note: str,
                     picture: bytes | None = None):
        """本体側で窓を出し、閉じるまで Tk のループを回して待つ。"""
        from r10.studio.answer import AnswerDialog, Reply

        box: dict[str, Any] = {}
        dialog = AnswerDialog(self, question, choices, note=note, picture=picture,
                              on_done=lambda reply: box.setdefault("reply", reply))
        self._asking = dialog  # 帯の強制終了で閉じるため
        try:
            self.wait_window(dialog)
        finally:
            self._asking = None
        return box.get("reply") or Reply(stopped=True)

    # -- 押しボタン（プッシュトーク） ---------------------------------------

    def start_listening(self) -> bool:
        """録り始める。使えなければ理由を出して False。"""
        from r10.audio import Microphone, NoMicrophone

        if self.mic is None:
            try:
                self.mic = Microphone()
            except NoMicrophone as exc:
                messagebox.showwarning("マイクを使えません", str(exc), parent=self)
                return False
            if self.mic.backend.name == "mci":
                # 8bit で録れると、小さい声はモデルに届かない（実測、D-053）。
                # 録音はできるので止めはしないが、最初の 1 回だけ言う。
                messagebox.showwarning(
                    "声がモデルに届きにくい録り方です",
                    "sounddevice が入っていないため、Windows 標準の録音を使います。\n"
                    "このドライバは 8bit でしか録れないことがあり、小さい声だと\n"
                    "モデルが聞き違えます（5 問中 2 問しか当たらない、など）。\n\n"
                    "  pip install sounddevice\n\n"
                    "を入れて開き直すと 16bit になります。", parent=self)
        try:
            self.mic.start()
        except Exception as exc:
            messagebox.showwarning("マイクを使えません", str(exc), parent=self)
            return False
        self._talk_started = datetime.now().timestamp()
        self.mic_state = "聞いています…"
        return True

    def stop_listening(self) -> bytes:
        if self.mic is None or not self.mic.recording:
            return b""
        self.mic_state = ""
        return self.mic.stop()

    def talk_start(self) -> None:
        """丸の 🎤 を押した。押している間だけ録る。"""
        from r10.studio.overlay import LISTEN

        if self.session is not None or self._watcher is not None:
            return  # 実行中・録画中の丸は「止める」ボタン
        if not self.start_listening():
            return
        self._talk_back = self.overlay.mode
        self.overlay.set_mode(LISTEN)
        self._talk_fill()

    def _talk_fill(self) -> None:
        """押している間、丸を満たしていく。上限に当たったら自分で止める。"""
        from r10.audio import MAX_SECONDS
        from r10.studio.overlay import LISTEN

        if self.overlay.mode != LISTEN:
            return
        held = datetime.now().timestamp() - self._talk_started
        self.overlay.set_level(min(1.0, held / MAX_SECONDS))
        if held >= MAX_SECONDS:
            self.talk_stop()
            return
        self.after(100, self._talk_fill)

    def talk_stop(self) -> None:
        from r10.studio.overlay import IDLE

        wav = self.stop_listening()
        self.overlay.set_level(0.0)
        self.overlay.set_mode(self._talk_back or IDLE)
        self._talk_back = ""
        if wav:
            self._heard(wav)

    def camera(self) -> None:
        """丸の 📷 を押した。いまの画面を 1 枚、次の問い合わせに添える。"""
        png = self.look()
        if png is None:
            return
        self._shown_png = png
        self.trail.add("note", "画面を 1 枚見せてもらいました")
        self._refresh_today()

    def _heard(self, wav: bytes) -> None:
        """録れた声を依頼にする。**依頼中なら、それは回答のほう。**

        短すぎる押し間違いだけ、判定器に行く前に捨てる。
        """
        from r10.audio import seconds_of

        if seconds_of(wav) < 0.4:
            return
        if self.resident is not None and self.resident.busy:
            # 依頼の途中。窓が出ているはずなので、そちらで受け取る。
            self.trail.add("note", "依頼の途中です。出ている窓で答えてください")
            self._refresh_today()
            messagebox.showinfo(
                "いま依頼の途中です",
                "答えは、出ている質問の窓から送ってください。\n"
                "やめるときは、その窓の「強制終了」を押してください。",
                parent=self)
            return
        judge = self.judging()
        if judge is None or self.resident is None:
            return
        said = ""
        if not _hears(judge):
            # **いまの判定器には耳が無い**（Qwen3.8-Flash-Next など、D-071）。
            # 声を渡しても届かないので、依頼を文字で書いてもらう。
            said = self._typed_request(judge)
            if not said:
                return
        png, self._shown_png = self._shown_png, None
        threading.Thread(target=self._errand_worker, args=(wav, png, said),
                         daemon=True).start()

    def _typed_request(self, judge) -> str:
        reply = self._open_answer(
            "依頼を文字で書いてください",
            (), f"いまの判定器（{judge.backend.describe()}）は声を聞けません。"
                "書いた文字のとおりに受け取ります。声で頼むときは、実験室で耳のある"
                "モデル（gemma-4-E4B など）に切り替えてください。")
        if getattr(reply, "stopped", False):
            return ""
        return (getattr(reply, "text", "") or "").strip()

    def _errand_worker(self, wav: bytes, png: bytes | None, said: str = "") -> None:
        """依頼を立てて、木を降りる。**ここは別スレッド。**"""
        assert self.resident is not None
        try:
            if png is None:
                png = self.look()
            if said:
                self.resident.begin(None, png, said=said)  # 文字の依頼（耳の無い判定器）
            else:
                self.resident.begin(wav, png)
            self.after(0, self._refresh_today)
            act = self.resident.walk()
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self.after(0, lambda: self._errand_failed(message))
            return
        self.after(0, lambda: self._errand_landed(act))

    def _errand_failed(self, message: str) -> None:
        self.mic_state = ""
        if self.resident is not None and not self.resident.busy:
            # 止めたあとに落ちたのなら、それは止めたせい。窓は出さない。
            self.trail.add("note", f"止めた依頼の後始末で: {message}")
            self._refresh_today()
            return
        self.trail.add("failed", f"依頼を進められませんでした: {message}")
        if self.resident is not None:
            self.resident.finish("途中で落ちました", kind="failed")
        self._refresh_today()
        messagebox.showwarning("進められません", message, parent=self)

    def _agent(self, work) -> None:
        """常駐の 1 手を別スレッドで進め、返ってきた手を本体側で受ける。"""
        def run() -> None:
            try:
                act = work()
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                self.after(0, lambda: self._errand_failed(message))
                return
            self.after(0, lambda: self._errand_landed(act))

        threading.Thread(target=run, daemon=True).start()

    def _errand_landed(self, act) -> None:
        """常駐の手を受ける。**行き先はここ 1 か所。**

        木を降り終えたとき、実行のあとで判定器に聞いたとき、作成モードが
        終わったとき——どれもここに来る。
        """
        from r10.agent import creation

        assert self.resident is not None
        self._refresh_today()
        if act.kind in ("run", "again", "make", "give_up") and not self.resident.busy:
            # **止められた依頼の手は受けない。** 強制終了のあとに判定器の答が
            # 遅れて届いても、それで走らせない（D-057）。
            self.trail.add("note", f"止めた依頼の続き（{act.kind}）は捨てました")
            return
        if act.kind == "run" and act.program is not None:
            self.trail.add("note", f"{act.program.address} に決めました（{act.why}）")
            self._run_for_errand = True  # この実行の結果だけが、依頼の答になる
            self.start_run([act.program])
            return
        if act.kind == "again":
            self._agent(self.resident.walk)
            return
        if act.kind == "make":
            # 作成モード（AGENT_PLAN の 7）。依頼は閉じずに続ける。
            self._agent(lambda: creation.create(self.resident))
            return
        if act.kind == "chatgpt":
            self._open_for_chatgpt(Path(act.program), act.why)
            return
        if act.kind == "record":
            folder = Path(act.program)
            self.start_recording(folder.name, act.why, folder=folder)
            return
        if act.kind in ("stop", "done"):
            self._refresh_today()
            return
        # give_up
        if self.resident.busy and messagebox.askyesno(
                "見つかりませんでした",
                f"{act.why}\n\n新しく作りますか？", parent=self):
            self._agent(lambda: creation.create(self.resident))
            return
        self.resident.finish(act.why or "見つかりませんでした", kind="failed")
        self._refresh_today()

    def _open_for_chatgpt(self, file: Path, request: str) -> None:
        """骨組みのスキルをエディタで開き、**要望入りの指示書**をクリップボードへ。

        指示書（docs/CHATGPT_SKILL.md）の後ろに、人が頼んだことをそのまま
        付ける。貼るだけで ChatGPT に「何を作るか」まで伝わる（利用者の指示）。
        """
        from r10.studio.editor import chatgpt_opening, open_editor

        opening = chatgpt_opening(self.workspace.root) or ""
        text = f"{opening}\n\n{request}".strip()
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        self.refresh_all()
        open_editor(self, file, self.workspace)
        self.trail.add("note", f"{file.parent.name} を ChatGPT で作り始めました"
                               "（要望入りの指示書をクリップボードに入れました）")
        messagebox.showinfo(
            "ChatGPT に貼ってください",
            "指示書と、今回の要望をクリップボードに入れました。\n"
            "ChatGPT にそのまま貼り、返ってきた element.yaml を\n"
            "エディタの「ChatGPT の返事を貼る」で入れてください。", parent=self)

    def force_stop(self) -> None:
        """帯の強制終了。**依頼を捨て、走っているものも止め、待機に戻る。**

        帯の強制終了は依頼を閉じるだけで、走り出したプログラムは止まらな
        かった（外部のレビューの指摘、D-057）。止めるのは実行の中止と同じ
        ``control.abort()``——画面はその場で止まる。出ている問いの窓も閉じる。
        """
        from r10.studio.overlay import IDLE

        if self.resident is not None:
            self.resident.stop()
        if self.control is not None:
            self.control.abort()
            self.trail.add("note", "帯の強制終了で、実行も止めました")
        asking = getattr(self, "_asking", None)
        if asking is not None and asking.winfo_exists():
            asking.stop()
        self.overlay.set_mode(IDLE)
        self._draw_band(None)
        self._refresh_today()

    # -- やってみせてもらう -------------------------------------------------

    def make_skill(self) -> None:
        """「新しいスキルを作る」の入口。作り方を 3 つ並べる。"""
        from r10.studio.make import MakeDialog

        MakeDialog(self)

    def start_recording(self, name: str, want: str = "", *,
                        folder: Path | None = None) -> None:
        """人の操作を見て、手順にする。丸を押すと録り終わる。

        管理画面は引っ込める。**録りたいのは業務の画面であって、r10 の画面
        ではない。**
        """
        from r10.agent.record import Recorder, Watcher
        from r10.screen import capture
        from r10.studio.overlay import REC

        if self.session is not None or self._watcher is not None:
            return
        from r10 import ocr as ocr_module
        from r10.screen import Eyes

        try:
            # 記録が書く element.yaml は ``ocr: windows``。**読むのも同じもので。**
            # 自動選択だと NDL が選ばれることがあり、NDL は行を 1 つの箱に
            # まとめるので、押した 1 文字を指せない（D-039）。
            try:
                engine = ocr_module.select("windows")
            except ocr_module.OcrUnavailable:
                engine = ocr_module.select(None)
            eyes = Eyes(engine)
        except ocr_module.OcrUnavailable as exc:
            messagebox.showwarning("OCR がありません", str(exc), parent=self)
            return

        self._recorder = Recorder(eyes, own_window=_own_window,
                                  own_point=self.overlay.contains)
        # folder が渡されたら、そこにある骨組み（作成モードで承認済み）を
        # 録ったもので**埋める**。無ければ elements/名前 に新しく作る。
        self._recording = (name, want, folder)
        self._watcher = Watcher(self._recorder.add, capture=capture)
        title = _front_title()
        if title and not _own_window(title):
            from r10.agent.record import Moment

            self._recorder.add(Moment("window", 0.0, text=title))
        self.trail.add("note", f"{name} の記録を始めました")
        self.overlay.set_mode(REC)
        self.overlay.show()
        self._hidden_editors = hide_editors()
        self.iconify()
        self._watcher.start()

    def stop_recording(self) -> None:
        """録り終わる。人が見直してから、**提案として**積む。"""
        from r10.studio.overlay import IDLE

        if self._watcher is None:
            return
        self._watcher.stop()
        self._watcher = None
        self.overlay.set_mode(IDLE)
        show_editors(getattr(self, "_hidden_editors", []))
        self._hidden_editors = []
        self.deiconify()
        self.lift()

        name, want, target = self._recording
        draft = self._recorder.draft()
        self._recorder = None
        if not draft.steps:
            self.trail.add("note", f"{name} の記録には何も入りませんでした")
            self._refresh_today()
            messagebox.showinfo("何も録れませんでした",
                                "丸を押す前に、操作をしてみてください。",
                                parent=self)
            return

        # **提案にする前に、人が見直す**（D-062）。録ったままの 23 手を承認の窓に
        # 出していたころは、タスクバーのクリックや打ち直しが混ざったまま木に
        # 入り、走らせると 1 手目で止まった。
        from r10.studio.review import RecordingReview

        RecordingReview(self, draft, name, want,
                        on_done=lambda result: self._recorded(result, name, want, target))

    def _recorded(self, draft, name: str, want: str, target) -> None:
        """見直しが済んだ手順を、提案として積む。捨てられたら何もしない。"""
        from r10.studio.make import _propose

        if draft is None:
            self.trail.add("note", f"{name} の記録は捨てました")
            self._refresh_today()
            return
        # 絵は先に置く。提案の中身（YAML）はその絵を名前で指すので、承認
        # したときに揃っていないと走らない。押した瞬間の絵（_rec/）も置く——
        # 止まったときに「録ったときはここを押していました」と見せるため。
        folder = Path(target) if target else self.workspace.elements_root / name
        draft.save(folder)
        draft.save_shots(folder)
        how = (f"記録　{len(draft.steps)} 手" +
               (f"　絵 {len(draft.pictures)} 枚" if draft.pictures else ""))
        if (folder / ELEMENT_FILE).exists():
            # 作成モードで作った骨組みを**埋める**。新しく作る提案にすると
            # 「すでにあります」で入らなかった（利用者の報告、D-058）。
            from r10.agent.proposals import Book, Proposal

            address = ".".join(folder.relative_to(self.workspace.elements_root).parts)
            shown = str(folder.relative_to(self.workspace.root)).replace("\\", "/")
            Book(self.workspace.root).propose(
                Proposal("edit", f"{shown}/{ELEMENT_FILE}", f"{name}（{how}）",
                         why=f"「{want or name}」のために録りました。骨組みを、録った"
                             "手順で置き換えます。承認すると木に入ります。",
                         body=draft.yaml(address, name)),
                trail=self.trail)
            self.select_tab("today")
            self.refresh_all()
        else:
            body = draft.yaml(f"録画.{name}", name)
            _propose(self, name, want or name, body, how)
        self.trail.add("note",
                       f"{name} を {len(draft.steps)} 手で録りました（見直し済み）"
                       + (f"（{draft.unnamed} か所は絵で押します）" if draft.unnamed else ""))
        self._refresh_today()

    # -- 止める -------------------------------------------------------------

    def pause_run(self) -> None:
        """丸をクリックしたとき。止めて、管理画面を前に戻す。

        録っている最中なら、止めるのは実行ではなく録画のほう。

        キーボードの割り込みは持たない。実行中は管理画面が引っ込んでいるので
        Tk のキーバインドは届かず、届かせるには system-wide のフックが要る。
        丸を押すだけで足りると触って分かったので、その複雑さは持ち込まない。
        """
        if self._watcher is not None:
            self.stop_recording()
            return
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


def _own_window(title: str) -> bool:
    """r10 自身の窓か。管理画面・問いの窓・承認の窓・エディタ。"""
    text = (title or "").strip()
    return (text == "r10" or text.startswith(("r10 ", "承認:", "新しいスキルを作る"))
            or text in ("実行結果", "一時停止中"))


def _cursor() -> tuple[int, int] | None:
    """いまのカーソルの場所（画面の座標）。取れなければ None。"""
    try:
        import win32api

        x, y = win32api.GetCursorPos()
        return int(x), int(y)
    except Exception:
        try:
            import pyautogui

            point = pyautogui.position()
            return int(point[0]), int(point[1])
        except Exception:
            return None


def _hears(judge) -> bool:
    """判定器が声を受け取れるか。分からなければ受け取れるとみなす（これまでどおり）。"""
    try:
        modal = judge.backend.modalities() or {}
    except Exception:  # noqa: BLE001
        return True
    return bool(modal.get("audio", True)) if modal else True


def _usable_skill(folder: Path) -> bool:
    """頼まれて走らせる候補になるスキルか（木に「下書き」と出すため、D-066）。"""
    from r10 import readiness

    return readiness.of_skill(folder).ready


def readiness_of_program(workspace, program):
    """プログラムが使えるか（呼ぶスキルが全部使えるか）。"""
    from r10 import readiness

    return readiness.of_program(program, load=workspace.program)


def _let_go(window: Any) -> None:
    """最前面の印を外す。もう閉じられていても構わない。"""
    try:
        window.attributes("-topmost", False)
    except tk.TclError:
        pass


def _is_result(window: Any) -> bool:
    """実行結果の窓か。題名で見る（Result を差し替えたテストでも型に頼らない）。"""
    try:
        return isinstance(window, tk.Toplevel) and window.title() == "実行結果"
    except tk.TclError:
        return False


def _close_quietly(window: Any) -> int:
    """窓を閉じる。もう閉じられていても構わない。閉じたら 1。"""
    try:
        if window.winfo_exists():
            window.destroy()
            return 1
    except tk.TclError:
        pass
    return 0


class Result(tk.Toplevel):
    def __init__(self, parent, result: RunResult):
        super().__init__(parent)
        self.title("実行結果")
        self.configure(bg=BG)
        self.geometry("600x460")
        self.minsize(520, 320)
        self.transient(parent)

        mark, colour, title = {
            "ok": ("●", OKC, "完了しました"),
            "stopped": ("■", WARN, "中断しました"),
        }.get(result.status, ("●", BAD, "止まりました"))

        # ボタンを**先に**下端へ詰める。失敗の理由は長くなりがちで、上から
        # 積むと押せない位置まで押し出される。実際に「レポートを見る」が
        # 画面外に出て押せなかった（D-030）。詰める順で場所を確保しておく。
        row = tk.Frame(self, bg=BG)
        row.pack(side="bottom", fill="x", padx=20, pady=(8, 14))
        record = RunRecord.of(result)
        button(row, "閉じる", self.destroy).pack(side="right")
        button(row, "レポートを見る",
               lambda: parent.show_report(record), primary=True).pack(side="left")
        if result.folder is not None:
            button(row, "記録のフォルダを開く",
                   lambda: reveal(result.folder)).pack(side="left", padx=4)
            tk.Label(self, text=f"記録  {result.folder}", bg=BG, fg=SUB,
                     font=("Meiryo UI", 8), anchor="w").pack(
                side="bottom", fill="x", padx=22)

        tk.Label(self, text=f"{mark} {title}", bg=BG, fg=colour,
                 font=("Meiryo UI", 15, "bold")).pack(anchor="w", padx=22,
                                                      pady=(20, 2))
        tk.Label(self, text=result.program, bg=BG, fg=SUB,
                 font=UI).pack(anchor="w", padx=22)

        card = tk.Frame(self, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True, padx=22, pady=14)
        for label, value in (("所要", f"{result.took:.0f} 秒"),
                             ("手順", f"{result.steps_done} ステップ")):
            line = tk.Frame(card, bg=CARD)
            line.pack(fill="x", padx=14, pady=(6, 0))
            tk.Label(line, text=label, bg=CARD, fg=SUB, width=6, anchor="w",
                     font=UI_SMALL).pack(side="left")
            tk.Label(line, text=value, bg=CARD, fg=INK, font=UI).pack(side="left")

        # 理由は何行にでもなるので、伸びるのではなくスクロールさせる
        line = tk.Frame(card, bg=CARD)
        line.pack(fill="both", expand=True, padx=14, pady=(6, 12))
        tk.Label(line, text="結果", bg=CARD, fg=SUB, width=6, anchor="nw",
                 font=UI_SMALL).pack(side="left", anchor="n")
        text = tk.Text(line, wrap="word", bd=0, bg=CARD, fg=INK, font=UI,
                       height=6, highlightthickness=0)
        bar = ttk.Scrollbar(line, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.insert("1.0", str(result.summary))
        text.configure(state="disabled")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(argv[0]) if argv and not argv[0].startswith("-") else Path.cwd()
    from r10.publisher.owner_receipt import (startup_canary, startup_image_canary,
                                              startup_issuer)

    try:
        owner_issuer = startup_issuer(argv)
    except (OSError, ValueError):
        print("本人決定の信頼設定が一致しません。受け口は起動していません。", file=sys.stderr)
        return 2
    enable_dpi()
    app = Studio(root)
    if "--selftest" in argv:
        for _label, key in TABS:
            app.select_tab(key)
        app.update_idletasks()
        app.destroy()
        print("selftest ok")
        return 0
    # 普段は pin なし（同じ PC の Publisher を信頼する。OpenCEO ADR 0100）。
    app.start_publisher(owner_issuer, existing_note_canary=startup_canary(argv),
                        image_canary=startup_image_canary(argv))
    app.start_timer()  # 予定の点検は、画面が開いている間だけ動く
    app.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
