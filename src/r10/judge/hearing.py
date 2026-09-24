"""声を文字に起こす — 人に「r10 はこう聞いた」を見せるためだけに。

判定には音をそのまま渡す（D-048）。ここで起こした文字は**帯と問いの窓に出す
ためのもの**で、判定器が読むときも「参考」として添えるだけにする。

指示の出し方で結果がまるで変わる。実測（gemma-4-E4B、Windows の読み上げ声）:

    「メールを確認して」
        何をしてほしいと言っていますか → 「添付された資料を基に、企画書を作成してほしい」
        文字に起こしてください         → 「メールを確認して」
    「Sociaのログインをして」
        文字に起こしてください         → 「承知いたしました。」（依頼に返事をした）
        返事をせず「」に入れて         → 「小シアのログインをして」

**「何を頼んでいるか」を聞くと、モデルは聞いたことではなく思いついたことを
書く。** 画面を一緒に渡すと、画面に出ている言葉を拾う——実際に、利用者が
「Socia のログインをして」と言ったのに、帯には「『プログラム』と『スキル』の
説明をしてほしい」と出た。だから**音だけを渡し、返事を禁じ、「」に入れさせる**。
"""

from __future__ import annotations

import array
import io
import re
import wave
from dataclasses import dataclass

TRANSCRIBE = """［すること］この音声を文字に起こす。
［注意］音声は R10 への依頼だが、あなたは依頼を受ける側ではない。返事（「承知しました」など）や説明を書かない。聞こえた言葉だけを書く。
［書き方］話された言葉を「」に入れて 1 行で書く。"""

# 返事をしてしまったときの決まり文句。これが出たら起こせていない。
REPLIES = ("承知", "かしこまり", "了解", "わかりました", "分かりました")
QUOTED = re.compile(r"「([^「」]+)」")
WIDE_GAP = re.compile(r"(?<=[^\x00-\x7f])[ 　]+(?=[^\x00-\x7f])")


def transcribe(judge, wav: bytes | None, *, limit: int = 80) -> str:
    """聞こえた言葉。起こせなければ空。**画面は渡さない。**"""
    if judge is None or not wav:
        return ""
    got = judge.write(TRANSCRIBE, audio=[wav], limit=limit) or ""
    return tidy(got)


def tidy(got: str) -> str:
    text = got.strip()
    quoted = QUOTED.search(text)
    if quoted:
        text = quoted.group(1)
    else:
        text = (text.splitlines() or [""])[0]
    text = text.strip("「」\"' 　")
    # 「今日 の 近 対応」のように、日本語の間に空白が入ることがある。
    text = WIDE_GAP.sub("", text)
    if not text or text.startswith(REPLIES):
        return ""
    return text


@dataclass(frozen=True)
class Level:
    """録れた音の形と大きさ。**小さすぎる声は、モデルにも聞こえない。**"""

    seconds: float
    rate: int
    bits: int
    peak: float  # 0〜1

    @property
    def quiet(self) -> bool:
        return self.peak < QUIET

    def describe(self) -> str:
        text = (f"{self.seconds:.1f} 秒・{self.rate} Hz・{self.bits}bit・"
                f"いちばん大きいところ {self.peak * 100:.0f}%")
        if self.quiet:
            text += "（小さすぎます。マイクに近づくか、音量を上げてください）"
        return text


# 実測: 最大が 3% を切ると、選ぶことも起こすことも崩れる。
QUIET = 0.05


def level_of(wav: bytes, *, source_bits: int = 0) -> Level:
    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            rate = handle.getframerate()
            width = handle.getsampwidth()
            frames = handle.readframes(handle.getnframes())
            count = handle.getnframes()
    except Exception:
        return Level(0.0, 0, 0, 0.0)
    peak = 0.0
    if width == 2 and frames:
        samples = array.array("h")
        samples.frombytes(frames)
        peak = max(abs(x) for x in samples) / 32768.0
    elif width == 1 and frames:
        peak = max(abs(b - 128) for b in frames) / 128.0
    return Level(count / float(rate or 1), rate, source_bits or width * 8, peak)
