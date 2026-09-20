"""Screen capture — one of the two files that know about hardware.

Everything above this module deals in text and coordinates.  When r10 becomes a
device that looks at a monitor through a camera, this file is replaced and
nothing else changes (docs/DECISIONS.md D-003).
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from typing import Any

from r10.types import Region, Screen

_dpi_ready = False


def ensure_dpi_aware() -> str:
    """Opt into per-monitor DPI awareness before anything measures the screen.

    Without this, Windows lies to the process about the screen size on any
    display scaled above 100%.  Capture and clicks then disagree by the scale
    factor, which shows up as clicks landing near — but not on — their target.
    It has to happen before the first capture or click, so both entry points
    call it.
    """
    global _dpi_ready
    if _dpi_ready or sys.platform != "win32":
        _dpi_ready = True
        return "not windows" if sys.platform != "win32" else "already set"

    attempts = (
        ("SetProcessDpiAwarenessContext", lambda: ctypes.windll.user32
            .SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))),  # per-monitor v2
        ("SetProcessDpiAwareness", lambda: ctypes.windll.shcore.SetProcessDpiAwareness(2)),
        ("SetProcessDPIAware", lambda: ctypes.windll.user32.SetProcessDPIAware()),
    )
    for label, call in attempts:
        try:
            call()
        except Exception:
            continue
        _dpi_ready = True
        return label
    _dpi_ready = True
    return "none (DPI scaling may offset coordinates)"


@dataclass(frozen=True)
class Frame:
    """A captured image plus where its top-left corner sits on screen."""

    image: Any
    origin: tuple[int, int]

    @property
    def width(self) -> int:
        return self.image.width if self.image is not None else 0

    @property
    def height(self) -> int:
        return self.image.height if self.image is not None else 0


def _mss(module):
    """``mss.mss`` is deprecated in favour of ``mss.MSS``; accept either."""
    return getattr(module, "MSS", None)() if hasattr(module, "MSS") else module.mss()


def primary_monitor(sct) -> dict:
    """本命のモニタ 1 枚。**画面ぜんぶ＝メインのモニタ**と決める。

    Windows は主モニタの左上を (0, 0) に置くので、そこを原点に持つものが
    主モニタ。無ければ mss の 1 番目、それも無ければ全部の和。

    3 画面を 1 枚に繋げて撮ると、r10 の見るもの・案内文の出る場所・判定器に
    渡す絵が、どれも「3840 幅の真ん中」を基準にしてしまう。人が見ている
    モニタと合わない（利用者の指摘）。窓を名指ししたとき（``window:``）は
    その窓の矩形を撮るので、副モニタの窓も今までどおり扱える。
    """
    monitors = list(sct.monitors)
    for monitor in monitors[1:]:
        if monitor.get("is_primary"):
            return monitor
    for monitor in monitors[1:]:
        if monitor.get("left") == 0 and monitor.get("top") == 0:
            return monitor
    if len(monitors) > 1:
        return monitors[1]
    return monitors[0]


def capture(region: Region | None = None) -> Frame:
    """Grab the primary monitor, or one rectangle of the desktop."""
    ensure_dpi_aware()
    import mss
    from PIL import Image

    with _mss(mss) as sct:
        if region is None or region.w >= (1 << 29):
            monitor = primary_monitor(sct)
            box = {
                "left": monitor["left"],
                "top": monitor["top"],
                "width": monitor["width"],
                "height": monitor["height"],
            }
        else:
            box = {
                "left": region.x,
                "top": region.y,
                "width": max(1, region.w),
                "height": max(1, region.h),
            }
        raw = sct.grab(box)
        image = Image.frombytes("RGB", raw.size, raw.rgb)
    return Frame(image, (box["left"], box["top"]))


class Eyes:
    """Capture plus OCR: the only way the engine sees anything.

    Results are cached for a short window because a single step may ask several
    questions about the same screen (find the row, then the header, then the
    cell).  Any action that changes the screen calls :meth:`blink`.
    """

    def __init__(self, ocr: Any, *, capturer=capture) -> None:
        self.ocr = ocr
        self.capturer = capturer
        self._cache: Screen | None = None
        self._cache_region: Region | None = None
        self.captures = 0

    def blink(self) -> None:
        """Forget what was on screen; the next look re-captures."""
        self._cache = None
        self._cache_region = None

    def look(self, region: Region | None = None, *, fresh: bool = False) -> Screen:
        if not fresh and self._cache is not None and self._cache_region == region:
            return self._cache
        if getattr(self.ocr, "needs_image", True):
            frame = self.capturer(region)
            boxes = self.ocr.read(frame.image)
        else:
            # Recorded or scripted output: no screen is involved, which is what
            # lets --replay run on a machine with no display.
            frame = Frame(None, (0, 0))
            boxes = self.ocr.read(None)
        dx, dy = frame.origin
        if dx or dy:
            boxes = [b.shifted(dx, dy) for b in boxes]
        screen = Screen.of(
            boxes,
            width=frame.width,
            height=frame.height,
            source=getattr(self.ocr, "name", "ocr"),
        )
        self.captures += 1
        self._cache = screen
        self._cache_region = region
        return screen
