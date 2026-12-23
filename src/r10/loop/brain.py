"""モデルとの話し方 — 次の一手を決める・声を起こす・場所を言わせる（D-072）。

以前の判定器（:mod:`r10.judge`）は「選ばせる、書かせない」だった（D-043）。
1 トークンの確率で比べるので速く、迷いが数字で出る。その代わり、木を数個
ずつに切って 1 階層ずつしか見せられなかった。

ここでは**書かせる**。ただし形は JSON に縛る（:data:`r10.loop.moves.SCHEMA`）。
渡すのはいまの画面・依頼・知識の木の全体・この依頼の流れ。モデルは全体を
見て、次の一手を 1 つだけ書く。

迷いの数字は「場所が合っているか」の確かめ（:mod:`r10.loop.pointer`）で
使う。そこは 2 択なので、以前のやり方（確率で比べる）がそのまま効く。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Sequence

from r10.judge.backend import Ask, JudgeGone, JudgeUnavailable
from r10.loop.moves import SCHEMA, Move
from r10.identity import CHARACTER_NAME

DECIDE = f"あなたは R10。名前は{CHARACTER_NAME}です。" + """この会社のパソコンを、隣にいる人と一緒に操作する AI 社員です。
1 枚目の画像が、いまの画面です。

［頼まれたこと］
{request}

［さっきまでの人との話］
{talk}

［覚えていること（この会社の仕事）］
{tree}

［人に教わった場所］（そこにあるものを押すときは、target にこの名前をそのまま書く）
{taught}

［この依頼でここまでにしたこと］
{history}

［次の一手の決め方］
- **まず、頼まれたことがいまの画面でもう済んでいるかを考える。済んでいれば、ほかに何もせず do は done**
  （例:「Codex を前に出して」なら、Codex の窓が前に出ていれば済んでいる。その窓の中をさらに押さない）
- いまの画面を見て、前の一手が効いたかを was に書く（まだ何もしていなければ「はじめの一手」）
- think に、いまの画面の様子と、次にやることを 1 文で書く
- do は次のどれか 1 つ:
  click / double_click / right_click … target に押すものの見た目と場所を書く（例: 画面右上の青い「ポストする」ボタン）
  drag … target から to まで引っぱる
  scroll … direction に up か down。amount に回す量（ホイールの目盛り。ふつうは 3、大きく動かすなら 8〜15）。target にどこの上で回すか（空なら画面の真ん中）
  type … text に打つ文字。先に入力欄を click してから
  key … keys に enter・tab・esc・ctrl+s・alt+tab・win のように書く
  wait … 画面が変わるのを待つ
  ask … 分からない・決められないときは、当てずっぽうで押さずに question で人に聞く
  done … 頼まれたことが終わったら report に結果を書く
- 送信・投稿・削除・購入・支払いのように取り消せない一手は risky を true にする
- think に「○○を押す」と書いたら、target にもその○○を必ず書く（空にしない）
- 人がクリックで指した場所は、R10 がもう押してある（流れに書いてある）。そのあとの画面を見て次を決める
- 人に言われたことは必ず守る。同じ一手が 2 回続けて効かなかったら、やり方を変えるか人に聞く
- 同じところを何度も押さない。押しても画面が変わらないなら、やり方を変えるか人に聞く
JSON だけを書いてください。"""

DONE_YES, DONE_NO = "もう済んでいる", "まだ済んでいない"
TALK = 10  # 渡す「さっきまでの人との話」の行数
# 話しかけの振り分けで、1 位と 2 位の差がこれより小さければ、作業か話かを人に選んでもらう
UNSURE = 0.3

# 人の言葉の振り分け（:meth:`Brain.classify`）。作業として頼んでいるのか、話しかけて
# いるだけなのか。2026-10-04 の実地では、感想・質問・メモ・「続き」まで、毎回新しい
# 作業として始まり、そのたびに前の流れを忘れていた。
TASK, CONTINUE, CHAT, NOTE, TEACH_START, TEACH_END, STOP = (
    "task", "continue", "chat", "note", "teach_start", "teach_end", "stop")
INTENTS = {
    TASK: "新しい作業（このパソコンを操作してほしい。アプリやファイル・ウィンドウを開く・起動する・"
          "前に出す・閉じる、ボタンを押す、探す、入力する、保存する、送る など）",
    CONTINUE: "さっきの作業の続き・やり直し（さっきの作業がまだ済んでいない・違っていた、と言っている）",
    CHAT: "話（R10 への質問・感想・あいさつ・ほめ言葉。パソコンは操作しなくてよい）",
    NOTE: "メモ（あとのために、事実や決まりを覚えておいてほしい。いまパソコンは操作しなくてよい）",
    TEACH_START: "教え始め（これから作業のやり方を一つずつ教える）",
    TEACH_END: "教え終わり（教えた手順を覚えてほしい）",
    STOP: "止めて（いま動いている作業を止めてほしい）",
}
# 振り分けの問い（D-076）。前は「人は R10 に何を求めていますか」だけだったので、
# 「コーデックスを前面に出して」が話に、「メモ帳を起動して」「それ保存しといて」がメモに
# なった（言葉の中の「メモ」「保存」に引っぱられた）。R10 の役目と見分け方を先に言う
CLASSIFY = """R10 は、隣にいる人に頼まれて、このパソコンの画面を操作する AI 社員です。
{mode}［さっきまでの話］
{context}
［人の言葉］{text}
人の言葉は、R10 に何を求めていますか。
見分け方:
- パソコンの画面で何かをしてほしい言い方は、作業。言葉の中に「メモ」「保存」「覚え」があっても、
  アプリを起動する・保存する・書き込むような頼みは作業で、メモではない
- 「続き」「さっきの」と言っている、またはさっきの作業が済んでいない・違う・もう一回、と
  言っているなら、続き・やり直し
- 事実や決まりを伝えて、あとのために覚えておいてほしいだけなら、メモ
- 質問・感想・あいさつで、何も操作しなくてよいなら、話"""

# 話への返事。振り分けが「話」と言っても、作業の頼みだったと気づいたら work で返させる
# （D-076。2026-10-04、「コーデックスを前面に出して」に「クリックして前面に出しますね」と
# 返事だけして、何もしなかった）
REPLY = f"あなたは R10。名前は{CHARACTER_NAME}です。" + """この会社のパソコンを、隣にいる人と一緒に操作する AI 社員です。
人が話しかけてきました。画像はいまの画面です（必要なら参考にする）。

［覚えていること（この会社の仕事）］
{tree}

［さっきまでの人との話］
{talk}

［人の言葉］
{text}

［答え方］
- 人の言葉が、パソコンの画面で何かをしてほしい頼み（開く・起動する・前に出す・押す・探す・
  入力する・保存する・送る など）なら、work を true にし、reply に「わかりました。やります」と書く
- そうでなければ（質問・感想・あいさつ）、work を false にし、reply に話として短く答える（3 文まで）
- この返事では、あなたはパソコンを操作しない。work が false なら、「クリックします」「やりますね」
  のように、これから操作すると約束しない
JSON だけを書いてください。"""
REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"work": {"type": "boolean"}, "reply": {"type": "string", "minLength": 1}},
    "required": ["work", "reply"],
}


@dataclass(frozen=True)
class Reply:
    """話への返事。``work`` なら、話ではなく作業の頼みだった（作業として受け直す）。"""

    work: bool
    text: str


@dataclass(frozen=True)
class Intent:
    """人の言葉の振り分け。"""

    kind: str
    margin: float
    scores: dict[str, float]

TRANSCRIBE = """［すること］この音声を文字に起こす。
［注意］あなたは依頼を受ける側ではない。返事（「承知しました」など）や説明を書かない。聞こえた言葉だけを書く。
［書き方］話された言葉を「」に入れて 1 行で書く。"""

POINT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
    "required": ["x", "y"],
}
BOX_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"bbox_2d": {"type": "array", "items": {"type": "integer"},
                               "minItems": 4, "maxItems": 4}},
    "required": ["bbox_2d"],
}


@dataclass(frozen=True)
class Thought:
    """1 回の「決める」。モデルが書いたそのものも持つ（日誌に残す）。"""

    move: Move
    raw: str


class Brain:
    """``backend`` は :class:`r10.judge.backend.Llama` か、テストの台本。"""

    def __init__(self, backend, *, ears=None):
        self.backend = backend
        # 耳の無いモデル（Qwen 系）が頭のときに、声を起こすだけの別のモデル
        # （CPU で動かす gemma、:mod:`r10.pet.app` が立てる）。
        self.ears = ears

    def describe(self) -> str:
        return getattr(self.backend, "describe", lambda: "?")()

    def senses(self) -> dict[str, bool]:
        try:
            return dict(getattr(self.backend, "modalities", lambda: {})() or {})
        except Exception:  # noqa: BLE001 - 分からなければ持っていることにする
            return {}

    @property
    def hears(self) -> bool:
        return self.ears is not None or bool(self.senses().get("audio", True))

    # -- 決める ---------------------------------------------------------------

    def decide(self, screen_png: bytes, request: str, tree: str,
               history: Sequence[str], taught: Sequence[str] = (),
               talk: Sequence[str] = ()) -> Thought:
        text = DECIDE.format(request=request.strip() or "（まだ何も頼まれていません）",
                             talk="\n".join(talk[-TALK:]) or "（なし）",
                             tree=tree.strip() or "（まだ何も覚えていません）",
                             taught="\n".join(taught) or "（まだありません）",
                             history="\n".join(history) or "（まだ何もしていません）")
        # 聞けなければ JudgeUnavailable のまま上へ（ループが仕事を終えて人に言う）。前は
        # 「モデルに聞けませんでした」を**人への質問**にしていたので、人が何と答えても
        # 次の問いでまた聞けず、同じ質問が続いた（2026-10-04）
        raw = self.backend.say(Ask(text, (screen_png,)), limit=400, schema=SCHEMA)
        return Thought(Move.of(_json(raw)), raw)

    # -- 済んだか ---------------------------------------------------------------

    def finished(self, screen_png: bytes, request: str,
                 history: Sequence[str]) -> tuple[bool, float]:
        """頼まれたことが、いまの画面でもう済んでいるか。（済んでいるか, 迷いの差）。

        次の一手を決めるのとは別に、**2 択で**聞く（D-043 の「選ばせる」）。
        一手を書かせる問いの中で「済んだか」も考えさせると、小さなモデルは
        依頼の文面（「Codex をクリックして」）に引っぱられて押し続ける
        （2026-10-04 の実地）。
        """
        from r10.judge.choice import Judge

        question = (f"［頼まれたこと］{request}\n［ここまでにしたこと］\n"
                    + ("\n".join(history[-8:]) or "（なし）")
                    + "\n画像はいまの画面です。頼まれたことは、もう済んでいますか。")
        try:
            decision = Judge(self.backend, passes=2, calibrate=False).choose(
                question, [DONE_YES, DONE_NO], images=[screen_png], allow_ask=False,
                kind="依頼は済んだか")
        except JudgeUnavailable:
            if not getattr(self.backend, "writes", True):
                raise
            return False, 0.0
        return decision.choice == DONE_YES, decision.margin

    # -- 話しかけ -------------------------------------------------------------

    def classify(self, text: str, talk: Sequence[str] = (), *,
                 teaching: bool = False) -> Intent:
        """人の言葉が、作業の依頼か・続きか・話か・メモか・教える合図か・止めてか。"""
        from r10.judge.choice import Judge

        kinds = [k for k in INTENTS if teaching or k != TEACH_END]
        context = "\n".join(talk[-TALK:]) or "（なし）"
        mode = ("いまは人が R10 に作業のやり方を教えている時間です。「これで終わり」「覚えて」"
                "「いまのを覚えて」は、教え終わりの合図です（メモではない）。\n") if teaching else ""
        question = CLASSIFY.format(mode=mode, context=context, text=text)
        try:
            decision = Judge(self.backend, passes=2, calibrate=False).choose(
                question, [INTENTS[k] for k in kinds], allow_ask=False, kind="話の振り分け")
        except JudgeGone:
            raise  # 頭が落ちて立て直せなかった。振り分けに迷ったのではない
        except JudgeUnavailable:
            if not getattr(self.backend, "writes", True):
                raise
            return Intent(TASK, 0.0, {})
        by_text = {v: k for k, v in INTENTS.items()}
        scores = {by_text[c]: v for c, v in decision.scores.items() if c in by_text}
        return Intent(by_text.get(decision.choice, TASK), decision.margin, scores)

    def reply(self, text: str, talk: Sequence[str] = (), tree: str = "",
              screen_png: bytes | None = None) -> "Reply":
        """作業ではないと振り分けた話しかけへの返事。作業の頼みだったなら ``work``。"""
        prompt = REPLY.format(tree=tree.strip() or "（まだ何も覚えていません）",
                              talk="\n".join(talk[-TALK:]) or "（なし）", text=text)
        images = (screen_png,) if screen_png else ()
        try:
            raw = self.backend.say(Ask(prompt, images), limit=260, schema=REPLY_SCHEMA)
        except JudgeUnavailable as exc:
            return Reply(False, f"（答えられませんでした: {exc}）")
        found = _json(raw)
        if not isinstance(found, dict):  # 形を縛れない相手（台本など）は、書いたものを返事に
            return Reply(False, (raw or "").strip())
        return Reply(bool(found.get("work")), str(found.get("reply") or "").strip())

    # -- 聞き取る -------------------------------------------------------------

    def transcribe(self, wav: bytes) -> str:
        from r10.judge.hearing import tidy

        if not wav:
            return ""
        hears = self.senses().get("audio", True)
        backend = self.backend if hears or self.ears is None else self.ears
        try:
            got = backend.say(Ask(TRANSCRIBE, (), (wav,)), limit=120)
        except JudgeUnavailable:
            return ""
        return tidy(got or "")

    # -- 場所を言わせる ---------------------------------------------------------

    def where(self, png: bytes, target: str, *, style: str = "k",
              refs: Sequence[bytes] = (), note: str = "") -> tuple[float, float] | None:
        """``png`` の上の ``target`` の真ん中を、0〜1 の割合で返す（左上が 0,0）。

        ``style`` はモデルに合わせる（実験 D-072）:

        ``k``    左上 (0,0)・右下 (1000,1000) の {"x","y"}
        ``box``  同じ目盛りの {"bbox_2d": [x1,y1,x2,y2]}（Qwen-VL の流儀）
        ``px``   1 枚目の画像のピクセルの {"x","y"}（Inkling 2。作った側は答え方の決まりを
                 書いていないが、1280×800 の画面をピクセルで答えさせて 11 手とも当たった
                 報告がある。D-095）
        """
        size = png_size(png) if style == "px" else (0, 0)
        lines = [f"1 枚目の画像の上で、次のものを探してください: {target}"]
        if note:
            lines.append(note)
        if refs:
            which = "2 枚目" if len(refs) == 1 else "2 枚目以降"
            lines.append(f"{which}は、前に同じものを押したときの、その周りの様子です"
                         "（見た目の参考。場所は 1 枚目で答える）。")
        if style == "box":
            lines.append("それを囲む四角を、1 枚目の画像の左上を (0,0)、右下を (1000,1000) とした"
                         '座標で答えてください。{"bbox_2d": [x1, y1, x2, y2]} の JSON だけを書く。')
            schema = BOX_SCHEMA
        elif style == "px":
            lines.append(f"1 枚目の画像の大きさは、幅 {size[0]}・高さ {size[1]} ピクセルです。それの"
                         "真ん中の位置を、画像の左上を (0,0) としたピクセルの座標で答えて"
                         'ください。{"x": 整数, "y": 整数} の JSON だけを書く。')
            schema = POINT_SCHEMA
        else:
            lines.append("それの真ん中の位置を、1 枚目の画像の左上を (0,0)、右下を (1000,1000) とした"
                         '座標で答えてください。{"x": 整数, "y": 整数} の JSON だけを書く。')
            schema = POINT_SCHEMA
        try:
            raw = self.backend.say(Ask("\n".join(lines), (png, *refs)), limit=60,
                                   schema=schema)
        except JudgeGone:
            raise  # 頭が落ちて立て直せなかった。「見つからない」ではない
        except JudgeUnavailable:
            return None
        return read_point(raw, style, size)


def png_size(png: bytes) -> tuple[int, int]:
    """PNG の幅と高さ（先頭の IHDR に書いてある）。"""
    if len(png) < 24 or png[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


def read_point(raw: str, style: str,
               size: tuple[int, int] = (0, 0)) -> tuple[float, float] | None:
    numbers = [float(n) for n in re.findall(r"(?<![A-Za-z_])-?\d+(?:\.\d+)?", raw or "")]
    if style == "box":
        if len(numbers) < 4:
            return None
        x1, y1, x2, y2 = numbers[:4]
        x, y = (x1 + x2) / 2, (y1 + y2) / 2
    else:
        if len(numbers) < 2:
            return None
        x, y = numbers[:2]
    if style == "px":
        width, height = size
        if not (width and height and 0 <= x <= width and 0 <= y <= height):
            return None
        return x / width, y / height
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        return None
    return x / 1000, y / 1000


def _json(raw: str) -> Any:
    text = (raw or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        found = re.search(r"\{.*\}", text, re.S)
        if found:
            try:
                return json.loads(found.group(0))
            except json.JSONDecodeError:
                return None
    return None
