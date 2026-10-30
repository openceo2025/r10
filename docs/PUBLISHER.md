# Publisher → R10 投稿実行プロトコル（R10 側の実装）

## 会話の本人決定（D-085、ローカル実装）

[OWNER_RECEIPT.md](OWNER_RECEIPT.md) の起動時pinを指定した場合だけ、
`openceo-ed25519-v1`署名を検証する。鍵digestと1レビューの指紋を別々に照合し、
本文・宛先・件数・既存記事・期限・安定IDを結び付ける。このモードでは従来の
`none`も拒否する。社員のAPIや環境変数から自己登録できる経路はない。
信頼登録・実稼働反映・実機readinessは未実施。以下の`none`の説明は従来の通常起動用。

## 既存 note 下書きの引継ぎ（2026-10-28 追加）

`execution.mode: publish_existing_draft` と `content.existing_draft` を同時に指定する。
既存の `execute_now` はこれまでの新規作成用。参照を黙って無視して新規作成しない。

```json
"existing_draft": {
  "note_key": "n5a679c2af292",
  "edit_url": "https://editor.note.com/notes/n5a679c2af292/edit/",
  "title_marker": "マンホ-ルの蓋は",
  "body_marker": "雨上がりの道"
}
```

`expected_handle` は必須。記事キー・編集 URL・目印はすべて
`content_fingerprint` に含み、別記事・別本文への差し替えを拒否する。

停止した窓の `window_title` / `current_url` は承認後にも変わる実行状態のため、
Publisher の依頼には入れない。`runs/note-resume-manifest.json`（`r10.note_resume.v1`）に
記事キーごとの状態・編集URL・照合用本文の SHA-256 と保存する。実行直前にこの3つを照合し、
stopped なら `resume` が必須。manifest が欠ける・食い違う場合は新しいタブを開かずに停止する。
再開するのは、`resume.current_url` がその記事の編集 URL のときだけ。その窓が開いていて
アドレスが違えば停止し、窓がもう無ければ登録プロファイルにタブを1つ開く。
`resume.current_url` がアカウント設定など編集 URL 以外なら再開せず、saved と同じく
登録プロファイルにタブを1つ開く（2026-10-30 job-0cae0abaa180: 設定ページで止まった窓が
別のページのまま残り、再開に入って wrong_window で止まった）。
公開して記事の URL まで確かめたら、その記事の state を `published` にして `resume` を消す。
published の記事は、もう一度依頼が来ても再開も公開もしない。

単一の実行要素で、窓の監視を維持したまま次を順に行う。

1. 登録プロファイルまたは停止した同じタブで、設定 URL と note ID を照合。
2. 同じタブの正確な公開 URL で、明示的なページ未検出表示を2回読み、題名がないことを確認。
3. 編集 URL・題名・承認済み Markdown から導いた本文を照合。本文の貼り直しや新規記事作成はしない。
4. 公開設定 URL を記事キーまで照合し、「投稿する」は一度だけ押す。
5. 公開通知、登録 ID 配下の公開ページ、題名、元の記事キーまで確認してタブを閉じる。

新経路は **実機未検証** のため `elements/note/保存済みの下書きを公開する` を
`下書き` に保っている。模擬テストだけで `使える` に変えない。
`GET capabilities` の `platforms.note.existing_draft.supported` が false なら、
Publisher は投稿台帳への記録や POST をする前に停止する。
R10 も未検証時は `manual_required` を返し、従来の新規作成へ回避しない。

引継ぎ提案の準備は `tools/prepare_note_handoff.py`。明示した旧記事ディレクトリだけを読み、
公開済みを除外し、題名・本文・照合用本文・URL・目印・証拠ファイルの SHA を対応付ける。
元の進捗・記事は変更せず、登録・承認・公開も行わない。出典の取得日は実際の確認記録から渡す。
停止済みなのに再開先がない記事、本文不一致（new-year-card を含む）は提案から除外する。

旧承認の証拠は参考資料であり、Sites 本文 OK を偽って付けない。
正式登録は Publisher の handoff 経路を使い、公開は会社の `publisher_publish` のみ。

---

OpenCEO Publisher が投稿の中身・投稿先・アカウント・実行時刻を確定し、人が
Publisher で最終承認したあとで、R10 に「いま投稿して」と頼むための受け口。
**R10 は実行担当**で、中身を作らない・直さない・訳さない・投稿先を推し量らない。

実装: `src/r10/publisher/`（protocol / store / server / executor）。決めた理由は
[DECISIONS.md](DECISIONS.md) の D-064。

---

## 1. つなぎ方

| | |
|---|---|
| 場所 | `http://127.0.0.1:18765/api/v1/publisher/`（番号は環境変数 `R10_PUBLISHER_PORT` で変えられる） |
| 開いている間 | **R10 の管理画面が開いている間だけ**。閉じていれば接続できない（投稿は何も起きていない） |
| 切る | 環境変数 `R10_PUBLISHER=off` |
| 認証 | **なし**（利用者の判断: Publisher と R10 は同じ PC で動く）。代わりに下の守り |

### 守り（署名の代わり）

署名のない受け口でいちばん狙われやすいのは、**ブラウザで開いたページが
127.0.0.1 に投稿を頼む**道。Publisher に手間をかけずにそれを塞ぐ。

* 127.0.0.1 にだけ結びつける（外の PC からは届かない）
* `Host` が `127.0.0.1` / `localhost`（とその番号）以外なら **403 `host_refused`**（DNS rebinding）
* `Origin` ヘッダーの付いた要求は **403 `browser_origin_refused`**
* POST は `Content-Type: application/json` だけ（それ以外は 415）。ブラウザは
  この形を送る前に必ず OPTIONS で確かめるが、R10 は答えない（405、CORS なし）

**Publisher 側がすること**: `Content-Type: application/json` を付け、`Origin` を
付けない（普通の HTTP クライアントは付けない）。

---

## 2. 道

### `GET /api/v1/publisher/capabilities`

対応しているサービス・操作・必要な入力・メディアの扱い・登録済みアカウントを
返す。**未対応のサービスを対応済みとは書かない**。

```json
{
  "protocol_version": "1",
  "platforms": {
    "x": {
      "supported": true,
      "operations": ["post_text"],
      "required": ["destination.account_ref", "content.text",
                   "execution.content_fingerprint", "execution.package_fingerprint",
                   "execution.approved_at"],
      "media": {"supported": false, "status": "manual_required", "reason": "x の手順（elements/x/画像つきで投稿する）は、まだ実機で確かめていません（…）", "screen_verified": false, "max_items": 1, "roles": ["attachment"], "mime_types": ["image/jpeg", "image/png"], "max_bytes": 5242880, "fields": ["asset_id", "…"]},
      "limits": {"text_weighted_length": 280, "long_post_option": "platform_options.x_long_post"},
      "accounts": [{"account_ref": "x-openceo", "handle": "openceo2025", "status": "registered"}],
      "auth": {"method": "chrome_profile", "note": "R10 は資格情報を持たない。…"}
    },
    "youtube": {"supported": false, "status": "manual_required", "reason": "…", "accounts": []},
    "tiktok":  {"supported": false, "status": "manual_required", "reason": "…", "accounts": []},
    "note":    {"supported": false, "status": "manual_required",
                "reason": "note の手順（elements/note/公開する）は、まだ実機で確かめていません（…）。…",
                "accounts": [{"account_ref": "note-nicchi", "handle": "nicchi", "status": "registered"}]}
  },
  "execution": {"async": true, "runs_when": "R10 の管理画面が開いていて、ほかの実行・依頼・録画が無いとき（画面を占有するので 1 件ずつ）"},
  "states": ["accepted", "validating", "publishing", "succeeded", "failed", "manual_required", "outcome_unknown"]
}
```

note は、手順（`elements/note/公開する`）が**「使える」になってから** `supported: true`
になる。そのときの形（下書きの間は上のとおり `manual_required` と理由だけ）:

```json
"note": {
  "supported": true,
  "operations": ["publish_article"],
  "required": ["destination.account_ref", "content.title", "content.text",
               "execution.content_fingerprint", "execution.package_fingerprint",
               "execution.approved_at"],
  "text_format": {"format": "markdown", "supports": ["# / ## 大見出し", "### 小見出し", "…"]},
  "media": {"supported": false, "status": "manual_required", "roles": ["header"], "…": "X と同じ形（D-086）"},
  "paid":  {"supported": false, "option": "platform_options.note_price", "reason": "…"},
  "tags":  {"supported": false},
  "result": {"public_url": "https://note.com/{note ID}/n/{記事の鍵}", "provider_post_id": "記事の鍵"},
  "accounts": [{"account_ref": "note-nicchi", "handle": "nicchi", "status": "registered"}],
  "auth": {"method": "chrome_profile", "note": "…"}
}
```

### `POST /api/v1/publisher/publications`

即時実行の依頼。**確かめてから受け付け、実行は非同期**。

| 返事 | いつ |
|---|---|
| **202** `accepted` | 受け付けた。R10 が空いたら走らせる |
| **200** （記録そのもの） | 同じ `request_id` の再送で中身も同じ。**もう一度は走らせない** |
| **200** `manual_required` | 形は正しいが、R10 にそのサービスの手順が無い（YouTube / TikTok）か、手順が「下書き」（note。2026-10-17 に実機で公開まで通して「使える」にした。下書きに戻せばまたこうなる） |
| **400** | 形の誤り（`invalid_json` `unsupported_protocol_version` `invalid_request_id` `missing_*` `invalid_*` `unsupported_mode` `unsupported_platform` `missing_text` `missing_title` `invalid_note_price`） |
| **409** `request_id_conflict` | 同じ `request_id` で中身の違う依頼が届いた |
| **413 / 415** | 大きすぎる（256KB まで）／ JSON でない |
| **422** | 実行前に断った（下表）。**投稿は何もしていない** |

422 の `error.code`:

| code | 意味 |
|---|---|
| `unknown_account_ref` | `account_ref` が R10 に登録されていない（**完全一致**。@ID や名前から推し量らない） |
| `account_platform_mismatch` | その ref は別のサービスのアカウント |
| `handle_mismatch` | `expected_handle` が、登録した接続先の @ID と違う |
| `content_fingerprint_mismatch` | 受け取った中身から計算した指紋が `content_fingerprint` と違う（承認された中身ではない） |
| `approval_in_future` | `approved_at` が未来 |
| `approval_unverifiable` | `approval_proof.scheme` が `none` 以外（合意した検証方式が無い） |
| `media_unsupported` | 画像が 2 枚以上・PNG/JPEG 以外・役目（`role`）がサービスと合わない・保存済みの下書きの公開に画像が付いている。**画像を落として本文だけを投稿しない**（D-086） |
| `media_rights_unconfirmed` | `media.rights_confirmed` が `true` でない |
| `media_too_large` | 画像が 5MB を超える |
| `media_missing` / `media_changed` | `media.path` のファイルが読めない／大きさ・sha256・先頭の形が依頼と違う（承認のあとで差し替わった） |
| `text_too_long` | X の重み付き文字数が 280 を超える（`platform_options.x_long_post: true` で外せる） |
| `unsupported_field` | X に `title` / `description` が付いている。note に `tags`（空でない）・`description`・Markdown 以外の `format`・知らない `platform_options.note_*` が付いている |
| `paid_unsupported` | note で `platform_options.note_price` が 1 以上（有料はまだ扱わない。**無料で出すこともしない**） |
| `title_unverifiable` | note の題名に、画面の文字で確かめられる字が無い（絵文字・URL だけ）。公開のあと記事のページで題名を見て確かめるため |

note の本文に画像（`![…](…)`）があるときも `media_unsupported`。

#### 画像 1 枚（D-086）

X は投稿に付ける 1 枚（`role: attachment`）、note は新しい記事の見出し画像 1 枚
（`role: header`）だけを受け付ける。中身は依頼に入れず、同じ PC のファイルを指す。
項目は次の 8 つちょうど（ほかの項目があれば `invalid_media`）。`media` も指紋に入る（§4）。

```json
"media": [{"asset_id": "20261029-openceo-mind-atlas.x.image", "filename": "x-card.png",
           "mime_type": "image/png", "size_bytes": 706695, "sha256": "<64 桁の小文字>",
           "rights_confirmed": true, "role": "attachment",
           "path": "C:\\Users\\…\\images\\x-card.png"}]
```

R10 は受け付けたときと走らせる直前に、ファイルの大きさ・sha256・先頭の形を確かめ、
走らせる直前に `%LOCALAPPDATA%10\publisher\media\` へ写して、手順にはその写しを
渡す。画像のある依頼だけ `programs/X/画像つきで投稿する` ／
`programs/note/見出し画像つきで公開する` を走らせ、画像の無い依頼は今までどおり。
どちらも「使える」になるまでは `manual_required`。最初の 1 回は管理画面を
`python studio.py --image-canary` で開いたときだけ走る。`capabilities` の
`media` は `{"supported", "status": "ready" | "image_canary" | "manual_required",
"reason", "screen_verified", "max_items": 1, "roles", "mime_types", "max_bytes", "fields"}`。

#### note の依頼

X と同じ形で、`content` に題名と本文（Markdown）を入れる。指紋の取り方も同じ（§4）。

```json
{
  "protocol_version": "1",
  "request_id": "note-0001",
  "destination": {"platform": "note", "account_ref": "note-nicchi", "expected_handle": "nicchi"},
  "execution": {"mode": "execute_now", "approved_at": "2026-10-17T03:20:00Z",
                "scheduled_for": null, "package_fingerprint": "…",
                "content_fingerprint": "sha256:…"},
  "content": {"locale": "ja", "title": "記事の題名", "text": "## 見出し\n\n本文…",
              "format": "markdown", "tags": [], "visibility": "public",
              "platform_options": {"note_price": 0}},
  "media": [],
  "approval_proof": {"scheme": "none"}
}
```

| 項目 | |
|---|---|
| `content.title` | 要る。そのまま題名欄に貼る |
| `content.text` | 要る。Markdown の小さな部分集合（[NOTE_PUBLISHING.md](NOTE_PUBLISHING.md)）。書式付きで貼る |
| `content.format` | 省くか `markdown` |
| `platform_options.note_price` | 省くか 0（無料）。1 以上は `paid_unsupported` |
| `content.tags` | 空。付いていれば断る |
| `media` | 空か、見出し画像 1 枚（上の「画像 1 枚」） |
| `expected_handle` | note ID（`https://note.com/{note ID}`） |

### `GET /api/v1/publisher/publications/{request_id}`

状態を返す（無ければ 404 `unknown_request_id`）。**本文・資格情報は入らない**。

```json
{
  "request_id": "pub-0001",
  "job_id": "job-3f2a…",
  "status": "succeeded",
  "destination": {"platform": "x", "account_ref": "x-openceo", "verified_handle": "openceo2025"},
  "content_fingerprint": "sha256:…",
  "provider_post_id": null,
  "public_url": null,
  "completed_at": "2026-09-27T03:20:11Z",
  "error": null
}
```

note が公開できたとき（X ではいまも null）:

```json
{
  "request_id": "note-0001",
  "status": "succeeded",
  "destination": {"platform": "note", "account_ref": "note-nicchi", "verified_handle": "nicchi"},
  "provider_post_id": "n1a2b3c4d5e6f",
  "public_url": "https://note.com/nicchi/n/n1a2b3c4d5e6f",
  "…": "…"
}
```

Publisher は、この `public_url` を本文に入れた X の依頼を**新しい request_id で**
送る（告知）。R10 は二つを結び付けない。

---

## 3. 状態

| 状態 | 意味 |
|---|---|
| `accepted` | 受け付けた。まだ走らせていない |
| `validating` | 走らせる直前にもう一度確かめている（アカウントの登録・手順の有無） |
| `publishing` | 画面を操作している |
| `succeeded` | **投稿が載ったのを R10 が見た**。X: 投稿欄が閉じ、そのアカウントのページに @ID・時刻「いま」・本文の書き出しのそろった投稿があった。note: アドレス欄の URL が登録した ID の下の記事（`https://note.com/{ID}/n/{鍵}`）になり、そのページに題名の書き出しが出た（その URL を `public_url` で返す）。それ以外で成功とは言わない |
| `failed` | **何も送っていない**。`error.retryable` が true なら、同じ内容を**新しい request_id** で頼み直してよい |
| `manual_required` | R10 では実行しない。人が投稿する |
| `outcome_unknown` | 送ったかもしれない。**自動で投稿し直さない**。人が X の画面で確かめる |

`outcome_unknown` になるのは:

* 取り返しのつかない一手（X では Ctrl+Enter、note では「投稿する」）**のあと**で止まった（投稿欄が閉じない、自分のページで今回の投稿を確かめられない、記事の URL・題名を確かめられない、など）。一手を打ちかけたかは、**手を出し始めた手順の記録**（`RunResult.begun`）で見る。止まった手順の理由には左右されない。2026-10-30 までは、止まった場所の名前（プログラムの中の呼び名「公開する」）を実行要素の `name:`（`note.公開する`）と比べていて一致せず、「投稿する」のあとの時間切れを retryable な `failed` と記録した
* note で、手順は最後まで通ったのに、返ってきた URL が登録した ID の下の記事の形でなかった（`published_url_unverified`）
* 実行中に人が止めた
* 実行中に R10 が落ちた（次に管理画面を開いたとき、`publishing` のままの依頼をこれにする）

`failed` の `error.code` の例: `account_not_verified`（画面の @ID が違った）、
`content_not_verified`（投稿欄の中身が本文と違った）、`wrong_window`（窓を
取り違えかけた。retryable）、`not_found` / `timeout`（投稿欄が出なかった。retryable）。

---

## 4. 指紋（content_fingerprint）

Publisher と R10 が**同じ形**から計算しないと一致しない。形はこれだけ:

```
content_fingerprint = "sha256:" + hex( SHA-256( UTF-8( JSON({"content": content, "media": media}) ) ) )
  JSON はキーを並べ替え（sort_keys）、区切りは "," と ":"（空白なし）、
  ASCII に逃がさない（ensure_ascii=False）
```

Python なら:

```python
json.dumps({"content": content, "media": media}, ensure_ascii=False,
           sort_keys=True, separators=(",", ":")).encode("utf-8")
```

`content` と `media` は**依頼に入れて送るものそのまま**（null のキーも含む）。
メディアの `sha256` も指紋に入るので、ファイルがすり替われば一致しない。
`sha256:` を付けない 16 進だけでも受け付ける。

確かめ方: `python -m r10.cli publisher fingerprint 依頼.json`

---

## 5. 冪等

* `request_id` が冪等キー。英数字と `. _ : -` の 1〜128 文字
* 同じ `request_id` で**依頼全体の指紋**（上の正規形の SHA-256）が同じなら、
  最初の記録をそのまま返す（走らせ直さない）
* 違えば 409 `request_id_conflict`
* **再送は同じ依頼でなければならない**。`approved_at` などをその場で作り直して
  送ると、別の依頼として 409 になる

---

## 6. 実行

* 管理画面が 1 件ずつ走らせる（画面を占有するので同時には走らない）。人の依頼の
  途中・録画の最中は待つ
* X は `programs/X/投稿する`（人が声で頼むときと同じプログラム）を、
  `アカウント = account_ref`、`本文 = content.text` で走らせる。違いは
  **人への確認（confirm:）を省く**（人は Publisher で最終承認している）ことだけ
* 本文は `logs/r10.log`・`runs/…/log.txt`・`run.json`・その日の記録のどれにも
  書かず、`<本文 N 文字>` に伏せる。依頼の記録（`%LOCALAPPDATA%\r10\publisher\`）
  にも、走らせ終えたら本文を消す（指紋と文字数だけ残る）
* 画面の記録（`runs/…/` のスクリーンショット）には投稿欄が写る。これはあとで
  人が確かめるための証拠として残す

X の手順が確かめること（`elements/x/投稿する`、[X_POSTING.md](X_POSTING.md)）:

1. 登録したプロファイルの Chrome に**新しいタブ**で投稿画面を開き、その窓だけを掴む
2. 画面左下の **@ID** が登録どおりか（違えば `account_not_verified`）
3. 投稿欄を空にしてから本文を貼り、**欄の中身が本文と 1 文字も違わないか**
   （違えば `content_not_verified`。前の名残のメンションなど）
4. Ctrl+Enter → 投稿欄が閉じるのを待ち、同じタブでそのアカウントのページ
   （`https://x.com/{@ID}`）を開いて、**@ID・時刻が「いま」・本文の書き出し**の
   そろった投稿を見つけたら `succeeded`（「送信しました」の知らせは数秒で消えて
   見逃すので使わない）。見つからなければ `outcome_unknown`
5. 開いたタブだけを閉じる

note は `programs/note/公開する` を、`アカウント = account_ref`、`題名 = content.title`、
`本文 = content.text`（Markdown）で走らせる。**手順が「使える」でなければ走らせない**
（受け付けの時点で `manual_required`。走らせる直前にももう一度見る）。手順が確かめる
こと（`elements/note/公開する`、[NOTE_PUBLISHING.md](NOTE_PUBLISHING.md)）:

1. 登録したプロファイルの Chrome に新しいタブで**設定のページ**を開き、出ている
   note ID が登録どおりか（違えば `account_not_verified`）
2. 同じタブで新しい記事を開き、題名を貼って**欄の中身が題名と完全一致**か
3. 本文を書式付きで貼り、**欄の中身が本文と 1 文字も違わないか**（空行・行頭の
   箇条書きの印だけそろえて比べる。違えば `content_not_verified`）
4. 下書き保存 → 公開に進む → 「投稿する」
5. 公開の知らせの窓（「記事をシェアしてみましょう」）を待つ。note は投稿しても公開設定の
   画面（`editor.note.com/notes/{鍵}/publish/`）に残るので、そのアドレスの鍵から
   `https://note.com/{ID}/n/{鍵}` を作って開き、題名が出ていて、まだその URL に
   いれば `succeeded`（URL を返す）。確かめられなければ `outcome_unknown`
6. 開いたタブだけを閉じる

本文は X と同じく伏せる。note では、貼って照合する形（書式を落とした文字）も伏せる。

---

## 7. 依頼元の契約との違い（Publisher 側で直してほしいところ）

| 契約 | R10 の実装 | 理由 |
|---|---|---|
| 5. 認証されたリクエストだけを受理 | **認証なし**。127.0.0.1 限定＋ブラウザからの要求を断る | 利用者の判断（同じ PC で動くので簡単に） |
| 6. 承認を検証できなければ投稿しない | `approval_proof` は `scheme: "none"` か省略だけ。承認の確かめは **content_fingerprint の再計算・approved_at・package_fingerprint の有無** | 署名方式を合意していない。確かめられない証明を確かめたことにはしない |
| 10. 公式 API の無いサービスは UI 操作で投稿しない | **R10 の画面操作を正式な連携とする**（下の文案） | 利用者の判断。R10 はそのための道具 |
| メディアはアセットアップロードで事前転送 | **未実装**。X・note でメディアが付いていれば断る | 添付の手順を確かめるまで入れない |
| `provider_post_id` / `public_url` | **X はいまは null**。note は記事の鍵と URL を返す | X は画面から確実に取れる方法をまだ確かめていない。note は記事の URL を読んで、そのページを見て確かめる |

### ルール 10 の差し替え文案

> 10. 非公開 API、スクレイピングした Cookie、ログイン回避、画面に見えない
> 隠し操作は使用しない。ただし **R10 による画面操作**は正式な連携方法とする。
> R10 は、R10 に事前登録されたアカウントの Chrome プロファイル（人がログイン
> 済み）を、人と同じ見える操作で使う。R10 は資格情報を保持しない。投稿の前に
> 画面上のアカウント表示（@ID）と投稿欄の中身を照合し、一致しなければ投稿
> しない。R10 に手順（プログラム）の無いサービスは `manual_required` とする。

### ルール 5 の差し替え文案

> 5. Publisher と R10 は同じ PC で動く。R10 の受け口は 127.0.0.1 にのみ結びつけ、
> ブラウザ由来の要求（`Origin` ヘッダー付き・`Host` が 127.0.0.1 / localhost 以外・
> `application/json` 以外）を拒否する。署名は用いない。

---

## 8. 試し方

```bash
python -m pytest tests/test_publisher.py tests/test_note_publishing.py -q   # 実サービスには通信しない
python -m r10.cli publisher status                # 最近の依頼
python -m r10.cli publisher fingerprint 依頼.json   # 指紋の確かめ
python -m r10.cli accounts                        # 登録してあるアカウント
```
