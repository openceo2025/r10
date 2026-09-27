"""スキルが「使える」か — 作りかけを、頼まれて走らせる候補にしない（D-066）。

r10 の木には、仕上がったスキルと作りかけのスキルが**同じ形で**並ぶ。やって
みせて録ったばかりのもの、作成モードの骨組み、ChatGPT に頼む前の空の器。
見分ける手立てが無かったので、「OpenCEO で X に投稿して。本文はテスト 2 回目
です」に、朝に録ったまま直していない「自動投稿」（1 手目が「0 を押す」、最後
の確かめが「ここに画面の文字を書いてください」のまま）を選んで走らせ、1 手目
で止まって「0 はどこですか」と聞いた（利用者の報告）。

スキルの状態は 2 つ。

    下書き  作りかけ。人が試す（エディタ・スキルの画面の「試す」）ことはできる。
            **頼まれて走らせる候補にはしない**
    使える  頼まれたら走らせる候補になる

決め方:

* element.yaml の ``status:`` に書く。**r10 が作ったもの（録画・骨組み）は
  下書きで生まれる**
* 下書きのスキルが**最後まで通ったら使える**になる（実行でも試しでも）
* 人がスキルの画面で切り替えられる（試せないもの——実際に投稿してしまう、
  など——は、見て確かめたうえで人が「使える」にする）
* ``status:`` の無いスキル（これより前に作ったもの・人が書いたもの）は中身で
  決める。どれか 1 つでも当たれば下書き:

  - 読めない・検査（:func:`r10.engine.validate`）に通らない
  - r10 が「ここは人が書く」と置いた印（:data:`UNFILLED`）が残っている

  書いてあっても、検査に通らない・印が残っているものは**使えるとは言わない**
  （走らせても、その手順で必ず止まる）。

プログラムは、呼ぶものが**全部**使えるときだけ使える。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

STATUS_KEY = "status"
DRAFT = "下書き"
READY = "使える"
STATES = (DRAFT, READY)

# r10 が作るものに置く「ここは人が書く」印。**書き足した場所と同じ文字を
# ここに置く**——作る側（録画・作成モード）はここから引く。
IME_TEXT = "（ここに打った日本語を書いてください）"
SKELETON_MARK = "中身をまだ書いていません"
UNNAMED_CLICK = "ここを押していました。押す場所を書き直してください"
# 前の録画が最後に足していた確かめ。いまの録画は足さない（書き直した古い
# スキルが残っているので、印としては持ち続ける）。
OLD_DONE_TEXT = "（ここに画面の文字を書いてください）"
OLD_DONE_EXPECT = "（候補を書いてください）"
UNFILLED = (IME_TEXT, SKELETON_MARK, UNNAMED_CLICK, OLD_DONE_TEXT, OLD_DONE_EXPECT)

ELEMENT_FILE = "element.yaml"
DRAFT_REASON = "下書きです（まだ最後まで通したことがありません）"
_STATUS_LINE = re.compile(rf"^{STATUS_KEY}\s*:.*$", re.MULTILINE)
_AFTER = re.compile(r"^(title|name)\s*:.*$", re.MULTILINE)


@dataclass(frozen=True)
class Readiness:
    """使えるか。使えないなら、なぜか（人に見せる文で）。"""

    ready: bool
    status: str = READY
    reasons: tuple[str, ...] = ()
    written: bool = False  # status: を書いてあるか（False なら中身から決めた）

    def why(self) -> str:
        return "、".join(self.reasons)

    @property
    def problems(self) -> tuple[str, ...]:
        """下書きであること以外の、直さないと使えない理由。"""
        return tuple(r for r in self.reasons if r != DRAFT_REASON)


_cache: dict[str, tuple[int, Readiness]] = {}


def _file(where: Path | str) -> Path:
    path = Path(where)
    return path if path.suffix.lower() in (".yaml", ".yml") else path / ELEMENT_FILE


def written_status(text: str) -> str:
    """``status:`` に書いてある状態。無ければ空。"""
    found = _STATUS_LINE.search(text or "")
    if not found:
        return ""
    value = found.group(0).split(":", 1)[1].strip().strip("'\"")
    return value if value in STATES else ""


def unfilled_in(text: str) -> list[str]:
    """残っている「ここは人が書く」印。"""
    return [mark for mark in UNFILLED if mark in (text or "")]


def of_skill(where: Path | str) -> Readiness:
    """スキル（element.yaml）が使えるか。ファイルが変わらなければ覚えておく。"""
    file = _file(where)
    try:
        stamp = file.stat().st_mtime_ns
    except OSError:
        return Readiness(False, DRAFT, ("element.yaml がありません",))
    key = str(file.resolve())
    cached = _cache.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    result = _judge_skill(file)
    _cache[key] = (stamp, result)
    return result


def _judge_skill(file: Path) -> Readiness:
    from r10.engine import ScenarioError, load_scenario, validate

    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        return Readiness(False, DRAFT, (f"読めません（{exc}）",))
    status = written_status(text)
    reasons: list[str] = []
    try:
        errors = [d for d in validate(load_scenario(file)) if d.severity == "error"]
    except ScenarioError as exc:
        errors = []
        reasons.append(f"書き方が正しくありません（{str(exc).splitlines()[0]}）")
    except Exception as exc:  # noqa: BLE001 - 検査が落ちても、落ちたと言う
        errors = []
        reasons.append(f"検査できません（{type(exc).__name__}）")
    if errors:
        reasons.append(f"検査に通りません（{errors[0].message}"
                       + (f" ほか {len(errors) - 1} 件" if len(errors) > 1 else "") + "）")
    marks = unfilled_in(text)
    if marks:
        reasons.append("書きかけの所があります（" + "、".join(marks) + "）")
    if status == DRAFT:
        reasons.insert(0, DRAFT_REASON)
    if reasons:
        return Readiness(False, DRAFT, tuple(reasons), bool(status))
    return Readiness(True, READY, (), bool(status))


def of_program(program: Any, *, load: Callable[[Path], Any] | None = None,
               _seen: tuple[str, ...] = ()) -> Readiness:
    """プログラムが使えるか。**呼ぶものが全部**使えるときだけ。

    ``load`` は参照先のプログラムを読む関数（``workspace.program``）。
    """
    calls = list(getattr(program, "calls", None) or [])
    if not calls:
        return Readiness(True)
    key = str(getattr(program, "folder", ""))
    if key in _seen:
        return Readiness(False, DRAFT, ("呼び出しが輪になっています",))
    names = dict(getattr(program, "callable_names", None) or {})
    reasons: list[str] = []
    for call in calls:
        thing = names.get(call)
        if thing is None:
            reasons.append(f"呼んでいる「{call}」が見つかりません")
            continue
        inner: Readiness | None = None
        if hasattr(thing, "calls") and hasattr(thing, "folder"):  # 子プログラム
            inner = of_program(thing, load=load, _seen=(*_seen, key))
        else:
            kind = getattr(thing, "kind", "missing")
            target = getattr(thing, "target", None)
            if kind == "element" and target is not None:
                inner = of_skill(Path(target))
            elif kind == "program" and target is not None and load is not None:
                child = load(Path(target))
                inner = (of_program(child, load=load, _seen=(*_seen, key))
                         if child is not None else
                         Readiness(False, DRAFT, ("参照先のプログラムを読めません",)))
            else:
                reasons.append(f"「{call}」の参照先が見つかりません")
                continue
        if not inner.ready:
            reasons.append(f"「{call}」: {inner.why()}")
    if reasons:
        return Readiness(False, DRAFT, tuple(reasons))
    return Readiness(True)


def with_status(text: str, status: str) -> str:
    """``status:`` を書き換えた本文。コメントや並びは崩さない。"""
    if status not in STATES:
        raise ValueError(f"状態は {'・'.join(STATES)} のどちらかです: {status}")
    line = f"{STATUS_KEY}: {status}"
    if _STATUS_LINE.search(text):
        return _STATUS_LINE.sub(line, text, count=1)
    anchor = None
    for found in _AFTER.finditer(text):
        if found.group(1) == "title" or anchor is None:
            anchor = found
    if anchor is not None and anchor.group(0).split(":", 1)[1].strip() in (
            "|", ">", "|-", ">-", "|+", ">+"):
        anchor = None  # 複数行の題の途中には挟まない
    if anchor is not None:
        return text[:anchor.end()] + "\n" + line + text[anchor.end():]
    return line + "\n" + text


def mark(where: Path | str, status: str) -> None:
    """スキルの状態を書く（人がスキルの画面で切り替えたとき）。"""
    file = _file(where)
    text = file.read_text(encoding="utf-8")
    file.write_text(with_status(text, status), encoding="utf-8")


def promote(where: Path | str) -> bool:
    """**最後まで通った**下書きを使えるにする。変えたら True。

    印が残っている・検査に通らないものは、通っても変えない（通ったのは、
    たまたまその手順まで来なかっただけかもしれない）。
    """
    from r10.engine import load_scenario, validate

    file = _file(where)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError:
        return False
    if written_status(text) != DRAFT or unfilled_in(text):
        return False
    try:
        if [d for d in validate(load_scenario(file)) if d.severity == "error"]:
            return False
    except Exception:  # noqa: BLE001 - 検査できなければ下書きのまま
        return False
    file.write_text(with_status(text, READY), encoding="utf-8")
    return True


def carry_status(old: str, new: str) -> str:
    """貼り替えた本文に、前の状態を引き継ぐ（貼った側が書いていなければ）。

    ChatGPT から貼った element.yaml は ``status:`` を書かないことが多い。
    骨組み（下書き）を貼り替えただけで使えるになると、一度も通していない
    スキルが頼まれて走る。
    """
    before = written_status(old)
    if not before or written_status(new):
        return new
    return with_status(new, before)


__all__ = ["DRAFT", "DRAFT_REASON", "IME_TEXT", "OLD_DONE_EXPECT", "OLD_DONE_TEXT", "READY",
           "Readiness", "SKELETON_MARK", "STATES", "STATUS_KEY", "UNFILLED",
           "UNNAMED_CLICK", "carry_status", "mark", "of_program", "of_skill",
           "promote", "unfilled_in", "with_status", "written_status"]
