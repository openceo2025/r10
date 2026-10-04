"""画面の隅に R10 のペットを出す。インストールしていなくても、ここから動く。

    python pet.py

`pip install -e .` を済ませてあるなら `python -m r10.cli pet` でも同じ。
クリックで聞きはじめ、もう一度クリックで送る。右クリックで文字で頼む・モデルの切り替えなど。
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))

from r10.pet.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main([str(HERE), *sys.argv[1:]]))
