"""パンくず — その日に何をやったか。

常駐している間、r10 は同じ木の上を何度も行き来する。プログラムが終われば
根に戻る。**戻った先で「さっき何をしたか」を忘れていると、判定器は同じ
ことをもう一度やれと言う。**

だから 1 日 1 本、起きたことを時刻つきで書き足していく。これは 3 か所で
使う。

* 判定器に毎回渡す（:class:`r10.judge.prompt.Context` の ``trail``）
* 人が管理画面で読む（「きょうの記録」）
* あとで木を手入れするときの材料にする

``runs/`` の実行記録とは別物。あちらは 1 実行の証拠で、こちらは**1 日の
話の流れ**。聞かれたこと、人が答えたこと、判定器が迷ったことまで並ぶ。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

FOLDER = "sessions"
# 判定器に渡す行数。全部渡すと文脈が溢れ、古い話が新しい話を押し出す。
FOR_JUDGE = 24
WEEKDAYS = "月火水木金土日"
# 判定器には渡さない種類。**前の依頼でのやりとりが、次の依頼に混ざる。**
# 人が「スキルとは…」と答えた行が残っていて、次に Socia を頼んだときも判定器が
# 同じ話を持ち出した（利用者の報告）。いまの依頼の問答は依頼の側
# （``Errand.notes``）が持っているので、ここから渡す必要はない。
# 人が「きょう」で読むぶんには全部残す。
NOT_FOR_JUDGE = frozenset({"ask", "answer", "judge", "walk"})

KIND_MARK = {
    "start": "起動",
    "run": "実行",
    "done": "完了",
    "failed": "失敗",
    "judge": "判断",
    "ask": "質問",
    "answer": "返事",
    "teach": "教わった",
    "propose": "提案",
    "approve": "承認",
    "reject": "却下",
    "note": "メモ",
}


@dataclass(frozen=True)
class Entry:
    at: datetime
    kind: str
    text: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def clock(self) -> str:
        return self.at.strftime("%H:%M")

    @property
    def mark(self) -> str:
        return KIND_MARK.get(self.kind, self.kind)

    def line(self) -> str:
        return f"{self.clock} {self.mark} {self.text}".rstrip()

    def as_json(self) -> dict[str, Any]:
        out = {"at": self.at.isoformat(timespec="seconds"),
               "kind": self.kind, "text": self.text}
        if self.detail:
            out["detail"] = _plain(self.detail)
        return out

    @classmethod
    def of(cls, raw: dict[str, Any]) -> "Entry | None":
        if not isinstance(raw, dict):
            return None  # 壊れた行は読み飛ばす
        try:
            at = datetime.fromisoformat(str(raw["at"]))
        except (KeyError, ValueError):
            return None
        detail = raw.get("detail")
        return cls(at, str(raw.get("kind") or "note"), str(raw.get("text") or ""),
                   dict(detail) if isinstance(detail, dict) else {})


class Trail:
    """1 日ぶんのパンくず。追記だけで、書き換えない。

    壊れた行は読み飛ばす。**記録が壊れても実行は止めない**——記録のために
    業務が止まるのは本末転倒（:mod:`r10.session` の Journal と同じ立場）。
    """

    def __init__(self, root: Path | str, day: date | None = None):
        self.root = Path(root)
        self.day = day or date.today()
        self.folder = self.root / FOLDER
        self._cache: list[Entry] | None = None

    @property
    def path(self) -> Path:
        return self.folder / f"{self.day:%Y-%m-%d}.jsonl"

    # -- 書く --------------------------------------------------------------

    def add(self, kind: str, text: str, **detail: Any) -> Entry:
        entry = Entry(datetime.now(), kind, text.strip(), detail)
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry.as_json(), ensure_ascii=False) + "\n")
        except OSError:
            pass
        if self._cache is not None:
            self._cache.append(entry)
        return entry

    def judged(self, decision, detail: dict[str, Any]) -> Entry:
        """:class:`r10.judge.Judge` の記録口。そのまま渡せる形にしてある。"""
        kind = detail.get("kind") or "判断"
        if decision.ask:
            text = f"{kind}: 決められず人に聞くことにした（{decision.reason}）"
        else:
            text = f"{kind}: 「{decision.choice}」を選んだ（差 {decision.margin:.2f}）"
        return self.add("judge", text,
                        question=detail.get("question", ""),
                        choices=detail.get("choices", []),
                        chose=decision.choice, margin=round(decision.margin, 3),
                        scores={k: round(v, 3) for k, v in decision.scores.items()},
                        labels=detail.get("labels", {}),
                        latency_ms=decision.latency_ms, model=decision.model)

    # -- 読む --------------------------------------------------------------

    def entries(self) -> list[Entry]:
        if self._cache is None:
            self._cache = list(_read(self.path))
        return list(self._cache)

    def lines(self, limit: int = FOR_JUDGE) -> tuple[str, ...]:
        """判定器に渡す形。新しいほうを優先して、後ろから ``limit`` 行。"""
        # ``voice`` の印が付いた行は、声の依頼の**書き起こし**を含む。人が
        # 打っていない文字なので判定器には渡さない（D-055）。
        kept = [entry for entry in self.entries()
                if entry.kind not in NOT_FOR_JUDGE and not entry.detail.get("voice")]
        return tuple(entry.line() for entry in kept[-limit:])

    def heading(self) -> str:
        return f"{self.day:%Y-%m-%d}（{WEEKDAYS[self.day.weekday()]}）"

    def empty(self) -> bool:
        return not self.entries()


def days(root: Path | str, limit: int = 30) -> list[date]:
    """記録のある日を、新しい順に。管理画面の一覧に使う。"""
    folder = Path(root) / FOLDER
    if not folder.exists():
        return []
    found: list[date] = []
    for path in sorted(folder.glob("*.jsonl"), reverse=True):
        try:
            found.append(date.fromisoformat(path.stem))
        except ValueError:
            continue
        if len(found) >= limit:
            break
    return found


def _read(path: Path) -> Iterable[Entry]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        entry = Entry.of(raw)
        if entry is not None:
            yield entry


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def now_line(when: datetime | None = None) -> str:
    """``2026-09-20（日）09:31`` — 判定器に渡す「いま」。

    曜日を付けるのは、休日の判断が曜日で決まるから。数字だけ渡すと、
    モデルは曜日を自分で計算しようとして外す。
    """
    when = when or datetime.now()
    return f"{when:%Y-%m-%d}（{WEEKDAYS[when.weekday()]}）{when:%H:%M}"
