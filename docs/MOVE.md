# 別の PC に移す

開発機と会社の PC を行き来するための手順。**r10 そのものは 400KB**で、重いのは
判定器（llama.cpp とモデル）だけ。だから 2 段階に分ける。

1. **r10 を動かす**（zip と conda だけ。判定器は要らない）
2. **判定器を足す**（llama.cpp ＋ 目と耳を持つモデル）

1 だけでも、プログラムの実行・OCR・管理画面・記録は全部動く。判定器が要るのは
`judge:` の印と、声で呼ぶ常駐だけ（docs/DECISIONS.md D-042）。

---

## 1. r10 を動かす

### 持っていくもの

```bash
python tools/pack.py
```

`r10-YYYYMMDD.zip`（400KB 弱）が r10 の隣にできる。中身は r10 そのものだけで、
**その PC で作ったものは 1 つも入っていない**。

```
入っていない: programs/  elements/  sessions/  runs/  logs/  proposals/
```

だから**向こうの r10 フォルダにそのまま上書き展開してよい**。自分のスキルや
業務が消えるかを心配しなくていい、というのがこの分け方の全部。

> 引っ越し（その PC のものも丸ごと運ぶ）なら `python tools/pack.py --all`。

### 向こうでの展開

すでに r10 があるなら、その**親フォルダ**で展開する（zip の中は `r10/…`）。

```
C:\Users\R1101\sato\      ← ここで展開すると C:\...\sato\r10\ に上書きされる
```

### conda で環境を作る

**base には入れない。** 共用の anaconda に入れると、numpy や opencv の版が
他の仕事とぶつかる（実際に一度やられている、D-041）。r10 専用に 1 つ作る。

```bash
conda create -n r10 python=3.12
conda activate r10
cd C:\Users\R1101\sato\r10
pip install -e ".[ocr-windows]"   # sounddevice（16bit 録音）もここで入る
```

`python=3.12` は無難な選択。3.11〜3.13 のどれでも動く（開発機は 3.13）。

**`conda install` は使わない。** r10 の依存は全部 PyPI にあり、conda-forge と
混ぜると解決に時間がかかるうえ版が揃わない。

### 確かめる

```bash
python -m r10.cli doctor
```

これが**足りないものを全部名指しする**。OCR、画面取得、マイク、判定器、
ウィンドウ。緑になっていないところだけ直せばいい。

```bash
python -m pytest -q     # 900 件近く passed（OCR も画面もモデルも無くて通る。無いものの分は skipped）
python studio.py        # 管理画面
```

### つまずきやすいところ

| 症状 | 直し方 |
|---|---|
| `No module named 'r10'` | `pip install -e .` をしていない（`src/` に入っているため） |
| `'r10' は認識されていません` | 短いコマンドは**ユーザー領域の Scripts** に置かれ、そこが PATH に無いことがある。`python -m r10.cli …` と打つか、`doctor` が出す `setx PATH …` の 1 行を実行して開き直す |
| `No module named 'mss'` | 同上。管理画面は押す前に画面で教えてくれる（D-035） |
| Windows OCR が NG | `pip install -e ".[ocr-windows]"`。`winsdk` は PyPI にベータしか無いので `>=1.0.0b10` で指定してある |
| `win32gui` が無い | conda 環境で稀に起きる。`pip install --force-reinstall pywin32` |
| 文字が読めない | ブラウザを 125〜200% に拡大（D-013、D-016） |

**NDLOCR-Lite は入れなくてよい。** 表の 1 行を 1 つの箱にまとめて読むので、
1 文字のセルを指せない（D-039）。表を扱う要素は `ocr: windows` が正解。

---

## 2. 判定器を足す

`judge:` の印か、声で呼ぶ常駐を使うときだけ要る。VRAM は 12GB あれば足りる。

### llama.cpp

[リリース](https://github.com/ggml-org/llama.cpp/releases) から 2 つ落として、
**同じフォルダ**に展開する。

```
llama-<build>-bin-win-cuda-12.4-x64.zip    本体
cudart-llama-bin-win-cuda-12.4-x64.zip     CUDA ランタイム（これが無いと動かない）
```

展開先を `C:\tools\llama.cpp` にすれば、r10 が自分で見つける。別の場所なら
環境変数 `R10_LLAMA_DIR` にそのフォルダを入れる。

**CUDA Toolkit は要らない。** 2 つ目の zip に必要な DLL
（`cudart64_12.dll` `cublas64_12.dll` `cublasLt64_12.dll`）が入っている。

開発機で動かしているのは `build 11052`（Clang 20.1.8, Windows x86_64）。

### モデル

**目と耳の両方が要る。** 画面を見て、押しボタンの声を聞くので、`mmproj`
（目と耳の重み）を持たないモデルは r10 の候補に入らない。

LM Studio で **`gemma-4-E4B-it`（GGUF）** を入れるのがいちばん早い。gguf と
mmproj が並んで置かれ、r10 はそこを探す。

```
%USERPROFILE%\.cache\lm-studio\models\lmstudio-community\gemma-4-E4B-it-GGUF\
    gemma-4-E4B-it-Q4_K_M.gguf          5.3 GB
    mmproj-gemma-4-E4B-it-BF16.gguf     1.0 GB
```

**すでに入れてある gemma では足りないことがある。** mmproj が隣に無ければ、
r10 は「目と耳を持つモデルが見つかりません」と言う。`doctor` で分かる。

別の場所に置くなら、gguf の場所を `R10_JUDGE_MODEL` に入れる。

### 確かめる

```bash
python -m r10.cli doctor
```

```
  判定器（SLM）:
    OK gemma-4-E4B-it-Q4_K_M.gguf（vision、video、audio）@ http://127.0.0.1:8089
```

立ち上げは r10 が自分でやる（`autostart`）。1 回だけ聞いてみるなら:

```bash
python -m r10.cli judge "いま見えているのは何ですか" "勤務表" "エディタ" "ブラウザ" --look
```

設定は `%LOCALAPPDATA%\r10\judge.json`。

目と耳が**本当に届いているか**は、当てさせて確かめられる（D-050）。

```bash
python -m r10.cli senses
```

### 外の判定器（Jev）を使うなら

実験室で見比べるときだけ。**画像も音も渡せず、state は社外に出る**（D-051）。

```bash
setx TYPESAFE_API_KEY "＜console.typesafe.ai で発行したキー＞"
```

`setx` はレジストリに書くので**再起動しても残る**。すでに開いている窓には
環境変数として届かないが、r10 は見つからなければレジストリを読みに行くので、
**管理画面を開き直さなくていい**（`echo $env:TYPESAFE_API_KEY` が空なのは
その窓が古いだけで、入っていないわけではない）。

入れ間違い（URL を貼る、`Bearer ` を付ける、短すぎる）は、送る前に言う。

---

## 3. ペット（人の隣で見て覚える R10）を動かす

D-072 からの作り直し（`python pet.py`）。作りと使い方は [LOOP.md](LOOP.md)。1 と 2 の
あとに足す。r10 の zip にはペット・ループ・クリック性能テストの問題（`bench/click/`）が
入っている。**重いのはモデルだけ**。

### 持っていくもの

| | 何 | 大きさ |
|---|---|---|
| 頭 | `Qwen3.6-35B-A3B-GGUF\Qwen3.6-35B-A3B-Q4_K_M.gguf` | 21.2 GB |
| 頭の目 | `Qwen3.6-35B-A3B-GGUF\mmproj-Qwen3.6-35B-A3B-BF16.gguf` | 0.9 GB |
| 耳 | `gemma-4-E4B-it-GGUF\`（2 で入れたもの。gguf と mmproj） | 6.3 GB |
| llama.cpp | build 11052 以降（`--fit` を使う。古いと立ち上がらない） | |

モデルは LM Studio で `Qwen3.6-35B-A3B`（lmstudio-community、Q4_K_M）を落とすか、USB で
フォルダごと運んで `%USERPROFILE%\.cache\lm-studio\models\lmstudio-community\` に置く。
r10 は `%USERPROFILE%\.cache\lm-studio\models`・`%USERPROFILE%\.lmstudio\models`・
`C:\tools\models` の下を、ファイル名の一部で探す（その下のどのフォルダでもよい）。

**Qwen3.6 は声を聞けない。** ペットは gemma-4-E4B を **CPU で**「耳」として別に立てる
（ポート 8092）。だから gemma も要る。

要る力: 開発機は RTX 3080 Ti（VRAM 12 GB）・メモリ 64 GB。Qwen3.6 は GPU に載りきらない
ぶんを `--fit` でメモリに置く。**メモリ 32 GB 以上**、VRAM 12 GB あれば開発機に近い速さ
（押す場所 1 か所 9 秒前後）。VRAM が少なければ、遅くなるが動く。

### 持っていかないもの

| | |
|---|---|
| `memory/` | ペットの記憶（知識の木・日誌・画面）。画面から読んだ中身を含む。教わった場所は**その PC の画面の座標**なので、運んでも合わない。会社の PC では空から始まる |
| `runs/` | クリック性能テストの結果（この PC の実画面を含む）。比べる表は、会社の PC で測った回だけになる |
| `%LOCALAPPDATA%\r10\pet.json` | ペットの置き場所と、選んだ頭 |

### 起こす

```bash
python -m r10.cli loadsets   # この PC で使えるロードセット（モデルが見つかったもの）
python pet.py
```

初めて起きるときは **Qwen3.6（速さ優先）**。無ければ、ある中から Qwen3.6（標準）→
Qwen3.8-Flash → gemma-4-26B → gemma-4-E4B の順（前の r10 の設定の gemma では起きない）。
頭はペットか通知領域の R10 のアイコンの右クリック →「頭（ロードセット）」で替えられる。

### 最初に測っておくと良いもの

通知領域の R10 のアイコンを右クリック →「クリック性能テスト」。会社の PC の画面・GPU での
物差しになる。

1. **手早く測る**（97 問・10 分ほど）。開発機の値と比べる
2. **済んだかの見分けだけ測る**（21 問・数分）。終わりどきの基準を会社の PC で決め直す
   （測らなければ開発機で測った 0.5 を使う）
3. **話しかけの振り分けだけ測る**（42 問・2 分ほど）

開発機の値（Qwen3.6 速さ優先、2026-10-04）:

| | 全部 | 手早く |
|---|---|---|
| 指す力（標準） | 118/135（87%） | 30/34 |
| 依頼から押す力 | 17/22 | 5/8 |
| 1 か所の時間 | 8.75 秒 | 8.77 秒 |
| 済んだかの見分け | 21/21（基準のすすめ 0.5） | |
| 話しかけの振り分け | 42/42（迷わずに取り違え 0） | |

「指す力（実画面）」は開発機の画面で撮ったもの（`runs/clickbench/local/`、運ばない）なので、
会社の PC では — になる。会社の画面でも測りたければ、そこに `set.json` と画面を置く
（[bench/click/README.md](../bench/click/README.md)）。

### 困ったとき

| 症状 | 見るところ |
|---|---|
| 頭が起きない | `%TEMP%\r10\llama-server.log`（最後の数行に理由）。`--fit` が分からないと言われたら llama.cpp が古い |
| 途中で「頭が落ちたので、立て直しています」 | llama-server が落ちた。自分で立て直して続ける（D-075）。落ちたときの記録は `%TEMP%\r10\llama-server-crash-<日時>.log` |
| 声が届かない | 耳（gemma、CPU）の記録は `%TEMP%\r10\llama-server-8092.log` |
| ペットが見当たらない | タスクバー右の「隠れているインジケーター」（^）の R10 → 「右下に呼び戻す」 |
| 何をしたかを見返したい | `memory\journal\<日付>.jsonl`（日誌）と `%TEMP%\r10\pet.log` |

---

## 持ち帰るとき

会社で作ったスキルを開発機に持って帰るなら、**逆は zip しない**。向こうの
これだけをコピーすればいい。

```
programs/     業務
elements/     スキルと、撮った画像と、knowledge.yaml
```

`sessions/` `runs/` `logs/` は持ち帰らなくてよい（その PC のその日の話で、
画面から読んだ中身をそのまま含む）。
