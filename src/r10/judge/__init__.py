"""判定器 — 「選ぶのは SLM、実行と状態を持つのは R10」。

r10 の中で小さなモデルが呼ばれるのは、**r10 が次を決められない場所だけ**。
そこには人が印を付けてある（element.yaml の ``judge:``、プログラムの
``判断()``）。印の無いところでは、いままでどおり 1 行も呼ばれない。

    from r10.judge import open_judge

    judge = open_judge()                      # 立ち上げから面倒を見る
    got = judge.choose("今日の行はどれ",
                       ["8 日（日）", "9 日（月）"],
                       images=[png])
    if got.ask:
        speak(got.question)                   # 迷ったので人に聞く

中身の分かれ方:

``backend``  相手（llama.cpp、あるいはテスト用の台本）
``prompt``   渡す文の形。校正が同じ形を要るので 1 か所に閉じてある
``choice``   並べ替え・校正・margin・人に聞く判断
``marks``    画面に印を描いて選ばせる（Set-of-Mark）
``server``   ``llama-server`` を見つけて立ち上げる
"""

from __future__ import annotations

from typing import Callable

from r10.judge.backend import Ask, Backend, JudgeUnavailable, Llama, Scripted
from r10.judge.jev import Jev
from r10.judge.choice import (ALPHABET, ASK_LABEL, ASK_TEXT, DEFAULT_MARGIN,
                              DEFAULT_PASSES, Decision, Judge)
from r10.judge.marks import Mark, paint, rows_as_marks, to_png
from r10.judge.prompt import Context
from r10.judge.server import Server, Settings, explain

__all__ = [
    "ALPHABET", "ASK_LABEL", "ASK_TEXT", "Ask", "Backend", "Context",
    "DEFAULT_MARGIN", "DEFAULT_PASSES", "Decision", "Judge", "JudgeUnavailable",
    "Jev", "Llama", "Mark", "Scripted", "Server", "Settings", "explain",
    "open_judge", "paint", "rows_as_marks", "to_png", "use_settings",
]

_shared: Server | None = None


def shared_server() -> Server:
    """1 つの ``llama-server`` を、この Python の中で使い回す。

    モデルの読み込みは 10 秒前後かかる。判断のたびに立ち上げ直すようでは
    1 秒に 1 回にならない（OCR のエンジンを使い回すのと同じ理由）。
    """
    global _shared
    if _shared is None:
        _shared = Server()
    return _shared


def use_settings(settings: Settings) -> Server:
    """判定器を設定ごと入れ替える。**動いているものは落としてから。**

    モデルを替えるには llama-server を立て直すしかない（読み込み済みの重みを
    差し替える道が無い）。r10 が立ち上げたものでなければ落とせないので、
    その場合は立て直したつもりで古いモデルに繋がる——:meth:`Server.using`
    で名前を確かめられるようにしてある。
    """
    global _shared
    if _shared is not None:
        _shared.stop()
    _shared = Server(settings)
    return _shared


def use_server(server: Server) -> Server:
    """判定器を、用意した :class:`Server`（ロードセットで作ったもの）に入れ替える。"""
    global _shared
    if _shared is not None and _shared is not server:
        _shared.stop()
    _shared = server
    return _shared


def open_judge(*, log: Callable[[str], None] | None = None,
               record=None, settings: Settings | None = None) -> Judge:
    """使える判定器を返す。使えなければ :class:`JudgeUnavailable`。

    **黙って別のやり方には落ちない。** 例外の文に、入れ方と立ち上げ方が
    そのまま入っている（:func:`r10.judge.server.explain`）。
    """
    server = shared_server() if settings is None else Server(settings)
    backend = server.ensure(log=log or (lambda _m: None))
    return Judge(backend, passes=server.settings.passes,
                 margin=server.settings.margin, log=log, record=record)
