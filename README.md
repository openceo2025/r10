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

**モックの勤怠システムに対して、通しで動きます。**

```
✓ step 10 「日次計算を実行する」  「日次計算」 (529, 518)
✓ step 12 「完了メッセージを待つ」  見つかりました
✓ step 13 「当日行の状態を読む」  status=「本確」
✓ step 14 「状態が本確になったことを確認する」  status=「本確」

outputs: { "status": "本確" }
```

実ブラウザ・実 OCR・実マウス操作。本物の社内システムではまだ試していません。

| | 状態 |
|---|---|
| 文字の正規化・曖昧一致・候補吸着 | 済 |
| 表の行・列・セルの解決、節の切り出し | 済 |
| 画面取得（DPI 対応）・入力・ウィンドウ | 済 |
| OCR（Windows OCR / RapidOCR / 記録再生） | 済 |
| 実行エンジン（全動詞・全修飾子） | 済 |
| CLI（scan / shot / run / doctor） | 済 |
| 練習用モック業務システム | 済 |
| corpport 連携 | 未（意図的に後回し） |

```bash
python -m pytest -q          # 127 passed
```

テストは OCR が入っていない環境でも全部通ります（実 OCR の出力を記録した
フィクスチャを再生します）。

## 使う

```bash
pip install -e ".[run,ocr-windows]"

r10 doctor                                   # 環境の自己診断
r10 scan --window socia                      # 画面の文字を一覧（ChatGPT に貼る）
r10 run scenarios/attendance/daily_calculate.yaml --dry
r10 run scenarios/attendance/daily_calculate.yaml
```

**日本語では Windows OCR を使ってください。** RapidOCR の同梱モデルは中国語用で、
かなが読めません（[DECISIONS.md](docs/DECISIONS.md) D-011）。

**文字が小さいと読めません。** ブラウザは 125〜200% に拡大してください
（D-013）。これが原因の「見つからない」が最も多いはずです。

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
これが 1 本目の到達点で、`scenarios/attendance/daily_calculate.yaml` が
実際にこれを行います。

```bash
python tools/open_fixture.py --page menu.html --zoom 5   # 既知の状態に戻す
r10 run scenarios/attendance/daily_calculate.yaml --yes
```

`?today=15` を付けると「今日」を固定できる（曜日に左右されずに試せる）。
