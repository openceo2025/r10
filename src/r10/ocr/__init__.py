"""Engine selection.

Order when nothing is specified: NDLOCR-Lite if installed, then Windows OCR,
then RapidOCR.  The order predates most of what has since been measured, and
is kept only so that elements written without ``ocr:`` behave as they did.

What the measurements say now (docs/DECISIONS.md):

- **Windows OCR** needs nothing installed, is fastest, reads short labels and
  single-character table cells as separate boxes.  The only engine that
  resolved Socia's ``日 = 8`` row (D-039).
- **RapidOCR** (PP-OCRv6) reads Japanese sentences well; can drop a header
  (D-037, D-039).
- **NDLOCR-Lite** reads printed text well but **merges a table row into one
  box** (``未 8 火``), so a single-character cell cannot be pointed at.  It
  also needs a separate checkout and ~150MB of models (D-039, D-041).

An element that names an engine gets that engine or a clear stop — never a
silent substitute.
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
    "explain_unavailable",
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


# ---------------------------------------------------------------------------
# 使えないときの直し方
# ---------------------------------------------------------------------------

REPO_EXTRA = {"windows": "ocr-windows", "rapid": "ocr-rapid", "ndl": "ocr-ndl"}


def explain_unavailable(engine: str | None, detail: str, *, used_by: str = "") -> str:
    """使えない OCR について、**次に打つもの**まで書いた文を返す。

    「NDLOCR-Lite が見つかりません」だけでは、入れればいいのか、別の
    エンジンにすればいいのかが決められない。両方の道を、その要素に即して
    示す（D-041）。
    """
    who = f"「{used_by}」は " if used_by else ""
    if engine is None:
        return (f"{who}使える OCR がありません（{detail}）\n"
                "  いちばん手軽なのは Windows OCR です:\n"
                '    pip install -e ".[ocr-windows]"')

    lines = [f"{who}ocr: {engine} を指定していますが、この PC では使えません",
             f"  理由: {detail}"]
    if engine == "ndl":
        lines += [
            "",
            "  ■ まず、この要素に ndl が要るかを確かめてください。",
            "    ndl は表の 1 行を 1 つの箱にまとめて読む（例: 「未 8 火」）ので、",
            "    click_cell / in_row で 1 文字のセル（日 = 8 など）を指せません。",
            "    表を扱う要素は ocr: windows にしてください（実測で通るのは windows）。",
            "",
            "  ■ それでも ndl を入れるなら（別フォルダへの配置が要ります）:",
            "    git clone https://github.com/ndl-lab/ndlocr-lite.git "
            + str(_ndl_suggested_dir()),
            '    pip install -e ".[ocr-ndl]"',
            "    ※ 上流の requirements.txt は使わないでください。numpy や opencv を",
            "      古い版に固定して、共用の環境を巻き戻します。r10 に要る分は",
            "      ocr-ndl に入っています。",
        ]
    elif engine in REPO_EXTRA:
        lines += ["", "  入れるなら:", f'    pip install -e ".[{REPO_EXTRA[engine]}]"',
                  "  入れずに済ませるなら、ocr: windows にしてください"
                  "（Windows に最初から入っています）。"]
    else:
        lines += ["", f"  知らないエンジン名です。使えるのは: {', '.join(PREFERENCE)}"]
    return "\n".join(lines)


def _ndl_suggested_dir():
    from r10.ocr.ndl import suggested_dir

    return suggested_dir()
