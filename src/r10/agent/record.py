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

どちらも、**押したその画面で 1 か所に決まるときだけ**使う（D-066）。押した点
の文字が「0」で、同じ画面に「0」が 5 つあった録画は、走らせると 1 手目で
「どの 0 か決められない」で止まった。録った画面で決まらない名前は、走らせても
決まらない。文字で決まらなければ絵に、絵が何か所にも当たれば広く切り直し、
それでも決まらなければ「押す場所を書き直す」手順にして人に渡す。

できあがるスキルは**下書き**（``status: 下書き``）で生まれる。最後まで通ったら
「使える」になる。それまでは、頼まれて走らせる候補にしない（:mod:`r10.readiness`）。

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
# 絵が画面の何か所にも当たるとき、この倍率で切り直す（1 か所に決まるまで）。
CROP_SCALES = (1.0, 2.0, 3.0)
# これ以上間が空いたら、打った文字はひとまとまりではないとみなす。
GAP = 1.5
# 日本語入力（IME）で打ったところの置き場。録れないので、見直しで人が書く。
# 「ここは人が書く」印は r10.readiness に 1 か所（書きかけの見分けに使う）。
from r10.readiness import DRAFT, IME_TEXT, STATUS_KEY, UNNAMED_CLICK  # noqa: E402
# 押した場所を、あとで人に見せるための絵の大きさ（押した点を真ん中に）。
SHOT_W, SHOT_H = 480, 270
# 見直しの印。手順の dict に付けて、YAML に出す前に外す。
FLAG = "_flag"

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
    where: str = ""  # click のとき: "taskbar" ならタスクバーの上
    ime: bool = False  # key / text のとき: 日本語入力が入っていたか


@dataclass
class Draft:
    """録れたものを element.yaml にしたもの。絵も一緒に持つ。"""

    steps: list[dict[str, Any]] = field(default_factory=list)
    pictures: dict[str, bytes] = field(default_factory=dict)  # 部品名 → PNG
    unnamed: int = 0  # 文字で名前を付けられなかった数
    # 手順の番号（0 から）→ 押した瞬間の、押した場所のまわりの絵（赤丸つき）。
    # 止まったときに「録ったときはここを押していました」と見せるため（D-062）。
    shots: dict[int, bytes] = field(default_factory=dict)
    first_window: str = ""  # 録り始めて最初に前に出た窓（r10 以外）
    # 終わったとき画面に出る文字（見直しで人が書く）。書けば最後に待って確かめる。
    done: str = ""

    def clean_steps(self) -> list[dict[str, Any]]:
        """見直しの印（``_flag``）を外した手順。"""
        return [{k: v for k, v in step.items() if k != FLAG} for step in self.steps]

    def yaml(self, name: str, title: str, *, ocr: str = "windows") -> str:
        """element.yaml の下書き。**下書き（status: 下書き）で生まれる。**

        前は最後に「（ここに画面の文字を書いてください）」を読む手順を必ず
        足していた。見直しの窓にはそれを書く場所が無く、録ったスキルは
        どれも**最後の手順で必ず止まる**形のまま木に入った（D-066）。いまは
        見直しで「終わったとき出る文字」を書いたときだけ、それを待つ。
        """
        import yaml as pyyaml

        steps = self.clean_steps()
        done = self.done.strip()
        body: dict[str, Any] = {"name": name, "title": title, STATUS_KEY: DRAFT}
        if done:
            # 終わったしるしを待ち、それを「状態」として返す（値を返す Capability。
            # 書かなければ Action-only element として、最後まで通れば完了、D-070）。
            body["outputs"] = {"状態": None}
            steps += [{"say": "終わったことを確かめる", "wait": done},
                      {"say": "終わったしるしを読む",
                       "read": {"状態": {"text": done, "expect": [done]}}}]
        body["options"] = {"ocr": ocr}
        body["steps"] = steps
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

    def save_shots(self, folder: Path | str) -> list[Path]:
        """押した瞬間の絵を ``_rec/手順NN.png`` に置く（番号は 1 から、YAML の順）。

        ``_`` で始まるフォルダは木にも部品の一覧にも出ない。前の録画の絵は
        残すと番号がずれるので消してから置く。
        """
        import shutil

        where = Path(folder) / SHOTS
        if where.exists():
            shutil.rmtree(where, ignore_errors=True)
        written: list[Path] = []
        for index, png in sorted(self.shots.items()):
            where.mkdir(parents=True, exist_ok=True)
            path = where / shot_name(index + 1)
            path.write_bytes(png)
            written.append(path)
        return written


SHOTS = "_rec"


def shot_name(number: int) -> str:
    """手順の番号（1 から）の絵の名前。"""
    return f"手順{number:02d}.png"


def shot_of(file: Path | str, number: int) -> bytes | None:
    """``element.yaml`` の番号（1 から）の手順を録ったときの絵。無ければ None。"""
    path = Path(file).parent / SHOTS / shot_name(number)
    try:
        return path.read_bytes()
    except OSError:
        return None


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
        # 最後に切り取った絵の、真ん中から押した点までのずれ（_crop が書く）
        self._offset: tuple[int, int] = (0, 0)

    def add(self, moment: Moment) -> None:
        self.moments.append(moment)

    def draft(self) -> Draft:
        """録った出来事を手順にする。**人が見直す前の下書き**（D-062）。

        手順にしないもの:
            r10 自身の窓にいる間の操作・丸の上のクリック（D-058）
            タスクバーのクリック（窓の切り替えは、窓の手順として残る）
            同じ窓への切り替えの繰り返し
        まとめるもの:
            日本語入力（IME）で打った一続き → 「日本語を打つ」1 手（中身は人が書く）
            打ち間違いの backspace → 打った文字から消す（_merge）
        """
        out = Draft()
        parts = 0
        ours = False  # いま前にいるのが r10 の窓か
        last_window = ""
        in_ime = False
        for moment in _merge(self.moments):
            if moment.kind == "window":
                ours = self.own_window(moment.text)
                if ours or not moment.text or moment.text == last_window:
                    continue
                last_window = moment.text
                out.first_window = out.first_window or moment.text
                out.steps.append({"say": f"{moment.text} を前面に出す",
                                  "window": {"title": moment.text}})
                in_ime = False
                continue
            if ours:
                continue
            if moment.kind == "click" and (moment.where == "taskbar"
                                           or self.own_point(moment.x, moment.y)):
                continue
            if moment.ime and moment.kind in ("key", "text"):
                if not in_ime:
                    out.steps.append({"say": "日本語を打つ", "paste": IME_TEXT,
                                      FLAG: "ime"})
                    in_ime = True
                continue
            in_ime = False
            if moment.kind == "click":
                shot = self._shot(moment)
                name = self._name(moment)
                if name:
                    out.steps.append({"say": f"「{name}」を押す", "click": name})
                else:
                    parts += 1
                    stem = f"部品{parts}"
                    png = self._crop(moment)
                    if png is None:
                        parts -= 1
                        out.steps.append({
                            "say": f"({moment.x}, {moment.y}) を押す",
                            "confirm": UNNAMED_CLICK, FLAG: "unnamed"})
                        out.unnamed += 1
                    else:
                        out.pictures[stem] = png
                        dx, dy = self._offset
                        # 押した点が絵の真ん中なら名前だけ。ずれていれば offset（D-040）
                        image: Any = stem if (dx, dy) == (0, 0) else {
                            "name": stem, "offset": [dx, dy]}
                        out.steps.append({"say": f"{stem} を押す", "image": image,
                                          FLAG: "picture"})
                        out.unnamed += 1
                if shot is not None:
                    out.shots[len(out.steps) - 1] = shot
            elif moment.kind == "text" and moment.text:
                out.steps.append({"say": f"「{moment.text}」と打つ",
                                  "type": moment.text})
            elif moment.kind == "key" and moment.key:
                step = {"say": f"{moment.key} を押す", "key": moment.key}
                if moment.key.startswith("vk"):
                    step[FLAG] = "unknown_key"
                out.steps.append(step)
        return out

    def _shot(self, moment: Moment) -> bytes | None:
        """押した点のまわり（赤丸つき）。あとで「ここを押していました」と見せる。"""
        from PIL import ImageDraw

        from r10.judge.marks import to_png

        frame = moment.frame
        if frame is None or frame.image is None:
            return None
        ox, oy = frame.origin
        x, y = moment.x - ox, moment.y - oy
        left = min(max(0, x - SHOT_W // 2), max(0, frame.width - SHOT_W))
        top = min(max(0, y - SHOT_H // 2), max(0, frame.height - SHOT_H))
        crop = frame.image.crop((left, top, min(frame.width, left + SHOT_W),
                                 min(frame.height, top + SHOT_H))).convert("RGB")
        draw = ImageDraw.Draw(crop)
        cx, cy = x - left, y - top
        draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), outline="#e5484d", width=4)
        return to_png(crop, limit=0)

    # -- 押した場所に名前を付ける ------------------------------------------

    def _name(self, moment: Moment) -> str:
        """押した点の文字。**その画面で 1 か所に決まらなければ**空。

        近いものを探すのではなく、**点を含む箱**を先に見る。近さで選ぶと、
        空欄を押したときに隣のラベルの名前が付いてしまい、走らせると
        ラベルのほうを押す。

        見つけた文字は、走るときと同じ探し方（:func:`r10.matching.find`）で
        同じ画面から探し直し、**押した点の箱に 1 つで当たる**ときだけ名前に
        する。当たらない（ほかにもある・読み違いで別の箱に寄る）なら、
        走らせても押せない。
        """
        from r10.matching import find

        screen = self._screen(moment)
        if screen is None:
            return ""
        for box in screen.boxes:
            if box.x <= moment.x < box.x1 and box.y <= moment.y < box.y1:
                text = box.text.strip()
                if not text:
                    return ""
                again = find(screen, text)
                hit = again.box
                if (not again.ok or hit is None
                        or not (hit.x <= moment.x < hit.x1 and hit.y <= moment.y < hit.y1)):
                    return ""
                return text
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
        """押した点のまわりを切り取る。**その画面で 1 か所に決まる絵**だけ。

        模様が無い絵は画面じゅうと一致する（D-030）。同じアイコンが並んで
        いれば、その絵も何か所にも当たる。広く切り直して（まわりの文字や
        罫線を含めて）1 か所に決まればそれを使い、決まらなければ絵にしない
        （D-066）。
        """
        from r10 import template
        from r10.judge.marks import to_png

        frame = moment.frame
        if frame is None or frame.image is None:
            return None
        ox, oy = frame.origin
        x, y = moment.x - ox, moment.y - oy
        for scale in CROP_SCALES:
            half_w, half_h = int(CROP_W * scale) // 2, int(CROP_H * scale) // 2
            box = (max(0, x - half_w), max(0, y - half_h),
                   min(frame.width, x + half_w), min(frame.height, y + half_h))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                return None
            crop = frame.image.crop(box)
            if not template.has_detail(crop):
                continue  # 模様が無い。広げれば何か入るかもしれない
            try:
                found = template.find_image(frame.image, crop)
            except Exception:  # noqa: BLE001 - 照らせない環境では、決まるとみなさない
                return None
            # 1 つに決まっても、**切り取ったその場所**でなければ決まったとは
            # 言わない。同じ絵が絵の幅より近くに並ぶと、照合は 2 つを 1 つに
            # まとめて、もう一方の場所を返す。
            peak = found.peak
            if found.ok and peak is not None and abs(peak.box[0] - box[0]) <= 2 \
                    and abs(peak.box[1] - box[1]) <= 2:
                # 画面の端で切り取りが寄ると、押した点は絵の真ん中ではなくなる。
                # 走るときは絵の真ん中を押すので、その差を offset で持たせる。
                self._offset = (x - (box[0] + box[2]) // 2, y - (box[1] + box[3]) // 2)
                return to_png(crop, limit=0)
        return None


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
        if moment.kind == "text" and not moment.ime:
            if buffer and moment.at - last > GAP:
                flush()
            buffer.append(moment.text)
            last = moment.at
            continue
        if moment.kind == "key" and moment.key == "backspace" and buffer and not moment.ime:
            # 打ち間違いの直し。手順に残すと「backspace を押す」が 6 行並んだ。
            buffer.pop()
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
        title = ""
        ime, ime_checked = False, 0.0
        while self.running:
            # **窓の切り替えを録る。** 録っていなかったので、タスクバーで
            # ブラウザに切り替えた操作が「0 を押す」（アイコンの横の数字）に
            # なった（利用者の報告、D-062）。
            now_title = _foreground_title(win32gui)
            if now_title and now_title != title:
                title = now_title
                self.on_moment(Moment("window", time.monotonic(), text=title))
            if time.monotonic() - ime_checked > 0.25:
                ime, ime_checked = _ime_on(win32gui), time.monotonic()
            for code in self.BUTTONS:
                if self._went_down(win32api, down, code):
                    x, y = win32gui.GetCursorPos()
                    where = "taskbar" if _on_taskbar(win32gui, x, y) else ""
                    frame = self._capture() if self._capture and not where else None
                    self.on_moment(Moment("click", time.monotonic(), x, y,
                                          frame=frame, where=where))
            held = [name for code, name in self.MODIFIERS.items()
                    if win32api.GetAsyncKeyState(code) & 0x8000]
            for code in self.WATCHED:
                if self._went_down(win32api, down, code):
                    moment = self._key(win32api, code, held)
                    moment.ime = ime and not [m for m in held if m != "shift"]
                    self.on_moment(moment)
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
        plain = plain_char(code, shifted)
        if plain:
            # 英字と数字はそのまま決まる。ToAsciiEx が使えない pywin32 では
            # 「T」が「vk54」になり、手順が読めなかった（D-062）。
            return plain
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


def plain_char(code: int, shifted: bool) -> str:
    """英字（A〜Z）と数字（0〜9）の仮想キーを、その文字にする。ほかは空。"""
    if 0x41 <= code <= 0x5A:
        letter = chr(code)
        return letter if shifted else letter.lower()
    if 0x30 <= code <= 0x39 and not shifted:
        return chr(code)
    if 0x60 <= code <= 0x69:  # テンキー
        return chr(code - 0x60 + 0x30)
    return ""


def _foreground_title(win32gui) -> str:  # pragma: no cover - 実機
    try:
        return win32gui.GetWindowText(win32gui.GetForegroundWindow()).strip()
    except Exception:  # noqa: BLE001
        return ""


TASKBAR_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")


def _on_taskbar(win32gui, x: int, y: int) -> bool:  # pragma: no cover - 実機
    """その点がタスクバーの上か。"""
    try:
        hwnd = win32gui.WindowFromPoint((x, y))
        root = win32gui.GetAncestor(hwnd, 2)  # GA_ROOT
        return win32gui.GetClassName(root) in TASKBAR_CLASSES
    except Exception:  # noqa: BLE001
        return False


def _ime_on(win32gui) -> bool:  # pragma: no cover - 実機
    """前にいる窓で、日本語入力（かな）が入っているか。

    IME の窓に「開いているか」「かなか英数か」を聞く。IME で打つ文字は
    キーの上げ下げでは録れないので、入っている間の打鍵は「日本語を打つ」
    1 手にまとめ、中身は見直しで人に書いてもらう（D-062）。
    """
    import ctypes

    try:
        hwnd = win32gui.GetForegroundWindow()
        ime = ctypes.windll.imm32.ImmGetDefaultIMEWnd(hwnd)
        if not ime:
            return False
        send = ctypes.windll.user32.SendMessageW
        opened = send(ime, 0x0283, 0x0005, 0)  # WM_IME_CONTROL, IMC_GETOPENSTATUS
        if not opened:
            return False
        mode = send(ime, 0x0283, 0x0001, 0)  # IMC_GETCONVERSIONMODE
        return bool(mode & 0x0001)  # IME_CMODE_NATIVE（かな）
    except Exception:  # noqa: BLE001
        return False
