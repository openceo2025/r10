"""ループそのもの — 見る・決める・予告する・やる・確かめる・覚える（D-072、D-074）。

画面・手・人との窓口は外から渡す。テストでは台本の目と ``Hands(dry=True)``
と台本の窓口で回り、本物の画面にも手にも触らない。

人との窓口（:class:`Window`）は、いまはペット（:mod:`r10.pet`）。ループは
**別の糸で**回るので、窓口の関数はどれも糸をまたいで呼ばれる。

決まりは少なくしてある。

* 一手ごとに画面を見る。何を見ているか（画面全体・拡大している範囲・確かめている
  点）は、そのつど人に見せる（:meth:`Window.look`）
* **どの一手も、やる前に予告する**（:meth:`Window.announce`。何を・どこで・なぜ）。
  人は「そのまま」「違う」「止める」を選べる。一手ずつ確かめるモードなら、人が
  「やって」と言うまで待つ。やった一手は記録帳に残す（:meth:`Window.record`）
* 一時停止できる（:meth:`Window.hold`）。止めずに待たせて、話して、続けさせる
* 前の一手が効いたかは、次の一手を決めるときに一緒に答えさせる（``was``）。ただし
  **押す前と後で画面が変わっていなければ、うまくいったとは扱わない**
* 何かをやって画面が変わったら、次の一手を決める前に**「頼まれたことはもう済んだか」
  を 2 択で聞く**。基準（``finished_margin``）はロードセットごとに測って決める
* 取り消せない一手（``risky``）だけは、人の「はい」を待つ
* 人が途中で言ったこと・クリックで指した場所は、次の一手の前に渡す／押す
* **場所を絵で覚えるのは、人が教えた・人が確かめた場所だけ**
* 歯止め: 同じところを 3 回続けて押そうとしたら／同じ一手が 3 回続けて効かなかったら
  ／同じ向きに 3 回続けてスクロールしたら、人に聞く。人が答えたら数え直す
* 前の依頼の流れ（``earlier``、「続き」のとき）と、人とのさっきまでの話（``talk``）を
  次の一手を決めるときに渡す

最後の歯止めと予告・記録帳・一時停止・話の持ち越しは、2026-10-04 の実地から入れた
（D-073、D-074）。
"""

from __future__ import annotations

from r10.loop.learning import retrieve, compact_state, atomic_json, RetrievalBudgetExceeded

import io
import os
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, NamedTuple, Protocol, Sequence

from r10.judge.backend import JudgeUnavailable
from r10.loop import moves as M
from r10.loop.brain import Brain
from r10.loop.change import changed
from r10.loop.memory import CONFIRMED, TAUGHT, Memory, key_of
from r10.loop.pointer import Pointer, Spot, png_of
from r10.loop.task import TaskContext, place_context

MAX_STEPS = 40
SETTLE = 0.8  # 一手のあと、画面が落ち着くまで待つ秒
HISTORY = 16  # モデルに渡す、この依頼の流れの行数
EARLIER = 8  # 「続き」のとき渡す、前の依頼の流れの行数
STUCK = 3  # 同じ一手がこの回数続けて効かなければ／同じところを押そうとしたら人に聞く
SPIN = 3  # 同じ向きにこの回数続けてスクロールしたら人に聞く
NEAR = 16  # 押す点がこれ（px）より近ければ「同じところ」
DOUBTFUL = -0.5  # 押す場所の確かめがこれより「いいえ」寄りなら、人に聞く
# 「もう済んでいる」がこれ（nats）以上の差で勝ったら終わる。モデルで違う（gemma-4-E4B は
# 途中でも 1.0〜1.3 を出し、Qwen3.6 は済んでいても 1.2 ほど）。ロードセットとクリック性能
# テストの「済んだかの見分け」で決める（D-074）。これは何も決まっていないときの値
FINISHED = 2.0
# モデルが「済んだ」と言っても、済んだかの 2 択で「まだ」がこれ以上の差で勝てば、終わらずに見直す。
# 2026-10-04、Codex が前に出ていないのに 1 手目で「もう前に出ている」と言って終わった。
# 済んだかの見分け（クリック性能テスト）では、まだの場面はどれも 0.65 以上の差で「まだ」だった
NOT_DONE = 0.5
UNCHANGED = "変わらなかった（押す前と後で画面が変わっていない）"
HUMAN = "人が教えた場所"  # 人が決めた場所の Spot.how
GO, SKIP, HALT = "go", "skip", "stop"  # 予告への人の答え
# 予告のあいだに人が「ここから違う」と言い直した: この一手はやめ、聞き直さずに考え直す
# （人の言葉は一言として次の一手に渡っている）
RETHINK = "rethink"

# 人の窓口の顔
THINK, ACT, ASKING, HAPPY, OOPS, IDLE = "think", "act", "ask", "happy", "oops", "idle"


@dataclass(frozen=True)
class Plan:
    """これからやる一手（人に予告する形）。"""

    step: int
    do: str  # click / double_click / right_click / drag / scroll / type / key / wait
    line: str  # 人が読む 1 行（「『保存』ボタンを右クリックします」）
    why: str = ""  # モデルの think
    point: tuple[int, int] | None = None  # 押す・回す場所（画面の座標）
    to: tuple[int, int] | None = None  # ドラッグの行き先
    direction: str = ""  # スクロールの向き
    text: str = ""  # 打つ文字
    keys: str = ""  # 押すキー
    by: str = "R10"  # R10 / 人
    amount: int = 0  # スクロールの量（目盛り）


@dataclass
class Step:
    """記録帳の 1 行。同じ ``n`` でもう一度渡すと、結果を書き足したもの。"""

    n: int
    line: str
    do: str
    by: str = "R10"
    point: tuple[int, int] | None = None
    outcome: str = ""
    crop: bytes = b""  # 押す場所の周りの絵（PNG）


class Window(Protocol):
    """人との窓口。ループの糸から呼ばれる。"""

    def show(self, mood: str, text: str = "") -> None:
        """顔と吹き出しを変える。"""

    def look(self, frame: "Frame", area: tuple[int, int, int, int] | None = None,
             note: str = "") -> None:
        """いま見ているもの（画面と、注目している範囲。範囲は画面の座標）。"""

    def announce(self, plan: Plan) -> str:
        """一手をやる前に予告する。人の答え（GO / SKIP / HALT）を返す。"""

    def record(self, step: Step) -> None:
        """記録帳に一手を足す（同じ番号なら書き足す）。"""

    def ask(self, question: str, *, can_point: bool = False) -> str | None:
        """人に聞いて答えを待つ。止められたら None。

        人はいつでもクリックで場所を指して答えられる。そのときの答えは
        「(x, y)」の形で返す（:func:`pointed`）。``can_point`` は「どこにありますか」
        と場所そのものを聞いているときに立つ。
        """

    def confirm(self, text: str, spot: Spot | None = None) -> bool:
        """取り消せない一手・自信の無い場所の前に、はい／いいえを待つ。"""

    def hold(self) -> bool:
        """一時停止しているあいだ待つ。止められたら False。"""

    def stopped(self) -> bool:
        """人が止めたか。"""

    def remarks(self) -> list[str]:
        """走っている間に人が言ったこと（取り出したら消える）。

        クリックで指した場所は「(x, y)」の形で入っている。ループはそこを押す。
        """


@dataclass
class Frame:
    image: Any
    origin: tuple[int, int] = (0, 0)


@dataclass
class Done:
    """1 つの依頼の終わり方。"""

    status: str  # done / stopped / gave_up / error
    report: str
    steps: int
    errand: str
    history: list[str] = field(default_factory=list)  # 「続き」で次の依頼に渡す流れ
    request: str = ""  # 人の訂正を含む依頼。「続き」で元の対象へ戻らないために持つ


@dataclass
class _Line:
    """この依頼の流れの 1 行。前の一手の結果をあとから書き足せる。"""

    text: str
    move: M.Move | None = None
    outcome: str = ""
    spot: Spot | None = None
    frame: Frame | None = None  # 一手をやる前の画面（あとで比べる）
    step: Step | None = None  # 記録帳の行（結果を書き足すため）

    def render(self) -> str:
        return f"{self.text} → {self.outcome}" if self.outcome else self.text


@dataclass
class Agent:
    brain: Brain
    pointer: Pointer
    memory: Memory
    window: Window
    eyes: Callable[[], Frame]
    hands: Any  # r10.input.Hands
    max_steps: int = MAX_STEPS
    # Owner-requested normal default. Set R10_COMPACT_MEMORY=0 only to compare the legacy path.
    compact_memory: bool = field(default_factory=lambda: os.environ.get("R10_COMPACT_MEMORY", "1") != "0")
    settle: float = SETTLE
    sleep: Callable[[float], None] = time.sleep
    finished_margin: float = FINISHED
    lines: list[_Line] = field(default_factory=list)
    wanted: str = ""  # モデルがいちばん最近押そうとしたもの（人が指した場所の名前にする）
    here: dict[str, tuple[int, int]] = field(default_factory=dict)  # この依頼で教わった場所
    here_context: dict[str, tuple] = field(default_factory=dict)
    task: TaskContext | None = field(default=None, init=False)
    earlier: list[str] = field(default_factory=list)  # 前の依頼の流れ（続きのとき）
    talk: list[str] = field(default_factory=list)  # 人とのさっきまでの話
    count: int = 0  # 記録帳の番号
    checked: tuple[bool, float] | None = None  # この手番で聞いた「済んだか」（済んだ, 差）
    doubted: int = 0  # 「済んだ」と言ったのに、見直すとまだだった回数

    def run(self, request: str, *, earlier: Sequence[str] = (),
            talk: Sequence[str] = ()) -> Done:
        errand = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.lines, self.wanted, self.here, self.count = [], "", {}, 0
        self.here_context = {}
        self.task = TaskContext(request)
        self.doubted = 0
        self.earlier, self.talk = list(earlier), list(talk)
        self.memory.write("request", errand=errand, text=request,
                          model=self.brain.describe(), resumed=bool(earlier) or None)
        self.window.show(THINK, "画面を見ています")
        step = 0
        try:
            while step < self.max_steps:
                if self.window.stopped() or not self.window.hold():
                    return self._end(errand, "stopped", "止めました", step)
                if not self._take_remarks(errand):
                    return self._end(errand, "stopped", "止めました", step)
                step += 1
                self.checked = None
                revision = self.task.revision
                current_request = self.task.render()
                frame = self.eyes()
                screen = self.memory.save_screen(frame.image, errand, step)
                self.window.look(frame, None, "画面を見ています")
                png = png_of(frame.image, getattr(self.pointer, "shown", 0) or 1280)
                moved = self._screen_moved(frame)
                if moved is False:
                    self._unchanged(errand)  # 決める前に、画面が変わっていないと伝える
                finished = moved and self._finished(png, current_request, errand)
                verdict = self._refresh(revision, errand)
                if verdict == HALT:
                    return self._end(errand, "stopped", "止めました", step)
                if verdict == RETHINK:
                    continue
                if finished:
                    self._set_outcome(self._last_done(), M.WAS[0], errand)
                    report = "済みました" if self.task.updates else f"済みました（{request}）"
                    return self._end(errand, "done", report, step)
                self.window.show(THINK, "次の一手を考えています")
                checkpoint = compact_state(current_request, revision, self._history(), screen, step)
                atomic_json(self.memory.folder / "episodes" / errand / "checkpoint.json",
                            {"schema_version": 1, "state": json.loads(checkpoint)})
                tree = self.memory.tree()
                history = self._history()
                if self.compact_memory:
                    try:
                        knowledge = retrieve(tree, current_request)
                    except RetrievalBudgetExceeded as error:
                        knowledge = tree.render()
                        self.memory.write("compact_context_fallback", errand=errand, reason=str(error))
                    else:
                        history = [checkpoint]
                else:
                    knowledge = tree.render()
                thought = self.brain.decide(png, current_request, knowledge,
                                            history, self._taught(frame), self.talk)
                move = thought.move
                if move.points:
                    self.wanted = move.target
                self.memory.write("move", errand=errand, step=step, move=move.as_json(),
                                  raw=thought.raw, screen=screen, request_revision=revision)
                verdict = self._refresh(revision, errand)
                if verdict == HALT:
                    return self._end(errand, "stopped", "止めました", step)
                if verdict == RETHINK:
                    continue
                self._settle_last(move, errand, moved)
                if move.do == M.DONE:
                    finished = self._really_done(png, current_request, errand, move.report)
                    verdict = self._refresh(revision, errand)
                    if verdict == HALT:
                        return self._end(errand, "stopped", "止めました", step)
                    if verdict == RETHINK:
                        continue
                    if finished:
                        if self.checked and self.checked[0] and self.checked[1] >= self.finished_margin:
                            self._set_outcome(self._last_done(), M.WAS[0], errand)
                        return self._end(errand, "done", move.report or "終わりました", step)
                    if self.window.stopped():
                        return self._end(errand, "stopped", "止めました", step)
                    continue
                if move.do == M.ASK:
                    if not self._consult(move.question, errand):
                        return self._end(errand, "stopped", "止めました", step)
                    continue
                if self._stuck(move):
                    if not self._consult(f"{move.line()} がうまくいきません。どうすればいいですか？",
                                         errand):
                        return self._end(errand, "stopped", "止めました", step)
                    continue
                if self._spinning(move):
                    if not self._consult(
                            f"同じ向きに {SPIN} 回スクロールしました。探しているものは見つかり"
                            "ましたか？ 続けるなら、どうすればいいか教えてください", errand):
                        return self._end(errand, "stopped", "止めました", step)
                    continue
                self.window.show(ACT, move.think or move.line())
                if move.risky:
                    approved = self.window.confirm(
                        f"取り消せない操作です。{move.line()} をしてもいいですか？")
                    verdict = self._refresh(revision, errand)
                    if verdict == HALT:
                        return self._end(errand, "stopped", "止めました", step)
                    if verdict == RETHINK:
                        continue
                    if not approved:
                        self.lines.append(_Line(f"人が止めた: {move.line()}"))
                        self.memory.write("refused", errand=errand, step=step, move=move.line())
                        if not self._consult("では、どうしますか？", errand):
                            return self._end(errand, "stopped", "止めました", step)
                        continue
                result = self._perform(move, frame, errand, step)
                if result == HALT or self.window.stopped():
                    return self._end(errand, "stopped", "止めました", step)
                if result == GO:
                    self.sleep(self.settle)
            return self._end(errand, "gave_up",
                             f"{self.max_steps} 手やっても終わりませんでした", step)
        except JudgeUnavailable as exc:  # 頭（llama-server）が落ちて、立て直せなかった
            first = (str(exc).splitlines() or [""])[0]
            return self._end(errand, "error",
                             f"頭（モデル）につながらなくなりました。右クリックの「頭（ロードセット）」"
                             f"から起こし直してください（{first}）", step)
        except Exception as exc:  # noqa: BLE001 - 何が起きても人に言って終わる
            return self._end(errand, "error", f"止まりました: {exc}", step)

    def _history(self) -> list[str]:
        """モデルに渡す流れ。「続き」なら、前の依頼の流れを頭に付ける。"""
        now = [line.render() for line in self.lines[-HISTORY:]]
        if not self.earlier:
            return now
        return ["（前の依頼の流れ）", *self.earlier[-EARLIER:], "（ここから今の依頼）", *now]

    # -- 予告して、やる -------------------------------------------------------

    def _perform(self, move: M.Move, frame: Frame, errand: str, step: int) -> str:
        """一手を予告して、やる。GO（やった）／SKIP（やらなかった）／HALT（止められた）。"""
        revision = self.task.revision if self.task else 0
        spot = end = None
        at: tuple[int, int] | None = None
        if move.points:
            spot = self._find(move.target, frame, errand)
            if spot is None:
                return SKIP
            if self._repeats(move, spot):
                return self._break_loop(move, errand)
            at = spot.point
        if move.do == M.DRAG:
            end = self._find(move.to, frame, errand)
            if end is None:
                return SKIP
        if move.do == M.SCROLL:
            at = self._scroll_at(move, frame)
        verdict = self._refresh(revision, errand)
        if verdict != GO:
            return HALT if verdict == HALT else SKIP
        plan = Plan(step, move.do, said(move), move.think, at, end.point if end else None,
                    move.direction if move.do == M.SCROLL else "", move.text, move.keys,
                    amount=move.amount if move.do == M.SCROLL else 0)
        verdict = self.window.announce(plan)
        if verdict == HALT:
            return HALT
        if verdict == SKIP:
            self.lines.append(_Line(f"人が「違う」と言ったのでやめた: {move.line()}"))
            self.memory.write("refused", errand=errand, step=step, move=move.line())
            return SKIP if self._consult("では、どうしますか？", errand) else HALT
        if verdict == RETHINK:
            self.lines.append(_Line(f"人が言い直したのでやめた: {move.line()}"))
            self.memory.write("refused", errand=errand, step=step, move=move.line())
            return SKIP
        verdict = self._refresh(revision, errand)
        if verdict != GO:
            return HALT if verdict == HALT else SKIP
        hands = self.hands
        if move.do == M.CLICK:
            hands.click(spot.x, spot.y)
        elif move.do == M.DOUBLE:
            hands.click(spot.x, spot.y, clicks=2)
        elif move.do == M.RIGHT:
            hands.click(spot.x, spot.y, button="right")
        elif move.do == M.DRAG:
            hands.drag(spot.x, spot.y, end.x, end.y)
        elif move.do == M.SCROLL:
            hands.scroll(move.direction, move.amount, at=at)
        elif move.do == M.TYPE:
            if move.text.isascii():
                hands.type_text(move.text)
            else:
                hands.paste(move.text)
        elif move.do == M.KEY:
            hands.key(move.keys.replace(" ", ""))
        elif move.do == M.WAIT:
            self.sleep(1.5)
        record = self._record(plan, frame)
        where = f"（{spot.describe()}）" if spot else (f"（{at}）" if at else "")
        self.lines.append(_Line(f"{step}. {move.line()}{where}", move,
                                spot=spot or (Spot(*at, "大まか") if at else None),
                                frame=frame, step=record))
        self.memory.write("did", errand=errand, step=step, move=move.line(),
                          point=list(at) if at else None, how=spot.how if spot else None,
                          sure=spot.sure if spot else None)
        return GO

    def _scroll_at(self, move: M.Move, frame: Frame) -> tuple[int, int]:
        """スクロールする場所。だいたいで足りるので、モデルには 1 回だけ聞く。"""
        if move.target:
            self.window.look(frame, None, f"{move.target} を探しています（スクロールする場所）")
            found = self.pointer.find(frame.image, move.target, origin=frame.origin, rough=True)
            if found is not None:
                return found.point
        return (frame.origin[0] + frame.image.width // 2,
                frame.origin[1] + frame.image.height // 2)

    def _record(self, plan: Plan, frame: Frame | None) -> Step:
        self.count += 1
        record = Step(self.count, plan.line, plan.do, plan.by, plan.point,
                      crop=_crop(frame, plan.point) if frame is not None else b"")
        self.window.record(record)
        return record

    def _find(self, target: str, frame: Frame, errand: str) -> Spot | None:
        literal = pointed(target)
        if literal is not None:  # 人が指した場所を、モデルがそのまま使った
            return Spot(literal.x, literal.y, HUMAN)
        key = key_of(target)
        if key in self.here:
            revision = self.task.revision if self.task else 0
            if self.here_context.get(key) == place_context(frame, revision):
                return Spot(*self.here[key], HUMAN)
            # 2026-10-06、研究の依存条件付き再利用を座標の近道へ適用する。
            # 画面・原点・依頼が変わったら、教えた記憶は残して現在の画面から探し直す。
            self.here.pop(key)
            self.here_context.pop(key, None)
            self.memory.write("stale_spot", errand=errand, target=target)
        refs = [path.read_bytes() for path in self.memory.spots_for(target)]
        self.window.show(THINK, f"{target} を探しています")
        spot = self.pointer.find(frame.image, target, origin=frame.origin, refs=refs,
                                 watch=lambda kind, where: self._watch(frame, target, kind,
                                                                       where))
        if spot is not None and (spot.sure is None or spot.sure >= DOUBTFUL):
            return spot
        if spot is not None and self.window.confirm(f"{target} はここで合っていますか？", spot):
            # 人が「合っている」と言った場所は覚える
            self._learn(frame, spot.point, target, errand, CONFIRMED)
            return spot
        if spot is None:
            self.memory.write("not_found", errand=errand, target=target)
            question = f"{target} が見つかりません。"
        else:
            self.memory.write("wrong_spot", errand=errand, target=target,
                              point=list(spot.point))
            question = f"{target} の場所がちがいました。"
        answer = self._ask(question + "クリックで指すか、見た目や場所を言葉で教えてください",
                           errand, can_point=True)
        point = pointed(answer or "")
        if point is None:
            return None  # 言葉で教わった。次の一手で使う
        if point.kind:
            # 右クリック・ダブルクリックで指された。押し方も人が決めたので、
            # モデルの一手の代わりに人の押し方で押す
            self.wanted = target
            self._press_pointed(point, errand)
            return None
        # **人が指した場所は、そのまま絵で覚える**（何を押したかの言葉と一緒に）
        self._learn(frame, point.point, target, errand, TAUGHT)
        return Spot(point.x, point.y, HUMAN)

    def _watch(self, frame: Frame, target: str, kind: str, where: Any) -> None:
        """押す場所を探しているあいだ、どこを見ているかを人に見せる。"""
        ox, oy = frame.origin
        if kind == "zoom":
            area = (ox + where.x, oy + where.y, ox + where.right, oy + where.bottom)
            self.window.look(frame, area, f"{target} のあたりを拡大して見ています")
        elif kind == "check":
            x, y = ox + where[0], oy + where[1]
            self.window.look(frame, (x - 60, y - 40, x + 60, y + 40),
                             f"ここが {target} か確かめています")
        else:
            self.window.look(frame, None, f"{target} を画面全体から探しています")

    def _learn(self, frame: Frame, point: tuple[int, int], target: str, errand: str,
               by: str, how: str = "") -> None:
        """人が決めた場所を覚える（絵・日誌・この依頼の中の近道）。"""
        self.memory.remember_spot(frame.image, point, target, origin=frame.origin,
                                  errand=errand, by=by)
        self.memory.write("teach", errand=errand, target=target, point=list(point), by=by,
                          how=how, text=f"{target} は {point} にある（{by}）")
        self.here[key_of(target)] = point
        self.here_context[key_of(target)] = place_context(frame, self.task.revision if self.task else 0)

    def _taught(self, frame: Frame | None = None) -> list[str]:
        """モデルに見せる「人に教わった場所」の行。"""
        out = []
        revision = self.task.revision if self.task else 0
        context = place_context(frame, revision) if frame else None
        for entry in self.memory.taught():
            key = key_of(entry["target"])
            if frame and key in self.here and self.here_context.get(key) == context:
                detail = f"{self.here[key]} で{entry.get('by')}"
            else:
                detail = f"{entry.get('by')}。過去の絵を参考に、現在の画面から場所を探す"
            out.append(f"- {entry['target']} … {detail}")
        return out

    # -- 確かめる -------------------------------------------------------------

    def _last_done(self) -> _Line | None:
        return next((line for line in reversed(self.lines) if line.move), None)

    def _streak(self) -> list[_Line]:
        """いちばん最後から続いている一手の並び（人の言葉や問いが挟まったら、そこで切る）。"""
        out: list[_Line] = []
        for line in reversed(self.lines):
            if line.move is None:
                break
            out.append(line)
        return list(reversed(out))

    def _screen_moved(self, frame: Frame) -> bool | None:
        """前の一手のあと、画面が変わったか。まだ何もしていなければ None。"""
        last = self._last_done()
        if last is None or last.frame is None:
            return None
        point = None
        if last.spot is not None:
            point = (last.spot.x - frame.origin[0], last.spot.y - frame.origin[1])
        return changed(last.frame.image, frame.image, point)

    def _finished(self, png: bytes, request: str, errand: str) -> bool:
        """頼まれたことが、もう済んだか（何かをやって画面が変わったあとだけ聞く）。"""
        self.window.show(THINK, "頼まれたことが済んだか確かめています")
        done, margin = self.brain.finished(png, request,
                                           [line.render() for line in self.lines])
        self.checked = (done, margin)
        self.memory.write("finished", errand=errand, done=done, margin=round(margin, 2),
                          threshold=self.finished_margin)
        if not done or margin < self.finished_margin:
            return False
        # 2026-10-06、完了の推論中の訂正で判断を捨てても、成功の履歴だけ残る道を避ける。
        # 依頼の版を確かめた呼び出し元で、結果を確定する。
        return True

    def _really_done(self, png: bytes, request: str, errand: str, report: str = "") -> bool:
        """モデルの「済んだ」を確かめる（D-076）。

        一手を書かせる問いの中で「済んだか」を決めさせると、画面を見誤ったまま終わる
        ことがある（2026-10-04、Codex が前に出ていないのに 1 手目で「もう前に出ている」）。

        - 済んだかの 2 択で「まだ」がはっきり勝てば、1 回目は終わらずに見直させ、2 回目は人に聞く
        - **まだ何もしていないのに**（一手も、人とのやり取りも無いうちに）「もう済んでいる」
          なら、2 択が同じ考えでも人に確かめる。
          頼む人は、ふつうまだ済んでいないことを頼む。2 択も同じ画面を見誤ることがあった
          （残っていた画面で「コーデックスを前面に出して」に「済んでいる」と言った）
        """
        if self.checked is None:  # この手番ではまだ聞いていない（画面が変わっていない・1 手目）
            self._finished(png, request, errand)
        done, margin = self.checked or (True, 0.0)
        if not done and margin >= NOT_DONE:
            self.doubted += 1
            self.memory.write("doubted_done", errand=errand, margin=round(margin, 2),
                              times=self.doubted)
            if self.doubted == 1:
                self.lines.append(_Line("R10 は済んだと思ったが、画面を見直すと、まだ済んでいない"
                                        "ようだった。頼まれたことと、いまの画面をもう一度よく比べる"))
                return False
            return self._ask_done("済んだと思いますが、画面を見ると確信が持てません。"
                                  "頼まれたことは、もう済んでいますか？", errand)
        if not self.lines:  # この依頼で、まだ何も起きていない（一手も、人の言葉も無い）
            shown = f"（{report}）" if report else ""
            return self._ask_done(f"まだ何もしていませんが、もう済んでいるように見えます{shown}。"
                                  "これで終わりにしてよいですか？", errand)
        return True

    def _ask_done(self, question: str, errand: str) -> bool:
        """済んだかを人に聞く。「まだ」なら、その言葉を流れに書いて続ける。"""
        if self.window.confirm(question):
            self.lines.append(_Line("人: もう済んでいる"))
            return True
        self.lines.append(_Line("人: まだ済んでいない"))
        self.memory.write("not_done", errand=errand, question=question)
        return False

    def _set_outcome(self, line: _Line | None, outcome: str, errand: str,
                     said_was: str | None = None) -> None:
        if line is None or line.outcome:
            return
        line.outcome = outcome
        self.memory.write("outcome", errand=errand, move=line.move.line(), was=outcome,
                          said=said_was)
        if line.step is not None:
            line.step.outcome = outcome
            self.window.record(line.step)

    def _unchanged(self, errand: str) -> None:
        """前の一手で画面が変わらなかった。モデルの評価を待たずに書いておく。"""
        self._set_outcome(self._last_done(), UNCHANGED, errand)

    def _settle_last(self, move: M.Move, errand: str, moved: bool | None) -> None:
        """前の一手の結果を書き足す（モデルの ``was``）。

        モデルが「うまくいった」と言っても、**画面が変わっていなければ**「変わら
        なかった」と書く。場所の絵はここでは覚えない（覚えるのは人が決めた場所だけ）。
        """
        if not move.was or move.was == M.WAS[-1]:
            return
        was = UNCHANGED if move.was == M.WAS[0] and moved is False else move.was
        self._set_outcome(self._last_done(), was, errand,
                          said_was=move.was if was != move.was else None)

    def _stuck(self, move: M.Move) -> bool:
        """同じ一手が、続けて効かなかったか。"""
        same = self._streak()[-(STUCK - 1):]
        if len(same) < STUCK - 1:
            return False
        return all(line.move.line() == move.line() and line.outcome
                   and line.outcome != M.WAS[0] for line in same)

    def _repeats(self, move: M.Move, spot: Spot) -> bool:
        """**結果に関係なく**、同じところを続けて押そうとしているか。"""
        done = self._streak()[-(STUCK - 1):]
        if len(done) < STUCK - 1:
            return False
        for line in done:
            if line.move.do != move.do or line.spot is None:
                return False
            if abs(line.spot.x - spot.x) > NEAR or abs(line.spot.y - spot.y) > NEAR:
                return False
        return True

    def _spinning(self, move: M.Move) -> bool:
        """同じ向きに、続けてスクロールしているか（空回り）。"""
        if move.do != M.SCROLL:
            return False
        done = self._streak()[-SPIN:]
        return len(done) >= SPIN and all(
            line.move.do == M.SCROLL and line.move.direction == move.direction for line in done)

    def _break_loop(self, move: M.Move, errand: str) -> str:
        """堂々巡りを止めて人に聞く。押さない。"""
        self.memory.write("loop", errand=errand, move=move.line())
        self.lines.append(_Line(f"同じところ（{move.target}）を {STUCK} 回続けて押そうとしたので、"
                                "押さずに人に聞いた"))
        answered = self._consult(f"{move.target} を {STUCK} 回続けて押そうとしています。"
                                 "頼まれたことは、もう済んでいませんか？ 続けるなら、どうすれば"
                                 "いいか教えてください", errand)
        return SKIP if answered else HALT

    # -- 人 -------------------------------------------------------------------

    def _ask(self, question: str, errand: str, *, can_point: bool = False) -> str | None:
        self.window.show(ASKING, question)
        self.memory.write("ask", errand=errand, text=question)
        answer = self.window.ask(question, can_point=can_point)
        if answer is None:
            return None
        shown = f"人がクリックで指した場所 {answer}" if pointed(answer) else answer
        self.lines.append(_Line(f"R10 が聞いた: {question} / 人の答え: {shown}"))
        self.memory.write("answer", errand=errand, text=shown)
        if not pointed(answer):
            self._update_request(errand, answer, question=question)
        self.window.show(THINK, "わかりました")
        return answer

    def _consult(self, question: str, errand: str) -> bool:
        """人に聞く。答えがクリックで指した場所なら、そこを押す。止められたら False。"""
        answer = self._ask(question, errand)
        if answer is None:
            return False
        point = pointed(answer)
        return point is None or self._press_pointed(point, errand)

    def _take_remarks(self, errand: str) -> bool:
        """仕事中に人が言ったこと・指したこと。指した場所はその場で押す。"""
        for remark in self.window.remarks():
            point = pointed(remark)
            if point is not None:
                if not self._press_pointed(point, errand):
                    return False
                continue
            self.lines.append(_Line(f"人が言った: {remark}"))
            self.memory.write("heard", errand=errand, text=remark)
            self._update_request(errand, remark)
        return True

    def _update_request(self, errand: str, text: str = "", *, question: str = "") -> None:
        if self.task is None:
            return
        if question:
            self.task.answer(question, text)
        elif text:
            self.task.instruction(text)
        else:
            self.task.touched()
        self.checked, self.doubted = None, 0
        self.here.clear()
        self.here_context.clear()
        if text and not question:
            self.wanted = ""
        self.memory.write("request_update", errand=errand, source="human",
                          revision=self.task.revision, text=text, question=question)

    def _refresh(self, revision: int, errand: str) -> str:
        # 2026-10-06、推論・場所探し・予告中の訂正後に、古い一手を押せる道があった。
        # 完了と入力の直前にも窓口を読み、判断した依頼の版が変わったら捨てる。
        if self.window.stopped() or not self._take_remarks(errand) or self.window.stopped():
            return HALT
        if self.task and self.task.revision != revision:
            self.memory.write("stale_decision", errand=errand, old_revision=revision,
                              current_revision=self.task.revision)
            return RETHINK
        return GO

    def _press_pointed(self, point: "Pointed", errand: str) -> bool:
        """**人がクリックで指した場所を、人が指した押し方で押す。** 画面と一緒に覚える。

        左クリックで指したら左クリック、右クリックなら右クリック、ダブルクリック
        ならダブルクリック。何を押したつもりかは、モデルがいちばん最近押そうと
        したもの（``target``）として覚える。無ければ日誌に場所だけを残す（夢が読む）。
        """
        frame = self.eyes()
        spot = Spot(point.x, point.y, HUMAN)
        verb = {RIGHT_CLICK: M.RIGHT, DOUBLE_CLICK: M.DOUBLE}.get(point.kind, M.CLICK)
        will, did = PRESS[verb]
        plan = Plan(self.count + 1, verb, f"指してもらったところを{will}", point=point.point,
                    by="人")
        if self.window.announce(plan) == HALT:
            return False
        if self.window.stopped():
            return False
        self._update_request(errand)
        if verb == M.RIGHT:
            self.hands.click(point.x, point.y, button="right")
        else:
            self.hands.click(point.x, point.y, clicks=2 if verb == M.DOUBLE else 1)
        record = self._record(plan, frame)
        label, how = self.wanted, point.kind or "クリック"
        if label:
            self._learn(frame, point.point, label, errand, TAUGHT, how)
        else:
            self.memory.write("teach", errand=errand, point=list(point.point), by=TAUGHT,
                              how=how, text=f"人が {point.point} を{how}で指した")
        name = f"「{label}」" if label else ""
        self.lines.append(_Line(f"人が教えた場所{name} {point.point} を{did}",
                                M.Move(verb, target=label or str(point.point)),
                                spot=spot, frame=frame, step=record))
        self.sleep(self.settle)
        return True

    def _end(self, errand: str, status: str, report: str, steps: int) -> Done:
        current_request = self.task.render() if self.task else ""
        self.memory.write("end", errand=errand, status=status, report=report, steps=steps,
                          request=current_request)
        mood = {"done": HAPPY, "stopped": IDLE}.get(status, OOPS)
        self.window.show(mood, report)
        return Done(status, report, steps, errand, [line.render() for line in self.lines], current_request)


def said(move: M.Move) -> str:
    """予告の 1 行（「次に何をするか」を、人が読む言葉で）。"""
    if move.do == M.CLICK:
        return f"{move.target} を押します"
    if move.do == M.DOUBLE:
        return f"{move.target} をダブルクリックします"
    if move.do == M.RIGHT:
        return f"{move.target} を右クリックします"
    if move.do == M.DRAG:
        return f"{move.target} を {move.to} までドラッグします"
    if move.do == M.SCROLL:
        where = f"{move.target} の上で" if move.target else "画面の真ん中で"
        return (f"{where}{M.DIRECTION_JA.get(move.direction, '下')}へスクロールします"
                f"（{move.amount} 目盛り）")
    if move.do == M.TYPE:
        return f"「{move.text}」と打ちます"
    if move.do == M.KEY:
        return f"{move.keys} キーを押します"
    if move.do == M.WAIT:
        return "画面が変わるのを少し待ちます"
    return move.line()


def _crop(frame: Frame, point: tuple[int, int] | None, size: tuple[int, int] = (240, 135)) -> bytes:
    """記録帳に載せる、押す場所の周りの小さな絵（場所が無ければ画面全体を縮めたもの）。"""
    image = frame.image
    if image is None:
        return b""
    if point is None:
        part = image
    else:
        w, h = size
        x, y = point[0] - frame.origin[0], point[1] - frame.origin[1]
        left = int(min(max(0, x - w // 2), max(0, image.width - w)))
        top = int(min(max(0, y - h // 2), max(0, image.height - h)))
        part = image.crop((left, top, left + w, top + h)).convert("RGB")
        from PIL import ImageDraw

        pen = ImageDraw.Draw(part)
        cx, cy = x - left, y - top
        pen.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline="#e5484d", width=3)
    part = part.convert("RGB")
    part.thumbnail((240, 135))
    buffer = io.BytesIO()
    part.save(buffer, format="PNG")
    return buffer.getvalue()


RIGHT_CLICK, DOUBLE_CLICK = "右クリック", "ダブルクリック"
PRESS = {M.CLICK: ("押します", "押した"), M.RIGHT: ("右クリックします", "右クリックした"),
         M.DOUBLE: ("ダブルクリックします", "ダブルクリックした")}
POINTED = re.compile(r"^\s*(右クリック|ダブルクリック)?\s*[@＠]?[(（]\s*(\d+)\s*[,，、]\s*(\d+)"
                     r"\s*[)）]\s*$")


class Pointed(NamedTuple):
    """人がクリックで指した場所と押し方（``kind`` が空なら左クリック）。"""

    x: int
    y: int
    kind: str = ""

    @property
    def point(self) -> tuple[int, int]:
        return self.x, self.y

    def text(self) -> str:
        """答えの形: 「(812, 344)」「右クリック (812, 344)」「ダブルクリック (812, 344)」。"""
        return f"{self.kind} ({self.x}, {self.y})".strip()


def pointed(text: str) -> Pointed | None:
    """クリックで指したときの答えの形なら、その場所と押し方。"""
    found = POINTED.match(text or "")
    if not found:
        return None
    return Pointed(int(found.group(2)), int(found.group(3)), found.group(1) or "")
