"""管理画面を開く。インストールしていなくても、ここから動く。

    python studio.py

`pip install -e .` を済ませてあるなら `python -m r10.cli studio` でも同じ。
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))

from r10.studio.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main([str(HERE), *sys.argv[1:]]))
