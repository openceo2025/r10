"""2026-10-05、選ぶ頭を置き換え前に測るため、GGUFの埋め込みに判断の頭を当てる。"""
from __future__ import annotations

import base64
import time
from zipfile import BadZipFile
from pathlib import Path
from typing import Sequence

import numpy as np

from r10.judge.backend import Ask, JudgeUnavailable, Llama


class JevOmni(Llama):
    name = "jev-omni"
    native = True
    native_media = True
    writes = False

    def __init__(self, url, *, head, **kwargs):
        super().__init__(url, **kwargs)
        self.head_path = Path(head)
        try:
            with np.load(self.head_path, allow_pickle=False) as source:
                self.head = {k: np.array(source[k], dtype=np.float32) for k in
                             ("mu", "sd", "linear.weight", "linear.bias")}
            h = self.head
            if (h["mu"].shape != (1, 3840) or h["sd"].shape != (1, 3840)
                    or h["linear.weight"].shape != (256, 3840)
                    or h["linear.bias"].shape != (256,)
                    or not all(np.isfinite(v).all() for v in h.values())
                    or (h["sd"] <= 0).any()):
                raise ValueError("判断の頭の形または値が不正")
        except (OSError, ValueError, KeyError, TypeError, EOFError, BadZipFile) as exc:
            raise JudgeUnavailable(f"Jev-Omni の判断の頭を読めません: {exc}") from exc
        self.last_decision = {}
        self.trace = []

    def describe(self):
        return "Jev-Omni / " + super().describe()

    def decide(self, question: str, choices: Sequence[str], state: str = "", *,
               images: Sequence[bytes] = (), audio: Sequence[bytes] = ()) -> dict[str, float]:
        options = list(choices)
        start = time.perf_counter()
        if not 2 <= len(options) <= 256 or len(set(options)) != len(options):
            raise JudgeUnavailable("Jev-Omni は重複の無い2〜256択が必要です")
        choices_text = "\n".join(f"{i + 1}. {value}" for i, value in enumerate(options))
        text = (f"{state}\n\n---\n\nQUESTION: {question}\n\nOPTIONS:\n{choices_text}\n\n"
                f"Reply with only the number of the correct option (1-{len(options)}).\n"
                "Output a single number and nothing else.")
        media = tuple(images) + tuple(audio)
        marker = ""
        if media:
            props = self.props()
            modal = props.get("modalities", {})
            if (images and not modal.get("vision")) or (audio and not modal.get("audio")):
                raise JudgeUnavailable("Jev-Omni のサーバーが指定された画像・音声を受け取れません")
            marker = props.get("media_marker")
            if not isinstance(marker, str) or not marker:
                raise JudgeUnavailable("Jev-Omni のmedia_markerがありません")
        # 2026-10-05、公開アダプタと同じ末尾で測る。標準テンプレートは末尾が違い、
        # 学習した判断の頭が見るトークンを変えてしまう。BOSはサーバーが足す。
        prompt = (f"<|turn>user\n{marker * len(media)}{text}<turn|>\n"
                  "<|turn>model\n<|channel>thought\n<channel|>")
        if media:
            response = self._post("/embedding", {"content": {"prompt_string": prompt,
                "multimodal_data": [base64.b64encode(b).decode("ascii") for b in media]},
                "embd_normalize": -1})
        else:
            response = self._post("/embeddings", {"input": prompt, "embd_normalize": -1})
        try:
            hidden = np.asarray(response[0]["embedding"][-1], dtype=np.float32)
            scores = head_scores(hidden, self.head, len(options))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise JudgeUnavailable(f"Jev-Omni の埋め込みを判断にできません: {exc}") from exc
        result = dict(zip(options, map(float, scores)))
        ranked = sorted(result.values(), reverse=True)
        self.last_decision = {"question": question, "options": options,
            "choice": max(result, key=result.get), "scores": result,
            "probabilities": dict(zip(options, map(float, np.exp(scores)))),
            "margin": ranked[0] - ranked[1], "images": len(images), "audio": len(audio)}
        self.last_decision["sec"] = time.perf_counter() - start
        self.trace.append(self.last_decision)
        return result

    def score(self, ask: Ask, labels: Sequence[str]):
        raise JudgeUnavailable("Jev-Omni はnativeの選択肢で測ってください")

    def say(self, ask: Ask, *, limit=200, schema=None):
        raise JudgeUnavailable("Jev-Omni は文章・JSON・座標を書けません（選ぶだけ）")


def head_scores(hidden, head, count):
    if hidden.shape != (3840,) or not np.isfinite(hidden).all():
        raise ValueError(f"最後の埋め込みが不正: {hidden.shape}")
    z = head["linear.weight"][:count] @ ((hidden - head["mu"][0]) / head["sd"][0])
    z = (z + head["linear.bias"][:count]).astype(np.float64)
    if not np.isfinite(z).all():
        raise ValueError("判断の頭が有限の値を返していません")
    z -= z.max()
    # 2026-10-05、float32のexpは小確率が0になる。対数のまま正規化して差を残す。
    return z - np.log(np.exp(z).sum())
