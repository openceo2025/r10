"""RapidOCR (ONNX Runtime) — cross-platform fallback.

**Do not use this for Japanese with the bundled models.**  RapidOCR ships the
Chinese PP-OCR recognition model: kana comes back as unrelated glyphs
(``計算が完了しました`` → ``計算力完了LL左``) and simplified forms replace
Japanese ones (``勤務表`` → ``勤务表``).  Kanji-only strings mostly survive,
which makes the failure worse — it looks like it is working until a scenario
waits for a message containing kana.

It is kept for three reasons: it runs where Windows OCR does not, it is the
place a Japanese recognition model can be plugged in later
(``rec_model_path``), and having a second engine keeps the OCR layer honestly
pluggable rather than a Windows detail spread through the codebase.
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

    def available(self) -> tuple[bool, str]:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except Exception as exc:
            return False, f"rapidocr-onnxruntime が import できません: {exc}"
        return True, "RapidOCR（既定モデルは中国語。日本語のかなは読めない）"

    def _ensure(self) -> None:
        if self._engine is not None:
            return
        usable, detail = self.available()
        if not usable:
            raise OcrUnavailable(detail)
        from rapidocr_onnxruntime import RapidOCR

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

        result, _ = self._engine(np.array(source.convert("RGB")))
        boxes: list[Box] = []
        for item in result or []:
            quad, text, score = item[0], item[1], item[2]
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
