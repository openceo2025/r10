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
from tkinter import simpledialog, ttk
from typing import Callable

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

from r10.studio.check import check_file
from r10.studio.model import (
    ELEMENT_FILE,
    IMAGE_SUFFIXES,
    PROGRAM_FILE,
    REF_SUFFIX,
    Workspace,
    read_ref,
    strip_fence,
)

NEWLINE = chr(10)

MONO = ("MS Gothic", 11)
UI = ("Meiryo UI", 9)
BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6b7280"
LINK = "#1f6feb"
ACCENT = "#1f6feb"
OKC = "#1aa24a"

_WORD = r"[^\W\d]\w*"
# 呼べるのは直下の子だけなので、呼び出しは名前 1 つ。ドットは登場しない。
CALL_PATTERN = re.compile(rf"(?<![.\w])({_WORD})\s*\(")
IMAGE_PATTERN = re.compile(r'image:\s*["\']?([^"\'\n]+)["\']?')
USES_PATTERN = re.compile(r'uses:\s*["\']?([^"\'\n]+)["\']?')


SKILL_DOC = "docs/CHATGPT_SKILL.md"
OPENING = (
    "以下はあなたへの指示書です。読んだら「準備できました」とだけ返して、"
    "あとは指示に従ってください。"
)


def chatgpt_opening(root: Path) -> str | None:
    """ChatGPT に最初に送る 1 通。頭の 1 行 + 窓の一覧 + 指示書の全文。

    1 行を人に足させない。貼るだけで始まる状態にしておかないと、その 1 行を
    忘れたまま指示書だけ貼られて、ChatGPT が読み物として扱ってしまう。

    **窓の一覧をここに載せる**のは、それが画面を読まなくても取れる情報だから
    （docs/DECISIONS.md D-029）。スキャンの付属品にしていたせいで、スキャンを
    貼らなかった回に ChatGPT がウィンドウ名を推測で書き、前面化に失敗した。
    最初の 1 通は必ず送るものなので、ここに乗せれば取りこぼさない。
    """
    for candidate in (Path(root) / SKILL_DOC, Path(__file__).resolve().parents[3] / SKILL_DOC):
        try:
            body = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        return f"{OPENING}\n\n{_windows_now()}\n\n{body}"
    return None


def _windows_now() -> str:
    """コピーした時点の窓の一覧。取れなければその旨を書く。"""
    try:
        from r10.window import render_windows

        listing = render_windows()
    except Exception as exc:  # 窓が取れなくても指示書は渡せるべき
        listing = f"# 開いているウィンドウ: 取れませんでした（{exc}）"
    return (listing + "\n#\n"
            "# ↑ これは**この 1 通をコピーした時点**の一覧です。起動していない\n"
            "# アプリは載りません（引っ込んでいるだけなら載ります）。\n"
            "# 目的のアプリが見当たらないときだけ、ユーザーに\n"
            "# 「スキャン → 画面を読む」を貼ってもらってください。")


def element_inputs(path: Path) -> dict:
    """``element.yaml`` が宣言している入力と既定値。

    YAML を厳密に読むのではなく、宣言だけを拾う。ここで失敗しても実行は
    できるべきなので、読めなければ「入力なし」として扱う。
    """
    try:
        import yaml

        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    declared = data.get("inputs") or {}
    if not isinstance(declared, dict):
        return {}
    out = {}
    for name, spec in declared.items():
        default = spec.get("default") if isinstance(spec, dict) else spec
        out[str(name)] = default
    return out


ZOOM_FILE = "editor.json"
_zoomed = False


def _settings_path() -> Path:
    """設定の置き場。ワークスペースではなくユーザーの領域に置く。

    ワークスペースはフォルダごとコピーされて配られるものなので、
    「その人の窓が最大化だったか」を混ぜない。
    """
    base = Path(os.path.expandvars(r"%LOCALAPPDATA%")) / "r10"
    return base / ZOOM_FILE


def _remembered_zoomed() -> bool:
    global _zoomed
    try:
        import json

        _zoomed = bool(json.loads(_settings_path().read_text(encoding="utf-8"))
                       .get("zoomed", False))
    except Exception:
        pass
    return _zoomed


def _remember_zoomed(window: tk.Misc) -> None:
    """閉じたときの状態を覚える。覚えるのは**最大化かどうかだけ**。"""
    global _zoomed
    try:
        zoomed = window.state() == "zoomed"
    except tk.TclError:
        return
    if zoomed == _zoomed:
        return
    _zoomed = zoomed
    try:
        import json

        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"zoomed": zoomed}), encoding="utf-8")
    except OSError:
        pass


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
        # この 2 つで画面の作りが変わる。実行要素は画面操作、プログラムは
        # 実行要素の組み立て——道具立てが違うので同じ編集画面にしない。
        self.is_element = self.path.name == ELEMENT_FILE
        self.is_program = self.path.name == PROGRAM_FILE

        self.title(str(self.path.name))
        self.geometry("980x680")
        self.configure(bg=BG)
        # 最大化していたかだけを覚える。**位置と大きさは覚えない**——画面の
        # 構成が変わったときに窓が画面外へ出て、触れなくなるのを避けるため。
        if _remembered_zoomed():
            try:
                self.state("zoomed")
            except tk.TclError:
                pass

        self._build_toolbar()
        self._build_body()
        self.load()

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Control-s>", lambda _e: self.save())
        self.bind("<Control-Shift-V>", lambda _e: self.paste_reply())
        self.bind("<Control-Shift-v>", lambda _e: self.paste_reply())
        Editor.open_windows[str(self.path)] = self

    # -- 組み立て -----------------------------------------------------------

    def _build_toolbar(self) -> None:
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=14, pady=(12, 6))

        tk.Label(bar, text=self._crumbs(), bg=BG, fg=SUB,
                 font=("Meiryo UI", 9)).pack(side="right", padx=(10, 0))

        # **押す順に並べる。** 作る流れがそのまま左から右になっていれば、
        # 次に何をするかを覚えなくていい。ショートカットは文字にしない——
        # ボタンが長くなって並びが読めなくなる（効きは変わらない）。
        order: list[tuple[str, object, str]] = [
            ("ChatGPT への指示書をコピー", self.copy_skill, "plain"),
        ]
        if self.is_element:
            # 画面操作をするのは実行要素だけ。プログラムの編集画面にスキャンが
            # あると「上位層から画面を触るのか」と誤解させる（2 層の境界）。
            order.append(("スキャン", self.scan, "plain"))
        order += [
            ("ChatGPT の返事を貼る", self.paste_reply, "accent"),
            ("保存", self.save, "plain"),
            ("▶ 試す" if self.is_element else "▶ 実行", self.run_this, "run"),
            ("フォルダを開く", lambda: reveal(self.path.parent), "plain"),
        ]
        for text, command, kind in order:
            if kind == "plain":
                widget = tk.Button(bar, text=text, font=UI, bg=CARD, fg=INK,
                                   bd=1, relief="solid", padx=10, pady=4,
                                   command=command)
            else:
                widget = tk.Button(
                    bar, text=text, font=("Meiryo UI", 9, "bold"),
                    bg=ACCENT if kind == "accent" else OKC, fg="white", bd=0,
                    padx=14, pady=5, cursor="hand2", command=command)
            widget.pack(side="left", padx=3)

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

        # 問題は、出たときだけ場所を取る。何も無いときに空の枠が居座らない。
        self.problem_box = tk.Frame(self, bg="#fff6f6",
                                    highlightbackground="#f0c9c9",
                                    highlightthickness=1)
        self.problems = tk.Text(self.problem_box, height=5, bd=0, wrap="word",
                                bg="#fff6f6", fg="#7a2222", font=UI,
                                padx=10, pady=6)
        self.problems.pack(fill="both", expand=True)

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
        self._check()

    def paste_reply(self) -> None:
        """クリップボードの中身で本文を丸ごと置き換える。

        ChatGPT との往復では、部分的に直すより全部貼り直す方が速くて確実に
        なる。柵（```）は剥がす。取り消しは Ctrl+Z で効く。
        """
        try:
            raw = self.clipboard_get()
        except tk.TclError:
            raw = ""
        body = strip_fence(raw)
        if not body.strip():
            messagebox.showinfo(
                "貼るものがありません",
                "ChatGPT の回答をコピーしてから押してください。",
                parent=self)
            return
        if self.text.get("1.0", "end-1c").strip() and not messagebox.askokcancel(
                "置き換えますか",
                f"{self.path.name} の中身を、クリップボードの "
                f"{len(body.splitlines())} 行で置き換えます。"
                + NEWLINE + "（取り消しは Ctrl+Z）",
                parent=self):
            return
        if self.path.name == "element.yaml":
            # 骨組み（下書き）を ChatGPT の返事で置き換えただけで「使える」に
            # ならないよう、前の状態を引き継ぐ。一度通したら使えるになる（D-066）。
            from r10.readiness import carry_status

            body = carry_status(self.text.get("1.0", "end-1c"), body)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", body)
        self.dirty = True
        self.title(f"● {self.path.name}")
        self._numbers()
        self._retag()
        self._status(f"{len(body.splitlines())} 行を貼りました。Ctrl+S で保存します")

    def _app(self):
        """管理画面本体を辿る。エディタは Toplevel なので親を遡る。"""
        node = self.master
        while node is not None and not hasattr(node, "refresh_all"):
            node = getattr(node, "master", None)
        return node

    def copy_skill(self) -> None:
        """ChatGPT に最初に送る 1 通を、そのままクリップボードに入れる。

        頭の 1 行（「これは指示書です」）まで含める。**貼るだけで始められる**
        ことが大事で、毎回 1 行足す手間を人に残さない。
        """
        text = chatgpt_opening(self.workspace.root)
        if text is None:
            messagebox.showerror(
                "見つかりません",
                f"{SKILL_DOC} が見つかりません。", parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()
        self._status(f"ChatGPT への指示書 {len(text.splitlines())} 行を"
                     "クリップボードに入れました。そのまま貼ってください")

    def run_this(self) -> None:
        """いま編集しているものを、ここから走らせる。

        木に戻ってから選び直す、を無くすためだけの導線。作っている最中は
        「直す → 走らせる」を何度も回すので、その往復に画面遷移を挟まない。
        """
        if self.dirty and messagebox.askyesno(
                "保存しますか", "変更を保存してから実行しますか。", parent=self):
            self.save()
        app = self._app()
        if app is None:
            messagebox.showinfo("実行", "管理画面から開いてください", parent=self)
            return
        problems = check_file(self.path, self.workspace)
        if problems and not messagebox.askokcancel(
                "指摘があります",
                "\n".join(problems[:3])
                + "\n\nこのまま実行しますか。", parent=self):
            return

        if self.is_element:
            inputs = self._ask_inputs()
            if inputs is None:
                return
            app.start_element(self.path.parent, inputs)
        else:
            program = self.workspace.program(self.path.parent)
            if program is None:
                messagebox.showerror("実行", "プログラムとして読めません", parent=self)
                return
            app.start_run([program])

    def _ask_inputs(self) -> dict | None:
        """実行要素の ``inputs:`` を人に埋めてもらう（最小のダミーラッピング）。

        上位層がやること——値を渡し、戻り値を見る——のうち、値を渡す側だけを
        ここで肩代わりする。既定値があればそれを見せて、Enter で通す。
        """
        declared = element_inputs(self.path)
        values: dict = {}
        for name, default in declared.items():
            shown = "" if default is None else str(default)
            answer = simpledialog.askstring(
                "入力", f"「{name}」に渡す値", initialvalue=shown, parent=self)
            if answer is None:
                return None
            values[name] = answer
        return values

    def scan(self) -> None:
        """このファイルのフォルダを保存先にして、画面から取り込む。

        画像が要ると気づくのはたいてい手順を書いている最中なので、木まで戻らず
        ここから始められるようにしてある。
        """
        from r10.studio.scan import ScanPanel

        window = self.winfo_toplevel()
        app = self._app()
        if app is None:
            messagebox.showinfo("スキャン", "管理画面から開いてください", parent=self)
            return
        window.iconify()
        app.iconify()
        ScanPanel(app, self.path.parent,
                  lambda: (app.deiconify(), window.deiconify(), self.load()))

    def _check(self) -> None:
        """保存したものを、その場で検査して並べる。

        チャットに戻る前に直せるものは、ここで分かった方がいい。実行要素は
        書式検査、プログラムは上位層の文法と「呼べる名前」を見る。
        """
        problems = check_file(self.path, self.workspace)
        self.problems.configure(state="normal")
        self.problems.delete("1.0", "end")
        if problems:
            self.problems.insert("1.0", NEWLINE.join(problems))
            self.problem_box.pack(fill="x", padx=16, pady=(0, 6),
                                  before=self.status)
            self._status(f"保存しました — {len(problems)} 件の指摘があります")
        else:
            self.problem_box.pack_forget()
        self.problems.configure(state="disabled")

    def close(self) -> None:
        if self.dirty:
            answer = messagebox.askyesnocancel(
                "保存しますか", f"{self.path.name} は変更されています。",
                parent=self)
            if answer is None:
                return
            if answer:
                self.save()
        _remember_zoomed(self)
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
        if self.is_program:
            self._callable_sidebar()
            return
        self._parts_sidebar()

    def _callable_sidebar(self) -> None:
        """プログラムの脇に出すのは「呼べるもの」。画像ではない。

        上位層の仕事は既にある実行要素を組み立てることなので、手元にある部品の
        一覧が要る。ここに無い名前を書いたら呼べない、という規則がそのまま
        目に見える形になる。
        """
        program = self.workspace.program(self.path.parent)
        names = dict(program.callable_names) if program else {}
        tk.Label(self.side, text=f"呼べるもの  {len(names)}", bg=BG, fg=INK,
                 font=("Meiryo UI", 10, "bold")).pack(anchor="w")
        tk.Label(self.side, text="直下にあるものだけ。名前を押すと挿入します。",
                 bg=BG, fg=SUB, font=("Meiryo UI", 8), wraplength=230,
                 justify="left").pack(anchor="w", pady=(0, 6))

        if not names:
            tk.Label(self.side, text="まだありません。システムの木から参照を"
                                     "置くか、子プログラムを作ってください。",
                     bg=BG, fg=SUB, font=UI, wraplength=230,
                     justify="left").pack(anchor="w", pady=6)
        for name, what in sorted(names.items()):
            card = tk.Frame(self.side, bg=CARD, highlightbackground=LINE,
                            highlightthickness=1)
            card.pack(fill="x", pady=3)
            kind = "参照" if hasattr(what, "target") else "子プログラム"
            link = tk.Label(card, text=name, bg=CARD, fg=LINK, font=("Meiryo UI", 9),
                            cursor="hand2")
            link.pack(anchor="w", padx=8, pady=(6, 0))
            link.bind("<Button-1>", lambda _e, n=name: self._insert_call(n))
            tk.Label(card, text=kind, bg=CARD, fg=SUB,
                     font=("Meiryo UI", 8)).pack(anchor="w", padx=8, pady=(0, 6))

        if program is not None and program.unused:
            tk.Label(self.side, text="まだ使っていない: " + "、".join(program.unused),
                     bg=BG, fg=SUB, font=("Meiryo UI", 8), wraplength=230,
                     justify="left").pack(anchor="w", pady=(8, 0))

    def _insert_call(self, name: str) -> None:
        self.text.insert("insert", f"{name}()")
        self.text.focus_set()
        self._changed()
        self._status(f"「{name}()」を入れました")

    def _parts_sidebar(self) -> None:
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


def hide_editors() -> list["Editor"]:
    """実行の前に、開いているエディタを全部引っ込める。

    **これは見た目の話ではない。** エディタの脇には画像部品が原寸で並んで
    いるので、画面に出したまま走らせると、画像照合が自分のサムネイルを
    一致度 1.00 で掴む。実際にそうなった（docs/DECISIONS.md D-029）。
    管理画面本体だけ引っ込めても、エディタは別のウィンドウなので残る。
    """
    hidden: list[Editor] = []
    for editor in list(Editor.open_windows.values()):
        try:
            if editor.winfo_exists() and editor.state() != "iconic":
                editor.iconify()
                hidden.append(editor)
        except tk.TclError:
            continue
    return hidden


def show_editors(editors: list["Editor"]) -> None:
    for editor in editors:
        try:
            if editor.winfo_exists():
                editor.deiconify()
        except tk.TclError:
            continue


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
