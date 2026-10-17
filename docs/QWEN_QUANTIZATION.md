# Qwenの量子化を選ぶ・会社PCへ更新する（D-080、2026-10-06）

Qwen3.6-35B-A3BのQ4_K_M・IQ2_S・IQ1_Mを明示して選べるようにした。
各量子化の下に「標準」「速さ優先」「確かめなし」がある。
この3設定はR10の運用設定で、量子化の名前ではない。

## 会社PCへ更新する

1. 会社PCのR10を右クリックの「終わる」で終了する。
2. `r10-20261006-qwen-quantizations.zip` を展開し、中の `r10` の内容を
   `C:\Users\R1101\sato\r10` へ上書きする。`r10\r10` と二重に置かない。
3. 現在使っている `(r10)` 環境のPowerShellで確認し、起動する。

```powershell
cd C:\Users\R1101\sato\r10
python -m r10.cli loadsets
python pet.py
```

以前から `pip install -e .` で動かしている環境なら上書きしたソースを読む。
まだ別の版のソースを読む場合は、その環境で `python -m pip install -e .` を実行する。
追加のPython依存やllama.cppの更新は今回入れていない。
通知領域のR10アイコンかペットを右クリックし、次の順で選ぶ。

```text
頭（ロードセット）
  Qwen3.6-35B-A3B Q4_K_M
    標準 / 速さ優先 / 確かめなし
  Qwen3.6-35B-A3B IQ2_S
    標準 / 速さ優先 / 確かめなし
  Qwen3.6-35B-A3B IQ1_M
    標準 / 速さ優先 / 確かめなし
```

選択中の量子化と設定に印が付く。仕事中・測定中は切り替えられない。
モデルが無い項目は無効になり、その旨を表示する。
Gemmaの選択肢は従来どおり残る。

## ファイルとロードセットid

利用者が報告した `C:\tools\models\Qwen3.6-35B-A3B` 内の次の名前に対応する。
ファイル名の変更は不要。同じフォルダのmmprojを共用する。
ZIPにはモデル重み、llama.cpp、会社PCの業務・記憶・設定・測定ログを含めない。

| 量子化 | ファイル名 | 標準 | 速さ優先 | 確かめなし |
|---|---|---|---|---|
| Q4_K_M | Qwen3.6-35B-A3B-Q4_K_M.gguf | qwen36-35b | qwen36-35b-fast | qwen36-35b-nocheck |
| IQ2_S | Qwen_Qwen3.6-35B-A3B-IQ2_S.gguf | qwen36-35b-iq2s | qwen36-35b-iq2s-fast | qwen36-35b-iq2s-nocheck |
| IQ1_M | Qwen_Qwen3.6-35B-A3B-IQ1_M.gguf | qwen36-35b-iq1m | qwen36-35b-iq1m-fast | qwen36-35b-iq1m-nocheck |

目のファイルは `mmproj-Qwen3.6-35B-A3B-BF16.gguf`。
CLI一覧の「モデル:」に、選ぶidと実際のGGUF名の組を表示する。

以前はモデル名の部分一致で見つかった最初のGGUFを使っていたため、Qwenの同じ
プリセット3つが量子化違いのどれか1つを指していた。新しい組み込み設定は、
モデル名と量子化名の両方を照合する。Qwen_の接頭辞、大小文字、分割ファイルの
1本目の接尾辞に対応し、IQ1_SやIQ1_M_EXTRAなど近い名前を選ばない。

旧id、Q4の起動引数、Q4で測った完了の基準、保存済み選択は保つ。
IQは別idのため、Q4の測定結果や完了の基準のすすめを流用しない。
量子化の指定が無い旧形式の自作 `loadsets/*.json` は、従来の部分一致を保つ。
自作の組も量子化を固定するには `"quantization": "IQ1_M"` などを追加する。

## 性能を比べる

「IQ1が最速」「IQ2が品質と速度の最良の釣り合い」とは、まだ測っていない。
今回の「速さ優先」はQ4で使ってきた読み込み引数と画像サイズの設定名。
IQに同じ設定を使っても、速さや当たりを保証するものではない。
IQの済んだかの基準はR10の未測定時の値2.0から始め、会社PCで測った値があれば
そのidの結果を使う。Q4速さ優先の0.5をIQへ移さない。

同じ会社PCで、同じ運用設定を比べる。

```powershell
python -m r10.cli clickbench run --loadset qwen36-35b-fast
python -m r10.cli clickbench run --loadset qwen36-35b-iq2s-fast
python -m r10.cli clickbench run --loadset qwen36-35b-iq1m-fast
python -m r10.cli clickbench report
```

まず短く試すなら各runに `--quick` を付ける。比較する回すべてで同じ条件にする。
開発機と会社PCの時間を同じ列の比較値として混ぜない。

## 開発側で確認した範囲

報告された3ファイル名とmmprojを一時フォルダに置く試験で、探索・各メニューの
選択・起動コマンドの `-m` ・量子化切替時の起動条件の不一致を確認した。
これは名前・設定・接続の試験で、台本のGGUFをモデルとして読み込んでいない。
量子化メニューの修正時点では、この開発機にIQ1_M・IQ2_Sの重みが無く実推論は未検証だった。
Q4は既存の重みをCLIで正しく認識していた。追加18件・関連86件が通過した。
全体テストと梱包の検証はD-080に記録する。

2026-10-06、その後の利用者の依頼で開発機へIQ1_MとBF16のmmprojを導入した（D-082）。
入手元は[bartowski/Qwen_Qwen3.6-35B-A3B-GGUF](https://huggingface.co/bartowski/Qwen_Qwen3.6-35B-A3B-GGUF)、
revisionは`5c2410d71524f4f72b023ce8daf7a80528226d5f`。
公開SHA256との一致を確認して、`C:\tools\models\Qwen3.6-35B-A3B`へ配置した。

| ファイル | bytes | SHA256 |
|---|---:|---|
| Qwen_Qwen3.6-35B-A3B-IQ1_M.gguf | 9,421,649,536 | d291e12a0f693b5f14c11bb1278ba43b432b2b6f6c33c7fdaf750c214ff83f28 |
| mmproj-Qwen_Qwen3.6-35B-A3B-bf16.gguf | 902,822,240 | 1c625f05cd52e90abc76a5f756226c3a5fe279593379c22f6c6846c970a0cd18 |

既存llama.cpp build 11052（commit eb1e1f495）を更新せずに使い、
`qwen36-35b-iq1m-fast`で起動10.72秒、自己紹介と合成画像の赤・青の2問を確認した。
自己紹介は「私の名前はてるてるです」。画像の返答はred・blueと一致し、1.29秒・0.73秒。
これは起動と画像入力の確認で、135か所の指す力や実画面の業務の精度比較ではない。
試験中のGPU全体の使用量は11,229MiB／12,288MiB。
IQ2_Sは未導入、IQ1_Mの完了基準の追加測定もまだ行っていない。

このPCの起動時の選択をIQ1_Mの「速さ優先」へ保存し、ペット本体でも同じ頭の準備完了を確認した。
通知領域と吹き出しのキャラクター名は「てるてる」。声を文字に起こす係はGemmaをCPUで動かす。
再起動はこの作業場所で`python pet.py`。他の量子化と運用設定は右クリックの献立から選べる。
