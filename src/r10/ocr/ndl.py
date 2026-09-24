"""NDLOCR-Lite — the National Diet Library's Japanese OCR, run in-process.

Measured on the practice attendance screen captured at **100% browser zoom**,
which is the size real business systems actually render at and the size that
defeats Windows OCR:

    target            NDLOCR   Windows OCR
    勤務表(当月)         YES      -
    09:00 / 18:15     YES      -
    管理集計一覧          YES      -
    43:33/45:00       YES      -
    本確 / 未処理        YES      YES (as 禾処埋 / -本石寉)
                      22/23    14/23

Reading the whole page back through r10's own row grouping produced every
table, every cell, in the right row — at a zoom where Windows OCR needed the
browser enlarged to 200% before it could see the buttons at all.  That removes
the most awkward operational constraint in the project (docs/DECISIONS.md
D-013), which is why this engine is preferred when it is installed.

It is not the default-by-absence, though: it needs a checkout and ~100MB of
ONNX models, while Windows OCR needs nothing.  Point ``R10_NDLOCR_DIR`` at the
checkout, or install it at ``C:/tools/ndlocr-lite``.

Upstream: https://github.com/ndl-lab/ndlocr-lite
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from r10.ocr.base import OcrUnavailable
from r10.types import Box

ENV_DIR = "R10_NDLOCR_DIR"
# NDLOCR-Lite の中が import するもの（pyproject の ocr-ndl と揃える）。
NDL_MODULES = ("onnxruntime", "networkx", "lxml", "tqdm")


def _importable(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False
DEFAULT_DIRS = (
    r"C:\tools\ndlocr-lite",
    r"C:\tools\ndlocr_lite",
)
# Detection resizes to a square, so a wide screenshot loses horizontal detail.
# 1024 is what the bundled model was exported at.
DETECT_SIZE = 1024


def suggested_dir() -> Path:
    """r10 のフォルダの隣の ``tools/ndlocr-lite``。

    環境変数を立てなくても見つかる場所として、ここを既定の探し先に加えた。
    r10 を ``C:/Users/…/sato/R10`` に置いているなら
    ``C:/Users/…/sato/tools/ndlocr-lite`` になる（D-041）。
    """
    return Path(__file__).resolve().parents[4] / "tools" / "ndlocr-lite"


def find_install() -> Path | None:
    configured = os.environ.get(ENV_DIR)
    candidates = ([configured] if configured
                  else [*DEFAULT_DIRS, str(suggested_dir())])
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if (path / "src" / "ocr.py").exists():
            return path
    return None


class NdlOcr:
    name = "ndl"

    def __init__(self, install: str | Path | None = None, device: str = "cpu") -> None:
        self.install = Path(install) if install else None
        self.device = device
        self._parts: dict[str, Any] | None = None

    # -- availability -------------------------------------------------------

    def _root(self) -> Path | None:
        """An explicit path still has to look like a checkout to count."""
        if self.install is not None:
            return self.install if (self.install / "src" / "ocr.py").exists() else None
        return find_install()

    def available(self) -> tuple[bool, str]:
        root = self._root()
        if root is None:
            if self.install:
                where = str(self.install)
            elif os.environ.get(ENV_DIR):
                where = f"{ENV_DIR}={os.environ[ENV_DIR]}"
            else:
                where = f"{DEFAULT_DIRS[0]} / {suggested_dir()}"
            return (
                False,
                f"NDLOCR-Lite が見つかりません（{where} に src/ocr.py がありません）",
            )
        models = root / "src" / "model"
        missing = [
            name
            for name in ("deim-s-1024x1024.onnx",)
            if not (models / name).exists()
        ]
        if missing:
            return False, f"モデルがありません: {', '.join(missing)}"
        # NDLOCR-Lite が自分で import するものも、**ここで**確かめる。フォルダと
        # モデルだけ見て「使える」と言うと、自動選択で NDL が選ばれ、読む瞬間に
        # ``No module named 'networkx'`` で落ちた（会社の PC、D-054）。
        # 使えないと言えば、select() は次のエンジン（windows）に回る。
        lacking = [name for name in NDL_MODULES if not _importable(name)]
        if lacking:
            return False, (f"NDLOCR-Lite に要るものが入っていません: {', '.join(lacking)}"
                           '（pip install -e ".[ocr-ndl]"）')
        return True, f"NDLOCR-Lite ({root})"

    # -- loading ------------------------------------------------------------

    def _ensure(self) -> dict[str, Any]:
        if self._parts is not None:
            return self._parts
        usable, detail = self.available()
        if not usable:
            raise OcrUnavailable(detail)
        root = self._root()
        assert root is not None

        source = str(root / "src")
        if source not in sys.path:
            # Prepended because the checkout's modules import each other by
            # bare name (``from deim import DEIM``).
            sys.path.insert(0, source)

        import ocr as ndl_ocr  # type: ignore

        args = self._args(root)
        parts = {
            "module": ndl_ocr,
            "args": args,
            "detector": ndl_ocr.get_detector(args),
            "rec100": ndl_ocr.get_recognizer(args=args),
            "rec30": ndl_ocr.get_recognizer(args=args, weights_path=args.rec_weights30),
            "rec50": ndl_ocr.get_recognizer(args=args, weights_path=args.rec_weights50),
        }
        self._parts = parts
        return parts

    def _args(self, root: Path) -> SimpleNamespace:
        model = root / "src" / "model"
        config = root / "src" / "config"
        return SimpleNamespace(
            det_weights=str(model / "deim-s-1024x1024.onnx"),
            det_classes=str(config / "ndl.yaml"),
            det_score_threshold=0.2,
            det_conf_threshold=0.25,
            det_iou_threshold=0.2,
            rec_weights=str(
                model / "parseq-ndl-24x768-100-tiny-153epoch-tegaki3-r8data-202604.onnx"
            ),
            rec_weights30=str(
                model / "parseq-ndl-24x256-30-tiny-189epoch-tegaki3-r8data-202604.onnx"
            ),
            rec_weights50=str(
                model / "parseq-ndl-24x384-50-tiny-300epoch-tegaki3-r8data-202604.onnx"
            ),
            rec_classes=str(config / "NDLmoji.yaml"),
            device=self.device,
            # Tate-chu-yoko is for vertical newspaper text; a business screen
            # has none, and the wrapper costs time.
            enable_tcy=False,
            simple_mode=False,
            viz=False,
        )

    # -- recognition --------------------------------------------------------

    def read(self, image: Any) -> list[Box]:
        parts = self._ensure()
        module = parts["module"]

        import numpy as np

        frame = np.array(image.convert("RGB"))
        height, width = frame.shape[:2]

        detections = parts["detector"].detect(frame)
        if not detections:
            return []

        lines = self._lines(module, detections, parts, width, height)
        if not lines:
            return []

        crops = [
            module.RecogLine(
                frame[y : y + h, x : x + w, :], index, char_count
            )
            for index, (x, y, w, h, char_count) in enumerate(lines)
        ]
        # Returns the recognised strings ordered by line index, so they line
        # up positionally with `lines`.
        recognised = module.process_cascade(
            crops, parts["rec30"], parts["rec50"], parts["rec100"]
        )

        boxes: list[Box] = []
        for (x, y, w, h, _), text in zip(lines, recognised):
            text = (text or "").strip()
            if not text:
                continue
            boxes.append(Box(text, int(x), int(y), max(1, int(w)), max(1, int(h))))
        # Line-level boxes already: no run merging, unlike Windows OCR's
        # per-character output.
        return sorted(boxes, key=lambda b: (b.y, b.x))

    def _lines(self, module, detections, parts, width: int, height: int):
        """Turn detections into line rectangles, via the upstream XML step.

        The XML round-trip is kept because that is where the checkout applies
        its reading-order and line-merging logic; skipping it changes which
        fragments end up in one line.
        """
        import xml.etree.ElementTree as ET

        classes = list(parts["detector"].classes.values())
        grouped: list[dict] = [dict(), dict()]
        grouped[0][0] = []
        for index in range(17):
            grouped[1][index] = []
        for det in detections:
            xmin, ymin, xmax, ymax = det["box"]
            if det["class_index"] == 0:
                grouped[0][0].append([xmin, ymin, xmax, ymax])
            grouped[1][det["class_index"]].append(
                [xmin, ymin, xmax, ymax, det["confidence"], det["pred_char_count"]]
            )

        xml = module.convert_to_xml_string3(width, height, "screen.png", classes, grouped)
        root = ET.fromstring("<OCRDATASET>" + xml + "</OCRDATASET>")
        module.eval_xml(root, logger=None)

        lines = []
        for element in root.findall(".//LINE"):
            x = int(element.get("X"))
            y = int(element.get("Y"))
            w = int(element.get("WIDTH"))
            h = int(element.get("HEIGHT"))
            try:
                char_count = float(element.get("PRED_CHAR_CNT"))
            except (TypeError, ValueError):
                char_count = 100.0
            if w > 0 and h > 0:
                lines.append((x, y, w, h, char_count))

        if not lines:
            for det in detections:
                xmin, ymin, xmax, ymax = det["box"]
                w, h = int(xmax - xmin), int(ymax - ymin)
                if w > 0 and h > 0:
                    lines.append((int(xmin), int(ymin), w, h, det["pred_char_count"]))
        return lines
