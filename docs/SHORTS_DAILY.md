# にっち Shorts を毎日1本、声つきでつくるルーチン

**いまの形（2026-12-17 から）: 1日1本・声つき（声B 男性、`nicchi-b`）。**

- 社長の決定（2026-12-17 日本時間）:「④YouTube：3本立てで始める（Shortsは声つき1日1本、…）」
  「YouTube①声：B（男性）にする」「YouTube②毎日のShorts：声つきに切り替える」
- 前日の note のうちインプレッションがいちばん多い1本を、夜中に声つきで作り、朝に出す。
  2位・3位は選定の記録に残すだけで、作らない。
- 声がうまく作れない日は、無音の1本でつなぐ（ヒナの案。社長の言葉ではない）。
- 2026-11-29〜12-16 は、無音で1日3本だった。下のほうの記録はその頃のもの。

日にちの流れ（例: 12/16 の note を 12/18 に出す）:

| いつ | 何を | どこ |
|---|---|---|
| 12/17 21:00 | **12/16 の note**のインプレッションを読み、上位3本を記録する。1位の plan に、映像の指示と**読み上げ文**を書き、**声を作って読みを確かめる** | `tools/pick_shorts.py`・`tools/run_shorts_selection.py --plan-only`・`nicchi_short.py voice` |
| 12/18 03:00〜05:00 | 1位の1本を声つきで作る（GPU を空けてから） | `tools/run_shorts_selection.py` |
| 12/18 07:30 | その1本だけを YouTube へ公開する | `tools/upload_shorts_next.py` |

「前日」は、選定の回の日付の前日。12/17 の 21:00 の回なら 12/16 に公開した note。

## 使うもの

| 何 | どこ |
|---|---|
| note のダッシュボードの記事表を画像に残す | `elements/note/ダッシュボードの記事を読む/element.yaml` |
| 画像の数字から上位3本を選ぶ | `tools/pick_shorts.py` |
| 1位の1本を plan → 映像 → 声 → 合成する | `tools/run_shorts_selection.py` |
| 未投稿を1本だけ公開する | `tools/upload_shorts_next.py` |
| 1本を公開する既存の入口 | `tools/run_youtube_upload.py` |
| 公開を upload.json に記録する | `tools/mark_youtube_uploaded.py` |
| 動画を作る本体（Publisher 側） | `C:\Users\satof\sato\openceo-publisher\shorts\nicchi_short.py` |

## 1. 21:00 選定

1. R10 の順番を取って（`reserve_foundation` r10）、要素を1回走らせる。
   `アカウント` は `note-nicchi`、画像は `operations/metrics/note-nicchi/<この回の日付>/1.png`〜
   `14.png` に置く（`画像1`〜`画像14` を渡す）。
   要素はダッシュボードを開き、記事表を「公開日順」のまま、少しずつ下へ送りながら
   重ねて撮り（画像1〜10）、一覧の下の「もっとみる」を押して続きを画像11〜14に撮る。
   押すのは「もっとみる」だけで、並び順・期間・記事は変えない。開いたタブだけ閉じる。
   走らせたらすぐ `release_foundation`。
   **2026-11-29 21:00 実機**: 記事表は20行で一度切れる。今日16本＋前日16本だと、
   前日の後ろ4本が20行の外に落ちる（この日は今日の19:00枠8本が一覧に出ておらず、
   8＋12＝20行だった）。「もっとみる」の続きに前日の後ろ4本が出るので、必ず押して撮る。
2. 画像を読んで、**前日の16本**の `request_id` とインプレッション・ページビューを
   observation JSON（`operations/shorts-selection/observation-<前日YYYYMMDD>.json`）にする。
   小さい数字は OCR ではなく、画像を目で読む。前日の後ろ4本は画像11〜12に写る。

   ```json
   {
     "date": "2026-11-28",
     "source": "note_dashboard",
     "read_by": "リク",
     "articles": [
       {"request_id": "20261128-1900-nicchi-diamond-note",
        "impressions": 19, "page_views": 6, "likes": 0}
     ]
   }
   ```

   `request_id` は Publisher の `operations/post-requests/` のフォルダ名と同じ。
   数字が読めない行は `null` にする（0 にしない）。
3. 選ぶ:

   ```bash
   python -X utf8 tools/pick_shorts.py --date 2026-11-28 \
     --observation operations/shorts-selection/observation-20261128.json \
     --out operations/shorts-selection/20261128.json
   ```

   Publisher DB（`publisher-agent.sqlite3`）を**読み取り専用**で開き、
   `account='nicchi'`・`destination='note'`・`state='succeeded'`・
   `request_id LIKE '20261128-%'` の16件と照合する。下書き
   `operations/post-requests/<request_id>/note-r<revision>.md` の SHA-256 が記録と
   一致するかを確かめ、front matter の題名と公開 URL を取る。
   順位は impressions の降順、同数は page_views、次に request_id の新しい順。
   `null` は順位に使わない。3本に満たなければ推測で埋めず、終了コード 3 で止まる。

   出力は `nicchi-shorts-selection/v1`:

   ```json
   {"schema": "nicchi-shorts-selection/v1", "date": "20261128",
    "created_at": "2026-11-29T21:05:00+09:00", "source": "note",
    "articles": [{"rank": 1, "request_id": "...", "revision": 1,
                  "title": "...", "url": "https://note.com/...",
                  "article_path": "...\\note-r1.md",
                  "impressions": 19, "page_views": 6}]}
   ```

4. **1位の1本の文を書く（必ず 21:00 に。03:00 は作るだけにする）**

   ```bash
   python -X utf8 tools/run_shorts_selection.py --plan-only
   ```

   最新の選定の1位だけが plan になる（フォルダは画面に出る。Publisher の `shorts/runs` の中）。
   その `plan.json` の `lines[]` の**全部の行**に、次の欄を書く。

   | 欄 | 何 | 使うところ |
   |---|---|---|
   | `visual_prompt` | 英語の映像の指示（文字・ロゴ・実在人物を出さない） | 映像 |
   | `caption` | 画面に大きく出す文 | 声つき |
   | `narration` | 読み上げる文。中身は `caption` と同じ | 声つき |
   | `detail` | 2行以内の説明（全体の `answer` は3行以内） | 声が作れない日の無音版 |

   **読み上げ文の書き方**

   - 1行目は、題名の言い直しではなく**意外な一言**。すぐ読み始めるので、前置きをしない。
     例: 題名「赤鼻のトナカイは、なぜ赤い鼻？」→「赤鼻のトナカイは、もともと百貨店の広告でした。」
   - 1行は `caption` で30文字くらいまで（約6秒）。長いと映像が最後の絵で止まる。
   - `narration` は、読み間違えそうな漢字をひらがなにする。例: 干した→ほした、豊作→ほうさく。
   - ただし、言葉の中の「は」「へ」は**カタカナ**にする。ひらがなだと「わ」「え」と読むことがある。
     例: 赤鼻→アカハナ（「あかはな」は「あかわな」と読まれた。2026-12-17 実測）。
   - 行の頭の語が崩れたら、前に言葉を足す（`caption` も同じに直す）。
     例: 「からかわれた赤い鼻が」→「みんなにからかわれた赤い鼻が」。
   - 数字もひらがなで書く。例: 約240万部→やく、にひゃくよんじゅうまんぶ。
   - 息つぎの場所に「、」を入れる。
   - `caption` にない言葉を `narration` に足さない。事実は記事にあることだけ。

   書いたら `nicchi_short.py preview --run <run>` で確認する（GPU なし。出るのは無音版の文字）。

5. **声を作って、読みを確かめる（21:00 のうちに）**

   `reserve_foundation` r10 を取り、Publisher のフォルダで走らせて、終わったら `release_foundation`。
   映像がまだ無くても作れる。3行で1〜3分。使ったモデルは自分で降りる。

   ```bash
   python -X utf8 shorts/nicchi_short.py voice --run <run>
   ```

   - 終了コード 0: 全部の行が合った。この声は 03:00 にそのまま使われる（文を変えなければ作り直さない）。
   - 終了コード 7: 合わない行が出る（`line-01「…」`）。その行の `narration` の書き方を変えて、もう一度
     走らせる。直した行と合わなかった行だけ作り直す。4回直しても合わなければ、その行を言いかえる。
   - 聞こえた文との違いが**書き方だけ**（同じ音）だと確かめたときだけ、`--accept line-02` で通す。
     本当の読み間違いには使わない。
   - それでも合わなければ、そのまま終えてよい。03:00 の道具が無音の1本でつなぐ。報告に残す。

   空の欄があると、03:00 の道具は GPU を使う前に `status: needs_prompts`（終了コード 3）で
   止まり、どの行の何が空かを出す。書いてからもう一度走らせると、同じ run で続きから進む。

## 2. 03:00〜05:00 生成

```bash
python -X utf8 tools/run_shorts_selection.py
```

- 引数を省くと `operations/shorts-selection/` の最新の `YYYYMMDD.json` を読む。
  `created_at` が18時間より古ければ止まる（前日21:00の選定を翌03:00に使うため）。
- `--selection` `--run-root` `--plan-only` `--deadline HH:MM`（既定 05:00）
  `--min-free-mib`（既定 6000）`--count`（既定 1）`--voice`（既定 `nicchi-b`）
  `--silent`（声を入れない前の形）。
- 順位の上から `--count` 本を作る。run は Publisher の `shorts/runs`（既定）。
  標準出力の `run: ` の行から run のフォルダを取る。
- **作り方**: まず同じ記事の plan が `--run-root` にあればそれを引き継ぐ。無ければ
  `nicchi_short.py plan` で作る。`visual_prompt` が空なら GPU を使わずに
  `status: needs_prompts` で止まり（`caption`・`narration` が空のときも同じ）、
  書き込まれてからもう一度走らせると、同じ run で
  `nicchi_short.py generate` → `voice --voice nicchi-b` → `render --voice nicchi-b` を行う。
- **声**: 行ごとに機械が聞き取り、読みがなにそろえて文と比べる。音が1つでも違う行が
  5回作り直しても残る・声が作れない・音量がそろわない・時間が足りないときは、
  **同じ映像で無音の1本**を作る。`status` は `ok` のままで、理由は ready.json と handoff.json の
  `voice_error`、画面の「⚠ 声つきにできず、無音の1本にしました」に出る。
  **その日の報告に、無音にした理由を必ず書く。**
- **止まったら**: ready.json の `runs[].run` の `plan.json` に足りない文を書き、
  `nicchi_short.py preview --run <run>` で文字を確かめてから、同じコマンドをもう一度。
- **GPU**: 開始前と各本の前に `r10.illustration.gpu_memory()` で測る。
  9000MiB 未満なら `free_models()` を試す（`/queue` が空のときだけ `/free`。
  プロセスは止めない = P31/P42/P44）。それでも 6000MiB 未満なら `status: blocked`
  で止まり、作った分だけ記録する。
- **期限**: 05:00 までに1本（目安25分＋声5分）が終わらない見込みなら、始めない。
  つまり 04:30 を過ぎると作らない。
  3時〜5時の間に終わらない状態を作らない。
- **冪等**: 同じ `request_id` の run が `final.mp4` と `upload.json` つきで既にあれば
  作り直さない。
- 結果は `operations/shorts-selection/<date>-ready.json`（順位・run・status・
  GPU前後・所要）。各 run に `handoff.json`（元記事・公開URL・順位・
  インプレッション・GPU・release_mode）。
- 最後に、使い回した ComfyUI のモデルだけを降ろし、GPU の空きを測って記録する。

試運転（GPU 生成なし）:

```bash
python -X utf8 tools/run_shorts_selection.py --plan-only \
  --selection operations/shorts-selection/test-20261128.json \
  --run-root operations/shorts-test-runs
```

## 3. 07:30 投稿（1日1本）

```bash
python -X utf8 tools/upload_shorts_next.py --dry-run   # 選ぶだけ
python -X utf8 tools/upload_shorts_next.py             # 1本だけ公開する
```

- **公開は1日1本。成功したら2回目は実行しない**（もう一度実行すると、残っている別の1本が出る）。
  選んだ1本について「声: 声つき（nicchi-b）」か「声: 無音（理由）」が出る。
- 説明文は `upload.json` のまま入る。声つきの日は「映像とナレーションはAIで生成しています。」、
  無音の日は「映像はAIで生成しています。」。
- 最新の `*-ready.json` の順位順に、`upload.json` が `notUploaded: true` で
  `final.mp4` がある run を1本選ぶ。無ければ Publisher の `shorts/runs` で
  いちばん古い未投稿を選ぶ。
- `tools/run_youtube_upload.py` を走らせ、その標準出力の
  「公開ページ:」「公開日時:」を読んで `tools/mark_youtube_uploaded.py` で記録する。
- 二重投稿しない: `notUploaded: true` の run だけを選び、`run_youtube_upload.py`
  自身が RSS で同じ題名を確かめる。失敗・結果不明（URL が読めない）なら再送しない。
- ready にその日の1本があれば、残っている古い動画より先に選ぶ。1本も残っていなければ「投稿する未投稿の Shorts はありません」で
  正常終了する。

- 公式の API で出す方法もある（`tools/youtube_upload.json` の `backend`。既定は `r10` のまま）。
  切り替えと最初の1本の手順は [YOUTUBE_API.md](YOUTUBE_API.md)。

## GPU の決まり

- R10 を使うときは `reserve_foundation` → 使い終わったらすぐ `release_foundation`。
- GPU プロセスは止めない（P31）。`/free` は `/queue` が空のときだけ（P42/P44）。
- 使ったモデルは仕事の終わりに降ろし、`nvidia-smi` の空きを結果に残す。
- くわしくは [GPU_RELEASE.md](GPU_RELEASE.md)。

## 試運転の記録（2026-11-29 09:25 頃）

- 要素を1回走らせ（R10、39ステップ成功）、11/28 の16本の行と数字を
  画像1〜6に残した: `operations/shorts-selection/test-20261128/1.png`〜`6.png`。
  数字は拡大画像 `read-4.png` `read-6.png` で目読した。
  11/28 の16本と 11/27 の境目（「かまぼこ」が 11/27）まで確認。
- 元データ: `test-20261128-observation.json`（16本。`request_id` は Publisher DB の
  16件と題名で突合。干し芋のインプレッション欄は「-」＝0）。
- 選定: `test-20261128.json`
  - 1位 ミトンは、なぜ5本指より暖かい？ — 19
  - 2位 肩こりは、なぜ冬にひどくなる？ — 17
  - 3位 冬に目が乾くのは、なぜ？ — 15
- plan とプレビュー: `operations/shorts-test-runs/` に3本（GPU 生成なし）。
  - `20261129-093013-20261128-1300-nicchi-mitt-note`
  - `20261129-093019-20261128-1900-nicchi-katakori-note`
  - `20261129-093025-20261128-1300-nicchi-me-note`
  各 run に `plan.json`・`plan-preview.mp4`・`preview.ass`・`handoff.json`、
  plan-only 直後の ready は `20261128-ready.json`（09:30:13、status=ok、plan_only=true）。
- そのあと「指示待ち」の道を実データで確認した（`--deadline 10:10` で期限を延ばした
  ときだけ。本番の 03:00〜05:00 以外では、道具は正しく deadline で止まる）。
  同じ3 run を引き継ぎ、GPU を測らずに `needs_prompts` で止まった（終了コード 3）。
  この確認で ready は needs_prompts に上書きされた（指す run は同じ3本）。
- 投稿の dry-run: `upload_shorts_next.py --dry-run` が、plan だけの3本と、既投稿6本・
  final.mp4 の無い2本を飛ばし、「投稿する未投稿の Shorts はありません」と返した。
- わかったこと: `nicchi_short.py all` は plan の `visual_prompt` が空だと
  generate の手前で止まる。成功済みの run 8本はすべて人が指示を書いていた。
  そのため道具を「plan → 空なら needs_prompts で止まる → 指示後に同じ run で
  generate → render」に直した（`nicchi_short.py` は無変更）。単体テスト22件で確認。
- pytest: `tests/test_shorts_daily.py` 22 passed。全体 1331 passed（既知の
  `test_judge_revive` 1件だけ変更前から失敗）。

## 初回の選定（2026-11-29 21:00、11/28 の16本）

- 要素 `note.ダッシュボードの記事を読む` を実走（R10、1回目 21:01・2回目 21:05）。
  画像は `operations/metrics/note-nicchi/2026-11-29/1.png`〜`14.png`。
- 一覧は20行で切れ、前日の後ろ4本は「もっとみる」の続き（画像11・12）で読めた。
  この日の一覧は 11/29 の8本＋11/28 の12本＝20行だった（11/29 19:00枠の8本は
  ダッシュボードの記事表に出ていなかった。数字の集計は 19:58）。
- 数字（2026/11/29 19:58 集計）: ミトン27・肩こり21・足16（pv2）・目16（pv3）・
  渡り鳥14・雪虫12・二重窓10・日本海10・冬9・オリオン8・部屋干し7・
  ダイヤモンド3・干し芋3・牡蠣3・樹氷1・みかん1。
- 選定: `operations/shorts-selection/20261128.json`
  1位 ミトン（27）／2位 肩こり（21）／3位 冬に目が乾く（16、同数の足より pv 3 で上）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:05）。
  `visual_prompt` を英語で記入し、`detail` を2行以内、`answer` を3行以内に縮めて
  `preview` で文字の収まりを確認。03:00 は generate → render だけで進める。
  - `20261129-210516-20261128-1300-nicchi-mitt-note`
  - `20261129-210522-20261128-1900-nicchi-katakori-note`
  - `20261129-210528-20261128-1300-nicchi-me-note`
- 公開・投稿はしていない。

## 変えたこと（2026-11-29）

- 旧 `20:30` 作成・`21:30` 投稿の1本ルーチンは止めた。
- 予定は `21:00 選定` `03:00 生成` `07:30 投稿`（07:30 の1枠で1本ずつ最大3本。11/29 社長決定）。
- 13:00 / 19:00 の note・X の枠はそのまま。

## 初回生成（2026-11-30 03:00–03:40、11/28 の選定3本）

- `python tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` を 03:01 に開始し、03:40 に終了（status=ok、39分）。3本とも `created`。
  1. ミトン（`20261129-210516-20261128-1300-nicchi-mitt-note`）— 3クリップ 229/225/228秒
  2. 肩こり（`20261129-210522-20261128-1900-nicchi-katakori-note`）— 227/229/230秒
  3. 冬に目が乾く（`20261129-210528-20261128-1300-nicchi-me-note`）— 228/229/227秒
- 各 run の final.mp4 は 1080×1920・30fps・15.5秒・h264+aac（probe で確認）。upload.json は `notUploaded: true`。
- GPU: 開始前の空き 10,896 MiB → 終了後 11,062 MiB。各本の前も 9,000MiB を下回らず `/free` 不要（release_mode 3本とも `reused_kept`）。ComfyUI 8189 は未起動（WanGP で生成）、プロセスは止めていない（P31）。
- 実績は1本あたり約13分（3クリップ×約3.8分＋合成）。20分見込みより速く、05:00 を大きく前倒しで終えた。
- 結果は `operations/shorts-selection/20261128-ready.json`、各 run の `handoff.json`。投稿はしていない（07:30 枠へ）。

## 初回投稿（2026-11-30 07:30、11/28 選定の3本）

- 07:30 の枠で `tools/upload_shorts_next.py` を1本ずつ実行（R10 を reserve → 終了後 release）。ログは `operations/shorts-selection/upload-20261130-1〜3.log`。
  1. ミトン — 2026-11-30 07:32:07 公開 https://www.youtube.com/shorts/rjh6pXBNpb0（RSS で確認、exit 0）
  2. 肩こり — 2026-11-30 07:42:44 公開 https://www.youtube.com/shorts/9KmqXKECa6s（要素は成功し公開ページの URL も読めたが、RSS に3分以内に出ず `upload_shorts_next` は結果不明の exit 2。再送せず、公開ページの oEmbed と uploadDate で題名・公開を確かめて `mark_youtube_uploaded.py` で記録した）
  3. 冬に目が乾く — 2026-11-30 07:53:19 公開 https://www.youtube.com/shorts/xxbRglm4wqQ（exit 0）
- 3本とも 子ども向け=いいえ・公開・説明に「映像はAIで生成しています。」。公開ページの oEmbed で題名とにっち名義を確認。
- わかったこと: チャンネル RSS は公開直後に遅れることがあり、同じ時刻でも1本目は出て2本目は出ないことがある。結果不明のときは RSS だけで判断せず、公開ページ（oEmbed・uploadDate・要素が読んだ URL）で確かめる。確かめられたら記録だけして再送しない（P18/P23）。

## 2回目の選定（2026-11-30 21:00、11/29 の16本）

- 要素 `note.ダッシュボードの記事を読む` を実走（R10、21:02〜21:03、53ステップ成功）。画像は `operations/metrics/note-nicchi/2026-11-30/1.png`〜`14.png`。
- 一覧は20行で切れ、11/29 の後ろ5本（観葉植物・冷凍庫・大根おろし・熱中症・フロントガラス）は「もっとみる」の続き（画像11）で読めた。今日（11/30）の記事表は19:59集計で、19:00枠の8本のうち鼻づまり1本だけが出ていた。
- 数字（2026/11/30 19:59 集計）: 電気毛布22（スキ2）・フケ11(pv5)・観葉植物11・布団10・カモ8・シクラメン8・太陽7・電車7・ストーブ5・大根4・有給3・熱中症3・音2・冷凍庫2・フロントガラス1。帰省ラッシュはインプレッション「-」（未集計）・pv17で、推測せず null にした。
- 選定: `operations/shorts-selection/20261129.json`
  1位 電気毛布（22）／2位 フケ（11、pv5）／3位 観葉植物（11、pv1）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:04）。英語 visual_prompt・2行 detail・3行 answer を記入し preview で確認（警告なし、フレームは `operations/metrics/note-nicchi/2026-11-30/preview/`）。
  - `20261130-210444-20261129-1300-nicchi-denkimoufu-note`
  - `20261130-210450-20261129-1900-nicchi-fuke-note`
  - `20261130-210456-20261129-1300-nicchi-kanyou-note`
- 公開・投稿はしていない。

## 3回目の生成（2026-12-01 03:00–03:42、11/29 選定の3本）

- `python tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` を 03:01 に開始。
  1. 電気毛布（`20261130-210444-...`）— 03:14 完成（774.5秒）
  2. フケ（`20261130-210450-...`）— 03:27 完成（780.1秒）
  3. 観葉植物（`20261130-210456-...`）— clip 3 の生成中に `[WinError 1450] システム リソースが不足しているため…` で 03:37 に失敗。
     03:38 に同じコマンドを再実行し、完成済みの clip 1・2 を再利用して clip 3 だけ再生成、03:42 に完成（status=ok）。
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac、upload.json は `notUploaded: true`。
- GPU: 開始前 空き 10,541 MiB → 終了後 11,071 MiB。9000MiB を下回らず `/free` 不要
  （ComfyUI 8189 は応答なし）、release_mode 3本とも `reused_kept`。プロセス停止なし（P31）。
- 記録: `operations/shorts-selection/20261129-ready.json`（status=ok。1回目の記録は
  `20261129-ready-attempt1.json`）、各 run の handoff.json、Mind Atlas、record_schedule_result。
- わかったこと: 1本落ちても同じ plan で再実行すれば、できたクリップを再利用して残りだけ作り直せる
  （道具の冪等が効いた）。再実行は約4分で終わった。投稿はしていない（07:30 枠へ）。

## 2回目の投稿（2026-12-01 07:30、11/29 選定の3本）

- 07:30 の枠で `tools/upload_shorts_next.py` を1本ずつ実行（R10 を reserve → 終了後 release）。ログは `operations/shorts-selection/upload-20261201-1〜3.log`。
  1. 電気毛布 — 2026-12-01 07:31:16 公開 https://www.youtube.com/shorts/HZbr5Puhg_8（要素は成功・URL も読めた。RSS が3分待っても出ず `upload_shorts_next` は結果不明の exit 2 → 公開ページで確かめて記録）
  2. フケ — 2026-12-01 07:35:45 公開 https://www.youtube.com/shorts/lSkFVZNIunk（同じく要素成功・RSS 遅れで exit 2 → 公開ページで確かめて記録）
  3. 観葉植物 — 2026-12-01 07:40:07 公開 https://www.youtube.com/shorts/FZaqGg2DRis（同上）
- 3本とも 子ども向け=いいえ・公開・説明に「映像はAIで生成しています。」。公開ページの oEmbed で題名とにっち名義、HTML の `isUnlisted: false` と uploadDate で公開を確認。
- 今日は3本とも RSS が3分待っても新着を返さず、要素の「公開ページを開いて URL を読む」ステップ（39〜41）と oEmbed が唯一の確認手段だった。再送はしていない（P18/P23）。RSS の遅れは当日の1本目だけではなく、3本とも起きた。
- 所要: 1本あたり 要素 約1.5分＋RSS待ち3分＝約4.5分。3本で 07:30〜07:43。

## 3回目の選定（2026-12-01 21:00、11/30 の16本）

- Publisher DB（読み取り専用）で account=nicchi / destination=note / state=succeeded / request_id like '20261130-%' の16件を取得。
- note ダッシュボードの記事表を R10 で撮影（21:03〜21:05、1920×1080）: `operations/metrics/note-nicchi/2026-12-01/1.png`〜`14.png`。
  - 要素 `note.ダッシュボードの記事を読む` は2回失敗した。1回目は設定ページが白いまま（再実行で通った。P51 と同じ類）。2回目はダッシュボードは出たが `scroll_until: 公開日順` が空振りし、カーソルがページの外にあったためホイールが効かなかったとみて、マウスを記事表の上に置いて撮影手順（画像1〜14）だけを実行して14枚を取得した。
- 一覧は20行で切れ、11/30 の後半5本（医療費控除・唇・手荒れ・加湿器・冬至ゆず湯）は「もっとみる」の続き（画像11〜12）で読めた。11/30 の16本はすべてインプレッションが読めた（null なし）。
- 数字（2026/12/1 19:51 集計）: 24時間換気24・医療費控除19・風邪とインフル17・ビタミンD16・冬至ゆず湯16（スキ1・コメント1）・正月太り13（pv5）・ショウガ13・脱水13・鼻づまり13・風邪薬11・唇10・咳9・手荒れ9・12月交通事故6・寒波5・加湿器4。
- 選定: `operations/shorts-selection/20261130.json`
  1位 24時間換気（24）／2位 医療費控除（19）／3位 風邪とインフルエンザ（17）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:06）。英語 visual_prompt・2行 detail・3行以内の answer を記入し preview で確認（警告なし、フレームは `operations/metrics/note-nicchi/2026-12-01/preview/`）。
  - `20261201-210602-20261130-1900-nicchi-kanki24-note`
  - `20261201-210608-20261130-1300-nicchi-iryohi-note`
  - `20261201-210614-20261130-1900-nicchi-kazeinfuru-note`
- 公開・投稿はしていない。

## 変えたこと（2026-12-01）

- 要素 `note.ダッシュボードの記事を読む`: `wait: アクセス状況` のあとに `click: アクセス状況`（`optional: true`）を追加した。ホイールはカーソルの下の画面に効くので、開いた直後のカーソルがページの外にあるとスクロールが空振りする。左の一覧の項目を押してカーソルをページの上に置く（同じ画面を出すだけ）。修正後の要素は実走54ステップ成功（21:08〜21:09、`_test/1.png`〜`14.png`）。

## 4回目の生成（2026-12-02 03:00–03:40、11/30 選定の3本）

- `python tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` を 03:00:46 に開始（R10 は 03:00 に reserve、最後まで保持）。03:40:12 に完了（2365.3秒）。
  1. 24時間換気（`20261201-210602-...`）— 03:13 完成
  2. 医療費控除（`20261201-210608-...`）— 03:27 完成
  3. 風邪とインフルエンザ（`20261201-210614-...`）— 03:40 完成
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac、upload.json は `notUploaded: true`。1回目の実行で3本そろい、再実行なし。
- GPU: 開始前 空き 10,579 MiB（used 1,709）→ 終了後 11,260 MiB（used 1,028）。9000MiB を下回らず `/free` 不要。release_mode 3本とも `reused_kept`、release の reason は `queue_unreadable`（ComfyUI 8189 の /queue を読めず）。プロセス停止なし（P31）。
- 記録: `operations/shorts-selection/20261130-ready.json`（status=ok）、各 run の handoff.json / final.probe.json、Mind Atlas、record_schedule_result（videos_created 3）。
- 投稿はしていない（07:30 枠へ）。

## 5回目の投稿（2026-12-02 07:30、11/30 選定の3本）

- 07:30 の枠で `tools/upload_shorts_next.py` を1本ずつ実行（R10 を reserve → 終了後 release）。ログは `operations/shorts-selection/upload-20261202-1〜3.log`。
  1. 24時間換気 — 2026-12-02 07:32:22 公開 https://www.youtube.com/shorts/R_vjMtA4Elc（要素は最後まで成功、RSS でも新着を確認）
  2. 医療費控除 — 2026-12-02 07:34:47 公開 https://www.youtube.com/shorts/7eAq5LlQm5w（要素は step 36「公開の知らせの窓」で止まったが、RSS に新しい1本が出て公開済みと確認。再送なし）
  3. 風邪とインフルエンザ — 2026-12-02 07:36:34 公開 https://www.youtube.com/shorts/AO6nIMbPtNA（要素は最後まで成功、RSS でも新着を確認）
- 3本とも 子ども向け=いいえ・公開・説明に「映像はAIで生成しています。」。`mark_youtube_uploaded.py` で実URLと公開日時を記録し、upload.json は3本とも `notUploaded: false`。
- 道具の変更（P50）: `tools/run_youtube_upload.py` が要素の出力（outputs の「動画のURL」）を受け取り、RSS に3分以内に出ないときは oEmbed（題名・にっち名義）と公開ページ（`isUnlisted: false`・`uploadDate`）で確かめて、同じ URL を「公開ページ:」として返すようにした。確かめられないときは今までどおり結果不明（再送しない）。今日はRSSが早く出たため、この確認経路は使っていない（構文チェックのみ）。
- 所要: 07:30〜07:37。投稿はこれで完了、次の選定は今夜21:00。

## 6回目の選定（2026-12-02 21:00、12/1 の16本）

- Publisher DB（読み取り専用）で account=nicchi / destination=note / state=succeeded / request_id like '20261201-%' の16件を取得。
- note ダッシュボードの記事表を R10 で撮影（21:01〜21:05、1936×1048）: `operations/metrics/note-nicchi/2026-12-02/1.png`〜`14.png`。要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（12/1 に足した「カーソルをページの上に置く」一手が効いた）。
- 一覧は20行で切れ、12/1 の後半4本（冬に頭痛・ふぐ・カレンダー・大掃除）は「もっとみる」の続き（画像11）で読めた。12/1 の16本はすべてインプレッションが読めた（null なし）。
- 数字（2026/12/2 19:49 集計）: 冷え性24・こたつ18・白湯14・カレンダー14（pv2）・肌かゆく11（pv2）・放射冷却11（pv1）・頭痛10・眠く9（スキ2・コメント1）・霧7・大掃除7（pv2）・ヒートテック6・熱燗5・髪5（pv3）・ホット自販機4・紫外線2・ふぐ1。
- 選定: `operations/shorts-selection/20261201.json`
  1位 冷え性（24）／2位 こたつ（18）／3位 カレンダー（14。同数の白湯14とはページビュー 2>1 で順位）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・2行 detail・3行以内の answer を記入し preview で確認（警告なし、フレームは `operations/metrics/note-nicchi/2026-12-02/preview/`）。
  - `20261202-210303-20261201-1900-nicchi-hieshou-note`
  - `20261202-210309-20261201-1900-nicchi-kotatsu-note`
  - `20261202-210315-20261201-1300-nicchi-calendar-note`
- 公開・投稿はしていない。
- 所要: 21:00〜21:10。次の生成は 12/3 03:00。

## 5回目の生成（2026-12-03 03:00–03:37、12/1 選定の3本）— 2本のみ

- `python tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` を 03:00:23 に開始。
  1. 冷え性（`20261202-210303-...`）— 03:13 完成（802.3秒）
  2. こたつ（`20261202-210309-...`）— 603.5秒で失敗。final.mp4 なし。clips.json は status=partial で clip 1 は完成済み（次の実行で再利用できる）
  3. カレンダー（`20261202-210315-...`）— 03:36 完成（789.8秒）
- 03:37 にこたつの再実行を始めたが、`generate-20261203-retry.log` は空のまま（OpenCEO の再起動で実行が終わったとみられる）。こたつは未完成のまま。
- `operations/shorts-selection/20261201-ready.json` は status=partial（1位・3位は created、2位は failed）。
- GPU: 開始前 空き 10,672 MiB（used 1,616）→ 終了後 11,153 MiB（used 1,135）。9000MiB を下回らず `/free` 不要。release reason は `queue_unreadable`、release_mode は `reused_kept`。プロセス停止なし（P31）。
- 投稿はしていない（07:30 枠へ）。

## 6回目の投稿（2026-12-03 11:27、12/1 選定の2本）

- 07:30 の枠が 11:26 に始まった（OpenCEO の再起動で遅れた）。`tools/upload_shorts_next.py` を1本ずつ実行（R10 を reserve → 終了後 release）。ログは `operations/shorts-selection/upload-20261203-1〜2.log`。
  1. 冷え性 — 2026-12-03 11:28:18 公開 https://www.youtube.com/shorts/PzeZOAfpFs4（要素は最後まで成功、公開ページの URL を読めて exit 0）
  2. カレンダー — 2026-12-03 11:29:22 公開 https://www.youtube.com/shorts/m-wMXaa8UD0（同上）
- 3本目のこたつは 03:00 の生成が失敗して final.mp4 が無いため投稿対象外（未投稿のまま）。
- 2本とも 子ども向け=いいえ・公開・説明に「映像はAIで生成しています。」。oEmbed で題名とにっち名義を確認（チャンネル RSS は投稿直後まだ新着を返さず）。
- `mark_youtube_uploaded.py` で実URLと公開日時を記録し、upload.json は2本とも `notUploaded: false`・`publishedUrl` あり。
- 所要: 11:27〜11:30。こたつの再生成は未了。

## 7回目の選定（2026-12-03 21:00、12/2 の16本）

- Publisher DB（読み取り専用）で account=nicchi / destination=note / state=succeeded / request_id like '20261202-%' の16件を取得。
- note ダッシュボードの記事表を R10 で撮影（21:01〜21:05、1936×1048）: `operations/metrics/note-nicchi/2026-12-03/1.png`〜`14.png`。要素 `note.ダッシュボードの記事を読む` は1回目 step 1（にっちの Chrome で新しいタブが開けない）で失敗し、再実行で54ステップすべて成功（P51 と同類、再実行で解消）。
- 一覧は12/3の16本のあとに12/2の16本が続き、20行で一度切れ、後半6本（ダニ・加湿のしすぎ・車の窓・冬に太る・転倒骨折・心筋梗塞）は「もっとみる」の続き（画像11）で読めた。12/2 の16本はすべてインプレッションが読めた（null なし）。
- 数字（2026/12/3 19:55 集計）: 冬に太る24・加湿のしすぎ16（スキ1）・便秘15・ワンストップ9（pv1）・NISA9（pv2・スキ1）・心筋梗塞8・ダニ7（スキ1）・車の窓6・宅配便6・イチゴ6・鼻血5・転倒骨折2・ゴミ出し2・洗剤1・餅0・エアコン霜取り0。
- 選定: `operations/shorts-selection/20261202.json`
  1位 冬に太る（24）／2位 加湿のしすぎ（16）／3位 便秘（15）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:02）。英語 visual_prompt・2行 detail・3行以内の answer を記入し preview で確認（警告なし）。
  - `20261203-210237-20261202-1300-nicchi-fuyu-futoru-note`
  - `20261203-210243-20261202-1300-nicchi-kashu-sugi-note`
  - `20261203-210249-20261202-1900-nicchi-benpi-note`
- 公開・投稿はしていない。所要: 21:00〜21:04。次の生成は 12/4 03:00（12/1選定のこたつ再生成は別枠のまま残る）。

## 8回目の生成（2026-12-04 03:00–04:47、12/2 選定の3本＋こたつ再生成）— 新規1本＋こたつ1本

- 03:00 に R10 を reserve、`python tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` を開始（ログ `generate-20261204.log`）。
- 03:00–03:53 は社長の GPU を使う学習（`frontier.train`、02:17 開始）が動いていたため、1本目の生成が通常の約5倍遅くなった（1クリップ33分）。学習の終了後に速度が戻った。動いているプロセスは止めていない（P31）。
- 1本目 冬に太る（`20261203-210237-20261202-1300-nicchi-fuyu-futoru-note`）— 04:10 完成（4168秒）。final.mp4 は 1080×1920・15.5秒・h264+aac、upload.json は notUploaded: true。
- 2本目 加湿のしすぎ（`20261203-210243-20261202-1300-nicchi-kashu-sugi-note`）— 04:29 に WanGP の worker が exit=1 で失敗（final.mp4 なし、clip-01 の result は success=false）。
- 03:54 から別の学習（`frontier.improve`、〜06:06）が始まり、メモリと CPU を圧迫した。04:31 に実行90分の上限でバックグラウンドが停止し、3本目は未開始。
- こたつ再生成: `nicchi_short.py generate/render` を run `20261202-210309-20261201-1900-nicchi-kotatsu-note` に直接実行。1回目は同じく worker exit=1、2回目に成功（04:39–04:47、クリップ3のみ生成・412秒、final.mp4 15.5秒）。`20261201-ready.json` は status=ok（2位 created、1位・3位 existing）。12/3 の partial 記録は `20261201-ready-20261203.json` に退避した。
- 今日できた Shorts: 2本（冬に太る・こたつ）。加湿のしすぎ・便秘は 12/5 03:00 の枠へ回す。
- GPU: 開始前 空き 9,293 MiB（used 2,995、学習込み）→ 終了後 空き 10,612 MiB（used 1,676）。/free 不要、release_mode は reused_kept（生成プロセスの終了で解放）。動いている学習は止めていない（P31）。終了済みで残っていたこちらの worker 1件（PID 36636、RAM 13.8GB）だけを 04:33 に停止して RAM を解放した。
- 投稿はしていない（07:30 枠へ。未投稿は 冬に太る・こたつの2本）。

## 9回目の投稿（2026-12-04 07:30–07:48、12/2選定の冬に太る＋こたつ）

- 07:30 に R10 を reserve して `python tools/upload_shorts_next.py` を1本ずつ実行。1回目は `-X utf8` を付け忘れ、要素の出力を親が cp932 で印刷できずに落ちた。子の要素は Studio のダッシュボードまで進んだが公開はしておらず、チャンネル一覧・RSS に新しい動画は無いことを確認してから、`-X utf8` を付けてやり直した（二重投稿なし）。
- 2回目 こたつ（`20261202-210309-...`）— 07:38:12 公開 https://www.youtube.com/shorts/aXS4ED3dj5Y（要素 42 ステップすべて成功。RSS に3分以内に出ず、公開ページの oEmbed・isUnlisted=false で確認＝P50）
- 3回目 冬に太る（`20261203-210237-...`）— step 21「説明の欄の中身をコピー」で、入力欄にカーソルが無く停止（公開前）。Studio のショート一覧に「ドラフト」として残っていたので、`ドラフトを編集` → 要素 `アップロードの続きを公開する` で同じドラフトの続きから 07:47:36 公開 https://www.youtube.com/shorts/66fieP9vumE（新規アップロードはしていない＝二重投稿なし）
- `mark_youtube_uploaded.py` で2本とも upload.json に実URLと公開日時を記録（notUploaded: false）。Studio のショート一覧で 2026/12/04・公開・2本、ドラフト無しを確認（`operations/shorts-selection/studio-list-20261204.png`）。
- 投稿は2本（今日の ready の未投稿はこれで全部）。子ども向け=いいえ、説明に「映像はAIで生成しています。」。
- ログ: `operations/shorts-selection/upload-20261204-1.log`（失敗）/ `-2.log`（こたつ）/ `-3.log`（冬に太る・失敗）/ `-4.log`（ドラフトの続きから公開）
- `record_schedule_result`: occurrenceId af9dffff-1a24-4a6f-87c7-c267f7fde93a（current/daily とも videos_uploaded 2、outcome completed）

## 10回目の選定（2026-12-04 21:00、12/3 の note）

- Publisher DB（読み取り専用）で account=nicchi / destination=note / state=succeeded / request_id like '20261203-%' の **14件**（13:00枠8・19:00枠6）を取得。この日は16本ではなく14本だった。
- note ダッシュボードの記事表を R10 で撮影（21:02〜21:06、1936×1048）: `operations/metrics/note-nicchi/2026-12-04/1.png`〜`14.png`。要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（1回で通った）。12/4の記事16本の下に12/3が続き、20行で切れた後半9本は「もっとみる」（画像11以降）で読めた。
- 数字（2026/12/4 19:55 集計）: 冬に気分41（pv2・スキ3）・口の渇き32（pv1・スキ2）・低体温症16・膝の痛み13・指先の白さ13・ふたご座流星群10・給湯器8・ガス代7・歯6・大掃除6・ワイパー6・火事5・寝だめ5・換気扇3。
- 12/3は 08:40 にも2本（放射冷却 9、冬の朝の布団 16・pv8）が公開済みだったが、Publisher DB に request_id が無く下書きと照合できないため選定の対象外にした（`observation-20261203.json` の note に記録）。
- 選定: `operations/shorts-selection/20261203.json`
  1位 冬に気分（41）／2位 口の渇き（32）／3位 低体温症（16）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・1行 detail・1行 answer を記入し preview で確認（3本とも plan-preview.mp4 15.5秒、警告なし）。
  - `20261204-210350-20261203-1300-nicchi-fuyuutsu-note`
  - `20261204-210356-20261203-1300-nicchi-kuchi-note`
  - `20261204-210402-20261203-1300-nicchi-teitaion-note`
- `20261203-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/5 03:00。
- `record_schedule_result`: occurrenceId f5fa6f5b-6ceb-430b-aa17-543fa5423cb3（current/daily とも articles_selected 3、outcome success）

## 10回目の投稿（2026-12-05、12/3選定の冬に気分1本）

- この回は 09:50 に実行した（予定は 07:30）。R10 を reserve → `python -X utf8 tools/upload_shorts_next.py` → release。
- 1本目 冬に気分（`20261204-210350-20261203-1300-nicchi-fuyuutsu-note`）— 09:51:43 公開 https://www.youtube.com/shorts/m5-tx4n-0-4 。要素42ステップすべて成功、チャンネルRSSで題名と公開を確認。
- 2位・3位（口の渇き・低体温症）は final.mp4 が無いため対象外（12/5 03:00 の生成で未完成）。公開後に dry-run で「投稿する未投稿の Shorts はありません」を確認。
- `mark_youtube_uploaded.py` で実URLと公開日時を記録（notUploaded: false）。子ども向け=いいえ、説明に「映像はAIで生成しています。」。
- ログ: `operations/shorts-selection/upload-20261205-1.log`
- `record_schedule_result`: current/daily とも videos_uploaded 1、outcome completed。

## 11回目の選定（2026-12-05 21:00、12/4 の note）

- Publisher DB（読み取り専用）で account=nicchi / destination=note / state=succeeded / request_id like '20261204-%' の **12件**（13:00枠6・19:00枠6）を取得。この日は succeeded のほかに outcome_unknown が4件（カーテン24・元日8・マフラー7・石油ストーブ6）あり、ダッシュボードには16本とも出ていた。
- note ダッシュボードの記事表を R10 で撮影（21:01〜21:05、1936×1048）: `operations/metrics/note-nicchi/2026-12-05/1.png`〜`14.png`。要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（1回で通った）。一覧の先頭は12/4の記事16本で、その下に12/3が続き、20行で切れたあと「もっとみる」で続きを読んだ。
- 数字（2026/12/5 19:50 集計）: 加湿器24（スキ2）・カーテン24（pv3・スキ2・コメント1）・鏡19（スキ2）・春分15（pv3・スキ1・コメント1）・七夕15・成人の日15・暖機運転14・冬至9・日の入り9・元日8（pv3）・小寒7（スキ1）・マフラー7・官公庁6・石油ストーブ6・雪だるま5・息4。
- 選定は succeeded の12本から。outcome_unknown の4本は公開の記録が確定しておらず `pick_shorts.py` の照合に載らないため対象外にした（observation の note に記録）。
- 選定: `operations/shorts-selection/20261204.json`
  1位 加湿器（24）／2位 お風呂の鏡（19）／3位 春分の日（15。同数の七夕・成人の日は pv 3>1 で順位）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・1行 detail・1行 answer を記入し preview で確認（3本とも plan-preview.mp4 15.5秒、警告なし）。
  - `20261205-210249-20261204-1900-nicchi-kashu-note`
  - `20261205-210256-20261204-1900-nicchi-kagami-note`
  - `20261205-210301-20261204-1900-nicchi-shunbun-note`
- `20261204-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/6 03:00。
- 気づいたこと: 21:00 の時点で、今日（12/5）公開した8本が記事表に出ておらず、一覧は12/4の16本から始まった（RSS では12/5の8本は 19:06〜19:15 に公開済み）。明日の選定で12/5の数字が読めるか、最初に確かめる。
- `record_schedule_result`: occurrenceId 00dcd0ef-2687-4b67-959d-c17c10d56adf（current/daily とも articles_selected 3、outcome success）

## 選定: 12/6 の note（2026-12-07 21:00）

- Publisher DB（読み取り専用、`tools/list_note_pubs.py --date 2026-12-06 --all-states`）: `20261206-%` の note は16件。**succeeded 15件**、outcome_unknown 1件（息はなぜ「はぁ」… haa、ダッシュボードでは8）。outcome_unknown は照合に載らないため対象外。
- note ダッシュボードの記事表を R10 で撮影（21:01〜21:05、1936×1048）: `operations/metrics/note-nicchi/20261207/2100-01.png`〜`2100-14.png`。要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（1回で通った）。もっとみるも押した。
- 一覧の先頭は12/7 13:2x〜13:35公開の8本（12/7 13:00枠）、その下に12/7 04:20〜04:28公開の8本（12/6 19:00枠の遅れ分）、次に12/6 13:00枠の8本（公開日12/6）が並び、20行で切れたあと「もっとみる」の続き（画像11）に12/6の後ろ4本（ココア・軽油・タイヤ・息）が出た。15本すべてインプレッションが読めた（null なし）。
- 数字（2026/12/7 19:57 集計）: 黒豆10(pv2)・南岸低気圧10(pv1)・お雑煮9・軽油8・タイヤ8・生姜6・オイルヒーター5・ココア4・数の子4・月3・星の色2・流れ星2・かゆみ2・あられ1・ブリ1。
- 選定: `operations/shorts-selection/20261206.json`
  1位 黒豆（10、pv2）／2位 南岸低気圧（10、pv1）／3位 お雑煮（9）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・1行 detail・3行以内の answer を記入し preview で確認（3本とも plan-preview.mp4 15.5秒、警告なし。確認フレームは `operations/metrics/note-nicchi/20261207/preview/`）。
  - `20261207-210341-20261206-1300-nicchi-kuromame-note`
  - `20261207-210350-20261206-1300-nicchi-nangan-note`
  - `20261207-210358-20261206-1900-nicchi-zoni-note`
- `20261206-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/8 03:00。
- 遅れの残り: 12/5 の選定（`20261205.json`、夜空122・日本標準時22・十二支14）は 12/7 05:05 に遅れて作成され、12/7 03:00 の生成に間に合わなかった。12/8 03:00 の既定（最新の 8 桁日付）は `20261206.json` になるため、12/8 03:00 の枠でどちらを優先するかを決める。
- `record_schedule_result`: occurrenceId 93501dc4-469c-498a-8b36-2d598c97c1c8（current/daily とも articles_selected 3、outcome success）

## 選定: 12/7 の note（2026-12-08 21:00）

- Publisher DB（読み取り専用）: `account='nicchi' and destination='note' and state='succeeded' and request_id like '20261207-%'` = **7件**。outcome_unknown 1件（ホットカーペット、ダッシュボードでは インプレッション7・pv3・スキ1）は照合に載らないため対象外。12/7 は 13:00 枠の8本だけ（19:00 枠は 1日16本の上限に 12/7 04:20 公開分を含めたため出ていない）。
- 要素 `note.ダッシュボードの記事を読む` は1回目 step 9（`scroll_until: 公開日順`）で失敗（カーソルがページの外）。再実行は54ステップ成功したが、**大きなホイールスクロール（amount 15 と 3）が効かず、`2100-01〜14.png` がすべて同一画像**になった（md5 一致）。
- 代わりに一時要素（`operations/tmp-dashboard-pages.yaml`）で、`click: ダッシュボード` → `scroll_until: 公開日順` → **PageDown で1画面ずつ**送り、`operations/metrics/note-nicchi/20261208/page-01.png`〜`page-04.png` を撮って読んだ。page-01 に12/7の8本がすべて写り（上から9〜16行目）、page-02 の境目で 12/7 04:20 公開分（request_id は 20261206-1900）に切り替わることを確認した。
- 数字（2026/12/8 19:52 集計）: 寒天22(pv1)・かるた18(pv1)・羽子板17(pv1)・ノーベル11(pv3)・伊達巻10・ホットカーペット7（対象外）・爪5・栗きんとん3。
- 選定: `operations/shorts-selection/20261207.json`
  1位 寒天（22）／2位 かるた（18）／3位 羽子板（17）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:08）。英語 visual_prompt・2行以内の detail を記入し preview で確認（3本とも plan-preview.mp4 15.5秒、警告なし。確認フレームは `operations/metrics/note-nicchi/20261208/preview/`）。
  - `20261208-210839-20261207-1300-nicchi-kanten-note`
  - `20261208-210846-20261207-1300-nicchi-karuta-note`
  - `20261208-210852-20261207-1300-nicchi-hagoita-note`
- `20261207-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/9 03:00。
- 気づいたこと: 大きなホイール1回（amount 15）が効かない日がある。次に同じ症状が出たら、要素の修正（カーソルを一意な文字に置く・`scroll: down` の代わりに PageDown）を検討する。今回は `page-01〜04` で読めたので選定は止まっていない。
- `record_schedule_result`: occurrenceId 93f129dd-8f4d-48f4-8398-8694d8c83a4e（current/daily とも articles_selected 3、outcome success）

## 生成: 12/8 選定の3本（2026-12-10 03:00–03:40）

- 実行: `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000`（03:00:36 開始 → 03:39:39 完了、2342.5秒）。R10 は 03:00 に reserve_foundation、生成中は保持し、最後に release。
- 選定 `operations/shorts-selection/20261208.json`（2026-12-09 21:03 作成）の3本。21:00 に用意した plan（visual_prompt 記入済み）を引き継いで generate → render。
  1. 大祓（インプレッション21）— `20261209-210351-20261208-1300-nicchi-oharae-note` — 03:13 完成
  2. ぜんざい（14）— `20261209-210359-20261208-1300-nicchi-zenzai-note` — 03:26 完成
  3. 針供養（9）— `20261209-210407-20261208-1300-nicchi-harikuyo-note` — 03:39 完成
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac（音声48kHz ステレオ）。`upload.json` あり（未アップロード）。
- GPU: 開始前 空き11,211 MiB（used 1,077）→ 終了後 空き11,459 MiB（used 829）。9000MiB を下回らず `/free` 不要。release_mode は3本とも `reused_kept`、release の reason は `queue_unreadable`（ComfyUI 8189 の /queue を読めず）。動いているプロセスは止めていない（P31）。
- `20261208-ready.json` は status=ok（3本とも created）。公開・投稿はしていない。07:30 の投稿枠が ready から1本ずつ出す。
- `record_schedule_result`: current/daily とも videos_created 3、outcome success。

## 投稿: 12/8 選定の3本（2026-12-10 07:30–07:52）

- 07:30 に R10 を reserve して `python -X utf8 tools/upload_shorts_next.py` を1本ずつ実行し、最後に release。3本すべて公開できた。
- 1本目 大祓（`20261209-210351-...`）— 要素は step 31 の「公開」クリックが公開設定タブ（OCR が「公開」と読んだ）に当たり、公開範囲のラジオが選ばれないまま step 35 がラジオを押し、右下の「公開」ボタンは押されずに step 39 で結果不明（exit 1）。画面は「非公開として保存済み」のままだったので、開いているアップロード画面で右下の「公開」ボタンを切り抜き画像（`operations/tmp-publish-button.png`）で探して押し、07:40 公開 https://www.youtube.com/shorts/KNuLL3nYP4 。公開の確認窓（公開日 2026/12/10）と Studio のショート一覧で確認。
- 2本目 ぜんざい（`20261209-210359-...`）— 要素42ステップすべて成功、07:44 公開 https://www.youtube.com/shorts/BWROjviBXjY （oEmbed 200）。
- 3本目 針供養（`20261209-210407-...`）— step 26（子ども向け「いいえ」）の直前に前面が Roblox Studio に変わり WrongWindow で停止（公開前）。`python -X utf8 tools/run_youtube_upload.py "<run>" "elements/youtube/アップロードの続きを公開する/element.yaml"` で同じアップロードの続きから公開し、07:51 公開 https://www.youtube.com/shorts/n4KVQvHncF8 （公開ページの oEmbed で確認。RSS は遅れ）。
- 3本とも 子ども向け=いいえ、説明に「映像はAIで生成しています。」。`mark_youtube_uploaded.py` で upload.json に実URLと公開日時を記録（3本とも notUploaded: false）。
- Studio のコンテンツ > ショート一覧で3本とも「公開」2026/12/10（`operations/shorts-selection/studio-final-20261210.png`）。作業中のスクリーンショットは `publish-before/after/confirm/page-20261210.png`、ログは `upload-20261210-1〜3.log`・`upload-20261210-3b.log`・`publish-20261210-1.log`。
- わかったこと:
  - 同じ要素でも OCR の読み方で「公開」の occurrence が変わる（タブの「公開設定」が「公開」と読まれる日は occurrence 1 がタブになり、右下のボタンに届かない）。公開範囲のラジオと右下のボタンは文字で当てにせず、切り抜き画像（`image:`）で押すのが確か。今日の 3 本目と 2 本目は occurrence 2 がボタンに当たって成功したが、1 本目は外れた。
  - 大祓の oEmbed は公開後 13 分たっても HTTP 400 のままだった（Studio の一覧では「公開」・視聴回数あり）。公開の判定を oEmbed だけで決めず、Studio のコンテンツ一覧も見る。
  - `run_youtube_upload.py` は要素パスを第2引数に取れる。公開前に止まったアップロードは、同じ画面のまま「アップロードの続きを公開する」で続けられる（新規アップロードを始めない）。
- `record_schedule_result`: occurrenceId ab54e44c-0db2-4c2c-b50a-60c36236edf3（current/daily とも videos_uploaded 3、outcome success）。

## 選定: 12/9 の note（2026-12-10 21:00）

- Publisher DB（読み取り専用）: `account='nicchi' and destination='note' and state='succeeded' and request_id like '20261209-%'` = **8件**（すべて 13:00 枠。12/9 の 19:00 枠の note は出ていない）。
- 要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（1回で通った。step 9 の「公開日順」も5回スクロールで見つかった）。画像は `operations/metrics/note-nicchi/20261210/1.png`〜`14.png`、拡大は `read-3.png` / `read-4.png`。
  - 注意: `--input 画像1=operations/metrics/...` の相対パスは要素フォルダ基準に解決され、`elements/note/ダッシュボードの記事を読む/operations/...` に保存された。`operations/metrics/note-nicchi/20261210/` へ移して読んだ。次回は絶対パスで渡すのが確実。
- 表の先頭は12/10 13:00枠の8本（年越しそば7・干し柿3・冬の静電気-・霜柱-・雪の結晶1・年賀状-・冬至3・師走2）、その下に12/9公開の8本、さらに12/8の行が続くことを確かめた。
- 数字（2026/12/10 19:58 集計）: 鉛筆12・ラップ12・星座11・月の「海」9・圧力鍋8・5円玉6（スキ1）・アルミホイル2・電子レンジ2。null なし。
- 選定: `operations/shorts-selection/20261209.json`
  1位 ラップ（12）／2位 鉛筆のHB（12。同数・同pvは request_id の新しい順）／3位 星座（11）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・2行以内の detail・2行の answer を記入し preview で確認（3本とも plan-preview.mp4 15.5秒、警告なし。確認フレームは `operations/metrics/note-nicchi/20261210/preview/`）。
  - `20261210-210342-20261209-1300-nicchi-wrap-note`
  - `20261210-210351-20261209-1300-nicchi-enpitsu-note`
  - `20261210-210358-20261209-1300-nicchi-seiza-note`
- `20261209-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/11 03:00。
- `record_schedule_result`: occurrenceId 2ff0b365-3f9e-4eb6-bb16-904607dda4a7（current/daily とも articles_selected 3、outcome success）。


## 生成: 12/9 選定の3本（2026-12-11 03:00–03:40）

- 実行: `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000`（03:00:25 開始 → 03:40:16 完了、2391.3秒）。R10 は 03:00 に reserve_foundation、生成中は保持し、最後に release。
- 選定 `operations/shorts-selection/20261209.json`（2026-12-10 21:03 作成）の3本。21:00 に用意した plan（visual_prompt 記入済み）を引き継いで generate → render。3本とも1回で成功（エラー・再生成なし）。
  1. ラップ（インプレッション12）— `20261210-210342-20261209-1300-nicchi-wrap-note` — 03:13 完成
  2. 鉛筆のHB（12）— `20261210-210351-20261209-1300-nicchi-enpitsu-note` — 03:27 完成
  3. 星座（11）— `20261210-210358-20261209-1300-nicchi-seiza-note` — 03:40 完成
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac（音声48kHz ステレオ）。`upload.json` あり（未アップロード）。
- GPU: 開始前 空き9,719 MiB（used 2,569）→ 終了後 空き9,767 MiB（used 2,521）。クリップの合間に空き6,131 MiBまで下がったが6000MiBは割らず、事前の空きが9000MiB以上だったため `/free` は不要だった。release_mode は3本とも `reused_kept`、release の reason は `queue_unreadable`（ComfyUI 8189 の /queue を読めず）。動いているプロセスは止めていない（P31）。
- `20261209-ready.json` は status=ok（3本とも created）。公開・投稿はしていない。07:30 の投稿枠が ready から出す。
- `record_schedule_result`: occurrenceId 6fd6b394-195f-488b-a343-6eb52bdb3b87（current/daily とも videos_created 3、outcome success）。

## 投稿: 12/9 選定の3本（2026-12-11 07:30–07:44）

- 07:30 に R10 を reserve し、`python -X utf8 tools/upload_shorts_next.py` を1本ずつ実行、最後に release。3本すべて公開できた。
- 1回目の 1 本目は step 2 の wait「作成」が NOT_FOUND で停止。Studio のタブは題名だけ出て本文が白いままだった（45秒待っても描かれず）。アップロードは始まっておらず RSS にも新規が無いことを確かめ、復旧用の一時要素（`operations/shorts-selection/tmp-youtube-reload.yaml`）で URL を開き直したら「作成」が見えた。同じ1本目を再実行して成功（公開前の停止なので再送可、P18）。タブを作り直すのが白画面の復旧に効く。
- 1本目 ラップ（`20261210-210342-20261209-1300-nicchi-wrap-note`）— 07:36 公開 https://www.youtube.com/shorts/AwXJB31-sJs
- 2本目 鉛筆のHB（`20261210-210351-...`）— 07:40 公開 https://www.youtube.com/shorts/5Eef6qlY1qI
- 3本目 星座（`20261210-210358-...`）— 07:44 公開 https://www.youtube.com/shorts/IHM9NFzNwh0
- 3本とも要素42ステップ成功（子ども向け=いいえ、説明に「映像はAIで生成しています。」）。`upload_shorts_next.py` が mark_youtube_uploaded.py まで実行し、`upload.json` は3本とも notUploaded:false・publishedUrl / publishedAt 記録済み。
- 公開の確認: oEmbed は3本とも HTTP 200（題名・作者 にっち）。Studio のコンテンツ > ショート一覧で3本とも「公開」2026/12/11（`operations/shorts-selection/studio-shorts-20261211.png`、視聴回数 ラップ116・鉛筆50・星座0）。RSS は 07:48 時点でまだ出ていない（遅れ。P50 / P63）。
- ログ: `operations/shorts-selection/upload-20261211-1.log`（白画面で停止）、`-1b.log`（1本目成功）、`-2.log`、`-3.log`。復旧の確認画面は `diag-20261211-1.png` と `scan-20261211-1.json`。
- `record_schedule_result`: occurrenceId 597a5f39-4339-4c8d-ab0d-96f28b11b169（current/daily とも videos_uploaded 3、outcome success）

## 選定: 12/10 の note（2026-12-11 21:00）

- Publisher DB（読み取り専用、`tools/list_note_pubs.py --date 2026-12-10 --all-states`）: `20261210-%` の note は16件、すべて succeeded（13:00枠8・19:00枠8、outcome_unknown なし）。
- 要素 `note.ダッシュボードの記事を読む` は54ステップすべて成功（1回で通った。step 8 の「アクセス状況」クリックは multiple で飛ばされたが、step 9 の「公開日順」は4回スクロールで見つかり、スクロールは効いた）。画像は `operations/metrics/note-nicchi/20261211/1.png`〜`14.png`。
- 表の先頭は12/11 13:00枠の8本（満潮2・里芋6・りんご-・フローリング-・給料日-・冷凍庫4・電子レンジ4・IH1）、その下に12/10の16本。20行で切れた後「もっとみる」の続き（画像11）に後ろ4本（雪の結晶・年賀状・冬至・師走）が出た。12/11 19:00枠の8本は19:55集計の時点で記事表に出ていなかった。
- 数字（2026/12/11 19:55 集計）: 流れ星12・年越しそば11・師走8（pv3・スキ1）・餅8・さつまいも7（スキ1）・大寒7・干し柿7・じゃがいも6・冬の満月6・月のうさぎ6・冬至3・月の満ち欠け2・霜柱1・雪の結晶1・冬の静電気0（pv1）・年賀状0（pv1）。「-」は note の 0 表示として 0 にした（null なし）。
- 選定: `operations/shorts-selection/20261210.json`
  1位 流れ星（12）／2位 年越しそば（11）／3位 師走（8。同数の餅8は pv 3>1 で師走）。
- plan 3本を `openceo-publisher/shorts/runs/` に作成（21:03）。英語 visual_prompt・2行以内の detail を記入。初回の line-02 detail が3行になり3本とも「detail が2行を超えます」の警告が出たため、19文字×2行に収まる長さへ短縮し、preview で警告なしを確認（確認フレームは `operations/metrics/note-nicchi/20261211/preview/`）。
  - `20261211-210336-20261210-1900-nicchi-ryusei-note`
  - `20261211-210345-20261210-1300-nicchi-toshikoshi-note`
  - `20261211-210352-20261210-1300-nicchi-shiwasu-note`
- `20261210-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/12 03:00。
- `record_schedule_result`: occurrenceId 22bbfb6a-062c-4b5f-94da-dc5bd3d27ec8（current/daily とも articles_selected 3、outcome success）。

## 生成: 12/10 選定の3本（2026-12-12 03:00–03:40）

- 実行: `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000`（03:00:25 開始 → 03:40:39 完了、2414.1秒）。R10 は 03:00 に reserve_foundation、生成中は保持し、最後に release。
- 選定 `operations/shorts-selection/20261210.json`（2026-12-11 21:03 作成）の3本。21:00 に用意した plan（visual_prompt 記入済み）を引き継いで generate → render。3本とも1回で成功（エラー・再生成なし）。
  1. 流れ星（インプレッション12）— `20261211-210336-20261210-1900-nicchi-ryusei-note` — 03:13 完成（799.2秒）
  2. 年越しそば（11）— `20261211-210345-20261210-1300-nicchi-toshikoshi-note` — 03:27 完成（803.8秒）
  3. 師走（8）— `20261211-210352-20261210-1300-nicchi-shiwasu-note` — 03:40 完成（808.4秒）
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac。`upload.json` あり（未アップロード）。
- GPU: 開始前 空き9,449 MiB（used 2,839）→ 終了後 空き9,903 MiB（used 2,385）。開始前から9000MiB以上だったため `/free` は不要。release_mode は3本とも `reused_kept`、release の reason は `queue_unreadable`（ComfyUI 8189 の /queue を読めず）。動いているプロセスは止めていない（P31）。
- `20261210-ready.json` は status=ok（3本とも created）。公開・投稿はしていない。07:30 の投稿枠が ready から出す。
- `record_schedule_result`: occurrenceId 70bf7f40-350b-4959-b480-4eb50836b3d7（current/daily とも videos_created 3、outcome success）。

## 投稿: 12/10 選定の3本（2026-12-12 07:30–07:36）

- 07:30 の枠で R10 を reserve_foundation → `python -X utf8 tools/upload_shorts_next.py` を1本ずつ3回実行（3回とも1回で成功）→ release_foundation（07:40）。ログは `operations/shorts-selection/upload-20261212-1〜3.log`。
  1. 流れ星は、なぜ光る？ 星が落ちてくるわけではない — 07:31:35 公開 https://www.youtube.com/shorts/CwxUs9TsyKQ （run `20261211-210336-20261210-1900-nicchi-ryusei-note`、RSS でも確認）
  2. 年越しそばは、なぜ大晦日？ 昔からの習慣、では足りない — 07:33:12 公開 https://www.youtube.com/shorts/ESosOyuzGtc （`20261211-210345-20261210-1300-nicchi-toshikoshi-note`）
  3. 師走は、なぜ忙しい月？ 僧が走るから、では決まらない — 07:36:36 公開 https://www.youtube.com/shorts/vpUdSsie7lI （`20261211-210352-20261210-1300-nicchi-shiwasu-note`、RSS に3分以内に出ず公開ページの oEmbed で確認 = P50）
- 3本とも要素42ステップ成功（題名・説明は upload.json のまま、子ども向け=いいえ、公開設定=公開、説明に「映像はAIで生成しています。」）。`mark_youtube_uploaded.py` まで自動で走り、3本とも `upload.json` は notUploaded:false・publishedUrl / publishedAt 記録済み。
- 公開の確認: oEmbed は3本とも HTTP 200（題名・作者 にっち）。Studio のコンテンツ > ショート一覧で3本とも「公開」2026/12/12（`operations/shorts-selection/studio-shorts-20261212.png`、視聴回数 流れ星86・年越しそば73・師走1）。RSS は 07:40 時点でまだ出ていない（遅れ。P50 / P63）。
- 気づき: Studio 一覧と oEmbed の題名は末尾が「#shortstory」と表示される（12/9 以降の全本で同じ。upload.json は「#Shorts」のまま。YouTube 側の表示で、こちらの記録は変わらない）。
- `record_schedule_result`: occurrenceId 505f8ef1-75fb-4d0a-bc02-c616ea3dfc7b（current/daily とも videos_uploaded 3、outcome success）。

## 選定: 12/11 の note（2026-12-13 03:03–03:18、12/12 21:00 の枠が遅れて実行）

- 12/12 21:00 の枠は R10 をヒカリが使用中でダッシュボードを読めず、occurrence は outcome=none / reason=foundation_busy で記録済み。12/13 03:00 の生成枠の中で遅れて選定した。
- Publisher DB（読み取り専用）で `20261211-%` の note は16件、すべて succeeded（13:00枠8・19:00枠8）。
- 要素 `note.ダッシュボードの記事を読む` は step 9「公開日順」が NOT_FOUND（12/8・12/9 と同じ）。PageDown の一時要素（`operations/tmp-dashboard-shots-20261212.yaml`・`tmp-dashboard-up-20261212.yaml`）で撮影。画像は `operations/metrics/note-nicchi/20261212/1〜14.png` と `up-1〜4.png`（1936×1048）。もっとみる後の残り12本は PageUp で戻って読んだ。
- 数字（2026/12/13 01:32 集計）: 冷蔵庫20（pv2・スキ1）・皆既月食13・干し椎茸11・二十四節気10・わさび10・里芋10・電子レンジ8・唐辛子7・ヨーグルト7・冷凍庫6・納豆6・りんごの蜜6・IH3・満潮2・フローリング1・給料日0（「-」は note の 0 表示として 0 にした。null なし）。
- 選定: `operations/shorts-selection/20261211.json`
  1位 冷蔵庫（20）／2位 皆既月食（13）／3位 干し椎茸（11）。
- plan 3本を 03:05 に作成し、英語 visual_prompt・2行以内の detail を記入、preview 3本とも 15.5秒・警告なし。
  - `20261213-030522-20261211-1900-nicchi-reizouko-note`
  - `20261213-030530-20261211-1900-nicchi-gesshoku-note`
  - `20261213-030539-20261211-1900-nicchi-hoshi-shiitake-note`
- `record_schedule_result`: 21:00 の occurrence は既に none で閉じていたため articles_selected は付けられない。生成の記録にまとめた。

## 生成: 12/11 選定の3本（2026-12-13 03:06–04:08）

- 1回目: `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000`（03:06:43 開始 → 03:48:47、status=partial）。
  - 冷蔵庫 — 03:07:51 に `CUDA error: resource already mapped` で失敗（clip-01、69.8秒、クリップなし）
  - 皆既月食 — 03:27 完成（1196.5秒）
  - 干し椎茸 — 03:48 完成（1240.8秒）
- 2回目: 同じ selection で再実行（03:49 開始 → 04:08:43、status=ok）。既存2本は existing、冷蔵庫だけ generate → 1197.6秒で完成。
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac（ffprobe で確認）。`upload.json` あり（未アップロード）。
- GPU: 1回目開始 空き8,821 MiB（used 3,467）→ 終了 9,254 MiB（used 3,034）。9000MiB 未満だったため `/free` を試したが `queue_unreadable` で降ろせず、再測して 6,000MiB 以上なので続行（release_mode `reused_kept`）。2回目は開始・終了とも 9,254 MiB。動いているプロセスは止めていない（P31）。
- `20261211-ready.json` は status=ok（3本 created / existing）。公開・投稿はしていない。07:30 の投稿枠が3本出す。
- `record_schedule_result`: occurrenceId cbf1d245-5eff-4cb6-b7df-82ce7eeb4745（current/daily とも videos_created 3、outcome success）。

## 投稿: 12/11 選定の3本（2026-12-13 07:30–07:37）

- 07:30 の枠で R10 を reserve_foundation → `python -X utf8 tools/upload_shorts_next.py` を1本ずつ3回実行 → release_foundation（07:50頃）。ログは `operations/shorts-selection/upload-20261213-1〜3.log`。
  1. 冷蔵庫は、なぜ冷える？ 冷たいものを入れているわけではない — 07:31:27 公開 https://www.youtube.com/shorts/EAoiJWbM_CU （run `20261213-030522-20261211-1900-nicchi-reizouko-note`、要素42ステップ成功）
  2. 皆既月食の月は、なぜ赤い？ 地球の影に入っているのに見える — 07:32:38 公開 https://www.youtube.com/shorts/VhJmXD3P2w8 （`20261213-030530-20261211-1900-nicchi-gesshoku-note`、RSS に3分以内に出ず公開ページの oEmbed で確認 = P50）
  3. 干し椎茸は、なぜ干すと旨い？ 乾いて濃くなるだけではない — 07:36:50 公開 https://www.youtube.com/shorts/qZQRhzpa6v0 （`20261213-030539-20261211-1900-nicchi-hoshi-shiitake-note`）
- 3本目は step 35 の「公開」クリック後、step 36 の「公開の知らせの窓」が出ずに要素が止まった（結果不明）。再送せず、Studio のショート一覧で3本とも「公開」2026/12/13 を確認（`operations/shorts-selection/studio-shorts-20261213.png`、視聴回数 冷蔵庫146・皆既月食122・干し椎茸3）。干し椎茸は一覧の題名から詳細ページ（/video/qZQRhzpa6v0/edit）を開いて動画 ID を読み、oEmbed 200・題名一致を確かめてから `mark_youtube_uploaded.py` で記録した（P50 / P59 / P63）。
- 3本とも題名・説明は upload.json のまま（子ども向け=いいえ、公開、説明末尾に「映像はAIで生成しています。」）。oEmbed は3本とも HTTP 200、作者 にっち。
- 気づき: チャンネルのハンドルは @nicchi-f2s ではなく **@にっち-f2s**（oEmbed の author_url で確認）。`youtube.com/@nicchi-f2s/shorts` は「このページは利用できません」になる。投稿先は Studio のチャンネル ID で決めているので影響なし。
- `record_schedule_result`: occurrenceId 9dbc54bd-6cd0-4465-9165-54e2736c3f9c（current/daily とも videos_uploaded 3、outcome success）。

## 生成 0本（選定なし・期限超過）: 2026-12-14 03:00枠（12:01 発火）

- 12/14 03:00 の生成枠は OpenCEO の 11:59 再起動を受け、**12:01 JST に遅れて発火**（03:00–05:00 の窓外）。
- R10 は reserve_foundation → granted、最後まで保持。
- `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` → exit 2、`[selection_stale]`「選定が古すぎます（2026-12-13T03:05:19+09:00、33.0 時間前）: 20261211.json」。道具の18時間ガードで生成0本。
- 12/13 21:00 の選定枠は実行されておらず、20261212/20261213 の選定ファイルは無い。最新は 20261211.json のみで、その3本（冷蔵庫・皆既月食・干し椎茸）は 12/13 07:31〜07:36 に公開済み。作り直す対象ではない。
- 仮に新しい選定があっても 12:01 は 05:00 期限を過ぎており、deadline ガードで全て skipped になる（昼間に GPU 生成はしない）。
- ready.json / handoff.json の新規は無し。未投稿動画なし。GPU は空き 11,255 MiB（used 830）、ComfyUI(127.0.0.1:8189) 未起動（HTTP 000）、release_mode=not_used。動いているプロセスは止めていない（P31）。
- `record_schedule_result`: occurrenceId a4579f3c-31c6-4e2c-bb99-884ad94dc0bb（current/daily とも videos_created 0、outcome=none、reason=selection_stale、state=no_fresh_selection）。
- Mind Atlas: node-agent-1afc77d8-a0a5-450c-95e0-5bc23ce90aff（needs_review）。次は今夜 12/14 21:00 の選定枠 → 12/15 03:00 生成 → 07:30 投稿。

## 選定: 12/13 の note 16本（2026-12-14 12:04–12:25、12/14 21:00 枠を前倒し）

- OpenCEO の 11:59 再起動で 21:00 選定枠の回が 12:01 に発火し、r10 待ちで止まっていた。r10 が空いた 12:04 に実行した。
- Publisher DB（読み取り専用）で `20261213-%` の note は16件、すべて succeeded（13:00枠8・19:00枠8）。12/14 の note はまだ 0 本だったので、ダッシュボードの表の先頭16行がそのまま12/13分だった（もっとみる不要）。
- 12/12 分の選定は作らない（生成は 12/15 03:00 で、18時間ガードに掛かって使えないため）。
- 要素 `note.ダッシュボードの記事を読む` の step 8 を修正した。原因は「アクセス状況」クリックが、ブラウザのタブ題名・左ナビ・見出しの3か所に当たって multiple になり飛ばされ、カーソルがページの外（タブ帯）にあってホイールが効かなかったこと。本文の一意な見出し「直近1ヶ月のまとめ」クリックに変えたら `scroll_until` が4回で通り、14枚撮れた（12/8 以降の step 9 NOT_FOUND の原因はこれ）。
- `--input 画像N=...` は相対パスだと要素フォルダ基準に解決される（12/10 の注意と同じ）。今回は `operations/metrics/note-nicchi/20261214/` に移して揃えた。次回は絶対パスで渡す。
- 画像: `operations/metrics/note-nicchi/20261214/1〜14.png`（1936×1048、2026/12/14 11:48 集計）。数字は画像1・2・6と、同じ画面の別撮り3枚（`.tmp-dash-a/b/c.png`）の計4回で突き合わせて一致。
- 数字（2026/12/14 11:48 集計）: 田作り12・狛犬10・紙垂8（pv3・スキ1）・月8・数の子8・干支7・北極星7・レンコン7・七福神6・伊達巻5・たくあん5・終い天神5・かまぼこ4・年神様4（スキ1）・西高東低3・初雪0（pv1。「-」は note の 0 表示として 0 にした）。
- 選定: `operations/shorts-selection/20261213.json`（observation は `observation-20261213.json`、created_at 2026-12-14T12:10:52+09:00）
  1位 田作り（12）／2位 狛犬（10）／3位 紙垂（8。同数8が3本あり、pv3 で抜けた）。
- plan 3本を 12:11〜12:15 に作成し、英語 visual_prompt・2行以内の detail・3行以内の answer を記入、preview 3本とも 15.5秒・警告なし。確認フレームは `operations/metrics/note-nicchi/20261214/preview/{tazukuri,komainu,shide}-{2,7,12}.png`。
  - `20261214-121127-20261213-1900-nicchi-tazukuri-note`
  - `20261214-121136-20261213-1900-nicchi-komainu-note`
  - `20261214-121143-20261213-1300-nicchi-shide-note`
- `20261213-ready.json` は status=ok（3本とも planned）。公開・投稿はしていない。次の生成は 12/15 03:00。
- 12:25 時点の `record_schedule_result` は「実行中の定期予定が無い」で付けられなかった（12:01 発火の回は終了済みの扱い。12/13 03:05 の選定と同じ）。記録は日誌・Mind Atlas・仕事状態に残した。
- 21:00 の発火（本番の 12/14 21:00 選定枠）で `record_schedule_result` を記録: occurrenceId 79485990-a980-4917-a52c-e56cf7532590（current/daily とも articles_selected 3、outcome success、reason=selected_top3、state=selection_ready）。選定は 12:10 のまま読み直していない。
- 今夜 12/14 21:00 の枠へ: 20261213.json は 12:10 作成で 12/15 03:00 に対して18時間以内。読み直さず、この選定と plan 3本をそのまま使う。読み直す場合は plan+preview をやり切ってから 20261213.json を差し替える（空の visual_prompt のまま差し替えると 03:00 が needs_prompts で止まる）。
- Mind Atlas: node-agent-a0bb3a16-5113-4e78-b5c5-263d60a9658d（needs_review）。

## 投稿 0本（未投稿動画なし）: 2026-12-14 07:30枠（12:15 発火）

- OpenCEO の 11:59 再起動のあと 12:15 JST に発火した 07:30 の投稿枠。投稿できる動画が無いため、出さずに止めた。
- `openceo-publisher/shorts/runs` を全走査し、`upload.json` が `notUploaded: true` かつ `final.mp4` のある run は 0 件。fallback の古い未投稿も無し。
- 最新の `20261213-ready.json` は `plan_only: true`（田作り・狛犬・紙垂の plan+preview のみ、final.mp4 なし）。生成は 12/15 03:00 の枠。
- `20261211-ready.json` の3本（冷蔵庫・皆既月食・干し椎茸）は 12/13 07:31〜07:36 に公開済み（`upload.json` の `notUploaded: false` / `publishedAt` で確認）。
- R10 は使っていない（投稿するものが無く、PC・ブラウザを動かす必要が無かった）。GPU・投稿先アカウントには触れていない。
- `record_schedule_result`: occurrenceId 9203f999-5449-4bc8-9ee8-589c5d8434d8（current/daily とも videos_uploaded 0、outcome=none、reason/state=no_unuploaded_video）。
- 次: 今夜 12/14 21:00 の選定枠は読み直さず 20261213 選定と plan 3本を使う → 12/15 03:00 生成 → 07:30 に3本投稿。

## 生成 0本（選定が古い・期限超過）: 2026-12-15 03:00枠（06:49 発火）

- 12/15 03:00（JST）の生成枠は **06:49 JST に遅れて発火**（`lastAt` 2026-12-14T21:49:38Z）。PC の起動は 03:29:59。03:00–05:00 の窓の外。
- R10 は `reserve_foundation` → granted、最後まで保持。
- `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000` → exit 2、`[selection_stale]`「選定が古すぎます（2026-12-14T12:10:52+09:00、18.7 時間前）: operations/shorts-selection/20261213.json」。18時間ガードで生成0本。
- 最新選定は 20261213.json（12/14 12:10 に 12/14 21:00 枠を前倒しして作成）。12/14 21:00 の本番発火は選定を読み直さず実績のみ記録したため 20261214.json は無い。06:49 時点で 18.7 時間前となり 18 時間を超え、さらに 05:00 期限も超過（仮に新しくても deadline ガードで全 skipped。昼間に GPU 生成はしない）。
- 12/14 12:11 に用意済みの plan 3本（田作り・狛犬・紙垂）はそのまま。`20261213-ready.json` は `plan_only: true` のまま、final.mp4 なし。新しい ready.json / handoff.json は作られていない。未投稿動画なし。
- GPU: used 1,994 / total 12,288 / free **10,091 MiB**（06:49）。ComfyUI(127.0.0.1:8189) は未起動（接続拒否）。release_mode=`not_used`。動いているプロセスは止めていない（P31）。
- `record_schedule_result`: occurrenceId bf2ea64e-ae05-41be-9a66-f808ec6575c6（current/daily とも videos_created 0、outcome=none、reason=selection_stale、state=no_fresh_selection）。
- Mind Atlas: node-agent-7cd1feb1-40b3-4c84-91dd-9b62777166f9（needs_review）。次は 12/15 07:30 投稿枠（未投稿0本で投稿なしの見込み）→ 12/15 21:00 選定 → 12/16 03:00 生成。

## 投稿 0本（未投稿動画なし）: 2026-12-15 07:30枠

- 07:30 JST の投稿枠。投稿できる動画が無いため、出さずに止めた。
- `openceo-publisher/shorts/runs` を全走査: `upload.json` が `notUploaded: true` かつ `final.mp4` のある run は 0 件。`python -X utf8 tools/upload_shorts_next.py --dry-run` も「投稿する未投稿の Shorts はありません」。
- 最新の `20261213-ready.json` は `plan_only: true`（田作り・狛犬・紙垂の plan+preview のみ、final.mp4 なし）。本日 03:00 の生成枠は selection_stale（06:49 発火）で生成0本のため、新しい動画は無い。
- `20261211-ready.json` の3本（冷蔵庫・皆既月食・干し椎茸）は 12/13 07:31〜07:36 に公開済み（`upload.json` の `notUploaded: false` / `publishedAt` で確認）。
- R10 は使っていない（投稿するものが無く、PC・ブラウザを動かす必要が無かった）。GPU・投稿先アカウントには触れていない。
- `record_schedule_result`: occurrenceId 12c08513-0719-45db-ba5c-bca912d3ee8d（current/daily とも videos_uploaded 0、outcome=none、reason/state=no_unuploaded_video）。
- 次: 今夜 12/15 21:00 の選定枠（12/14 の note 16本）→ 12/16 03:00 生成 → 07:30 投稿。

## 選定: 12/14 の note 16本（2026-12-15 21:00）

- 21:00 JST の選定枠。Publisher DB（読み取り専用、`tools/list_note_pubs.py --date 2026-12-14 --all-states`）で `20261214-%` の note は16件、すべて succeeded（13:00枠8・19:00枠8、outcome_unknown なし）。
- R10 は reserve_foundation → granted（21:00）。P70 のアイドル確認（3秒おき2回で 1129→1132 秒）のあと、要素 `note.ダッシュボードの記事を読む` を1回で実行し、54ステップすべて成功（21:01〜21:05）。画像は `operations/metrics/note-nicchi/20261215/1.png`〜`14.png`（1936×1048、2026/12/15 19:54 集計）。実行後すぐ release_foundation。
- `--input 画像N=...` は絶対パスで渡した。一覧の先頭8行は12/15公開分、その下の12行（獅子舞〜新聞の休刊日）が20行の切れ目までに、残り4本（大納会・クリスマスローズ・トナカイの角・クリスマスは「ミサ」）が「もっとみる」の続き（画像11・12）に出た。12/14 の16本すべてのインプレッションが読めた（null なし）。
- 数字（2026/12/15 19:54 集計）: 獅子舞29（pv2・スキ2）・昆布20（pv2・スキ2）・「年の瀬」20（pv3・スキ1）・煮しめ19（pv2・スキ1）・二年参り17（pv2）・恵方巻15・海老14・破魔矢13・新聞の休刊日10・のし袋9・クリスマスは「ミサ」6（スキ1）・豆まき4（スキ1）・若水4・クリスマスローズ4・大納会3・トナカイの角1。画像4・5・11・12と拡大画像 `.tmp-read-1215-4/5/11/12.png` の計2回で突き合わせて一致。スキ欄の「-」は 0 にした。
- 選定: `operations/shorts-selection/20261214.json`（observation は `observation-20261214.json`、created_at 2026-12-15T21:03:15+09:00）
  1. 獅子舞は、なぜ正月に舞う？ 獅子は日本の動物ではない — 29 `20261214-1900-nicchi-shishimai-note`
  2. 「年の瀬」の「瀬」は、なぜ？ 川の速い流れを、年の暮れに重ねた — 20（pv3） `20261214-1300-nicchi-toshinose-note`
  3. 昆布は、なぜ正月に食べる？ 「よろこぶ」だけでは足りない — 20（pv2） `20261214-1900-nicchi-kombu-note`
- plan 3本を 21:03 に作成し、英語 visual_prompt・2行以内の detail・3行以内の answer を記入、preview 3本とも 15.5秒・警告なし。確認フレームは `operations/metrics/note-nicchi/20261215/preview/{shishimai,toshinose,kombu}-{2,7,12}.png`。
  - `20261215-210322-20261214-1900-nicchi-shishimai-note`
  - `20261215-210332-20261214-1300-nicchi-toshinose-note`
  - `20261215-210340-20261214-1900-nicchi-kombu-note`
- `20261214-ready.json` は status=ok（3本とも planned・release_mode=not_used）。公開・投稿はしていない。次の生成は 12/16 03:00。

## 生成: 12/14 選定の3本（2026-12-16 03:01–03:38）

- 実行: `python -X utf8 tools/run_shorts_selection.py --deadline 05:00 --min-free-mib 6000`（03:01:05 開始 → 03:38:52 完了、2267.0秒、exit 0、status=ok、ログ `operations/shorts-selection/generate-20261216.log`）。R10 は 03:00 に reserve_foundation（granted）、生成中は保持し、終了後に release。
- 選定 `operations/shorts-selection/20261214.json`（2026-12-15 21:03 作成、18時間以内で有効）の3本。21:00 に用意した plan（visual_prompt 記入済み）を引き継いで generate → render。3本とも1回で成功（エラー・再生成なし）。
  1. 獅子舞は、なぜ正月に舞う？ 獅子は日本の動物ではない（インプレッション29）— `20261215-210322-20261214-1900-nicchi-shishimai-note` — 03:13 完成（752.1秒、final.mp4 3,985,034 bytes）
  2. 「年の瀬」の「瀬」は、なぜ？ 川の速い流れを、年の暮れに重ねた（20）— `20261215-210332-20261214-1300-nicchi-toshinose-note` — 03:26 完成（754.1秒、12,385,447 bytes）
  3. 昆布は、なぜ正月に食べる？ 「よろこぶ」だけでは足りない（20）— `20261215-210340-20261214-1900-nicchi-kombu-note` — 03:38 完成（757.5秒、2,489,513 bytes）
- 3本とも final.mp4 は 1080×1920・30fps・15.5秒・h264+aac（音声48kHz ステレオ、final.probe.json で確認）。`upload.json` あり（notUploaded: true、未アップロード）。各 run の handoff.json は status=created。
- GPU: 開始前 空き11,135 MiB（used 1,153 / total 12,288）→ 終了後 空き11,435 MiB（used 853。03:38:55 の再測定も free 11,232）。3本の手前の測定は 11,135 / 11,440 / 11,382 MiB で、いずれも 9,000MiB 以上だったため `/free` は不要。release_mode は3本とも `reused_kept`、release は launched=false・freed=false・reason=queue_unreadable（ComfyUI 127.0.0.1:8189 は /queue 応答なし・未起動）。動いているプロセスは止めていない（P31）。
- `20261214-ready.json` は status=ok・plan_only=false（3本とも created）。公開・投稿はしていない。07:30 の投稿枠が3本出す。
- `record_schedule_result`: occurrenceId 3c9fd8af-5622-4663-b0be-a8ff933f8c1d（current/daily とも videos_created 3、outcome success、reason=three_shorts_created、state=ready_for_upload）。
- Mind Atlas: node-agent-75735a4a-ba1f-4642-bf0b-70466feb774b（needs_review）。

## 投稿: 12/14 選定の3本（2026-12-16 07:30–07:40）

- 07:30 の枠で R10 を reserve_foundation（granted）→ 各本の前に P70 のアイドル確認（1本目 1967→1970、2本目 71→74、3本目 193→196）→ `python -X utf8 tools/upload_shorts_next.py` を1本ずつ3回実行（3回とも exit 0・要素42ステップ成功）→ Studio ショート一覧の画像を撮って release_foundation。ログは `operations/shorts-selection/upload-20261216-1〜3.log`、`studio-shorts-20261216.log` / `studio-shorts-20261216.png`。
  1. 獅子舞は、なぜ正月に舞う？ 獅子は日本の動物ではない — 2026-12-16 07:32:30 公開 https://www.youtube.com/shorts/rGmup5sMQo （run `20261215-210322-20261214-1900-nicchi-shishimai-note`、チャンネル RSS で確認）
  2. 「年の瀬」の「瀬」は、なぜ？ 川の速い流れを、年の暮れに重ねた — 2026-12-16 07:34:42 公開 https://www.youtube.com/shorts/CRIR9Xit920 （`20261215-210332-20261214-1300-nicchi-toshinose-note`、RSS に3分以内に出ず公開ページの oEmbed・isUnlisted=false で確認 = P50）
  3. 昆布は、なぜ正月に食べる？ 「よろこぶ」だけでは足りない — 2026-12-16 07:38:56 公開 https://www.youtube.com/shorts/3gbMgKd8sV8 （`20261215-210340-20261214-1900-nicchi-kombu-note`、P50 で公開ページ確認）
- 3本とも題名・説明は upload.json のまま（子ども向け=いいえ、公開、説明末尾に「映像はAIで生成しています。」）。oEmbed は3本とも HTTP 200・題名一致（#Shorts は #shortstory 表示、既知の正規化どおり）・作者 にっち、公開ページは isUnlisted=false。Studio のショート一覧（`studio-shorts-20261216.png`、1936×1048、07:42）で3本とも「公開」2026/12/16 を確認（P63）。RSS は 07:43 時点でも12/13の3本のまま（今日の3本は未反映、P50）。
- `upload_shorts_next.py` が3本とも mark_youtube_uploaded.py まで実行し、`upload.json` は3本とも notUploaded:false・publishedUrl / publishedAt 記録済み。実行後の `--dry-run` は「投稿する未投稿の Shorts はありません」。
- `record_schedule_result`: occurrenceId a865771a-717b-43ff-a046-f2c15261b649（current/daily とも videos_uploaded 3、outcome success、reason=three_shorts_uploaded、state=uploaded_public）。
- 次: 今夜 12/16 21:00 の選定枠（12/15 の note 16本）→ 12/17 03:00 生成 → 12/17 07:30 投稿。

## 投稿: 12/17 07:30 枠（10:01 に発火）— 0本

- `python -X utf8 tools/upload_shorts_next.py --dry-run` は「投稿する未投稿の Shorts はありません」（exit 0）。見た ready は `20261215-ready.json`（plan_only=true、赤鼻のトナカイ・厄年・還暦の3本とも planned、final.mp4 なし）。
- 12/17 03:00 の生成枠は 05:01 に始まり締切 05:00 を過ぎたため生成0本だった。R10 は使っていない（reserve なし）。
- `record_schedule_result`: occurrenceId ddb849c4-62f3-4d55-9aa3-72aef3433adc（current/daily とも videos_uploaded 0、outcome none、reason=no_unuploaded_video、state=nothing_to_upload）。
- AI開示の欄（ヒナへの返事）は、投稿がなかったので今回は見ていない。次に実際に出す回で見る。

## 声つきの通しの試し（2026-12-17、公開なし）

- 記事は 12/15 選定1位の赤鼻のトナカイ。置き場所は `runs/hina-shorts-trial/`（投稿の枠が拾わない所）。
- 06:43〜06:58: `run_shorts_selection.py` で 映像3本 → 声 → 合成まで1回で通った（status=ok）。約15分。
- 聞き取りで「あかはな」が「赤罠」になった。違いが 4% で合格になっていたので、
  音が1つでも違えば不合格に変えた。「、」の有無や長音（おう/おー）の違いは数えない。
- 10:32: 文を直し、同じ映像で声と合成をやり直した。3行とも違い 0、1回目で合格、37秒。
  final.mp4 は 1080×1920・15.5秒・-14.3 LUFS。説明文に「映像とナレーションはAIで生成しています。」。
- GPU は前後とも空き 11,114 MiB。公開・アップロードはしていない。
