"""別の PC に持っていく zip を作る。**向こうの仕事を上書きしない形で。**

会社の PC と開発機を行き来するための道具。r10 そのもの（src / docs / tests /
fixtures / tools）だけを詰めて、**その PC で作ったものは 1 つも入れない**。

    programs/    その PC で作った業務
    elements/    その PC で作ったスキルと、撮った画像
    sessions/    その日のパンくず
    runs/ logs/  実行の記録
    proposals/   承認待ち

この 5 つを外してあるので、**向こうのフォルダにそのまま上書き展開してよい**。
自分のスキルが消えるかどうかを毎回心配しなくて済む、というのがこの道具の
全部。

詰めるのは **git が追跡しているファイルの現在の内容**。未コミットの変更も入る。
未追跡ファイル、`__pycache__`、`*.egg-info` は入らない。変更があれば警告が出る。

    python tools/pack.py
    python tools/pack.py --out D:/usb/r10.zip
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# その PC のものだから運ばない。上書きしても消えないように。
THEIRS = ("programs/", "elements/", "sessions/", "runs/", "logs/", "proposals/")


def tracked() -> list[str]:
    # 日本語の名前を git は既定で "æ…" と引用して返す。そのまま使うと
    # そのファイルが「無い」ことになり、**黙って zip から落ちていた**
    # （テスト用の作業場所の 34 本）。引用させず、NUL 区切りで受ける。
    got = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "-z"],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if got.returncode != 0:
        raise SystemExit("git ls-files に失敗しました。git のある場所で実行してください")
    return [name for name in got.stdout.split("\0") if name.strip()]


def dirty() -> list[str]:
    got = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8")
    return [line for line in got.stdout.splitlines() if line.strip()]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="",
                        help="書き出す先（既定: r10 の隣に r10-日付.zip）")
    parser.add_argument("--all", action="store_true",
                        help="その PC で作ったものも一緒に詰める（引っ越し用）")
    args = parser.parse_args()

    out = Path(args.out) if args.out else ROOT.parent / f"r10-{date.today():%Y%m%d}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)

    files = tracked()
    if not args.all:
        files = [f for f in files if not f.startswith(THEIRS)]

    changes = dirty()
    if changes:
        # 2026-10-06、会社PCへ運ぶZIPを照合すると、追跡済みの未コミット変更も入っていた。
        # 実際に読むのは作業中のファイルなので、除外するのは未追跡ファイルだと知らせる。
        print("⚠ 未コミットの変更があります。追跡済みは現在の内容を梱包し、未追跡は含めません:")
        for line in changes[:10]:
            print("   ", line)
        print()

    missing: list[str] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zipped:
        for name in files:
            source = ROOT / name
            if source.exists():
                zipped.write(source, f"r10/{name}")
            else:
                missing.append(name)
    if missing:
        print(f"⚠ 追跡しているのに見つからないファイルが {len(missing)} 本あります（入っていません）:")
        for name in missing[:10]:
            print("   ", name)

    size = out.stat().st_size
    print(f"{out}  （{len(files) - len(missing)} ファイル / {size / 1024:.0f} KB）")
    if not args.all:
        print("入れていないもの: " + "、".join(THEIRS))
        print("→ 向こうの r10 フォルダに**そのまま上書き展開**して大丈夫です")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
