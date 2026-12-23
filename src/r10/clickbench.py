"""クリック性能テスト — どのモデル・どの動かし方でも、同じ物差しで「押す力」を測る（D-073）。

押す場所を当てる力は r10 の芯になる。モデルが良ければ隠れてしまう弱さ
（小さなアイコン、どの行かの読み分け、紛らわしい隣のボタン、拡大表示）が、
いつか詰まる原因になる。だから、モデルを入れ替えても、読み込み方を工夫しても、
**一律の数字**が出る試験を持っておく。

測るのは 2 つ。

``指す力``          押すものを言葉で渡し（「『日次計算』ボタン」）、押す点が正解の四角に
                    入るか。r10 の本物の探し方（:class:`r10.loop.pointer.Pointer`）を、
                    ロードセットの設定のまま通す
``依頼から押す力``  依頼（「10/2 の詳細を開いて」）といまの画面から、次の一手を決めさせ、
                    その一手で押す点が正解の四角に入るか（決める＋探す）

画面は 2 組。

``標準``    ``bench/click/`` の画面（Chrome で 1920×1080 に描き、DOM から正解の四角を
            取った）。リポジトリに入っていて、どの PC でも同じ。**比べるのはこれ**
``実画面``  ``runs/clickbench/local/``。その PC の実際の画面と、人が付けた正解。
            私物を含むので追跡しない。あれば別の欄に出す

数えるもの: 当たり率（全体・画面ごと・種類ごと・難しさの印ごと・小さいもの）、惜しい
（四角の外 12px 以内）、ずれ（中央値・90%）、1 か所の秒（平均・90%）、確かめの効き目
（当たりに「はい」、外れに「いいえ」と言えたか）、依頼から押す力の当たり率と一手の種類。

    python -m r10.cli clickbench run --loadset qwen36-35b
    python -m r10.cli clickbench run --loadset qwen36-35b --quick
    python -m r10.cli clickbench report
    python -m r10.cli clickbench build          # 標準の画面を描き直す（中身を変えたとき）

ペットからは、通知領域の R10 のアイコンを右クリック →「クリック性能テスト」。
"""

from __future__ import annotations

import json
import os
import re
import socket
import statistics
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench" / "click"
RUNS = ROOT / "runs" / "clickbench"
LOCAL = RUNS / "local"
VERSION = "v1"
W, H = 1920, 1080
NEAR = 12  # 四角の外でも、これ（px）以内なら「惜しい」
SMALL = 24  # 短い辺がこれ（px）より小さければ「小さい」
STANDARD, REAL = "標準", "実画面"
# 毎日の投稿で押す場所（D-095）。標準とは問題も版も別にし、混ぜない（標準の版を上げると、
# 前に測ったモデルを全部測り直すことになる）。
#   投稿の画面  投稿で押す画面をまねて描いたもの。リポジトリに入っていて、どの PC でも同じ
#   実際の投稿  本番の投稿で押した画面。「押す場所の手伝い」（r10.aim）が 1 枚ずつためる。
#               正解は、そのとき押して投稿が最後まで通った場所。私物を含むので追跡しない
POSTING, POSTED = "投稿の画面", "実際の投稿"
POSTING_BENCH = BENCH / "posting"
POSTING_VERSION = "p1"
SETS = (STANDARD, REAL, POSTING, POSTED)


def _set_file(name: str) -> Path:
    """その組の問題（set.json）の場所。"""
    return {STANDARD: BENCH / VERSION, REAL: LOCAL, POSTING: POSTING_BENCH / POSTING_VERSION,
            POSTED: RUNS / "posted"}[name] / "set.json"


# ---------------------------------------------------------------------------
# 問題
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """指す力の 1 問。"""

    set: str
    page: str
    image: Path
    id: str
    say: str
    kind: str
    flags: tuple[str, ...]
    box: tuple[int, int, int, int]
    text: str = ""  # いまの投稿の手順が、文字読み取りで探す文字（絵で探すものは空）
    occurrence: int | None = None

    @property
    def key(self) -> str:
        return f"{self.page}/{self.id}"

    @property
    def small(self) -> bool:
        x1, y1, x2, y2 = self.box
        return min(x2 - x1, y2 - y1) < SMALL


@dataclass(frozen=True)
class Task:
    """依頼から押す力の 1 問。"""

    page: str
    image: Path
    say: str
    targets: tuple[str, ...]
    boxes: tuple[tuple[int, int, int, int], ...]

    @property
    def key(self) -> str:
        return f"{self.page}:{self.say}"


def inside(point: Sequence[float] | None, box: Sequence[int], margin: int = 0) -> bool:
    if not point:
        return False
    x, y = point
    x1, y1, x2, y2 = box
    return x1 - margin <= x <= x2 + margin and y1 - margin <= y <= y2 + margin


def distance(point: Sequence[float] | None, box: Sequence[int]) -> float | None:
    if not point:
        return None
    x1, y1, x2, y2 = box
    return round(((point[0] - (x1 + x2) / 2) ** 2 + (point[1] - (y1 + y2) / 2) ** 2) ** 0.5, 1)


def load(which: str = "all") -> tuple[list[Item], list[Task]]:
    """問題を読む。``which`` は 標準 / 実画面 / all（この 2 つ）/ 投稿の画面 / 実際の投稿。"""
    items: list[Item] = []
    tasks: list[Task] = []
    sets: list[tuple[str, Path]] = []
    if which in ("all", STANDARD, "standard"):
        sets.append((STANDARD, _set_file(STANDARD)))
    if which in ("all", REAL, "local"):
        sets.append((REAL, _set_file(REAL)))
    if which in (POSTING, POSTED):
        sets.append((which, _set_file(which)))
    for name, path in sets:
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        boxes: dict[tuple[str, str], tuple[int, int, int, int]] = {}
        for page, entry in data.get("pages", {}).items():
            image = path.parent / entry["image"]
            for target in entry["targets"]:
                box = tuple(int(v) for v in target["box"])
                boxes[(page, target["id"])] = box
                items.append(Item(name, page, image, target["id"], target["say"],
                                  target.get("kind", "文字"), tuple(target.get("flags", ())),
                                  box, str(target.get("text") or ""), target.get("occurrence")))
        for task in data.get("tasks", []):
            page = task["page"]
            entry = data["pages"][page]
            found = tuple(boxes[(page, t)] for t in task["targets"] if (page, t) in boxes)
            if found:
                tasks.append(Task(page, path.parent / entry["image"], task["say"],
                                  tuple(task["targets"]), found))
    return items, tasks


def quick(items: Sequence[Item], tasks: Sequence[Task]) -> tuple[list[Item], list[Task]]:
    """手早く測るための、決まった一部（画面と種類が偏らないように、4 問に 1 問）。"""
    return list(items[::4]), list(tasks[::3])


@dataclass(frozen=True)
class DoneCase:
    """済んだかの見分けの 1 問（D-074）。依頼・ここまでにしたこと・いまの画面と、正解。"""

    page: str
    image: Path
    say: str
    history: tuple[str, ...]
    done: bool

    @property
    def key(self) -> str:
        return f"{self.page}:{self.say}"


def load_done(quick_only: bool = False) -> list[DoneCase]:
    """済んだかの見分けの問題（標準の画面だけ）。手早くなら 3 問に 1 問。"""
    path = BENCH / VERSION / "set.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = [DoneCase(case["page"], path.parent / data["pages"][case["page"]]["image"],
                      case["say"], tuple(case.get("history") or ()), bool(case["done"]))
             for case in data.get("done", []) if case.get("page") in data.get("pages", {})]
    return cases[::3] if quick_only else cases


@dataclass(frozen=True)
class TalkCase:
    """話しかけの振り分けの 1 問（D-076）。人の言葉・さっきまでの話と、正しい振り分け。"""

    id: str
    say: str
    talk: tuple[str, ...]
    intents: tuple[str, ...]  # どれに振り分けても正しい（作業でも続きでもよい、など）
    teaching: bool = False


TALK_KEY = "話の振り分け"


def load_talk() -> list[TalkCase]:
    """話しかけの振り分けの問題。画面は要らないので ``spec.json`` から直接読む。手早くでも全部。"""
    path = BENCH / "spec.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [TalkCase(case["id"], case["say"], tuple(case.get("talk") or ()),
                     tuple(case["intent"]), bool(case.get("teaching")))
            for case in data.get("talk", [])]


# ---------------------------------------------------------------------------
# 標準の画面を作る
# ---------------------------------------------------------------------------


# 絵を撮るときも四角を取るときも、スクロールバーを出さない。四角を取るとき（--dump-dom）
# だけスクロールバーが出て幅が 15px 狭くなり、右に寄った部品の四角が 15px 左にずれて
# いた（2026-10-04 に見つけた。D-072 の実験の正解もずれていた）。
# さらに、ページの幅と高さを 1920×1080（倍率 1.25 なら 1536×864）に固定する。Chrome は
# 窓の枠のぶん表示幅を 1904×985 として並べ、絵を撮るときだけ 1920×1080 に広げて並べ
# 直す。だから幅を窓に任せると、右に寄った部品が撮るときだけ 16px 動く。
STEADY = ("<style>html {{ width: {w}px !important; height: {h}px !important; "
          "position: relative; overflow: hidden !important; }} "
          "body {{ width: {w}px; overflow: hidden !important; }}</style>")
# 四角は、文字の形（フォント）が読み込み終わって並びが落ち着いてから取る。読み込んだ
# 直後に取ると、そのあとフォントが入れ替わって部品が動き、右寄せの部品の四角が絵と
# 15px ずれた（2026-10-04）。
SETTLED = """
const settled = () => document.fonts.ready.then(() => new Promise(done =>
  setTimeout(done, 500)));  // --dump-dom では描画が起きないので requestAnimationFrame は来ない
"""
RECTS = "<script>" + SETTLED + """
addEventListener("load", () => settled().then(() => {
  const out = {};
  for (const el of document.querySelectorAll("[data-t]")) {
    const r = el.getBoundingClientRect();
    out[el.dataset.t] = [r.left, r.top, r.right, r.bottom];
  }
  const pre = document.createElement("pre");
  pre.id = "__rects";
  pre.style.cssText = "position:absolute;left:-99999px;top:0";
  pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
}));
</script>
"""
# 確かめ用の絵: 正解の部品そのものに、決まった色の枠線（outline。並びを変えない）を
# 内側に付けて撮る（外側だと、画面の端にくっついた部品の枠線が画面の外に出る）。
# 部品が動けば枠線も一緒に動くので、四角の辺に枠線が無ければ、四角と絵がずれている。
MARK = (255, 0, 255)
MARKS = """
<style>[data-t] { outline: 3px solid #ff00ff !important; outline-offset: -3px !important; }</style>
"""


def chrome() -> Path | None:
    for candidate in (
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe"):
        if candidate.exists():
            return candidate
    return None


def _draw_with_chrome(name: str, html: str, scale: float, image: Path, marked: Path,
                      tmp: Path) -> dict[str, list[float]]:
    """画面と、枠線つきの確かめ用の絵を描き、部品の四角（ページの座標）を返す。"""
    exe = chrome()
    if exe is None:
        raise RuntimeError("Chrome が見つかりません（標準の画面を描くのに使います）")
    size = f"--window-size={round(W / scale)},{round(H / scale)}"
    common = [str(exe), "--headless", "--disable-gpu", "--hide-scrollbars",
              "--no-first-run", f"--force-device-scale-factor={scale}", size,
              f"--user-data-dir={tmp / 'chrome'}", "--virtual-time-budget=2000"]
    steady = STEADY.format(w=round(W / scale), h=round(H / scale))
    stem = tmp / _slug(name)

    def variant(suffix: str, extra: str) -> Path:
        path = stem.with_name(f"{stem.name}{suffix}.html")
        path.write_text(html.replace("</body>", steady + extra + "</body>"), encoding="utf-8")
        return path

    subprocess.run(common + [f"--screenshot={image}", variant("", "").as_uri()],
                   capture_output=True, timeout=120)
    subprocess.run(common + [f"--screenshot={marked}", variant("-m", MARKS).as_uri()],
                   capture_output=True, timeout=120)
    dom = subprocess.run(common + ["--dump-dom", variant("-r", RECTS).as_uri()],
                         capture_output=True, timeout=120).stdout.decode("utf-8", "replace")
    found = re.search(r'<pre id="__rects"[^>]*>(.*?)</pre>', dom, re.S)
    if not found:
        raise RuntimeError(f"{name}: 画面か正解の四角が取れませんでした")
    return json.loads(found.group(1).replace("&quot;", '"'))


def build(log: Callable[[str], None] = print, *, base: Path | None = None,
          draw: Callable[..., dict[str, list[float]]] = _draw_with_chrome) -> Path:
    """``bench/click/pages`` を描いて、``bench/click/<版>/`` に画面と正解を置く。

    ``base`` に ``bench/click/posting`` を渡せば、投稿の画面を描く。

    Edge の headless はこの PC では何も返さなかったので Chrome を使う（D-072）。
    倍率 1.25 の画面は、窓を 1/1.25 にして倍率をかけ、1920×1080 に揃える。
    """
    base = base or BENCH
    spec = json.loads((base / "spec.json").read_text(encoding="utf-8"))
    out = base / spec.get("version", VERSION)
    out.mkdir(parents=True, exist_ok=True)
    defined = {p["name"]: p for p in spec["pages"] if "targets" in p}
    pages: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for page in spec["pages"]:
            name, scale = page["name"], float(page.get("scale", 1.0))
            targets = page.get("targets") or defined[page["same_as"]]["targets"]
            html = (base / "pages" / page["file"]).read_text(encoding="utf-8")
            image = out / f"{_slug(name)}.png"
            marked = Path(tmp) / f"{_slug(name)}-marked.png"
            rects = draw(name, html, scale, image, marked, Path(tmp))
            if not image.exists() or not marked.exists():
                raise RuntimeError(f"{name}: 画面か正解の四角が取れませんでした")
            entry = []
            for target in targets:
                left, top, right, bottom = rects[target["id"]]
                box = [round(left * scale), round(top * scale), round(right * scale),
                       round(bottom * scale)]
                if box[0] < 0 or box[1] < 0 or box[2] > W or box[3] > H:
                    raise RuntimeError(f"{name}: 「{target['id']}」が画面からはみ出しています"
                                       f"（{box}）。正解は画面の中に収めてください")
                entry.append({**target, "box": box})
            off = misaligned(marked, entry)
            if off:
                raise RuntimeError(f"{name}: 正解の四角と絵がずれています（{', '.join(off)}）")
            pages[name] = {"image": image.name, "scale": scale, "targets": entry}
            log(f"{name}: {len(entry)} か所（四角と絵が揃っていることを確かめた）")
    body = {"version": spec.get("version", VERSION), "built": datetime.now().isoformat(
        timespec="seconds"), "pages": pages, "tasks": spec.get("tasks", []),
        "done": spec.get("done", [])}
    (out / "set.json").write_text(json.dumps(body, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    return out


def _slug(name: str) -> str:
    return name.replace("@", "_")


def misaligned(marked: Path, entry: Sequence[dict[str, Any]], slack: int = 3) -> list[str]:
    """枠線を描いた絵で、四角の四辺の真ん中のそばに枠線が無いもの（ずれているもの）。

    枠線は部品の内側の縁に描かれるので、辺から ``slack`` px 以内を見る。角ではなく辺の
    真ん中を見るのは、角の丸いボタンでは枠線も角が丸く、四角の角に来ないから。
    """
    from PIL import Image

    picture = Image.open(marked).convert("RGB")

    def near(x: int, y: int) -> bool:
        return any(_magenta(picture.getpixel((min(W - 1, max(0, x + dx)),
                                              min(H - 1, max(0, y + dy)))))
                   for dx in range(-slack, slack + 1) for dy in range(-slack, slack + 1))

    bad = []
    for target in entry:
        x1, y1, x2, y2 = target["box"]
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        if not all(near(x, y) for x, y in ((cx, y1), (cx, y2), (x1, cy), (x2, cy))):
            bad.append(target["id"])
    return bad


def _magenta(pixel) -> bool:
    r, g, b = pixel[:3]
    return r > 200 and b > 200 and g < 80


# ---------------------------------------------------------------------------
# 測る
# ---------------------------------------------------------------------------


Progress = Callable[[int, int, dict[str, Any]], None]


def run(brain, pointer, items: Sequence[Item], tasks: Sequence[Task], *,
        dones: Sequence[DoneCase] = (), talks: Sequence[TalkCase] = (),
        progress: Progress | None = None,
        stop: Callable[[], bool] | None = None) -> list[dict[str, Any]]:
    """全部の問題を通す。1 問ごとに記録を返す（止められたらそこまで）。"""
    from PIL import Image

    from r10.loop.pointer import png_of
    from r10.judge.backend import JudgeUnavailable

    stop = stop or (lambda: False)
    total = len(items) + len(tasks) + len(dones) + len(talks)
    records: list[dict[str, Any]] = []
    pictures: dict[Path, Any] = {}
    failed_native = False

    def picture(path: Path):
        if path not in pictures:
            pictures[path] = Image.open(path).convert("RGB")
        return pictures[path]

    _warm(brain, pointer)
    def evidence(row):
        trace = getattr(brain.backend, "trace", None)
        if trace is not None:
            row["decisions"] = list(trace)
            trace.clear()
            row["candidates"] = list(getattr(pointer, "last_candidates", []))
        sampler = getattr(brain.backend, "resources", None)
        if sampler:
            try:
                row["resources"] = sampler()
            except Exception as exc:
                row["resources_error"] = str(exc)
    trace = getattr(brain.backend, "trace", None)
    if trace is not None:
        trace.clear()
    for item in items:
        if stop() or failed_native:
            break
        clock = time.perf_counter()
        error, checking = "", []
        # 確かめ（赤い丸の 2 択）に入った時刻。場所を言うまでの時間を分けて数える（D-095）
        watch = lambda kind, _where: checking.append(time.perf_counter()) if kind == "check" else None  # noqa: E731
        try:
            if getattr(pointer, "reads_text", False):
                spot = pointer.find(picture(item.image), item.text, occurrence=item.occurrence)
            else:
                spot = pointer.find(picture(item.image), item.say, watch=watch)
        except Exception as exc:  # noqa: BLE001 - 1 問の失敗で全体を止めない
            spot, error = None, str(exc)[:200]
            failed_native = isinstance(exc, JudgeUnavailable) and not getattr(brain.backend, "writes", True)
        took = time.perf_counter() - clock
        point = list(spot.point) if spot else None
        records.append({
            "type": "point", "set": item.set, "page": item.page, "id": item.id,
            "say": item.say, "kind": item.kind, "flags": list(item.flags),
            "small": item.small, "box": list(item.box), "point": point,
            "hit": inside(point, item.box), "near": inside(point, item.box, NEAR),
            "dist": distance(point, item.box), "sec": round(took, 2),
            "find_sec": round(checking[0] - clock, 2) if checking else round(took, 2),
            "sure": None if spot is None else spot.sure, "how": spot.how if spot else "",
            "error": error})
        evidence(records[-1])
        if progress:
            progress(len(records), total, records[-1])
    for task in tasks:
        if stop() or failed_native:
            break
        image = picture(task.image)
        clock = time.perf_counter()
        error, point, spot, move = "", None, None, None
        try:
            thought = brain.decide(png_of(image, pointer.shown), task.say, "", [], [])
            move = thought.move
            decided = time.perf_counter() - clock
            if move.points:
                spot = pointer.find(image, move.target)
                point = list(spot.point) if spot else None
        except Exception as exc:  # noqa: BLE001
            error, decided = str(exc)[:200], time.perf_counter() - clock
        took = time.perf_counter() - clock
        records.append({
            "type": "task", "set": STANDARD, "page": task.page, "say": task.say,
            "targets": list(task.targets), "boxes": [list(b) for b in task.boxes],
            "do": move.do if move else "", "target": move.target if move else "",
            "think": move.think if move else "", "point": point,
            "hit": any(inside(point, box) for box in task.boxes),
            "sec": round(took, 2), "decide_sec": round(decided, 2), "error": error})
        evidence(records[-1])
        if progress:
            progress(len(records), total, records[-1])
    for case in dones:
        if stop() or failed_native:
            break
        clock = time.perf_counter()
        error, said_done, margin = "", False, 0.0
        try:
            said_done, margin = brain.finished(png_of(picture(case.image), pointer.shown),
                                               case.say, list(case.history))
        except Exception as exc:  # noqa: BLE001
            error = str(exc)[:200]
            failed_native = isinstance(exc, JudgeUnavailable) and not getattr(brain.backend, "writes", True)
        score = margin if said_done else -margin
        records.append({
            "type": "done", "set": STANDARD, "page": case.page, "say": case.say,
            "history": list(case.history), "expected": case.done, "said": said_done,
            "margin": round(margin, 3), "score": round(score, 3),
            # 2026-10-05、時間切れでFalseのまま残った問いを「まだ」の正解に数えていた。
            "hit": not error and said_done == case.done, "sec": round(time.perf_counter() - clock, 2),
            "error": error})
        evidence(records[-1])
        if progress:
            progress(len(records), total, records[-1])
    for talk in talks:
        if stop() or failed_native:
            break
        clock = time.perf_counter()
        error, choice, margin, scores = "", "", 0.0, {}
        try:
            intent = brain.classify(talk.say, list(talk.talk), teaching=talk.teaching)
            choice, margin, scores = intent.kind, intent.margin, intent.scores
        except Exception as exc:  # noqa: BLE001
            error = str(exc)[:200]
            failed_native = isinstance(exc, JudgeUnavailable) and not getattr(brain.backend, "writes", True)
        records.append({
            "type": "talk", "set": STANDARD, "id": talk.id, "say": talk.say,
            "talk": list(talk.talk), "teaching": talk.teaching, "expected": list(talk.intents),
            "choice": choice, "margin": round(margin, 3),
            "scores": {k: round(v, 3) for k, v in scores.items()},
            "hit": choice in talk.intents, "sec": round(time.perf_counter() - clock, 2),
            "error": error})
        evidence(records[-1])
        if progress:
            progress(len(records), total, records[-1])
    return records


def _warm(brain, pointer) -> None:
    """最初の 1 問だけ遅くならないよう、捨ての問いを 1 つ投げておく。"""
    from PIL import Image

    from r10.loop.pointer import png_of

    try:
        if not getattr(brain.backend, "writes", True):
            brain.backend.decide("画像は空白ですか。", ["はい", "いいえ"],
                                 images=[png_of(Image.new("RGB", (W, H), "white"), pointer.shown)])
            return
        brain.where(png_of(Image.new("RGB", (W, H), "white"), pointer.shown), "画面の真ん中")
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# 数える
# ---------------------------------------------------------------------------


def summarize(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    points = [r for r in records if r["type"] == "point"]
    tasks = [r for r in records if r["type"] == "task"]
    out: dict[str, Any] = {}
    for name in SETS:
        mine = [r for r in points if r["set"] == name]
        if not mine:
            continue
        out[name] = {
            **_score(mine),
            "by_page": {page: _score([r for r in mine if r["page"] == page])
                        for page in _order(r["page"] for r in mine)},
            "by_kind": {kind: _score([r for r in mine if r["kind"] == kind])
                        for kind in _order(r["kind"] for r in mine)},
            "by_flag": {flag: _score([r for r in mine if flag in r["flags"]])
                        for flag in ("行", "似たもの") if any(flag in r["flags"] for r in mine)},
            "small": _score([r for r in mine if r["small"]]),
            "check": _check([r for r in mine]),
        }
    if tasks:
        verbs: dict[str, int] = {}
        for r in tasks:
            verbs[r["do"] or "（なし）"] = verbs.get(r["do"] or "（なし）", 0) + 1
        out["依頼"] = {**_score(tasks), "verbs": verbs,
                     "decide_sec": _mean(r["decide_sec"] for r in tasks)}
    dones = [r for r in records if r["type"] == "done"]
    if dones:
        out["済んだか"] = done_summary(dones)
    talks = [r for r in records if r["type"] == "talk"]
    if talks:
        out[TALK_KEY] = talk_summary(talks)
    gaps = sorted(float(d["margin"]) for r in records for d in r.get("decisions", []))
    if gaps:
        out["判断の差"] = {"n": len(gaps), "min": min(gaps), "p10": _pct(gaps, 0.1),
                           "median": statistics.median(gaps), "p90": _pct(gaps, 0.9),
                           "max": max(gaps)}
    return out


def talk_summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """話しかけの振り分けの数字（D-076）。

    いちばん困るのは、**迷わずに取り違える**こと（作業を話と決めて、何もしない）。迷えば
    （1 位と 2 位の差が :data:`r10.loop.brain.UNSURE` 未満）ペットは人に選んでもらうので、
    取り違えても害は小さい。だから「黙って取り違えた」を別に数える。
    """
    from r10.loop.brain import UNSURE

    hits = sum(1 for r in rows if r["hit"])
    by_intent: dict[str, dict[str, int]] = {}
    for r in rows:
        part = by_intent.setdefault(r["expected"][0], {"n": 0, "hits": 0})
        part["n"] += 1
        part["hits"] += int(r["hit"])
    for part in by_intent.values():
        part["rate"] = round(part["hits"] / part["n"], 3)
    return {"n": len(rows), "hits": hits, "rate": round(hits / len(rows), 3),
            "wrong_sure": sum(1 for r in rows if not r["hit"] and r["margin"] >= UNSURE),
            "unsure": sum(1 for r in rows if r["margin"] < UNSURE),
            "sec_mean": _mean(r["sec"] for r in rows), "by_intent": by_intent}


# 終わりどきの基準の候補（「済んでいる」が何 nats 以上の差で勝ったら終わるか）
THRESHOLDS = tuple(round(0.25 * i, 2) for i in range(0, 25))  # 0〜6


def done_summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """済んだかの見分けの数字と、終わりどきの基準のすすめ（D-074）。

    1 問ごとに「済んでいる」なら +差、「まだ」なら −差 を点にする。点が基準以上なら
    「終わる」。正解が多い基準のうち、真ん中の値をすすめる（どちらの間違いにも寄せない）。
    """
    def correct(t: float) -> int:
        return sum(1 for r in rows if not r.get("error") and (r["score"] >= t) == r["expected"])

    scores = {t: correct(t) for t in THRESHOLDS}
    best = max(scores.values())
    tops = [t for t, n in scores.items() if n == best]
    recommended = tops[len(tops) // 2]
    finished_early = sum(1 for r in rows if not r.get("error") and r["score"] >= recommended and not r["expected"])
    missed = sum(1 for r in rows if not r.get("error") and r["score"] < recommended and r["expected"])
    return {"n": len(rows), "hits": sum(1 for r in rows if r["hit"]),
            "rate": round(sum(1 for r in rows if r["hit"]) / len(rows), 3),
            "recommended": recommended, "best": best,
            "best_rate": round(best / len(rows), 3), "early": finished_early,
            "missed": missed, "sec_mean": _mean(r["sec"] for r in rows),
            "done_scores": sorted(r["score"] for r in rows if r["expected"] and not r.get("error")),
            "open_scores": sorted(r["score"] for r in rows if not r["expected"] and not r.get("error"))}


def recommended_margin(loadset_id: str, minimum: int = 10) -> float | None:
    """そのロードセットで測った、終わりどきの基準のすすめ（いちばん新しい回）。"""
    for _, data in runs():
        meta = data.get("meta", {})
        if meta.get("loadset", {}).get("id") != loadset_id or meta.get("bench") != VERSION:
            continue
        done = (data.get("summary") or {}).get("済んだか")
        if done and done.get("n", 0) >= minimum:
            return float(done["recommended"])
    return None


def _score(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    dists = sorted(r["dist"] for r in rows if r.get("dist") is not None)
    secs = sorted(r["sec"] for r in rows)
    hits = sum(1 for r in rows if r["hit"])
    return {"n": len(rows), "hits": hits, "rate": round(hits / len(rows), 3),
            "near": sum(1 for r in rows if r.get("near") and not r["hit"]),
            "missing": sum(1 for r in rows if not r.get("point")),
            # 別の物を押したか、何も無い所を押した数。見つからない（missing）は押さないので別
            "wrong": sum(1 for r in rows if r.get("point") and not r["hit"]),
            "dist_median": _pct(dists, 0.5), "dist_p90": _pct(dists, 0.9),
            "sec_mean": _mean(secs), "sec_p90": _pct(secs, 0.9)}


def _check(rows: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """確かめ（赤い丸の 2 択）が、当たりに「はい」、外れに「いいえ」と言えたか。"""
    judged = [r for r in rows if r.get("sure") is not None]
    if not judged:
        return None
    hits = [r for r in judged if r["hit"]]
    misses = [r for r in judged if not r["hit"]]
    return {"hit_yes": _share(r["sure"] >= 0 for r in hits),
            "miss_no": _share(r["sure"] < 0 for r in misses),
            "n_hit": len(hits), "n_miss": len(misses)}


def _share(flags: Iterable[bool]) -> float | None:
    values = list(flags)
    return round(sum(values) / len(values), 3) if values else None


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return round(statistics.fmean(values), 2) if values else None


def _pct(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def _order(values: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


# ---------------------------------------------------------------------------
# 1 回ぶん（ロードセットを立ち上げて測り、残す）
# ---------------------------------------------------------------------------


def measure(loadset, *, brain=None, quick_only: bool = False, which: str = "all",
            only: str = "", progress: Progress | None = None,
            stop: Callable[[], bool] | None = None,
            log: Callable[[str], None] = print, url: str | None = None) -> Path:
    """ロードセットで測って、``runs/clickbench/<日時>_<id>/`` に残す。そのフォルダを返す。

    ``brain`` を渡せば（ペットが使っている頭）、立ち上げ直さずにそれを使う。
    ``only="done"`` なら、済んだかの見分けだけを測る（終わりどきの基準を決めるため）。
    ``url`` は、いつものポート（ペットの頭）と分けて測るとき。
    """
    from r10.loop.brain import Brain

    started = datetime.now()
    server = None
    if loadset.backend == OCR:
        brain = brain or _OcrBrain()
    if brain is None:
        model = loadset.resolve()
        if model is None:
            raise RuntimeError(f"「{loadset.name}」のモデル（{loadset.model}）がこの PC に"
                               "見つかりません")
        server = loadset.server(model, url) if url else loadset.server(model)
        clock = time.perf_counter()
        brain = Brain(server.ensure(log=log))
        log(f"立ち上げ {time.perf_counter() - clock:.0f} 秒")
    pointer = TextPointer(brain.engine) if loadset.backend == OCR else loadset.pointer(brain)
    items, tasks = load(which)
    skipped_tasks = 0
    if not getattr(brain.backend, "writes", True):
        skipped_tasks, tasks = len(tasks), []
    if quick_only:
        items, tasks = quick(items, tasks)
    dones = load_done(quick_only)
    talks = load_talk()
    skipped_points = 0
    if loadset.backend == OCR:
        # 文字読み取りは、文字で探す手順のものだけ。絵で探すもの（見出し画像のアイコンなど）は、
        # 描いた画面では本番の部品の絵と比べられないので、測らずに数だけ残す
        kept = [item for item in items if item.text]
        skipped_points, items = len(items) - len(kept), kept
    if which in (POSTING, POSTED):
        only, tasks, dones, talks = "point", [], [], []
    if only == "done":
        items, tasks, talks = [], [], []
    if only == "talk":
        items, tasks, dones = [], [], []
    if only == "point":
        tasks, dones, talks = [], [], []
    records = run(brain, pointer, items, tasks, dones=dones, talks=talks, progress=progress,
                  stop=stop)
    meta = {
        "bench": VERSION, "quick": quick_only, "only": only,
        "started": started.isoformat(timespec="seconds"),
        "finished": datetime.now().isoformat(timespec="seconds"),
        "complete": len(records) == len(items) + len(tasks) + len(dones) + len(talks),
        "skipped_tasks": skipped_tasks, "skipped_points": skipped_points, "set": which,
        "set_version": POSTING_VERSION if which == POSTING else VERSION,
        "loadset": loadset.as_json(), "model": brain.describe(),
        "command": [] if loadset.backend == OCR else _command(server.port() if server else int(
            getattr(brain.backend, "url", "http://localhost:8089").rsplit(":", 1)[-1])),
        "llama_cpp": "" if loadset.backend == OCR else _llama_version(loadset.llama_dir), "gpu": _gpu(),
        "r10": _commit(), "host": socket.gethostname(),
    }
    return save(records, meta)


# ---------------------------------------------------------------------------
# いまのやり方（文字読み取り）も、同じ問題で測る（D-095）
# ---------------------------------------------------------------------------


OCR = "ocr"


class TextPointer:
    """毎日の投稿の ``click:`` と同じ探し方。画面を読み、文字が合う所の真ん中を返す。"""

    reads_text = True
    shown = W

    def __init__(self, engine):
        self.engine = engine

    def find(self, image, text: str, *, occurrence: int | None = None):
        from r10.loop.pointer import Spot
        from r10.matching import Intent, MatchPolicy, find, narrow
        from r10.types import Screen

        screen = Screen.of(self.engine.read(image), width=image.width, height=image.height,
                           source=getattr(self.engine, "name", "ocr"))
        found = find(screen, text, policy=MatchPolicy.for_intent(Intent.LOCATE),
                     occurrence=occurrence)
        if not found.ok or found.box is None:
            return None  # 見つからない・同じ文字が 2 つある。投稿でも押さずに止まる
        x, y = narrow(found.box, found.needle).center
        return Spot(x, y, "文字読み取り")


class _OcrBrain:
    """文字読み取りを、頭の形に合わせる（:func:`measure` が同じ流れで測れるように）。"""

    def __init__(self, name: str = "windows"):
        from r10 import ocr

        self.engine = ocr.select(name)
        self.backend = self
        self.writes = True

    def describe(self) -> str:
        return f"{getattr(self.engine, 'name', 'ocr')} OCR"

    def where(self, _png: bytes, _target: str, **_kw) -> None:
        """慣らし。最初の 1 回だけ遅い読み込みを、測る前に済ませる。"""
        from PIL import Image

        self.engine.read(Image.new("RGB", (W, H), "white"))


def ocr_loadset():
    """文字読み取りを、比べる表の 1 行にするための名札。ペットの献立には出さない。"""
    from r10.loadsets import LoadSet

    return LoadSet("ocr", "いまの投稿（文字読み取り）", "windows-ocr", backend=OCR,
                   note="毎日の投稿の click: と同じ探し方。モデルは使わない", check=False,
                   pet_compatible=False, builtin=False)


def save(records: Sequence[dict[str, Any]], meta: dict[str, Any]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    part = {POSTING: "posting", POSTED: "posted"}.get(meta.get("set", ""), meta.get("only"))
    kind = (f"_{part}" if part else "") + ("_quick" if meta.get("quick") else "")
    folder = RUNS / f"{stamp}_{meta['loadset']['id']}{kind}"
    folder.mkdir(parents=True, exist_ok=True)
    summary = summarize(records)
    (folder / "result.json").write_text(json.dumps({"meta": meta, "summary": summary},
                                                   ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    with (folder / "records.jsonl").open("w", encoding="utf-8") as sink:
        for record in records:
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
    _draw_misses(folder, records)
    (folder / "report.html").write_text(run_page(folder, meta, summary, records),
                                        encoding="utf-8")
    write_index()
    write_compare()
    return folder


def _command(port: int = 8089) -> list[str]:
    """いま動いている llama-server の立ち上げ方（:meth:`Server.start` が残した控え）。"""
    path = Path(os.environ.get("TEMP") or Path.home()) / "r10" / f"llama-server-{port}.json"
    try:
        return list(json.loads(path.read_text(encoding="utf-8")).get("command") or [])
    except (OSError, json.JSONDecodeError):
        return []


def _quiet(command: list[str]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, timeout=20,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return ""
    return (done.stdout + done.stderr).decode("utf-8", "replace").strip()


def _llama_version(folder: str = "") -> str:
    from r10.judge.server import find_exe

    exe = find_exe(folder) if folder else find_exe()
    text = _quiet([str(exe), "--version"]) if exe else ""
    found = re.search(r"version:?\s*(\S+.*)", text)
    return found.group(1).strip() if found else text[:80]


def _gpu() -> str:
    return _quiet(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])


def _commit() -> str:
    head = _quiet(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"])
    dirty = _quiet(["git", "-C", str(ROOT), "status", "--porcelain", "--", "src"])
    return head + ("（未コミットの変更あり）" if dirty else "")


# ---------------------------------------------------------------------------
# 見せる
# ---------------------------------------------------------------------------


def _draw_misses(folder: Path, records: Sequence[dict[str, Any]]) -> None:
    """外れた問題の、正解の四角（緑）と押す点（赤）を描いた切り抜き。"""
    from PIL import Image, ImageDraw

    out = folder / "misses"
    pictures: dict[str, Any] = {}
    for index, record in enumerate(records):
        if record["hit"] or record["type"] != "point":
            continue
        out.mkdir(exist_ok=True)
        image_path = _image_of(record)
        if image_path is None:
            continue
        key = str(image_path)
        if key not in pictures:
            pictures[key] = Image.open(image_path).convert("RGB")
        x1, y1, x2, y2 = record["box"]
        xs, ys = [x1, x2], [y1, y2]
        if record["point"]:
            xs.append(record["point"][0])
            ys.append(record["point"][1])
        pad = 60
        area = (max(0, min(xs) - pad), max(0, min(ys) - pad), min(W, max(xs) + pad),
                min(H, max(ys) + pad))
        part = pictures[key].crop(area)
        pen = ImageDraw.Draw(part)
        pen.rectangle((x1 - area[0], y1 - area[1], x2 - area[0], y2 - area[1]),
                      outline="#00b050", width=3)
        if record["point"]:
            px, py = record["point"][0] - area[0], record["point"][1] - area[1]
            pen.ellipse((px - 7, py - 7, px + 7, py + 7), outline="#ff0000", width=3)
        if part.width > 640:
            part = part.resize((640, int(part.height * 640 / part.width)))
        part.save(out / f"{index:03d}.png")
        record["miss_image"] = f"misses/{index:03d}.png"


def _image_of(record: dict[str, Any]) -> Path | None:
    base = _set_file(record["set"]).parent
    try:
        data = json.loads((base / "set.json").read_text(encoding="utf-8"))
        return base / data["pages"][record["page"]]["image"]
    except (OSError, KeyError, json.JSONDecodeError):
        return None


STYLE = """
:root { --bg:#ffffff; --fg:#1f2328; --mute:#656d76; --line:#d0d7de; --good:#1a7f37;
        --bad:#cf222e; --soft:#f6f8fa; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0d1117; --fg:#e6edf3; --mute:#8d96a0; --line:#30363d; --good:#3fb950;
          --bad:#f85149; --soft:#161b22; } }
body { background:var(--bg); color:var(--fg); font-family:"Yu Gothic UI","Segoe UI",sans-serif;
       margin:24px; line-height:1.5; }
h1 { font-size:22px; } h2 { font-size:17px; margin-top:28px; }
table { border-collapse:collapse; margin:8px 0; }
th, td { border:1px solid var(--line); padding:4px 10px; text-align:left; vertical-align:top; }
th { background:var(--soft); font-weight:600; }
td.n { text-align:right; font-variant-numeric:tabular-nums; }
.mute { color:var(--mute); font-size:13px; }
.bar { display:inline-block; height:10px; background:var(--good); vertical-align:middle; }
.hit { color:var(--good); } .miss { color:var(--bad); }
.misses { display:flex; flex-wrap:wrap; gap:12px; }
.misses figure { margin:0; width:320px; } .misses img { max-width:320px; border:1px solid var(--line); }
.misses figcaption { font-size:12px; color:var(--mute); }
code { font-size:12px; }
"""


def _pct_text(rate: float | None) -> str:
    return "—" if rate is None else f"{rate * 100:.0f}%"


def _rate_cell(score: dict[str, Any] | None) -> str:
    if not score or not score.get("n"):
        return '<td class="n mute">—</td>'
    width = int((score["rate"] or 0) * 80)
    return (f'<td class="n">{score["hits"]}/{score["n"]}（{_pct_text(score["rate"])}）'
            f' <span class="bar" style="width:{width}px"></span></td>')


def run_page(folder: Path, meta: dict[str, Any], summary: dict[str, Any],
             records: Sequence[dict[str, Any]]) -> str:
    ls = meta["loadset"]
    rows = [f"<h1>クリック性能テスト — {escape(ls['name'])}</h1>",
            f"<p class='mute'>{escape(meta['started'])} 〜 {escape(meta['finished'])}"
            f"{'（手早く）' if meta.get('quick') else ''}"
            f"{'' if meta.get('complete') else '（途中で止めた）'}　"
            f"問題 {escape(meta['bench'])}　r10 {escape(meta.get('r10', ''))}</p>",
            "<table>",
            f"<tr><th>モデル</th><td>{escape(meta.get('model', ''))}</td></tr>",
            f"<tr><th>読み込み方</th><td><code>{escape(' '.join(meta.get('command') or []))}"
            "</code></td></tr>",
            f"<tr><th>r10 の使い方</th><td>画像 {ls['shown']}px・{escape(ls['pointing'])}"
            f"・答え方 {escape(ls['style'])}・拡大 {ls['zooms']} 段・確かめ "
            f"{'あり' if ls['check'] else 'なし'}</td></tr>",
            f"<tr><th>llama.cpp・GPU</th><td>{escape(meta.get('llama_cpp', ''))}　／　"
            f"{escape(meta.get('gpu', ''))}</td></tr>",
            "</table>"]
    for name in SETS:
        score = summary.get(name)
        if not score:
            continue
        rows.append(f"<h2>指す力（{name}）</h2><table><tr><th></th><th>当たり</th>"
                    "<th>惜しい</th><th>ずれ 中央値／90%</th><th>1 か所 平均／90%</th></tr>")
        rows.append(_score_row("全体", score))
        for group, label in (("by_page", "画面"), ("by_kind", "種類"), ("by_flag", "印")):
            for key, part in score.get(group, {}).items():
                rows.append(_score_row(f"{label}: {key}", part))
        if score.get("small", {}).get("n"):
            rows.append(_score_row("小さい（24px 未満）", score["small"]))
        rows.append("</table>")
        check = score.get("check")
        if check:
            rows.append(f"<p>確かめ（赤い丸の 2 択）: 当たりに「はい」 {_pct_text(check['hit_yes'])}"
                        f"（{check['n_hit']} 問）、外れに「いいえ」 {_pct_text(check['miss_no'])}"
                        f"（{check['n_miss']} 問）</p>")
    task = summary.get("依頼")
    if task:
        verbs = "、".join(f"{k} {v}" for k, v in task["verbs"].items())
        rows.append("<h2>依頼から押す力</h2><table><tr><th></th><th>当たり</th><th>惜しい</th>"
                    "<th>ずれ 中央値／90%</th><th>1 問 平均／90%</th></tr>")
        rows.append(_score_row("全体", task))
        rows.append(f"</table><p class='mute'>選んだ一手: {escape(verbs)}　"
                    f"決める時間の平均 {task.get('decide_sec')} 秒</p>")
        rows.append("<table><tr><th>依頼</th><th>一手</th><th>押すもの（モデルの言葉）</th>"
                    "<th></th></tr>")
        for r in records:
            if r["type"] == "task":
                mark = "<span class='hit'>○</span>" if r["hit"] else "<span class='miss'>×</span>"
                rows.append(f"<tr><td>{escape(r['say'])}</td><td>{escape(r['do'])}</td>"
                            f"<td>{escape(r['target'] or r['think'][:60])}</td><td>{mark}</td></tr>")
        rows.append("</table>")
    done = summary.get("済んだか")
    if done:
        rows.append(
            "<h2>済んだかの見分け</h2>"
            f"<p>モデルの言うまま（基準 0）: {done['hits']}/{done['n']}　"
            f"すすめの基準 <b>{done['recommended']:g}</b> で: {done['best']}/{done['n']}"
            f"（早すぎた終わり {done['early']}・見落とし {done['missed']}）　"
            f"1 問 {_num(done.get('sec_mean'))} 秒</p>"
            "<p class='mute'>点は「もう済んでいる」が勝った差（まだ、なら負の差）。点が基準以上なら"
            "終わる。ペットはこのロードセットの次の依頼から、すすめの基準を使う。</p>"
            "<table><tr><th>依頼</th><th>ここまでにしたこと</th><th>正解</th><th>点</th>"
            "<th></th></tr>")
        for r in records:
            if r["type"] != "done":
                continue
            right = (r["score"] >= done["recommended"]) == r["expected"]
            mark = "<span class='hit'>○</span>" if right else "<span class='miss'>×</span>"
            rows.append(f"<tr><td>{escape(r['page'])}／{escape(r['say'])}</td>"
                        f"<td>{escape(' / '.join(r.get('history') or []) or '—')}</td>"
                        f"<td>{'済んでいる' if r['expected'] else 'まだ'}</td>"
                        f"<td class='n'>{r['score']:+.2f}</td><td>{mark}</td></tr>")
        rows.append("</table>")
    talk = summary.get(TALK_KEY)
    if talk:
        from r10.loop.brain import INTENTS

        names = {k: v.split("（")[0] for k, v in INTENTS.items()}
        rows.append(
            "<h2>話しかけの振り分け</h2>"
            f"<p>{talk['hits']}/{talk['n']}　迷わずに取り違えた {talk['wrong_sure']}"
            f"・迷って人に選んでもらう {talk['unsure']}　1 問 {_num(talk.get('sec_mean'))} 秒</p>"
            "<p class='mute'>迷い（1 位と 2 位の差）が小さければ、ペットは「作業として頼んで"
            "いますか？」と人に選んでもらう。困るのは、迷わずに取り違えること。</p>"
            "<table><tr><th>人の言葉</th><th>さっきまでの話</th><th>正しい振り分け</th>"
            "<th>振り分け</th><th>差</th><th></th></tr>")
        for r in records:
            if r["type"] != "talk":
                continue
            mark = "<span class='hit'>○</span>" if r["hit"] else "<span class='miss'>×</span>"
            rows.append(f"<tr><td>{escape(r['say'])}</td>"
                        f"<td>{escape(' / '.join(r.get('talk') or []) or '—')}</td>"
                        f"<td>{escape('・'.join(names.get(k, k) for k in r['expected']))}</td>"
                        f"<td>{escape(names.get(r['choice'], r['choice'] or r['error']))}</td>"
                        f"<td class='n'>{r['margin']:.2f}</td><td>{mark}</td></tr>")
        rows.append("</table>")
    misses = [r for r in records if r.get("miss_image")]
    if misses:
        rows.append(f"<h2>外れた問題（{len(misses)}）</h2><p class='mute'>緑の四角が正解、"
                    "赤い丸が押そうとした点</p><div class='misses'>")
        for r in misses:
            rows.append(f"<figure><img src='{r['miss_image']}' loading='lazy'><figcaption>"
                        f"{escape(r['set'])} {escape(r['page'])}／{escape(r['say'])}"
                        f"（{escape(r['kind'])}{'・' + '・'.join(r['flags']) if r['flags'] else ''}）"
                        "</figcaption></figure>")
        rows.append("</div>")
    rows.append("<p class='mute'><a href='../compare.html'>← ほかのロードセットと比べる</a>　"
                "<a href='../index.html'>すべての回の記録</a></p>")
    return _page(f"クリック性能テスト {ls['name']}", "\n".join(rows))


def _score_row(label: str, score: dict[str, Any]) -> str:
    if not score.get("n"):
        return ""
    return (f"<tr><th>{escape(label)}</th>{_rate_cell(score)}"
            f"<td class='n'>{score['near']}</td>"
            f"<td class='n'>{_num(score['dist_median'])}／{_num(score['dist_p90'])} px</td>"
            f"<td class='n'>{_num(score['sec_mean'])}／{_num(score['sec_p90'])} 秒</td></tr>")


def _num(value) -> str:
    return "—" if value is None else f"{value:g}"


def _page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='ja'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>")


def runs() -> list[tuple[Path, dict[str, Any]]]:
    out = []
    for path in sorted(RUNS.glob("*/result.json"), reverse=True):
        try:
            out.append((path.parent, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def write_index() -> Path:
    """すべての回を 1 枚の表に（新しい順）。"""
    RUNS.mkdir(parents=True, exist_ok=True)
    rows = ["<h1>クリック性能テスト — すべての結果</h1>",
            "<p class='mute'>比べるのは「指す力（標準）」。同じ問題（版）どうしで比べる。"
            "手早くは 4 問に 1 問だけ。<a href='compare.html'>ロードセットを横並びで比べる</a></p>",
            "<table><tr><th>日時</th><th>ロードセット</th><th>指す力（標準）</th>"
            "<th>依頼から押す</th><th>実画面</th><th>投稿の画面</th><th>1 か所</th><th>読み込み方・使い方</th>"
            "<th>問題</th></tr>"]
    for folder, data in runs():
        meta, summary = data.get("meta", {}), data.get("summary", {})
        ls = meta.get("loadset", {})
        standard, task, real = summary.get(STANDARD), summary.get("依頼"), summary.get(REAL)
        kind = "手早く" if meta.get("quick") else "全部"
        if not meta.get("complete", True):
            kind += "・途中まで"
        how = (f"<code>{escape(' '.join((meta.get('command') or [])[2:]))}</code><br>"
               f"画像 {ls.get('shown')}px・{escape(str(ls.get('pointing')))}・確かめ"
               f"{'あり' if ls.get('check') else 'なし'}")
        rows.append(
            f"<tr><td><a href='{folder.name}/report.html'>{escape(meta.get('started', ''))}</a>"
            f"</td><td>{escape(ls.get('name', ''))}</td>{_rate_cell(standard)}"
            f"{_rate_cell(task)}{_rate_cell(real)}{_rate_cell(summary.get(POSTING))}"
            f"<td class='n'>{_num((standard or summary.get(POSTING) or {}).get('sec_mean'))} 秒</td>"
            f"<td>{how}</td><td>{escape(meta.get('bench', ''))}・{kind}</td></tr>")
    rows.append("</table>")
    path = RUNS / "index.html"
    path.write_text(_page("クリック性能テスト", "\n".join(rows)), encoding="utf-8")
    return path


def estimate_minutes(loadset_id: str, quick_only: bool) -> float | None:
    """前に同じロードセットで測った速さから、かかる時間の見込み（分）。"""
    items, tasks = load("all")
    if quick_only:
        items, tasks = quick(items, tasks)
    dones, talks = load_done(quick_only), load_talk()
    per_item = per_task = None
    per_done = per_talk = None  # 済んだか・振り分けは、それだけ測った回にしか無いこともある
    for _, data in runs():
        meta, summary = data.get("meta", {}), data.get("summary", {})
        if meta.get("loadset", {}).get("id") != loadset_id:
            continue
        per_item = per_item or (summary.get(STANDARD) or {}).get("sec_mean")
        per_task = per_task or (summary.get("依頼") or {}).get("sec_mean")
        per_done = per_done or (summary.get("済んだか") or {}).get("sec_mean")
        per_talk = per_talk or (summary.get(TALK_KEY) or {}).get("sec_mean")
    if not per_item:
        return None
    # 測っていないものは、1 問を画像 1 枚の問い（済んだか）・文だけの問い（振り分け）の目安で
    seconds = (per_item * len(items) + (per_task or per_item) * len(tasks)
               + (per_done or per_item / 2) * len(dones) + (per_talk or 2.5) * len(talks))
    return round(seconds / 60, 1)


def count(quick_only: bool = False, only: str = "", *, writes: bool = True) -> int:
    items, tasks = load("all")
    if quick_only:
        items, tasks = quick(items, tasks)
    dones, talks = load_done(quick_only), load_talk()
    if only == "done":
        return len(dones)
    if only == "talk":
        return len(talks)
    if only == "point":
        return len(items)
    return len(items) + (len(tasks) if writes else 0) + len(dones) + len(talks)


# ---------------------------------------------------------------------------
# 横並びで比べる（ロードセットごとに、いちばん新しい回を 1 列）
# ---------------------------------------------------------------------------


FULL, QUICK = "full", "quick"


def _records(folder: Path) -> list[dict[str, Any]]:
    path = folder / "records.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _key(record: dict[str, Any]) -> tuple:
    if record.get("type") == "task":
        return ("task", record["page"], record["say"])
    if record.get("type") == "done":
        return ("done", record["page"], record["say"])
    if record.get("type") == "talk":
        return ("talk", record["id"])
    return ("point", record["set"], record["page"], record["id"])


def keys_of(mode: str) -> set[tuple]:
    """その比べ方で数える問題（全部、または手早くの一部）。"""
    items, tasks = load("all")
    if mode == QUICK:
        items, tasks = quick(items, tasks)
    return {("point", i.set, i.page, i.id) for i in items} | \
        {("task", t.page, t.say) for t in tasks}


@dataclass
class Column:
    """比べる表の 1 列（ロードセットの、いちばん新しい回）。"""

    folder: Path
    meta: dict[str, Any]
    summary: dict[str, Any]
    newest: bool = False  # いちばん新しく測った回


def lineup(mode: str) -> list[Column]:
    """ロードセットごとに、その比べ方の問題が全部そろっている、いちばん新しい回。

    手早くで比べるときは、全部を測った回からも手早くの問題ぶんだけを採点し直して並べる
    （だから、手早くだけ測ったロードセットとも比べられる）。全部で比べるときは、全部を
    測りきった回だけ。問題の版が違う回は並べない。
    """
    keys = keys_of(mode)
    done_keys = {("done", c.page, c.say) for c in load_done(mode == QUICK)}
    talk_keys = {("talk", c.id) for c in load_talk()}
    chosen: dict[str, Column] = {}
    partials: dict[str, Column] = {}
    dones: dict[str, list[dict[str, Any]]] = {}
    talks: dict[str, list[dict[str, Any]]] = {}
    all_runs = runs()
    newest = all_runs[0][1].get("meta", {}).get("loadset", {}).get("id") if all_runs else None
    for folder, data in all_runs:  # 新しい順
        meta = data.get("meta", {})
        loadset_id = meta.get("loadset", {}).get("id")
        if meta.get("bench") != VERSION or not loadset_id:
            continue
        records = _records(folder)
        if (loadset_id not in partials and meta.get("complete")
                and (meta.get("skipped_tasks") or meta.get("only") in ("talk", "done"))):
            partials[loadset_id] = Column(folder, meta, summarize(records), loadset_id == newest)
        if loadset_id not in dones and done_keys:
            # 済んだかの見分けは、その組でいちばん新しく測った回から（見分けだけの回でもよい）
            mine = [r for r in records if _key(r) in done_keys]
            if {_key(r) for r in mine} == done_keys:
                dones[loadset_id] = mine
        if loadset_id not in talks and talk_keys:
            # 話しかけの振り分けも、その組でいちばん新しく測りきった回から
            mine = [r for r in records if _key(r) in talk_keys]
            if {_key(r) for r in mine} == talk_keys:
                talks[loadset_id] = mine
        if loadset_id in chosen:
            continue
        records = [r for r in records if _key(r) in keys]
        expected = keys
        if meta.get("skipped_tasks"):
            expected = {k for k in keys if k[0] == "point" and k[1] == STANDARD}
            records = [r for r in records if _key(r) in expected]
        if {_key(r) for r in records} != expected:
            continue  # 足りない（途中で止めた・手早くの回を全部で比べようとした）
        chosen[loadset_id] = Column(folder, meta, summarize(records), loadset_id == newest)
    for loadset_id, column in partials.items():
        chosen.setdefault(loadset_id, column)
    for loadset_id, column in chosen.items():
        if loadset_id in dones:
            column.summary["済んだか"] = done_summary(dones[loadset_id])
        if loadset_id in talks:
            column.summary[TALK_KEY] = talk_summary(talks[loadset_id])
    columns = list(chosen.values())
    columns.sort(key=lambda c: (not c.newest,
                                -((c.summary.get(STANDARD) or {}).get("rate") or 0)))
    return columns


def _rate_td(rate: float | None, detail: str, best: float | None) -> str:
    if rate is None:
        return "<td class='n mute'>—</td>"
    star = " ★" if best is not None and abs(rate - best) < 1e-9 else ""
    return (f"<td class='n' style='background:rgba(46,160,67,{rate * 0.45:.2f})'>"
            f"<b>{_pct_text(rate)}</b>{star}{detail}</td>")


def _value_td(value: float | None, best: float | None, unit: str) -> str:
    if value is None:
        return "<td class='n mute'>—</td>"
    star = " ★" if best is not None and abs(value - best) < 1e-9 else ""
    return f"<td class='n'>{value:g} {unit}{star}</td>"


def _done_rate(summary: dict[str, Any]) -> dict[str, Any] | None:
    done = summary.get("済んだか")
    if not done:
        return None
    return {"rate": done["best_rate"], "hits": done["best"], "n": done["n"]}


def _rows(columns: Sequence[Column]) -> list[tuple[str, Callable[[dict[str, Any]], Any], str]]:
    """比べる行: (見出し, 要約から値を取る関数, 値の種類 rate/share/sec/px)。"""
    def part(*path):
        def get(summary):
            value: Any = summary
            for key in path:
                value = (value or {}).get(key)
            return value
        return get

    rows: list[tuple[str, Callable[[dict[str, Any]], Any], str]] = [
        ("指す力（標準）", part(STANDARD), "rate"),
        ("指す力（実画面）", part(REAL), "rate"),
        ("依頼から押す力", part("依頼"), "rate"),
        ("1 か所の時間（標準）", part(STANDARD, "sec_mean"), "sec"),
        ("1 問の時間（依頼）", part("依頼", "sec_mean"), "sec"),
        ("ずれ 中央値（標準）", part(STANDARD, "dist_median"), "px"),
        ("確かめ: 外れを見抜いた", part(STANDARD, "check", "miss_no"), "share"),
        ("確かめ: 当たりを認めた", part(STANDARD, "check", "hit_yes"), "share"),
        ("済んだかの見分け（すすめの基準で）", _done_rate, "rate"),
        ("終わりどきの基準のすすめ", part("済んだか", "recommended"), "plain"),
        ("話しかけの振り分け", part(TALK_KEY), "rate"),
        ("振り分け: 迷わずに取り違えた", part(TALK_KEY, "wrong_sure"), "count"),
        ("振り分け: 迷って人に選んでもらう", part(TALK_KEY, "unsure"), "count"),
    ]
    for group, label in (("by_kind", "種類"), ("by_flag", "印"), ("by_page", "画面")):
        names = _order(name for c in columns
                       for name in ((c.summary.get(STANDARD) or {}).get(group) or {}))
        rows += [(f"{label}: {name}", part(STANDARD, group, name), "rate") for name in names]
        if group == "by_flag":
            rows.append(("印: 小さい（24px 未満）", part(STANDARD, "small"), "rate"))
    return rows


def compare_table(mode: str) -> str:
    columns = lineup(mode)
    title = "全部の問題で比べる" if mode == FULL else "手早くの問題で比べる"
    note = ("各列の測定範囲を測りきった回だけ。選ぶだけの頭は標準の指す力・振り分け・済んだかを並べ、未測定は —。" if mode == FULL else
            "全部を測った回も、手早くの問題（4 問に 1 問）ぶんだけで採点し直して並べる。")
    if not columns:
        return f"<h2>{title}</h2><p class='mute'>{note}まだ比べられる回がありません。</p>"
    head = ["<tr><th class='label'></th>"]
    for c in columns:
        ls = c.meta.get("loadset", {})
        badge = "<span class='badge'>いま測った</span><br>" if c.newest else ""
        kind = "手早く" if c.meta.get("quick") else {
            "point": "指す力", "talk": "振り分け", "done": "済んだか"}.get(c.meta.get("only"), "全部")
        when = c.meta.get("started", "")[5:16].replace("T", " ")
        head.append(f"<th class='col'>{badge}<a href='{c.folder.name}/report.html'>"
                    f"{escape(ls.get('name', ''))}</a><br><span class='mute'>{escape(when)}・"
                    f"{kind}で測った</span></th>")
    head.append("</tr>")
    body = []
    for label, get, kind in _rows(columns):
        values = [get(c.summary) for c in columns]
        if kind == "rate":
            values = [v if isinstance(v, dict) and v.get("n") else None for v in values]
            rates = [v["rate"] for v in values if v]
            best = max(rates) if len(rates) > 1 else None
            cells = [_rate_td(v["rate"], f"<br><span class='mute'>{v['hits']}/{v['n']}</span>",
                              best) if v else _rate_td(None, "", None) for v in values]
        elif kind == "share":
            shares = [v for v in values if v is not None]
            best = max(shares) if len(shares) > 1 else None
            cells = [_rate_td(v, "", best) for v in values]
        elif kind == "plain":  # 良い悪いの無い数（基準のすすめ）
            cells = [_value_td(v, None, "") for v in values]
        else:
            numbers = [v for v in values if v is not None]
            best = min(numbers) if len(numbers) > 1 else None
            unit = {"sec": "秒", "px": "px", "count": "問"}[kind]
            cells = [_value_td(v, best, unit) for v in values]
        if all(v is None for v in values):
            continue
        css = " class='sub'" if ":" in label else ""
        body.append(f"<tr{css}><th class='label'>{escape(label)}</th>{''.join(cells)}</tr>")
    loads = ["<tr class='sub'><th class='label'>読み込み方</th>"]
    uses = ["<tr class='sub'><th class='label'>r10 の使い方</th>"]
    for c in columns:
        args = [a for a in (c.meta.get("command") or [])[2:] if not a.endswith(".gguf")]
        loads.append(f"<td><code>{escape(' '.join(args))}</code></td>")
        ls = c.meta.get("loadset", {})
        uses.append(f"<td>画像 {ls.get('shown')}px・{escape(str(ls.get('pointing')))}・確かめ"
                    f"{'あり' if ls.get('check') else 'なし'}</td>")
    return (f"<h2>{title}</h2><p class='mute'>{note}★ はその行でいちばん良いもの"
            "（時間とずれは小さいほど良い）。色が濃いほど当たりが多い。</p>"
            f"<div class='wide'><table class='cmp'>{''.join(head)}{''.join(body)}"
            f"{''.join(loads)}</tr>{''.join(uses)}</tr></table></div>")


COMPARE_STYLE = """
.wide { overflow-x:auto; }
table.cmp th.label { position:sticky; left:0; background:var(--soft); white-space:nowrap; z-index:1; }
table.cmp th.col { min-width:160px; vertical-align:bottom; }
table.cmp tr.sub th.label { font-weight:normal; padding-left:22px; }
table.cmp td { min-width:160px; }
.badge { background:#0969da; color:#fff; border-radius:10px; padding:1px 8px; font-size:12px; }
"""


def write_compare() -> Path:
    """ロードセットを横並びで比べる表（``runs/clickbench/compare.html``）。"""
    RUNS.mkdir(parents=True, exist_ok=True)
    body = ["<h1>クリック性能テスト — ロードセットを比べる</h1>",
            f"<p class='mute'>問題 {VERSION}。ロードセットごとに、いちばん新しい回を 1 列に並べる。"
            "<a href='index.html'>すべての回の記録</a>　問題ごとに横並びで見る: "
            f"<a href='{write_items(FULL).name}'>全部の問題</a>・"
            f"<a href='{write_items(QUICK).name}'>手早くの問題</a></p>",
            compare_table(FULL), compare_table(QUICK)]
    page = _page("クリック性能テスト 比べる", "\n".join(body)).replace(
        "</style>", COMPARE_STYLE + "</style>")
    path = RUNS / "compare.html"
    path.write_text(page, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 問題ごとに横並び（同じ問題で、どのロードセットがどこを押したか）
# ---------------------------------------------------------------------------


PALETTE = ("#e5484d", "#0969da", "#bf8700", "#8250df", "#1a7f37", "#d6409f", "#0e7490",
           "#7c3aed")


def write_items(mode: str) -> Path:
    """問題ごとに、正解の四角（緑）と各ロードセットの押した点（色つきの番号）を 1 枚に重ねる。

    利用者の声（2026-10-04）: 横並びで、画像でクリック性能を見たい。外れたものだけ・
    ロードセットで差が出たものだけに絞れるようにする（ページの上のボタン）。
    """
    from PIL import Image, ImageDraw

    columns = lineup(mode)
    folder = RUNS / f"items_{mode}"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.png"):
        old.unlink()
    items, tasks = load("all")
    if mode == QUICK:
        items, tasks = quick(items, tasks)
    by_column = [{_key(r): r for r in _records(c.folder)} for c in columns]
    legend = "".join(
        f"<span class='chip' style='border-color:{PALETTE[i % len(PALETTE)]}'>"
        f"<b style='color:{PALETTE[i % len(PALETTE)]}'>{i + 1}</b> "
        f"{escape(c.meta.get('loadset', {}).get('name', ''))}</span>"
        for i, c in enumerate(columns))
    figures = []
    pictures: dict[Path, Any] = {}
    for index, item in enumerate(items):
        key = ("point", item.set, item.page, item.id)
        found = [records.get(key) for records in by_column]
        if not columns or any(r is None for r in found):
            continue
        hits = [bool(r["hit"]) for r in found]
        if item.image not in pictures:
            pictures[item.image] = Image.open(item.image).convert("RGB")
        x1, y1, x2, y2 = item.box
        xs, ys = [x1, x2], [y1, y2]
        for r in found:
            if r.get("point"):
                xs.append(r["point"][0])
                ys.append(r["point"][1])
        pad = 50
        area = (max(0, min(xs) - pad), max(0, min(ys) - pad), min(W, max(xs) + pad),
                min(H, max(ys) + pad))
        part = pictures[item.image].crop(area)
        pen = ImageDraw.Draw(part)
        pen.rectangle((x1 - area[0], y1 - area[1], x2 - area[0], y2 - area[1]),
                      outline="#00b050", width=3)
        for number, r in enumerate(found):
            if not r.get("point"):
                continue
            colour = PALETTE[number % len(PALETTE)]
            px, py = r["point"][0] - area[0], r["point"][1] - area[1]
            pen.ellipse((px - 10, py - 10, px + 10, py + 10), fill=colour, outline="white",
                        width=2)
            pen.text((px - 3, py - 7), str(number + 1), fill="white")
        if part.width > 560:
            part = part.resize((560, max(1, int(part.height * 560 / part.width))))
        name = f"{index:03d}.png"
        part.save(folder / name)
        marks = "".join(
            f"<span class='{'hit' if hit else 'miss'}' style='border-color:"
            f"{PALETTE[i % len(PALETTE)]}'>{i + 1} {'○' if hit else '×'}</span>"
            for i, hit in enumerate(hits))
        css = ("diff " if any(hits) and not all(hits) else "") + ("miss" if not all(hits) else "")
        flags = "・".join(item.flags)
        figures.append(
            f"<figure class='item {css}'><img src='{folder.name}/{name}' loading='lazy'>"
            f"<figcaption><b>{escape(item.set)} {escape(item.page)}</b>／{escape(item.say)}"
            f"<br><span class='mute'>{escape(item.kind)}{'・' + escape(flags) if flags else ''}"
            f"</span><br>{marks}</figcaption></figure>")
    task_rows = []
    for task in tasks:
        key = ("task", task.page, task.say)
        found = [records.get(key) for records in by_column]
        if not columns or any(r is None for r in found):
            continue
        hits = [bool(r["hit"]) for r in found]
        css = ("diff " if any(hits) and not all(hits) else "") + ("miss" if not all(hits) else "")
        cells = "".join(
            f"<td><span class='{'hit' if r['hit'] else 'miss'}'>{'○' if r['hit'] else '×'}"
            f"</span> {escape(r.get('do') or '')} {escape((r.get('target') or '')[:40])}</td>"
            for r in found)
        task_rows.append(f"<tr class='item {css}'><th>{escape(task.say)}</th>{cells}</tr>")
    head = "".join(f"<th>{i + 1}. {escape(c.meta.get('loadset', {}).get('name', ''))}</th>"
                   for i, c in enumerate(columns))
    title = "全部の問題" if mode == FULL else "手早くの問題"
    body = [
        f"<h1>クリック性能テスト — 問題ごとに横並び（{title}）</h1>",
        f"<p class='mute'>問題 {VERSION}。緑の四角が正解、色つきの番号が各ロードセットの押した点。"
        "<a href='compare.html'>← ロードセットを比べる表</a></p>",
        f"<p>{legend}</p>",
        "<p class='filters'><label><input type='radio' name='f' value='diff' checked> "
        "差が出たものだけ</label> <label><input type='radio' name='f' value='miss'> "
        "どれかが外れたもの</label> <label><input type='radio' name='f' value='all'> 全部"
        "</label> <span id='count' class='mute'></span></p>",
        "<h2>指す力</h2><div class='grid'>" + "".join(figures) + "</div>",
        "<h2>依頼から押す力</h2><table class='cmp'><tr><th>依頼</th>" + head + "</tr>"
        + "".join(task_rows) + "</table>",
        ITEMS_SCRIPT,
    ]
    page = _page(f"クリック性能テスト 問題ごと（{title}）", "\n".join(body)).replace(
        "</style>", COMPARE_STYLE + ITEMS_STYLE + "</style>")
    path = RUNS / f"items_{mode}.html"
    path.write_text(page, encoding="utf-8")
    return path


ITEMS_STYLE = """
.grid { display:flex; flex-wrap:wrap; gap:14px; }
figure.item { margin:0; width:360px; }
figure.item img { max-width:360px; border:1px solid var(--line); }
figcaption { font-size:13px; }
.chip { display:inline-block; border:2px solid; border-radius:12px; padding:1px 10px; margin:2px; }
span.hit, span.miss { display:inline-block; border-left:6px solid; padding:0 6px; margin:2px 4px 0 0;
                      background:var(--soft); }
span.hit { color:var(--good); } span.miss { color:var(--bad); }
.filters label { margin-right:14px; }
"""

ITEMS_SCRIPT = """<script>
function apply() {
  const mode = document.querySelector("input[name=f]:checked").value;
  let shown = 0, all = 0;
  for (const el of document.querySelectorAll(".item")) {
    const keep = mode === "all" || el.classList.contains(mode);
    el.style.display = keep ? "" : "none";
    all += 1; shown += keep ? 1 : 0;
  }
  document.getElementById("count").textContent = `（${shown} / ${all}）`;
}
for (const el of document.querySelectorAll("input[name=f]")) el.addEventListener("change", apply);
apply();
</script>"""


# ---------------------------------------------------------------------------
# ブラウザで開く
# ---------------------------------------------------------------------------


def open_page(path: Path | str) -> None:
    """結果のページを**ブラウザで**開く。

    os.startfile は .html の関連付けに従うので、この PC では VS Code が開いた
    （2026-10-04 の利用者の声）。ふだん使うブラウザ（https の関連付け）を探して、
    それで開く。見つからなければ Chrome、Edge、最後に Python の webbrowser。
    """
    url = Path(path).resolve().as_uri()
    for exe in (_default_browser(), chrome(), _edge()):
        if exe is not None and exe.exists():
            subprocess.Popen([str(exe), url], close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return
    import webbrowser

    webbrowser.open(url)


def _default_browser() -> Path | None:
    """https を開くよう選ばれているブラウザの実行ファイル（Windows の設定から）。"""
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
                            r"\https\UserChoice") as key:
            prog_id = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,
                            rf"{prog_id}\shell\open\command") as key:
            command = winreg.QueryValueEx(key, "")[0]
    except OSError:
        return None
    found = re.match(r'\s*"([^"]+)"|\s*(\S+)', command or "")
    if not found:
        return None
    path = Path(found.group(1) or found.group(2))
    return path if path.suffix.lower() == ".exe" else None


def _edge() -> Path | None:
    for candidate in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                      Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")):
        if candidate.exists():
            return candidate
    return None


# ---------------------------------------------------------------------------
# 勝ち負けの表（モデルごとに 1 行。速さと正確さだけ、D-095）
# ---------------------------------------------------------------------------


BOARD_SETS = (POSTING, POSTED, STANDARD)


def scoreboard() -> list[dict[str, Any]]:
    """モデルごとに 1 行。組ごとに、全部の問題を測りきった**いちばん新しい回**の数字。

    問題がそろっていない回（手早く・途中で止めた）は入れない。文字読み取りだけは、文字で
    探すものしか測れないので、測った数（n）がほかより少ない。
    """
    rows: dict[str, dict[str, Any]] = {}
    wanted = {}
    for name in BOARD_SETS:
        items = [i for i in load(name)[0] if i.set == name]
        wanted[name] = ({("point", name, i.page, i.id) for i in items},
                        {("point", name, i.page, i.id) for i in items if i.text})
    for folder, data in runs():  # 新しい順
        meta = data.get("meta", {})
        ls = meta.get("loadset", {})
        if not ls.get("id") or meta.get("bench") != VERSION:
            continue
        records = None
        for name in BOARD_SETS:
            everything, by_text = wanted[name]
            keys = by_text if ls.get("backend") == OCR else everything
            if not keys or name in rows.get(ls["id"], {}).get("sets", {}):
                continue
            if name == POSTING and meta.get("set_version", POSTING_VERSION) != POSTING_VERSION:
                continue
            records = _records(folder) if records is None else records
            mine = [r for r in records if _key(r) in keys]
            if {_key(r) for r in mine} != keys:
                continue
            score = _score(mine)
            # 文字読み取りと同じ土俵: 文字で探せる所だけに絞った数字も添える
            lettered = _score([r for r in mine if _key(r) in by_text]) if by_text else None
            row = rows.setdefault(ls["id"], {"id": ls["id"], "name": ls.get("name", ls["id"]),
                                             "sets": {}})
            row["sets"][name] = {
                "n": score["n"], "hits": score["hits"], "rate": score["rate"],
                "wrong": score["wrong"], "missing": score["missing"],
                "sec": score["sec_mean"], "sec_p90": score["sec_p90"],
                "find_sec": _mean(r["find_sec"] for r in mine if r.get("find_sec") is not None),
                "text_n": lettered["n"] if lettered else 0,
                "text_hits": lettered["hits"] if lettered else 0,
                "measured": meta.get("started", "")[:16].replace("T", " "),
                "llama_cpp": meta.get("llama_cpp", ""), "host": meta.get("host", ""),
                "folder": folder.name}
    return sorted(rows.values(), key=lambda r: tuple(
        -(r["sets"].get(name, {}).get("rate") or 0) for name in (POSTING, STANDARD)))


def scoreboard_text(rows: Sequence[dict[str, Any]] | None = None) -> str:
    """表を、そのまま読める文字にしたもの（端末・メール用）。"""
    rows = scoreboard() if rows is None else rows
    lines = []
    for name in BOARD_SETS:
        mine = [r for r in rows if name in r["sets"]]
        if not mine:
            continue
        lines.append(f"■ {name}")
        for r in sorted(mine, key=lambda r: (-r["sets"][name]["rate"], r["sets"][name]["sec"] or 0)):
            v = r["sets"][name]
            lines.append(f"・{r['name']}: {v['hits']}/{v['n']}（{_pct_text(v['rate'])}）、"
                         f"1 か所 {_num(v['sec'])} 秒"
                         + (f"（場所を言うまで {_num(v['find_sec'])} 秒）"
                            if v["find_sec"] is not None and v["find_sec"] != v["sec"] else "")
                         + f"、押し間違い {v['wrong']}・見つからない {v['missing']}"
                         + (f"。文字の所だけなら {v['text_hits']}/{v['text_n']}"
                            if 0 < v["text_n"] < v["n"] else ""))
        lines.append("")
    return "\n".join(lines).strip() or "まだ、全部の問題を測りきった回がありません"


def write_scoreboard() -> Path:
    """``runs/clickbench/scoreboard.html``（と同じ数字の json・txt）。"""
    RUNS.mkdir(parents=True, exist_ok=True)
    rows = scoreboard()
    body = ["<h1>押す場所を当てる力 — モデルごとの速さと正確さ</h1>",
            "<p class='mute'>どれもこの PC で測った数字。1 か所の時間は、場所を言い、押す前の"
            "確かめ（ある組だけ）まで済ませた平均。「押し間違い」は違う所を押した数、"
            "「見つからない」は押さずに止まった数。文字読み取りは、文字で探すものだけを"
            "測っている（アイコンなどは今は絵の照合で押している）。文字読み取りと比べるときは"
            "「文字の所だけ」の列を見る。</p>"]
    about = {POSTING: "毎日の投稿で押す画面をまねて描いたもの",
             POSTED: "本番の投稿で押した画面（正解は、押して投稿が最後まで通った場所）",
             STANDARD: "業務・表・予定表など、いろいろな画面"}
    for name in BOARD_SETS:
        mine = [r for r in rows if name in r["sets"]]
        if not mine:
            continue
        rates = [r["sets"][name]["rate"] for r in mine]
        secs = [r["sets"][name]["sec"] for r in mine if r["sets"][name]["sec"] is not None]
        body.append(f"<h2>{name}</h2><p class='mute'>{about[name]}</p><table><tr><th>やり方</th>"
                    "<th>当たり</th><th>文字の所だけ</th><th>押し間違い</th><th>見つからない</th><th>1 か所の時間</th>"
                    "<th>場所を言うまで</th><th>測った日時</th></tr>")
        for r in sorted(mine, key=lambda r: (-r["sets"][name]["rate"], r["sets"][name]["sec"] or 0)):
            v = r["sets"][name]
            body.append(
                f"<tr><th><a href='{v['folder']}/report.html'>{escape(r['name'])}</a></th>"
                + _rate_td(v["rate"], f"<br><span class='mute'>{v['hits']}/{v['n']}</span>",
                           max(rates) if len(rates) > 1 else None)
                + (f"<td class='n'>{v['text_hits']}/{v['text_n']}</td>" if v["text_n"]
                   else "<td class='n'>—</td>")
                + f"<td class='n'>{v['wrong']}</td><td class='n'>{v['missing']}</td>"
                + _value_td(v["sec"], min(secs) if len(secs) > 1 else None, "秒")
                + _value_td(v["find_sec"], None, "秒")
                + f"<td>{escape(v['measured'])}</td></tr>")
        body.append("</table>")
    if len(body) == 2:
        body.append("<p>まだ、全部の問題を測りきった回がありません。</p>")
    path = RUNS / "scoreboard.html"
    path.write_text(_page("押す場所を当てる力の比べ", "\n".join(body)), encoding="utf-8")
    (RUNS / "scoreboard.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    (RUNS / "scoreboard.txt").write_text(scoreboard_text(rows) + "\n", encoding="utf-8")
    return path
