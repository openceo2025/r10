# r10

画面に映る文字を読んで、マウスとキーボードで業務システムを操作するランナー。

DOM もセレクタもアクセシビリティ API も使わない。対象の PC には何もインストール
しない。だから社内 Web システムでも、Notes でも、古い業務アプリでも、同じ書き方で
自動化できる。

シナリオは **ChatGPT のチャット UI で「教える」ように書く**。実行時に LLM は
呼ばれない。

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
| 管理画面（業務・予定・システム・要対応・履歴、専用エディタ） | 済 |
| フォルダ操作（移動・複製・参照・改名・ゴミ箱） | 済 |
| 監査ログとスクリーンショット | 済 |
| corpport 連携 | 未（意図的に後回し） |

```bash
python -m pytest -q          # 227 passed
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

```bash
r10 doctor                                   # 環境の自己診断
r10 scan --window socia                      # 画面の文字を一覧（ChatGPT に貼る）
r10 run elements/socia/attendance/日次計算/element.yaml --dry
```

**OCR は入っているものから自動で選ばれます。** 精度順に NDLOCR-Lite →
Windows OCR → RapidOCR。`r10 doctor` で今どれが使えるか分かります。

- **NDLOCR-Lite**（国立国会図書館）が最も正確。別途チェックアウトが要ります:
  `git clone https://github.com/ndl-lab/ndlocr-lite C:/tools/ndlocr-lite`
  （置き場所を変えるなら `R10_NDLOCR_DIR` を設定）。`pip install -e ".[ocr-ndl]"`
- **Windows OCR** は何も入れずに動く代替。小さい文字と 2 文字の値に弱いです
- **RapidOCR は日本語では使えません**（同梱モデルが中国語でかなが読めない）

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

## ドキュメント

| | |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | シナリオ言語の仕様 |
| [docs/CHATGPT_SKILL.md](docs/CHATGPT_SKILL.md) | ChatGPT に貼るスキル文書 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 層構造、将来のカメラ移行、corpport との関係 |
| [docs/DECISIONS.md](docs/DECISIONS.md) | 設計判断とその経緯 |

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
r10 run elements/socia/attendance/日次計算/element.yaml --yes
```

`?today=15` を付けると「今日」を固定できる（曜日に左右されずに試せる）。
