"""実行中の合図 — 止まれ、待て、いまどこまで進んだ。

丸をクリックしたときに止まる、というのは書くと 1 行だが、止まる場所を用意して
おかないと成立しない。ここはその置き場で、実行の各層（上位層の文の切れ目、実行
要素の手順の切れ目、待機ループの中）が同じものを見る。
"""

from __future__ import annotations

import threading
from typing import Callable


class Aborted(Exception):
    """人が止めた。エラーではないので、失敗として扱わない。"""


class Control:
    """一時停止と中断、それに進捗。

    一時停止はスレッドの ``Event`` で待たせる。ポーリングで待つと、止めた直後の
    1 手が滑り込んでしまう。
    """

    def __init__(self, on_progress: Callable[[float], None] | None = None):
        self._resume = threading.Event()
        self._resume.set()
        self._aborted = False
        self.on_progress = on_progress
        self._frames: list[tuple[int, int]] = []
        # 進捗は後戻りしない。最後の枠を畳んだ瞬間に 0 に戻ってしまうし、
        # 満ちていたものが減るのは、見ている人には「やり直している」に見える。
        self._peak = 0.0

    # -- 合図 ---------------------------------------------------------------

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def aborted(self) -> bool:
        return self._aborted

    def pause(self) -> None:
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    def abort(self) -> None:
        self._aborted = True
        self._resume.set()  # 待っている側を起こしてから止める

    def checkpoint(self) -> None:
        """止まってよい場所。中断なら例外、一時停止なら再開まで待つ。"""
        if self._aborted:
            raise Aborted()
        if not self._resume.is_set():
            self._resume.wait()
        if self._aborted:
            raise Aborted()

    # -- 進捗 ---------------------------------------------------------------
    #
    # 全体の手数は始まる前には分からない（繰り返しの回数が実行時に決まる）ので、
    # 入れ子の「何番目 / 全部で何個」を積んで、その割合から出す。

    def enter(self, total: int) -> None:
        self._frames.append((0, max(1, total)))
        self._report()

    def advance(self, index: int) -> None:
        if self._frames:
            _done, total = self._frames[-1]
            self._frames[-1] = (index, total)
            self._report()

    def leave(self) -> None:
        if self._frames:
            self._frames.pop()
        self._report()

    @property
    def progress(self) -> float:
        return self._peak

    def _measure(self) -> float:
        value = 0.0
        span = 1.0
        for done, total in self._frames:
            value += span * done / total
            span /= total
        return min(1.0, max(0.0, value))

    def _report(self) -> None:
        self._peak = max(self._peak, self._measure())
        if self.on_progress is not None:
            self.on_progress(self._peak)
