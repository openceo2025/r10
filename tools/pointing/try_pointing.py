"""押す場所を、モデルに座標で直接言わせたら当たるか（D-072 の実験）。

**いまはクリック性能テスト（`python -m r10.cli clickbench`、D-073）を使う。** この道具で
作った正解の四角は、右に寄った部品で 16px 左にずれていた（Chrome が四角を取るときだけ
表示幅を 1904 にしていた）。記録のために残してある。

D-059 では「座標は言わせない、4 分割を選ばせる」と決めた。その前提を測り直す。

    python tools/pointing/try_pointing.py build            # 正解つきの画面を作る
    python tools/pointing/try_pointing.py run gemma-4-E4B  # 1 モデルを立てて全問
    python tools/pointing/try_pointing.py report           # 表にする

画面は 2 種類:

* ``pages/*.html`` を Chrome（headless）で 1920×1080 に描いたもの。正解の四角は
  DOM から取るので正確（``data-t`` を付けた要素）
* 実画面のスクリーンショット。正解は人が四角で書いた ``targets.json``。
  中身が私物なのでリポジトリには入れない（``runs/pointing/`` に置く）

答え方（style）は 3 つ試す:

``px``   画像の画素で {"x":…, "y":…}
``k``    左上 (0,0)・右下 (1000,1000) で {"x":…, "y":…}
``box``  左上 (0,0)・右下 (1000,1000) で {"bbox_2d": [x1, y1, x2, y2]}（Qwen-VL の形）

当たり = 答えた点が正解の四角の中。
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BENCH = ROOT / "runs" / "pointing"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
LLAMA = Path(r"C:\tools\llama.cpp\llama-server.exe")
PORT = 8091
W, H = 1920, 1080

MODELS = {
    "gemma-4-E4B": ("~/.cache/lm-studio/models/lmstudio-community/gemma-4-E4B-it-GGUF/"
                    "gemma-4-E4B-it-Q4_K_M.gguf", "mmproj-gemma-4-E4B-it-BF16.gguf", "gpu"),
    "gemma-4-12B": ("~/.cache/lm-studio/models/lmstudio-community/gemma-4-12B-it-QAT-GGUF/"
                    "gemma-4-12B-it-QAT-Q4_0.gguf", "mmproj-gemma-4-12B-it-QAT-BF16.gguf", "gpu"),
    "gemma-4-26B-A4B": ("~/.cache/lm-studio/models/lmstudio-community/gemma-4-26B-A4B-it-GGUF/"
                        "gemma-4-26B-A4B-it-Q4_K_M.gguf", "mmproj-gemma-4-26B-A4B-it-BF16.gguf", "fit"),
    "Qwen3.6-35B-A3B": ("~/.cache/lm-studio/models/lmstudio-community/Qwen3.6-35B-A3B-GGUF/"
                        "Qwen3.6-35B-A3B-Q4_K_M.gguf", "mmproj-Qwen3.6-35B-A3B-BF16.gguf", "fit"),
    "Qwen3.6-27B": ("~/.cache/lm-studio/models/lmstudio-community/Qwen3.6-27B-GGUF/"
                    "Qwen3.6-27B-Q4_K_M.gguf", "mmproj-Qwen3.6-27B-BF16.gguf", "fit"),
    "Qwen3.8-Flash-Next": ("C:/tools/models/unsloth/Qwen3.8-Flash-Next-GGUF/UD-Q2_K_XL/"
                           "Qwen3.8-Flash-Next-UD-Q2_K_XL-00001-of-00003.gguf",
                           "../mmproj-F16.gguf", "fit"),
}

PAGE_TARGETS = {
    "gyomu": {
        "bell": "右上の通知（ベル）のアイコン",
        "help": "右上のヘルプ（？）のアイコン",
        "logout": "「ログアウト」ボタン",
        "yukyu": "左のメニューの「有給申請」",
        "target_date": "対象日の入力欄",
        "daily": "「日次計算」ボタン",
        "monthly": "「月次確定」ボタン",
        "print": "印刷のアイコンボタン",
        "csv": "CSV 出力（ダウンロード）のアイコンボタン",
        "chk_1002": "10/2 の行の選択チェックボックス",
        "detail_1002": "10/2 の行の「詳細」リンク",
        "page3": "ページ送りの「3」",
        "ot_pending": "時間外勤務申請(残業)の、申請中の件数「1」",
    },
    "sns": {
        "nav_notify": "左のメニューの「通知」",
        "nav_profile": "左のメニューの「プロフィール」",
        "nav_post": "左のメニューの「ポストする」ボタン",
        "settings": "「ホーム」の見出しの右にある歯車（設定）のアイコン",
        "composer": "「いまどうしてる？」の投稿欄",
        "attach_image": "投稿欄の下の、画像を添付するアイコン",
        "emoji": "投稿欄の下の絵文字のアイコン",
        "compose_post": "投稿欄の右下の「ポストする」ボタン",
        "reply_2": "鈴木一郎さんの投稿の返信アイコン",
        "repost_2": "鈴木一郎さんの投稿のリポストアイコン",
        "like_2": "鈴木一郎さんの投稿のいいね（ハート）",
        "share_3": "ニュース速報の投稿の共有アイコン",
        "search_box": "右上の検索欄",
        "follow_mika": "料理研究家ミカの「フォロー」ボタン",
    },
    "dialog": {
        "dlg_close": "ダイアログの右上の閉じる（×）",
        "dlg_dontask": "「今後このメッセージを表示しない」のチェックボックス",
        "dlg_save": "ダイアログの「保存」ボタン",
        "dlg_nosave": "ダイアログの「保存しない」ボタン",
        "dlg_cancel": "ダイアログの「キャンセル」ボタン",
    },
}

RECTS = """
<script>
addEventListener("load", () => {
  const out = {};
  for (const el of document.querySelectorAll("[data-t]")) {
    const r = el.getBoundingClientRect();
    out[el.dataset.t] = [Math.round(r.left), Math.round(r.top),
                         Math.round(r.right), Math.round(r.bottom)];
  }
  const pre = document.createElement("pre");
  pre.id = "__rects";
  pre.style.cssText = "position:absolute;left:-99999px;top:0";
  pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
});
</script>
"""


# ---------------------------------------------------------------------------
# 作る
# ---------------------------------------------------------------------------


def chrome(args: list[str], profile: Path) -> subprocess.CompletedProcess:
    # Edge の headless はこの PC では何も返さなかった（2026-10-03）。Chrome を使う。
    return subprocess.run(
        [str(CHROME), "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
         "--force-device-scale-factor=1", f"--window-size={W},{H}",
         f"--user-data-dir={profile}", "--virtual-time-budget=2000", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def build() -> None:
    BENCH.mkdir(parents=True, exist_ok=True)
    spec = load_spec()
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp) / "chrome"
        for page, targets in PAGE_TARGETS.items():
            html = (HERE / "pages" / f"{page}.html").read_text(encoding="utf-8")
            work = Path(tmp) / f"{page}.html"
            work.write_text(html.replace("</body>", RECTS + "</body>"), encoding="utf-8")
            shot = BENCH / f"{page}.png"
            chrome([f"--screenshot={shot}", work.as_uri()], profile)
            dom = chrome(["--dump-dom", work.as_uri()], profile).stdout
            found = re.search(r'<pre id="__rects"[^>]*>(.*?)</pre>', dom, re.S)
            if not found:
                raise SystemExit(f"{page}: 四角が取れませんでした")
            rects = json.loads(found.group(1).replace("&quot;", '"'))
            spec[page] = {"image": shot.name,
                          "targets": [{"id": k, "say": say, "box": rects[k]}
                                      for k, say in targets.items()]}
            print(f"{page}: {len(targets)} か所")
    (BENCH / "targets.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1),
                                        encoding="utf-8")


def load_spec() -> dict:
    path = BENCH / "targets.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


# ---------------------------------------------------------------------------
# 聞く
# ---------------------------------------------------------------------------


def prompt(style: str, say: str) -> str:
    head = f"これはパソコンの画面（{W}×{H} ピクセル）です。次のものをクリックしたいです: {say}\n"
    if style == "px":
        return head + ("それの真ん中の位置を、画像の左上を (0,0)、右下を "
                       f"({W},{H}) としたピクセル座標で答えてください。"
                       '{"x": 整数, "y": 整数} の JSON だけを書いてください。')
    if style == "k":
        return head + ("それの真ん中の位置を、画像の左上を (0,0)、右下を (1000,1000) とした"
                       '座標で答えてください。{"x": 整数, "y": 整数} の JSON だけを書いてください。')
    if style == "box":
        return head + ("それを囲む四角を、画像の左上を (0,0)、右下を (1000,1000) とした座標で"
                       '答えてください。{"bbox_2d": [x1, y1, x2, y2]} の JSON だけを書いてください。')
    raise ValueError(style)


# 答えの読み方。問うた形と答えた形がずれることがある——gemma-4 は「ピクセルで」と
# 言っても 0〜1000 で答え、四角は [y1, x1, y2, x2] の順で返した（PaliGemma の流儀）。
# だから採点は答えをいくつかの読み方で読み、問うた形ごとに並べる。
READINGS = {"px": ("px", "k"), "k": ("k", "px"), "box": ("box", "boxyx")}
# 本体の探し方で測った行は、点がそのまま入っている。


def parse(reading: str, text: str) -> tuple[float, float] | None:
    # 「bbox_2d」の 2 を数に数えない。
    numbers = [float(n) for n in re.findall(r"(?<![A-Za-z_])-?\d+(?:\.\d+)?", text)]
    if reading in ("box", "boxyx"):
        if len(numbers) < 4:
            return None
        a, b, c, d = numbers[:4]
        if reading == "boxyx":
            a, b, c, d = b, a, d, c
        return (a + c) / 2 * W / 1000, (b + d) / 2 * H / 1000
    if len(numbers) < 2:
        return None
    x, y = numbers[:2]
    if reading == "k":
        return x * W / 1000, y * H / 1000
    return x, y


def ask(png: bytes, text: str, limit: int = 80) -> tuple[str, float]:
    body = {
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(png).decode()}},
            {"type": "text", "text": text}]}],
        "temperature": 0.0,
        "max_tokens": limit,
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "none"},
    }
    request = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=900) as answer:
        found = json.loads(answer.read().decode("utf-8"))
    took = time.perf_counter() - started
    message = (found.get("choices") or [{}])[0].get("message") or {}
    return str(message.get("content") or "").strip(), took


def serve(name: str, extra: list[str]) -> subprocess.Popen:
    model, mmproj, how = MODELS[name]
    model_path = Path(model).expanduser()
    mmproj_path = (model_path.parent / mmproj).resolve()
    args = [str(LLAMA), "-m", str(model_path), "--mmproj", str(mmproj_path),
            "--port", str(PORT), "-c", "16384", "--no-webui", *extra]
    args += ["-ngl", "99"] if how == "gpu" else ["--fit", "on"]
    log = open(BENCH / f"server-{name}.log", "w", encoding="utf-8")
    process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 1800
    while time.time() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"{name}: llama-server が落ちました（{log.name}）")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=3) as r:
                if r.status == 200:
                    return process
        except OSError:
            pass
        time.sleep(2)
    process.kill()
    raise SystemExit(f"{name}: 立ち上がりませんでした")


def run(name: str, styles: list[str], extra: list[str], tag: str) -> None:
    spec = load_spec()
    if not spec:
        raise SystemExit("先に build してください")
    started = time.time()
    process = serve(name, extra)
    print(f"{name}: 立ち上げ {time.time() - started:.0f} 秒")
    out = BENCH / f"result-{name}{tag}.jsonl"
    try:
        with out.open("w", encoding="utf-8") as sink:
            for page, entry in spec.items():
                png = (BENCH / entry["image"]).read_bytes()
                for target in entry["targets"]:
                    for style in styles:
                        try:
                            text, took = ask(png, prompt(style, target["say"]))
                        except OSError as exc:
                            text, took = f"ERROR {exc}", 0.0
                        point = parse(style, text)  # 走らせている間は問うた形で読む
                        hit = bool(point) and inside(point, target["box"])
                        row = {"model": name + tag, "page": page, "id": target["id"],
                               "style": style, "answer": text[:120], "point": point,
                               "box": target["box"], "hit": hit, "sec": round(took, 2),
                               "dist": distance(point, target["box"])}
                        sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                        sink.flush()
                        print(f"  {'o' if hit else 'x'} {page}/{target['id']:<14} {style:<3} "
                              f"{took:5.1f}s  {text[:60]!r}")
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()


def run_pointer(name: str, method: str, style: str, check: bool, extra: list[str],
                tag: str, zooms: int = 1) -> None:
    """本体の探し方（:class:`r10.loop.pointer.Pointer`）をそのまま測る。"""
    sys.path.insert(0, str(ROOT / "src"))
    from PIL import Image

    from r10.judge.backend import Llama
    from r10.loop.brain import Brain
    from r10.loop.pointer import Pointer

    spec = load_spec()
    started = time.time()
    process = serve(name, extra)
    print(f"{name}: 立ち上げ {time.time() - started:.0f} 秒")
    pointer = Pointer(Brain(Llama(f"http://127.0.0.1:{PORT}", timeout=900)),
                      method=method, style=style, check=check, zooms=zooms)
    label = f"{method}{zooms if zooms > 1 else ''}-{style}" + ("-check" if check else "")
    out = BENCH / f"result-{name}{tag}-{label}.jsonl"
    try:
        with out.open("w", encoding="utf-8") as sink:
            for page, entry in spec.items():
                image = Image.open(BENCH / entry["image"]).convert("RGB")
                for target in entry["targets"]:
                    clock = time.perf_counter()
                    try:
                        spot = pointer.find(image, target["say"])
                    except Exception as exc:  # noqa: BLE001
                        spot, error = None, str(exc)
                    else:
                        error = ""
                    took = time.perf_counter() - clock
                    point = spot.point if spot else None
                    hit = bool(point) and inside(point, target["box"])
                    row = {"model": name + tag, "page": page, "id": target["id"],
                           "style": label, "answer": json.dumps(point) + error[:80],
                           "point": point, "box": target["box"], "hit": hit,
                           "sure": spot.sure if spot else None, "sec": round(took, 2),
                           "dist": distance(point, target["box"])}
                    sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                    sink.flush()
                    sure ="" if not spot or spot.sure is None else f"{spot.sure:+.1f}"
                    print(f"  {'o' if hit else 'x'} {page}/{target['id']:<14} {took:5.1f}s "
                          f"{point} {sure}", flush=True)
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()


def inside(point, box) -> bool:
    x, y = point
    x1, y1, x2, y2 = box
    return x1 <= x <= x2 and y1 <= y <= y2


def distance(point, box) -> float | None:
    if not point:
        return None
    x1, y1, x2, y2 = box
    return round(((point[0] - (x1 + x2) / 2) ** 2 + (point[1] - (y1 + y2) / 2) ** 2) ** 0.5, 1)


# ---------------------------------------------------------------------------
# 表にする
# ---------------------------------------------------------------------------


def report() -> None:
    rows = []
    for path in sorted(BENCH.glob("result-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    spec = load_spec()
    boxes = {(page, t["id"]): t["box"] for page, e in spec.items() for t in e["targets"]}
    table: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        box = boxes.get((row["page"], row["id"]), row["box"])
        for reading in READINGS.get(row["style"], ("点",)):
            point = parse(reading, row["answer"]) if reading != "点" else row["point"]
            table.setdefault((row["model"], row["style"], reading), []).append(
                {**row, "point": point, "hit": bool(point) and inside(point, box),
                 "dist": distance(point, box)})
    pages = sorted({row["page"] for row in rows})
    print(f"{'モデル':<24}{'問い':<16}{'読み':<7}" + "".join(f"{p:>9}" for p in pages)
          + f"{'合計':>9}{'距離中央':>8}{'1問':>7}")
    for (model, style, reading), group in sorted(table.items()):
        cells = []
        for page in pages:
            mine = [r for r in group if r["page"] == page]
            cells.append(f"{sum(r['hit'] for r in mine)}/{len(mine)}" if mine else "-")
        dists = sorted(r["dist"] for r in group if r["dist"] is not None)
        median = dists[len(dists) // 2] if dists else float("nan")
        secs = sorted(r["sec"] for r in group)
        print(f"{model:<24}{style:<16}{reading:<7}" + "".join(f"{c:>9}" for c in cells)
              + f"{sum(r['hit'] for r in group):>5}/{len(group):<3}{median:>8.0f}"
              + f"{secs[len(secs) // 2]:>6.1f}s")


def draw(name: str) -> None:
    """答えた点を画面に描く（目で確かめる用）。"""
    from PIL import Image, ImageDraw
    spec = load_spec()
    path = BENCH / f"result-{name}.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    for page, entry in spec.items():
        image = Image.open(BENCH / entry["image"]).convert("RGB")
        pen = ImageDraw.Draw(image)
        for target in entry["targets"]:
            pen.rectangle(target["box"], outline="#00aa00", width=2)
        for row in rows:
            if row["page"] != page or not row["point"]:
                continue
            x, y = row["point"]
            colour = "#00aa00" if row["hit"] else "#ff0000"
            pen.ellipse([x - 6, y - 6, x + 6, y + 6], outline=colour, width=3)
            pen.text((x + 8, y - 6), f"{row['id']}:{row['style']}", fill=colour)
        image.save(BENCH / f"drawn-{name}-{page}.png")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    r = sub.add_parser("run")
    r.add_argument("model", choices=sorted(MODELS))
    r.add_argument("--styles", default="px,k,box")
    r.add_argument("--extra", default="", help="llama-server に足す引数（空白区切り）")
    r.add_argument("--tag", default="")
    r.add_argument("--method", default="", help="direct / zoom / quarters（本体の探し方で測る）")
    r.add_argument("--style", default="k", help="--method のときの答え方（k / box）")
    r.add_argument("--check", action="store_true", help="--method のとき、赤い丸で確かめる")
    r.add_argument("--zooms", type=int, default=1, help="--method zoom の拡大の段数")
    sub.add_parser("report")
    d = sub.add_parser("draw")
    d.add_argument("name")
    args = parser.parse_args()
    if args.cmd == "build":
        build()
    elif args.cmd == "run":
        if args.method:
            run_pointer(args.model, args.method, args.style, args.check, args.extra.split(),
                        args.tag, args.zooms)
        else:
            run(args.model, args.styles.split(","), args.extra.split(), args.tag)
    elif args.cmd == "report":
        report()
    else:
        draw(args.name)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
