"""一手 — モデルが次にやると決めたこと 1 つ。

モデルには**座標ではなく、押すものの見た目と場所を言葉で**書かせる
（``target``）。場所を画面の上で探すのは別の係（:mod:`r10.loop.pointer`）。
「何をするか」と「どこか」を 1 回で言わせると、小さなモデルはどちらかを
崩す。

形は JSON で、llama.cpp の ``response_format`` で縛る（:data:`SCHEMA`）。
縛っておけば、括弧の閉じ忘れや前置きで落ちることは無い。中身がおかしい
ときは :meth:`Move.of` が「聞く」に倒す——分からないまま手を動かさない。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

CLICK, DOUBLE, RIGHT, DRAG, SCROLL, TYPE, KEY, WAIT, ASK, DONE = (
    "click", "double_click", "right_click", "drag", "scroll", "type", "key", "wait",
    "ask", "done")
VERBS = (CLICK, DOUBLE, RIGHT, DRAG, SCROLL, TYPE, KEY, WAIT, ASK, DONE)
# 画面の上の場所が要る一手。
POINTING = (CLICK, DOUBLE, RIGHT, DRAG)
# 前の一手が効いたか（次の一手を決めるときに一緒に答えさせる）。
WAS = ("うまくいった", "変わらなかった", "違うことが起きた", "はじめの一手")


def _variant(do: str, needs: dict[str, Any]) -> dict[str, Any]:
    """一手の種類 1 つぶんの形。**要る欄は必ず埋めさせる**（空の文字は書けない）。"""
    props: dict[str, Any] = {"was": {"type": "string", "enum": list(WAS)},
                             "think": {"type": "string"},
                             "do": {"type": "string", "const": do}}
    props.update(needs)
    return {"type": "object", "properties": props, "required": list(props)}


_TEXT = {"type": "string", "minLength": 1}
_RISKY = {"type": "boolean"}
# 一手の種類ごとに形を分ける。以前は全部を 1 つの形にして was・think・do だけを
# 必須にしていたので、gemma-4-E4B は think に「Codex をクリックする」と書きながら
# target を空のまま閉じた（2026-10-04 の実地。同じ問いを人に 4 回聞き返した）。
SCHEMA: dict[str, Any] = {"anyOf": [
    _variant(CLICK, {"target": _TEXT, "risky": _RISKY}),
    _variant(DOUBLE, {"target": _TEXT, "risky": _RISKY}),
    _variant(RIGHT, {"target": _TEXT}),
    _variant(DRAG, {"target": _TEXT, "to": _TEXT}),
    _variant(SCROLL, {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                      "amount": {"type": "integer", "minimum": 1, "maximum": 15},
                      "target": {"type": "string"}}),
    _variant(TYPE, {"text": _TEXT, "risky": _RISKY}),
    _variant(KEY, {"keys": _TEXT, "risky": _RISKY}),
    _variant(WAIT, {}),
    _variant(ASK, {"question": _TEXT}),
    _variant(DONE, {"report": _TEXT}),
]}

VERB_JA = {CLICK: "押す", DOUBLE: "ダブルクリック", RIGHT: "右クリック", DRAG: "ドラッグ",
           SCROLL: "スクロール", TYPE: "打つ", KEY: "キー", WAIT: "待つ", ASK: "聞く",
           DONE: "終わる"}
DIRECTION_JA = {"up": "上", "down": "下", "left": "左", "right": "右"}
# スクロールの量（マウスのホイールの目盛り）。前は 3 に決め打ちで、人に「量が少なすぎる」と
# 言われても変えられなかった（2026-10-04）。いまはモデルが一手ごとに決める
SCROLL_DEFAULT, SCROLL_MAX = 3, 15


@dataclass(frozen=True)
class Move:
    do: str
    think: str = ""
    was: str = ""
    target: str = ""  # 押すもの（人の言葉）。scroll ではどこの上で回すか（空なら真ん中）
    to: str = ""  # ドラッグの行き先
    text: str = ""  # 打つ文字
    keys: str = ""  # 「ctrl+s」「enter」「alt+tab」
    direction: str = "down"
    amount: int = 3  # スクロールの量（目盛り。1〜15）
    risky: bool = False  # 取り消せない（送信・投稿・削除・購入・支払い）
    question: str = ""  # 人に聞くこと
    report: str = ""  # 終わったときの報告

    @classmethod
    def of(cls, raw: Any) -> "Move":
        """モデルの答え（dict）から。足りないものがあれば「聞く」に倒す。"""
        if not isinstance(raw, dict):
            return cls(ASK, question="次に何をすればいいか分かりませんでした。教えてください。")
        get = lambda key: str(raw.get(key) or "").strip()  # noqa: E731
        do = get("do")
        move = cls(do=do, think=get("think"), was=get("was"), target=get("target"),
                   to=get("to"), text=str(raw.get("text") or ""), keys=get("keys"),
                   direction=get("direction") or "down", amount=_amount(raw.get("amount")),
                   risky=bool(raw.get("risky")), question=get("question"),
                   report=get("report"))
        problem = move.problem()
        if problem:
            return cls(ASK, think=move.think, was=move.was,
                       question=f"{problem}。どうすればいいか教えてください。")
        return move

    def problem(self) -> str:
        if self.do not in VERBS:
            return f"「{self.do}」という動きは知りません"
        if self.do in POINTING and not self.target:
            return "どこを押すかが決まっていません"
        if self.do == DRAG and not self.to:
            return "どこまでドラッグするかが決まっていません"
        if self.do == TYPE and not self.text:
            return "何を打つかが決まっていません"
        if self.do == KEY and not self.keys:
            return "どのキーかが決まっていません"
        return ""

    @property
    def points(self) -> bool:
        return self.do in POINTING

    def line(self) -> str:
        """人が読む 1 行。吹き出しと日誌に出す。"""
        if self.do in (CLICK, DOUBLE, RIGHT):
            return f"{self.target} を{VERB_JA[self.do]}"
        if self.do == DRAG:
            return f"{self.target} を {self.to} までドラッグ"
        if self.do == SCROLL:
            where = f"{self.target} の上で" if self.target else ""
            return f"{where}{DIRECTION_JA.get(self.direction, '下')}へ {self.amount} 目盛りスクロール"
        if self.do == TYPE:
            shown = self.text if len(self.text) <= 30 else self.text[:30] + "…"
            return f"「{shown}」と打つ"
        if self.do == KEY:
            return f"{self.keys} を押す"
        if self.do == WAIT:
            return "少し待つ"
        if self.do == ASK:
            return f"聞く: {self.question}"
        return f"終わり: {self.report}"

    def as_json(self) -> dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if v not in ("", False)}
        if self.do != SCROLL:  # 向きと量はスクロールのときだけ意味がある
            out.pop("direction", None)
            out.pop("amount", None)
        return out


def _amount(value: Any) -> int:
    """スクロールの量。書かれていない・数でないなら 3、1〜15 に収める。"""
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return SCROLL_DEFAULT
    return max(1, min(SCROLL_MAX, amount))
