"""動かすのに要るものが揃っているかを、**先に**確かめる。

別のマシンで `python studio.py` を動かしたら、スキャンを押した瞬間に
`ModuleNotFoundError: No module named 'mss'` が出て、Tkinter のコールバックの
中だったので**画面には何も出ず**、コンソールにだけ traceback が流れた
（docs/DECISIONS.md D-035）。

足りないものは足りないと、押す前に、画面で言う。そして**直すコマンドをそのまま
出す**——「依存関係をインストールしてください」では、何を打てばいいか分からない。
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass

INSTALL = "pip install -e ."


@dataclass(frozen=True)
class Need:
    module: str  # import する名前
    package: str  # pip の名前
    why: str


CORE = (
    Need("mss", "mss", "画面を撮る"),
    Need("PIL", "Pillow", "画像を扱う"),
    Need("yaml", "PyYAML", "element.yaml を読む"),
    Need("pyautogui", "pyautogui", "マウスとキーボード"),
    Need("pyperclip", "pyperclip", "貼り付け"),
    Need("win32gui", "pywin32", "ウィンドウを掴む"),
    Need("cv2", "opencv-python-headless", "画像で指す（image:）"),
    Need("numpy", "numpy", "画像で指す（image:）"),
)


def missing(needs=CORE) -> list[Need]:
    out: list[Need] = []
    for need in needs:
        try:
            if importlib.util.find_spec(need.module) is None:
                out.append(need)
        except (ImportError, ValueError):
            out.append(need)
    return out


def report(gaps: list[Need]) -> str:
    """人が読んで、そのまま直せる文にする。"""
    if not gaps:
        return ""
    lines = ["r10 を動かすのに足りないものがあります。", ""]
    for need in gaps:
        lines.append(f"  ・{need.package}  — {need.why}")
    lines += ["", "リポジトリの場所で、これを実行してください:", "", f"    {INSTALL}", ""]
    lines.append("（そのあと r10 を開き直してください）")
    return "\n".join(lines)
