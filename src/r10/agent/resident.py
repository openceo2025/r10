"""常駐 — 木の根で待ち、呼ばれたら降り、終わったら根に戻る。

r10 は 1 本走らせて終わる道具ではなくなった。画面の隅に小さく居続け、
押しボタン（プッシュトーク）で呼ばれ、時刻が来れば自分で動き、終われば
**必ず根に戻る**。戻る先が毎回同じだから、次に何ができるかが人にも判定器にも
同じに見える。

木の歩き方は、実行の規則とまったく同じ。**呼べるのは自分の直下の子だけ。**
根では上位のプログラムだけが見え、まとまり（中身の無いフォルダ）を選べば
1 段降りて、その下の子だけが見える。r10 全体でこの規則を 1 本にしてあるので、
「いまここから何ができるか」を数えるコードが 1 つで済む。

判定器を呼ぶ場所は 2 つだけ。

* 人が声で呼んだとき（何を指したのか、選択肢から選ばせる）
* その場に印が付いているとき（:mod:`r10.engine` の ``judge:``）

時刻で走るぶんは判定器を通さない。**予定は r10 が自分で決められる**ので、
決められる場所でモデルを呼ぶ理由がない（docs/DECISIONS.md D-042）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from r10.agent.trail import Trail, now_line

# 声で呼ばれたときの、プログラム以外の行き先。
WAIT = "いまは何もしないで待つ"
TEACH = "画面のことを教えてもらう"
UP = "ひとつ上に戻る"
BUILTIN = (WAIT, TEACH)


@dataclass(frozen=True)
class Act:
    """次にやること 1 つ。"""

    kind: str  # run / ask / teach / wait / up
    program: Any = None
    question: str = ""
    why: str = ""
    decision: Any = None

    @property
    def label(self) -> str:
        if self.kind == "run" and self.program is not None:
            return getattr(self.program, "title", "") or self.program.name
        return {"ask": "人に聞く", "teach": "教わる", "wait": "待つ",
                "up": "上に戻る"}.get(self.kind, self.kind)


@dataclass
class Here:
    """いま木のどこに立っているか。根は ``program is None``。"""

    program: Any = None
    path: tuple[str, ...] = ()

    @property
    def at_root(self) -> bool:
        return self.program is None

    @property
    def shown(self) -> str:
        return " / ".join(self.path) if self.path else "（根）"


class Resident:
    """常駐している r10 の頭。**画面も音も持たない。**

    管理画面（:mod:`r10.studio.app`）が耳と口を渡し、ここは何をするかだけを
    決める。そうしておくと、常駐の振る舞いを画面なしで全部試せる。
    """

    def __init__(self, workspace, *, judge=None, trail: Trail | None = None,
                 run: Callable[[Any], Any] | None = None,
                 speak: Callable[[str], None] | None = None,
                 log: Callable[[str], None] | None = None,
                 clock: Callable[[], datetime] = datetime.now):
        self.workspace = workspace
        self.judge = judge
        self.trail = trail if trail is not None else Trail(workspace.root)
        self._run = run
        self.speak = speak or (lambda _text: None)
        self.log = log or (lambda _m: None)
        self.clock = clock
        self.here = Here()
        self.pending: Act | None = None  # 人の返事を待っている

    # -- いまここから何ができるか -------------------------------------------

    def reachable(self) -> list[Any]:
        """この場から呼べるプログラム。**直下の子だけ。**"""
        if self.here.at_root:
            return [p for p in self.workspace.programs
                    if p.folder.parent == self.workspace.programs_root]
        return list(self.here.program.children)

    def choices(self) -> tuple[list[str], list[Act]]:
        """判定器に見せる選択肢と、それぞれが指す行き先。"""
        labels: list[str] = []
        acts: list[Act] = []
        for program in self.reachable():
            labels.append(_describe(program))
            acts.append(Act("run", program))
        for name in BUILTIN:
            labels.append(name)
            acts.append(Act("teach" if name == TEACH else "wait"))
        if not self.here.at_root:
            labels.append(UP)
            acts.append(Act("up"))
        return labels, acts

    # -- 声で呼ばれた -------------------------------------------------------

    def hear(self, wav: bytes, *, said: str = "", images=()) -> Act:
        """押しボタンで録った音を聞いて、次にやることを決める。

        **書き起こさずに音のまま渡す。** 書き起こしを挟むと、そこで落ちた
        ニュアンス（「今日はいいや」の語尾）を判定器が取り戻せない。
        """
        if self.judge is None:
            return Act("ask", question="判定器がありません。何をしますか")
        labels, acts = self.choices()
        if not labels:
            return Act("wait", why="ここから呼べるものがありません")

        question = ("利用者が話しかけました。次にやることを 1 つ選んでください。"
                    + (f"（聞こえた言葉: {said}）" if said else ""))
        decision = self.judge.choose(question, labels, context=self.context(),
                                     audio=[wav] if wav else (), images=images,
                                     kind="呼ばれた")
        if decision.ask:
            return Act("ask", question=decision.question, decision=decision)
        act = acts[decision.index]
        return Act(act.kind, act.program, why=decision.reason, decision=decision)

    def answered(self, act: Act, answer: str, *, wav: bytes | None = None) -> Act:
        """人の返事をもらって、もう一度同じ道で選ぶ。

        返事をそのまま行き先にしないのは、「日次処理で」と言われたときに
        それがどのプログラムかを決めるのは、木を見ている側だから。
        """
        import dataclasses

        if self.judge is None:
            return Act("wait", why="判定器がありません")
        labels, acts = self.choices()
        situation = dataclasses.replace(
            self.context(),
            note=f"利用者に「{act.question}」と聞いたところ、「{answer}」と答えた。"
                 "これに従うこと。")
        self.trail.add("answer", f"{act.question} → 「{answer}」")
        decision = self.judge.choose(
            "利用者の返事に従って、次にやることを 1 つ選んでください。",
            labels, context=situation, audio=[wav] if wav else (),
            allow_ask=False, kind="返事のあと")
        chosen = acts[decision.index]
        return Act(chosen.kind, chosen.program, why=decision.reason,
                   decision=decision)

    # -- 時刻で動く ---------------------------------------------------------

    def due(self, now: datetime | None = None) -> tuple[list[Any], list[Any]]:
        """予定の時刻が来たもの。**判定器は通さない。**"""
        from r10.studio.history import load_records
        from r10.studio.timer import due_now

        now = now or self.clock()
        return due_now(self.workspace.programs, load_records(self.workspace.root), now)

    # -- 動く ---------------------------------------------------------------

    def perform(self, act: Act) -> Any:
        """1 つやる。**終わったら根に戻る。**"""
        if act.kind == "up":
            self.ascend()
            return None
        if act.kind == "run" and act.program is not None:
            if _is_group(act.program):
                self.descend(act.program)
                return None
            return self.start(act.program)
        if act.kind == "ask" and act.question:
            self.trail.add("ask", act.question)
            self.speak(act.question)
            self.pending = act
        return None

    def start(self, program) -> Any:
        """プログラムを 1 本走らせて、根に戻る。"""
        self.log(f"run    {program.address} を始めます")
        if self._run is None:
            self.to_root()
            return None
        try:
            return self._run(program)
        finally:
            # 失敗しても根に戻る。**次に呼ばれたときの見え方を同じにする**
            # ほうが、どこかの枝で止まったままより安全。
            self.to_root()

    # -- 木を歩く -----------------------------------------------------------

    def descend(self, program) -> None:
        self.here = Here(program, self.here.path + (program.name,))
        self.log(f"walk   {self.here.shown} に降りました")

    def ascend(self) -> None:
        if self.here.at_root:
            return
        parent = self.workspace.parent_of(self.here.program)
        self.here = Here(parent, self.here.path[:-1]) if parent is not None else Here()

    def to_root(self) -> None:
        if not self.here.at_root:
            self.log("walk   根に戻りました")
        self.here = Here()

    # -- 判定器に渡す事情 ---------------------------------------------------

    def context(self):
        from r10.agent import knowledge
        from r10.judge.prompt import Context as JudgeContext

        folder = (self.here.program.folder if self.here.program is not None
                  else self.workspace.root)
        return JudgeContext(
            now=now_line(self.clock()),
            where=self.here.shown,
            trail=self.trail.lines(),
            knowledge=knowledge.gather(self.workspace.root, Path(folder)),
            variables=self._waiting())

    def _waiting(self) -> dict[str, str]:
        from r10.agent.proposals import Book

        out: dict[str, str] = {}
        waiting = Book(self.workspace.root).pending()
        if waiting:
            out["承認待ち"] = f"{len(waiting)} 件"
        return out


def _describe(program) -> str:
    """判定器に見せる 1 行。題と、いつ走るかと、何をするか。"""
    bits = [getattr(program, "title", "") or program.name]
    schedule = getattr(program, "schedule", None)
    if schedule is not None and getattr(schedule, "scheduled", False):
        bits.append(f"予定 {schedule.raw}")
    note = (getattr(program, "description", "") or "").strip().splitlines()
    if note:
        bits.append(note[0])
    return " — ".join(bits)


def _is_group(program) -> bool:
    """中身を持たない「まとまり」か。持たないなら、選ばれたら 1 段降りる。"""
    return not getattr(program, "calls", None) and bool(
        getattr(program, "children", None))
