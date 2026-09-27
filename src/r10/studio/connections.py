"""つなぎ先 — アカウントと Chrome のプロファイルの登録、Publisher の受け口（D-063/064）。

X に投稿するとき、r10 は**ここに登録したものしか使わない**。登録するのは
アカウントごとに 3 つだけ:

    呼び名     人が呼ぶ名前（声で選ぶときの選択肢）
    @ID        X の @ の後ろ。投稿の前に、画面左下の @ID と照合する
    プロファイル そのアカウントでログインしている Chrome のプロファイル

@ID は打ち間違えやすいので、「画面から読む」でそのプロファイルの X を開き、
左下に出ている @ID を読んで欄に入れられる（読んだ文字は OCR のままなので、
人が見て直す）。パスワードや Cookie は、ここにも r10 のどこにも置かない。
"""

from __future__ import annotations

import re
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any

from r10 import accounts
from r10.studio.answer import front_box as messagebox

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
GOOD = "#1a7f37"
BAD = "#cf222e"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)
UI_BOLD = ("Meiryo UI", 11, "bold")
STATUS_COLOUR = {"succeeded": GOOD, "failed": BAD, "outcome_unknown": BAD,
                 "manual_required": "#9a6700"}


class ConnectionsView(tk.Frame):
    def __init__(self, parent, app: Any):
        super().__init__(parent, bg=BG)
        self.app = app
        from r10.studio.app import Scroller, button

        self.button = button
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 2))
        tk.Label(head, text="つなぎ先", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        tk.Label(head, text="　どのアカウントを、どの Chrome で使うか。r10 は"
                            "ここに登録したものだけを使う", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        button(head, "再読み込み", self.refresh).pack(side="right")

        scroller = Scroller(self)
        scroller.pack(fill="both", expand=True, padx=20, pady=(8, 16))
        self.body = scroller.body
        self._form(self.body)
        self.listing = tk.Frame(self.body, bg=BG)
        self.listing.pack(fill="x", pady=(10, 0))
        self.publisher = tk.Frame(self.body, bg=BG)
        self.publisher.pack(fill="x", pady=(16, 0))
        self.refresh()

    # -- 登録する ----------------------------------------------------------

    def _form(self, parent) -> None:
        card = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        card.pack(fill="x")
        tk.Label(card, text="アカウントを登録する", bg=CARD, fg=INK, font=UI_BOLD,
                 anchor="w").pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(card, text="例: 呼び名「openceo」・@ID「openceo2025」・プロファイル"
                            "「openceo（Profile 5）」。@ID は「画面から読む」でも入れられます。",
                 bg=CARD, fg=SUB, font=UI_SMALL, anchor="w", justify="left",
                 wraplength=760).pack(fill="x", padx=14)
        grid = tk.Frame(card, bg=CARD)
        grid.pack(fill="x", padx=14, pady=8)

        def row(r, label, widget):
            tk.Label(grid, text=label, bg=CARD, fg=SUB, font=UI_SMALL, width=16,
                     anchor="w").grid(row=r, column=0, sticky="w", pady=3)
            widget.grid(row=r, column=1, sticky="we", pady=3)

        grid.columnconfigure(1, weight=1)
        self.platform = ttk.Combobox(grid, values=list(accounts.PLATFORMS),
                                     state="readonly", width=12)
        self.platform.set("x")
        row(0, "サービス", self.platform)
        self.label = tk.Entry(grid, font=UI, bg=BG, bd=0, highlightthickness=1,
                              highlightbackground=LINE)
        row(1, "呼び名", self.label)
        self.profile = ttk.Combobox(grid, state="readonly", width=40)
        row(2, "Chrome のプロファイル", self.profile)
        handle_row = tk.Frame(grid, bg=CARD)
        self.handle = tk.Entry(handle_row, font=UI, bg=BG, bd=0, highlightthickness=1,
                               highlightbackground=LINE, width=30)
        self.handle.pack(side="left", fill="x", expand=True)
        self.button(handle_row, "画面から読む", self._read_handle).pack(side="left", padx=6)
        row(3, "@ID（@ は付けない）", handle_row)
        self.note = tk.Label(card, text="", bg=CARD, fg=SUB, font=UI_SMALL, anchor="w",
                             justify="left", wraplength=760)
        self.note.pack(fill="x", padx=14)
        self.button(card, "登録する", self._add, primary=True).pack(
            anchor="e", padx=14, pady=(4, 12))

    def _profiles(self) -> list[accounts.ChromeProfile]:
        return accounts.chrome_profiles()

    def _chosen_profile(self) -> accounts.ChromeProfile | None:
        choice = self.profile.get()
        return next((p for p in self._profiles() if p.choice == choice), None)

    def _read_handle(self) -> None:
        profile = self._chosen_profile()
        if profile is None:
            self.note.config(text="先に Chrome のプロファイルを選んでください", fg=BAD)
            return
        self.note.config(text=f"{profile.name} で X を開いて、左下の @ID を読んでいます…"
                              "（Chrome が前に出ます）", fg=SUB)

        def work() -> None:
            try:
                seen = accounts.read_handles(profile.folder)
            except Exception as exc:  # noqa: BLE001 - 読めなくても手で入れられる
                message = f"読めませんでした: {exc}"
                self.after(0, lambda: self.note.config(text=message, fg=BAD))
                return
            self.after(0, lambda: self._heard(seen))

        threading.Thread(target=work, daemon=True).start()

    def _heard(self, seen: list[str]) -> None:
        self.app.deiconify()
        self.app.lift()
        if not seen:
            self.note.config(text="@ID が読めませんでした。X にログインしているか、窓が"
                                  "左下のアカウントが見える広さかを確かめて、手で入れて"
                                  "ください", fg=BAD)
            return
        self.handle.delete(0, "end")
        self.handle.insert(0, seen[0])
        self.note.config(text=f"画面に見えた @ID: {'、'.join(seen)}。OCR のままなので、"
                              "0 と o、1 と l などを**見て直してから**登録してください",
                         fg=GOOD)

    def _add(self) -> None:
        profile = self._chosen_profile()
        platform = self.platform.get() or "x"
        label = self.label.get().strip()
        handle = self.handle.get().strip().lstrip("@")
        ref = make_ref(platform, handle or label)
        account = accounts.Account(ref=ref, platform=platform, label=label, handle=handle,
                                   profile=profile.folder if profile else "",
                                   note=f"Chrome: {profile.name}" if profile else "")
        try:
            accounts.add(account)
        except accounts.AccountError as exc:
            messagebox.showwarning("登録できません", str(exc), parent=self.app)
            return
        self.note.config(text=f"登録しました: {account.choice}（ref: {ref}）", fg=GOOD)
        for entry in (self.label, self.handle):
            entry.delete(0, "end")
        self.refresh()

    # -- 一覧 ---------------------------------------------------------------

    def refresh(self) -> None:
        profiles = self._profiles()
        self.profile["values"] = [p.choice for p in profiles]
        names = {p.folder: p.name for p in profiles}
        for child in self.listing.winfo_children():
            child.destroy()
        tk.Label(self.listing, text="登録してあるアカウント", bg=BG, fg=INK, font=UI_BOLD,
                 anchor="w").pack(fill="x")
        # 置き場所も出す。登録したのに「無い」と言われたとき、どこを見ているかが
        # 分かる（D-067）。
        tk.Label(self.listing, text=f"置き場所: {accounts.described_path()}", bg=BG,
                 fg=SUB, font=UI_SMALL, anchor="w", wraplength=760,
                 justify="left").pack(fill="x")
        mine = accounts.load()
        if not mine:
            tk.Label(self.listing, text="まだありません。上で登録してください。",
                     bg=BG, fg=SUB, font=UI_SMALL, anchor="w").pack(fill="x", pady=4)
        for account in mine:
            card = tk.Frame(self.listing, bg=CARD, highlightbackground=LINE,
                            highlightthickness=1)
            card.pack(fill="x", pady=2)
            text = (f"{account.platform}　{account.choice}　Chrome: "
                    f"{names.get(account.profile, account.profile)}（{account.profile}）"
                    f"　ref: {account.ref}")
            tk.Label(card, text=text, bg=CARD, fg=INK, font=UI, anchor="w").pack(
                side="left", padx=12, pady=8)
            self.button(card, "消す", lambda a=account: self._remove(a)).pack(
                side="right", padx=8)
        self._publisher()

    def _remove(self, account: accounts.Account) -> None:
        if not messagebox.askokcancel(
                "登録を消す", f"{account.choice} の登録を消します。\n"
                              "Publisher がこの ref で依頼すると、断るようになります。",
                parent=self.app):
            return
        accounts.remove(account.ref)
        self.refresh()

    def _publisher(self) -> None:
        for child in self.publisher.winfo_children():
            child.destroy()
        tk.Label(self.publisher, text="Publisher の受け口", bg=BG, fg=INK, font=UI_BOLD,
                 anchor="w").pack(fill="x")
        state = getattr(self.app, "publisher_state", "Publisher の受け口: 開いていません")
        tk.Label(self.publisher, text=state, bg=BG, fg=SUB, font=UI_SMALL,
                 anchor="w").pack(fill="x")
        desk = getattr(self.app, "desk", None)
        records = desk.store.recent(10) if desk is not None else []
        if not records:
            tk.Label(self.publisher, text="まだ依頼はありません", bg=BG, fg=SUB,
                     font=UI_SMALL, anchor="w").pack(fill="x", pady=4)
        for record in records:
            error = f"　{record.error.get('code')}" if record.error else ""
            tk.Label(self.publisher,
                     text=f"{record.updated_at}　{record.status}　{record.platform}・"
                          f"{record.account_ref}　本文 {record.text_length} 文字"
                          f"　{record.request_id}{error}",
                     bg=BG, fg=STATUS_COLOUR.get(record.status, INK), font=UI_SMALL,
                     anchor="w").pack(fill="x")


def make_ref(platform: str, name: str) -> str:
    """登録の ref。サービスと @ID（無ければ呼び名）から、英数字だけで作る。"""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-").lower()
    return f"{platform}-{slug or 'account'}"[:80]
