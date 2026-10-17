# 連続作業の試験（D-078）

同じ `r10.loop.agent.Agent` を使い、開始から終了までを測る。クリック性能テストの
22依頼は最初の一手だけなので、その点数とは別に残す。

## 測るもの

現時点の3件は、既存画面を参考にした**試験用コピー**。本物の業務システムの
成功率、声やペットの会話UIの評価とは呼ばない。

| id | 仕事 | 独立した達成条件 |
|---|---|---|
| row | 10/2の勤務詳細を開く | 詳細画面が開き、対象が10/2 |
| search | 一覧から請求書を探して開く | スクロール後、請求書の詳細画面が開く |
| draft | 入力・保存・一覧に戻る・開き直す | 保存内容が完全一致し、開き直した編集画面 |

名前が見えているだけ、保存ボタンを押しただけ、R10が「済んだ」と言っただけでは
合格しない。採点用の状態・正解の位置は、操作するモデルには渡さない。

## 実行

```powershell
python -m r10.cli loopbench run --repeats 3 --label baseline
python -m r10.cli loopbench run --repeats 3 --variant --label heldout
python -m r10.cli loopbench report --output runs/loopbench
```

通常のCLIは、本体の完了判定を使う。2026-10-06に比較した追加説明の候補は、
既存21問を悪化させたため採用していない。候補を本体へ戻さず比較するには:

```powershell
python tools/loopbench/evaluate.py --output runs/loopbench/paired-new --repeats 3 --desktop
python tools/loopbench/regression.py --output runs/loopbench/regression-new
```

`fixed` は実験候補の条件名。採用済みという意味ではない。
結果と採否は [../../docs/LOOPBENCH_RESULTS.md](../../docs/LOOPBENCH_RESULTS.md)。

`model-copy`（既定）は、実モデルが画面の画像を読み、生成した入力で試験用コピーが
遷移する。外れた入力では次の画面に進まない。台本モデルのテストとは区別する。

`--desktop` の `desktop-copy` は、同じコピーをTkの窓に表示し、実際のマウスと
キーボード、mssによる撮影を通す。**試験用窓が前面であることを入力ごとに確認**する。
窓を閉じる、ほかの窓に切り替えると止まる。試験中はその窓を前面に保つ。
コピー以外の本番データは変更しない。実アプリの仕事への転用は別に検証する。

頭は `qwen36-35b-fast`、専用ポートは8098。使用中のポートには接続・停止せず拒否する。
モデルの起動設定は通常のロードセットと同じ。測定が起こしたサーバーだけを終了時に止める。

## 教えた効果

```powershell
python -m r10.cli loopbench teach --case row --output runs/loopbench/row-teaching
python -m r10.cli loopbench run --case row --memory-seed runs/loopbench/row-teaching --label taught
python -m r10.cli loopbench run --case row --variant --memory-seed runs/loopbench/row-teaching --label taught-heldout
```

`teach` は、試験側が一度場所を教える**模擬教示**。既存の `Agent._learn` を通し、
普段と同じ場所の画像・名前・日誌を保存する。人が実際に教えた測定とは区別する。
`--teach-target` で教える場所の名前を指定できる。`--memory-seed` は読み取りだけで、
各試行の独立した記憶へ複製する。新しいAgent・依頼から始め、座標キャッシュや会話の
続きは使わない。夢は走らせない。教示なしの変形ケースも同じコードで測る。

## 記録と読み方

`runs/loopbench/`（コミットしない）に、起動引数・PC・ソースのハッシュ・初期記憶の
条件、問い合わせごとの画像・文章・回答・スコア・時間・GPU/RAM使用量を残す。
選択判断はラベルと候補の対応、候補トークンの確率、1位と2位の対数確率の差を残す。
トークン確率を、校正済みの選択肢確率と呼ばない。

結果は `achieved` / `false_done` / `not_achieved` / `stopped` / `timeout` / `error`。
`achieved` は独立した達成条件を満たすこと。`completed` は、それに加えてR10も
完了して終了したこと。モデルの自己申告と分けて読む。
`false_done` は未達のdone終了。失敗と報告しながらdoneで終わる場合も含み、
誤った成功の発言と同じ意味にはしない。

判断ループの回数と実操作数（HandsのAPI単位）を分ける。自動試験は相談には答えず停止し、危険操作の
承認にも自動で許可を与えない。**相談回数は人が実際に直した回数ではない**。
人の介入・待ち時間はこの自動試験では0。人が参加する実画面試験の値で代用しない。
確認の後の質問もイベントとして数える。質問・確認ごとの返答はNoneで記録し、
未回答のまま次のモデル判断へ進まない。

失敗・タイムアウトも時間の一覧に含める。時間上限はモデル問い合わせ中には割り込まず、
現在の問い合わせが返った後に止まる。反復中のエラーで残りを実行しなかった場合は、
予定試行数と記録された試行数が異なる。小標本から一般的な成功率を断定しない。

試験用の記憶は測定フォルダに隔離し、利用者の `memory/` や `pet.json` は変更しない。
モデル不要の制御試験は `tests/test_loopbench.py`。これは実モデル合格の代用ではない。
