# OpenCEO の必要時モデル管理（2026-11-22）

OpenCEO 社長の 2026-11-22 の依頼により追加した連携。
`R10_GPU_LIFECYCLE=on-demand` の時だけ有効。通常のネイティブ起動の設定は変えない。

ペットと Publisher の受け口を開いても GPU モデルは読み込まない。
judge.Server.ensure は遅延クライアントを返し、実際の say/score で所有プロセスを起動して準備を待つ。
Session.run/try_element とペットの実ワーカーの終了（正常・失敗・中断）で参照を返し、最後の利用だけが推論子プロセスを停止して終了を待つ。
別プロセスはポートごとの OS ロックを使う。既存 listener は採用・停止しない。
旧 stop-whatever-listens と自動 revive はこの経路では呼ばない。
Windows Job Object は、親の強制終了でも今回の推論子だけを終了させる。
CPU の耳（layers=0）は従来どおり。自動 dream は GPU を起こさない。手動の依頼は実ワーカー内で処理する。

Publisher capabilities の gpu_lifecycle は現在のプロセスのモードを示す追加情報。
投稿の承認、冪等性、開始・完了ステータス、マウスの順番は変更しない。
既に動く旧ペット／Studio／推論プロセスを、この追加コードは自動では移行・終了しない。

回帰: tests/test_model_lifecycle.py。実GPU解放の計測とは別のオフライン検査。
OpenCEO の ADR 0143 と docs/reports/codex-catalog-20261122.json に統合側の判断・記録がある。
