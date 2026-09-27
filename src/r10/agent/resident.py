"""常駐 — 1 件の依頼を抱えて、木を降りる。

r10 は 1 本走らせて終わる道具ではなくなった。画面の隅に小さく居続け、
押しボタンで呼ばれ、時刻が来れば自分で動き、終われば根に戻る。

呼ばれると **1 件の依頼（:class:`Errand`）** が立つ。依頼は 1 件しか生きない
——途中で別の依頼は始められない。生きている間、マイクは「新しい依頼」では
なく**いまの問いへの回答**になる。閉じるのは判定器の完了報告か、人の強制終了
だけ（docs/DECISIONS.md D-049）。

木の歩き方は、実行の規則とまったく同じ。**呼べるのは自分の直下の子だけ。**
根では上位のプログラムだけが見え、まとまりを選べば 1 段降りる。

降りるたびに 3 つのことをする。

* **画面を撮る。** 変わっていなさそうでも撮り直す——判定器は「ことあるごとに
  画面を見ながら」判断する、というのが利用者の指示
* **人に見せる。** いまどの階層にいるかを帯に出す
* **記録する。** 何を比べて何を選んだかがパンくずに残る

入ってみて違ったら**ひとつ上に戻る**。戻った枝はこの依頼の間ずっと除外し、
**戻ったことをナレッジにも残す**——残さないと、次の依頼でまた同じ枝に潜って
同じ距離を引き返すことになる。

画面も音も持たない。管理画面が目と耳と口を渡し、ここは何をするかだけを
決める。そうしておくと、常駐の振る舞いを画面なしで全部試せる。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from r10.agent.trail import Trail, now_line
from r10.readiness import SKELETON_MARK  # noqa: F401 - creation が引く

BACK = "ここには無さそう。ひとつ上に戻る"
MAKE = "この木には見当たらない。新しく作る"
SURE = "はい、それです"
ELSE = "ちがう。新しく作りたい"
# 実行の前の確かめ（D-057）。判定器の点数差は正しさの保証ではない。
RUN_IT = "これを実行する"
NOT_IT = "違う。選び直す"
MAKE_NEW = "違う。新しく作りたい"
# 作成モードが作る骨組みのスキルに入っている印（creation.skeleton）。これしか
# 呼ばないプロジェクトは**中身が無い**ので、走らせる候補にしない（D-061）。
# 作りかけかどうかは r10.readiness が 1 か所で決める（D-066）。
# 依頼の種類（D-061）。「作りたい」を「走らせたい」として木を歩いていた。
WANT_RUN = "いまある仕事（プログラム）を実行してほしい"
WANT_MAKE = "新しい自動化やフォルダを作ってほしい"
# 依頼の種類を判定器だけで決めてよい差。実測（E4B、声だけ、8 件）で、外した
# 2 件は差 0.2 と 0.5、当てたものはほぼ 1.2 以上だった。1.0 に届かなければ
# 人に聞く（8 件中 3 件で聞き、自信を持って外すものは無かった）。
INTENT_MARGIN = 1.0
# 1 位が MAKE をこれだけ上回らなければ、根では進まずに人に確かめる。
#
# 実測（gemma-4-E4B、木に codex / 勤怠管理 / 経費精算 がある状態）:
#
#     「経費を精算したい」   1 位 +9.27、MAKE -9.47  → 差 18.7
#     「焼きそばを作りたい」 1 位 +4.75、MAKE +2.17  → 差 2.6
#
# 木に無い依頼は、**上位が団子になって全体が低く出る**。1 位と 2 位の差だけ
# 見ていると（焼きそばは 1.34）、団子の中の 1 位をそのまま選んでしまう。
# 「どれでもない」を基準にすると、この 2 つははっきり分かれる。
MAKE_GAP = 4.0
# 降りすぎの歯止め。除外があるので普通はずっと手前で終わる。
MAX_STEPS = 16
# 依頼を 1 行に書き留めるときの長さ。帯に収まり、判定器にも毎回渡せる長さ。
SAID_LIMIT = 40

DEAD_END = """利用者の依頼: {said}

「{name}」に入ってみましたが、違いました。次に同じような依頼が来たときに、
同じ枝に入らずに済むよう、1 文で書き留めてください。

条件: 60 文字以内。事実だけ。前置きを書かない。"""


@dataclass(frozen=True)
class Node:
    """木の 1 つの節。**プログラムでも、ただのフォルダでもよい。**

    r10 の木は ``program.r10`` のあるフォルダだけがプログラムで、上の階層は
    ただのフォルダであることが多い。人は管理画面でそのフォルダを見ているの
    だから、常駐も同じものを見て歩く必要がある。ここはその差を吸収する。
    """

    folder: Path
    program: Any = None  # program.r10 があれば、その Program

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def title(self) -> str:
        return (getattr(self.program, "title", "") or self.name).strip()

    @property
    def runnable(self) -> bool:
        """走る中身を持つか。持たない節は、選ばれたら 1 段降りる。"""
        return bool(getattr(self.program, "calls", None))

    def address(self, root: Path) -> str:
        try:
            return Path(self.folder).relative_to(root).as_posix()
        except ValueError:
            return str(self.folder)

    def describe(self) -> str:
        """判定器に見せる 1 行。題と、中に何があるかと、いつ走るか。"""
        bits = [self.title]
        if not self.runnable:
            inside = self.inside()
            if inside:
                bits.append("中にあるもの: " + "、".join(inside[:6]))
        schedule = getattr(self.program, "schedule", None)
        if schedule is not None and getattr(schedule, "scheduled", False):
            bits.append(f"予定 {schedule.raw}")
        from r10.studio.model import PLACEHOLDER

        note = (getattr(self.program, "description", "") or "").strip().splitlines()
        # 雛形のままの説明は渡さない。判定器が「何をするプログラムか」を
        # 問いと取り違えて、プログラムとは何かを人に聞き返した。
        if note and note[0].strip() != PLACEHOLDER:
            bits.append(note[0])
        elif self.runnable:
            # 説明の無いものは、そうと書く。名前の言葉だけで選ばれないように
            # （「音声依頼の自動化」が、声で頼まれた自動化の話に選ばれた、D-061）。
            bits.append("説明なし")
        steps = self.steps()
        if steps:
            bits.append("する操作: " + " → ".join(steps))
        needs = self.inputs() if self.runnable else []
        if needs:
            # 「どのアカウントで」「本文は」と言われた依頼が、それを受け取れる
            # プログラムに寄るように。受け取れないものは候補の文で分かる。
            bits.append("入力: " + "、".join(needs))
        return " — ".join(bits)

    def inside(self, limit: int = 6) -> list[str]:
        """ただのフォルダの中にあるもの。プログラムなら、その説明を添える。

        名前だけ並べていたころは「X — 中にあるもの: 投稿する」と「自動投稿 —
        中にあるもの: 自動投稿」が並び、名前の似た方が選ばれた（D-066）。
        """
        if not self.folder.is_dir():
            return []
        out: list[str] = []
        for sub in sorted(self.folder.iterdir()):
            if not sub.is_dir() or sub.name.startswith((".", "_")):
                continue
            note = _first_line(sub)
            out.append(f"{sub.name}（{note}）" if note else sub.name)
            if len(out) >= limit:
                break
        return out

    def purpose(self) -> str:
        """説明欄の 1 行。雛形のままなら空。"""
        from r10.studio.model import PLACEHOLDER

        note = (getattr(self.program, "description", "") or "").strip().splitlines()
        text = note[0].strip() if note else ""
        return "" if text == PLACEHOLDER else text

    def readiness(self, load: Callable[[Path], Any] | None = None):
        """頼まれて走らせてよいか（:mod:`r10.readiness`、D-066）。

        プログラムでない節（ただのフォルダ）は、中を見て決める
        （:func:`_holds_programs`）ので、ここでは問わない。
        """
        from r10 import readiness

        if self.program is None or not self.runnable:
            return readiness.Readiness(True)
        return readiness.of_program(self.program, load=load)

    def inputs(self) -> list[str]:
        """走らせるときに要る入力を、人と判定器が読める形で。"""
        from r10.program import AskFor, default_value

        out: list[str] = []
        for spec in getattr(self.program, "inputs", None) or []:
            name, _sep, default = (part.strip() for part in str(spec).partition("="))
            value = default_value(default, datetime.now()) if default else None
            if isinstance(value, AskFor) and value.kind == "account":
                out.append(f"{name}（{value.arg} のアカウント）")
            elif isinstance(value, AskFor):
                out.append(f"{name}（文章）")
            else:
                out.append(name)
        return out

    def steps(self, limit: int = 4) -> list[str]:
        """このプログラムが呼ぶスキルを、順番に、その題つきで。

        **説明欄だけでは候補の中身が揃わない。** 実際に、説明が雛形のままの
        「ログイン」は名前だけ、説明のある「日次処理」は 1 文つきで判定器に
        並び、「そしあにログインして」で日次処理を選んだ（差 4.98）。日次処理
        はログインのあとに日次処理を呼ぶ——**何を呼ぶかを並べれば、「ログイン
        だけ」と「ログインして日次処理まで」の違いが候補の文に出る。**
        """
        calls = list(getattr(self.program, "calls", None) or [])
        if not calls:
            return []
        refs = {getattr(ref, "name", ""): ref for ref in
                getattr(self.program, "refs", None) or []}
        out: list[str] = []
        for call in calls[:limit]:
            title = _skill_title(getattr(refs.get(call), "target", None))
            out.append(f"{call}（{title}）" if title and title != call else call)
        if len(calls) > limit:
            out.append(f"ほか {len(calls) - limit} 個")
        return out


def _first_line(folder: Path) -> str:
    """フォルダにあるプログラムの説明の 1 行目（雛形のままなら空）。"""
    from r10.studio.model import PLACEHOLDER, PROGRAM_FILE

    try:
        text = (Path(folder) / PROGRAM_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = [line.strip() for line in text.split('"""')[1].splitlines()] \
        if text.lstrip().startswith('"""') and text.count('"""') >= 2 else []
    body = [line for line in lines[1:] if line and not line.startswith("@")]
    note = body[0] if body else ""
    if note == PLACEHOLDER:
        return ""
    return note.split("。")[0][:40]  # 1 文目だけ（札が長くなりすぎない）


def _skill_title(folder) -> str:
    """参照先のスキル（element.yaml）の題。読めなければ空。"""
    if folder is None:
        return ""
    import yaml

    try:
        data = yaml.safe_load((Path(folder) / "element.yaml").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 題が読めなくても候補は出す
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("title") or "").strip()


@dataclass(frozen=True)
class Act:
    """次にやること 1 つ。"""

    kind: str  # enter / run / up / make / again / stop / give_up
    program: Any = None
    why: str = ""
    decision: Any = None

    @property
    def terminal(self) -> bool:
        """これ以上は木を降りない手か。"""
        return self.kind in ("run", "make", "stop", "give_up")


@dataclass
class Errand:
    """1 件の依頼。**終わるまで次は受け付けない。**"""

    said: str = ""  # 聞こえた言葉を 1 行にしたもの。帯に出る
    typed: bool = False  # said を人が打ったか。False なら書き起こし（人に見せるだけ）
    wav: bytes | None = None  # 生の声。判定のたびに渡す
    png: bytes | None = None  # 呼ばれた瞬間の画面
    at: Path | None = None  # いまいる節。None は根
    excluded: set[str] = field(default_factory=set)  # この依頼の間だけ外す枝
    notes: list[str] = field(default_factory=list)  # 人から聞き足したこと
    ran: Path | None = None  # 走らせたプログラムのフォルダ（実行のあとで使う）
    intent: str = ""  # WANT_RUN / WANT_MAKE。最初の 1 回だけ決める
    # 降りてきた道。階層ごとに (どこで, 判定器の決め方)。走らせる前の確かめに
    # 全部出す——最後の階層の候補だけでは、上で比べて落としたもの（X / 投稿
    # する）が人に見えなかった（D-066）。
    path: list = field(default_factory=list)
    # 作りかけなので候補から外したもの（場所 → 理由）。1 回だけ記録に書く。
    drafts: dict[str, str] = field(default_factory=dict)
    # 依頼から聞き取った入力の案（:mod:`r10.agent.inputs`）。走らせるときの
    # 入力の窓に最初から入れておく。人が確かめてから使う。
    proposed: dict = field(default_factory=dict)
    proposed_for: str = ""  # 案を作ったプログラムのフォルダ
    started: datetime = field(default_factory=datetime.now)
    finished: str = ""  # 空なら生きている

    @property
    def alive(self) -> bool:
        return not self.finished

    @property
    def voice_only(self) -> bool:
        """声だけの依頼か。**そうなら判定器には音だけを渡す。**

        書き起こしは r10 が作った文字で、人が渡した文字ではない。渡すと
        「小シアのログイン」のような聞き違いに判定器が引っぱられる。
        人が明示的に渡していない文字は渡さない（利用者の指示、D-055）。
        """
        return bool(self.wav) and not self.typed

    def remember(self, said: str) -> None:
        if said:
            self.notes.append(said)


class Resident:
    """常駐している r10 の頭。**画面も音も持たない。**"""

    def __init__(self, workspace, *, judge=None, trail: Trail | None = None,
                 look: Callable[[], bytes | None] | None = None,
                 ask: Callable[..., Any] | None = None,
                 show: Callable[[Any], None] | None = None,
                 log: Callable[[str], None] | None = None,
                 tell: Callable[[str], None] | None = None,
                 approve: Callable[[str, str], bool] | None = None,
                 point: Callable[[str], Any] | None = None,
                 seek: Callable[[str], Any] | None = None,
                 hand_over: Callable[[Path, str], None] | None = None,
                 confirm_runs: bool = True,
                 ask_intent: bool = True,
                 clock: Callable[[], datetime] = datetime.now):
        self.workspace = workspace
        self.judge = judge
        self.trail = trail if trail is not None else Trail(workspace.root)
        self._look = look
        self._ask = ask
        self._show = show or (lambda _e: None)
        self.log = log or (lambda _m: None)
        # 人に言う（返事は待たない）／木を変える前に 1 回ずつ承認をもらう／
        # 3・2・1 で押す場所を教わる（:mod:`r10.agent.aftermath`）。
        self._tell = tell or (lambda _m: None)
        self._approve = approve
        self._point = point
        # 判定器に場所を探させ、人に「ここですか」と確かめる（D-059）。
        self._seek = seek
        # 止まったスキルを ChatGPT に直してもらう（クリップボードとエディタ、D-063）。
        self._hand_over = hand_over
        # 走らせる前に、何を走らせるかを人に見せて承認をもらう（D-057）。
        self.confirm_runs = confirm_runs
        # 木を歩く前に「走らせたいのか、作りたいのか」を決める（D-061）。
        self.ask_intent = ask_intent
        self.clock = clock
        self.errand: Errand | None = None

    # -- 依頼 ---------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self.errand is not None and self.errand.alive

    def begin(self, wav: bytes | None = None, png: bytes | None = None, *,
              said: str = "") -> Errand:
        """依頼を立てる。**聞こえた言葉を 1 行に書き留めて、人に見せる。**

        書き留めるのは判定のためではなく（判定には音をそのまま渡す）、
        **人が「r10 はこう受け取った」を見られるようにする**ため。取り違えて
        いたら、その場で強制終了できる。
        """
        errand = Errand(said=said, wav=wav, png=png, typed=bool(said))
        if not errand.said:
            errand.said = self.write_down(wav, png) or "（聞き取れませんでした）"
        self.errand = errand
        # 「きょう」には書き起こしも出す。判定器には渡さない（voice の印）。
        self.trail.add("errand", f"依頼: {errand.said}", voice=errand.voice_only)
        self._show(errand)
        return errand

    def write_down(self, wav: bytes | None, png: bytes | None = None) -> str:
        """聞こえた言葉を 1 行に。**画面は渡さない**（:mod:`r10.judge.hearing`）。

        「何をしてほしいと言っていますか」と画面つきで聞いていたころは、
        「Socia のログインをして」が「『プログラム』と『スキル』の説明を
        してほしい」になった。画面の言葉を拾い、聞いたことより思いついた
        ことを書く。起こすだけにさせる。
        """
        from r10.judge.hearing import transcribe

        try:
            return transcribe(self.judge, wav)[:SAID_LIMIT * 2]
        except Exception as exc:  # 書き留められなくても依頼は立てる
            self.log(f"judge  依頼を書き留められませんでした: {exc}")
            return ""

    def finish(self, why: str, *, kind: str = "done") -> None:
        if self.errand is None:
            return
        said = self.errand.said
        self.errand.finished = why or "終わり"
        self.trail.add(kind, f"依頼おわり: {said} — {why}",
                       voice=self.errand.voice_only)
        self.errand = None
        self._show(None)

    def stop(self) -> None:
        self.finish("人が止めました", kind="note")

    # -- いまどこにいるか ---------------------------------------------------

    def node_at(self, errand: Errand | None = None) -> "Node | None":
        errand = errand or self.errand
        if errand is None or errand.at is None:
            return None
        return self.node(Path(errand.at))

    def node(self, folder: Path) -> "Node":
        return Node(Path(folder), self.workspace.program(folder))

    def where(self, errand: Errand | None = None) -> str:
        errand = errand or self.errand
        if errand is None or errand.at is None:
            return ""
        try:
            rel = Path(errand.at).relative_to(self.workspace.programs_root)
        except ValueError:
            return str(errand.at)
        return " / ".join(rel.parts)

    def folder_at(self, errand: Errand | None = None) -> Path:
        errand = errand or self.errand
        if errand is None or errand.at is None:
            return self.workspace.programs_root
        return Path(errand.at)

    def children_of(self, here: "Node | None") -> list["Node"]:
        """この場から呼べるもの。**直下の子だけ。**

        プログラム（``program.r10`` のあるフォルダ）だけでなく、**ただの
        フォルダも出す**。実際の木では上の階層がただのフォルダだけで出来て
        いることがあり、プログラムしか見ないと**根から何も選べなくなる**。

            programs/codex/mind-atlas/毎日のレポート/program.r10
                     └ codex も mind-atlas も program.r10 を持たない

        これで「該当するものが無いので新しく作りますか」しか出てこなかった
        （利用者の報告）。人が管理画面で見ている木と、常駐が歩く木が別物に
        なっていた。中に何も無いフォルダは出さない——降りても行き止まる。
        """
        folder = Path(here.folder) if here is not None else self.workspace.programs_root
        out: list[Node] = []
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name)
        except OSError:
            return out
        for sub in entries:
            if not sub.is_dir() or sub.name.startswith((".", "_")):
                continue
            program = self.workspace.program(sub)
            if program is None:
                held = _held(sub, self.workspace)
                if not any(node.runnable and state.ready for node, state in held):
                    # 中が作りかけばかりのフォルダも、何を外したかは書き残す
                    for node, state in held:
                        if node.runnable and not state.ready:
                            self._left_out(node, state)
                    continue
            node = Node(sub, program)
            state = node.readiness(self.workspace.program)
            if not state.ready:
                # **作りかけは、頼まれて走らせる候補にしない**（D-066）。録った
                # ままの「自動投稿」を選び、1 手目の「0 を押す」で止まった。
                self._left_out(node, state)
                continue
            out.append(node)
        return out

    def _left_out(self, node: "Node", state) -> None:
        errand = self.errand
        if errand is None:
            return
        where = node.address(self.workspace.programs_root)
        if where in errand.drafts:
            return
        errand.drafts[where] = state.why()
        self.trail.add("note", f"作りかけなので候補にしません: {where}（{state.why()}）")

    def choices(self, errand: Errand | None = None) -> tuple[list[str], list[Act]]:
        errand = errand or self.errand
        assert errand is not None
        here = self.node_at(errand)
        labels: list[str] = []
        acts: list[Act] = []
        for child in self.children_of(here):
            if child.address(self.workspace.programs_root) in errand.excluded:
                continue
            labels.append(child.describe())
            acts.append(Act("enter", child))
        if here is not None and here.runnable:
            labels.append(f"ここ（{here.title}）を実行する")
            acts.append(Act("run", here.program))
        if errand.at is not None:
            labels.append(BACK)
            acts.append(Act("up"))
        else:
            labels.append(MAKE)
            acts.append(Act("make"))
        return labels, acts

    # -- 降りる -------------------------------------------------------------

    def walk(self) -> Act:
        """プログラムに着くか、行き止まるまで降りる。"""
        if self.errand is None:
            return Act("give_up", why="依頼がありません")
        errand = self.errand
        if self.ask_intent and not errand.intent and self.judge is not None:
            errand.intent = self.intent()
            if self.errand is not errand or not self.busy or not errand.intent:
                return Act("stop")
            if errand.intent == WANT_MAKE:
                # **作りたいなら、木を歩かない。** 作成モードが最初に、使える
                # ものが既にあるかを探す（creation.find_skill）。
                return Act("make", why="新しく作ってほしいという依頼です")
        for _ in range(MAX_STEPS):
            act = self.advance()
            # **止められた依頼は、どの手も返さない。** 判定の途中で強制終了
            # されても、判定器の答はあとから返ってくる。それを受けて走らせる
            # 道が残っていた（外部のレビューで再現、D-057）。
            if self.errand is not errand or not self.busy:
                return Act("stop")
            if act.kind == "run":
                problems = self.setup_problems(act.program)
                if problems:
                    return self._cannot_start(act, problems)
            if act.kind == "run" and self.confirm_runs:
                act = self.confirm_run(act)
                if self.errand is not errand or not self.busy:
                    return Act("stop")
            if act.terminal:
                return act
        return Act("give_up", why="降りすぎました。木が深すぎます")

    def intent(self) -> str:
        """依頼の種類。**走らせたいのか、作りたいのか。** 止められたら空。

        「X の自動投稿機能を作りたい」を、木の中から走らせるものを探す話と
        して扱い、名前に「音声」「自動化」の入った無関係なプロジェクトを
        選んで走らせかけた（D-061）。歩き出す前に分ける。判定器の差が
        :data:`INTENT_MARGIN` に届かなければ、人に 1 回聞く。
        """
        errand = self.errand
        if errand is None:
            return ""
        if self.judge is not None:
            decision = self.judge.choose(
                f"{self.request_line()}\n利用者は r10 に何をしてほしいと言っていますか。",
                [WANT_RUN, WANT_MAKE], context=self.context(errand),
                audio=self.voices(), margin=INTENT_MARGIN, kind="依頼の種類")
            if self.errand is not errand:
                return ""
            if not decision.ask and decision.choice in (WANT_RUN, WANT_MAKE):
                self.trail.add("note", f"依頼の種類: {decision.choice}（{decision.reason}）")
                return decision.choice
        reply = self.ask(f"「{errand.said}」は、どちらですか？", [WANT_RUN, WANT_MAKE],
                         note="聞き取った依頼が違っていたら、強制終了してもう一度話して"
                              "ください。")
        if reply is None or getattr(reply, "stopped", False):
            self.stop()
            return ""
        choice = getattr(reply, "choice", "")
        if choice in (WANT_RUN, WANT_MAKE):
            return choice
        errand.remember(_said(reply))
        return WANT_RUN

    def confirm_run(self, act: Act) -> Act:
        """**選んだものを見せて、承認されるまで走らせない**（D-057）。

        判定器は迷っていなくても間違える。「そしあにログインして」で、ログイン
        のあとに日次処理まで呼ぶプロジェクトを差 4.98 で選び、そのまま走った。
        だから、どこの何を、何を呼んで走らせるのかを見せてから走らせる。

        「違う」と言われたら、その階層で**どれが正しかったか**を聞き、そこに
        覚える（実行のあとの道 A と同じ。まだ走らせていないので文だけ違う）。
        """
        from r10.agent import aftermath

        errand = self.errand
        if errand is None or act.program is None:
            return act
        node = self.node(Path(getattr(act.program, "folder", errand.ran)))
        where = node.address(self.workspace.programs_root).replace("/", " / ")
        steps = node.steps(limit=8)
        inputs = node.inputs()
        # 窓に出すのは**人が判断できるもの**だけ。候補の札をそのまま「理由」と
        # して貼っていたころは、何を根拠に選んだのかが読めなかった（D-061）。
        lines = [f"r10 が受け取った依頼: 「{errand.said}」"]
        does = node.purpose()
        lines.append(f"このプログラムがすること: {does or '（説明がありません）'}")
        if steps:
            lines.append("呼ぶスキル: " + " → ".join(steps))
        if inputs:
            lines.append("入力: " + "、".join(inputs))
        why = self._why(node)
        if why:
            lines.append(f"選んだ理由（判定器）: {why}")
        latest: dict[str, Any] = {}
        for level, decision in errand.path:  # 戻って選び直した階層は、最後の比べ方
            latest[level] = decision
        compared = [(level, _rivals(decision)) for level, decision in latest.items()]
        compared = [(level, rivals) for level, rivals in compared if rivals]
        if not compared:
            rivals = _rivals(getattr(act, "decision", None))
            compared = [(self.where(errand) or "ここ", rivals)] if rivals else []
        for level, rivals in compared:
            lines.append(f"比べた候補と点数（{level}）: " + "　".join(rivals))
        if errand.drafts:
            lines.append("作りかけなので候補にしなかったもの: "
                         + "、".join(errand.drafts))
        proposed = self.propose_inputs(act.program)
        if proposed:
            lines.append("入力（依頼から聞き取った案。走らせるときに確かめます）: "
                         + "、".join(f"{name} → {item.shown}"
                                    for name, item in proposed.items()))
        lines.append("違うものなら「違う。選び直す」、木に無いなら「新しく作りたい」。"
                     "教わったことは、この階層に覚えます。")
        self._show(errand)
        reply = self.ask(f"{where} を実行します。よいですか？",
                         [RUN_IT, NOT_IT, MAKE_NEW], note="\n".join(lines))
        if reply is None or getattr(reply, "stopped", False):
            self.stop()
            return Act("stop")
        if getattr(reply, "choice", "") == RUN_IT:
            self.trail.add("approve", f"{where} を実行することにしました")
            return act
        if getattr(reply, "choice", "") == MAKE_NEW:
            self.trail.add("reject", f"{where} ではなく、新しく作ることにしました")
            errand.ran = None
            return Act("make", why="人が「新しく作りたい」を選びました")
        if _anything(reply):
            errand.remember(_said(reply))
        self.trail.add("reject", f"{where} は違うと言われました")
        return aftermath.recover_way(self, aftermath.Report(where, "not_run"),
                                     before_run=True)

    def setup_problems(self, program) -> list[str]:
        """走らせる前に分かる「始められない理由」。無ければ空。

        アカウントを選ぶ入力があるのに、そのサービスのアカウントが 1 つも
        登録されていなければ、走らせても入力の窓で止まるだけ。走らせてから
        止まり、「なぜ済んでいないか」を判定器に聞いて「相手側の問題」と
        答えていた（利用者の報告、D-067）。
        """
        from r10 import accounts
        from r10.agent import inputs

        out: list[str] = []
        for name, ask in inputs.wanted(program):
            if ask.kind == "account" and not accounts.for_platform(ask.arg):
                out.append(f"「{name}」: {accounts.missing_message(ask.arg)}")
        return out

    def _cannot_start(self, act: Act, problems: list[str]) -> Act:
        """始められないことを言って、依頼を閉じる。判定器には聞かない。"""
        node = self.node(Path(getattr(act.program, "folder", "")))
        where = node.address(self.workspace.programs_root).replace("/", " / ")
        why = f"{where} を走らせようとしましたが、始められません。\n" + "\n".join(problems)
        self.trail.add("note", why.replace("\n", " "))
        self.tell(why)
        self.finish("始められませんでした", kind="failed")
        return Act("done", why=why)

    def propose_inputs(self, program) -> dict:
        """依頼から入力の案を作る（:mod:`r10.agent.inputs`）。同じプログラムなら 1 回だけ。"""
        from r10.agent import inputs

        errand = self.errand
        if errand is None or program is None:
            return {}
        key = str(getattr(program, "folder", ""))
        if errand.proposed_for != key:
            errand.proposed = inputs.propose(self, program) if inputs.wanted(program) else {}
            errand.proposed_for = key
        return dict(errand.proposed)

    def proposal(self, name: str):
        """走らせている最中に聞かれた入力の案。依頼から走らせたものでなければ None。

        走らせる前の確かめ（confirm_run）を通らずに走ったもの（実行のあとの
        選び直しなど）でも、ここで作る。
        """
        errand = self.errand
        if errand is None or errand.ran is None:
            return None
        program = self.workspace.program(Path(errand.ran))
        return self.propose_inputs(program).get(name)

    def _why(self, node) -> str:
        """判定器に、これを選んだ理由を 1 文で言わせる。書けなければ空。"""
        if self.judge is None or self.errand is None:
            return ""
        try:
            got = self.judge.write(
                f"{self.request_line()}\nこの依頼のために「{node.describe()}」を"
                "選びました。依頼のどこと、このプログラムのどこが合うと考えたかを"
                "1 文で書いてください。合わないと思うなら「合わない」と書いてください。"
                "条件: 50 文字以内。前置きを書かない。",
                audio=self.voices(), limit=80)
        except Exception as exc:  # noqa: BLE001 - 理由が書けなくても聞ける
            self.log(f"judge  理由を書けませんでした: {exc}")
            return ""
        lines = (got or "").strip().splitlines()
        return lines[0].strip("「」\"' 　")[:80] if lines else ""

    def advance(self) -> Act:
        """1 階層ぶん。**降りるたびに画面を見て、人に見せる。**"""
        errand = self.errand
        if errand is None:
            return Act("give_up", why="依頼がありません")
        if self.judge is None:
            return Act("give_up", why="判定器がありません")

        labels, acts = self.choices(errand)
        if not [a for a in acts if a.kind in ("enter", "run")]:
            return Act("give_up", why=(
                "ここから呼べるものがありません"
                if errand.at is not None else
                "この木には、依頼を処理できるものがありません"))

        png = self.screen()
        decision = self.judge.choose(
            self._question(errand), labels, context=self.context(errand),
            images=[png] if png else (),
            audio=[errand.wav] if errand.wav else (),
            kind=f"{self.where(errand) or '根'} で次を選ぶ")
        if self.errand is not errand or not errand.alive:
            return Act("stop")  # 判定の間に止められた

        if decision.ask:
            # **問いは r10 が組む。判定器に書かせない。** 書かせると、選択肢の
            # 説明やその日の記録にある言葉を拾って「『プログラム』と『スキル』
            # の違いは？」のような、依頼と関係のない問いが出た（利用者の報告）。
            # 迷った候補をそのまま押せる形で並べ、押されたらそれで決める。
            reply = self.ask(
                f"「{errand.said}」は、どれのことですか？", labels,
                note=f"聞き取った依頼: 「{errand.said}」（違っていたら強制終了して、"
                     "もう一度話してください）\n"
                     "どれでもなければ、下の欄に言葉で足してください。")
            if reply is None or getattr(reply, "stopped", False):
                self.stop()
                return Act("stop")
            picked = getattr(reply, "choice", "")
            if picked in labels:
                errand.remember(f"「{picked}」を人が選んだ")
                return self.take(acts[labels.index(picked)], decision)
            errand.remember(_said(reply))
            decision = self.judge.choose(
                self._question(errand, reply), labels, context=self.context(errand),
                images=[getattr(reply, "png", None) or png] if (
                    png or getattr(reply, "png", None)) else (),
                audio=_voices(errand, reply),
                allow_ask=False,
                kind=f"{self.where(errand) or '根'} で次を選ぶ（返事のあと）")

        if decision.index < 0:  # 選ばずに返ってきた。黙って最後を選ばない
            return Act("give_up", why=decision.reason or "決められませんでした")
        if errand.at is None and not self._convincing(decision, labels):
            return self._confirm_root(errand, labels, acts, decision)
        return self.take(acts[decision.index], decision)

    def _convincing(self, decision, labels: list[str]) -> bool:
        """1 位が「どれでもない」を十分に上回っているか。

        根での選択は**歩き全体を決めてしまう**ので、ここだけ厳しく見る。
        深い階層では BACK（上に戻る）が同じ役目をするから、同じ検査は要らない。
        """
        scores = decision.scores or {}
        best = labels[decision.index] if 0 <= decision.index < len(labels) else ""
        if best not in scores or MAKE not in scores:
            return True
        return scores[best] - scores[MAKE] >= MAKE_GAP

    def _confirm_root(self, errand: Errand, labels: list[str], acts: list[Act],
                      decision) -> Act:
        """「これなの？ もっと聞かせて」——確かめてから進む（利用者の指示）。

        人が「それです」と言えばそのまま進み、「ちがう」と言えば作る話にし、
        説明を足してくれたら**同じ階層でもう一度選び直す**。
        """
        best = labels[decision.index]
        reply = self.ask(f"「{errand.said}」は、{best} のことですか？",
                         [SURE, ELSE],
                         note="ちがうなら、もっと詳しく話してもらえれば探し直します。")
        if reply is None or getattr(reply, "stopped", False):
            self.stop()
            return Act("stop")
        choice = getattr(reply, "choice", "")
        if choice == SURE:
            return self.take(acts[decision.index], decision)
        if choice == ELSE:
            return Act("make", why="人が「新しく作る」を選びました")
        errand.remember(_said(reply))
        if not _anything(reply):
            return Act("make", why="どれでもないようです")
        again = self.judge.choose(
            self._question(errand, reply), labels, context=self.context(errand),
            images=[getattr(reply, "png", None)] if getattr(reply, "png", None) else (),
            audio=_voices(errand, reply),
            allow_ask=False, kind="根で次を選ぶ（聞き直したあと）")
        if again.index < 0:
            return Act("make", why="聞き直しても決まりませんでした")
        return self.take(acts[again.index], again)

    def take(self, act: Act, decision=None) -> Act:
        why = getattr(decision, "reason", "")
        if decision is not None and self.errand is not None and act.kind in ("enter", "run"):
            self.errand.path.append((self.where(self.errand) or "いちばん上", decision))
        if act.kind == "enter":
            node = act.program  # enter が運ぶのは Node
            if node.runnable:
                if self.errand is not None:
                    self.errand.ran = Path(node.folder)
                    self._show(self.errand)  # 帯と木に「これを走らせる」を出す
                return Act("run", node.program, why=why, decision=decision)
            self.descend(node)
            return Act("again")
        if act.kind == "up":
            self.ascend()
            return Act("again")
        return Act(act.kind, act.program, why=why, decision=decision)

    def descend(self, node) -> None:
        errand = self.errand
        assert errand is not None
        errand.at = Path(getattr(node, "folder", node))
        self.log(f"walk   {self.where(errand)} に降りました")
        self.trail.add("walk", f"{self.where(errand)} に降りた")
        self._show(errand)

    def ascend(self) -> None:
        """ひとつ上に戻る。**戻った枝は、この依頼の間ずっと外す。**"""
        errand = self.errand
        assert errand is not None
        leaving = self.node_at(errand)
        if leaving is None:
            return
        errand.excluded.add(leaving.address(self.workspace.programs_root))
        name = leaving.title
        parent = Path(leaving.folder).parent
        errand.at = None if parent == self.workspace.programs_root else parent
        self.log(f"walk   {name} は違ったので戻りました")
        self.trail.add("walk", f"{name} は違ったので戻った（この依頼の間は外す）")
        self.remember_dead_end(leaving)
        self._show(errand)

    def remember_dead_end(self, leaving) -> None:
        """戻ったことをナレッジに残す。**承認は要らない**（D-052）。

        残さないと、次の依頼でまた同じ枝に潜って同じ距離を引き返す。ただし
        **判定器が正しい枝を誤って捨てた**ときもそのまま残るので、「きょう」
        から消せるようにしてある。
        """
        from r10.agent import knowledge

        errand = self.errand
        if errand is None or self.judge is None:
            return
        parent = Path(leaving.folder).parent
        if knowledge.refusal(self.workspace.root, parent):
            return
        said = ("（声で依頼しました。音声を聞いてください）" if errand.voice_only
                else f"「{errand.said}」")
        try:
            got = self.judge.write(
                DEAD_END.format(said=said, name=leaving.title),
                audio=[errand.wav] if errand.voice_only else (), limit=100)
        except Exception as exc:
            self.log(f"judge  書き留められませんでした: {exc}")
            return
        lines = (got or "").strip().splitlines()
        text = lines[0].strip("「」\"' 　") if lines else ""
        if not text:
            return
        note = knowledge.add(parent, f"（歩いて分かったこと）{errand.said}", text,
                             by="slm")
        self.trail.add("teach", f"{_shown(self.workspace.root, parent)}: {text}",
                       by="slm", folder=str(parent),
                       at=note.at.isoformat(timespec="seconds"))
        knowledge.compact(self.judge, parent)

    # -- 外とのやりとり -----------------------------------------------------

    def screen(self) -> bytes | None:
        """いまの画面。**撮れなくても依頼は進める。**"""
        if self._look is None:
            return self.errand.png if self.errand else None
        try:
            return self._look()
        except Exception as exc:
            self.log(f"look   画面を撮れませんでした: {exc}")
            return None

    def ask(self, question: str, choices=(), note: str = "",
            picture: bytes | None = None):
        """人に聞く。``picture`` があれば一緒に見せる（録ったときの絵など）。"""
        if self._ask is None:
            return None
        if picture:
            return self._ask(question, list(choices), note, picture=picture)
        return self._ask(question, list(choices), note)

    def tell(self, message: str) -> None:
        self._tell(message)

    def approve(self, title: str, detail: str) -> bool:
        """木を変える前の承認。**聞く相手がいなければ、変えない。**"""
        if self._approve is None:
            return False
        return bool(self._approve(title, detail))

    def point(self, why: str):
        """3・2・1 で押す場所を教わる。教われなければ None。"""
        if self._point is None:
            return None
        return self._point(why)

    def seek(self, what: str):
        """判定器に ``what`` の場所を探させる。人が「ここだ」と言えば Draft。"""
        if self._seek is None:
            return None
        return self._seek(what)

    @property
    def can_seek(self) -> bool:
        return self._seek is not None

    @property
    def can_hand_over(self) -> bool:
        return self._hand_over is not None

    def hand_over(self, file: Path, text: str) -> None:
        if self._hand_over is not None:
            self._hand_over(Path(file), text)

    def voices(self, reply=None) -> list[bytes]:
        """判定器に渡す声。依頼が声なら依頼の声、返事が声なら返事の声も。"""
        return _voices(self.errand, reply) if self.errand is not None else []

    def request_line(self) -> str:
        """判定器の問いに入れる「依頼」の書き方。**声だけなら文字を入れない**（D-055）。"""
        errand = self.errand
        if errand is None:
            return ""
        if errand.voice_only:
            return "利用者は声で依頼しました（音声をよく聞いてください）。"
        return f"利用者の依頼:「{errand.said}」"

    # -- 判定器に渡す事情 ---------------------------------------------------

    def _question(self, errand: Errand, reply=None) -> str:
        """選ばせる問い。**声だけの依頼なら、依頼の文字は入れない。**

        書き起こしを「参考」として添えていたころも、判定器は聞き違えた文字
        （「小シアのログイン」）に引っぱられうる。人が打っていない文字は
        渡さず、音だけで聞かせる（利用者の指示、D-055）。
        """
        where = self.where(errand) or "いちばん上"
        step = (f"いま {where} にいます。この依頼を処理するには、次のどれに"
                "進むべきですか。")
        if not errand.voice_only:
            return f"利用者の依頼:「{errand.said}」\n{step}"
        if getattr(reply, "wav", None):
            return ("利用者は声で依頼しました。音声は 2 つあります。1 つ目が依頼、"
                    "2 つ目は r10 の問いへの返事です。よく聞いてください。\n" + step)
        return "利用者は声で依頼しました。音声をよく聞いてください。\n" + step

    def context(self, errand: Errand | None = None):
        from r10.agent import knowledge
        from r10.judge.prompt import Context as JudgeContext

        errand = errand or self.errand
        variables: dict[str, str] = {}
        note = ""
        if errand is not None:
            if not errand.voice_only:
                variables["依頼"] = errand.said
            if errand.excluded:
                variables["入ってみて違った場所"] = "、".join(sorted(errand.excluded))
            note = "\n".join(errand.notes)
        return JudgeContext(
            now=now_line(self.clock()),
            where=self.where(errand) or "（いちばん上）",
            trail=self.trail.lines(),
            knowledge=knowledge.gather(self.workspace.root, self.folder_at(errand)),
            variables=variables,
            note=note)

    # -- 時刻で動く ---------------------------------------------------------

    def due(self, now: datetime | None = None) -> tuple[list[Any], list[Any]]:
        """予定の時刻が来たもの。**判定器は通さない。**"""
        from r10.studio.history import load_records
        from r10.studio.timer import due_now

        now = now or self.clock()
        return due_now(self.workspace.programs, load_records(self.workspace.root), now)


def _rivals(decision, limit: int = 3) -> list[str]:
    """判定器が比べた候補と点数（上から ``limit`` 件）。名前だけを短く。"""
    scores = dict(getattr(decision, "scores", None) or {})
    if not scores:
        return []
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
    return [f"{name.split(' — ')[0][:16]} {value:+.1f}" for name, value in ranked]


def _holds_programs(folder: Path, workspace=None) -> bool:
    """この下のどこかに**使える**プログラムがあるか。無いフォルダには降りない。

    作りかけのプロジェクト（骨組み・録ったまま・書きかけのスキルを呼ぶ）しか
    無いフォルダは、降りても走らせるものが無い。前の依頼で作られかけたフォルダ
    が次の依頼を引き寄せた（D-061）。作りかけの見分けは :mod:`r10.readiness`
    （D-066）。
    """
    from r10.studio.model import PROGRAM_FILE

    if workspace is None:
        try:
            return any(True for _ in folder.rglob(PROGRAM_FILE))
        except OSError:
            return False
    return any(node.runnable and state.ready for node, state in _held(folder, workspace))


def _held(folder: Path, workspace) -> list[tuple["Node", Any]]:
    """この下にあるプログラムと、それぞれが使えるか。"""
    from r10.studio.model import PROGRAM_FILE

    try:
        files = sorted(folder.rglob(PROGRAM_FILE))
    except OSError:
        return []
    out: list[tuple[Node, Any]] = []
    for file in files:
        program = workspace.program(file.parent)
        if program is None:
            continue
        node = Node(file.parent, program)
        out.append((node, node.readiness(workspace.program)))
    return out


def _voices(errand: Errand, reply) -> list[bytes]:
    """選び直すときに渡す声。**依頼の声は落とさない。**

    返事の声だけを渡していたころは、返事で「そっち」と言われると、何の
    依頼だったのかが判定器から消えていた。
    """
    return [wav for wav in (errand.wav, getattr(reply, "wav", None)) if wav]


def _said(reply) -> str:
    describe = getattr(reply, "describe", None)
    return describe() if callable(describe) else str(reply)


def _anything(reply) -> bool:
    """何か手がかりを足してくれたか。空の「送る」は「どれでもない」。"""
    return bool(getattr(reply, "text", "") or getattr(reply, "wav", None)
                or getattr(reply, "png", None))


def _shown(root: Path, folder: Path) -> str:
    try:
        return Path(folder).relative_to(root).as_posix()
    except ValueError:
        return str(folder)
