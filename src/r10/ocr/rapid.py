"""RapidOCR — PP-OCRv6 を載せた、3 つ目のエンジン。

**日本語を読める。** 以前ここには「日本語には使うな」と書いてあった
（docs/DECISIONS.md D-011）。それは古い `rapidocr-onnxruntime` が中国語の
PP-OCR モデルを積んでいたからで、かなが別の字に化けた。**新しい `rapidocr`
3.x は既定が PP-OCRv6 で、日本語を読む**（D-036）。

実測（同じ 1920x700 の画面、r10 開発機）:

| | 拾えた数 | 時間 | 長い日本語の文 |
|---|---|---|---|
| windows | 61 | 0.5 秒 | 途中で切れる |
| ndl | 9 | 8.2 秒 | 読めるが数が少ない |
| **rapid (PP-OCRv6)** | 33 | 2.0 秒 | **ほぼ正確** |

どれが良いかは画面による。Windows OCR は短い語を細かく拾うのが得意で、
PP-OCRv6 は文としてまとまった日本語に強い。**決めつけずに、その画面で
読み比べる**（管理画面の「スキャン」→「読み比べる」）。

新旧どちらのパッケージでも動くようにしてある。新しい方（`rapidocr`）を
優先する。
"""

from __future__ import annotations

from typing import Any

from r10.ocr.base import OcrUnavailable, merge_runs
from r10.types import Box

DEFAULT_UPSCALE = 1.0


class RapidOcr:
    name = "rapid"

    def __init__(self, upscale: float = DEFAULT_UPSCALE, **options: Any) -> None:
        self.upscale = upscale
        self.options = options
        self._engine = None
        self.modern = False

    def available(self) -> tuple[bool, str]:
        import importlib.util

        if importlib.util.find_spec("rapidocr") is not None:
            return True, "RapidOCR 3.x（PP-OCRv6・日本語対応）"
        if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
            return True, ("RapidOCR 1.x（旧モデル。日本語のかなが化ける。"
                          "pip install rapidocr で新しい方に替えてください）")
        return False, "rapidocr が import できません（pip install rapidocr）"

    def _ensure(self) -> None:
        if self._engine is not None:
            return
        usable, detail = self.available()
        if not usable:
            raise OcrUnavailable(detail)
        try:
            from rapidocr import RapidOCR

            self.modern = True
        except ImportError:
            from rapidocr_onnxruntime import RapidOCR

            self.modern = False
        self._engine = RapidOCR(**self.options)

    def read(self, image: Any) -> list[Box]:
        self._ensure()
        import numpy as np

        source = image
        if self.upscale and self.upscale != 1.0:
            from PIL import Image as PILImage

            source = image.resize(
                (int(image.width * self.upscale), int(image.height * self.upscale)),
                PILImage.LANCZOS,
            )

        raw = self._engine(np.array(source.convert("RGB")))
        if self.modern:
            # 3.x は RapidOCROutput（txts / boxes / scores の 3 本）
            # boxes は numpy 配列なので `or []` が使えない（真偽が曖昧になる）
            quads = getattr(raw, "boxes", None)
            texts = getattr(raw, "txts", None)
            scores = getattr(raw, "scores", None)
            items = ([] if quads is None or texts is None
                     else list(zip(quads, texts,
                                   scores if scores is not None else [1.0] * len(texts))))
        else:
            result = raw[0] if isinstance(raw, tuple) else raw
            items = [(item[0], item[1], item[2]) for item in (result or [])]

        boxes: list[Box] = []
        for quad, text, score in items:
            if not text:
                continue
            xs = [float(p[0]) for p in quad]
            ys = [float(p[1]) for p in quad]
            x, y = int(min(xs)), int(min(ys))
            w, h = int(max(xs) - min(xs)), int(max(ys) - min(ys))
            try:
                conf = float(score)
            except (TypeError, ValueError):
                conf = 1.0
            boxes.append(Box(text, x, y, max(1, w), max(1, h), conf))

        if self.upscale and self.upscale != 1.0:
            from r10.ocr.base import scale_boxes

            boxes = scale_boxes(boxes, self.upscale)
        # RapidOCR already returns phrases, but a table cell can still arrive
        # split; merging is harmless and keeps both engines' output shaped alike.
        return merge_runs(boxes)
