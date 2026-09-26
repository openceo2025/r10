"""実行の記録——書き出しと、読み直し。

管理画面は起動のたびに空から始まっていた。走らせた記録はメモリにしか無く、
閉じれば消える。`runs/` にはスクリーンショットもログも残っているのに、
誰も読み直さない、という状態だった。

記録が残らないと困ることが 2 つある。

1. **昨日何が起きたか分からない。** 止まった理由を追うのが人の仕事になる、
   という設計にしておきながら、追う材料が消えていた。
2. **定期実行が組めない。** 「9 時のぶんはもう走ったか」を答えられないと、
   起動のたびに二重に走らせるか、一度も走らせないかのどちらかになる。

だから 1 実行 1 フォルダに ``run.json`` を置き、起動時にそれを読み直す。
形は素直な JSON にしてある——人がエディタで開いて読めることを優先した。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

RECORD_FILE = "run.json"
KEEP = 300  # 起動時に読む上限。これ以上は古いものから見ない


@dataclass
class RunRecord:
    program: str
    when: str
    took: str
    status: str
    summary: str
    steps_done: int = 0
    steps_total: int = 0
    variables: dict[str, Any] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    shots: list[str] = field(default_factory=list)
    folder: str = ""
    started: datetime | None = None  # 予定の判定に使う。表示は when

    @classmethod
    def of(cls, result) -> "RunRecord":
        return cls(
            program=result.program,
            when=result.started.strftime("%m/%d %H:%M"),
            took=f"{result.took:.0f} 秒",
            status="ok" if result.status == "ok" else "bad",
            summary=result.summary,
            steps_done=result.steps_done,
            steps_total=result.steps_total,
            variables={k: v for k, v in result.variables.items()},
            log=list(result.log),
            shots=list(result.shots),
            folder=str(result.folder or ""),
            started=result.started,
        )


def write_run(folder: Path, result) -> Path | None:
    """1 実行ぶんを ``run.json`` に落とす。

    書けなくても実行は成功として扱う。記録が残せないことと、業務が終わって
    いないことは別の話で、後者を前者で塗り潰さない。
    """
    record = RunRecord.of(result)
    payload = {
        "program": record.program,
        "started": result.started.isoformat(timespec="seconds"),
        "when": record.when,
        "took": record.took,
        "status": record.status,
        "summary": record.summary,
        "steps_done": record.steps_done,
        "steps_total": record.steps_total,
        "variables": {k: _plain(v) for k, v in record.variables.items()},
        "log": record.log,
        "shots": record.shots,
        "folder": record.folder,
    }
    try:
        target = Path(folder) / RECORD_FILE
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target
    except (OSError, TypeError, ValueError):
        return None


def _plain(value: Any) -> Any:
    """JSON にできない値は文字にする。記録を落とすより形を崩す方がまし。"""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def read_run(path: Path) -> RunRecord | None:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None  # 壊れた記録 1 つで履歴全体を落とさない
    started = None
    raw = payload.get("started")
    if isinstance(raw, str):
        try:
            started = datetime.fromisoformat(raw)
        except ValueError:
            started = None
    return RunRecord(
        program=str(payload.get("program", "")),
        when=str(payload.get("when", "")),
        took=str(payload.get("took", "")),
        status=str(payload.get("status", "bad")),
        summary=str(payload.get("summary", "")),
        steps_done=_count(payload.get("steps_done")),
        steps_total=_count(payload.get("steps_total")),
        variables=dict(payload.get("variables", {}) or {}),
        log=list(payload.get("log", []) or []),
        shots=list(payload.get("shots", []) or []),
        folder=str(payload.get("folder", "")),
        started=started,
    )


def load_records(root: Path, *, keep: int = KEEP) -> list[RunRecord]:
    """``runs/`` の記録を新しい順に読む。読めないものは黙って飛ばす。

    フォルダ名が時刻で始まるので、名前の降順がそのまま新しい順になる。
    壊れた 1 件で起動できなくなる方が困るので、例外は握る。
    """
    runs = Path(root) / "runs"
    if not runs.is_dir():
        return []
    records: list[RunRecord] = []
    try:
        folders = sorted((p for p in runs.iterdir() if p.is_dir()), reverse=True)
    except OSError:
        return []
    for folder in folders[:keep]:
        record = read_run(folder / RECORD_FILE)
        if record is not None:
            records.append(record)
    records.sort(key=lambda r: r.started or datetime.min, reverse=True)
    return records


def last_run_of(records: list[RunRecord], program: str) -> RunRecord | None:
    """そのプログラムが最後に走ったのはいつか。予定の判定に使う。"""
    for record in records:
        if record.program == program and record.started is not None:
            return record
    return None
