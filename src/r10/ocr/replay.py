"""Recorded and scripted OCR, so the engine can be tested without an engine.

Two uses:

``Recorder`` wraps a real engine and writes what it saw to a JSON file.  Run it
once against the practice system and the observation becomes a fixture.

``Replay`` reads such a file back.  Tests for the run engine and the CLI then
exercise the real matching, layout and step logic deterministically, on a
machine that may have no OCR at all — which is exactly the situation the goal
told us to survive.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from r10.types import Box


def boxes_to_json(boxes: Sequence[Box]) -> list[dict[str, Any]]:
    return [
        {"text": b.text, "x": b.x, "y": b.y, "w": b.w, "h": b.h, "conf": round(b.conf, 3)}
        for b in boxes
    ]


def boxes_from_json(data: Iterable[dict[str, Any]]) -> list[Box]:
    return [
        Box(
            d["text"],
            int(d["x"]),
            int(d["y"]),
            int(d["w"]),
            int(d["h"]),
            float(d.get("conf", 1.0)),
        )
        for d in data
    ]


class Replay:
    """Returns recorded frames in order; the last frame repeats forever."""

    name = "replay"
    # Nothing here reads pixels, so a run with --replay needs no screen at all.
    needs_image = False

    def __init__(self, frames: Sequence[Sequence[Box]]) -> None:
        if not frames:
            raise ValueError("replay needs at least one frame")
        self.frames = [list(f) for f in frames]
        self.index = 0

    @classmethod
    def from_file(cls, path: str | Path) -> "Replay":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        frames = payload["frames"] if isinstance(payload, dict) else payload
        return cls([boxes_from_json(frame) for frame in frames])

    def available(self) -> tuple[bool, str]:
        return True, f"replay（{len(self.frames)} フレーム）"

    def read(self, image: Any = None) -> list[Box]:
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return list(frame)

    def rewind(self) -> None:
        self.index = 0


class Scripted:
    """Serves frames chosen by a callable — for tests that change the screen."""

    name = "scripted"
    needs_image = False

    def __init__(self, produce) -> None:
        self.produce = produce
        self.calls = 0

    def available(self) -> tuple[bool, str]:
        return True, "scripted"

    def read(self, image: Any = None) -> list[Box]:
        self.calls += 1
        return list(self.produce(self.calls))


class Recorder:
    """Passes through to a real engine and saves every frame it returns."""

    def __init__(self, engine: Any, path: str | Path) -> None:
        self.engine = engine
        self.path = Path(path)
        self.frames: list[list[Box]] = []
        self.name = f"record:{getattr(engine, 'name', '?')}"

    def available(self) -> tuple[bool, str]:
        return self.engine.available()

    def read(self, image: Any) -> list[Box]:
        boxes = self.engine.read(image)
        self.frames.append(list(boxes))
        return boxes

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {"engine": getattr(self.engine, "name", "?"),
                 "frames": [boxes_to_json(f) for f in self.frames]},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        return self.path
