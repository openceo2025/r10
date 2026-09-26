"""Windows' built-in OCR engine, via WinRT.

This is r10's default on Windows, and the measurement that decided it is worth
recording.  On the same rendered sample, at 16px:

    正                   RapidOCR (既定モデル)   Windows OCR
    計算が完了しました      計算力完了LL左          計算が完了しました
    状態                  状熊                    状態
    実働                  (欠落)                  実働
    月次確定               月次定                  月次確定
    勤務表                 勤务表 (簡体字)          勤務表

RapidOCR's bundled recognition model is trained for Chinese; kana comes back as
noise and simplified forms replace Japanese ones.  No amount of fuzzy matching
recovers ``計算力完了LL左`` from ``計算が完了しました``.  Windows ships a
genuine Japanese recogniser and needs no model download, which also makes it
the better fit for a locked-down corporate machine.

Two implementation notes, both learned the hard way:

* Iterating a WinRT collection with Python's ``for`` segfaults this build of
  winsdk.  Every collection is walked with ``.size`` and ``.get_at(i)``.
* Japanese has no word breaks, so the engine returns one box per character.
  :func:`~r10.ocr.base.merge_runs` re-assembles them.
"""

from __future__ import annotations

import asyncio
import io
import threading
from concurrent.futures import Future
from typing import Any

from r10.ocr.base import OcrUnavailable, merge_runs, scale_boxes
from r10.types import Box

DEFAULT_LANGUAGE = "ja"
# Screen text is small; recognition of dense kanji improves markedly when the
# image is enlarged before it reaches the engine.
DEFAULT_UPSCALE = 2.0
# Enlarging is not a free improvement.  Measured on the practice system at two
# browser zoom levels:
#
#   12px glyphs (100% zoom): unreadable at 1.0, legible at 1.5-2.0
#   24px glyphs (200% zoom): everything found at 1.0; at 1.5 the buttons
#                            disappear, at 2.0 the dates go too
#
# So scale is run twice — once at 1:1, which is right whenever the text is
# already big enough, and once enlarged, which only contributes where the
# first pass found nothing.
# Enlarging helps small glyphs, but past roughly this area the engine's results
# get worse rather than better, so the factor is capped instead of being
# applied blindly.
MAX_PIXELS = 4_000_000
# 小さな絵だけに足す 3 回目の拡大率（上の read を参照）。
SMALL_UPSCALE = 4.0

# Windows OCR silently drops content from a large, busy image — on the practice
# system the whole-window pass returned the tables but none of the buttons, and
# skipped scattered cells in the middle of rows.  Handing the same pixels over
# as full-width horizontal bands recovers those, but drops a different set
# (the 対象日 label, some date cells).  Both passes are deterministic, so the
# fix is to run both and take the union: whatever one pass loses, the other
# tends to keep.  Bands overlap so a line on a seam is seen whole by one of them.
BAND_HEIGHT = 240
BAND_OVERLAP = 70


class _Loop:
    """A private event loop on its own thread.

    WinRT calls are asynchronous.  Creating a fresh loop per capture is both
    wasteful and, in this winsdk build, a source of crashes, so one long-lived
    loop serves every request and the caller simply blocks on the result.
    """

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="r10-winocr", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def submit(self, coro) -> Any:
        future: Future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result()


def _inside(box: Box, other: Box, pad: int = 2) -> bool:
    return (
        other.x - pad <= box.cx <= other.x1 + pad
        and other.y - pad <= box.cy <= other.y1 + pad
    )


def _overlaps(a: Box, b: Box) -> bool:
    """Do two boxes describe the same glyph?

    Centre containment rather than area overlap: at this stage the boxes are
    still one character each, and two passes place the same character a couple
    of pixels apart, which is far too little overlap for an area test to catch
    but plenty to produce ``計計算算がが`` once the runs are merged.
    """
    return _inside(a, b) or _inside(b, a)


def fill_gaps(primary: list[Box], extra: list[Box]) -> list[Box]:
    """Add only the boxes that cover pixels ``primary`` said nothing about.

    A plain union does not work: the two passes read the same word at slightly
    different coordinates, run merging then glues the copies together and
    ``対象日`` becomes ``対対象象日``.  Taking the second pass only where the
    first saw nothing keeps the recovery without the corruption.
    """
    kept = list(primary)
    for box in extra:
        if any(_overlaps(box, existing) for existing in kept):
            continue
        kept.append(box)
    return sorted(kept, key=lambda b: (b.y, b.x))


class WindowsOcr:
    name = "windows"

    def __init__(
        self,
        language: str = DEFAULT_LANGUAGE,
        upscale: float = DEFAULT_UPSCALE,
        band_height: int = BAND_HEIGHT,
        band_overlap: int = BAND_OVERLAP,
    ) -> None:
        self.language = language
        self.upscale = upscale
        self.band_height = band_height
        self.band_overlap = band_overlap
        self._engine = None
        self._loop: _Loop | None = None
        self._detail = ""

    # -- availability -------------------------------------------------------

    def available(self) -> tuple[bool, str]:
        try:
            from winsdk.windows.globalization import Language
            from winsdk.windows.media.ocr import OcrEngine
        except Exception as exc:  # pragma: no cover - depends on host
            return False, f"winsdk を import できません: {exc}"
        try:
            if not OcrEngine.is_language_supported(Language(self.language)):
                return (
                    False,
                    f"Windows に {self.language} の OCR 言語パックがありません"
                    "（設定 > 時刻と言語 > 言語 > オプション > 基本入力）",
                )
        except Exception as exc:  # pragma: no cover - depends on host
            return False, f"OCR 言語を確認できません: {exc}"
        return True, f"Windows OCR ({self.language})"

    # -- recognition --------------------------------------------------------

    def _ensure(self) -> None:
        if self._engine is not None:
            return
        usable, detail = self.available()
        self._detail = detail
        if not usable:
            raise OcrUnavailable(detail)
        from winsdk.windows.globalization import Language
        from winsdk.windows.media.ocr import OcrEngine

        self._engine = OcrEngine.try_create_from_language(Language(self.language))
        if self._engine is None:  # pragma: no cover - depends on host
            raise OcrUnavailable(f"{self.language} の OCR エンジンを作成できません")
        self._loop = _Loop()

    def read(self, image: Any) -> list[Box]:
        self._ensure()
        assert self._loop is not None

        scales = [1.0]
        if self.upscale and self.upscale > 1.0:
            scales.append(self.upscale)
        if image.width * image.height * SMALL_UPSCALE ** 2 <= MAX_PIXELS:
            # 小さな絵（表の一部など）だけ、もっと大きくしてもう 1 回。12px の
            # 1 文字のセル（日付の「8」、曜日の「火」）は 2 倍でも落ち、4 倍で
            # 初めて読めた（実測）。大きな画面はもともと MAX_PIXELS で頭打ち
            # なので、この回は小さな絵にしか効かない。
            scales.append(SMALL_UPSCALE)

        # Every band is absorbed against everything kept so far, not just
        # across scales: adjacent bands overlap by design, so a line inside a
        # seam is read twice within a single pass too.
        collected: list[Box] = []
        for scale in scales:
            for top, band in self._bands(image):
                collected = fill_gaps(collected, self._read_one(band, top, scale))
        return merge_runs(collected)

    def _read_one(self, image: Any, top: int, scale: float) -> list[Box]:
        factor = self._factor(image, scale)
        source = image
        if factor != 1.0:
            from PIL import Image as PILImage

            source = image.resize(
                (int(image.width * factor), int(image.height * factor)),
                PILImage.LANCZOS,
            )
        raw = self._loop.submit(self._recognise(source))
        return [box.shifted(0, top) for box in scale_boxes(raw, factor)]

    def _factor(self, image: Any, scale: float) -> float:
        factor = scale if scale and scale != 1.0 else 1.0
        area = image.width * image.height
        if factor > 1.0 and area * factor * factor > MAX_PIXELS:
            factor = max(1.0, (MAX_PIXELS / area) ** 0.5)
        return factor

    def _bands(self, image: Any):
        """Full-width horizontal slices, overlapping so no line is cut in two."""
        height = image.height
        if not self.band_height or height <= self.band_height:
            yield 0, image
            return
        step = max(1, self.band_height - self.band_overlap)
        top = 0
        while top < height:
            bottom = min(height, top + self.band_height)
            yield top, image.crop((0, top, image.width, bottom))
            if bottom >= height:
                break
            top += step

    async def _recognise(self, image: Any) -> list[Box]:
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage.streams import (
            DataWriter,
            InMemoryRandomAccessStream,
        )

        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="PNG")

        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream.get_output_stream_at(0))
        writer.write_bytes(buffer.getvalue())
        await writer.store_async()
        stream.seek(0)

        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await self._engine.recognize_async(bitmap)

        boxes: list[Box] = []
        lines = result.lines
        # Explicit indexing: `for line in lines` crashes the interpreter here.
        for i in range(lines.size):
            line = lines.get_at(i)
            words = line.words
            for j in range(words.size):
                word = words.get_at(j)
                rect = word.bounding_rect
                text = word.text
                if not text:
                    continue
                boxes.append(
                    Box(
                        text,
                        int(round(rect.x)),
                        int(round(rect.y)),
                        max(1, int(round(rect.width))),
                        max(1, int(round(rect.height))),
                        1.0,
                    )
                )
        return boxes
