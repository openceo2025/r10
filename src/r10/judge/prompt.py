"""判定器に渡す文を組み立てる。

形を 1 か所に閉じ込めてあるのは、**校正（calibration）が同じ形を必要とする**
から。中身を抜いた同じ形をもう一度作って、その差を引く。形がばらばらだと
引き算の意味がなくなる（:mod:`r10.judge.choice`）。

並び順は下から効く。画像・音のすぐ後ろに「何を選ぶのか」を置き、いちばん
最後に「記号を 1 文字」を置く。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 中身を抜いた問い。ラベルそのものの偏り（A を選びやすい、など）を測る。
NOTHING = "（情報なし）"

HEAD = "あなたは業務用ロボット R10 の判定器です。"
TAIL = "記号を 1 文字だけ答えてください。説明は要りません。"


@dataclass(frozen=True)
class Context:
    """判断のたびに添える、周りの事情。

    ``trail`` は**その日にやったこと**（パンくず）。常駐している間ずっと
    持ち回り、毎回渡す。「さっき日次処理を終えた」を知らない判定器は、
    同じことをもう一度やれと言う。
    """

    now: str = ""  # 2026-09-20（日）09:31 のような 1 行
    where: str = ""  # いまどのプログラム／要素にいるか
    trail: tuple[str, ...] = ()  # その日のパンくず（古い順）
    knowledge: tuple[str, ...] = ()  # この場所に人が教えたこと
    variables: dict[str, str] = field(default_factory=dict)
    note: str = ""  # その場限りの説明（画面の状況など）

    def lines(self) -> list[str]:
        out: list[str] = []
        if self.now:
            out.append(f"いま: {self.now}")
        if self.where:
            out.append(f"場所: {self.where}")
        for name, value in self.variables.items():
            out.append(f"{name}: {value}")
        if self.trail:
            out.append("今日ここまでにやったこと:")
            out += [f"  - {item}" for item in self.trail]
        if self.knowledge:
            out.append("人から教わっていること:")
            out += [f"  - {item}" for item in self.knowledge]
        if self.note:
            out.append(self.note)
        return out


def build(question: str, choices: list[str], labels: list[str], *,
          context: Context | None = None, ask_label: str = "",
          ask_text: str = "この場では決められない。人に聞く") -> str:
    """選ばせる文。``labels[i]`` が ``choices[i]`` の記号になる。"""
    lines = [HEAD, "次の 1 手を、下の選択肢から 1 つだけ選びます。", ""]
    body = context.lines() if context else []
    if body:
        lines += ["［いまの状況］", *body, ""]
    lines += ["［質問］", question.strip() or NOTHING, "", "［選択肢］"]
    for label, choice in zip(labels, choices):
        lines.append(f"{label}: {choice}")
    if ask_label:
        lines.append(f"{ask_label}: {ask_text}")
    lines += ["", TAIL]
    return "\n".join(lines)


def blank(choices: list[str], labels: list[str], *, ask_label: str = "") -> str:
    """同じ形で中身だけ抜いたもの。記号そのものの偏りを測るために使う。"""
    return build(NOTHING, choices, labels, context=None, ask_label=ask_label)


def question_for_human(question: str, choices: list[str], *,
                       context: Context | None = None) -> str:
    """人に聞く 1 文を、判定器自身に書かせるための指示。

    選択肢をそのまま読み上げても、人には通じないことがある（「A と B の
    どちらですか」）。**何が分からないのかを日本語で言わせる**。
    """
    lines = [HEAD,
             "いま、選択肢のどれかに決められませんでした。",
             "利用者に声で聞くための短い質問を、1 文だけ日本語で書いてください。", ""]
    body = context.lines() if context else []
    if body:
        lines += ["［いまの状況］", *body, ""]
    lines += ["［決めたかったこと］", question.strip() or NOTHING, "",
              "［選べたはずの道］"]
    lines += [f"  - {choice}" for choice in choices]
    lines += ["",
              "条件: 30 文字以内。敬体。前置きを書かない。質問文だけを書く。",
              "聞くのは、上の選択肢のどれにするかを決めるために足りないことだけ。",
              "R10 の仕組みや言葉（プログラム、スキルなど）の意味は聞かない。"]
    return "\n".join(lines)
