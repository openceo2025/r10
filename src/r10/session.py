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

from r10.control import Aborted, Control
from r10.engine import Runner, Status, load_scenario
from r10.input import Hands
from r10.program import Call, Interpreter, ProgramError
from r10.screen import Eyes, capture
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

    def write(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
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
        try:
            (self.folder / "log.txt").write_text("\n".join(self.lines) + "\n",
                                                 encoding="utf-8")
        except OSError:
            pass


def _safe(text: str) -> str:
    keep = "".join(c for c in text if c.isalnum() or c in "ー_")
    return keep[:24] or "step"


class Session:
    """プログラムを 1 本、実際に動かす。"""

    def __init__(self, workspace: Workspace, *, control: Control | None = None,
                 ask: Callable[[str, Any], Any] | None = None,
                 confirm: Callable[[str], bool] | None = None,
                 ocr: str | None = None, dry: bool = False,
                 assume_yes: bool = False, shots: bool = True):
        self.workspace = workspace
        self.control = control or Control()
        self.ask = ask
        self.confirm = confirm
        self.ocr = ocr
        self.dry = dry
        self.assume_yes = assume_yes
        self.shots = shots
        self.steps_done = 0
        self.steps_total = 0
        self._eyes: Eyes | None = None
        self._hands: Hands | None = None
        self.journal: Journal | None = None

    # -- 目と手は 1 度だけ用意する（OCR の読み込みが重いため） ---------------

    def _eyes_and_hands(self) -> tuple[Eyes, Hands]:
        if self._eyes is None:
            from r10 import ocr as ocr_module

            self._eyes = Eyes(ocr_module.select(self.ocr))
            self._hands = Hands(dry=self.dry)
        assert self._hands is not None
        return self._eyes, self._hands

    # -- 実行 ---------------------------------------------------------------

    def run(self, program: Program, inputs: dict[str, Any] | None = None) -> RunResult:
        started = datetime.now()
        clock = time.monotonic()
        journal = Journal(self.workspace.root, program.address, started)
        self.journal = journal
        journal.write(f"run    {program.address} 開始"
                      + ("  （dry）" if self.dry else ""))

        machine = Interpreter(
            workspace=self.workspace,
            run_element=self._run_element,
            control=self.control,
            ask=self.ask,
            log=journal.write,
        )

        status, summary, outputs = "ok", "", {}
        try:
            outputs = machine.run(program, inputs or {})
            summary = "、".join(f"{k}={v}" for k, v in outputs.items()) or "完了"
        except Aborted:
            status, summary = "stopped", "人が止めました。画面はそのままです"
            journal.write("run    中断  " + summary)
        except ProgramError as exc:
            status, summary = "failed", str(exc)
            journal.write(f"error  {exc}")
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
        )
        journal.close(result)
        return result

    # -- 実行要素を 1 つ動かす ---------------------------------------------

    def _run_element(self, call: Call) -> dict[str, Any]:
        assert self.journal is not None
        scenario = load_scenario(call.folder / "element.yaml")
        eyes, hands = self._eyes_and_hands()

        def on_step(outcome) -> None:
            self.steps_done += 1
            if self.shots and not self.dry:
                self.journal.shot(self.steps_done,
                                  f"{call.name}_{outcome.step.index}",
                                  runner.capture_region)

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
        )
        outcome = runner.run(scenario, call.inputs)
        self.steps_total += len(outcome.outcomes)

        if not outcome.ok:
            failed = outcome.failed
            detail = failed[0].detail if failed else "止まりました"
            raise ProgramError(detail, where=call.name)
        return outcome.outputs
