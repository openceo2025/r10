"""目と耳が本当に届いているかを、毎回その場で確かめる。

``/props`` が ``vision: true`` と言っていても、**渡した絵がモデルに届いて
いるとは限らない**。形式が合わない、大きすぎて落ちた、こちらの組み立てが
間違っている——どれも「届いていない」なのに、返事はそれらしく返ってくる。
判定器は必ず何かを選ぶので、**届いていないことが当たり外れの形でしか出ない**。

だから当てさせる。

``目`` 3 桁の数字を 1 枚に描き、4 つの候補から選ばせる。届いていなければ
      当たるのは 1/4
``耳`` 4 つの品物から 1 つを読み上げ、同じ 4 つから選ばせる。日本語で読む

何回か振って、何回当たったかを出す。**1 回では偶然と区別できない**ので、
既定は 3 回。外した回の中身（何を出して、何を選んだか）もそのまま残す。

r10 のどこからでも呼べる。管理画面の「実験室」がこれを押すし、`r10 doctor`
より踏み込んだ確かめ方として単体でも使える。
"""

from __future__ import annotations

import random
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# 読み上げに使う品物。**音だけで区別がつく**ものを選ぶ。2 拍の語（「かさ」）
# は読み上げが短すぎて、届いていても聞き取れずに外した（実測）。3 拍以上で、
# 頭も終わりも重ならないものだけにする。
THINGS = ("みかん", "とけい", "でんしゃ", "さかな", "ぼうし", "ひこうき")
# 迷って外したのか、そもそも届いていないのか。この差より小さければ前者。
UNSURE = 1.0
ROUNDS = 3
# 数字は 3 桁。4 桁にすると、読めていても 1 桁ずれで外す。
LOW, HIGH = 100, 999


@dataclass
class Probe:
    """1 回ぶんの確かめ。"""

    kind: str  # 目 / 耳
    target: str  # 出したもの
    chose: str  # 選んだもの
    choices: list[str] = field(default_factory=list)
    margin: float = 0.0
    latency_ms: int = 0
    asked: bool = False  # 判定器が「人に聞く」に倒れた
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.chose == self.target


@dataclass
class Result:
    """1 つの感覚ぜんぶ。"""

    kind: str
    probes: list[Probe] = field(default_factory=list)
    skipped: str = ""  # 試せなかった理由

    @property
    def hits(self) -> int:
        return sum(1 for probe in self.probes if probe.ok)

    @property
    def total(self) -> int:
        return len(self.probes)

    @property
    def ok(self) -> bool:
        """全部当たって初めて「届いている」。**1 回でも外したら疑う。**"""
        return bool(self.probes) and self.hits == self.total

    @property
    def confident_miss(self) -> bool:
        """**自信を持って外した**回があるか。

        差が小さいまま外したのは「聞き取れなかった」。差が開いたまま外した
        のは「別のものが届いている」——後者のほうがずっと悪い。
        """
        return any(not p.ok and p.margin >= UNSURE for p in self.probes)

    def line(self) -> str:
        if self.skipped:
            return f"{self.kind}: 試せませんでした（{self.skipped}）"
        if not self.probes:
            return f"{self.kind}: 試していません"
        if self.ok:
            mark = "届いています"
        elif self.confident_miss:
            mark = "**届いていないかもしれません**（自信を持って外しました）"
        else:
            mark = "届いてはいますが、判別できない回がありました（差が小さい）"
        took = sum(p.latency_ms for p in self.probes) // max(1, self.total)
        return f"{self.kind}: {self.hits}/{self.total} 正解 — {mark}（平均 {took} ms）"


# ---------------------------------------------------------------------------
# 目
# ---------------------------------------------------------------------------


def number_image(value: int, size: tuple[int, int] = (420, 200)):
    """数字を 1 つだけ、大きく描いた絵。まぎれるものを置かない。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = None
    for name in ("arialbd.ttf", "seguisb.ttf", "DejaVuSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(name, 96)
            break
        except OSError:
            continue
    draw.text((size[0] / 2, size[1] / 2), str(value), fill="black",
              font=font, anchor="mm")
    return image


def check_vision(judge, rounds: int = ROUNDS, seed: int | None = None) -> Result:
    """数字を見せて、当てさせる。"""
    from r10.judge.marks import to_png

    out = Result("目（画像）")
    if not _can(judge, "vision"):
        out.skipped = "このモデルは目を持っていません"
        return out
    dice = random.Random(seed)
    for _ in range(max(1, rounds)):
        target = dice.randint(LOW, HIGH)
        choices = _spread(dice, target, rounds=3)
        png = to_png(number_image(target), limit=0)
        out.probes.append(_ask(
            judge, "目", str(target), [str(c) for c in choices],
            "この画像に大きく書かれている数字はどれですか。",
            images=[png]))
    return out


def _spread(dice: random.Random, target: int, rounds: int = 3) -> list[int]:
    """本物と、見分けのつく偽物。**近すぎる数字を並べない。**

    桁が 1 つ違うだけの候補を混ぜると、読めていても外す。ここで測りたいのは
    「届いているか」であって「細かく読めるか」ではない。
    """
    picked = [target]
    while len(picked) < rounds + 1:
        other = dice.randint(LOW, HIGH)
        if all(abs(other - seen) > 80 for seen in picked):
            picked.append(other)
    dice.shuffle(picked)
    return picked


# ---------------------------------------------------------------------------
# 耳
# ---------------------------------------------------------------------------


def speak(text: str) -> bytes:
    """Windows の読み上げで日本語の音を作る。声が無ければ空。"""
    path = Path(tempfile.gettempdir()) / "r10_selftest.wav"
    script = (
        'Add-Type -AssemblyName System.Speech;'
        '$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;'
        '$v = $s.GetInstalledVoices() | Where-Object '
        '{ $_.VoiceInfo.Culture.Name -eq "ja-JP" };'
        'if (-not $v) { exit 2 };'
        '$s.SelectVoice($v[0].VoiceInfo.Name);'
        '$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo('
        '16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,'
        ' [System.Speech.AudioFormat.AudioChannel]::Mono);'
        f'$s.SetOutputToWaveFile("{path}", $f);'
        f'$s.Speak("{text}");'
        '$s.SetOutputToNull(); $s.Dispose()')
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                              capture_output=True, timeout=60)
    except Exception:
        return b""
    if done.returncode != 0 or not path.exists():
        return b""
    return path.read_bytes()


def check_hearing(judge, rounds: int = ROUNDS, seed: int | None = None) -> Result:
    """品物の名前を読み上げて、当てさせる。"""
    out = Result("耳（音声）")
    if not _can(judge, "audio"):
        out.skipped = "このモデルは耳を持っていません"
        return out
    dice = random.Random(seed)
    things = list(THINGS)
    for _ in range(max(1, rounds)):
        dice.shuffle(things)
        target, others = things[0], things[1:4]
        wav = speak(f"これは、{target}、です。")
        if not wav:
            out.skipped = "日本語の読み上げ音声を作れません"
            return out
        choices = [target, *others]
        dice.shuffle(choices)
        out.probes.append(_ask(
            judge, "耳", target, choices,
            "この音声は、どれについて話していますか。", audio=[wav]))
    return out


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------


def _can(judge, sense: str) -> bool:
    backend = getattr(judge, "backend", judge)
    modalities = getattr(backend, "modalities", lambda: {})()
    return bool(modalities.get(sense, True))


def _ask(judge, kind: str, target: str, choices: list[str], question: str,
         *, images=(), audio=()) -> Probe:
    clock = time.monotonic()
    try:
        decision = judge.choose(question, choices, images=images, audio=audio,
                                allow_ask=False, kind=f"届いているか（{kind}）")
    except Exception as exc:
        return Probe(kind, target, "", choices,
                     latency_ms=int((time.monotonic() - clock) * 1000),
                     detail=f"{type(exc).__name__}: {exc}")
    return Probe(kind, target, decision.choice, choices, decision.margin,
                 decision.latency_ms, decision.ask, decision.reason)


def check_all(judge, rounds: int = ROUNDS, seed: int | None = None) -> list[Result]:
    return [check_vision(judge, rounds, seed), check_hearing(judge, rounds, seed)]


def report(results: list[Result]) -> str:
    lines: list[str] = []
    for result in results:
        lines.append(result.line())
        for probe in result.probes:
            mark = "○" if probe.ok else "×"
            lines.append(f"    {mark} 出した: {probe.target}　"
                         f"選んだ: {probe.chose or '（選べず）'}　"
                         f"差 {probe.margin:.2f}　{probe.latency_ms} ms")
            if probe.detail and not probe.ok:
                lines.append(f"        {probe.detail}")
        lines.append("")
    return "\n".join(lines).rstrip()
