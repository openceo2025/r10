"""r10 のエディタ — テキストを編集するだけの窓。ただしリンクが辿れる。

外部エディタでも同じファイルは開けるし、そのボタンも並べてある。それでもここに
専用のものを置くのは、**リンクを辿れること**と**画像部品が横に見えること**の
2 点のためだけ。実行要素どうしの参照や、手順が使っている画像を追うのに、毎回
フォルダを探しに行くのは効率が悪い。

それ以外は素のテキストエディタでよく、凝らない。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from r10.studio.model import (
    IMAGE_SUFFIXES,
    PROGRAM_FILE,
    REF_SUFFIX,
    Workspace,
    read_ref,
)

MONO = ("MS Gothic", 11)
UI = ("Meiryo UI", 9)
BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6b7280"
LINK = "#1f6feb"

_WORD = r"[^\W\d]\w*"
# 呼べるのは直下の子だけなので、呼び出しは名前 1 つ。ドットは登場しない。
CALL_PATTERN = re.compile(rf"(?<![.\w])({_WORD})\s*\(")
IMAGE_PATTERN = re.compile(r'image:\s*["\']?([^"\'\n]+)["\']?')
USES_PATTERN = re.compile(r'uses:\s*["\']?([^"\'\n]+)["\']?')


def reveal(path: Path) -> None:
    """エクスプローラで開く。細かい操作は Windows に任せる方針。"""
    path = Path(path)
    if sys.platform != "win32":  # pragma: no cover - windows only
        return
    if path.is_dir():
        os.startfile(str(path))  # noqa: S606
    else:
        subprocess.Popen(["explorer", "/select,", str(path)])


class Editor(tk.Toplevel):
    """1 ファイル 1 窓。リンクを踏むと、その先がまた別の窓で開く。"""

    open_windows: dict[str, "Editor"] = {}

    def __init__(self, parent: tk.Misc, path: Path, workspace: Workspace,
                 on_open: Callable[[Path], None] | None = None):
        super().__init__(parent)
        self.path = Path(path)
        self.workspace = workspace
        self.on_open = on_open
        self.dirty = False

        self.title(str(self.path.name))
        self.geometry("980x680")
        self.configure(bg=BG)

        self._build_toolbar()
        self._build_body()
        self.load()

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Control-s>", lambda _e: self.save())
        Editor.open_windows[str(self.path)] = self

    # -- 組み立て -----------------------------------------------------------

    def _build_toolbar(self) -> None:
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=14, pady=(12, 6))

        crumbs = self._crumbs()
        tk.Label(bar, text=crumbs, bg=BG, fg=SUB, font=("Meiryo UI", 10)
                 ).pack(side="left")

        for text, command in (
            ("保存  Ctrl+S", self.save),
            ("エクスプローラーで開く", lambda: reveal(self.path)),
            ("フォルダを開く", lambda: reveal(self.path.parent)),
        ):
            tk.Button(bar, text=text, font=UI, bg=CARD, fg=INK, bd=1,
                      relief="solid", padx=10, pady=4, command=command
                      ).pack(side="right", padx=3)

    def _crumbs(self) -> str:
        try:
            rel = self.path.relative_to(self.workspace.root)
        except ValueError:
            rel = self.path
        return str(rel).replace("\\", "  ›  ")

    def _build_body(self) -> None:
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))

        left = tk.Frame(body, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1)
        left.pack(side="left", fill="both", expand=True)

        self.gutter = tk.Text(left, width=4, padx=6, takefocus=0, bd=0,
                              bg="#f0f2f5", fg="#9aa0a6", font=MONO,
                              state="disabled", wrap="none")
        self.gutter.pack(side="left", fill="y")

        self.text = tk.Text(left, wrap="none", undo=True, bd=0, padx=10,
                            pady=8, font=MONO, bg=CARD, fg=INK,
                            insertbackground=INK, tabs="2c")
        self.vbar = ttk.Scrollbar(left, orient="vertical", command=self._yview)
        self.text.configure(yscrollcommand=self._on_scroll)
        self.vbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        self.text.tag_configure("link", foreground=LINK, underline=True)
        self.text.tag_bind("link", "<Enter>",
                           lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind("link", "<Leave>",
                           lambda _e: self.text.configure(cursor="xterm"))
        self.text.tag_bind("link", "<Button-1>", self._follow)
        self.text.bind("<<Modified>>", self._changed)

        self.side = tk.Frame(body, bg=BG, width=250)
        self.side.pack(side="left", fill="y", padx=(12, 0))
        self.side.pack_propagate(False)

        self.status = tk.Label(self, text="", bg=BG, fg=SUB, font=UI,
                               anchor="w")
        self.status.pack(fill="x", padx=16, pady=(0, 8))

    # -- スクロール同期 -----------------------------------------------------

    def _yview(self, *args):
        self.text.yview(*args)
        self.gutter.yview(*args)

    def _on_scroll(self, first, last):
        self.vbar.set(first, last)
        self.gutter.yview_moveto(first)

    # -- 読み書き -----------------------------------------------------------

    def load(self) -> None:
        try:
            content = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            content = f"# 読めません: {exc}"
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.edit_reset()
        self.text.edit_modified(False)
        self.dirty = False
        self._retag()
        self._numbers()
        self._sidebar()
        self._status("読み込みました")

    def save(self) -> None:
        try:
            self.path.write_text(self.text.get("1.0", "end-1c"), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("保存できません", str(exc), parent=self)
            return
        self.dirty = False
        self.text.edit_modified(False)
        self.title(self.path.name)
        self.workspace.reload()
        self._retag()
        self._sidebar()
        self._status("保存しました")

    def close(self) -> None:
        if self.dirty:
            answer = messagebox.askyesnocancel(
                "保存しますか", f"{self.path.name} は変更されています。",
                parent=self)
            if answer is None:
                return
            if answer:
                self.save()
        Editor.open_windows.pop(str(self.path), None)
        self.destroy()

    def _changed(self, _event=None) -> None:
        if not self.text.edit_modified():
            return
        self.dirty = True
        self.title(f"● {self.path.name}")
        self.text.edit_modified(False)
        self._numbers()
        self.after_idle(self._retag)

    def _status(self, text: str) -> None:
        self.status.configure(text=text)

    # -- 行番号 -------------------------------------------------------------

    def _numbers(self) -> None:
        count = int(self.text.index("end-1c").split(".")[0])
        self.gutter.configure(state="normal")
        self.gutter.delete("1.0", "end")
        self.gutter.insert("1.0", "\n".join(str(i) for i in range(1, count + 1)))
        self.gutter.configure(state="disabled")
        self.gutter.yview_moveto(self.text.yview()[0])

    # -- リンク -------------------------------------------------------------

    def _retag(self) -> None:
        self.text.tag_remove("link", "1.0", "end")
        content = self.text.get("1.0", "end-1c")
        known = self._callable_names()

        if self.path.name == PROGRAM_FILE:
            for match in CALL_PATTERN.finditer(content):
                if match.group(1) in known:
                    self._tag(match.start(1), match.end(1))
        else:
            for pattern in (IMAGE_PATTERN, USES_PATTERN):
                for match in pattern.finditer(content):
                    self._tag(match.start(1), match.end(1))

    def _callable_names(self) -> set[str]:
        """このプログラムから呼べる名前。直下の子だけ。"""
        program = self.workspace.program(self.path.parent)
        if program is not None:
            return set(program.callable_names)
        return set()

    def _tag(self, start: int, end: int) -> None:
        self.text.tag_add("link", f"1.0+{start}c", f"1.0+{end}c")

    def _follow(self, event) -> None:
        index = self.text.index(f"@{event.x},{event.y}")
        ranges = self.text.tag_ranges("link")
        for i in range(0, len(ranges), 2):
            start, end = ranges[i], ranges[i + 1]
            if self.text.compare(start, "<=", index) and self.text.compare(
                    index, "<", end):
                target = self.text.get(start, end)
                self._open_target(target)
                return

    def _open_target(self, target: str) -> None:
        folder = self.path.parent

        # 直下の子プログラム
        child = folder / target
        if (child / PROGRAM_FILE).exists() and self.on_open:
            self.on_open(child / PROGRAM_FILE)
            return

        # 参照（.ref / .lnk）
        for suffix in (REF_SUFFIX,):
            candidate = folder / f"{target}{suffix}"
            if candidate.exists():
                ref = read_ref(candidate, self.workspace.root)
                if ref.target is not None and ref.target.exists():
                    for name in (PROGRAM_FILE, "element.yaml"):
                        if (ref.target / name).exists() and self.on_open:
                            self.on_open(ref.target / name)
                            return
                    reveal(ref.target)
                    return
                self._status(f"参照先が見つかりません: {ref.shown}")
                return

        # 画像部品
        for suffix in ("",) + IMAGE_SUFFIXES:
            candidate = folder / f"{target}{suffix}"
            if candidate.exists() and candidate.is_file():
                reveal(candidate)
                return
        self._status(f"リンク先が見つかりません: {target}")

    # -- 画像部品 -----------------------------------------------------------

    def _sidebar(self) -> None:
        for child in self.side.winfo_children():
            child.destroy()
        folder = self.path.parent
        images = sorted(p for p in folder.iterdir()
                        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)

        tk.Label(self.side, text=f"画像部品  {len(images)}", bg=BG, fg=INK,
                 font=("Meiryo UI", 10, "bold")).pack(anchor="w")
        if not images:
            tk.Label(self.side, text="このフォルダにはありません。", bg=BG,
                     fg=SUB, font=UI, wraplength=230, justify="left").pack(
                anchor="w", pady=6)
            return

        self._thumbs = []  # PhotoImage は参照を保持しないと消える
        for image_path in images:
            card = tk.Frame(self.side, bg=CARD, highlightbackground=LINE,
                            highlightthickness=1)
            card.pack(fill="x", pady=4)
            try:
                from PIL import Image, ImageTk

                with Image.open(image_path) as raw:
                    raw.thumbnail((220, 90))
                    photo = ImageTk.PhotoImage(raw)
                self._thumbs.append(photo)
                tk.Label(card, image=photo, bg=CARD).pack(padx=6, pady=(6, 2))
            except Exception:
                tk.Frame(card, bg="#e6e9ee", height=54).pack(fill="x", padx=6,
                                                             pady=(6, 2))
            tk.Label(card, text=image_path.stem, bg=CARD, fg=INK,
                     font=("Meiryo UI", 9)).pack(anchor="w", padx=8)
            tk.Label(card, text=f"{image_path.stat().st_size // 1024} KB",
                     bg=CARD, fg=SUB, font=("Meiryo UI", 8)).pack(
                anchor="w", padx=8, pady=(0, 6))

        count = len([p for p in folder.iterdir() if p.is_file()])
        tone = SUB if count <= 10 else "#b42318"
        tk.Label(self.side, text=f"フォルダ内のファイル {count} / 10",
                 bg=BG, fg=tone, font=("Meiryo UI", 9)).pack(anchor="w",
                                                             pady=(8, 0))


def open_editor(parent: tk.Misc, path: Path, workspace: Workspace) -> Editor:
    """同じファイルを二重に開かない。開いていれば前に出す。"""
    path = Path(path)
    existing = Editor.open_windows.get(str(path))
    if existing is not None and existing.winfo_exists():
        existing.lift()
        existing.focus_force()
        return existing
    editor = Editor(parent, path, workspace)
    editor.on_open = lambda target: open_editor(parent, target, workspace)
    return editor
