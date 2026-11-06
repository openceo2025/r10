"""新しいスキルの作り方を 3 つ持ち、**どれで作るかを判定器に選ばせる**。

人が「これも自動化して」と言ったとき、作り方は 1 つではない。

``記録``    r10 が横で見ていて、人の操作をそのまま手順にする
``ChatGPT`` 指示書を渡して、返ってきた YAML を貼る（いまの主な道）
``SLM``     手元のモデルに下書きを書かせる（短いものだけ）

3 つとも残すのは、得意な場面が違うから。押す場所が絵でしか言えないものは
記録が速い。分岐や条件の要るものは ChatGPT が強い。「この画面のこのボタンを
押すだけ」なら手元のモデルで足りる。**どれが向いているかを毎回人に考えさせる
より、判定器に選ばせて人が首を振るほうが速い**（docs/DECISIONS.md D-047）。

最後に決めるのは人。判定器が選ぶのは「おすすめ」であって、命令ではない。
"""

from __future__ import annotations

from dataclasses import dataclass

RECORD, CHATGPT, SLM = "記録", "ChatGPT", "SLM"


@dataclass(frozen=True)
class Route:
    name: str
    line: str  # 判定器に見せる 1 行
    hint: str  # 人に見せる説明


ROUTES = (
    Route(RECORD,
          "R10 が横で見て、人がやってみせた操作をそのまま手順にする",
          "画面を見ながら一度やってみせてください。押した場所と打った文字を"
          "そのまま手順にします。**押す場所が言葉で言いにくいとき**に向いています"),
    Route(CHATGPT,
          "ChatGPT に指示書を渡し、返ってきた element.yaml を貼る",
          "「ChatGPT への指示書をコピー」を押して貼り、返事を貼り戻します。"
          "**条件分岐や表の読み取りが要るとき**はこれがいちばん確実です"),
    Route(SLM,
          "手元の小さなモデルに下書きを書かせる（短いものだけ）",
          "ネットに出しません。**押すだけ・打つだけの短い手順**なら、"
          "その場で下書きができます"),
)

ROUTE_BY_NAME = {route.name: route for route in ROUTES}


def pick(judge, want: str, *, context=None, images=(), audio=()):
    """どの作り方にするかを選ばせる。返すのは :class:`r10.judge.Decision`。

    ``want`` が空なら声だけで聞く（人が打っていない書き起こしは渡さない、D-055）。
    """
    asked = (f"「{want}」を自動化したい。どの作り方がよいですか" if want else
             "利用者は、自動化したいことを声で話しました。音声をよく聞いてください。"
             "どの作り方がよいですか")
    return judge.choose(
        asked,
        [route.line for route in ROUTES],
        context=context, images=images, audio=audio, kind="作り方を選ぶ")


def route_of(decision) -> Route | None:
    if decision.ask or decision.index < 0:
        return None
    return ROUTES[decision.index]


# ---------------------------------------------------------------------------
# 手元のモデルに下書きを書かせる
# ---------------------------------------------------------------------------

# 判定器に渡す文法の要約。**長い指示書（docs/CHATGPT_SKILL.md）は 8k の
# 文脈に入らない**ので、書ける形だけを短く出す。ここに載っていない動詞は
# 書かせない——知らない書き方を出されても、検算で落ちるだけ時間が惜しい。
GRAMMAR = """element.yaml の書き方（これ以外は使わないこと）

name: 〈英数字とドット〉
title: 〈日本語の題〉
inputs:  {対象日: {type: date, default: "${today}"}}
outputs: {状態: }
options: {ocr: windows}
steps:
  - say: 〈この 1 手を日本語で〉
    〈動詞〉: 〈引数〉

使える動詞:
  launch: "アプリ名"                     アプリを起動する
  window: {app: "アプリ名", title: "題"}  その窓を前面に出す
  click: "画面の文字"                    文字を押す
  click_near: {text: "見出し", side: right}  見出しの隣を押す
  click_cell: {in_row: {text: "9/5", column: "日付"}, column: "状態"}
  image: "部品名"                        撮ってある絵を押す
  type: "打つ文字"                       打つ
  paste: "貼る文字"                      貼る
  paste_image: "画像のパス"               画像を貼る（note の本文など）
  close_tab:                              タブを閉じる（「離れる」の確認が出たら押す）
  choose_file: "画像のパス"               ファイル選択の窓で、そのファイルを選ぶ
  shot: "確認.png"                        いまの画面を PNG に残す（目で確かめる）
  key: "ctrl+t"                          キーを押す
  wait: "出るまで待つ文字"
  wait_gone: "消えるまで待つ文字"
  scroll: {direction: down}
  scroll_until: "見つかるまでスクロールする文字"
  read: {名前: {in_row: {text: "9/5", column: "日付"}, column: "状態",
                expect: [未処理, 本確]}}
  read: {名前: {text: "画面の文字", expect: [あ, い]}}
  verify: {名前: "本確"}                 read した値を確かめる
  confirm: "人に確認してもらう文"
  judge: {名前: {question: "決めたいこと", choices: ["案1", "案2"]}}
  point: "「保存」ボタン"                 判定器に場所を探させて押す（最後の手段）
  browser: {account: "${input.アカウント}", url: "https://…"}   登録したアカウントの Chrome で開く
  copy: 入力欄の中身                     欄の中身を全部コピーして読む（verify で照合する）
  clear_field: 投稿欄                    欄を全部消し、コピーして空になったか確かめる（貼る前に）
  stop_if_visible: ["案内の文字"]          その文字が見えたら何も押さずに止まる
  verify_account: "${read.アカウント.handle}"   画面の @ID でアカウントを照合する
  verify_posted: {text: "${input.本文}", handle: "${read.アカウント.handle}", url: "https://…"}
                                         投稿が載ったことを自分のページで確かめる
  paste: {markdown: "${input.本文}", as: 本文の文字}   本文を書式付きで貼る（note）
  copy: {name: 本文の中身, visible: true}    書式付きの欄を読む（空行・印をそろえる）
  verify_account: {handle: "${read.アカウント.handle}", area: anywhere, prefix: note.com/}
                                         note の ID（note.com/…）で照合する
  verify_article: {url: "https://note.com/${read.アカウント.handle}/n/", title: "${input.題名}", as: 記事のURL}
                                         公開された記事を URL とページの題名で確かめる
  verify_unpublished: {url: "${input.公開URL}", title: "${input.題名}"}
                                         既存記事の未公開表示を確かめる。一度でも公開済みなら止める
  sleep: 1                               なるべく使わない（wait を使う）

修飾子（動詞と同じ並びに書く）:
  say / timeout / retry / optional / in_section / until /
  when_visible / unless_visible / scrolls / window

決まり:
  ・outputs に書いた名前は、必ず read か judge で作ること
  ・値を返さない操作だけの実行要素（窓を出す・最大化する等）は outputs を書かない
    （無理に read を足さない。最後まで通れば成功）
  ・expect は画面に出る表記そのままを並べること
  ・画面に出ない場所を押すときは image: を使うこと（絵は人が撮る）
  ・迷ったら options.ocr は windows にすること
"""

DRAFT = """{grammar}
---
次の作業をする element.yaml を 1 つ書いてください。

  {want}

条件:
  ・YAML だけを出すこと。説明や ``` は書かないこと
  ・分からない場所は書かずに、その手順を confirm: で人に確認させること
  ・撮ってない絵を image: で指さないこと
"""


def draft(judge, want: str, *, context=None, images=(), audio=(),
          limit: int = 900) -> str:
    """手元のモデルに element.yaml の下書きを書かせる。

    **これはそのまま木に入らない。** 提案（:mod:`r10.agent.proposals`）に
    なって、人が承認したときだけ入る。``want`` が空なら声で聞く（D-055）。
    """
    from r10.studio.model import strip_fence

    want = want.strip() or "（利用者が声で話した作業です。音声をよく聞いてください）"
    got = judge.write(DRAFT.format(grammar=GRAMMAR, want=want),
                      context=context, images=images, audio=audio, limit=limit)
    return strip_fence((got or "").strip()).strip()
