"""Inkling 2 Mini を開発 PC に入れて、ほかのモデルと同じ物差しで測る（D-095、docs/INKLING.md）。

    python tools/inkling/pc.py check          # 何が要るか・空きは足りるか（何も変えない）
    python tools/inkling/pc.py get --yes      # モデルと、並べて置く llama.cpp を落とす（約 19 GB）
    python tools/inkling/pc.py try            # 立ち上げて 3 問だけ聞く（数分）
    python tools/inkling/pc.py measure        # 測って、比べる表を作る（1 時間半ほど。途中から続けられる）
    python tools/inkling/pc.py all --yes --reuse <いつもの r10>   # 上の get から measure までを続けて
    python tools/inkling/pc.py remove         # 消すときの場所を言う（消すのは人）

置くのは ``C:\\tools\\models\\Inkling-2-Mini`` と ``C:\\tools\\llama.cpp-v1.2.0`` の 2 つだけ。
いつもの llama.cpp・ほかのモデル・R10 の設定・Windows の設定は変えない。画面には触らない。

落とす物は、配っている所（Hugging Face と GitHub）が言う大きさと SHA-256 に合うことを確かめて
から使う。合わなければ使わずに止まる。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

REPO = "ggml-org/Inkling-2-Mini-GGUF"
MODEL = "Inkling-2-Mini-NVFP4.gguf"
EYES = "mmproj-Inkling-2-Mini-BF16.gguf"
RELEASE = "b13368"  # llama.cpp v1.2.0（2026-12-16）
ZIPS = (f"llama-{RELEASE}-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip")
TOOLS = Path(os.environ.get("R10_TOOLS") or r"C:\tools")
MODEL_DIR = TOOLS / "models" / "Inkling-2-Mini"
LLAMA_DIR = TOOLS / "llama.cpp-v1.2.0"
SPARE = 5 * 1024**3  # 落としたあとに残しておく空き

VARIANTS = ("inkling2-mini", "inkling2-mini-zoom", "inkling2-mini-k", "inkling2-mini-think")
RIVALS = ("ocr", "gemma-e4b", "gemma-26b", "qwen38-flash")
NEEDS_MIB = 10500
# 測るときのポート。ペットの頭（8089）・投稿の手伝い（8095）と分け、動いているものを止めない
URL = "http://127.0.0.1:8098"
# 毎日の仕事が GPU を使い始める時刻（ショートの選定 3:00、note の見出し画像 8:30・13:00・19:00）。
# all は、1 つ測る（長くて 25 分ほど）前にここへ食い込まないか見て、食い込むなら終わるまで待つ
SLOTS = ("03:00", "08:30", "13:00", "19:00")
BEFORE, AFTER = timedelta(minutes=35), timedelta(minutes=60)


# ---------------------------------------------------------------------------
# 落とす
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    url: str
    to: Path
    size: int
    sha256: str


def _json(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "r10-setup"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.load(reply)


def wanted() -> list[Item]:
    """落とす物の一覧。大きさと SHA-256 は、配っている所にいま聞く。"""
    revision = _json(f"https://huggingface.co/api/models/{REPO}")["sha"]
    files = {f["path"]: f for f in _json(f"https://huggingface.co/api/models/{REPO}/tree/{revision}")}
    out = [Item(f"https://huggingface.co/{REPO}/resolve/{revision}/{name}", MODEL_DIR / name,
                int(files[name]["size"]), files[name]["lfs"]["oid"].removeprefix("sha256:"))
           for name in (MODEL, EYES)]
    release = _json(f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{RELEASE}")
    assets = {a["name"]: a for a in release["assets"]}
    for name in ZIPS:
        digest = str(assets[name].get("digest") or "")
        if not digest.startswith("sha256:"):
            raise SystemExit(f"✗ {name} の SHA-256 が配布元に無いので、落としません")
        out.append(Item(assets[name]["browser_download_url"], TOOLS / "downloads" / name,
                        int(assets[name]["size"]), digest.removeprefix("sha256:")))
    return out


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(8 * 1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def fetch(item: Item, log=print) -> None:
    """落として、大きさと SHA-256 を確かめてから名前を付ける。途中からも続けられる。"""
    if item.to.exists():
        if item.to.stat().st_size == item.size and sha256(item.to) == item.sha256:
            log(f"✓ もうある: {item.to}")
            return
        raise SystemExit(f"✗ {item.to} が、配布元の物と違います。人が確かめてください（上書きしません）")
    item.to.parent.mkdir(parents=True, exist_ok=True)
    part = item.to.with_name(item.to.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > item.size:
        part.unlink()
        have = 0
    if have < item.size:
        request = urllib.request.Request(item.url, headers={"User-Agent": "r10-setup"})
        if have:
            request.add_header("Range", f"bytes={have}-")
        with urllib.request.urlopen(request, timeout=120) as reply:
            again = have and reply.status == 206  # 続きをくれない所なら、頭から
            done, said = have if again else 0, 0.0
            with part.open("ab" if again else "wb") as sink:
                while block := reply.read(4 * 1024 * 1024):
                    sink.write(block)
                    done += len(block)
                    if time.monotonic() - said > 30:
                        said = time.monotonic()
                        log(f"  {item.to.name} {done / 1e9:.1f} / {item.size / 1e9:.1f} GB")
    if part.stat().st_size != item.size or sha256(part) != item.sha256:
        part.unlink()
        raise SystemExit(f"✗ {item.to.name} の中身が配布元の SHA-256 と合いません。使わずに消しました")
    part.replace(item.to)
    log(f"✓ {item.to}")


def unpack(zips, to: Path) -> None:
    """zip を、新しいフォルダに展開する。外へ出る名前が入っていたら使わない。"""
    if to.exists():
        raise SystemExit(f"✗ {to} がもうあります。中を確かめてください（上書きしません）")
    fresh = to.with_name(to.name + ".new")
    if fresh.exists():
        shutil.rmtree(fresh)  # 前に途中で止まった、この道具の展開先
    fresh.mkdir(parents=True)
    for path in zips:
        with zipfile.ZipFile(path) as box:
            for name in box.namelist():
                if not (fresh / name).resolve().is_relative_to(fresh.resolve()):
                    raise SystemExit(f"✗ {path.name} に、外へ出る名前が入っています: {name}")
            box.extractall(fresh)
    fresh.replace(to)


def exe() -> Path:
    return LLAMA_DIR / "llama-server.exe"


def cmd_check(_args) -> int:
    from r10.aim import free_vram

    items = wanted()
    left = [i for i in items if not i.to.exists() and not (i.to.suffix == ".zip" and exe().exists())]
    need = sum(i.size for i in left)
    free = shutil.disk_usage(TOOLS if TOOLS.exists() else TOOLS.anchor or "/").free
    print("入れる物（どれも無料。モデルは Apache 2.0、llama.cpp は MIT）")
    for item in items:
        mark = "これから" if item in left else "もうある"
        print(f"  {mark} {item.size / 1e9:5.2f} GB  {item.to}")
    print(f"これから落とす: {need / 1e9:.1f} GB　空き: {free / 1e9:.0f} GB")
    print(f"GPU の空き: {free_vram()} MiB（{NEEDS_MIB} MiB 要る）")
    enough = free > need + SPARE
    print("✓ 入ります" if enough else "✗ 空きが足りません")
    return 0 if enough else 1


def cmd_get(args) -> int:
    if not args.yes:
        print("約 19 GB を落として C:\\tools に置きます。利用者の許可を取ってから --yes を付けてください")
        return 2
    if cmd_check(args):
        return 1
    items = wanted()
    for item in items:
        if item.to.suffix == ".zip" and exe().exists():
            continue
        fetch(item)
    if not exe().exists():
        unpack([i.to for i in items if i.to.suffix == ".zip"], LLAMA_DIR)
    if not exe().exists():
        print(f"✗ {exe()} がありません")
        return 1
    (LLAMA_DIR / "R10_SOURCE.json").write_text(json.dumps(
        [{"url": i.url, "size": i.size, "sha256": i.sha256} for i in items], indent=1), encoding="utf-8")
    for item in items:
        if item.to.suffix == ".zip":
            item.to.unlink(missing_ok=True)  # この道具が落とした zip。中身は展開した
    print("✓ 入れました。次は python tools/inkling/pc.py try")
    return 0


# ---------------------------------------------------------------------------
# 立ち上げて、3 問だけ
# ---------------------------------------------------------------------------


def room(log=print) -> bool:
    """GPU が空いているか。投稿や絵を描く仕事が使っているあいだは、始めない。"""
    from r10.aim import free_vram

    free = free_vram()
    if free is not None and free < NEEDS_MIB:
        log(f"GPU の空きが {free} MiB しかありません（{NEEDS_MIB} MiB 要る）。ほかの仕事が終わって"
            "から、同じコマンドで続きをしてください。ほかの人のプロセスは止めません")
        return False
    return True


def wake(loadset) -> str:
    """モデルを起こして 1 つ答えさせる。起きなければ、わけの付いた JudgeUnavailable。

    指す役（Brain.where）は、聞けなかったことも「見つからない」にする。起きていないモデルを
    0 点と数えないよう、測る前に直に聞く。job_scope の中で呼び、同じモデルをそのまま測る。
    """
    from PIL import Image

    from r10.judge.backend import Ask, JudgeUnavailable
    from r10.loop.pointer import png_of

    model = loadset.resolve()
    if model is None:
        raise JudgeUnavailable(f"「{loadset.name}」のモデルがこの PC にありません")
    backend = loadset.server(model, URL).ensure(log=lambda m: print(f"  {m}", flush=True))
    blank = png_of(Image.new("RGB", (1920, 1080), "white"), loadset.shown)
    return backend.say(Ask("この画像は何色ですか。", (blank,)), limit=16)


def prompt_ending(loadset) -> str:
    """モデルに渡る文章の終わり。``<|content_text|>`` なら、考えずに答えから書き始める。"""
    from r10.judge.backend import Ask, Llama

    body = {"messages": Llama._messages(Ask("どこ"), answer=loadset.answer_first),
            "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "none"}}
    request = urllib.request.Request(URL + "/apply-template", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.load(reply)["prompt"][-40:]


def busy_until(now: datetime, slots=SLOTS) -> datetime | None:
    """毎日の仕事の時間に当たるなら、待ち終わる時刻。当たらなければ None。"""
    for day in (now - timedelta(days=1), now, now + timedelta(days=1)):
        for slot in slots:
            hour, minute = map(int, slot.split(":"))
            start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if start - BEFORE <= now < start + AFTER:
                return start + AFTER
    return None


def turn(args, *, sleep=time.sleep, now=datetime.now, limit=timedelta(hours=8)) -> bool:
    """測り始めてよいか。all（wait）なら、毎日の仕事の時間と、GPU が空くのを待つ。"""
    if not getattr(args, "wait", False):
        return room()
    begun, said = now(), ""
    while now() - begun < limit:
        until = busy_until(now())
        if until is None and room(log=lambda _m: None):
            return True
        why = f"{until:%H:%M} まで、毎日の仕事に GPU をゆずる" if until else "GPU が空くのを待つ"
        if why != said:
            print(f"… {why}", flush=True)
            said = why
        sleep(60)
    return room()


def survives(pointer, item, rounds: int = 20) -> bool:
    """12 月 26 日に落ちた並び（同じ画像を続けて 2 回聞く）を繰り返しても、落ちないか。4 分ほど。

    そのときは、この並び 20 回足らずのうちに 1 回は落ちた。長く測る前に、ここで分かる。
    """
    from PIL import Image

    from r10.judge.backend import Ask, JudgeUnavailable

    picture = Image.open(item.image).convert("RGB")
    middle = ((item.box[0] + item.box[2]) // 2, (item.box[1] + item.box[3]) // 2)
    clock = time.perf_counter()
    for n in range(1, rounds + 1):
        pointer.confirm(picture, middle, item.say)
        try:  # confirm は、つながらないことも「分からない」にする。生きているかは直に聞く
            pointer.brain.backend.say(Ask("「はい」とだけ答えてください。"), limit=2)
        except JudgeUnavailable as exc:
            print(f"✗ 同じ画像を続けて聞くと、{n} 回目で落ちました: {exc}", flush=True)
            last_words("落ちた llama-server の記録の終わり")
            return False
    print(f"  ○ 同じ画像を続けて聞くのを {rounds} 回くり返しても落ちない"
          f"（{time.perf_counter() - clock:.0f} 秒）　{gpu_used()}", flush=True)
    return True


def cmd_try(args) -> int:
    from PIL import Image

    from r10 import clickbench as cb
    from r10 import loadsets
    from r10.judge.backend import JudgeUnavailable
    from r10.judge.lifecycle import job_scope
    from r10.loop.brain import Brain

    loadset = loadsets.find("inkling2-mini", ROOT)
    if args.safe:
        loadset = safer(loadset)
    model = loadset.resolve()
    if model is None:
        print(f"✗ モデルがありません（{MODEL_DIR}）。先に get")
        return 1
    if not turn(args):
        return 1
    items = cb.load(cb.POSTING)[0]
    asked = [items[0], items[3], items[len(items) // 2]]
    with job_scope():
        clock = time.perf_counter()
        try:
            word = wake(loadset)
        except JudgeUnavailable as exc:
            print(f"✗ 立ち上がりませんでした: {exc}")
            return 1
        print(f"立ち上げ {time.perf_counter() - clock:.0f} 秒　白い画像を見せた答え {word!r}")
        ending = prompt_ending(loadset)
        print(f"問いの終わり {ending!r}" + ("" if ending.endswith("<|content_text|>") else
                                         "　✗ 考え始めてしまう形です。measure の前に知らせてください"))
        pointer = loadset.pointer(Brain(loadset.server(model, URL).ensure()))
        pointer.check = False
        said = hits = 0
        for item in asked:
            clock = time.perf_counter()
            spot = pointer.find(Image.open(item.image).convert("RGB"), item.say)
            took = time.perf_counter() - clock
            point = spot.point if spot else None
            hit = point is not None and item.box[0] <= point[0] <= item.box[2] \
                and item.box[1] <= point[1] <= item.box[3]
            said, hits = said + (point is not None), hits + hit
            print(f"  {'○' if hit else '×'} {item.say} → {point}　{took:.1f} 秒　{gpu_used()}")
        if not survives(pointer, asked[0]):
            return 1
    if not said:
        print("✗ 1 問も座標を言えませんでした。")
        print("  この読み込み方でもだめでした。上の答えを添えて知らせてください" if args.safe else
              "  12GB の GPU で文字化けする不具合の報告があります。python tools/inkling/pc.py try --safe")
        return 1
    if args.safe:
        path = write_safe(ROOT)
        print(f"遅いが確かな読み込み方を、この PC の設定に書きました: {path}")
    print(f"3 問のうち {hits} 問当たり。次は python tools/inkling/pc.py measure")
    return 0


def gpu_used() -> str:
    from r10.aim import free_vram

    free = free_vram()
    return "" if free is None else f"GPU の空き {free} MiB"


def safer(loadset):
    """CPU に置いた専門家の計算を、GPU に渡さない（読み込みは遅くなる）。"""
    return replace(loadset, extra=(*loadset.extra, "--no-op-offload"))


def careful(loadset):
    """それでも落ちるとき: 17 層目の専門家も CPU に移して GPU を 0.6GB ほど空け、flash attention を切る。

    どちらも少し遅くなる。flash attention は、Windows の CUDA で別のモデルが落ちた報告がある。
    """
    return replace(loadset, flash_attn=False, extra=(*(
        item.replace("|1[89]|", "|1[7-9]|") for item in loadset.extra), "-fa", "off"))


def drop_old_ways(root: Path) -> None:
    """前の回が書いた読み込み方が、いまの対策を持っていなければ、わきへよける。"""
    from r10 import loadsets

    path = root / loadsets.FOLDER / "inkling-safe.json"
    if path.exists() and "--no-cache-prompt" not in path.read_text(encoding="utf-8"):
        os.replace(path, path.with_suffix(".old"))
        print(f"前の回の読み込み方は使いません（{path.with_suffix('.old').name} に改名）", flush=True)


def write_safe(root: Path, change=safer) -> Path:
    """4 つの動かし方の読み込み方を変え、この PC の loadsets/ に書く（組み込みより先に使われる）。"""
    from r10 import loadsets

    path = root / loadsets.FOLDER / "inkling-safe.json"
    path.parent.mkdir(exist_ok=True)
    kept = [change(loadsets.find(v, root)).as_json() for v in VARIANTS]
    path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 測る
# ---------------------------------------------------------------------------


def bring_in(old: Path) -> int:
    """いつもの r10 フォルダにある前の測定結果（点と記録だけ）を写す。元は変えない。"""
    from r10 import clickbench as cb

    count = 0
    for result in sorted((old / "runs" / "clickbench").glob("*/result.json")):
        to = cb.RUNS / result.parent.name
        if to.exists():
            continue
        to.mkdir(parents=True)
        for name in ("result.json", "records.jsonl"):
            if (result.parent / name).exists():
                shutil.copy2(result.parent / name, to / name)
        count += 1
    print(f"前の測定結果を {count} 回ぶん写しました")
    return count


def same_way(was: dict) -> bool:
    """その回の読み込み方が、いまの読み込み方と同じか。"""
    from r10 import loadsets

    now = loadsets.find(was["id"], ROOT)
    then = loadsets.LoadSet.of(was)
    return then is not None and then.server_args() == now.server_args() \
        and then.context == now.context


def finished(loadset_id: str, which: str, quick: bool) -> dict | None:
    """もう測り終えた、いちばん新しい回の点（続きからできるように）。"""
    from r10 import clickbench as cb

    for _folder, data in cb.runs():
        meta = data["meta"]
        if meta["loadset"]["id"] != loadset_id or not meta.get("complete") \
                or bool(meta.get("quick")) != quick or meta.get("bench") != cb.VERSION:
            continue
        if loadset_id in VARIANTS and not same_way(meta["loadset"]):
            continue  # 読み込み方を変える前の数字。速さが変わるので、測り直す
        if which == cb.POSTING and meta.get("set") != which:
            continue
        if which == cb.POSTING and meta.get("set_version") != cb.POSTING_VERSION:
            continue
        score = data["summary"].get(which)
        if score and score.get("n"):
            return score
    return None


class Fell(Exception):
    """測っている途中で llama-server が落ちた。"""


def how_it_ended() -> None:
    """落ちた llama-server の終了コードと、Windows が残した記録（どの部品で落ちたか）。読むだけ。"""
    from r10.judge import lifecycle

    manager = lifecycle._managers.get(URL)
    process = getattr(getattr(manager, "server", None), "process", None)
    code = process.poll() if process is not None else None
    if code is not None:
        print(f"  終了コード {code}（0x{code & 0xFFFFFFFF:08X}）", flush=True)
    if os.name != "nt":
        return
    query = "*[System[(EventID=1000)]] and *[EventData[Data='llama-server.exe']]"
    try:
        found = subprocess.run(["wevtutil", "qe", "Application", f"/q:{query}", "/c:6", "/rd:true",
                                "/f:xml"], capture_output=True, timeout=30).stdout
        lines = windows_events(found.decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 - 記録が読めなくても、測るほうは続ける
        lines = [f"読めませんでした: {exc}"]
    print("  Windows の記録（新しい順、時刻は UTC）: " + ("" if lines else "ありません"), flush=True)
    print("\n".join(f"  | {line}" for line in lines), flush=True)


def windows_events(xml: str) -> list[str]:
    """1 件を 1 行に: 時刻・アプリと版・落ちた部品と版・例外の番号・部品の中の位置。"""
    lines = []
    for event in re.findall(r"<Event .*?</Event>", xml, re.S):
        when = re.search(r"SystemTime=['\"]([^'\"]+)", event)
        data = re.findall(r"<Data(?: [^>]*)?>([^<]*)</Data>", event)
        lines.append(" ".join([when[1][:19] if when else "?", *data[:8]])[:240])
    return lines


def last_words(title: str, lines: int = 25) -> None:
    """llama-server の記録の終わり。落ちたわけは、ここにしか残らない（次に起こすと流れる）。"""
    from r10 import clickbench as cb
    from r10.judge.server import Server, Settings

    path = Server(Settings(url=URL)).log_file()
    if not path.exists():
        print(f"{title}: 記録がありません（{path}）", flush=True)
        return
    keep = cb.RUNS / "server-logs" / f"{time.strftime('%Y%m%d-%H%M%S')}.log"
    keep.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, keep)
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"── {title}（{keep}）", flush=True)
    print("\n".join("  | " + line[:200] for line in text[-lines:]), flush=True)
    how_it_ended()
    print("──", flush=True)


def still_up(loadset, folder: Path) -> None:
    """測り終えてもモデルが答えるか。途中で落ちた回は、残りが全部外れに見えるので数えない。"""
    from r10.judge.backend import JudgeUnavailable

    try:
        wake(loadset)
    except JudgeUnavailable as exc:
        (folder / "result.json").rename(folder / "broken.json")
        print(f"✗ {loadset.id} の途中でモデルが落ちました。この回は数えません　{gpu_used()}", flush=True)
        last_words("落ちた llama-server の記録の終わり")
        raise Fell(str(exc)) from exc


def pick(scores: dict[str, dict]) -> str:
    """いちばん当たった動かし方。1 問差までは同じとみなして、速いほうを採る。"""
    top = max(s["hits"] for s in scores.values())
    return min((i for i, s in scores.items() if s["hits"] >= top - 1),
               key=lambda i: scores[i]["sec_mean"])


def cmd_measure(args) -> int:
    from r10.judge.backend import JudgeUnavailable

    try:
        return measure_all(args)
    except JudgeUnavailable as exc:
        print(f"✗ モデルが立ち上がりませんでした: {exc}")
        return 1
    except Fell as exc:
        print(f"✗ 落ちたので止めました。測り終えた分は残っています: {exc}")
        return 1


def try_variants(one) -> dict[str, dict]:
    """4 つの動かし方を 17 問ずつ。落ちたら GPU を空けて全部やり直し、それでも落ちるものは外す。

    読み込み方の違うものどうしは速さを比べられないので、変えるときは 4 つとも変える。
    もう ``careful`` で動かしているなら、変えるものは無い。
    """
    from r10 import clickbench as cb
    from r10 import loadsets

    scores: dict[str, dict] = {}
    already = "off" in loadsets.find(VARIANTS[0], ROOT).extra
    for spacious in ((True,) if already else (False, True)):
        scores, fell = {}, []
        for variant in VARIANTS:
            try:
                if score := one(variant, cb.POSTING, quick=True):
                    scores[variant] = score
            except Fell:
                fell.append(variant)
                if not spacious:
                    break
        if not fell or spacious:
            if fell:
                print(f"－ 落ちるので外した動かし方: {'・'.join(fell)}", flush=True)
            break
        print(f"→ 読み込み方を変えて、4 つとも測り直します: {write_safe(ROOT, careful)}", flush=True)
    return scores


def measure_all(args) -> int:
    from r10 import clickbench as cb
    from r10 import loadsets
    from r10.judge.lifecycle import job_scope

    def one(loadset_id: str, which: str, quick: bool = False) -> dict | None:
        done = finished(loadset_id, which, quick)
        label = f"{loadset_id}・{which}{'（手早く）' if quick else ''}"
        if done:
            print(f"✓ 測定済み {label}: {done['hits']}/{done['n']}・{done['sec_mean']} 秒", flush=True)
            return done
        loadset = cb.ocr_loadset() if loadset_id == cb.OCR else loadsets.find(loadset_id, ROOT)
        if loadset_id != cb.OCR:
            if loadset is None or loadset.resolve() is None:
                print(f"－ この PC にモデルが無いので飛ばす: {label}", flush=True)
                return None
            if not turn(args):
                raise SystemExit(1)
        clock = time.perf_counter()
        with job_scope():
            if loadset_id != cb.OCR:
                wake(loadset)
            folder = cb.measure(loadset, which=which, only="point", quick_only=quick, url=URL,
                                log=lambda m: print(f"  {m}", flush=True))
            if loadset_id != cb.OCR:
                still_up(loadset, folder)
        done = finished(loadset_id, which, quick)
        if done is None:
            raise SystemExit(f"✗ {label} を測りきれませんでした。runs/clickbench を見てください")
        print(f"✓ {label}: {done['hits']}/{done['n']}・1 か所 {done['sec_mean']} 秒"
              f"（全体 {(time.perf_counter() - clock) / 60:.0f} 分）", flush=True)
        return done

    if args.reuse:
        bring_in(args.reuse)
    quick = {} if getattr(args, "rivals_only", False) else try_variants(one)
    best = None
    while quick and best is None:
        best = pick(quick)
        print(f"→ 動かし方は {best} を採る")
        try:
            one(best, cb.POSTING)
        except Fell:
            print(f"－ 66 問の途中で落ちたので外す: {best}", flush=True)
            del quick[best]
            best = None
    if best is None:
        print("✗ Inkling 2 Mini は測りきれませんでした。比べる相手だけ測っておきます", flush=True)
    for rival in RIVALS:
        one(rival, cb.POSTING)
    if best:
        try:
            one(best, cb.STANDARD)
        except Fell:
            print(f"－ {best} は標準の 135 問の途中で落ちました。66 問の数字は残っています", flush=True)
    for rival in RIVALS[1:] if best else ():  # 前に測ったものがあれば、そのまま使う
        if args.all or finished(rival, cb.STANDARD, False):
            one(rival, cb.STANDARD)
        else:
            print(f"－ {rival} の標準 135 問は、この PC に前の結果がありません（--all で測る）")
    cb.write_index()
    page = cb.write_scoreboard()
    print("\n" + cb.scoreboard_text() + f"\n\n表: {page}")
    return 0 if best else 1


def cmd_all(args) -> int:
    """落として、試して、測る。人が見ていなくても、毎日の仕事をじゃませずに終わりまで進む。"""
    args.wait = True
    last_words("前の回の llama-server の記録の終わり")
    if code := cmd_get(args):
        return code
    drop_old_ways(ROOT)
    args.safe = False
    if cmd_try(args):
        print(f"→ 読み込み方を変えて、もう一度試します: {write_safe(ROOT, careful)}", flush=True)
        if cmd_try(args):
            args.safe = True
            args.rivals_only = bool(cmd_try(args))
    return cmd_measure(args)


def cmd_remove(_args) -> int:
    print(f"消すときは、この 2 つのフォルダを消すだけで元どおりです:\n  {MODEL_DIR}\n  {LLAMA_DIR}")
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # 測る間だけモデルを起こし、1 つ終わるごとに必ず落とす（GPU を返す）
    os.environ["R10_GPU_LIFECYCLE"] = "on-demand"
    parser = argparse.ArgumentParser(description="Inkling 2 Mini を入れて測る")
    sub = parser.add_subparsers(dest="do", required=True)
    sub.add_parser("check").set_defaults(run=cmd_check)
    get = sub.add_parser("get")
    get.add_argument("--yes", action="store_true", help="利用者の許可を取った")
    get.set_defaults(run=cmd_get)
    first = sub.add_parser("try")
    first.add_argument("--safe", action="store_true", help="文字化けするとき: 遅いが確かな読み込み方")
    first.set_defaults(run=cmd_try)
    measure = sub.add_parser("measure")
    measure.add_argument("--all", action="store_true", help="比べる相手の標準 135 問も、無ければ測る")
    measure.add_argument("--reuse", type=Path, help="前の測定結果がある、いつもの r10 フォルダ")
    measure.set_defaults(run=cmd_measure)
    whole = sub.add_parser("all")
    whole.add_argument("--yes", action="store_true", help="利用者の許可を取った")
    whole.add_argument("--all", action="store_true", help="measure の --all と同じ")
    whole.add_argument("--reuse", type=Path, help="measure の --reuse と同じ")
    whole.set_defaults(run=cmd_all)
    sub.add_parser("remove").set_defaults(run=cmd_remove)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except OSError as exc:  # つながらない・ディスクに書けない
        print(f"✗ {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
