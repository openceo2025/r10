"""実行のあと — 済んだかを判定器に聞き、済んでいなければ直す道に入る。

docs/AGENT_PLAN.md の 4〜6。常駐（:class:`r10.agent.resident.Resident`）が
プログラムを走らせたあと、ここが依頼を締めるか、次の手を決める。

    実行が終わる
      ↓
    判定器に「済んだか」を聞く（r10 が失敗と知っていても、必ず聞く）
      ├ 済んだ     → 人に報告して、依頼を閉じる（判定器の完了報告）
      ├ 済んでない → 判定器が 4 つに分ける
      │    ├ 道を間違えた → A: 人に「どれだったか」を聞き、その階層に覚える
      │    ├ 押せなかった → B: 3・2・1 で押す場所を教わり、スキルの直し案を出す
      │    ├ 相手側の問題 → 直さずに報告して閉じる
      │    └ 分からない   → 人に分けてもらう
      └ 分からない → 人に聞く

判定器に渡すのは、元の依頼（声だけなら声だけ、D-055）と、**実行が終わった
直後の画面**と、プログラムの返り値・止まった場所。

画面も音も持たない。人に聞く・言う・承認をもらう・押す場所を教わるは、
すべて常駐に渡された口を通す。だから画面なしで全部試せる。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from r10.agent.resident import Act, Node, _anything, _said, _shown

# -- 済んだか -----------------------------------------------------------------

DONE = "済んだ。依頼は果たせた"
NOT_DONE = "済んでいない。失敗した"
CANT_TELL = "画面と結果からは分からない"

# 「最後まで動いた」と「依頼が果たせた」を取り違えさせない。実測で、
# 「経費を精算したい」に勤怠の日次処理を走らせて ok になったとき、何も
# 言わなければ判定器は「済んだ」を選んだ（差 3.9）。
OUTCOME_QUESTION = (
    "{request}\nその依頼のためにプログラムを実行しました。\n"
    "注意: プログラムが最後まで動いたことと、依頼が果たせたことは別です。"
    "実行したプログラムが依頼と違う仕事なら、最後まで動いても「済んでいない」です。\n"
    "いまの画面と、下の実行結果から見て、依頼は果たせましたか。")

# -- 済んでいないなら、なぜか --------------------------------------------------

WRONG_WAY = "道を間違えた。別のプログラムを選ぶべきだった"
CANT_PRESS = "押す場所が見つからなかった・押せなかった"
THEIRS = "相手側の問題（システムが止まっている、データが無い など）。直せるものは無い"
DUNNO = "分からない"

# -- 人に聞くときの札 ----------------------------------------------------------

UPPER = "ここではなく、もっと上の階層で間違えた"
NOWHERE = "この木には無い。新しく作る"
POINT = "カーソルで教える（丸の中で 3・2・1 と数えたら、その位置を撮ります）"
SEEK = "r10 に探させる（画面を 4 つに割って判定器に選ばせ、見つけた場所を見せます）"
GIVE_UP = "もういい。直さずに終わる"
DROP = "この手順は要らない（消す）"
FIX_BY_CHATGPT = "ChatGPT に直してもらう（止まった記録とスキルをクリップボードへ）"
RERUN = "もう一度実行する"
END = "ここで終わる"

# 押す場所を教わる回数の上限。カーソルが動いていなければ数え直す。
POINT_TRIES = 3

WRONG_NOTE = """{request}

「{wrong}」を{did}、違っていました。人に聞いたところ、正しくは
「{right}」でした。次に同じような依頼が来たとき、同じ間違いをしないよう、
1 文で書き留めてください。
条件: 60 文字以内。事実だけ。前置きを書かない。"""

TOLD_NOTE = """{request}

「{wrong}」を{did}、違っていました。人はこう言いました:
{told}
次に同じような依頼が来たとき、同じ間違いをしないよう、1 文で書き留めて
ください。
条件: 60 文字以内。事実だけ。前置きを書かない。"""


@dataclass
class Report:
    """実行のあと、判定器に渡す事情。"""

    program: str
    status: str  # ok / stopped / failed
    summary: str = ""
    outputs: dict[str, Any] = field(default_factory=dict)
    failure: dict[str, Any] = field(default_factory=dict)
    folder: Path | None = None  # 実行の記録（止まったときの画面が入っている）

    @classmethod
    def of(cls, result) -> "Report":
        folder = getattr(result, "folder", None)
        return cls(str(getattr(result, "program", "")), str(getattr(result, "status", "")),
                   str(getattr(result, "summary", "") or ""),
                   dict(getattr(result, "outputs", {}) or {}),
                   dict(getattr(result, "failure", {}) or {}),
                   Path(folder) if folder else None)

    def lines(self) -> str:
        out = [f"実行したプログラム: {self.program}",
               f"r10 から見た結果: {STATUS.get(self.status, self.status)}"]
        if self.outputs:
            out.append("返り値: " + "、".join(f"{k}={v}" for k, v in self.outputs.items()))
        if self.failure:
            where = self.failure.get("element", "")
            say = self.failure.get("say") or f"step {self.failure.get('step', '?')}"
            if where:
                out.append(f"止まった場所: {where} の「{say}」")
            reason = REASONS.get(str(self.failure.get("reason", "")), "")
            if reason:
                out.append(f"r10 の見立て: {reason}")
            detail = str(self.failure.get("detail", "")).strip()
            if detail:
                out.append("r10 の記録: " + detail[:300])
        elif self.summary and self.status != "ok":
            out.append("r10 の記録: " + self.summary[:300])
        return "\n".join(out)

    @property
    def pressable(self) -> bool:
        """B（押す場所を教わる）で直せる場所が分かっているか。

        **押す手順だけ。** 確かめる・待つ手順（verify_posted など）で止まったのに
        「押す場所を教える」を出し、教わった場所で手順を click に書き換えた
        （投稿を確かめる手順が「Buildingfora を押す」になった、D-069）。
        """
        return bool(self.failure.get("file") and self.failure.get("step")
                    and self.failure.get("verb", "") in PRESS_VERBS)


# 押す場所を教わって直せる手順（ほかの手順は、押す場所の話ではない）。
PRESS_VERBS = ("click", "image", "point", "click_near", "click_cell")

STATUS = {"ok": "最後まで動いた", "failed": "途中で止まった",
          "stopped": "人が止めた"}
REASONS = {
    "not_found": "押す場所・読む場所が画面に見つからなかった",
    "timeout": "待っても画面が変わらなかった",
    "wrong_window": "目的の窓が前に出せなかった",
    "verify_failed": "確かめたら期待と違った",
    "undecided": "判断の印で決められなかった",
    "preflight": "走る前に止めた（足りないものがある）",
    "wrong_account": "画面のアカウントが違った（何も送っていない）",
    "not_confirmed": "送ったあと、載ったことを確かめられなかった",
}


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def settle(resident, result) -> Act:
    """実行が終わった。依頼を締めるか、次の手を返す。

    返す手:
        done  — 依頼を閉じた（人には言ってある）
        run   — このプログラムを走らせる（A で正しいものが分かった、B でやり直す）
        again — 同じ依頼で木を歩き直す（A で人の言葉を覚えた）
        make  — 新しく作る（A で「この木には無い」）
        stop  — 人が止めた
    """
    errand = resident.errand
    if errand is None:
        return Act("done", why="依頼がありません")
    report = Report.of(result)
    if report.status == "stopped":
        return _close(resident, "人が実行を止めました", kind="note", tell=False)
    if report.failure.get("after_confirm"):
        return after_commit(resident, report)
    if report.failure.get("reason") == "input_missing":
        # **画面にはまだ何もしていない。** 「済んだか」「なぜ」を判定器に聞くと、
        # 3 つの理由のどれでもないのに「相手側の問題」と答えた（D-067）。
        name = report.failure.get("input", "")
        why = report.failure.get("why") or "入力の窓が閉じられました"
        return _close(resident, f"{report.program} は始める前に止めました。"
                                f"入力「{name}」が決まりませんでした。\n{why}",
                      kind="failed")

    verdict = judge_outcome(resident, report)
    if not resident.busy:
        return Act("stop")  # 聞いている間に強制終了された（D-057）
    if verdict == DONE:
        return _close(resident, f"済みました（{report.program}）", kind="done")
    if verdict is None:
        return _stopped(resident)

    branch = why_not(resident, report)
    if branch is None or not resident.busy:
        return _stopped(resident)
    resident.trail.add("note", f"{report.program}: 済んでいない — {branch}")
    if branch == WRONG_WAY:
        return recover_way(resident, report)
    if branch == CANT_PRESS:
        return recover_press(resident, report)
    # 相手側の問題。直すものが無いので、見たままを言って閉じる。
    return _close(resident, f"{report.program} は相手側の問題で済みませんでした。"
                            "r10 では直せません", kind="failed")


# ---------------------------------------------------------------------------
# 4. 済んだか
# ---------------------------------------------------------------------------


def after_commit(resident, report: Report) -> Act:
    """人が確認した「取り返しのつかない一手」のあとで止まった（D-069）。

    X への投稿で、Ctrl+Enter（投稿）のあとの確かめで止まった。r10 は判定器に
    「なぜ」を聞いて「押す場所」の話にし、確かめる手順を click に書き換え、
    「もう一度実行」で**投稿の手順をもう一度通した**。やり直せば同じ一手を
    もう一度打つ。だからここでは:

    * 判定器に聞かない。やり直さない。手順を書き換えない
    * 何のあとで止まったかを言い、**画面で結果を確かめてもらう**
    * 直すなら ChatGPT に（止まった記録を持たせて）
    """
    failure = report.failure
    passed = failure.get("after_confirm", "")
    where = failure.get("say") or f"step {failure.get('step')}"
    reason = REASONS.get(str(failure.get("reason", "")), failure.get("reason", ""))
    message = (f"{report.program} は、確認して進めた手順（{passed}）のあとの"
               f"「{where}」で止まりました（{reason}）。\n"
               "取り返しのつかない操作（投稿・送信・確定など）は、もう済んでいるかも"
               "しれません。**もう一度走らせると、同じ操作をもう一度します**。"
               "r10 からはやり直しません。画面で結果を確かめてください。")
    resident.trail.add("note", message.replace("\n", " "))
    if not resident.can_hand_over or failure.get("file") is None:
        return _close(resident, message, kind="failed")
    reply = resident.ask("確認して進めたあとで止まりました。画面で結果を確かめてください",
                         [FIX_BY_CHATGPT, END], note=message)
    if getattr(reply, "choice", "") == FIX_BY_CHATGPT:
        file = Path(failure["file"])
        resident.hand_over(file, repair_request(resident, report, file,
                                                int(failure.get("step") or 0), []))
        return _close(resident, "ChatGPT に直してもらう準備をしました。直すまでは、"
                                "投稿が済んだかを画面で確かめてから使ってください",
                      kind="note")
    return _close(resident, "やり直さずに終えました。画面で結果を確かめてください",
                  kind="failed", tell=False)


def judge_outcome(resident, report: Report) -> str | None:
    """「済んだか」を判定器に聞く。迷えば人に聞く。人が止めたら None。

    **r10 が失敗と分かっていても聞く**（利用者の指示）。r10 の「失敗」は
    手順が最後まで行かなかったということで、依頼が果たせたかとは別のこと
    がある（最後の確認だけ外れた、など）。逆に最後まで動いても、違う画面で
    動いていれば依頼は果たせていない。
    """
    judge = resident.judge
    png = resident.screen()
    if judge is not None:
        decision = judge.choose(
            OUTCOME_QUESTION.format(request=resident.request_line()),
            [DONE, NOT_DONE, CANT_TELL],
            context=_context(resident, report),
            images=[png] if png else (), audio=resident.voices(),
            kind="実行のあと: 済んだか")
        if not decision.ask and decision.choice in (DONE, NOT_DONE):
            return decision.choice
    reply = resident.ask(f"{report.program} を実行しました。依頼は済みましたか？",
                         [DONE, NOT_DONE],
                         note=_shown_report(report))
    if _stopped_reply(reply):
        return None
    choice = getattr(reply, "choice", "")
    if choice in (DONE, NOT_DONE):
        return choice
    resident.errand.remember(_said(reply))
    return NOT_DONE if _anything(reply) else DONE


def why_not(resident, report: Report) -> str | None:
    """済んでいない理由を 4 つに分ける。「分からない」なら人に分けてもらう。"""
    judge = resident.judge
    png = resident.screen()
    if judge is not None:
        decision = judge.choose(
            f"{resident.request_line()}\nそのために実行したプログラムでは、依頼が"
            "果たせませんでした。いまの画面と実行結果から見て、原因はどれですか。",
            [WRONG_WAY, CANT_PRESS, THEIRS, DUNNO],
            context=_context(resident, report),
            images=[png] if png else (), audio=resident.voices(),
            kind="実行のあと: なぜ済んでいないか")
        if not decision.ask and decision.choice in (WRONG_WAY, CANT_PRESS, THEIRS):
            return decision.choice
    reply = resident.ask(f"{report.program} では済みませんでした。どれが近いですか？",
                         [WRONG_WAY, CANT_PRESS, THEIRS],
                         note=_shown_report(report))
    if _stopped_reply(reply):
        return None
    choice = getattr(reply, "choice", "")
    if choice in (WRONG_WAY, CANT_PRESS, THEIRS):
        return choice
    resident.errand.remember(_said(reply))
    return THEIRS


# ---------------------------------------------------------------------------
# 5. A — 道を間違えた
# ---------------------------------------------------------------------------


def recover_way(resident, report: Report, *, before_run: bool = False) -> Act:
    """「どれを選ぶべきでしたか」を聞き、その階層に覚える。**承認は要らない。**

    間違えたのは、走らせたプログラムを選んだ階層とは限らない。人が「もっと
    上」と言えば 1 つ上に上がって聞き直す。

    ``before_run`` は、走らせる前の確かめ（D-057）で「違う」と言われたとき。
    覚える文が「実行したが違った」ではなく「選びかけたが違った」になる。
    人がここで選んだものは、**人が選んだのだから**確かめずに走らせる。
    """
    errand = resident.errand
    ran = Path(errand.ran) if errand.ran else None
    root = Path(resident.workspace.programs_root)
    wrong = ran.name if ran else report.program
    level = ran.parent if ran else root
    if ran is not None:
        errand.excluded.add(Node(ran).address(root))

    while True:
        here = None if level == root else Node(level, resident.workspace.program(level))
        nodes = [node for node in resident.children_of(here)
                 if ran is None or Path(node.folder) != ran]
        labels = [node.describe() for node in nodes]
        extra = [UPPER] if level != root else []
        said = "は違うのですね" if before_run else "は違っていました"
        reply = resident.ask(
            f"「{wrong}」{said}。{_shown(root, level) if level != root else 'いちばん上'}"
            " では、どれを選ぶべきでしたか？",
            labels + extra + [NOWHERE],
            note="どれでもなければ、下の欄に言葉で教えてください（声でも）。"
                 "教わったことはこの階層に覚えます。")
        if _stopped_reply(reply) or not resident.busy:
            return _stopped(resident)
        choice = getattr(reply, "choice", "")
        if choice == UPPER:
            level = level.parent
            continue
        if choice == NOWHERE:
            return Act("make", why="人が「この木には無い」と言いました")
        if choice in labels:
            node = nodes[labels.index(choice)]
            learn(resident, level, WRONG_NOTE, wrong=wrong, right=node.title,
                  fallback=f"「{wrong}」ではなく「{node.title}」を選ぶべき依頼があった",
                  before_run=before_run)
            if node.runnable:
                errand.ran = Path(node.folder)
                return Act("run", node.program, why=f"人が「{node.title}」だと教えました")
            resident.descend(node)
            return Act("again", why=f"人が「{node.title}」だと教えました")
        # 言葉（声・画面）で教わった。覚えて、同じ階層から歩き直す。
        if not _anything(reply):
            return Act("make", why="どれでもないようです")
        told = _said(reply)
        errand.remember(told)
        learn(resident, level, TOLD_NOTE, wrong=wrong, told=told,
              reply=reply, fallback=f"「{wrong}」は違った。人の言葉: {told}",
              before_run=before_run)
        errand.at = None if level == root else level
        resident._show(errand)
        return Act("again", why="人の言葉を覚えて、歩き直します")


def learn(resident, folder: Path, template: str, *, wrong: str, right: str = "",
          told: str = "", reply=None, fallback: str, before_run: bool = False) -> str:
    """その階層に 1 文覚える。**判定器が書く。承認は要らない**（D-052）。

    声だけの依頼なら、判定器には声を渡して書かせる。人が打っていない文字
    （書き起こし）は渡さない（D-055）。書けなければ ``fallback`` を覚える。
    覚えたら、1200 文字を超えていないか見て、超えていれば圧縮する。
    """
    from r10.agent import knowledge

    folder = Path(folder)
    if knowledge.refusal(resident.workspace.root, folder):
        return ""
    text = ""
    if resident.judge is not None:
        try:
            got = resident.judge.write(
                template.format(request=resident.request_line(), wrong=wrong,
                                right=right, told=told,
                                did="選びかけましたが、実行する前に人から"
                                if before_run else "実行しましたが"),
                audio=resident.voices(reply), limit=100)
            lines = (got or "").strip().splitlines()
            text = lines[0].strip("「」\"' 　") if lines else ""
        except Exception as exc:  # noqa: BLE001 - 覚えられなくても先へ進む
            resident.log(f"judge  書き留められませんでした: {exc}")
    text = text or fallback
    note = knowledge.add(folder, f"（やり直しで教わったこと）{resident.errand.said}",
                         text, by="slm")
    resident.trail.add("teach", f"{_shown(resident.workspace.root, folder)}: {text}",
                       folder=str(folder), at=note.at.isoformat(timespec="seconds"),
                       by="slm")
    if knowledge.compact(resident.judge, folder):
        resident.trail.add("note", f"{_shown(resident.workspace.root, folder)} の"
                                   f"ナレッジが {knowledge.LIMIT} 文字を超えたので"
                                   "圧縮しました（元は archive.yaml）")
    return text


# ---------------------------------------------------------------------------
# 6. B — 押せなかった
# ---------------------------------------------------------------------------


def recover_press(resident, report: Report) -> Act:
    """押す場所を 3・2・1 で教わり、スキルの直し案を出す。承認されたら入れる。

    人は話す（マイク）・画面を見せる（カメラ）・打つ、を好きな順で使える。
    足してもらったものは覚えておき、「カーソルで教える」が押されたら数える。
    """
    errand = resident.errand
    if not report.pressable:
        return _close(resident, f"{report.program} は押す場所で止まりましたが、"
                                "どの手順かが分からないので直せません", kind="failed")
    failure = report.failure
    step_name = failure.get("say") or f"step {failure.get('step')}"
    # **どこの操作のことか**を、録ったときの絵と前後の手順で見せる。手順の
    # 言葉だけ（「「0」を押す」）では、人は自分のどの操作か分からなかった（D-062）。
    from r10.agent.record import shot_of

    file = Path(failure["file"])
    number = int(failure["step"])
    picture = shot_of(file, number)
    note = (f"止まったのは {failure.get('element', '')} の{where_in(file, number)}。\n"
            + ("赤丸が、録ったときに押していた場所です。\n" if picture else "")
            + "押すべきところにマウスを置けるようにしてから「カーソルで教える」を"
            "押してください。要らない手順なら「消す」を。先に声・画面・文字で"
            "補足してもかまいません。")
    heard: list[str] = []
    draft = None
    while True:
        offered = (([SEEK] if resident.can_seek else []) + [POINT, DROP]
                   + ([FIX_BY_CHATGPT] if resident.can_hand_over else []) + [GIVE_UP])
        reply = resident.ask(f"「{step_name}」で押す場所が分かりませんでした。"
                             "押すべきところを教えてください", offered,
                             note=note + (f"\n受け取った補足: {'／'.join(heard)}"
                                          if heard else ""), picture=picture)
        if _stopped_reply(reply):
            return _stopped(resident)
        choice = getattr(reply, "choice", "")
        if _anything(reply):
            heard.append(_said(reply))
            errand.remember(_said(reply))
        if choice == GIVE_UP:
            return _close(resident, "押す場所は直さずに終えました", kind="note")
        if choice == DROP:
            return drop_step(resident, file, number, step_name)
        if choice == FIX_BY_CHATGPT:
            resident.hand_over(file, repair_request(resident, report, file, number, heard))
            return _close(resident, "ChatGPT に直してもらう準備をしました。クリップボードの"
                                    "中身を ChatGPT に貼り、返ってきた element.yaml を"
                                    "エディタの「ChatGPT の返事を貼る」で入れてください",
                          kind="note")
        if choice == SEEK:
            draft = resident.seek(seek_target(failure, heard))
            if not resident.busy:
                return Act("stop")
            if draft is not None and getattr(draft, "steps", None):
                break
            note = ("r10 が探した場所は違ったようです。カーソルで教えるか、"
                    "声や文字で補足してからもう一度探させてください。")
            continue
        if choice == POINT:
            break

    for _ in range(POINT_TRIES if draft is None else 0):
        draft = resident.point(f"「{step_name}」で押すべきところ")
        if draft is not None and getattr(draft, "steps", None):
            break
    if draft is None or not draft.steps:
        return _close(resident, "押す場所を教われませんでした（カーソルが動いて"
                                "いませんでした）", kind="failed")

    file = Path(failure["file"])
    try:
        body, before, after = patched(file, int(failure["step"]),
                                      failure.get("verb", ""), draft.steps[0],
                                      pictures=draft.pictures)
    except Exception as exc:  # noqa: BLE001 - 読めないものは直さない
        return _close(resident, f"スキルを直せませんでした: {exc}", kind="failed")

    root = Path(resident.workspace.root)
    shown = _shown(root, file)
    if not resident.approve(
            "スキルを直す",
            f"{shown} の手順 {failure['step']} を書き換えます。\n\n"
            f"いま:\n{before}\n\n直したあと:\n{after}"
            + (f"\n\n押す場所の絵 {len(draft.pictures)} 枚を {file.parent.name} に置きます"
               if draft.pictures else "")):
        return _close(resident, "直し案は承認されませんでした", kind="note")

    from r10.agent.proposals import Proposal, Refused, apply

    names = _free_names(file.parent, draft.pictures)
    try:
        for stem, png in draft.pictures.items():
            (file.parent / f"{names[stem]}.png").write_bytes(png)
        apply(root, Proposal("edit", shown, f"{shown} を直す", body=body, by="human"),
              workspace=resident.workspace)
    except Refused as exc:
        return _close(resident, f"直し案を入れられませんでした: {exc}", kind="failed")
    resident.trail.add("approve", f"{shown} の手順 {failure['step']} を直しました",
                       before=before, after=after)
    resident.workspace.reload()

    reply = resident.ask("直しました。もう一度実行しますか？", [RERUN, END])
    if getattr(reply, "choice", "") == RERUN and errand.ran:
        return Act("run", resident.workspace.program(Path(errand.ran)),
                   why="押す場所を直したので、もう一度")
    return _close(resident, "押す場所を直して終えました", kind="done")


def where_in(file: Path, number: int) -> str:
    """「全 23 手中 1 手目（前: … ／ 次: …）」のような、手順の中の位置。"""
    import yaml

    try:
        steps = (yaml.safe_load(Path(file).read_text(encoding="utf-8")) or {}).get("steps")
    except Exception:  # noqa: BLE001
        steps = None
    if not isinstance(steps, list) or not (1 <= number <= len(steps)):
        return f" {number} 手目"
    def say(index: int) -> str:
        step = steps[index]
        return str(step.get("say") or "") if isinstance(step, dict) else ""
    bits = [f"全 {len(steps)} 手中 {number} 手目「{say(number - 1)}」"]
    if number > 1:
        bits.append(f"前:「{say(number - 2)}」")
    if number < len(steps):
        bits.append(f"次:「{say(number)}」")
    return "　".join(bits)


def drop_step(resident, file: Path, number: int, step_name: str) -> Act:
    """要らない手順を 1 つ消す。**承認してから。** 録ったときの絵の番号も詰める。

    「0 を押す」は、タスクバーでブラウザに切り替えたときのクリックだった。
    直すものではなく、消すものだった（D-062）。
    """
    import yaml

    root = Path(resident.workspace.root)
    shown = _shown(root, file)
    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or not (1 <= number <= len(steps)):
        return _close(resident, "消す手順が見つかりませんでした", kind="failed")
    gone = steps.pop(number - 1)
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    before = yaml.safe_dump([gone], allow_unicode=True, sort_keys=False).strip()
    if not resident.approve("手順を消す",
                            f"{shown} の {number} 手目を消します。\n\n{before}"):
        return _close(resident, "手順は消しませんでした", kind="note")
    from r10.agent.proposals import Proposal, Refused, apply

    try:
        apply(root, Proposal("edit", shown, f"{shown} の手順を消す", body=body, by="human"),
              workspace=resident.workspace)
    except Refused as exc:
        return _close(resident, f"手順を消せませんでした: {exc}", kind="failed")
    _renumber_shots(file, number)
    resident.trail.add("approve", f"{shown} の {number} 手目「{step_name}」を消しました",
                       before=before)
    resident.workspace.reload()
    reply = resident.ask("消しました。もう一度実行しますか？", [RERUN, END])
    errand = resident.errand
    if getattr(reply, "choice", "") == RERUN and errand is not None and errand.ran:
        return Act("run", resident.workspace.program(Path(errand.ran)),
                   why="要らない手順を消したので、もう一度")
    return _close(resident, "要らない手順を消して終えました", kind="done")


def _renumber_shots(file: Path, removed: int) -> None:
    """消した手順の絵を消し、うしろの絵の番号を 1 つずつ詰める。"""
    from r10.agent.record import SHOTS, shot_name

    folder = Path(file).parent / SHOTS
    if not folder.is_dir():
        return
    (folder / shot_name(removed)).unlink(missing_ok=True)
    number = removed + 1
    while (folder / shot_name(number)).exists():
        (folder / shot_name(number)).rename(folder / shot_name(number - 1))
        number += 1


def repair_request(resident, report: Report, file: Path, number: int,
                   heard: list[str]) -> str:
    """ChatGPT に貼る「直してください」の 1 通（指示書 §9 の形）。

    止まった場所・理由・r10 の記録・いまの element.yaml・絵の場所を全部入れる。
    **ChatGPT が作ったスキルは、ChatGPT に直してもらうのがいちばん速い**——
    使うたびに直していけば、使い物になるところまで行く（利用者の方針）。
    """
    from r10.agent.record import SHOTS, shot_name

    failure = report.failure
    try:
        body = Path(file).read_text(encoding="utf-8")
    except OSError:
        body = "（読めませんでした）"
    lines = ["r10 で次のスキルを走らせたら止まりました。直した element.yaml を、"
             "丸ごと 1 つ返してください（指示書 §9）。", "",
             "## 止まったところ",
             f"{where_in(Path(file), number)}",
             f"理由（r10 の見立て）: {REASONS.get(str(failure.get('reason', '')), failure.get('reason', ''))}",
             "", "## r10 の記録", "```", str(failure.get("detail", "")).strip(), "```"]
    if heard:
        lines += ["", "## 利用者が足したこと", *[f"- {h}" for h in heard]]
    request = resident.errand.said if resident.errand is not None else ""
    if request:
        lines += ["", "## そもそもの依頼", f"「{request}」"]
    lines += ["", "## いまの element.yaml", "```yaml", body.rstrip(), "```"]
    pictures = []
    shot = Path(file).parent / SHOTS / shot_name(number)
    if shot.exists():
        pictures.append(f"- 録ったときに押していた場所: {shot}")
    if report.folder is not None and report.folder.exists():
        shots = sorted(report.folder.glob("*.jpg")) + sorted(report.folder.glob("*.png"))
        if shots:
            pictures.append(f"- 止まったときの画面: {shots[-1]}")
    if pictures:
        lines += ["", "## 画像（ChatGPT に一緒に貼ってください）", *pictures]
    return "\n".join(lines)


def seek_target(failure: dict[str, Any], heard: list[str]) -> str:
    """判定器に探させるときの「押すべきもの」。

    手順の言い方（say）と、押そうとしていた文字（click: の引数）と、人が
    足した補足を並べる。文字が分かっていれば「」で囲む——絞った区画を
    その文字で確かめられる（:func:`r10.judge.locate.snap`）。
    """
    bits: list[str] = []
    argument = failure.get("argument")
    if isinstance(argument, str) and argument.strip():
        bits.append(f"「{argument.strip()}」")
    say = str(failure.get("say") or "").strip()
    if say:
        bits.append(f"（{say}）")
    bits += [h for h in heard if h]
    return " ".join(bits) or "押すべきボタン"


def patched(file: Path, index: int, verb: str, step: dict[str, Any], *,
            pictures: dict[str, bytes] | None = None) -> tuple[str, str, str]:
    """``file`` の ``index`` 番目（1 から）の手順の「どこを」だけを差し替える。

    言い方（``say``）や待ち時間などの添え物は残す。差し替えるのは動詞と
    その引数だけ——教わったのは押す場所で、手順の意味ではない。

    返すのは (新しい全文, 前の手順, 後の手順)。
    """
    import yaml

    from r10.engine import VERBS

    data = yaml.safe_load(Path(file).read_text(encoding="utf-8"))
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or not (1 <= index <= len(steps)):
        raise ValueError(f"手順 {index} が見つかりません")
    old = steps[index - 1]
    if not isinstance(old, dict):
        raise ValueError(f"手順 {index} が読めません")
    old_verb = verb if verb in old else next((k for k in old if k in VERBS), "")
    names = _free_names(Path(file).parent, pictures or {})
    new_verb = next(k for k in step if k in VERBS)
    argument = step[new_verb]
    if new_verb == "image" and isinstance(argument, str):
        argument = names.get(argument, argument)
    fresh: dict[str, Any] = {}
    for key, value in old.items():
        if key == old_verb:
            fresh[new_verb] = argument
        else:
            fresh[key] = value
    if new_verb not in fresh:
        fresh[new_verb] = argument
    steps[index - 1] = fresh
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

    def one(value: dict[str, Any]) -> str:
        return yaml.safe_dump([value], allow_unicode=True, sort_keys=False).strip()

    return body, one(old), one(fresh)


def _free_names(folder: Path, pictures: dict[str, bytes]) -> dict[str, str]:
    """絵の名前を、フォルダの中でぶつからないものにする。"""
    out: dict[str, str] = {}
    taken = {p.stem for p in Path(folder).glob("*.png")}
    count = 1
    for stem in pictures:
        while f"直した部品{count}" in taken:
            count += 1
        out[stem] = f"直した部品{count}"
        taken.add(out[stem])
    return out


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------


def _context(resident, report: Report):
    import dataclasses

    base = resident.context()
    note = "\n".join(bit for bit in (base.note, report.lines()) if bit)
    return dataclasses.replace(base, note=note)


def _shown_report(report: Report) -> str:
    return report.lines()


def _stopped_reply(reply) -> bool:
    return reply is None or bool(getattr(reply, "stopped", False))


def _stopped(resident) -> Act:
    if resident.busy:
        resident.stop()
    return Act("stop")


def _close(resident, why: str, *, kind: str, tell: bool = True) -> Act:
    """依頼を閉じる。**言ってから閉じる**——黙って消えると、済んだのか
    落ちたのか人には分からない。"""
    if tell:
        resident.tell(why)
    resident.finish(why, kind=kind)
    return Act("done", why=why)
