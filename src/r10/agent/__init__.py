"""常駐する側 — 木の上を歩き、覚え、聞き、その日の記録を残す。

:mod:`r10.judge` は「選ぶ」だけの部品。こちらは**選んだあと何をするか**を
持つ。

``trail``      その日のパンくず。判定器にも人にも同じものを渡す
``knowledge``  人が囲んで教えたこと。節ごとに置く
``resident``   常駐の本体。木の上に立ち、次を決める
``proposals``  木の手入れの提案。人が承認するまで入らない
``authoring``  新しいスキルの作り方 3 つと、その選び方
``record``     やってみせてもらったものを手順にする
"""

from __future__ import annotations

__all__ = ["authoring", "knowledge", "proposals", "record", "resident", "trail"]
