"""やってみせる — 人の操作を見て、そのまま手順にする。

新しいスキルの作り方 3 つのうちの 1 つ（:mod:`r10.agent.authoring`）。
押す場所が言葉で言いにくいとき——アイコンだけのボタン、罫線の中の空欄——は、
説明するより一度やってみせるほうが速い。

**押した瞬間の画面で名前を決める。** 押したあとに OCR をかけても、画面は
もう次に進んでいる。だから 1 クリックごとにその場で撮り、そこから押した
場所の名前を引く。

名前の引き方は 2 段。

1. 押した点に**文字があれば**その文字（``click: "日次計算"``）
2. 無ければ**その周りを切り取って絵にする**（``image: "部品1"``）

2 の絵は人が撮り直せる。r10 の画像照合はもともと人が撮った絵を前提にして
いるので、ここで作る絵もまったく同じ扱いになる（D-032）。

できあがるのは **element.yaml の下書き**で、そのまま木には入らない。提案
（:mod:`r10.agent.proposals`）になって、人が承認したときだけ入る（D-046）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

# 押した点から、この距離までの文字をその押しボタンの名前とみなす。
NEAR = 28
# 文字が無いときに切り取る絵の大きさ。狭すぎると模様が足りず、広すぎると
# 隣のボタンまで入る（template.has_detail が前者を弾く）。
CROP_W, CROP_H = 132, 56
# これ以上間が空いたら、打った文字はひとまとまりではないとみなす。
GAP = 1.5

SPECIAL = {
    "\t": "tab", "\n": "enter", "\r": "enter", "\x08": "backspace",
    "\x1b": "esc",
}


@dataclass
class Moment:
    """人がした 1 つのこと。**画面は押した瞬間のものを持ち歩く。**"""

    kind: str  # click / key / text / window
    at: float = 0.0
    x: int = 0
    y: int = 0
    key: str = ""  # key のとき: "ctrl+t" など
    text: str = ""  # text のとき: 打った文字 / window のとき: 題
    frame: Any = None  # click のとき: その瞬間の Frame


@dataclass
class Draft:
    """録れたものを element.yaml にしたもの。絵も一緒に持つ。"""

    steps: list[dict[str, Any]] = field(default_factory=list)
    pictures: dict[str, bytes] = field(default_factory=dict)  # 部品名 → PNG
    unnamed: int = 0  # 文字で名前を付けられなかった数

    def yaml(self, name: str, title: str, *, ocr: str = "windows") -> str:
        import yaml as pyyaml

        body = {
            "name": name,
            "title": title,
            "outputs": {"状態": None},
            "options": {"ocr": ocr},
            "steps": self.steps + [{
                "say": "終わったことを確かめる",
                "read": {"状態": {"text": "（ここに画面の文字を書いてください）",
                                  "expect": ["（候補を書いてください）"]}},
            }],
        }
        return pyyaml.safe_dump(body, allow_unicode=True, sort_keys=False)

    def save(self, folder: Path | str) -> list[Path]:
        """下書きの絵だけ先に置く。``element.yaml`` は提案として出す。"""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for stem, png in self.pictures.items():
            path = folder / f"{stem}.png"
            path.write_bytes(png)
            written.append(path)
        return written


class Recorder:
    """録った出来事を手順に変える。**画面の見方は r10 の目をそのまま使う。**

    OCR は :class:`r10.screen.Eyes` を借りる。録るときと走るときで見え方が
    違うと、録れた名前で押せない。
    """

    def __init__(self, eyes, *, near: int = NEAR,
                 own_window: Callable[[str], bool] | None = None,
                 own_point: Callable[[int, int], bool] | None = None):
        self.eyes = eyes
        self.near = near
        self.moments: list[Moment] = []
        # **r10 自身は録らない。** 録り始めた瞬間は管理画面が前にいるので
        # 「r10 を前面に出す」が入り、録り終わりに押した丸が「部品1 を押す」
        # になった（利用者の報告、D-058）。
        self.own_window = own_window or (lambda _title: False)
        self.own_point = own_point or (lambda _x, _y: False)

    def add(self, moment: Moment) -> None:
        self.moments.append(moment)

    def draft(self) -> Draft:
        out = Draft()
        parts = 0
        ours = False  # いま前にいるのが r10 の窓か
        for moment in _merge(self.moments):
            if moment.kind == "window":
                ours = self.own_window(moment.text)
                if ours:
                    continue
            elif ours or (moment.kind == "click" and self.own_point(moment.x, moment.y)):
                continue
            if moment.kind == "window" and moment.text:
                out.steps.append({"say": f"{moment.text} を前面に出す",
                                  "window": {"title": moment.text}})
            elif moment.kind == "click":
                name = self._name(moment)
                if name:
                    out.steps.append({"say": f"「{name}」を押す", "click": name})
                else:
                    parts += 1
                    stem = f"部品{parts}"
                    png = self._crop(moment)
                    if png is None:
                        out.steps.append({
                            "say": f"({moment.x}, {moment.y}) を押す",
                            "confirm": "ここを押していました。"
                                       "押す場所を書き直してください"})
                        out.unnamed += 1
                        continue
                    out.pictures[stem] = png
                    out.steps.append({"say": f"{stem} を押す", "image": stem})
                    out.unnamed += 1
            elif moment.kind == "text" and moment.text:
                out.steps.append({"say": f"「{moment.text}」と打つ",
                                  "type": moment.text})
            elif moment.kind == "key" and moment.key:
                out.steps.append({"say": f"{moment.key} を押す", "key": moment.key})
        return out

    # -- 押した場所に名前を付ける ------------------------------------------

    def _name(self, moment: Moment) -> str:
        """押した点の文字。無ければ空。

        近いものを探すのではなく、**点を含む箱**を先に見る。近さで選ぶと、
        空欄を押したときに隣のラベルの名前が付いてしまい、走らせると
        ラベルのほうを押す。
        """
        screen = self._screen(moment)
        if screen is None:
            return ""
        for box in screen.boxes:
            if box.x <= moment.x < box.x1 and box.y <= moment.y < box.y1:
                return box.text.strip()
        return ""

    def _screen(self, moment: Moment):
        from r10.types import Screen

        if moment.frame is None or moment.frame.image is None:
            return None
        boxes = self.eyes.ocr.read(moment.frame.image)
        dx, dy = moment.frame.origin
        if dx or dy:
            boxes = [b.shifted(dx, dy) for b in boxes]
        return Screen.of(boxes, width=moment.frame.width,
                         height=moment.frame.height)

    def _crop(self, moment: Moment) -> bytes | None:
        """押した点のまわりを切り取る。模様が無ければ絵にしない。"""
        from r10 import template
        from r10.judge.marks import to_png

        frame = moment.frame
        if frame is None or frame.image is None:
            return None
        ox, oy = frame.origin
        x, y = moment.x - ox, moment.y - oy
        box = (max(0, x - CROP_W // 2), max(0, y - CROP_H // 2),
               min(frame.width, x + CROP_W // 2), min(frame.height, y + CROP_H // 2))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            return None
        crop = frame.image.crop(box)
        if not template.has_detail(crop):
            # 模様の無い絵は画面じゅうと一致する。撮っても押せない（D-030）。
            return None
        return to_png(crop, limit=0)


def _merge(moments: Sequence[Moment]) -> list[Moment]:
    """続けて打った文字を 1 つにまとめる。

    1 文字ずつ ``type`` を並べると、手順が 40 行になって人が読めない。
    間が空いたところ、キー操作が挟まったところで切る。
    """
    out: list[Moment] = []
    buffer: list[str] = []
    last = 0.0

    def flush() -> None:
        if buffer:
            out.append(Moment("text", last, text="".join(buffer)))
            buffer.clear()

    for moment in moments:
        if moment.kind == "text":
            if buffer and moment.at - last > GAP:
                flush()
            buffer.append(moment.text)
            last = moment.at
            continue
        flush()
        out.append(moment)
    flush()
    return out


# ---------------------------------------------------------------------------
# 実機で見張る
# ---------------------------------------------------------------------------


class Watcher:
    """マウスとキーボードを、押された瞬間に拾う。

    Windows のフックは使わない。フックにはメッセージループが要り、r10 の
    Tk とスレッドの取り合いになる。**50 回/秒のポーリング**で足りることを
    確かめたので、その複雑さは持ち込まない（:mod:`r10.studio.overlay` と
    同じ判断）。
    """

    INTERVAL = 0.02
    BUTTONS = {0x01: "left", 0x02: "right"}
    MODIFIERS = {0x11: "ctrl", 0x10: "shift", 0x12: "alt"}
    NAMED = {0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x1B: "esc",
             0x2E: "delete", 0x24: "home", 0x23: "end",
             0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down"}
    # 見張るキー。F1..F12 と、文字になる並び。
    WATCHED = (tuple(NAMED) + (0x20,) + tuple(range(0x30, 0x3A))
               + tuple(range(0x41, 0x5B)) + tuple(range(0x60, 0x70))
               + tuple(range(0x70, 0x7C)) + tuple(range(0xBA, 0xC1))
               + tuple(range(0xDB, 0xE0)))

    def __init__(self, on_moment: Callable[[Moment], None],
                 capture: Callable[[], Any] | None = None):
        self.on_moment = on_moment
        self._capture = capture
        self.running = False
        self._thread = None

    def start(self) -> None:
        import threading

        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        self._thread = None

    def _loop(self) -> None:  # pragma: no cover - 実機
        import win32api
        import win32gui

        down: dict[int, bool] = {}
        while self.running:
            for code in self.BUTTONS:
                if self._went_down(win32api, down, code):
                    x, y = win32gui.GetCursorPos()
                    frame = self._capture() if self._capture else None
                    self.on_moment(Moment("click", time.monotonic(), x, y,
                                          frame=frame))
            held = [name for code, name in self.MODIFIERS.items()
                    if win32api.GetAsyncKeyState(code) & 0x8000]
            for code in self.WATCHED:
                if self._went_down(win32api, down, code):
                    self.on_moment(self._key(win32api, code, held))
            time.sleep(self.INTERVAL)

    @staticmethod
    def _went_down(win32api, down: dict[int, bool], code: int) -> bool:
        pressed = bool(win32api.GetAsyncKeyState(code) & 0x8000)
        was, down[code] = down.get(code, False), pressed
        return pressed and not was

    def _key(self, win32api, code: int, held: list[str]) -> Moment:  # pragma: no cover
        """1 つのキーを、打った文字か「キー操作」かに分ける。

        **日本語の入力（IME）はここを通らない。** 変換中の文字は
        WM_IME_CHAR で来るので、キーの上げ下げを見ているだけでは拾えない。
        録れるのは英数字とキー操作まで——日本語を打つ手順は、下書きのあとで
        人が ``type:`` を書き直すことになる（下書きはそのための足場）。
        """
        shifted = "shift" in held
        modifiers = [m for m in held if m != "shift"]
        if code in self.NAMED:
            name = self.NAMED[code]
        elif not modifiers:
            char = self._char(win32api, code, shifted)
            if char:
                return Moment("text", time.monotonic(), text=char)
            name = f"vk{code:02x}"
        else:
            char = self._char(win32api, code, False)
            name = char or f"vk{code:02x}"
        parts = modifiers + (["shift"] if shifted else []) + [name]
        return Moment("key", time.monotonic(), key="+".join(parts))

    @staticmethod
    def _char(win32api, code: int, shifted: bool) -> str:  # pragma: no cover
        state = [0] * 256
        if shifted:
            state[0x10] = 0x80
        try:
            got = win32api.ToAsciiEx(code, win32api.MapVirtualKey(code, 0),
                                     state, win32api.GetKeyboardLayout(0))
        except Exception:
            return ""
        if not got:
            return ""
        text = got[1] if isinstance(got, tuple) else got
        if isinstance(text, bytes):
            text = text.decode("mbcs", "ignore")
        return (text or "")[:1]
