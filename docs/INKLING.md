# 押す場所を Inkling 2 Mini に言わせる（D-095）

2026-12-23、利用者の指示: 旧 R10 のクリックに Inkling 2 Mini を組み込み、毎日の投稿で使ってみる。
gemma4・Qwen3.8 と比べた**速さと正確さが、数字で分かる**ようにする。

**いまの状態（2026-12-26 朝）: 開発 PC に入れて測り始めた。** 立ち上がりは 14 秒、最初の動かし方は
投稿の画面 17 問で 17 問当たり、1 か所 9.55 秒（押す前の確かめまで込み）。次の動かし方の途中で
llama-server が落ちて止まった。比べる相手（gemma4・Qwen3.8）はまだ測っていない。
この文書の「作った側の数字」「ほかの人の報告」は、この PC の数字ではない。

## いまの投稿は、どう押しているか

GitHub の main（30523d4、2026-12-19）の `elements/x`・`elements/note` を読んだ結果。

| 投稿 | 押し方 |
|---|---|
| X（文字だけ） | 押さない。Ctrl+Enter で送る |
| X（2 本つづき。手順は PC 側だけにある） | 「＋」を絵の照合で押す（D-094） |
| note | 題名の欄・下書き保存・公開に進む・投稿する・画像をアップロードを**文字読み取り**で、見出し画像のアイコンと切り抜きの保存を**絵の照合**で押す |

ローカル LLM（gemma4・Qwen3.8）も、API のモデルも、押す場所には使っていない。使っているのは
ペット（画面の隅の常駐）に頼んだときだけ。

## 入れて、測る（開発 PC）

```powershell
python tools/inkling/pc.py check       # 要る物と空き（何も変えない）
python tools/inkling/pc.py get --yes   # 落として置く（利用者の許可を取ってから）
python tools/inkling/pc.py try         # 立ち上げて 3 問（数分）
python tools/inkling/pc.py measure --reuse <いつもの r10 フォルダ>

python tools/inkling/pc.py all --yes --reuse <いつもの r10 フォルダ>   # get から measure まで続けて
```

`all` は、毎日の仕事が GPU を使う時間（3:00・8:30・13:00・19:00 の 35 分前から 1 時間後まで）と、
GPU がふさがっている間は待つ。時刻が変わったら `pc.py` の `SLOTS` を直す。

| 入れる物 | 大きさ | 場所 |
|---|---|---|
| Inkling-2-Mini-NVFP4.gguf（ggml-org、Apache 2.0） | 17.6 GB | `C:\tools\models\Inkling-2-Mini` |
| mmproj-Inkling-2-Mini-BF16.gguf（目） | 0.64 GB | 同じ |
| llama.cpp v1.2.0（b13368、CUDA 12.4） | zip 0.78 GB | `C:\tools\llama.cpp-v1.2.0` |

- いつもの llama.cpp（`C:\tools\llama.cpp`）では読めないので、並べて置く。いつものほうは変えない。
  並べた所に無ければ、いつものほうに落ちずに「無い」と言って止まる
- 消すときは、上の 2 つのフォルダを消すだけ
- `measure` は画面に触らない（絵の問題を解くだけ）が、GPU を使う。**始める前に GPU の順番を取り、
  見出し画像を描く時間（note の枠）と重ねない**。1 つ測るごとにモデルを落とす。止まっても、
  同じコマンドで続きから
- 測る順: 動かし方 4 つを投稿の画面の 17 問で → いちばん良いものを 66 問で →
  文字読み取り・gemma-4-E4B・gemma-4-26B・Qwen3.8-Flash-Next を同じ 66 問で → 標準の 135 問で。
  標準は、前に測った結果があればそれを使う
- 結果: `runs/clickbench/scoreboard.html`（モデルごとに 1 行。当たり・押し間違い・見つからない・
  1 か所の秒・場所を言うまでの秒）。同じ数字の `scoreboard.txt` と `scoreboard.json` もできる
- 17 問で選んだ動かし方を、その 17 問を含む 66 問で測るので、66 問の数字は少しだけ甘く出うる。
  135 問のほうは、選ぶのに使っていない

### PC の Claude Code に頼むとき

調べ物はせず、この 4 つだけを短く進める（使用枠を節約するため）。

1. いまの r10 フォルダの中身（未コミットの変更も）は変えない。
   `git fetch origin inkling-2-mini` のあと `git worktree add ../r10-inkling FETCH_HEAD`
2. `../r10-inkling` で、いつもの r10 と同じ Python を使い `python tools/inkling/pc.py check`
3. 空きが足りれば、バックグラウンドで
   `python -u tools/inkling/pc.py all --yes --reuse <いつもの r10> > inkling.log 2>&1`。
   数時間かかる。途中で見に行かず、終わりの知らせを待つ
4. 終わったら `runs/clickbench/scoreboard.txt` の中身をそのまま返事に貼る。止まったら
   `inkling.log` の最後の 30 行を貼って、そこで終わる（直そうとしない）

ほかのプロセスは止めない。投稿はしない。`clickmodel` の設定は変えない。push もしない。

### 止まったあと、続きを頼むとき

1. `../r10-inkling` の中だけで `git fetch origin inkling-2-mini` のあと
   `git checkout --detach FETCH_HEAD`
2. 前と同じやり方で、同じ `all` をバックグラウンドで流す。ログの名前だけ `inkling2.log` にする
3. すぐに `inkling2.log` の先頭 40 行を返事に貼る（前に落ちたときの llama-server の記録が出る）
4. 終わったら `runs/clickbench/scoreboard.txt` の中身を、止まったら `inkling2.log` の最後の 40 行を貼る

## 動かし方

| id | 見せ方・答え方 |
|---|---|
| `inkling2-mini` | 1920px のまま見せ、ピクセルの座標を 1 回 |
| `inkling2-mini-zoom` | 1280px で 1 回、周りを拡大してもう 1 回 |
| `inkling2-mini-k` | 1920px のまま、ほかのモデルと同じ 0〜1000 の目盛り |
| `inkling2-mini-think` | `inkling2-mini` に、答える前の短い考えを足したもの |

作った側は座標の形を書いていない。12GB の GPU で動かした人の報告がピクセルだったので、それを標準に
した。どれが良いかは測って決める。

- **考えさせない**: 考える量を 0 にしても考えることがある（作った側の説明）。答えの始まり
  （`<|content_text|>`）までこちらで書いて渡し、続きだけを書かせる（`answer_first`）
- **画像の上限**: 40px 四方で 1 トークン。1920×1080 は 1296 トークンで、llama.cpp の既定の上限
  1024 だと黙って縮められ、ピクセルの答えがずれる。`--image-max-tokens 1300`
- **置き場所**: 24 層のうち、3 回まわる 6〜17 層の専門家を GPU、ほかの専門家を CPU。
  `--cache-ram 0` にしないと、画面を見せるたびに RAM の控えが増える
- **GPU の空き**: 2026-12-26、`-ub` を既定（512）のまま動かすと、GPU の空きは 457 → 416 → 380 MiB と
  1 問ごとに減り、17 問のあと、次の動かし方の途中で落ちた。llama.cpp の CUDA の作業用メモリは
  増えるだけで減らず、足りなくなるとプロセスごと終わる作りなので、GPU のメモリ切れと**推測**している
  （llama-server の記録で確かめる）。12GB で動かした人と同じ `-ub 256` にする（その人の見積もりで
  約 0.8GB 減る）。それでも落ちたら、`pc.py` が 17 層目も CPU に移し、4 つとも測り直す
- **文字化けしたら**: 12GB の CUDA で答えが全部「?」になる不具合の報告がある（llama.cpp の
  issue 32778。v1.2.0 に関係する直しは入っているが、issue は開いたまま）。`try --safe` が、
  その報告で直った動かし方（`--no-op-offload`。遅くなる）を試し、動けばこの PC の
  `loadsets/inkling-safe.json` に書く

## 毎日の投稿で使う

設定は PC ごと（`%LOCALAPPDATA%\r10\click_model.json`）。**既定は使わない。** 対象は `x.` と `note.` の
実行要素だけ。

```powershell
python -m r10.cli clickmodel                              # いまの設定と、本番での数字
python -m r10.cli clickmodel lead --loadset inkling2-mini # モデルが先に指す
python -m r10.cli clickmodel record                       # 押すのは今までどおり、画面だけためる
python -m r10.cli clickmodel off
```

違う所を押すとそのまま世に出るので、`lead` でもモデルだけを信じては押さない。

| モデルの点 | 押す所 |
|---|---|
| いまのやり方で見つけたボタンの中 | **モデルの点** |
| 外 | いまのやり方の点。「食い違い」と残す |
| いまのやり方では見つからない・人の確認より前 | モデルにもう一度「ここで合っているか」を聞き、はいならモデルの点 |
| いまのやり方では見つからない・公開や投稿の手 | 押さずに止まる（今までと同じ） |

- モデルが立ち上がらない・60 秒答えない・GPU の空きが足りないときは、その回は手伝い無しで、
  今までどおり投稿する。投稿は止めない
- 手順の始めにモデルを起こし、終わったら落とす。そのぶん note の 1 本が長くなる（何分かは測って書く）
- 1 か所ごとの記録は `runs/clickmodel/records.jsonl`。最後まで通った投稿の画面は、
  `runs/clickbench/posted/` に問題としてたまり（200 枚まで）、どのモデルでも同じ画面で測れる
- 急いで止めるときは、環境変数 `R10_CLICK_MODEL=off`

## 数字の出どころ

| 数字 | だれが | 何の |
|---|---|---|
| gemma-4-E4B 10/56・約 1 秒、gemma-4-26B 40/56・5 秒、Qwen3.6-35B-A3B 53/56・7 秒、Qwen3.8-Flash-Next 56/56・17 秒 | R10 がこの PC で実測（2026-10、D-072・D-073） | 56 か所の古い問題 |
| Inkling 2 Mini の ScreenSpot Pro 76.5（Python を使って 87.7） | 作った側（Thinking Machines）の発表 | 別の問題。上の数字と比べられない |
| 1 手 7.3〜9.6 秒・11 手とも正しい | GitHub の利用者の報告（RTX 3060 12GB・Windows、2026-11-20） | 別の PC・別の量子化・少し考えさせて |
| Inkling 2 Mini 17/17・1 か所 9.55 秒 | この PC で実測（2026-12-26、`-ub 512`、このあと落ちた） | 投稿の画面 66 か所のうちの 17 か所 |

## 確かめたこと（クラウド、GPU 無し）

- llama.cpp v1.2.0 の本物の `llama-server` を、重みが乱数の小さな Inkling 2 と本物の会話の型で動かし、
  `pc.py try` を通した: 立ち上がる・画像を受け取る・1920×1080 が縮められない（約 1300 トークン）・
  問いが `<|content_text|>` で終わる・JSON の形が守られる・終わるとモデルが落ちる
- 発言の中身を空の文字列にすると、v1.2.0 は発言ごと捨てる。空の文を 1 つ持つ並びにすれば残る
- 投稿の画面 66 か所は、四角と絵のずれを R10 の確かめに通した
- 確かめていない: 本物の重み・CUDA・Windows での立ち上がり、速さ、当たり
