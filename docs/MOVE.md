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
python -m pytest -q     # 681 passed（OCR も画面も無くて通る）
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

## 持ち帰るとき

会社で作ったスキルを開発機に持って帰るなら、**逆は zip しない**。向こうの
これだけをコピーすればいい。

```
programs/     業務
elements/     スキルと、撮った画像と、knowledge.yaml
```

`sessions/` `runs/` `logs/` は持ち帰らなくてよい（その PC のその日の話で、
画面から読んだ中身をそのまま含む）。
