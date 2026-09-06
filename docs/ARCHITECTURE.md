# アーキテクチャ

## 全体像

```
        ChatGPT のチャット UI            ← 人がここで「教える」
                 │  YAML を書く／直す
                 ▼
  programs/*.r10   上位層（変数・条件・繰り返し）
  elements/**/     実行要素（画面操作。1 要素 1 フォルダ、画像も同居）
                 │
                 ▼
   ┌─────────────────────────────────┐
   │           実行エンジン            │
   │  変数展開 → ロケータ解決 → 操作   │
   └───────┬───────────────┬─────────┘
           │               │
      screen.py        input.py         ← ★ ここが唯一の境界
           │               │
   ┌───────┴──────┐  ┌─────┴────────┐
   │ mss + OCR    │  │ pyautogui    │   ← 今
   │ カメラ + OCR │  │ USB/BT HID   │   ← 将来
   └──────────────┘  └──────────────┘
```

**LLM は実行時にいない。** ChatGPT はシナリオを書くための道具であって、
ランタイムの部品ではない。だから実行に API 課金は発生せず、ネットワークが
落ちていても動き、同じ入力に対して同じ挙動をする。

## 唯一の境界

`core/screen.py` と `core/input.py` の 2 枚だけが、ハードウェアを知っている。

```python
screen.capture() -> Screen      # OCR 済みの矩形の集合
input.click(x, y)
input.type_text(s)
input.key(combo)
```

上のレイヤは「文字と座標」しか扱わない。これは意図的な設計で、
**カメラで画面を撮り、USB/Bluetooth HID でキーを打つ構成へ移行しても、
この 2 ファイルを差し替えるだけで済む**ようにしてある。

- pywinauto の UI Automation は使わない。速くて正確だが、カメラの世界には
  存在しない情報なので、依存した瞬間に移行できなくなる
- Playwright も使わない。理由は同じ（そしてブラウザにしか効かない）
- 例外は `window`（ウィンドウの前面化と矩形取得）で、これだけ Win32 API を
  使う。将来は Alt+Tab とタイトルバーの OCR に置き換わる。意図的な例外として
  [DECISIONS.md](DECISIONS.md) D-007 に記録している

## 層

| 層 | 役割 | 依存 |
|---|---|---|
| `types.py` | Box / Row / Region / Screen | なし |
| `normalize.py` | 日本語正規化、OCR 誤読対の定義 | なし |
| `matching.py` | 曖昧一致、候補吸着、**推測の拒否** | 上記 |
| `layout.py` | 行・列・セルの解決、節の切り出し | 上記 |
| `variables.py` | `${today:M/D}` などの展開 | なし |
| `screen.py` / `ocr/` | 画面取得と OCR | mss, NDLOCR-Lite / winsdk / rapidocr |
| `input.py` | マウス・キーボード | pyautogui |
| `window.py` | ウィンドウの前面化と矩形（意図的な Win32 例外） | pywin32 |
| `engine.py` | シナリオ解釈と実行 | 全部 |
| `cli.py` | scan / shot / run / doctor | 全部 |

上 5 つ（`types` 〜 `variables`）は**外部依存ゼロ**で、合成データだけでテストできる。
実装の判断が集中しているのもここなので、この分離には実利がある。

テスト全体も OCR 抜きで動く。`ocr/replay.py` が実 OCR の出力を記録・再生するので、
`tests/data/kintai_before.json`（本物の画面を Windows OCR が読んだ結果）に対して
解決器を回せる。合成データが幾何を、記録データが実際の汚れを受け持つ。

## corpport（Company Capability Gateway）との関係

corpport は「会社の仕事を型付きの機能として整理する」層で、r10 は
「その機能を実際に動かす手」にあたる。corpport の ADR-008
「RPA とスクリプトは Executor Port に隔離する」がそのまま接続点になる。

| corpport の概念 | r10 での実体 |
|---|---|
| Capability（型付き業務関数、AI に公開） | シナリオの `inputs` / `outputs` |
| Procedure（非公開の実行手順） | `elements/**/element.yaml` |
| Executor | `executor.kind: r10` |
| Catalog（取りうる値の集合） | セルロケータの `expect` |
| Handle（呼び出し間で渡す状態） | `fragments/socia_session.yaml` が確立するログイン状態 |
| Workflow（Capability の合成） | 将来。今は `uses:` で十分 |

### `read` が要る理由

corpport の Capability は入出力スキーマを持つ**関数**である。ところが素の RPA
シナリオは「クリックの列」で、戻り値を持たない。戻り値のない自動化は
LLM から見て道具にならないし、成功したかどうかも分からない。

だから r10 のシナリオは `read` で画面から値を取り、名前付きで返す。
これは実装の都合ではなく、**「会社の機能を LLM が掴める形にする」という
corpport のコンセプトが、r10 の言語仕様に課した要求**である。

### `expect` と Catalog

`状態` 欄が `未処理 / 仮確 / 本確` のどれかだと分かっていれば、OCR の誤読は
候補への吸着で解消できる。この候補集合は corpport の Catalog そのものだ。
**型システムが OCR の精度を上げる**という関係になっていて、これは統合前から
`expect` を手で書くことで先取りできる。

### 統合の順序

今は**繋がない**。1 本目のシナリオが実画面で確実に動くまでは、corpport を挟むと
OCR の不具合を 2 層越しに追うことになる。順序は:

1. r10 単独で勤怠の日次処理を通す
2. `read` で実際に取れた値を見てから、Capability の出力型を決める
   （**先に型を決めない**。画面から何が取れるか見てから決めた方が良い型になる）
3. 2 本目（有給申請）で socia のログインを fragment に切り出す
   （**共通化は 2 本目で初めてやる**。1 本しかない段階の共通化は当てずっぽう）
4. 3〜5 本たまってから Registry に載せる

## 意図的に作らないもの

- 実行時の LLM 呼び出し
- 画面の録画からの自動シナリオ生成（教えるのはチャット越しで十分）
- GUI（CLI とチャットで足りる）
- Excel の OCR 操作（COM/openpyxl の方が速くて正確。Executor を分ける）
- ブラウザ拡張・エージェント常駐（対象 PC に何も入れないのが前提）
