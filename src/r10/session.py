"""1 回の実行 — 上位層を回し、実行要素を動かし、証拠を残す。

ここが上と下を繋ぐ場所。上位層のインタプリタは画面を知らず、実行要素は変数を
知らない。その間で、OCR を 1 度だけ読み込み、同じ合図（一時停止・中断）を両方に
渡し、起きたことを ``logs/`` と ``runs/`` に書く。

証拠を厚めに残すのは開発中の判断（docs/DECISIONS.md）。ログには読み取った値も
そのまま入る。本番に載せる前に見直すこと。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from r10.agent import knowledge
from r10.agent.trail import Trail, now_line
from r10.control import Aborted, Control
from r10.judge.lifecycle import model_job
from r10.engine import Runner, flatten, load_scenario
from r10.input import Hands
from r10.program import Call, InputMissing, Interpreter, ProgramError
from r10.screen import Eyes, capture
from r10.studio.history import write_run
from r10.studio.model import Program, Workspace

SHOT_SCALE = 0.5
SHOT_QUALITY = 60
LOG_NAME = "r10.log"


@dataclass
class RunResult:
    program: str
    started: datetime
    took: float
    status: str  # ok / stopped / failed
    summary: str
    outputs: dict[str, Any] = field(default_factory=dict)
    variables: dict[str, Any] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    shots: list[str] = field(default_factory=list)
    folder: Path | None = None
    steps_done: int = 0
    steps_total: int = 0
    # 止まった場所。実行のあとで判定器と人が「どこで・なぜ」を見るためのもの
    # （docs/AGENT_PLAN.md の 4〜6）。element / folder / file / step / verb /
    # argument / say / reason / detail。止まっていなければ空。
    failure: dict[str, Any] = field(default_factory=dict)
    # 手を出し始めた手順（実行要素の name / folder / step / verb、key と click は
    # argument も）。止まった場所とは別に、**戻れない一手を打ちかけたか**をここで
    # 見る（Publisher の結果の判定、D-064）。
    begun: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class Journal:
    """追記式のテキストログと、1 実行 1 フォルダの記録。"""

    def __init__(self, root: Path, name: str, started: datetime):
        self.root = root
        self.lines: list[str] = []
        self.shots: list[str] = []
        stamp = started.strftime("%Y%m%d_%H%M%S")
        safe = name.replace("/", "_").replace(".", "_")
        self.folder = root / "runs" / f"{stamp}_{safe}"
        self.folder.mkdir(parents=True, exist_ok=True)
        (root / "logs").mkdir(parents=True, exist_ok=True)
        self.master = root / "logs" / LOG_NAME
        self.name = name
        # 書く前に伏せる文字（Publisher の依頼の本文など、D-064）。
        self.redact: list[str] = []

    def hide(self, text: str) -> None:
        """``text`` をログに書かない。書くときは ``<本文 N 文字>`` にする。

        そのままの形と、repr で改行が ``\\n`` になった形の両方を伏せる
        （貼り付けの手順は repr で本文をログに書く）。
        """
        if not text:
            return
        for form in (text, repr(text)[1:-1]):
            if form and form not in self.redact:
                self.redact.append(form)
        self.redact.sort(key=len, reverse=True)
        self._mask = f"<本文 {len(text)} 文字>"

    def _hidden(self, message: str) -> str:
        for secret in self.redact:
            message = message.replace(secret, getattr(self, "_mask", "<伏せました>"))
        return message

    def write(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        message = self._hidden(message)
        line = f"{stamp} {message}"
        self.lines.append(line)
        try:
            with self.master.open("a", encoding="utf-8") as handle:
                handle.write(f"{datetime.now():%Y-%m-%d} {line}  [{self.name}]\n")
        except OSError:
            pass

    def shot(self, index: int, label: str, region=None) -> None:
        try:
            frame = capture(region)
            image = frame.image
            if SHOT_SCALE != 1.0:
                image = image.resize((int(image.width * SHOT_SCALE),
                                      int(image.height * SHOT_SCALE)))
            path = self.folder / f"{index:03d}_{_safe(label)}.jpg"
            image.save(path, quality=SHOT_QUALITY)
            self.shots.append(str(path))
        except Exception as exc:  # 証拠が撮れなくても実行は続ける
            self.write(f"shot   撮れませんでした: {exc}")

    def close(self, result: RunResult) -> None:
        if self.redact:
            # 結果の要約・止まった理由・返り値にも本文が入りうる（照合の失敗は
            # 期待と実際を並べて書く）。記録とパンくずに渡る前に伏せる。
            result.summary = self._hidden(result.summary)
            if result.failure:
                result.failure = {k: self._hidden(v) if isinstance(v, str) else v
                                  for k, v in result.failure.items()}
            result.outputs = {k: self._hidden(v) if isinstance(v, str) else v
                              for k, v in result.outputs.items()}
            result.variables = dict(result.outputs)
        try:
            (self.folder / "log.txt").write_text("\n".join(self.lines) + "\n",
                                                 encoding="utf-8")
        except OSError:
            pass
        # 機械が読み直せる形でも残す。管理画面はこれを見て履歴を復元し、
        # 「9 時のぶんはもう走ったか」を答える。
        write_run(self.folder, result)


def _marked(scenario) -> bool:
    """この実行要素に、判断の印（``judge:``）が付いているか。"""
    return any(step.verb in ("judge", "point") for step in flatten(scenario))



def _safe(text: str) -> str:
    keep = "".join(c for c in text if c.isalnum() or c in "ー_")
    return keep[:24] or "step"


class Session:
    """プログラムを 1 本、実際に動かす。"""

    def __init__(self, workspace: Workspace, *, control: Control | None = None,
                 ask: Callable[[str, Any], Any] | None = None,
                 confirm: Callable[[str], bool] | None = None,
                 ocr: str | None = None, dry: bool = False,
                 assume_yes: bool = False, shots: bool = True,
                 judge: Any | None = None, trail: "Trail | None" = None,
                 redact: tuple[str, ...] = ()):
        self.workspace = workspace
        self.control = control or Control()
        self.ask = ask
        self.confirm = confirm
        self.ocr = ocr
        self.dry = dry
        self.assume_yes = assume_yes
        self.shots = shots
        self.redact = tuple(redact)  # ログに書かない文字（D-064）
        self.steps_done = 0
        self.failure: dict[str, Any] = {}
        self.x_work_id: str | None = None
        self.begun: list[dict[str, Any]] = []
        self.steps_total = 0
        self._eyes_by_engine: dict[str | None, Eyes] = {}
        self._hands: Hands | None = None
        self.journal: Journal | None = None
        # パンくずと判定器。印の付いた手順が 1 つも無ければ、判定器は
        # 作られない——**使わないなら要らない**（docs/DECISIONS.md D-042）。
        self.trail = trail if trail is not None else Trail(workspace.root)
        self._judge = judge
        self._judge_tried = judge is not None
        self._where: Path | None = None

    # -- 目と手は 1 度だけ用意する（OCR の読み込みが重いため） ---------------

    def _eyes_and_hands(self, engine: str | None = None) -> tuple[Eyes, Hands]:
        """OCR エンジンごとに目を 1 つずつ持つ。

        読み込みが重い（NDLOCR は初回 8 秒）ので使い回すが、**実行要素ごとに
        エンジンを変えられる**ようにしてある。文書のような密な表と、アプリの
        UI では、得意なエンジンが逆になる（docs/DECISIONS.md D-023）。
        """
        name = engine or self.ocr
        if self._hands is None:
            self._hands = Hands(dry=self.dry)
        if name not in self._eyes_by_engine:
            from r10 import ocr as ocr_module

            self._eyes_by_engine[name] = Eyes(ocr_module.select(name))
        return self._eyes_by_engine[name], self._hands

    # -- 実行 ---------------------------------------------------------------

    @model_job
    def run(self, program: Program, inputs: dict[str, Any] | None = None, *,
            x_work_id: str | None = None) -> RunResult:
        started = datetime.now()
        clock = time.monotonic()
        journal = Journal(self.workspace.root, program.address, started)
        for secret in self.redact:
            journal.hide(secret)
        self.journal = journal
        self.x_work_id = x_work_id
        self.failure = {}
        self.begun = []
        self._confirmed = ""  # 通った確認の手順（D-069）
        journal.write(f"run    {program.address} 開始"
                      + ("  （dry）" if self.dry else ""))
        if not self.dry:
            self.trail.add("run", f"{program.address} を始めた")

        machine = Interpreter(
            workspace=self.workspace,
            run_element=self._run_element,
            control=self.control,
            ask=self.ask,
            log=journal.write,
        )

        # 画面に触る前に、呼ぶ実行要素すべてが走れる状態かを確かめる。
        # 走り出してから気づくと、ログインだけ済ませて止まる（D-041）。
        problems = self.preflight(self.reachable(program))
        if problems:
            return self._refused(program.address, started, clock, journal, problems)

        status, summary, outputs = "ok", "", {}
        try:
            outputs = machine.run(program, inputs or {})
            summary = "、".join(f"{k}={v}" for k, v in outputs.items()) or "完了"
        except Aborted as exc:
            # 何で止まったかが分かるなら、それを言う（入力の窓を閉じた、など、D-068）
            status, summary = "stopped", str(exc) or "人が止めました。画面はそのままです"
            journal.write("run    中断  " + summary)
        except ProgramError as exc:
            status, summary = "failed", str(exc)
            journal.write(f"error  {exc}")
            if isinstance(exc, InputMissing):
                # 始める前に止めた。実行のあとの話で、判定器に「なぜ」を聞かない（D-067）
                self.failure = {"reason": "input_missing", "input": exc.name,
                                "why": exc.why, "detail": str(exc)}
        except Exception as exc:  # 実行要素の失敗もここに来る
            status, summary = "failed", str(exc)
            journal.write(f"error  {type(exc).__name__}: {exc}")
        else:
            journal.write(f"run    完了  {summary}")

        result = RunResult(
            program=program.address,
            started=started,
            took=time.monotonic() - clock,
            status=status,
            summary=summary,
            outputs=outputs,
            variables=dict(outputs),
            log=list(journal.lines),
            shots=list(journal.shots),
            folder=journal.folder,
            steps_done=self.steps_done,
            steps_total=self.steps_total,
            failure=dict(self.failure),
            begun=list(self.begun),
        )
        journal.close(result)
        self._breadcrumb(result)
        return result

    @model_job
    def try_element(self, folder: Path,
                    inputs: dict[str, Any] | None = None) -> RunResult:
        """実行要素を 1 つだけ、その場で動かす（最小のダミーラッピング）。

        本来 r10 は上位層から実行要素を呼ぶ。だが**作っている最中に確かめる**
        には、そのためだけのプログラムを毎回作らせるのは重い。ここでは
        「入力を渡して、出力を見る」という上位層がやることだけを肩代わりする。

        画面操作はまったく同じ道を通る（`_run_element`）ので、ここで動けば
        上位層から呼んでも動く。**記録も普通の実行と同じように残る**——
        試し撃ちも実行であって、証拠を残さない実行を作らない。
        """
        started = datetime.now()
        clock = time.monotonic()
        self.failure = {}
        self.x_work_id = None
        self.begun = []
        self._confirmed = ""  # 通った確認の手順（D-069）
        name = folder.name
        journal = Journal(self.workspace.root, f"試し_{name}", started)
        self.journal = journal
        journal.write(f"try    {name} を単体で試す")

        problems = self.preflight([(name, Path(folder))])
        if problems:
            return self._refused(f"（試し）{name}", started, clock, journal, problems)

        status, summary, outputs = "ok", "", {}
        try:
            outputs = self._run_element(Call(name, Path(folder), dict(inputs or {})))
            summary = "、".join(f"{k}={v}" for k, v in outputs.items()) or "完了"
        except Aborted:
            status, summary = "stopped", "人が止めました。画面はそのままです"
            journal.write("try    中断  " + summary)
        except Exception as exc:
            status, summary = "failed", str(exc)
            journal.write(f"error  {type(exc).__name__}: {exc}")
        else:
            journal.write(f"try    完了  {summary}")

        result = RunResult(
            program=f"（試し）{name}",
            started=started,
            took=time.monotonic() - clock,
            status=status,
            summary=summary,
            outputs=outputs,
            variables={**dict(inputs or {}), **outputs},
            log=list(journal.lines),
            shots=list(journal.shots),
            folder=journal.folder,
            steps_done=self.steps_done,
            steps_total=self.steps_total,
            failure=dict(self.failure),
            begun=list(self.begun),
        )
        journal.close(result)
        self._breadcrumb(result)
        return result

    # -- 走る前の点検 -------------------------------------------------------

    def reachable(self, program: Program) -> list[tuple[str, Path]]:
        """このプログラムが呼ぶ実行要素を、子プログラムの先まで辿って並べる。

        インタプリタと同じ規則で辿る（直下の子と .ref だけ）。ソースに書いて
        あるのに呼ばれない分岐まで含むが、点検としてはその方が安全——
        条件次第で走る要素が、走った日にだけ壊れる、を防げる。
        """
        from r10.studio.model import Ref

        found: list[tuple[str, Path]] = []
        seen: set[str] = set()

        def walk(node: Program) -> None:
            if node.address in seen:
                return
            seen.add(node.address)
            names = node.callable_names
            for call in node.calls:
                target = names.get(call)
                if isinstance(target, Program):
                    walk(target)
                elif isinstance(target, Ref):
                    if target.kind == "element" and target.target is not None:
                        found.append((call, Path(target.target)))
                    elif target.kind == "program" and target.target is not None:
                        child = self.workspace.program(target.target)
                        if child is not None:
                            walk(child)

        walk(program)
        return found

    def preflight(self, elements: list[tuple[str, Path]]) -> list[str]:
        """画面に触る前に分かる問題を、全部まとめて返す。

        - 実行要素の書式の誤り（撮り忘れた画像を含む）
        - `options.ocr` のエンジンがこの PC で使えないこと

        どちらも**走り出してからでは遅い**。実際に、2 本目の実行要素が
        `ocr: ndl` で、NDLOCR-Lite の無い PC では Socia にログインし終えた
        あとで止まった（docs/DECISIONS.md D-041）。
        """
        from r10 import ocr as ocr_module
        from r10.engine import ScenarioError, validate

        problems: list[str] = []
        checked: set[str | None] = set()
        wants_judge: list[str] = []
        for name, folder in elements:
            try:
                scenario = load_scenario(folder / "element.yaml")
            except ScenarioError as exc:
                problems.append(f"「{name}」を読めません: {exc}")
                continue
            for diagnostic in validate(scenario):
                if diagnostic.severity == "error":
                    problems.append(f"「{name}」{str(diagnostic).strip()}")

            if _marked(scenario):
                wants_judge.append(name)

            engine = scenario.options.get("ocr") or self.ocr
            if engine in checked:
                continue
            checked.add(engine)
            try:
                ocr_module.select(engine)
            except ocr_module.OcrUnavailable as exc:
                problems.append(ocr_module.explain_unavailable(
                    str(engine) if engine else None, str(exc), used_by=name))

        # 判定器も OCR と同じ扱い。判断の印が付いた実行要素があるのに判定器が
        # 立たないなら、**ログインを済ませてから止まる**のではなく、ここで言う。
        if wants_judge and not self.dry:
            from r10.judge import JudgeUnavailable

            try:
                self.judging()
            except JudgeUnavailable as exc:
                problems.append(
                    f"「{wants_judge[0]}」は judge: で判定器に聞く手順を持っています\n"
                    + str(exc))
        return problems

    def _refused(self, label: str, started: datetime, clock: float,
                 journal: Journal, problems: list[str]) -> RunResult:
        """点検で止めたときの結果。**画面には何もしていない**ことを明記する。"""
        journal.write("check  走る前に止めました（画面には何もしていません）")
        for problem in problems:
            journal.write("check  " + problem)
        summary = ("走る前に止めました（画面には何もしていません）\n\n"
                   + "\n\n".join(problems))
        result = RunResult(
            program=label, started=started, took=time.monotonic() - clock,
            status="failed", summary=summary, log=list(journal.lines),
            folder=journal.folder,
            failure={"reason": "preflight", "detail": summary},
        )
        journal.close(result)
        self._breadcrumb(result)
        return result

    def _breadcrumb(self, result: RunResult) -> None:
        """その日のパンくずに 1 行足す。

        判定器には常にこれが渡る。**「さっきこれをやった」を忘れない**ため
        だけにあり、実行の証拠（``runs/``）とは別物（D-045）。
        """
        if self.dry:
            return
        kind = {"ok": "done", "failed": "failed"}.get(result.status, "note")
        head = (result.summary or "").strip().splitlines()
        self.trail.add(kind, f"{result.program}: {head[0] if head else result.status}",
                       status=result.status, took=round(result.took, 1),
                       folder=str(result.folder) if result.folder else "")

    # -- 実行要素を 1 つ動かす ---------------------------------------------

    # -- 判定器とパンくず ---------------------------------------------------

    def judging(self, *, required: bool = True):
        """判定器を 1 つだけ作って使い回す。

        **要るまで作らない。** モデルの読み込みに 10 秒かかるので、印の
        付いた手順が 1 つも無い実行を 10 秒待たせる理由がない。
        """
        if self._judge is None and not self._judge_tried:
            self._judge_tried = True
            from r10.judge import open_judge

            log = self.journal.write if self.journal else None
            self._judge = open_judge(log=log, record=self.trail.judged)
        if self._judge is None and required:
            from r10.judge import JudgeUnavailable

            raise JudgeUnavailable("判定器が用意されていません")
        return self._judge

    def situation(self):
        """判定器に毎回渡す周りの事情。

        その日のパンくずと、いまいる節で教わったことを畳んで渡す。
        「さっき日次処理を終えた」を知らない判定器は、同じことをもう一度
        やれと言う（D-045）。
        """
        from r10.judge.prompt import Context as JudgeContext

        learned: tuple[str, ...] = ()
        if self._where is not None:
            learned = knowledge.gather(self.workspace.root, self._where)
        return JudgeContext(now=now_line(), trail=self.trail.lines(),
                            knowledge=learned)

    def _aim(self, scenario):
        """押す場所の手伝い（D-095）。設定していない・押す手が無い実行要素なら None。"""
        from r10.aim import Aim, AimSettings

        settings = AimSettings.load()
        if self.dry or not settings.covers(scenario.name) or \
                not any(step.verb in ("click", "image") for step in flatten(scenario)):
            return None
        aim = Aim(settings, scenario.name, self.workspace.root, log=self.journal.write)
        aim.warm()
        return aim

    def _run_element(self, call: Call) -> dict[str, Any]:
        assert self.journal is not None
        scenario = load_scenario(call.folder / "element.yaml")
        eyes, hands = self._eyes_and_hands(scenario.options.get("ocr"))
        self._where = Path(call.folder)

        # 手順の数だけ枠を積む。これが無いと、実行要素が動いている間じゅう
        # 丸がまったく満ちない——1 本 80 秒かかることもあるのに、上位層の文が
        # 終わるまで動かなかった（docs/DECISIONS.md D-038）。
        total = len(flatten(scenario)) or 1

        def on_begin(step) -> None:
            mark = {"element": scenario.name, "folder": str(call.folder),
                    "step": step.index, "verb": step.verb}
            if step.verb in ("key", "click") and isinstance(step.argument, str):
                mark["argument"] = step.argument  # 押すもの。本文は入らない
            self.begun.append(mark)

        def on_step(outcome) -> None:
            self.steps_done += 1
            if outcome.step.verb == "confirm" and getattr(outcome.status, "name", "") == "OK":
                # 人が（Publisher なら承認済みとして）取り返しのつかない一手を許した。
                # これより後で止まったら、やり直すと同じ一手をもう一度打つ（D-069）。
                self._confirmed = outcome.step.say or f"step {outcome.step.index}"
            self.control.advance(outcome.step.index)
            if self.shots and not self.dry:
                self.journal.shot(self.steps_done,
                                  f"{call.name}_{outcome.step.index}",
                                  runner.capture_region)

        aim = self._aim(scenario)
        runner = Runner(
            eyes,
            hands,
            dry=self.dry,
            assume_yes=self.assume_yes,
            confirm=self.confirm or (lambda _m: True),
            ask=(lambda label: self.ask(label, None)) if self.ask else None,
            log=self.journal.write,
            control=self.control,
            on_step=on_step,
            on_begin=on_begin,
            judge=self.judging(required=False) if _marked(scenario) else None,
            situation=self.situation,
            x_work_id=self.x_work_id,
            aim=aim,
        )
        self.control.enter(total)
        outcome = None
        try:
            outcome = runner.run(scenario, call.inputs)
        finally:
            self.control.leave()
            if aim is not None:
                aim.finish(outcome is not None and outcome.ok)
        self.steps_total += len(outcome.outcomes)

        if not outcome.ok:
            failed = outcome.failed
            detail = failed[0].detail if failed else "止まりました"
            from r10.x_safety import STOP_REASONS
            # 止まったときの画面も残す。on_step は失敗した手順では呼ばれないので、
            # これが無いと「何を見て止まったか」の絵だけが抜ける（2026-11-10:
            # verify_posted が 60 秒で止まったとき、最後の絵は投稿欄が閉じた
            # ところで、確かめていた一覧の画面が残らなかった）。
            if self.shots and not self.dry and (not failed or failed[0].reason not in STOP_REASONS):
                self.journal.shot(len(outcome.outcomes),
                                  f"{call.name}_止まった", runner.capture_region)
            if failed:
                step = failed[0].step
                self.failure = {
                    # element はプログラムの中の呼び名（.ref の名前）。実行要素の
                    # name: は element_name に分けて持つ
                    "element": call.name, "element_name": scenario.name,
                    "folder": str(call.folder),
                    "file": str(step.file or Path(call.folder) / "element.yaml"),
                    "step": step.index, "verb": step.verb,
                    "argument": step.argument, "say": step.say,
                    "reason": failed[0].reason, "detail": detail,
                    "after_confirm": getattr(self, "_confirmed", ""),
                }
                if runner.x_hold:
                    self.failure["hold_mark"] = runner.x_hold
            raise ProgramError(detail, where=call.name)
        if not self.dry:
            # **最後まで通った下書きは「使える」にする**（D-066）。これで、頼まれて
            # 走らせる候補に入る。印が残っているものは通っても上げない。
            from r10 import readiness

            if readiness.promote(Path(call.folder)):
                self.journal.write(f"note   {call.name} は最後まで通ったので「使える」に"
                                   "しました（頼まれたら走らせる候補になります）")
                if self.trail is not None:
                    self.trail.add("note", f"{call.name} を「使える」にしました"
                                           "（最後まで通りました）")
        return outcome.outputs
