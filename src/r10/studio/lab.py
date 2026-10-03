"""実験室 — 判定器に手で 1 問だけ投げて、返事をそのまま見る。

常駐の中で起きた判断は、木の形や依頼の書き取りやナレッジと絡み合っていて、
**うまくいかなかったときに何が悪いのか切り分けられない**。ここは切り分ける
ための場所で、他のどこにも繋がっていない。

できること。

* 状況・質問・選択肢（10 個まで）を手で書いて投げる
* 音を録って添える、画面を撮って添える、画像ファイルを添える
* 選ばれたものと、**選択肢ごとの点数**をそのまま見る
* 相手を選ぶ（手元の SLM / Jev）。モデルも設定も替えられる
* **目と耳が本当に届いているか**を、その場で確かめる

いちばん下のが要るのは、``/props`` が ``vision: true`` と言っていても
**渡した絵がモデルに届いているとは限らない**から。判定器は必ず何かを選ぶ
ので、届いていないことが当たり外れの形でしか出てこない
（:mod:`r10.judge.selftest`）。

Jev は**文字しか受け取れない**（公式に images / audio / video は未対応）。
そして state は外のサーバに出る。どちらもこの画面に書いてある。
"""

from __future__ import annotations

import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any

from r10.studio.answer import front_box as messagebox  # 前に出してから見せる（D-062）

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#d8dce2"
INK = "#1b1f24"
SUB = "#6a737d"
GOOD = "#1a7f37"
BAD = "#cf222e"
WARN = "#9a6700"
UI = ("Meiryo UI", 10)
UI_SMALL = ("Meiryo UI", 9)
UI_BOLD = ("Meiryo UI", 11, "bold")
MONO = ("Consolas", 10)

LOCAL, JEV = "手元の SLM（llama.cpp）", "Jev（TypeSafe・外部・文字だけ）"
MAX_CHOICES = 10
# 質問欄が空で声だけ添えたときの問い。
VOICE_QUESTION = ("質問は音声で話されています。音声をよく聞いて、"
                  "その質問への正しい答えを選んでください。")
VOICE_TALK = "質問は音声で話されています。音声をよく聞いて、その質問に答えてください。"

# 答え方。**選ばせる**は r10 の判定器そのもの（記号 1 文字の確率を比べる。
# Jev と同じ使い方）。**文章で**は普通の LLM として書かせる。同じモデルが
# 選ぶときと書くときで何を考えているかを見比べるための道（利用者の要望）。
CHOOSE, TALK = "選ばせる（選択肢ごとの確率）", "文章で答えてもらう（普通の使い方）"
# 画面を 4 つに割って「どれにあるか」を選ばせ、繰り返す（D-059）。
SPOT = "画面のどこを押すか探す（4 分割を繰り返す）"
TALK_LIMIT = 400


class LabView(tk.Frame):
    def __init__(self, parent, app: Any):
        super().__init__(parent, bg=BG)
        self.app = app
        self.wav: bytes | None = None
        self.png: bytes | None = None
        self.busy = False

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 2))
        tk.Label(head, text="実験室", bg=BG, fg=INK,
                 font=("Meiryo UI", 17, "bold")).pack(side="left")
        tk.Label(head, text="　判定器に 1 問だけ投げて、返事をそのまま見る",
                 bg=BG, fg=SUB, font=UI_SMALL).pack(side="left")

        split = tk.Frame(self, bg=BG)
        split.pack(fill="both", expand=True, padx=20, pady=(8, 16))

        left = tk.Frame(split, bg=BG, width=460)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(split, bg=CARD, highlightbackground=LINE,
                         highlightthickness=1)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))

        self._build_inputs(left)
        self._build_output(right)
        self.refresh()

    # -- 左: 何を投げるか ---------------------------------------------------

    def _build_inputs(self, parent) -> None:
        from r10.studio.app import Scroller, button

        self.button = button
        scroller = Scroller(parent)
        scroller.pack(fill="both", expand=True)
        body = scroller.body

        # 相手
        self._label(body, "相手")
        self.who = tk.StringVar(value=LOCAL)
        for name in (LOCAL, JEV):
            tk.Radiobutton(body, text=name, variable=self.who, value=name,
                           bg=BG, fg=INK, font=UI_SMALL, anchor="w",
                           activebackground=BG, selectcolor=CARD,
                           command=self.refresh).pack(fill="x", padx=4)
        self.who_note = tk.Label(body, text="", bg=BG, fg=WARN, font=UI_SMALL,
                                 anchor="w", justify="left", wraplength=430)
        self.who_note.pack(fill="x", padx=4, pady=(2, 8))

        # モデル
        self._label(body, "モデル")
        self.model = ttk.Combobox(body, font=UI_SMALL, state="readonly")
        self.model.pack(fill="x", padx=4)
        # **選んだら、それだけで切り替える。** 一覧で選んでも別のボタンを押す
        # まで何も起きず、「聞く」はずっと gemma のままだった（利用者の報告）。
        self.model.bind("<<ComboboxSelected>>", lambda _e: self.switch())
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", padx=4, pady=(4, 8))
        button(row, "このモデルで立て直す", self.switch).pack(side="left")
        self.model_note = tk.Label(row, text="", bg=BG, fg=SUB, font=UI_SMALL,
                                   justify="left", wraplength=300)
        self.model_note.pack(side="left", padx=8)

        # 設定
        self._label(body, "設定")
        settings = tk.Frame(body, bg=BG)
        settings.pack(fill="x", padx=4, pady=(0, 8))
        tk.Label(settings, text="並べ替え", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        self.passes = tk.Spinbox(settings, from_=1, to=6, width=3, font=UI_SMALL)
        self.passes.pack(side="left", padx=(4, 12))
        tk.Label(settings, text="しきい値", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        self.margin = tk.Entry(settings, width=6, font=UI_SMALL)
        self.margin.pack(side="left", padx=4)
        self.calibrate = tk.BooleanVar(value=True)
        tk.Checkbutton(settings, text="校正する", variable=self.calibrate,
                       bg=BG, fg=INK, font=UI_SMALL, activebackground=BG,
                       selectcolor=CARD).pack(side="left", padx=10)

        # 答え方
        self._label(body, "答え方")
        self.how = tk.StringVar(value=CHOOSE)
        for name in (CHOOSE, TALK, SPOT):
            tk.Radiobutton(body, text=name, variable=self.how, value=name,
                           bg=BG, fg=INK, font=UI_SMALL, anchor="w",
                           activebackground=BG, selectcolor=CARD,
                           command=self._how_changed).pack(fill="x", padx=4)
        length = tk.Frame(body, bg=BG)
        length.pack(fill="x", padx=4, pady=(2, 4))
        tk.Label(length, text="文章の長さの上限（トークン）", bg=BG, fg=SUB,
                 font=UI_SMALL).pack(side="left")
        self.limit = tk.Spinbox(length, from_=16, to=4096, increment=50, width=6,
                                font=UI_SMALL)
        self.limit.delete(0, "end")
        self.limit.insert(0, str(TALK_LIMIT))
        self.limit.pack(side="left", padx=6)
        self.how_note = tk.Label(body, text="", bg=BG, fg=SUB, font=UI_SMALL,
                                 anchor="w", justify="left", wraplength=430)
        self.how_note.pack(fill="x", padx=4, pady=(0, 4))

        # 中身
        self._label(body, "状況（省いてよい）")
        self.state = self._text(body, height=4)
        self._label(body, "質問（声だけで聞くなら空のままでよい）")
        self.question = tk.Entry(body, font=UI, bg=CARD, fg=INK, bd=0,
                                 highlightthickness=1, highlightbackground=LINE)
        self.question.pack(fill="x", padx=4, ipady=5)
        self.choices_label = tk.Label(body, text="", bg=BG, fg=INK, font=UI_SMALL,
                                      anchor="w")
        self.choices_label.pack(fill="x", padx=4, pady=(8, 2))
        self.choices = self._text(body, height=7)
        self._how_changed()

        # 添えるもの
        self._label(body, "添えるもの")
        attach = tk.Frame(body, bg=BG)
        attach.pack(fill="x", padx=4)
        self.talk = tk.Button(attach, text="押しながら話す", font=UI_SMALL,
                              bg=CARD, fg=INK, bd=0, padx=10, pady=5,
                              cursor="hand2", highlightthickness=1,
                              highlightbackground=LINE)
        self.talk.pack(side="left")
        self.talk.bind("<ButtonPress-1>", lambda _e: self.talk_start())
        self.talk.bind("<ButtonRelease-1>", lambda _e: self.talk_stop())
        button(attach, "画面を撮る", self.shoot).pack(side="left", padx=4)
        button(attach, "画像を選ぶ", self.open_image).pack(side="left")
        button(attach, "外す", self.clear_media).pack(side="left", padx=4)
        button(attach, "声を聞き直す", self.play).pack(side="left")
        self.attached = tk.Label(body, text="（何も添えていません）", bg=BG,
                                 fg=SUB, font=UI_SMALL, anchor="w",
                                 justify="left", wraplength=430)
        self.attached.pack(fill="x", padx=4, pady=(4, 0))
        # モデルが**何を聞いたか**。選ばせる前に、声が届いているかをここで見る。
        self.heard = tk.Label(body, text="", bg=BG, fg=INK, font=UI_SMALL,
                              anchor="w", justify="left", wraplength=430)
        self.heard.pack(fill="x", padx=4, pady=(2, 10))

        # 押す
        press = tk.Frame(body, bg=BG)
        press.pack(fill="x", padx=4, pady=(0, 14))
        button(press, "聞く", self.ask, primary=True).pack(side="left")
        button(press, "目と耳が届いているか確かめる",
               self.check_senses).pack(side="left", padx=6)

    def _how_changed(self) -> None:
        how = self.how.get()
        self.choices_label.config(
            text={TALK: "選択肢（省いてよい。書けば文の中で見せます）",
                  SPOT: "選択肢（使いません）"}.get(
                how, f"選択肢（1 行に 1 つ・{MAX_CHOICES} 個まで）"))
        self.how_note.config(text={
            TALK: "モデルに自由に書かせます。点数は出ません。Jev は書けないので使えません。",
            SPOT: "質問の欄に「押すもの」を書きます（例:「保存」ボタン、左上の黄色い"
                  "アイコン）。添えた画像が無ければ、いまの画面を撮って探します。"
                  "文字は「」で囲むと、絞った場所をその文字で確かめます。",
        }.get(how, "記号 1 文字の確率を比べて選ばせます（r10 の判定器と同じ）。"))

    def _label(self, parent, text: str) -> None:
        tk.Label(parent, text=text, bg=BG, fg=INK, font=UI_SMALL,
                 anchor="w").pack(fill="x", padx=4, pady=(8, 2))

    def _text(self, parent, height: int) -> tk.Text:
        widget = tk.Text(parent, height=height, font=UI, bg=CARD, fg=INK, bd=0,
                         highlightthickness=1, highlightbackground=LINE,
                         wrap="word", padx=6, pady=4)
        widget.pack(fill="x", padx=4)
        return widget

    # -- 右: 返事 -----------------------------------------------------------

    def _build_output(self, parent) -> None:
        head = tk.Frame(parent, bg=CARD)
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text="返事", bg=CARD, fg=INK, font=UI_BOLD).pack(side="left")
        self.state_line = tk.Label(head, text="", bg=CARD, fg=SUB, font=UI_SMALL)
        self.state_line.pack(side="right")
        self.out = tk.Text(parent, font=MONO, bg=CARD, fg=INK, bd=0,
                           wrap="word", padx=12, pady=8)
        self.out.pack(fill="both", expand=True, padx=8, pady=(0, 10))
        self.out.insert("1.0", "ここに結果が出ます。")
        self.out.config(state="disabled")

    def write(self, text: str) -> None:
        self.out.config(state="normal")
        self.out.delete("1.0", "end")
        self.out.insert("1.0", text)
        self.out.config(state="disabled")

    # -- 状態 ---------------------------------------------------------------

    def refresh(self) -> None:
        from r10.judge.jev import ENV_KEY
        from r10.judge.server import Settings, find_models

        settings = Settings.load()
        if not self.margin.get():
            self.margin.insert(0, str(settings.margin))
        self.passes.delete(0, "end")
        self.passes.insert(0, str(settings.passes))

        if self.who.get() == JEV:
            import os

            self.model["values"] = ["jev-latest", "jev-preview", "jev-1.13.0"]
            self.model.set("jev-latest")
            self.model.config(state="normal")
            have = bool(os.environ.get(ENV_KEY))
            self.who_note.config(
                text=("Jev は文字だけです（画像・音声・動画は公式に未対応）。"
                      "状況と選択肢は TypeSafe のサーバに出ます。"
                      + ("" if have else f"　{ENV_KEY} が未設定です")),
                fg=SUB if have else BAD)
            self.model_note.config(text="切り替えは要りません")
        else:
            models = find_models()
            self.model["values"] = [m.name + ("" if m.sees else "（目も耳も無い）")
                                    for m in models]
            self._models = models
            self.model.config(state="readonly")
            # 選んでおくのは**設定に書いたモデル**。動いているものの名前を
            # 状態の行から拾っていたころは、切り替えた直後の行（「切り替え
            # ました」）に名前が無く、いつも先頭の gemma に戻って見えた。
            current = Path(settings.model).name if settings.model else \
                self.app.judge_state.replace("判定器: ", "").split("（")[0]
            for index, model in enumerate(models):
                if current and model.name == current or model.name in current:
                    self.model.current(index)
                    break
            else:
                if models:
                    self.model.current(0)
            self.who_note.config(
                text="手元で動きます。画面も音も 1 バイトも外に出ません。",
                fg=SUB)
            running = self._running()
            self.model_note.config(
                text=(f"いま動いているのは {Path(running).stem}" if running
                      else "まだ立ち上がっていません（聞くときに立ち上げます）"),
                fg=GOOD if running else SUB)
        self.state_line.config(text=self.app.judge_state)

    def switch(self) -> None:
        """選んだモデルで立て直す。**外で立てたものは落とせない。**"""
        from r10.judge import use_settings
        from r10.judge.server import Settings

        if self.who.get() == JEV or self.busy:
            return
        index = self.model.current()
        models = getattr(self, "_models", [])
        if index < 0 or index >= len(models):
            return
        chosen = models[index]
        running = self._running()
        if running and chosen.path.name == running:
            self.model_note.config(text=f"いま動いているのは {chosen.name} です", fg=GOOD)
            return
        settings = Settings.load()
        settings.model = str(chosen.path)
        settings.mmproj = str(chosen.mmproj) if chosen.mmproj else ""
        settings.save()
        self.app.forget_judge()
        server = use_settings(settings)
        self.busy = True  # 立て直している間は聞かない
        self.model_note.config(text=f"{chosen.name} を立ち上げています…", fg=WARN)
        from r10.judge.server import profile_for

        profile = profile_for(chosen.path)
        if profile.note:
            # 大きなモデル（Qwen3.8-Flash-Next など）は立ち上げに数分かかり、耳も無い
            self.write(f"{chosen.name} に切り替えます。{profile.note}。"
                       f"立ち上げに数分かかることがあります（最大 "
                       f"{int(profile.start_timeout // 60)} 分待ちます）…")
        else:
            self.write(f"{chosen.name} に切り替えます。立ち上げに 10〜20 秒かかります…")
        threading.Thread(target=self._switch_worker, args=(server, chosen),
                         daemon=True).start()

    def _switch_worker(self, server, chosen) -> None:
        from r10.judge.backend import JudgeUnavailable

        try:
            server.ensure()
        except JudgeUnavailable as exc:
            message = str(exc)  # except を抜けると exc は消える
            self.after(0, lambda: (setattr(self, "busy", False), self.write(message),
                                   self.refresh()))
            return
        using = server.using()
        note = f"いま動いているのは {using} です。"
        if chosen.name not in using:
            note += ("\n\n⚠ 頼んだモデルと違います。同じ場所"
                     f"（{server.settings.url}）で、llama-server ではない"
                     "もの（LM Studio など）が動いているようです。"
                     "r10 からは止めません。そちらを止めてからもう一度。")
        else:
            # 目（mmproj）はあっても耳が無いモデルがある（gemma-4-26B-A4B は
            # 画像だけ）。声を添えた瞬間に 500 で落ちる前に、ここで言う。
            detail = server.client().available()[1]
            if "audio" not in detail:
                note += ("\n\n⚠ このモデルは耳（音声）を持っていません。"
                         "声を添えると答えられません。常駐の声の依頼にも使えません。")
        # **窓に触るのは本体側だけ。** ここ（別スレッド）で after を呼ぶと
        # 落ちることがあり、そのあとの「いま動いているのは…」が出なかった。
        self.after(0, lambda: self._switched(note))

    def _switched(self, note: str) -> None:
        self.busy = False
        self.write(note)
        self.app.judging()  # 常駐も新しいモデルで使う
        self.refresh()

    # -- 添える -------------------------------------------------------------

    def talk_start(self) -> None:
        if self.app.start_listening():
            self.talk.config(text="聞いています…", fg=BAD)

    def talk_stop(self) -> None:
        self.talk.config(text="押しながら話す", fg=INK)
        wav = self.app.stop_listening()
        if wav:
            self.wav = wav
            self.heard.config(text="モデルが聞き取った言葉: 起こしています…", fg=SUB)
            threading.Thread(target=self._transcribe, args=(wav,),
                             daemon=True).start()
        self._show_media()

    def _transcribe(self, wav: bytes) -> None:
        """いま添えた声を、手元の SLM に文字に起こさせて見せる。

        「答えは返ってくるが、声が届いているのか分からない」（利用者）への
        答え。選ばせた結果が外れたとき、**聞き違えたのか、聞こえたうえで
        選び違えたのか**をここで分ける。
        """
        from r10.judge.hearing import transcribe

        try:
            judge = self.app.judging()
            said = transcribe(judge, wav) if judge is not None else ""
            text = (f"モデルが聞き取った言葉: 「{said}」" if said else
                    "モデルが聞き取った言葉: （起こせませんでした。"
                    "声が小さいか、届いていません）")
        except Exception as exc:
            text = f"モデルが聞き取った言葉: 聞けませんでした（{type(exc).__name__}: {exc}）"
        if wav is self.wav:
            self.after(0, lambda: self.heard.config(text=text, fg=INK))

    def play(self) -> None:
        """モデルに渡す声を、そのまま鳴らす。"""
        if not self.wav:
            return
        try:
            import winsound

            winsound.PlaySound(self.wav, winsound.SND_MEMORY | winsound.SND_ASYNC)
        except Exception as exc:
            messagebox.showinfo("鳴らせません", f"{type(exc).__name__}: {exc}",
                                parent=self)

    def shoot(self) -> None:
        self.png = self.app.look()
        self._show_media()

    def open_image(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="画像を選ぶ",
            filetypes=[("画像", "*.png *.jpg *.jpeg *.bmp"), ("すべて", "*.*")])
        if not path:
            return
        from PIL import Image

        from r10.judge.marks import to_png

        with Image.open(path) as opened:
            self.png = to_png(opened.convert("RGB"))
        self._show_media()

    def clear_media(self) -> None:
        self.wav = self.png = None
        self.heard.config(text="")
        self._show_media()

    def _show_media(self) -> None:
        from r10.judge.hearing import level_of

        bits = []
        warn = False
        if self.wav:
            mic = getattr(self.app, "mic", None)
            level = level_of(self.wav, source_bits=getattr(
                getattr(mic, "backend", None), "bits", 0))
            bits.append(f"声 {level.describe()}")
            if level.bits and level.bits < 16:
                bits.append("⚠ 8bit で録れています。小さい声だとモデルに届きません"
                            "（pip install sounddevice で 16bit になります）")
                warn = True
            warn = warn or level.quiet
        if self.png:
            bits.append(f"画像 {len(self.png) // 1024} KB")
        self.attached.config(text="\n".join(bits) or "（何も添えていません）",
                             fg=(BAD if warn else GOOD) if bits else SUB)

    # -- 聞く ---------------------------------------------------------------

    def _judge(self):
        """いまの相手で判定器を 1 つ作る。"""
        from r10.judge import Judge
        from r10.judge.jev import Jev

        if self.who.get() == JEV:
            backend = Jev(model=self.model.get() or "jev-latest")
            usable, detail = backend.available()
            if not usable:
                raise RuntimeError(
                    f"{detail}\n\n  コマンドプロンプトでこれを打ってから、"
                    "r10 を開き直してください:\n"
                    '    setx TYPESAFE_API_KEY "＜あなたのキー＞"')
            return Judge(backend, passes=1, margin=self._margin(),
                         calibrate=False)
        judge = self.app.judging()
        if judge is None:
            raise RuntimeError("手元の判定器を起こせませんでした")
        return Judge(judge.backend, passes=self._passes(), margin=self._margin(),
                     calibrate=self.calibrate.get())

    def _running(self) -> str:
        """いま動いている判定器のモデルのファイル名。動いていなければ空。"""
        from r10.judge import shared_server

        try:
            return shared_server().using()
        except Exception:  # noqa: BLE001 - 表示のためだけ
            return ""

    def _passes(self) -> int:
        try:
            return max(1, int(self.passes.get()))
        except ValueError:
            return 2

    def _margin(self) -> float:
        try:
            return float(self.margin.get())
        except ValueError:
            return 0.7

    def ask(self) -> None:
        question = self.question.get().strip()
        options = [line.strip() for line in
                   self.choices.get("1.0", "end").splitlines() if line.strip()]
        if self.how.get() == SPOT:
            self._spot(question)
            return
        if self.how.get() == TALK:
            self._talk(question, options)
            return
        if not question and self.wav:
            question = VOICE_QUESTION
        if not question:
            messagebox.showinfo("質問がありません",
                                "決めたいことを書くか、声を添えてください",
                                parent=self)
            return
        if len(options) < 2:
            messagebox.showinfo("選択肢が足りません",
                                "1 行に 1 つ、2 個以上書いてください", parent=self)
            return
        if len(options) > MAX_CHOICES:
            messagebox.showinfo("選択肢が多すぎます",
                                f"{MAX_CHOICES} 個までにしてください", parent=self)
            return
        if self.busy:
            return
        self.busy = True
        self.write("聞いています…")
        threading.Thread(target=self._ask_worker,
                         args=(question, options,
                               self.state.get("1.0", "end").strip()),
                         daemon=True).start()

    def _spot(self, target: str) -> None:
        """押すものを探させる。画像が無ければ、いまの画面を撮る。"""
        if self.who.get() == JEV:
            messagebox.showinfo("Jev は画像を見られません",
                                "場所を探すには目が要ります。相手を手元の SLM に"
                                "してください。", parent=self)
            return
        if not target:
            messagebox.showinfo("押すものがありません",
                                "質問の欄に、押すものを書いてください"
                                "（例:「保存」ボタン）", parent=self)
            return
        if self.busy:
            return
        self.busy = True
        self.write("探しています…（1 段 0.3〜0.5 秒、5〜6 段）")
        threading.Thread(target=self._spot_worker, args=(target,), daemon=True).start()

    def _spot_worker(self, target: str) -> None:
        import io
        import time

        from PIL import Image

        from r10.judge.locate import NAMES, draw_path, locate, snap

        try:
            judge = self._judge()
            if self.png:
                image, origin = Image.open(io.BytesIO(self.png)).convert("RGB"), (0, 0)
            else:
                frame = self.app._on_main(self.app._grab_frame)
                image, origin = frame.image, frame.origin
            started = time.monotonic()
            found = locate(judge, image, target, origin=origin)
            searched = int((time.monotonic() - started) * 1000)
            try:
                from r10 import ocr as ocr_module

                engine = ocr_module.select("windows")
            except Exception:  # noqa: BLE001 - OCR が無ければ判定器だけ
                engine = None
            found = snap(found, image, target, engine, origin=origin)
            picture = draw_path(image, found, origin)
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            self.after(0, lambda: self._done(text))
            return
        lines = [f"押すもの: {target}", "", found.describe(), "",
                 f"判定器 {searched} ms　{len(found.steps)} 段"
                 + ("　（OCR で文字を確かめました）" if found.snapped else ""), "",
                 "段ごとの点数（大きいほうが選ばれる）:"]
        for depth, step in enumerate(found.steps, start=1):
            chose = NAMES[step.chose] if step.chose >= 0 else "どこにも無い"
            lines.append(f"  {depth} 段目 → {chose}　差 {step.margin:.2f}　"
                         f"区画 {step.region.w}×{step.region.h}px")
            for name, value in sorted(step.scores.items(), key=lambda kv: -kv[1])[:4]:
                lines.append(f"      {value:+7.2f}  {name}")
        text = "\n".join(lines)
        self.after(0, lambda: (self._done(text), self._show_picture(picture)))

    def _show_picture(self, picture) -> None:
        """探した道筋の絵を別の窓で見せる。"""
        try:
            from PIL import ImageTk
        except Exception:  # noqa: BLE001
            return
        window = tk.Toplevel(self)
        window.title("探した場所")
        shown = picture.copy()
        shown.thumbnail((1100, 700))
        window._photo = ImageTk.PhotoImage(shown)  # 窓が生きている間だけ持つ
        tk.Label(window, image=window._photo).pack()

    def _talk(self, question: str, options: list[str]) -> None:
        """文章で答えさせる。選択肢は無くてよい。"""
        if self.who.get() == JEV:
            messagebox.showinfo(
                "Jev は文章を書きません",
                "Jev は選ぶだけのモデルです。文章で答えさせるなら、"
                "相手を手元の SLM にしてください。", parent=self)
            return
        if not question and not (self.wav or self.png):
            messagebox.showinfo("質問がありません",
                                "聞きたいことを書くか、声や画像を添えてください",
                                parent=self)
            return
        if self.busy:
            return
        try:
            limit = max(16, int(self.limit.get()))
        except ValueError:
            limit = TALK_LIMIT
        text = talk_prompt(question, options, self.state.get("1.0", "end").strip(),
                           voiced=bool(self.wav))
        self.busy = True
        self.write("書かせています…")
        threading.Thread(target=self._talk_worker, args=(text, limit),
                         daemon=True).start()

    def _talk_worker(self, text: str, limit: int) -> None:
        import time

        try:
            judge = self._judge()
            started = time.monotonic()
            said = judge.write(text, images=[self.png] if self.png else (),
                               audio=[self.wav] if self.wav else (), limit=limit)
            took = int((time.monotonic() - started) * 1000)
            model = judge.describe() if hasattr(judge, "describe") else ""
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self.after(0, lambda: self._done(message))
            return
        sent = [bit for bit, have in (("声", self.wav), ("画像", self.png)) if have]
        out = (f"文章での答え:\n\n{said or '（何も書きませんでした）'}\n\n"
               f"{took} ms　{model}　上限 {limit} トークン"
               + (f"　添えたもの: {'、'.join(sent)}" if sent else "")
               + "\n\n── 渡した文 ──\n" + text)
        self.after(0, lambda: self._done(out))

    def _ask_worker(self, question: str, options: list[str], state: str) -> None:
        from r10.judge.prompt import Context

        try:
            judge = self._judge()
            context = Context(note=state) if state else None
            decision = judge.choose(
                question, options, context=context,
                images=[self.png] if self.png else (),
                audio=[self.wav] if self.wav else (), kind="実験室")
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            self.after(0, lambda: self._done(text))
            return
        self.after(0, lambda: self._done(_render(decision, judge)))

    def _done(self, text: str) -> None:
        self.busy = False
        self.write(text)
        self.refresh()

    # -- 届いているか -------------------------------------------------------

    def check_senses(self) -> None:
        if self.busy:
            return
        if self.who.get() == JEV:
            self.write("Jev は画像も音声も受け取れません"
                       "（公式に images / audio / video は未対応）。\n"
                       "確かめるのは手元の SLM のほうです。")
            return
        self.busy = True
        self.write("数字を見せて、品物を読み上げて、当てさせています…\n"
                   "（3 回ずつ・20 秒ほど）")
        threading.Thread(target=self._senses_worker, daemon=True).start()

    def _senses_worker(self) -> None:
        from r10.judge.selftest import check_all, report

        try:
            judge = self._judge()
            results = check_all(judge, rounds=3)
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            self.after(0, lambda: self._done(text))
            return
        head = ("目と耳が本当に届いているか\n"
                "——/props が true と言っていても、渡した絵が着いているとは"
                "限らない。当てさせて確かめる。\n\n")
        self.after(0, lambda: self._done(head + report(results)))


def talk_prompt(question: str, options: list[str], state: str, *,
                voiced: bool = False) -> str:
    """文章で答えさせるときの文。**足すのは人が書いたものだけ。**"""
    lines: list[str] = []
    if state:
        lines += ["［状況］", state, ""]
    lines.append(question or (VOICE_TALK if voiced else "添えたものについて説明してください。"))
    if options:
        lines += ["", "［選ぶなら、この中から］"] + [f"- {option}" for option in options]
    return "\n".join(lines)


def _render(decision, judge) -> str:
    lines = []
    if decision.ask:
        lines.append(f"決められませんでした: {decision.reason}")
        if decision.question:
            lines.append(f"人に聞くなら: {decision.question}")
    else:
        lines.append(f"選んだのは:  {decision.choice}")
        lines.append(f"理由:        {decision.reason}")
    lines += ["",
              f"差 {decision.margin:.2f}　{decision.latency_ms} ms　"
              f"並べ替え {decision.passes} 回　{decision.model}",
              "", "選択肢と点数（大きいほうが選ばれる）:"]
    for name, value in decision.scores.items():
        lines.append(f"   {value:+8.3f}  {name}")
    backend = getattr(judge, "backend", None)
    confidence = getattr(backend, "last_confidence", None)
    if confidence is not None:
        lines += ["", f"Jev の自信度: {confidence}"]
    usage = getattr(backend, "last_usage", None)
    if usage:
        lines.append(f"使ったトークン: {usage}")
    return "\n".join(lines)
