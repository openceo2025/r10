# クリック性能テストの問題

r10 が「押す場所を当てる力」を、どのモデル・どの動かし方（ロードセット）でも同じ物差しで
測るための問題です。作りと理由は [docs/DECISIONS.md](../../docs/DECISIONS.md) の D-073、
動かし方は [docs/LOOP.md](../../docs/LOOP.md)。

```
bench/click/
  pages/*.html   問題の画面（ふつうの HTML）。押してほしい部品に data-t="名前" を付ける
  spec.json      画面ごとの「押すもの」（言葉・種類・難しさの印）と「依頼から押す」問題、
                 「済んだかの見分け」の場面（done）
  v1/            描いた画面（1920×1080 の PNG）と正解の四角（set.json）。測るのはこれ
```

## 測る

```bash
python -m r10.cli clickbench run --loadset qwen36-35b          # 全部（244 問）
python -m r10.cli clickbench run --loadset qwen36-35b --quick  # 4 問に 1 問（済んだかは 3 問に 1 問）
python -m r10.cli clickbench run --loadset qwen36-35b --only done  # 済んだかの見分けだけ（21 問）
python -m r10.cli clickbench run --loadset qwen36-35b --only talk  # 話しかけの振り分けだけ（42 問）
python -m r10.cli clickbench run --loadset qwen36-35b-iq2s-fast # IQ2_S（Q4のidとは別に記録）
python -m r10.cli clickbench run --loadset qwen36-35b-iq1m-fast # IQ1_M（会社PCで同じ条件で比較）
python -m r10.cli clickbench run --loadset jev-omni-q4-marks --only point # 選ぶだけの頭で指す
python -m r10.cli clickbench run --loadset all                 # この PC の全部のロードセット
python -m r10.cli clickbench report                            # 結果の表を開く
```

ペットからは、通知領域の R10 のアイコンを右クリック →「クリック性能テスト」。
結果は `runs/clickbench/`（追跡しない）に残り、`index.html` で並べて比べられます。

選ぶだけのBackendは依頼のJSONを書けないので、依頼の問題を飛ばした数を記録します。
Jev-Omniの試験手順は [docs/JEV_OMNI.md](../../docs/JEV_OMNI.md)。画像そのものを渡し、
各判断の候補・確率・対数確率の差・時間と、各問後のGPU/RAM使用量を記録します。
途中で判定器が使えなくなった回も保存し、回答無しを正解に数えません。

## 済んだかの見分け（D-074）

`spec.json` の `done` に、場面を 1 つずつ書きます。

```json
{"page": "menu", "say": "メモ帳の編集メニューを開いて",
 "history": ["1. 上のメニューの「編集」 を押す → うまくいった"], "done": true}
```

- `page`: 見せる画面（標準の画面の名前）
- `say`: 人の依頼。`history`: ここまでにしたこと（ループがモデルに渡す形のまま）
- `done`: その画面で、依頼がもう済んでいるか

済んだ場面と、まだの場面（違う画面・途中・似ているが違う）を同じくらい入れます。r10 は
「もう済んでいる」が何 nats の差で勝ったかを点にし、0〜6 の基準ごとに何問当たるかを数えて、
いちばん当たる基準の真ん中を「終わりどきの基準のすすめ」にします。ペットは、21 問そろって
測った回の値を、そのロードセットの次の依頼から使います。

場面を足すだけなら版は上げなくてかまいません（押す問題は変わらないので、前の回とも比べられる。
場面の無い回は「済んだか」の行が — になる）。場面を書き換えたら版を上げます。

## 話しかけの振り分け（D-076）

`spec.json` の `talk` に、人の言葉を 1 つずつ書きます。画面は要らないので `build` しなくても測れます。

```json
{"id": "c01", "say": "コーデックスは前面に出てないよ",
 "talk": ["人: Codex を前面に出して", "R10: 済みました（Codex を前面に出して）"],
 "intent": ["continue"]}
```

- `talk`: さっきまでの話（ペットが渡す形のまま）。`teaching: true` なら教える時間の最中
- `intent`: 正しい振り分け（task・continue・chat・note・teach_start・teach_end・stop）。どちらでも
  よいものは両方書く（「次は〜して」は作業でも続きでもよい）

問いを直すときは、直す前に確認用の言葉を別に書いて取り分け、直したあとに 1 回だけ測ってから
問題集に入れます（いまの問題に合わせ込んでいないかの確かめ）。

## 問題を足す・直す

1. `pages/` に画面を足す（または直す）。押してほしい部品に `data-t="名前"` を付ける
2. `spec.json` に「押すもの」を書く
   - `say`: モデルに渡す言葉（人が言うとおりに。「右上の歯車（設定）のアイコン」）
   - `kind`: 文字・アイコン・入力欄・チェック・表 のどれか
   - `flags`: 難しさの印。`行`（どの行かを読み分けないと押せない）、`似たもの`（すぐ隣に
     紛らわしいものがある）
   - 倍率違いの画面は `{"name": "form@125", "file": "form.html", "scale": 1.25, "same_as": "form"}`
3. **版を上げる**（`spec.json` の `version` を `v2` に、`src/r10/clickbench.py` の `VERSION` も）。
   問題が変われば点数は比べられないので、前の版の結果と混ぜない
4. `python -m r10.cli clickbench build` で描き直す

`build` は描くたびに、**正解の四角と絵がずれていないかを r10 自身が確かめます**。部品に枠線を
付けた絵を別に撮り、四角の四辺に枠線があるかを見ます。ずれていれば、ずれた部品の名前を
出して止まります。

気をつけること（実際に引っかかったもの）:

- 画面の下に貼り付く部品は `position: fixed; bottom: 0` ではなく `position: absolute; top: …px`
  で置く（Chrome は四角を取るときと絵を撮るときで、表示の高さが違う）
- 部品が画面からはみ出さないようにする（はみ出すと止まる）
- 開いたメニューなどで、押してほしい部品を隠さない（隠れていると止まる）

## 投稿の画面（D-095）

`posting/` は、毎日の投稿で押す画面（記事の編集・見出し画像の切り抜き・公開の設定・投稿の窓）を
まねて描いた 66 か所です。標準とは別の組で、版も別（`p1`）。標準の点数とは混ぜません。

```bash
python -m r10.cli clickbench run --set 投稿の画面 --loadset inkling2-mini
python -m r10.cli clickbench run --set 投稿の画面 --loadset ocr   # いまの投稿のやり方（文字読み取り）
python -m r10.cli clickbench scoreboard                           # モデルごとに 1 行の、速さと正確さの表
python -m r10.cli clickbench build --set 投稿の画面               # 描き直す
```

- `text`: いまの手順が文字読み取りで探す文字。文字読み取り（`ocr`）は、これのある 28 か所だけを測る。
  表の「文字の所だけ」の列が、モデルと文字読み取りを同じ問題で比べた数字
- `use`: 本番でその場所を押す実行要素。`say` は、本番でモデルに渡す言葉（`r10.aim.wording`）と同じにする
- 本物のサイトの絵や名前は使っていない（部品の並びと言葉だけを似せて描いた）

`--set 実際の投稿` は、本番の投稿で押した画面（`runs/clickbench/posted/`）。押す場所の手伝い
（[docs/INKLING.md](../../docs/INKLING.md)）を使っていると、1 か所ずつたまります。私物を含むので追跡しません。

## この PC だけの実画面

`runs/clickbench/local/` に、その PC の実際の画面（`codex.png` など）と `set.json`（形は `v1/set.json`
と同じ。四角は人が付ける）を置くと、「実画面」として別の欄に出ます。私物を含むので追跡しません。
