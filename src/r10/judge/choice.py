"""選ぶ — 判定器の本体。

「どれにする？」に答えるだけの部品。中でやっていることは 3 つ。

**並べ替える。** 同じ問いを、記号の配り方を変えて 2 回聞く。モデルには
「A を選びやすい」「最後を選びやすい」という癖があり、1 回で決めるとその癖が
そのまま業務の判断になる。選択肢ごとに足し合わせれば、配り方に依らない順位が
残る。

**中身を抜いて測る。** 同じ形のまま質問と状況だけを「（情報なし）」にした
ものを 1 度聞き、その値を引く。これで「記号そのものの人気」が消える
（Zhao ら Calibrate Before Use と同じ考え方）。形が同じなら 1 度測れば
使い回せるので、実行中の費用は増えない。

**迷ったら聞く。** 1 位と 2 位の差（margin）が小さいときは、選ばずに
:data:`Decision.ask` を立てて返す。差は対数のままの nats で、0.7 は
おおよそ「2 倍の確からしさ」。**選択肢に答が無いとき用の記号（Z）**も常に
混ぜてあり、それが 1 位になったときも同じ扱いにする。

判断は必ず記録する（:meth:`r10.agent.trail.Trail.judged`）。あとから「なぜ
それを選んだのか」を人が見られないと、木の手入れが勘になる。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from r10.judge import prompt as prompt_module
from r10.judge.backend import FLOOR, Ask, Backend, JudgeUnavailable

# I と O は 1 と 0 に見える。Z は「人に聞く」ために空けてある。
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXY"
ASK_LABEL = "Z"
ASK_TEXT = "この中に答が無い。または決められない。人に聞く"

DEFAULT_PASSES = 2
DEFAULT_MARGIN = 0.7  # nats。おおよそ 2 倍の確からしさ
MAX_CHOICES = len(ALPHABET)


@dataclass(frozen=True)
class Decision:
    """1 回の判断と、その根拠。"""

    choice: str  # 選ばれた選択肢の文。聞くと決めたときは ""
    index: int  # choices の何番目か。聞くときは -1
    ask: bool
    question: str  # 聞くときに人へ出す 1 文
    margin: float  # 1 位と 2 位の差（nats）
    scores: dict[str, float] = field(default_factory=dict)
    passes: int = 0
    latency_ms: int = 0
    model: str = ""
    reason: str = ""  # 人が読む 1 行

    @property
    def decided(self) -> bool:
        return not self.ask


class Judge:
    """判定器。相手（:class:`~r10.judge.backend.Backend`）は差し替えられる。"""

    def __init__(self, backend: Backend, *, passes: int = DEFAULT_PASSES,
                 margin: float = DEFAULT_MARGIN, calibrate: bool = True,
                 log: Callable[[str], None] | None = None,
                 record: Callable[["Decision", dict[str, Any]], None] | None = None):
        self.backend = backend
        self.passes = max(1, int(passes))
        self.margin = float(margin)
        self.calibrate = calibrate
        self.log = log or (lambda _m: None)
        self.record = record
        self._priors: dict[tuple, dict[str, float]] = {}

    # -- 使えるか ----------------------------------------------------------

    def available(self) -> tuple[bool, str]:
        return self.backend.available()

    def describe(self) -> str:
        return getattr(self.backend, "describe", lambda: self.backend.name)()

    # -- 選ぶ --------------------------------------------------------------

    def choose(self, question: str, choices: Sequence[str], *,
               context: prompt_module.Context | None = None,
               images: Sequence[bytes] = (), audio: Sequence[bytes] = (),
               allow_ask: bool = True, margin: float | None = None,
               kind: str = "") -> Decision:
        """選択肢から 1 つ選ぶ。迷ったら ``ask`` を立てて返す。"""
        options = [str(c) for c in choices]
        if not options:
            raise ValueError("選択肢がありません")
        if len(options) > MAX_CHOICES:
            raise ValueError(
                f"選択肢が多すぎます（{len(options)} 個）。{MAX_CHOICES} 個までに"
                "まとめてください——人が確かめられない判断は自動化しない")

        clock = time.monotonic()
        if getattr(self.backend, "native", False):
            # 選択肢をそのまま渡せる相手（Jev）。**並べ替えも校正もしない**
            # ——あれは素の LLM の記号の癖を消す仕掛けで、最初から校正済みの
            # 確率を返す相手には二度手間にしかならない。
            return self._ask_native(question, options, context, images, audio,
                                    allow_ask,
                                    self.margin if margin is None else margin,
                                    kind, clock)
        ask_label = ASK_LABEL if allow_ask else ""
        totals = {choice: 0.0 for choice in options}
        if allow_ask:
            totals[ASK_TEXT] = 0.0
        labelling: dict[str, str] = {}

        passes = min(self.passes, len(options)) if len(options) > 1 else 1
        for turn in range(passes):
            order = options[turn:] + options[:turn]  # 記号の配り方を回す
            labels = list(ALPHABET[:len(order)])
            text = prompt_module.build(question, order, labels, context=context,
                                       ask_label=ask_label, ask_text=ASK_TEXT)
            got = self.backend.score(
                Ask(text, tuple(images), tuple(audio)),
                labels + ([ask_label] if ask_label else []))
            adjusted = self._calibrated(got, order, labels, ask_label)
            for label, choice in zip(labels, order):
                totals[choice] += adjusted[label]
            if ask_label:
                totals[ASK_TEXT] += adjusted[ask_label]
            labelling = dict(zip(labels, order))
            if ask_label:
                labelling[ask_label] = ASK_TEXT

        scores = {name: value / passes for name, value in totals.items()}
        return self._settle(question, options, scores, labelling, passes,
                            int((time.monotonic() - clock) * 1000),
                            context=context, images=images, audio=audio,
                            allow_ask=allow_ask,
                            margin=self.margin if margin is None else margin,
                            kind=kind)

    def _ask_native(self, question: str, options: list[str], context,
                    images, audio, allow_ask: bool, margin: float, kind: str,
                    clock: float) -> Decision:
        candidates = list(options) + ([ASK_TEXT] if allow_ask else [])
        state = "\n".join(context.lines()) if context else ""
        # 2026-10-05、Jev-Omniは画像・音声を受け取れるため、文字専用のTypeSafeと分けて渡す。
        media = bool(getattr(self.backend, "native_media", False))
        if media:
            got = self.backend.decide(question, candidates, state,
                                      images=tuple(images), audio=tuple(audio))
        else:
            got = self.backend.decide(question, candidates, state)
        scores = {name: float(got.get(name, FLOOR)) for name in candidates}

        # 渡せなかったものは**黙って落とさない**。落としたことが毎回
        # `reason` に出るので、あとから記録を見ても分かる。
        lost = [what for what, given in (("画面", images), ("音", audio)) if given and not media]
        note = (f"（{'と'.join(lost)}は渡していません: "
                f"{self.describe()} は文字だけ）" if lost else "")
        if note:
            self.log(f"judge  {note}")
        return self._settle(question, options, scores,
                            {name: name for name in candidates}, 1,
                            int((time.monotonic() - clock) * 1000),
                            context=context, images=images if media else (), audio=audio if media else (),
                            allow_ask=allow_ask, margin=margin, kind=kind,
                            note=note)

    def _calibrated(self, got: dict[str, float], order: list[str],
                    labels: list[str], ask_label: str) -> dict[str, float]:
        if not self.calibrate:
            return dict(got)
        prior = self._prior(order, labels, ask_label)
        return {label: value - prior.get(label, 0.0) for label, value in got.items()}

    def _prior(self, order: list[str], labels: list[str],
               ask_label: str) -> dict[str, float]:
        """記号そのものの偏り。同じ形なら 1 度だけ測って使い回す。"""
        key = (tuple(order), tuple(labels), ask_label)
        found = self._priors.get(key)
        if found is None:
            text = prompt_module.blank(order, labels, ask_label=ask_label)
            found = self._priors[key] = self.backend.score(
                Ask(text), labels + ([ask_label] if ask_label else []))
        return found

    def _settle(self, question: str, options: list[str], scores: dict[str, float],
                labelling: dict[str, str], passes: int, latency: int, *,
                context, images, audio, allow_ask: bool, margin: float,
                kind: str, note: str = "") -> Decision:
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best, best_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else best_score - 99.0
        gap = best_score - runner_up

        ask = False
        reason = ""
        if allow_ask and best == ASK_TEXT:
            ask, reason = True, "判定器が「人に聞く」を選びました"
        elif gap < margin:
            # **聞けないと言われたなら、必ず選ぶ。** ここで ask を立てると
            # ``index`` が -1 のまま返り、呼んだ側が ``choices[-1]`` を——
            # つまり**いちばん最後の選択肢を黙って**——選ぶことになる。
            # 実際に、常駐の「返事のあと」でそれが起きた。
            ask = allow_ask
            reason = (f"1 位と 2 位の差が {gap:.2f}（しきい値 {margin:.2f}）しか"
                      f"ありません: 「{best}」と「{ranked[1][0]}」")
            if not ask:
                reason = f"迷いましたが、聞けないので「{best}」にしました（差 {gap:.2f}）"
        else:
            reason = f"「{best}」（差 {gap:.2f}）"
        if note:
            reason = f"{reason}{note}"

        question_text = ""
        if ask:
            question_text = self.word(question, options, context=context,
                                      images=images, audio=audio)

        decision = Decision(
            choice="" if ask else best,
            index=-1 if ask else options.index(best),
            ask=ask,
            question=question_text,
            margin=gap,
            scores=dict(ranked),
            passes=passes,
            latency_ms=latency,
            model=self.describe(),
            reason=reason,
        )
        self.log(f"judge  {kind or '判断'}: {reason}  {latency} ms")
        if self.record is not None:
            self.record(decision, {"question": question, "choices": options,
                                   "labels": labelling, "kind": kind,
                                   "images": len(images), "audio": len(audio)})
        return decision

    # -- 書かせる ----------------------------------------------------------

    def word(self, question: str, options: Sequence[str], *,
             context: prompt_module.Context | None = None,
             images: Sequence[bytes] = (), audio: Sequence[bytes] = ()) -> str:
        """人に聞く 1 文を判定器に書かせる。書けなければ素の質問を返す。"""
        text = prompt_module.question_for_human(question, [str(o) for o in options],
                                                context=context)
        try:
            said = self.backend.say(Ask(text, tuple(images), tuple(audio)), limit=80)
        except JudgeUnavailable as exc:
            self.log(f"judge  質問文を作れませんでした: {exc}")
            return question
        said = said.strip().splitlines()[0].strip() if said.strip() else ""
        return said or question

    def write(self, instruction: str, *, context: prompt_module.Context | None = None,
              images: Sequence[bytes] = (), audio: Sequence[bytes] = (),
              limit: int = 700) -> str:
        """自然言語で書かせる。下書きづくり専用で、実行中の判断には使わない。"""
        lines = [instruction.strip()]
        body = context.lines() if context else []
        if body:
            lines += ["", "［いまの状況］", *body]
        return self.backend.say(Ask("\n".join(lines), tuple(images), tuple(audio)),
                                limit=limit)
