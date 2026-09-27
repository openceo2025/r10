"""Publisher → R10 投稿実行の受け口（docs/PUBLISHER.md、D-064）。

OpenCEO Publisher が投稿の中身・投稿先・アカウント・実行時刻を決め、人が
Publisher で最終承認したあとで、R10 に「いま投稿して」と頼む。R10 は**実行
担当**で、中身を作らない・直さない・訳さない・投稿先を推し量らない。

    protocol.py  依頼の形を確かめる・指紋を計算する・状態の決まり
    store.py     依頼 1 件ごとの記録（二重投稿を防ぐ冪等キー）
    server.py    127.0.0.1 だけで待つ HTTP の受け口
    executor.py  受け付けた依頼を、管理画面の実行の道で走らせる
"""
