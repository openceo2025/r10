"""判定器の相手 — 手元の小さなモデルに「選ばせる」。

r10 の実行中に文章を書かせることはしない。**選択肢を並べて、どれかを指さ
せる**だけにする。理由は 3 つある。

* 速い。次の 1 トークンの確率を見るだけなので、画像 1 枚込みで 0.1〜0.5 秒。
  1 秒に 1 回の判断（利用者の要件）に収まる。
* どれだけ迷ったかが**数字で出る**。1 位と 2 位の差が小さければ、決めずに
  人に聞ける（:mod:`r10.judge.choice`）。文章を書かせると、迷っていても
  自信ありげな 1 文が返ってきて、迷いが消えてしまう。
* 壊れない。返ってくるのは必ず選択肢の記号で、括弧や前置きは混ざらない。

文章を書かせるのは、**人に聞く質問を作るとき**と、**新しいスキルの下書きを
作るとき**だけ（:meth:`Backend.say`）。そこは実行中の判断ではないので遅くて
よい。

相手は差し替えられる。いまは llama.cpp の ``llama-server``（:class:`Llama`）。
テストでは :class:`Scripted` を使い、モデルもネットワークも要らない。
"""

from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

DEFAULT_URL = "http://127.0.0.1:8089"
# 見えなかったラベルに与える値。1 位との差が十分に開けば「見なかった」で足りる。
FLOOR = -20.0
# llama.cpp が 1 回に返す上位ラベル数の上限。
TOP_LOGPROBS = 20


class JudgeUnavailable(Exception):
    """判定器に聞けない。**黙って別の方法に落ちない**ための例外。

    OCR と同じ立場（:func:`r10.ocr.explain_unavailable`）。指定したものが
    使えないなら、使えないと言って、直し方を出す。
    """


class JudgeGone(JudgeUnavailable):
    """判定器（llama-server）そのものに届かない（落ちた・まだいない・待ちきれない）。

    答えが変だった（400 など）のとは違い、次の問いも届かない。「見つかりません」の
    ような答えに読み替えずに、上へ伝える（D-075）。
    """


@dataclass(frozen=True)
class Ask:
    """1 回の問い合わせ。文と、見せる画像と、聞かせる音。

    画像は PNG、音は WAV のバイト列。どちらも複数渡せる（画面と、その一部を
    拡大したもの、など）。
    """

    text: str
    images: tuple[bytes, ...] = ()
    audio: tuple[bytes, ...] = ()

    def with_text(self, text: str) -> "Ask":
        return Ask(text, self.images, self.audio)

    @property
    def bare(self) -> "Ask":
        """画像も音も外したもの。校正（calibration）に使う。"""
        return Ask(self.text)


class Backend(Protocol):
    """判定器の相手が満たすこと。"""

    name: str

    def available(self) -> tuple[bool, str]: ...

    def score(self, ask: Ask, labels: Sequence[str]) -> dict[str, float]:
        """ラベルごとの対数確率。見えなかったラベルは :data:`FLOOR`。"""

    def say(self, ask: Ask, *, limit: int = 200, schema: dict[str, Any] | None = None) -> str:
        """自然な文で答えさせる。``schema`` があれば、その JSON の形で書かせる。"""


# ---------------------------------------------------------------------------
# llama.cpp
# ---------------------------------------------------------------------------


class Llama:
    """``llama-server`` に HTTP で聞く。

    OpenAI 互換の ``/v1/chat/completions`` を使う。画像も音もここを通る
    （``input_audio`` / ``image_url``）。実測（この PC、RTX 3080 Ti、
    gemma-4-E4B-it Q4_K_M）:

        文だけ              約 0.05 秒
        画像 1 枚（520x260） 約 0.1 秒（初回は 0.5 秒）
        音声 8 秒            約 0.1 秒

    2 つ、外せない指定がある。

    ``chat_template_kwargs: {enable_thinking: false}``
        これが無いと gemma は 1 トークン目に ``<|channel>``（考える合図）を
        出し、選択肢の記号がその陰に隠れる。実測で ``D`` が -1.5 から
        -0.000 になった。

    ``grammar``
        返す文字を選択肢の記号だけに縛る。確率は縛る前のものが返るので、
        比べる材料は変わらない。文字が必ず選択肢になることだけが変わる。
    """

    name = "llama"

    def __init__(self, url: str = DEFAULT_URL, *, timeout: float = 60.0,
                 model: str = "", revive: Callable[[str], bool] | None = None,
                 answer_first: bool = False, think_tokens: int = 0) -> None:
        self.url = url.rstrip("/")
        # 考えるのを切れないモデル（Inkling 2）のための 2 つ（D-095）。answer_first は、
        # 答えの段を開いた続きから書かせる。think_tokens は、文を書かせるときだけ、答える
        # 前にこの数まで浅く考えさせる（選ばせるときは 1 トークンで比べるので考えさせない）
        self.answer_first = answer_first
        self.think_tokens = int(think_tokens)
        self.timeout = timeout
        self.model = model
        # 聞いている最中に llama-server が落ちたら（接続を切られた・断られた）、これで
        # 立て直してもう一度だけ聞く（:meth:`r10.judge.server.Server.revive`、D-075）。
        # 立て直せたら True。無ければ立て直さない。
        self.revive = revive
        self._thinking_kwarg = True  # 使えないモデルなら 1 度で諦める
        self._props: dict[str, Any] | None = None

    # -- 使えるか ----------------------------------------------------------

    def available(self) -> tuple[bool, str]:
        try:
            props = self.props()
        except JudgeUnavailable as exc:
            return False, str(exc)
        model = props.get("model_path") or props.get("default_generation_settings", {}) \
            .get("model") or "（名前不明）"
        modal = props.get("modalities") or {}
        kinds = "、".join(k for k, v in modal.items() if v) or "文字だけ"
        return True, f"{_basename(str(model))}（{kinds}）@ {self.url}"

    def props(self) -> dict[str, Any]:
        if self._props is None:
            self._props = self._get("/props")
        return self._props

    def describe(self) -> str:
        try:
            return _basename(str(self.props().get("model_path") or self.model or "llama"))
        except JudgeUnavailable:
            return self.model or "llama"

    def modalities(self) -> dict[str, bool]:
        try:
            return dict(self.props().get("modalities") or {})
        except JudgeUnavailable:
            return {}

    # -- 選ばせる ----------------------------------------------------------

    def fit(self, ask: Ask) -> Ask:
        """**そのモデルが受け取れるものだけ**を渡す（D-071）。

        耳の無いモデル（Qwen3.8-Flash-Next など）に音を添えると 500 で落ちる。
        持っていない感覚の入力は外す。何を持っているか分からなければ（/props が
        読めない）そのまま渡す。
        """
        modal = self.modalities()
        if not modal:
            return ask
        audio = ask.audio if modal.get("audio") else ()
        images = ask.images if modal.get("vision") else ()
        if audio == ask.audio and images == ask.images:
            return ask
        return Ask(ask.text, tuple(images), tuple(audio))

    def score(self, ask: Ask, labels: Sequence[str]) -> dict[str, float]:
        labels = list(labels)
        ask = self.fit(ask)
        body = {
            "messages": self._messages(ask, answer=self.answer_first),
            "temperature": 0.0,
            "max_tokens": 1,
            "logprobs": True,
            "top_logprobs": TOP_LOGPROBS,
            "grammar": _grammar(labels),
        }
        if self.model:
            body["model"] = self.model
        found = self._chat(body)
        entries = (((found.get("choices") or [{}])[0].get("logprobs") or {})
                   .get("content") or [])
        seen: dict[str, float] = {}
        if entries:
            for item in entries[0].get("top_logprobs") or []:
                token = str(item.get("token", "")).strip()
                if token in labels and token not in seen:
                    seen[token] = float(item.get("logprob", FLOOR))
        return {label: seen.get(label, FLOOR) for label in labels}

    # -- 書かせる ----------------------------------------------------------

    def say(self, ask: Ask, *, limit: int = 200, schema: dict[str, Any] | None = None) -> str:
        """``schema`` を渡すと、その JSON の形でしか書けないように縛る（D-072）。"""
        ask = self.fit(ask)
        thinks = self.think_tokens > 0
        body = {
            "messages": self._messages(ask, answer=self.answer_first and not thinks),
            "temperature": 0.0,
            "max_tokens": int(limit) + max(0, self.think_tokens),
        }
        if schema is not None:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "answer", "schema": schema}}
        if self.model:
            body["model"] = self.model
        found = self._chat(body, effort="minimal" if thinks else "none")
        message = (found.get("choices") or [{}])[0].get("message") or {}
        return str(message.get("content") or "").strip()

    # -- HTTP --------------------------------------------------------------

    @staticmethod
    def _messages(ask: Ask, *, answer: bool = False) -> list[dict[str, Any]]:
        """聞く文。``answer`` なら、答えの段を開いたところまでをこちらで書いておく。

        llama.cpp は、最後が assistant の発言ならその続きを書かせる。Inkling 2 の返事は
        「考える段」と「答えの段」に分かれ、どちらを開くかから書き始めるので、空の答えの段を
        渡すと考えずに答える。**中身は空の文字列ではなく、空の文を 1 つ持つ並びにする**——
        空の文字列だと llama.cpp v1.2.0 はこの発言ごと捨て、何も変わらない（2026-12-23、
        v1.2.0 を建てて、同じひな型の作りもののモデルで確かめた。D-095）。
        """
        messages: list[dict[str, Any]] = [{"role": "user", "content": _content(ask)}]
        if answer:
            messages.append({"role": "assistant", "content": [{"type": "text", "text": ""}]})
        return messages

    def _chat(self, body: dict[str, Any], effort: str = "none") -> dict[str, Any]:
        """考える合図を止めて聞く。止められないモデルなら、そのまま聞く。"""
        if self._thinking_kwarg:
            try:
                # 考える合図の名前はモデルで違う（Qwen3.8 は reasoning_effort、D-071）。
                # 知らない名前はテンプレートが無視するので、両方渡す。
                return self._post("/v1/chat/completions",
                                  {**body, "chat_template_kwargs":
                                      {"enable_thinking": False,
                                       "reasoning_effort": effort}})
            except JudgeGone:
                raise
            except JudgeUnavailable:
                self._thinking_kwarg = False
        return self._post("/v1/chat/completions", body)

    def _get(self, path: str) -> dict[str, Any]:
        return self._send(urllib.request.Request(self.url + path), path)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        def request():
            return urllib.request.Request(
                self.url + path,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )

        try:
            return self._send(request(), path)
        except JudgeUnavailable as exc:
            # llama-server が落ちた（2026-10-04、6 時間 40 分・約 2300 問のあとに CUDA の
            # illegal memory access で落ちた）。立て直せたら、同じ問いをもう一度聞く
            if self.revive is None or not dropped(exc.__cause__) or not self.revive(str(exc)):
                raise
        return self._send(request(), path)

    def _send(self, request, path: str) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as answer:
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise JudgeUnavailable(
                f"{path} が {exc.code} を返しました: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise JudgeGone(
                f"判定器（{self.url}）につながりません: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise JudgeUnavailable(f"{path} の返事を読めません: {exc}") from exc


def dropped(exc: BaseException | None) -> bool:
    """接続を切られた・断られた（相手のプロセスが落ちた）か。待ちきれなかっただけなら False。"""
    reason = getattr(exc, "reason", exc)  # URLError は理由を包んでいる
    return isinstance(reason, (ConnectionError, http.client.RemoteDisconnected))


def _basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _grammar(labels: Sequence[str]) -> str:
    return "root ::= " + " | ".join('"' + label + '"' for label in labels)


def _content(ask: Ask) -> list[dict[str, Any]]:
    """1 つの user 発言の中身。**画像と音を先に、文を後に**置く。

    後に置いた文のほうが、モデルの直前の文脈になる。指示が最後にある方が、
    指示どおりに 1 文字で答える率が高い（実測）。
    """
    parts: list[dict[str, Any]] = []
    for png in ask.images:
        parts.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(png).decode()}})
    for wav in ask.audio:
        parts.append({"type": "input_audio", "input_audio": {
            "data": base64.b64encode(wav).decode(), "format": "wav"}})
    parts.append({"type": "text", "text": ask.text})
    return parts


# ---------------------------------------------------------------------------
# テスト用
# ---------------------------------------------------------------------------


@dataclass
class Scripted:
    """決められた答えを返す判定器。テストと、記録の再生に使う。

    ``answers`` は「選択肢の文 → その重み」。ラベルは毎回並べ替わるので、
    テストが記号を書くことはない——**選択肢の文で書く**。

    ``bias`` は「記号そのものの人気」を真似る（``{"A": 1.5}`` で A が好き）。
    本物のモデルと同じく、中身を抜いた問いにもこの癖だけは出る。そこを
    引き算で消せることを、テストで確かめられるようにしてある。
    """

    answers: dict[str, float] = field(default_factory=dict)
    bias: dict[str, float] = field(default_factory=dict)
    words: list[str] = field(default_factory=list)
    name: str = "scripted"
    asked: list[Ask] = field(default_factory=list)
    labellings: list[dict[str, str]] = field(default_factory=list)
    _said: int = 0

    def available(self) -> tuple[bool, str]:
        return True, "台本（テスト用）"

    def describe(self) -> str:
        return "scripted"

    def modalities(self) -> dict[str, bool]:
        return {"vision": True, "audio": True}

    def score(self, ask: Ask, labels: Sequence[str]) -> dict[str, float]:
        from r10.judge.prompt import NOTHING

        self.asked.append(ask)
        mapping = _labelling(ask.text, labels)
        self.labellings.append(mapping)
        hollow = f"［質問］\n{NOTHING}" in ask.text
        out: dict[str, float] = {}
        for label in labels:
            value = float(self.bias.get(label, 0.0))
            if not hollow:
                value += float(self.answers.get(mapping.get(label, ""), FLOOR))
            out[label] = value
        return out

    def say(self, ask: Ask, *, limit: int = 200, schema: dict[str, Any] | None = None) -> str:
        self.asked.append(ask)
        if not self.words:
            return ""
        word = self.words[min(self._said, len(self.words) - 1)]
        self._said += 1
        return word


def _labelling(text: str, labels: Sequence[str]) -> dict[str, str]:
    """組み立てた文から「記号 → 選択肢の文」を読み戻す（台本用）。"""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        for label in labels:
            head = label + ": "
            if line.startswith(head):
                out[label] = line[len(head):].strip()
    return out


def timed(call, *args, **kwargs) -> tuple[Any, int]:
    clock = time.monotonic()
    value = call(*args, **kwargs)
    return value, int((time.monotonic() - clock) * 1000)
