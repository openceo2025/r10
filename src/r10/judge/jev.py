"""Jev — 選ぶことだけをする外の判定器（TypeSafe AI の System One Model）。

r10 の判定器が手元でやっていること（選択肢を並べて、記号 1 文字の確率を
比べる）を、**そのまま 1 つの API にしたもの**。文章は返さない。返るのは
選んだ 1 つと、選択肢ごとの確率と、自信度だけ。

    POST https://api.typesafe.ai/v1/systemone
    Authorization: Bearer <APIキー>

    {"model": "jev-latest",
     "state": "…いまの状況…",
     "questions": {"next": {"type": "choice",
                            "instructions": "…決めたいこと…",
                            "criteria": {"1": "案1", "2": "案2"}}}}

    → {"answers": {"next": {"choice": "2",
                            "probabilities": {"1": 0.08, "2": 0.92},
                            "confidence": 0.82}}}

手元の SLM と違う扱いをするところが 3 つある。

**並べ替えも校正もしない。** あれは素の LLM の「A を選びやすい」という癖を
消すための仕掛けで、Jev は最初から校正済みの確率を返す。同じことを 2 回
やっても意味がない（:mod:`r10.judge.choice` の native の道）。

**画像も音も渡せない。** 公式ドキュメントに *images, audio, and video are
not supported (yet)* とある。r10 の判断はたいてい画面を見て決めるので、
**Jev は「文字だけで決まる判断」にしか使えない**。渡そうとしたら黙って
落とさずに、落としたことを毎回 `reason` に書く。

**外に出る。** state と選択肢は TypeSafe のサーバへ行く。業務画面から読んだ
文字がそこに入る以上、会社の PC で使うかどうかは人が決めること。手元の
llama.cpp は 1 バイトも外に出さない——その違いは設定画面に書いてある。

APIキーは環境変数 ``TYPESAFE_API_KEY``。**ログにも記録にも出さない。**
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from typing import Any, Sequence

from r10.judge.backend import JudgeUnavailable

ENV_KEY = "TYPESAFE_API_KEY"
ENV_BASE = "TYPESAFE_API_BASE"
DEFAULT_BASE = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-latest"
PATH = "/v1/systemone"
QUESTION = "next"
# 確率 0 を log に入れないための下限。
TINY = 1e-9


def looks_wrong(key: str) -> str:
    """APIキーに見えないものが入っていたら、その理由。

    実際に、キーのつもりで**コンソールの URL** が入っていた。送ってみれば
    401 が返るが、**打ち間違いは送る前に言えるなら言うほうがいい**——
    401 の文面からは「キーが違う」のか「キーではないものが入っている」のか
    が分からない。中身そのものは出さない。
    """
    text = key.strip()
    if text.startswith(("http://", "https://")):
        return ("URL が入っています。console.typesafe.ai で発行した"
                "APIキーのほうを入れてください")
    if text.lower().startswith("bearer "):
        return "「Bearer 」は要りません。キーだけを入れてください"
    if len(text) < 16:
        return f"短すぎます（{len(text)} 文字）"
    if any(ch.isspace() for ch in text):
        return "空白や改行が混ざっています"
    return ""


def stored_key() -> str:
    """``setx`` で入れたキーを、**このプロセスの環境変数に無くても**読む。

    ``setx`` はレジストリ（HKCU\\Environment）に書くだけで、すでに開いている
    ターミナルにも、そこから起動した管理画面にも届かない。実際に「入れたのに
    設定されていないと言われる」が起きた。開き直せば直るが、**r10 の側で
    読みに行けば開き直さなくていい**。Windows 以外では何もしない。
    """
    try:
        import winreg
    except ImportError:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _kind = winreg.QueryValueEx(key, ENV_KEY)
    except OSError:
        return ""
    return str(value or "").strip()


class Jev:
    """Jev に選ばせる。**選ぶだけ。文章は書けない。**"""

    name = "jev"
    native = True  # 選択肢をそのまま渡せる（記号に振り直さない）

    def __init__(self, key: str = "", *, base: str = "", model: str = "",
                 timeout: float = 30.0) -> None:
        self._key = key or os.environ.get(ENV_KEY, "") or stored_key()
        self.base = (base or os.environ.get(ENV_BASE) or DEFAULT_BASE).rstrip("/")
        self.model = model or DEFAULT_MODEL
        self.timeout = timeout
        self.last_usage: dict[str, Any] = {}
        self.last_confidence: float | None = None

    # -- 使えるか ----------------------------------------------------------

    def available(self) -> tuple[bool, str]:
        if not self._key:
            return False, (f"{ENV_KEY} が設定されていません"
                           f"（setx {ENV_KEY} <キー> で入れられます）")
        wrong = looks_wrong(self._key)
        if wrong:
            return False, f"{ENV_KEY} の中身がおかしいようです（{wrong}）"
        return True, f"{self.model} @ {self.base}（文字だけ・外部）"

    def describe(self) -> str:
        return self.model

    def modalities(self) -> dict[str, bool]:
        """**目も耳も無い。** 公式に未対応と書かれている。"""
        return {"vision": False, "audio": False, "video": False}

    # -- 選ぶ --------------------------------------------------------------

    def decide(self, question: str, choices: Sequence[str],
               state: str = "") -> dict[str, float]:
        """選択肢ごとの対数確率。並べ替えも校正もこちらではやらない。"""
        options = [str(c) for c in choices]
        if not options:
            raise ValueError("選択肢がありません")
        # 番号を鍵にする。選択肢の文をそのまま鍵にすると、長さも重複も
        # こちらで面倒を見ることになる。意味は criteria の値のほうにある。
        criteria = {str(index + 1): text for index, text in enumerate(options)}
        body = {
            "model": self.model,
            "state": state or question,
            "questions": {QUESTION: {"type": "choice",
                                     "instructions": question,
                                     "criteria": criteria}},
        }
        got = self._post(body)
        # 返事をほどくのは 1 か所にまとめる。HTTP の側でやると、差し替えた
        # ときに「使ったトークン」だけ落ちる（テストで気づいた）。
        self.last_usage = dict(got.get("usage") or {})
        answer = (got.get("answers") or {}).get(QUESTION) or {}
        probabilities = answer.get("probabilities") or {}
        self.last_confidence = answer.get("confidence")
        if not probabilities:
            chosen = str(answer.get("choice") or "")
            if chosen not in criteria:
                raise JudgeUnavailable(f"Jev の返事を読めません: {answer}")
            probabilities = {key: (1.0 if key == chosen else 0.0) for key in criteria}
        return {criteria[key]: math.log(max(float(value), TINY))
                for key, value in probabilities.items() if key in criteria}

    def score(self, ask, labels: Sequence[str]) -> dict[str, float]:
        """記号 1 文字の確率。**Jev には無い道。**"""
        raise JudgeUnavailable(
            "Jev は記号の確率を返しません。選択肢をそのまま渡してください"
            "（judge.choose が native の道を通ります）")

    def say(self, ask, *, limit: int = 200) -> str:
        """文章。**Jev は書けない。**

        質問文づくりや下書きづくりでここに来る。黙って空文字を返すと、
        「人に聞きたいのに聞く文が無い」が静かに起きるので、言って止める。
        """
        raise JudgeUnavailable(
            "Jev は文章を書きません（選ぶだけのモデルです）。\n"
            "  人への質問文や下書きが要る場面では、手元の SLM を使ってください")

    # -- HTTP --------------------------------------------------------------

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base + PATH,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self._key}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as answer:
                got = json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            hint = ("\n  APIキーを確かめてください: "
                    f"setx {ENV_KEY} <キー>" if exc.code in (401, 403) else "")
            raise JudgeUnavailable(
                f"Jev が {exc.code} を返しました: {detail}{hint}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise JudgeUnavailable(f"Jev につながりません: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise JudgeUnavailable(f"Jev の返事を読めません: {exc}") from exc
        return got
