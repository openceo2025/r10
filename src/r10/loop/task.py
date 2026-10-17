"""今回の依頼と人の訂正を、短い操作履歴から独立して持つ（D-079）。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


@dataclass
class TaskContext:
    request: str
    revision: int = 0
    updates: list[dict[str, str]] = field(default_factory=list)

    def instruction(self, text: str) -> None:
        self.revision += 1
        self.updates.append({"kind": "instruction", "text": text})

    def answer(self, question: str, text: str) -> None:
        self.revision += 1
        self.updates.append({"kind": "answer", "question": question, "text": text})

    def touched(self) -> None:
        self.revision += 1

    def render(self) -> str:
        if not self.updates:
            return self.request
        lines = []
        for update in self.updates:
            if update["kind"] == "answer":
                lines.append(f'質問「{update["question"]}」への人の回答: {update["text"]}')
            else:
                lines.append(f'人の訂正・追加: {update["text"]}')
        # 2026-10-06、旧依頼で完了を確かめ、訂正が履歴の末尾8行から消える道があった。
        # 意味を勝手に解析し直さず、人の原文と順序を毎回の判断へ渡す。
        return (self.request + "\n\n［人からの訂正・追加。新しい指示を優先し、依頼をこれに合わせる］\n"
                + "\n".join(lines))


def place_context(frame, revision: int) -> tuple:
    """座標の近道が依存する、今回の依頼・画面・原点。"""
    image = frame.image
    return (revision, frame.origin, image.mode, image.size,
            hashlib.sha256(image.tobytes()).hexdigest())
