"""Engine selection.

Order is decided by measured Japanese accuracy, not by portability.

1. **NDLOCR-Lite** when it is installed.  On a business screen at its native
   100% zoom it read 22 of 23 target strings against Windows OCR's 14, and got
   every table cell into the right row — removing the need to enlarge the
   target application first (D-011, D-013).
2. **Windows OCR** otherwise: less accurate on small text, but present on every
   Japanese Windows machine with nothing to install.
3. **RapidOCR** last, and only as a way to run somewhere else at all — its
   bundled model is Chinese and cannot read kana (see :mod:`r10.ocr.rapid`).
"""

from __future__ import annotations

import os
from typing import Any

from r10.ocr.base import EngineInfo, Engine, OcrUnavailable, merge_runs, scale_boxes
from r10.ocr.ndl import NdlOcr
from r10.ocr.rapid import RapidOcr
from r10.ocr.replay import Recorder, Replay, Scripted
from r10.ocr.windows_ocr import WindowsOcr

__all__ = [
    "Engine",
    "EngineInfo",
    "OcrUnavailable",
    "NdlOcr",
    "RapidOcr",
    "Recorder",
    "Replay",
    "Scripted",
    "WindowsOcr",
    "available_engines",
    "merge_runs",
    "scale_boxes",
    "select",
]

PREFERENCE = ("ndl", "windows", "rapid")
ENV_VAR = "R10_OCR"


def _build(name: str, **options: Any):
    if name == "ndl":
        return NdlOcr(**options)
    if name == "windows":
        return WindowsOcr(**options)
    if name == "rapid":
        return RapidOcr(**options)
    raise ValueError(f"未知の OCR エンジンです: {name}（{', '.join(PREFERENCE)}）")


def available_engines() -> list[EngineInfo]:
    """Report every engine and whether it can run here — used by ``r10 doctor``."""
    out: list[EngineInfo] = []
    for name in PREFERENCE:
        try:
            usable, detail = _build(name).available()
        except Exception as exc:  # pragma: no cover - defensive
            usable, detail = False, f"{type(exc).__name__}: {exc}"
        out.append(EngineInfo(name, usable, detail))
    return out


_engines: dict[tuple, Any] = {}


def _cached(name: str, **options: Any):
    """同じエンジンを使い回す。**モデルの読み込みが重い**ため。

    NDLOCR は初回 8 秒、RapidOCR も 0.5 秒かかる。画像で待つときは 0.4 秒ごとに
    画面を読む場面もあるので、呼ぶたびに作り直すと待つこと自体ができない。
    設定が違えば別のものとして持つ（docs/DECISIONS.md D-039）。
    """
    key = (name, tuple(sorted(options.items())))
    engine = _engines.get(key)
    if engine is None:
        engine = _engines[key] = _build(name, **options)
    return engine


def select(name: str | None = None, **options: Any):
    """Pick an engine, honouring ``R10_OCR`` and then the preference order.

    Raises :class:`OcrUnavailable` listing what was tried when nothing works,
    so the failure names the missing language pack or package rather than
    surfacing as an obscure import error later.
    """
    chosen = name or os.environ.get(ENV_VAR) or None
    if chosen:
        engine = _cached(chosen, **options)
        usable, detail = engine.available()
        if not usable:
            raise OcrUnavailable(f"{chosen}: {detail}")
        return engine

    tried: list[str] = []
    for candidate in PREFERENCE:
        engine = _cached(candidate, **options)
        usable, detail = engine.available()
        if usable:
            return engine
        tried.append(f"  {candidate}: {detail}")
    raise OcrUnavailable("使える OCR エンジンがありません:\n" + "\n".join(tried))
