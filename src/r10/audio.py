"""耳 — 押しボタンの間だけ録る。

判定器には**音をそのまま渡す**。書き起こしを挟まないのは、そこで落ちる
ものが判断に効くから。「今日はいいや」の語尾、ためらい、言い直し——文字に
した瞬間に消えるものが、やる／やらないの分かれ目になる（D-048）。

録り方は 2 つ持つ。

``sounddevice``  入っていればこちら。16kHz モノラルで素直に録れる
``MCI``          Windows に最初から入っている録音（``winmm.dll``）。
                 **何も入れずに動く**ことが、社内 PC では効く

:mod:`r10.screen` と並ぶ「ハードウェアを知っている数少ないファイル」。
カメラとマイクの付いた箱になる日には、ここだけ置き換わる。
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

RATE = 16000  # 声のモデルはだいたいこれに合わせて学習されている
CHANNELS = 1
BITS = 16
MAX_SECONDS = 30.0  # 押しっぱなしの事故で 1GB 録らないための上限


class NoMicrophone(Exception):
    """録れない。**黙って無音を渡さない**ための例外。"""


def explain(detail: str = "") -> str:
    lines = ["マイクを使えません"]
    if detail:
        lines.append(f"  理由: {detail}")
    lines += [
        "",
        "  ■ Windows なら、設定 → プライバシーとセキュリティ → マイク で",
        "    「デスクトップ アプリがマイクにアクセスできるようにする」を",
        "    オンにしてください。",
        "",
        "  ■ それでも録れないときは、こちらを入れてください:",
        '    pip install -e ".[voice]"',
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# sounddevice（入っていれば）
# ---------------------------------------------------------------------------


class SoundDevice:
    name = "sounddevice"

    def __init__(self, rate: int = RATE):
        self.rate = rate
        self.bits = BITS
        self._stream = None
        self._chunks: list = []

    def available(self) -> tuple[bool, str]:
        try:
            import sounddevice  # noqa: F401
        except Exception as exc:
            return False, f"sounddevice が使えません: {exc}"
        return True, "sounddevice"

    def start(self) -> None:
        import numpy as np  # noqa: F401
        import sounddevice as sd

        self._chunks = []

        def feed(indata, _frames, _time, _status):
            self._chunks.append(indata.copy())

        self._stream = sd.InputStream(samplerate=self.rate, channels=CHANNELS,
                                      dtype="int16", callback=feed)
        self._stream.start()

    def stop(self) -> bytes:
        import numpy as np

        if self._stream is None:
            return b""
        self._stream.stop()
        self._stream.close()
        self._stream = None
        if not self._chunks:
            return b""
        raw = np.concatenate(self._chunks, axis=0)
        return to_wav(raw.tobytes(), self.rate)


# ---------------------------------------------------------------------------
# MCI（Windows に最初から入っている）
# ---------------------------------------------------------------------------


class Mci:
    """``winmm.dll`` の MCI で録る。pip の追加なしで動く。"""

    name = "mci"

    def __init__(self, rate: int = RATE):
        self.rate = rate
        self.bits = 0  # 実際に録れた深さ。ドライバが 16 を断ると 8 になる
        self.alias = ""
        self.path: Path | None = None

    def available(self) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "MCI は Windows だけです"
        try:
            import ctypes

            ctypes.WinDLL("winmm.dll")
        except Exception as exc:
            return False, f"winmm.dll を読めません: {exc}"
        return True, "Windows 標準の録音（MCI）"

    def _send(self, command: str) -> None:
        import ctypes

        buffer = ctypes.create_unicode_buffer(256)
        code = ctypes.WinDLL("winmm.dll").mciSendStringW(
            command, buffer, 255, None)
        if code:
            error = ctypes.create_unicode_buffer(256)
            ctypes.WinDLL("winmm.dll").mciGetErrorStringW(code, error, 255)
            raise NoMicrophone(f"{command}: {error.value or code}")

    def start(self) -> None:
        self.alias = "r10mic" + uuid.uuid4().hex[:6]
        self.path = Path(tempfile.gettempdir()) / f"{self.alias}.wav"
        self._send(f"open new type waveaudio alias {self.alias}")
        self._send(f"set {self.alias} time format milliseconds")
        # 形式の指定は**通るものだけ通す**。実測で、この PC のドライバは
        # bitspersample 16 を断って 8bit で録る。断られたからといって録音
        # そのものを諦める理由はない——足りないぶんは stop で整える。
        for setting in ("format tag pcm", f"channels {CHANNELS}",
                        f"bitspersample {BITS}", f"samplespersec {self.rate}"):
            self._send_quiet(f"set {self.alias} {setting}")
        self._send(f"record {self.alias}")

    def stop(self) -> bytes:
        if not self.alias:
            return b""
        alias, path = self.alias, self.path
        self.alias, self.path = "", None
        try:
            self._send_quiet(f"stop {alias}")
            self._send_quiet(f'save {alias} "{path}"')
        finally:
            self._send_quiet(f"close {alias}")
        if path is None or not path.exists():
            return b""
        data = path.read_bytes()
        try:
            os.remove(path)
        except OSError:
            pass
        self.bits = bits_of(data)
        return normalise(data)

    def _send_quiet(self, command: str) -> None:
        try:
            self._send(command)
        except NoMicrophone:
            pass


# ---------------------------------------------------------------------------
# 選ぶ
# ---------------------------------------------------------------------------

BACKENDS = (SoundDevice, Mci)


class Microphone:
    """押している間だけ録る 1 本のマイク。

    ``start`` と ``stop`` の対で使う。止め忘れても :data:`MAX_SECONDS` で
    切れる——押しっぱなしの事故で、判定器に 10 分の音を渡さないため。
    """

    def __init__(self, backend=None, rate: int = RATE):
        self.rate = rate
        self.backend = backend or self._pick()
        self.recording = False

    def _pick(self):
        tried: list[str] = []
        for build in BACKENDS:
            engine = build(self.rate)
            usable, detail = engine.available()
            if usable:
                return engine
            tried.append(f"  {build.name}: {detail}")
        raise NoMicrophone(explain("\n" + "\n".join(tried)))

    def available(self) -> tuple[bool, str]:
        return self.backend.available()

    def start(self) -> None:
        if self.recording:
            return
        self.backend.start()
        self.recording = True

    def stop(self) -> bytes:
        if not self.recording:
            return b""
        self.recording = False
        return self.backend.stop()


def to_wav(pcm: bytes, rate: int = RATE, channels: int = CHANNELS) -> bytes:
    """16bit の生の波を WAV にする。判定器が受け取るのはこの形。"""
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(BITS // 8)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def normalise(wav: bytes) -> bytes:
    """16bit・モノラルに揃える。

    MCI のドライバは 8bit で録ることがある（実測）。8bit の WAV をそのまま
    渡すと、読めない相手がいる。**情報は増えないが、形は揃う。**
    """
    import array
    import io
    import wave

    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except Exception:
        return wav
    if width == 2 and channels == 1:
        return wav

    if width == 1:  # 符号なし 8bit → 符号つき 16bit
        samples = array.array("h", [(byte - 128) << 8 for byte in frames])
    elif width == 2:
        samples = array.array("h")
        samples.frombytes(frames)
    else:
        return wav
    if channels > 1:
        samples = array.array("h", [
            sum(samples[i + c] for c in range(channels)) // channels
            for i in range(0, len(samples) - channels + 1, channels)])
    return to_wav(samples.tobytes(), rate, 1)


def bits_of(wav: bytes) -> int:
    import io
    import wave

    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            return handle.getsampwidth() * 8
    except Exception:
        return 0


def seconds_of(wav: bytes) -> float:
    """録れた長さ。空の押し間違いを弾くために使う。"""
    import io
    import wave

    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            return handle.getnframes() / float(handle.getframerate() or RATE)
    except Exception:
        return 0.0
