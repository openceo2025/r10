# r10

画面に映る文字を読んで、マウスとキーボードで業務システムを操作するランナー。

DOM もセレクタもアクセシビリティ API も使わない。対象の PC には何もインストール
しない。だから社内 Web システムでも、Notes でも、古い業務アプリでも、同じ書き方で
自動化できる。

シナリオは **ChatGPT のチャット UI で「教える」ように書く**。手順の中で LLM は
呼ばれない。呼ばれるのは**印を付けた場所だけ**——「今日の行はどれか」のように
画面を見ないと決まらないところで、手元の小さなモデル（SLM）が選ぶ。

```yaml
  - say: 日次計算を実行する
    click: "日次計算"
    in_section: "勤務表（当月）"

  - say: 当日行の状態を読む
    read:
      status:
        in_row: {text: "${today:M/D}", column: "日付"}
        column: "状態"
        expect: [未処理, 仮確, 本確]

  - verify: {status: "本確"}
```

## 状態

**練習用の勤怠システムに対して、上位層のプログラムから通しで動きます。**

```
run    勤怠管理.日次処理 開始
call   ログイン
call   日次計算  日付=2026-09-06
✓ step 9 「当日行の状態を読む」: 状態=「本確」
run    完了                     16 秒 / 14 ステップ / スクショ 14 枚
```

実ブラウザ・実 OCR・実マウス操作。本物の社内システムではまだ試していません。

| | 状態 |
|---|---|
| 上位層（変数・条件・繰り返し。Python 部分集合を `ast` で解釈） | 済 |
| 実行要素（OCR で読み、マウスとキーボードで操作） | 済 |
| OCR（NDLOCR-Lite / Windows OCR / RapidOCR / 記録再生） | 済 |
| 管理画面（プログラム・予定・きょう・要対応・履歴・実験室、専用エディタ） | 済 |
| フォルダ操作（移動・複製・参照・改名・ゴミ箱） | 済 |
| 監査ログとスクリーンショット | 済 |
| 判定器（SLM が選ぶ。印を付けた場所だけ） | 済 |
| 常駐・押しボタン・教える・提案の承認 | 済 |
| 実行のあとの判定と直し（道を間違えた／押せなかった）・作成モード | 済（D-056） |
| 押す場所を 4 分割で探す（`point:`・実験室・直しの道） | 済（D-059） |
| X に投稿する（登録したアカウントで、照合してから）・つなぎ先 | 済（D-063） |
| Publisher からの投稿依頼の受け口（127.0.0.1） | 済（D-064） |
| 操作を記録してスキルにする | 済（日本語入力は未） |
| corpport 連携 | 未（意図的に後回し） |

```bash
python -m pytest -q          # 681 passed
```

テストは OCR も画面も無い環境で全部通ります。

## 使う

まず入れる（`src/` にあるので、入れないと `No module named 'r10'` になります）:

```bash
pip install -e ".[run,ocr-windows]"
```

管理画面:

```bash
python studio.py            # 入れていなくても動く入口
python -m r10.cli studio    # 入れてあるならこちらでも
```

コマンド:

**`python -m r10.cli` と打ってください。** `pip install -e .` は `r10` という
短いコマンドも作りますが、置かれる先（ユーザー領域の `Scripts`）が PATH に
入っていないことがあります。`python -m r10.cli doctor` がその場所と、PATH に
足す 1 行を教えます。

```bash
python -m r10.cli doctor                     # 環境の自己診断
python -m r10.cli scan --window socia        # 画面の文字を一覧（ChatGPT に貼る）
python -m r10.cli run elements/socia/attendance/日次計算/element.yaml --dry
```

**OCR は実行要素ごとに `options: {ocr: windows}` のように選びます。** 書かなければ、
入っているものから NDLOCR-Lite → Windows OCR → RapidOCR の順で選ばれます。
`python -m r10.cli doctor` で今どれが使えるか分かります。

- **Windows OCR** — 何も入れずに動きます。短い語や表の 1 文字のセルを別々に
  拾えるので、**表を扱う要素はこれ**にしてください（実測、D-039）
- **RapidOCR**（PP-OCRv6）— 長い日本語の文に強い。`pip install -e ".[ocr-rapid]"`
- **NDLOCR-Lite**（国立国会図書館）— 印刷物のような文章に強い一方、**表の行を
  1 つにまとめて読む**ので 1 文字のセルを指せません。入れるなら:

  ```bash
  git clone https://github.com/ndl-lab/ndlocr-lite.git ../tools/ndlocr-lite
  pip install -e ".[ocr-ndl]"
  ```

  r10 の隣の `tools/ndlocr-lite` か `C:/tools/ndlocr-lite` なら環境変数は不要です
  （別の場所なら `R10_NDLOCR_DIR`）。**上流の `requirements.txt` は使わないで
  ください** — numpy や opencv を古い版に固定して、共用の環境を巻き戻します。

指定したエンジンが入っていなければ、**画面に触る前に止まり**、入れ方と代わりの
指定を出します（黙って別のエンジンには落ちません）。

**文字が小さいと読めません。** ブラウザは 125〜200% に拡大してください
（[DECISIONS.md](docs/DECISIONS.md) D-013、D-016）。

## 書き方

2 層に分かれています。

```
programs/勤怠管理/日次処理/        上位層。変数・条件・繰り返し
  program.r10
  ログイン.ref                     → elements/socia/session/ensure
  日次計算.ref                     → elements/socia/attendance/日次計算
  エラー記録/                      子プログラム

elements/socia/attendance/日次計算/  実行要素。画面操作だけ
  element.yaml
  日次計算ボタン.png
```

**規則は 1 本: 呼べるのは自分の直下の子だけ。** だからフォルダを開けば、その
プログラムが何を呼べるか全部分かります。

```python
"""日次処理

@schedule 毎日 09:00
@input 対象日 = 今日
"""

ログイン()
結果 = 日次計算(日付=対象日)

if 結果.状態 != "本確":
    エラー記録(理由=結果.状態)
```

## 決められないところだけ、手元のモデルに選ばせる

手順の中に LLM はいない。置いてあるのは**印を付けた場所だけ**で、そこでは
文章を書かせずに**選ばせる**。選択肢に記号を振り、その記号 1 文字の確率を
比べて順位を付ける（llama.cpp の `logprobs`）。

```yaml
  - say: 今日の行を選ぶ
    judge:
      今日の行:
        question: "今日の勤務行はどれですか"
        rows: {in_table: "状況", columns: [日, 曜, 状況]}

  - click_cell:
      in_row: {text: "${read.今日の行.日}", column: "日"}
      column: "勤務"
```

r10 が表の行に赤い記号を描き、モデルは記号を 1 文字返す。**選ぶのはモデル、
押すのは r10。** 座標はモデルに言わせない。

- **記号の癖を消す。** 同じ問いを配り方を変えて 2 回聞き、中身を抜いた同じ
  問いの値を引く
- **迷ったら聞く。** 1 位と 2 位の差が 0.7 nats を切ったら、選ばずに人へ。
  人の返事は文脈として渡し、もう一度同じ道で選び直す
- **判定器が無ければ、画面に触る前に止まる。** OCR と同じ扱い

判断はすべて「きょう」タブに残る。何と何を比べて何点だったかまで見られる。

```bash
python -m r10.cli judge "いま見えているのは何ですか" "勤務表" "エディタ" "ブラウザ" --look
```

### 入れる

`llama-server`（llama.cpp）と、目と耳を持つモデル 1 つ。

1. [llama.cpp のリリース](https://github.com/ggml-org/llama.cpp/releases) の
   zip を `C:\tools\llama.cpp` に展開する
2. LM Studio などで **gemma-4-E4B-it**（`*.gguf` ＋ `mmproj-*.gguf`）を入れる

置き場所が既定どおりなら、r10 が見つけて自分で立ち上げます。`r10 doctor` で
いま使えるか分かります。設定は `%LOCALAPPDATA%\r10\judge.json`。

実測（RTX 3080 Ti、gemma-4-E4B-it Q4_K_M）: 文だけ 0.05 秒、表 1 枚 0.1 秒、
画面ぜんぶ 0.76 秒、日本語の音声 8 秒で 0.1 秒。

## 常駐する

管理画面を開いている間、画面の隅に小さな丸が出ています。

- **押している間だけ聞く。** 離すと、その音のまま判定器へ渡る。書き起こしは
  人に「こう聞こえた」を見せるためだけに使う（D-055）
- **木を 1 段ずつ降りる。** 降りるたびに画面を見て、帯と木に「いまどこか」を
  出す。違う枝に入ったら戻り、その依頼の間は二度と入らない
- **走らせる前に見せる。** どこの何を、何を呼んで走らせるかを見せ、「これを
  実行する」が押されるまで走らせない。「違う」なら正しいものを聞いて覚える
- **走ったあとに確かめる。** 依頼が済んだかを判定器に聞き、済んでいなければ
  「道を間違えた」（正しいものを聞いてその階層に覚える）か「押せなかった」
  （r10 に探させる／3・2・1 でカーソルで教える → スキルを直す）に入る
- **木に無ければ作る。** フォルダだけ、またはプロジェクトとスキルを、
  1 操作 1 承認で作る。先に使えるスキルが無いか探す
- **囲んで教える。** 画面の一部を四角で囲んで言葉を添えると、その節に残り、
  次に同じ場所を通るとき判定器の文脈に入る
- **提案は人が通す。** モデルが書いた木の変更は `proposals/` に積まれ、
  「きょう」タブで 1 件ずつ承認する。**消す提案は作れない**

新しいスキルは 3 通りの作り方があり、どれにするかも判定器が薦めます
（決めるのは人）。

| | 向いている場面 |
|---|---|
| 記録 | 押す場所が言葉で言いにくい（アイコン、罫線の中の空欄） |
| ChatGPT | 条件分岐や表の読み取りが要る（**いまの主な道**） |
| SLM | 押すだけ・打つだけの短い手順。ネットに出ない |

## ドキュメント

| | |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | シナリオ言語の仕様 |
| [docs/CHATGPT_SKILL.md](docs/CHATGPT_SKILL.md) | ChatGPT に貼るスキル文書 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 層構造、将来のカメラ移行、corpport との関係 |
| [docs/DECISIONS.md](docs/DECISIONS.md) | 設計判断とその経緯 |
| [docs/MOVE.md](docs/MOVE.md) | 別の PC に移す（zip と conda と判定器） |
| [docs/AGENT.md](docs/AGENT.md) | 判定器と常駐（SLM を使う層）の作り |
| [docs/AGENT_PLAN.md](docs/AGENT_PLAN.md) | 常駐の作り直しの手順（1〜7、すべて済） |
| [docs/X_POSTING.md](docs/X_POSTING.md) | X に投稿する設計（想定・照合・止まったとき） |
| [docs/PUBLISHER.md](docs/PUBLISHER.md) | Publisher → R10 投稿実行プロトコル（R10 側の仕様） |

## 練習用のモック業務システム

本物の社内システムに触らずに開発するため、勤怠システムを模した静的サイトを
同梱している。小さな文字、灰色の節バー、中央寄せヘッダ、複数の表、同じ日付の
重複、`日次計算` と紛らわしい `月次確定` ボタン — **わざと難しく作ってある**。

```bash
python -m http.server 8010 -d fixtures/socia
```

`http://127.0.0.1:8010/login.html` を開く。社員番号は何でもよい。
勤務表で対象日に `9/5` のように入れて `日次計算` を押すと、少し待って
当日行の状態が `未処理` → `本確` になり、`計算が完了しました` と出る。
これが 1 本目の到達点で、`elements/socia/attendance/日次計算/element.yaml` が
実際にこれを行います。

```bash
python tools/open_fixture.py --page menu.html --zoom 5   # 既知の状態に戻す
python -m r10.cli run elements/socia/attendance/日次計算/element.yaml --yes
```

`?today=15` を付けると「今日」を固定できる（曜日に左右されずに試せる）。
