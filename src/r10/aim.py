"""押す場所の手伝い — 毎日の投稿で、手元のモデルに押す場所を言わせる（D-095）。

投稿の実行要素（``elements/x``・``elements/note``）は、押す場所を**文字読み取り**
（``click:``）と**絵の照合**（``image:``）で決めている。モデルは使っていない。
2026-12-23、利用者の指示で、そこに手元のモデル（Inkling 2 Mini）を入れる。

投稿で違う所を押すと、そのまま世に出る。だから、モデルの言ったことを**いまのやり方で
確かめてから**押す。使い方は 2 つ。

``record``  記録だけ。押すのは今までどおり。押した画面と押した場所を 1 枚ずつ残す。
            モデルは起こさないので、投稿は遅くならず、GPU も使わない。たまった画面は
            「実際の投稿」の問題になり、どのモデルでも同じ物差しで測れる
            （``python -m r10.cli clickbench run --set posted --loadset …``）
``lead``    モデルが先に指す。モデルの指した点が、いまのやり方で見つけた四角の中なら、
            **モデルの点を押す**。外なら、いまのやり方の点を押して「食い違い」と残す。
            いまのやり方で見つからないときは、モデルの点を確かめさせて（赤い丸の 2 択）
            押す。ただし、人の確認（``confirm:``）より後ろの手——公開・投稿——では、
            文字か絵で確かめられない所は押さずに止まる（今までと同じ）

**手伝いが失敗しても投稿は止めない。** モデルが立ち上がらない・答えない・GPU が空いて
いないときは、その回は手伝い無しで、今までどおり押す。

設定は PC ごとに ``%LOCALAPPDATA%/r10/click_model.json``。

    python -m r10.cli clickmodel                     # いまの設定と、これまでの数字
    python -m r10.cli clickmodel record              # 記録だけ
    python -m r10.cli clickmodel lead --loadset inkling2-mini
    python -m r10.cli clickmodel off
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

OFF, RECORD, LEAD = "off", "record", "lead"
MODES = (OFF, RECORD, LEAD)
# 手伝う実行要素（name: の先頭）。ほかの業務の手順は変えない
ELEMENTS = ("x.", "note.")
# 専用のポート。ペットの頭（8089）・耳（8092）・測定（8098）と分ける
URL = "http://127.0.0.1:8095"
# 1 回の問いと、立ち上げを待つ秒。投稿の途中なので、測定（180 秒・900 秒）より早く諦める
PATIENCE = 60.0
START_PATIENCE = 180.0
# この環境変数があれば、設定より先に見る（off で、その場だけ止める。テストもこれで止める）
ENV_MODE = "R10_CLICK_MODEL"
# モデルの点が、いまのやり方の四角からこれ（px）まで外でも、中とみなす
SLACK = 6
# ためておく画面の数。月に 100 か所ほど押すので、これで足りる
KEEP = 200


def settings_path() -> Path:
    from r10.judge.server import settings_path as judge_settings

    return judge_settings().with_name("click_model.json")


@dataclass(frozen=True)
class AimSettings:
    mode: str = OFF
    loadset: str = "inkling2-mini"
    elements: tuple[str, ...] = ELEMENTS

    @classmethod
    def load(cls, path: Path | None = None) -> "AimSettings":
        """読めない・知らない書き方なら、手伝い無し（今までどおり）。"""
        try:
            raw = json.loads((path or settings_path()).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        mode = os.environ.get(ENV_MODE) or str(raw.get("mode", OFF))
        elements = raw.get("elements")
        return cls(mode if mode in MODES else OFF, str(raw.get("loadset") or cls.loadset),
                   tuple(str(e) for e in elements) if isinstance(elements, list) and elements
                   else ELEMENTS)

    def save(self, path: Path | None = None) -> Path:
        path = path or settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mode": self.mode, "loadset": self.loadset,
                                    "elements": list(self.elements)},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def covers(self, element: str) -> bool:
        return self.mode != OFF and element.startswith(self.elements)


# ---------------------------------------------------------------------------
# 何を押すかの言葉
# ---------------------------------------------------------------------------


def wording(verb: str, argument: Any, say: str = "") -> str:
    """手順から、モデルに渡す「押すもの」の言葉を作る。

    ``click: 公開に進む``（say: 公開の設定に進む…）→「公開に進む」と書いてあるボタンか欄
    ``click: 記事タイトル``（say: 題名の欄を押す）→ 題名の欄（「記事タイトル」と書いてある所）
    ``image: note-header-icon``（say: 題名の上の「見出し画像」のアイコン（…）を押す）
                                            → 題名の上の「見出し画像」のアイコン
    """
    plain = re.sub(r"（[^（）]*）", "", say or "").strip()  # 但し書きは落とす
    named = plain.split("を押す")[0].strip() if "を押す" in plain else ""
    if verb == "click":
        text = str(argument.get("text") if isinstance(argument, dict) else argument or "").strip()
        if named and _bare(text) in _bare(named):
            return named
        return f"{named}（「{text}」と書いてある所）" if named else \
            f"「{text}」と書いてあるボタンか欄"
    if named:
        return named
    name = argument.get("name") if isinstance(argument, dict) else argument
    return plain or str(name or "")


def _bare(text: str) -> str:
    return re.sub(r"[\s「」『』]", "", text)


# ---------------------------------------------------------------------------
# 手伝い
# ---------------------------------------------------------------------------


@dataclass
class Guess:
    """モデルの答え。点は画面の座標。"""

    point: tuple[int, int] | None
    sec: float
    want: str
    error: str = ""


@dataclass
class _Kept:
    """押した 1 か所。投稿が最後まで通ったら、正解として残す。"""

    image: Any
    target: dict[str, Any]
    element: str


@dataclass
class Aim:
    """1 つの実行要素を走らせるあいだの手伝い。:class:`r10.engine.Runner` が呼ぶ。"""

    settings: AimSettings
    element: str
    root: Path  # runs/ のある作業場所
    log: Callable[[str], None] = lambda _m: None
    brain: Any = None  # 渡さなければ、lead のときに自分で用意する
    pointer: Any = None
    records: list[dict[str, Any]] = field(default_factory=list)
    kept: list[_Kept] = field(default_factory=list)
    gave_up: str = ""
    # 人の確認を通った（か、確認の手がもう無い）。ここから先は取り消せない手がある
    confirmed: bool = True

    @property
    def leads(self) -> bool:
        return self.settings.mode == LEAD and not self.gave_up

    # -- 始める ---------------------------------------------------------------

    def warm(self) -> None:
        """モデルを先に読み込んでおく（画面を開いてから待たせない）。"""
        if not self.leads:
            return
        clock = time.perf_counter()
        try:
            if self.pointer is None:
                self._open()
            from PIL import Image

            from r10.judge.backend import Ask
            from r10.loop.pointer import png_of

            # where() は聞けなかったことを「見つからない」にするので、ここでは直に聞く
            blank = png_of(Image.new("RGB", (1920, 1080), "white"), self.pointer.shown)
            self.pointer.brain.backend.say(Ask("この画像は何色ですか。", (blank,)), limit=8)
            self.log(f"aim    押す場所の手伝い（{self.settings.loadset}）を用意しました"
                     f"（{time.perf_counter() - clock:.0f} 秒）")
        except Exception as exc:  # noqa: BLE001 - 手伝いが起きなくても投稿はする
            self._give_up(exc)

    def _open(self) -> None:
        from r10.judge.lifecycle import OnDemandLlama
        from r10.loadsets import find
        from r10.loop.brain import Brain

        loadset = find(self.settings.loadset, self.root)
        if loadset is None:
            raise RuntimeError(f"ロードセット「{self.settings.loadset}」がありません")
        if self.brain is None:
            model = loadset.resolve()
            if model is None:
                raise RuntimeError(f"「{loadset.name}」のモデルがこの PC に見つかりません")
            free = free_vram()
            if loadset.vram_mib and free is not None and free < loadset.vram_mib:
                raise RuntimeError(f"GPU の空きが足りません（{free} MiB。{loadset.vram_mib} MiB 要る）")
            server = replace(loadset, request_timeout=PATIENCE).server(model, URL)
            # 使う間だけ起こし、投稿が終わったら必ず落とす（job_scope の終わり。GPU を
            # 絵を描く仕事などに返す）。ほかの人の llama-server は止めない（D-092）
            self.brain = Brain(OnDemandLlama(server, timeout=START_PATIENCE))
        self.pointer = loadset.pointer(self.brain)
        self.pointer.check = False  # 確かめは、いまのやり方の四角でする

    def _give_up(self, why: Any) -> None:
        self.gave_up = (str(why).strip().splitlines() or ["理由は分かりません"])[0][:200]
        self.log(f"aim    この回は手伝い無しで、今までどおり押します: {self.gave_up}")

    # -- 1 か所ごと -----------------------------------------------------------

    def ask(self, step, frame: Callable[[], Any]) -> Guess | None:
        """押す前に、モデルに場所を言わせる。手伝わない回・答えられないときは None。"""
        if not self.leads or self.pointer is None:
            return None
        want = wording(step.verb, step.argument, step.say)
        clock = time.perf_counter()
        try:
            shot = frame()
            spot = self.pointer.find(shot.image, want, origin=shot.origin)
        except Exception as exc:  # noqa: BLE001
            self._give_up(exc)
            return Guess(None, time.perf_counter() - clock, want, self.gave_up)
        return Guess(spot.point if spot else None, time.perf_counter() - clock, want)

    def settle(self, step, box: Sequence[int], today: tuple[int, int], guess: Guess | None,
               frame: Callable[[], Any]) -> tuple[int, int]:
        """いまのやり方で見つかった（``box``・``today``）。押す点を決める。"""
        box = button_around(step.verb, box)
        agree = guess is not None and _inside(guess.point, box, SLACK)
        point = guess.point if agree else today
        self._note(step, guess, today=today, box=box, pressed="モデル" if agree else "今まで")
        self._keep(step, box, frame)
        return point

    def rescue(self, step, guess: Guess | None, frame: Callable[[], Any]) -> tuple[int, int] | None:
        """いまのやり方で見つからなかった。モデルの点を押してよければ返す。"""
        if guess is None or guess.point is None:
            return None
        if self.confirmed:
            self.log("aim    人の確認より後ろの手なので、文字か絵で確かめられない所は押しません")
            self._note(step, guess, pressed="押さない")
            return None
        sure = None
        try:
            shot = frame()
            sure = self.pointer.confirm(shot.image, guess.point, guess.want, origin=shot.origin)
        except Exception as exc:  # noqa: BLE001
            self._give_up(exc)
        good = sure is not None and sure > 0
        self._note(step, guess, sure=sure, pressed="モデルだけ" if good else "押さない")
        return guess.point if good else None

    def _note(self, step, guess: Guess | None, *, today=None, box=None, sure=None,
              pressed: str = "") -> None:
        if guess is None:
            return
        same = today is not None and pressed == "モデル"
        self.records.append({
            "at": datetime.now().isoformat(timespec="seconds"), "loadset": self.settings.loadset,
            "element": self.element, "step": step.index, "verb": step.verb, "want": guess.want,
            "model": list(guess.point) if guess.point else None,
            "today": list(today) if today else None, "box": list(box) if box else None,
            "same": same if today is not None else None, "sec": round(guess.sec, 2),
            "sure": None if sure is None else round(sure, 2), "pressed": pressed,
            "error": guess.error})
        where = f"({guess.point[0]}, {guess.point[1]})" if guess.point else "言えなかった"
        self.log(f"aim    「{guess.want}」 モデル {where}・{guess.sec:.1f} 秒 → {pressed}の点"
                 + ("" if same or today is None else f" {tuple(today)}（食い違い）"))

    def _keep(self, step, box: Sequence[int], frame: Callable[[], Any]) -> None:
        """押した画面と押した四角を、手元に持っておく（残すのは最後まで通ってから）。"""
        try:
            shot = frame()
            if shot.image is None:
                return
            ox, oy = shot.origin
            argument = step.argument
            text = "" if step.verb != "click" else str(
                argument.get("text") if isinstance(argument, dict) else argument)
            target = {"id": f"{step.verb}{step.index}",
                      "say": wording(step.verb, argument, step.say),
                      "kind": "文字" if text else "アイコン", "flags": [],
                      "box": [int(box[0] - ox), int(box[1] - oy), int(box[2] - ox),
                              int(box[3] - oy)], "text": text}
            if isinstance(argument, dict) and argument.get("occurrence"):
                target["occurrence"] = argument["occurrence"]
            self.kept.append(_Kept(shot.image.convert("RGB"), target, self.element))
        except Exception as exc:  # noqa: BLE001 - 残せなくても投稿は続ける
            self.log(f"aim    押した画面を残せませんでした: {exc}")

    # -- 終わる ---------------------------------------------------------------

    def finish(self, ok: bool) -> None:
        """比べた記録を書き、最後まで通った回だけ、押した画面を問題として残す。

        途中で止まった回の「押した場所」は、正しかったか分からないので残さない。
        """
        try:
            if self.records:
                path = records_path(self.root)
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as sink:
                    for record in self.records:
                        sink.write(json.dumps({**record, "run_ok": ok}, ensure_ascii=False) + "\n")
            if ok and self.kept:
                keep_screens(posted_folder(self.root), self.kept)
        except Exception as exc:  # noqa: BLE001
            self.log(f"aim    記録を書けませんでした: {exc}")
        self.records, self.kept = [], []


def button_around(verb: str, box: Sequence[int]) -> tuple[int, int, int, int]:
    """文字の四角を、ボタンの縁のあたりまで広げる（横は文字 1 つ分、縦はその半分）。

    OCR の四角は文字の所だけで、ボタンより小さい。そのまま比べると、ボタンの端を正しく
    指しても外れになる。隣のボタンに届かない幅にとどめる（note の「下書き保存」と
    「公開に進む」は、文字と文字の間が文字 2 つ分より広い）。絵の四角は撮ったとおり。
    """
    x1, y1, x2, y2 = (int(v) for v in box)
    if verb != "click":
        return x1, y1, x2, y2
    height = y2 - y1
    return x1 - height, y1 - height // 2, x2 + height, y2 + height // 2


def _inside(point, box: Sequence[int], slack: int) -> bool:
    return point is not None and box[0] - slack <= point[0] <= box[2] + slack \
        and box[1] - slack <= point[1] <= box[3] + slack


def free_vram() -> int | None:
    """GPU の空き（MiB）。分からなければ None（あるものとして試す）。"""
    try:
        done = subprocess.run(["nvidia-smi", "--query-gpu=memory.free",
                               "--format=csv,noheader,nounits"], capture_output=True, text=True,
                              timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return int(done.stdout.split()[0])
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 残す・数える
# ---------------------------------------------------------------------------


def posted_folder(root: Path) -> Path:
    return Path(root) / "runs" / "clickbench" / "posted"


def records_path(root: Path) -> Path:
    return Path(root) / "runs" / "clickmodel" / "records.jsonl"


def keep_screens(folder: Path, kept: Sequence[_Kept]) -> int:
    """クリック性能テストの問題（set.json）に足す。:data:`KEEP` 枚たまったら、もう足さない。"""
    path = folder / "set.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {"version": "posted", "pages": {}}
    folder.mkdir(parents=True, exist_ok=True)
    stamp, added = datetime.now().strftime("%Y%m%d-%H%M%S"), 0
    for item in kept:
        if len(data["pages"]) >= KEEP:
            break
        name = f"{stamp}_{item.target['id']}"
        item.image.save(folder / f"{name}.png")
        data["pages"][name] = {"image": f"{name}.png", "scale": 1.0, "element": item.element,
                               "targets": [item.target]}
        added += 1
    whole = path.with_suffix(".tmp")
    whole.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    whole.replace(path)
    return added


def tally(root: Path) -> dict[str, dict[str, Any]]:
    """本番の投稿での数字。モデルごとに、いまのやり方と同じ所を指した割合と、秒。"""
    out: dict[str, dict[str, Any]] = {}
    try:
        lines = records_path(root).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        row = out.setdefault(record["loadset"], {"n": 0, "same": 0, "rescued": 0, "secs": []})
        if record.get("same") is not None:
            row["n"] += 1
            row["same"] += bool(record["same"])
        row["rescued"] += record.get("pressed") == "モデルだけ"
        row["secs"].append(record["sec"])
    for row in out.values():
        secs = row.pop("secs")
        row["sec"] = round(statistics.fmean(secs), 2) if secs else None
    return out
