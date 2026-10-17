# Jev-Omniを置き換え前に測る

2026-10-05。ペットの次の一手・返事・夢は文章やJSONを要するので、選ぶだけの頭を
ペットに入れる前に、入力、振り分け、済んだか、押す場所を順に測る（D-077）。
Qwenのロードセットと既存の座標探索は残す。

## 入手したもの

- 上流: <https://huggingface.co/akhilaaa3/Jev-Omni>。
  GGUF変換元のrevisionは `5addda86ddee081a68fb067477ea100c221b8917`。
- 非公式GGUF: <https://huggingface.co/ngquocvinh/Jev-Omni-GGUF>。
  今回固定したrevisionは `f07b38e109cbc9b338029f88faeb3e6b6f894c73`。
- 置き場所: `C:/models/Jev-Omni-GGUF/`。モデル、mmproj、判断の頭、公開アダプタを
  同じ場所に置く。各ファイルのSHA256は配布元の `SHA256SUMS.txt` と照合する。
- llama.cpp: `C:/tools/llama.cpp/llama-server.exe`、build 11052、commit `eb1e1f495`。
  既存の実行ファイルは書き換えない。

## 専用の立ち上げ方

```powershell
C:/tools/llama.cpp/llama-server.exe -m C:/models/Jev-Omni-GGUF/Jev-Omni-Q4_K_M.gguf --mmproj C:/models/Jev-Omni-GGUF/mmproj-jev-omni.gguf --embedding --pooling none --embd-normalize -1 --fit on -c 4096 -b 2048 -ub 1024 --parallel 1 --cache-ram 0 --fit-target 2048 --host 127.0.0.1 --port 8097
```

`--fit` のGPU/CPU配分は、その時点の空きVRAMによって変わる。今回のPCでは別の
PythonプロセスなどもメモリとVRAMを使っていた。`nvidia-smi` はGPU全体の使用量、
RAMはサーバーのWorking Setとホスト全体の使用量を残す。各問題後のサンプルであり、
瞬間の最大値やサーバー単独のVRAMとは呼ばない。

`Server` にこのロードセットを渡すと、専用の埋め込みモードで立ち上げる。
切断時はD-075と同じ `revive` で同じリクエストを一度だけ再送する。
ペットの保存設定や `pet.json` は測定で触らない。

## 入力と確率

`JevOmni` は `Judge.choose` のnative経路で選択肢をそのまま受け取る。
画像や音を添えた問いは `/embedding` に実際のバイト列をbase64で渡す。
文字だけは `/embeddings`。最後の3840次元の未正規化埋め込みに、配布された
FP32の `mu` / `sd` / `linear.weight` / `linear.bias` を当てる。
R10には自然対数の確率を返し、記録には確率、対数確率、1位と2位の差を残す。
画像や音の受け取り口が無い、埋め込みが不正、判断の頭が無い場合は
`JudgeUnavailable`、接続が切れた場合は `JudgeGone` を出す。

## 測定用のコマンド

```powershell
python tools/jev_omni/measure.py --only stage0
python tools/jev_omni/measure.py --only talk
python tools/jev_omni/measure.py --only done
python tools/jev_omni/measure.py --only revive
python tools/jev_omni/measure.py --only point --loadset jev-omni-q4-marks
python tools/jev_omni/measure.py --only point --loadset jev-omni-q4-quarters
python tools/jev_omni/measure.py --only point --loadset jev-omni-q4-quarters --quant q6 --fine
```

`stage0` の音声には `runs/jev-omni/stage0/voice.wav` が要る。正規化済みの
モノラル16kHz WAVを直接渡すため、この道ではffmpegによる変換は要らない。
公開アダプタの音声ファイル変換や動画入力にはffmpegが必要。
合成音声と同じ長さの無音で入力を確かめ、音声の内容を判別する性能とは分ける。

本測定は `-ub 1024`。2048ではRAMの空きが少ない時に120秒の時間切れが起き、
512では520トークンの画像入力を物理バッチに収められなかった。再現用の
`--small-batch` は1024の条件を明示し、過去の2048の記録と別のIDを付ける。
接続で止まった指す測定は同じロードセットと `--resume <途中の結果フォルダ>` で
再開できる。元の失敗を残し、再試行の一問には失敗した試行の時間も加える。

Q6は同じフォルダに `Jev-Omni-Q6_K.gguf` を置き、測定コマンドに `--quant q6` を付ける。
比較元と別のPCなら先にそのPCでQwenを測る。今回の比較元は同じ `moruHome1` の
`runs/clickbench/20261004-125311_qwen36-35b-fast/` とdone/talk専用の回。

## 指す方法

- 印: Windows OCRの箱に番号を描き、画面画像そのものと候補の文字を渡す。
  19候補ずつに分け、該当なしを足して各判断を20択以内にする。候補が無ければ
  点を返さない。文字の無いアイコンをOCR候補に作ったことにはしない。
- 4分割: 既存の `locate` の十字と番号で繰り返す。途中の選択・差も残す。
  このPointer経路はOCRの `snap` を使わない。
- 細かい4分割: `--fine`。既存6段に対して10段・最小8pxにし、小さい部品へ
  中心点を置けない幾何的な制約も確かめる。

JSONを書けないロードセットでは依頼22問を飛ばし、飛ばした数をmetadataに残す。
`--only point` で指す力だけを測れる。各問の選択と資源使用は
`records.jsonl` の `decisions` と `resources`、印の候補は `candidates` に残る。
途中経過も `runs/jev-omni/` に一問ずつ書く。
測定専用の列も `runs/clickbench/compare.html` に並べ、依頼の未測定を空欄にする。

継続の条件は、標準135か所でQwenからの落ちが5問以内、かつ速さか当たりで上回ること。
届かなければ段階2で止め、次の一手を選ぶ段階3やペットの置き換えを行わない。

今回の測定と段階2で止めた理由は [JEV_OMNI_RESULTS.md](JEV_OMNI_RESULTS.md)。
