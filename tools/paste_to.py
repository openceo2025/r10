"""ChatGPT の返事をクリップボードから、そのままフォルダに書き込む。

チャットの回答をファイルにする工程が、この道具立ての中で一番つまらない。
メモ帳を開いて、文字コードを選んで、拡張子を間違える。そこで詰まると
「ChatGPT に作らせる」という本題まで届かない。

    python tools/paste_to.py programs/日課
    python tools/paste_to.py elements/codex/朝の確認

置き場所から中身の種類を決める（``programs/`` なら ``program.r10``、
``elements/`` なら ``element.yaml``）。``--name`` で明示もできる。

コードブロックの ``` は剥がす。ChatGPT の「コピー」ボタンは中身だけを
くれるが、手で選択すると柵ごと付いてくるため。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from r10.studio.model import strip_fence  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def file_name(folder: Path, given: str | None) -> str:
    if given:
        return given
    parts = folder.resolve().relative_to(ROOT).parts if folder.is_absolute() else folder.parts
    if parts and parts[0] == "elements":
        return "element.yaml"
    return "program.r10"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", help="書き込み先のフォルダ（無ければ作る）")
    parser.add_argument("--name", help="ファイル名を明示する")
    parser.add_argument("--force", action="store_true", help="既存を上書きする")
    args = parser.parse_args(argv)

    try:
        import pyperclip
    except ImportError:
        print("pyperclip が要ります: pip install pyperclip", file=sys.stderr)
        return 2

    body = strip_fence(pyperclip.paste() or "")
    if not body.strip():
        print("クリップボードが空です。ChatGPT の回答をコピーしてから実行してください",
              file=sys.stderr)
        return 1

    folder = Path(args.folder)
    if not folder.is_absolute():
        folder = ROOT / folder
    target = folder / file_name(Path(args.folder), args.name)

    if target.exists() and not args.force:
        print(f"既にあります: {target}\n  上書きするなら --force", file=sys.stderr)
        return 1

    folder.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    print(f"書きました  {target}  ({len(body.splitlines())} 行)")

    # 実行要素なら、その場で書式を検査して問題を並べる。チャットに戻る前に
    # 直せるものはここで分かった方がいい。
    if target.name == "element.yaml":
        try:
            from r10.engine import load_scenario, validate

            problems = validate(load_scenario(target))
        except Exception as exc:  # 読めない YAML もここに来る
            print(f"  ! 読めません: {exc}")
            return 0
        for problem in problems:
            print(problem)
        if not problems:
            print("  書式に問題はありません")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
