# YouTube を公式の API で出す

画面の操作（R10）の代わりに、YouTube Data API で動画を1本送る方法。
入口と記録はいままでと同じで、**送る部分だけ**が変わる。既定は R10 のまま。

| 何 | どこ |
|---|---|
| どちらで送るかの設定 | `tools/youtube_upload.json` の `backend`（`r10` か `api`） |
| 送る部品 | `tools/youtube_api.py` |
| 入口（変わらない） | `tools/upload_shorts_next.py` → `tools/run_youtube_upload.py` |
| 社長の1回のログイン | `tools/youtube-api-login.cmd`（中身は `tools/setup_youtube_api.py`） |
| テスト（にせの YouTube だけ） | `tests/test_youtube_api.py` |

API で送るあいだ、PC の画面は使わない。R10 の順番を取る必要もない。

## 公式で確かめたこと（2026-12-17）

- 1日の枠は `videos.insert` 100本と、そのほか合わせて 10,000。1本送るのに使うのは数回分。
  [枠の表](https://developers.google.com/youtube/v3/determine_quota_cost)
- 読んだページに料金の記載は無い。ただし「API を有効にする」の手順には
  「If prompted, enable billing」とある。**支払いの登録を求められたら、そこで止めて社長に聞く。**
  [手順](https://developers.google.com/identity/protocols/oauth2/native-app)
- 審査前のプロジェクトから送った動画も公開にできる。
  [videos](https://developers.google.com/youtube/v3/docs/videos)
- 同意画面の種類 **個人（Personal）** は、作った本人の Google アカウントだけが使える。審査、
  未確認アプリの警告、7日の期限切れの対象外。**あとから変えられない。**
  外部（External）のテスト中は、許可が7日で切れる。
  [対象の管理](https://support.google.com/cloud/answer/15549945)
- クライアントの秘密は、作ったときに1回だけ見られる。半年使わないクライアントは自動で消える。
  [クライアントの管理](https://support.google.com/cloud/answer/15549257)
- 許可の鍵も、半年使わないと切れる。[OAuth 2.0](https://developers.google.com/identity/protocols/oauth2)

まだ確かめていないこと:

- にっち がブランドアカウントのとき、「個人」で許可できるか（公式に書かれていない）。
  できなければ、別のプロジェクトを「外部」で作り、本番環境にする。未確認アプリの警告が出る。
- 本物の YouTube での動き。テストは、公式の説明どおりに返事をする、にせの YouTube だけ。
- コンソールの画面の文字（社長のログインが要るため、開いていない）。

## 社長が1回だけすること

**にっち のチャンネルを持つ Google アカウント**で開いた Chrome で行う。

1. <https://console.cloud.google.com/projectcreate> でプロジェクトを作る。名前は `nicchi-youtube`。
2. <https://console.cloud.google.com/apis/library/youtube.googleapis.com> で、そのプロジェクトを選び「有効にする」。
3. <https://console.cloud.google.com/auth/overview> で「開始」。アプリ名は `nicchi-youtube`、
   メールは自分のもの、対象は **個人（Personal）**。
4. <https://console.cloud.google.com/auth/clients> で「クライアントを作成」→ 種類は
   **デスクトップ アプリ** → 作成 → **JSON をダウンロード**（あとからは取れない）。
5. `C:\Users\satof\sato\r10\tools\youtube-api-login.cmd` をダブルクリックする。Google の画面で
   にっち を選び、2つの許可を両方ともつける。黒い画面に「登録できました」と出れば終わり。
   ダウンロードした JSON はごみ箱へ。

許可は「動画を送る」と「チャンネルを読む」の2つだけ。消す・書き換える許可は取らない。
動画は送らない。許可されたのが にっち でなければ、何も保存せずに止まる。

鍵は `openceo-publisher/operations/provider-secrets/OPENCEO_PROVIDER_YOUTUBE_NICCHI.dpapi`。
Publisher のほかの鍵と同じ置き場と形で、この PC のこの Windows ユーザーだけが読める。git には入らない。

## 最初の1本（シオリ、07:30 の枠）

鍵がそろった次の 07:30 に、その日の1本を API で出す。追加の1本は出さない。

1. `python -X utf8 tools/setup_youtube_api.py --check` — 「鍵は使えます」と出る。
2. `python -X utf8 tools/upload_shorts_next.py --dry-run` — 選ばれた run のパスを控える。
3. `python -X utf8 tools/run_youtube_upload.py "<run>" --backend api --check` — 公開範囲 public、
   子ども向け いいえ、AI の開示 あり、を見る。ここまでは何も送らない。
4. `tools/youtube_upload.json` の `backend` を `api` に変える。
5. `python -X utf8 tools/upload_shorts_next.py` を1回だけ走らせる。
6. Studio でその動画を見る: 「公開」になっている、子ども向けではない、AI の開示が付いている、
   同じ題名が2つない。`upload.json` が `notUploaded: false` になっている。

1〜3 で止まったら、その日は `r10` のまま、いつもどおりに出す。
5 で止まったら、下の表のとおりにする。**その動画を R10 で出し直さない。**

## 終了コードと、止まったとき

`run_youtube_upload.py` の終了コードは R10 と同じ意味。0 は公開を確かめた。3 は同じ題名が
すでにある。それ以外は、公開を確かめられていない。

送った進み具合は、run のフォルダの `youtube-upload.json` に残る。

| 画面の言葉 | 起きていること | すること |
|---|---|---|
| 続きから送ります | 途中で切れた | 同じコマンドをもう一度。同じアップロードの続きになる |
| 結果不明 | 最後まで送ったかもしれない | 同じコマンドは確認だけをする。送り直さない。見つからなければ Studio を見る |
| 受け付けませんでした | 動画は送っていない | 理由を読む。`quotaExceeded` なら日本時間の夕方（太平洋時間の0時）に枠が戻る |
| 断りました | 動画はできていない | 理由を直して、もう一度 |
| 失敗・拒否にしています | YouTube が受け取ったあとで止めた | Studio で理由を見る。送り直さない |
| ログインし直してください | 鍵が切れた | 社長に `youtube-api-login.cmd` をお願いする |

API で送りかけた動画は、設定を `r10` に戻しても R10 では出ない（二重投稿を防ぐ）。
Studio で「無い」と確かめたときだけ、`youtube-upload.json` の名前を変えると出し直せる。

## 中身の決め方

- 題名・説明・タグ・AI の開示は `upload.json` のとおり。決まっていなければ送らない。
- `madeForKids` は `nicchi_short.py` が `null`（未定）で作る。そのときは設定の `when_undecided`
  の「いいえ」を使う。R10 が毎回選んでいるのと同じ。
- `privacyWhenUploaded` は下書きの既定（`private`）と公開後の記録の欄なので、**使わない**（R10 も同じ）。
  この入口は「公開」専用。run ごとに `privacyStatus` を書いて公開以外にしたものは、送らずに止まる。
- 説明とは別に、AI の開示とタグが付く。R10 の画面では、どちらも付けられなかった。
- 公開の確認は `videos.list` で行う。AI の開示だけは `videos.list` が返さないので、送ったときの
  返事で見る。
