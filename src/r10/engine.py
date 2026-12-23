"""Loading, checking and running scenarios.

The engine's job is narrow: turn each step into a locator resolution and, if it
resolves unambiguously, an action.  Everything interesting about *how* a
locator resolves lives in :mod:`r10.matching` and :mod:`r10.layout`.

Two behaviours here are load-bearing rather than incidental:

* **Failures are written for the author, not the maintainer.**  A step that
  cannot resolve prints what was searched, what was nearby, and what to change.
  That text is the feedback channel back into the chat that wrote the scenario,
  so it is part of the product (docs/SPEC.md §7).
* **``--dry`` never acts and never aborts.**  It reports every step, so one run
  tells the author about all their mistakes instead of the first one.
"""

from __future__ import annotations

import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Sequence

from r10 import layout, template, x_safety
from r10.matching import (
    Intent,
    MatchPolicy,
    MatchResult,
    MatchStatus,
    contains_similarity,
    find,
    fused_candidates,
    narrow,
    snap,
)
from r10.normalize import normalize, to_minutes, to_number
from r10.types import FULL_SCREEN, Box, Region, Screen, group_rows
from r10.variables import Context, VariableError, expand, expand_deep

VERBS = (
    "launch", "window", "click", "click_near", "click_cell", "type", "paste",
    "paste_image", "close_tab", "choose_file", "shot",
    "key", "wait", "wait_gone", "scroll", "scroll_until", "read", "verify",
    "confirm", "sleep", "uses", "image", "judge", "point", "browser", "copy",
    "verify_account", "verify_posted", "verify_article", "verify_unpublished",
    "clear_field", "stop_if_visible",
)
MODIFIERS = (
    "say", "timeout", "retry", "optional", "in_section", "until",
    "when_visible", "unless_visible", "scrolls",
)
# scroll_until が何回スクロールするか。`retry`（ステップ全体の再試行）とは別物。
# 同じ名前を 2 つの意味で使っていたせいで、retry: 3 が 12 回スクロールした。
DEFAULT_SCROLLS = 12
# `window` is both a verb and a modifier; the parser decides by context.
LOCATOR_KEYS = ("text", "image", "in_section", "until", "occurrence", "offset")
# window: は「この画面を出せ」という 1 つの意図。無ければ起動する、まで含む
WINDOW_KEYS = ("app", "title", "launch")
# 画像は文字と同じ数え方をする。何番目かは**指定の中**に書く（修飾子ではない）。
# `offset` は「探す場所」ではなく「押す場所」をずらす（D-040）。
IMAGE_KEYS = ("name", "occurrence", "offset")
CELL_KEYS = (
    "in_row", "column", "right_of", "left_of", "text", "image", "value",
    "in_section", "until", "expect", "as", "occurrence", "side", "offset",
)
# `read` with `rows: true` returns the whole table instead of one cell.  It is a
# different shape with different keys, so it is checked separately.
TABLE_KEYS = ("rows", "in_table", "columns", "where", "expect", "in_section", "until")
# `judge` は**印を付けた判断の場所**。ここだけで SLM が呼ばれる（D-042）。
JUDGE_KEYS = ("question", "choices", "rows", "in_section", "until", "look",
              "ask", "margin")
ROWS_KEYS = ("in_table", "columns", "where", "in_section", "until")
# `point` は**判定器に場所を探させて押す**（画面を 4 分割して選ばせる、D-059）。
POINT_KEYS = ("what", "in_section", "unsure")
# `browser` は**登録したアカウントのプロファイルで、URL を新しいタブに開く**（D-063）。
BROWSER_KEYS = ("account", "url", "title", "as", "resume_window", "resume_url")
# `copy` は**入力欄の中身を全部コピーして読む**（完全一致で確かめるため、D-063）。
COPY_KEYS = ("name", "after", "visible")
# `paste: {markdown:}` は**書式付きで貼る**（note の本文、D-083）。`as` に、貼った
# 本文が欄に入ったときの形（照合用、r10.article.visible）を入れる。
PASTE_KEYS = ("markdown", "as")
# `paste_image` は**画像をクリップボード経由で貼る**（note の本文、D-083）。
# 引数はパスそのもの、または {path: ...}。パスは手順を書いたファイルのフォルダが基点。
PASTE_IMAGE_KEYS = ("path",)
# `choose_file` は**Windows のファイル選択の窓で、決まったファイルを選ぶ**（D-084）。
# `paste_image` と同じく、相対パスは手順を書いたファイルのフォルダが基点。
CHOOSE_FILE_KEYS = ("path",)
# `shot` は**いま見えている画面を PNG に残す**（D-084）。1記事=1回の実行の中で
# 見出し画像や本文を目で確かめるため。パスの基点は `choose_file` と同じ。
SHOT_KEYS = ("path",)
# `close_tab` は**いまのタブを閉じる**。閉じる確認が出たら「離れる」を押す（D-084）。
# 確認の窓を待つ既定の秒数。`timeout` で変えられる。
CLOSE_TAB_TIMEOUT = 5.0
# 確認の窓が出てから、ボタンを読むまでに待つ秒数。窓は滑り込んでくるので、
# すぐ読むと位置がずれて押し損ねる（2026-10-19 の実機）。
DIALOG_SETTLE = 0.6
# Chrome の「このサイトを離れますか？」の窓の題名。英語版も見る。
LEAVE_DIALOG_TITLES = (
    "このサイトを離れますか",
    "サイトを離れますか",
    "leave site",
    "leave this site",
)
# 確認の窓で押すボタン。本文中の語と取り違えないよう、窓の中だけを読む。
# Chrome の日本語の確認では、ボタンは「このページを離れる」（2026-10-19 の実機）。
# 「離れる」だけを探すと見つからず、正しいボタンの前で止まってしまう。
LEAVE_LABELS = ("離れる", "このページを離れる", "leave")
# Windows のファイル選択の窓の題名。`開く` だけでは「OpenAI」のような題名に
# 当たるので、題名そのもの・「ファイルを開く」・「ファイルを選択」に限る。
FILE_DIALOG_TITLES = ("ファイルを開く", "ファイルを選択", "open", "開く")
# `verify_account` の形。`prefix` は ID の前に付く印（X は "@"）。空なら、文字の
# かたまり全体が ID（note の設定のページは「note ID」の下に ID だけを出す）。
ACCOUNT_KEYS = ("handle", "area", "prefix")
# `verify_posted` は**投稿が載ったことを、自分のページで確かめる**（D-065）。
POSTED_KEYS = ("text", "handle", "url", "as", "recent")
# `verify_article` は**公開された記事を、そのページで確かめる**（note、D-083）。
ARTICLE_KEYS = ("url", "title", "as")
# 人が確かめられる数に抑える。これを超える表は where で絞ってもらう。
MAX_MARKS = 20
DEFAULT_TIMEOUT = 10.0
# 見るだけの手順で、前面を外れた窓を取り返してよい回数（1 回の実行あたり）。
RECLAIMS = 3
POLL_INTERVAL = 0.4
# wait_gone が「消えた」と言うのに要る、続けて見えなかった回数。
GONE_LOOKS = 2


class ScenarioError(Exception):
    """The scenario file is not valid."""


class StepFailure(Exception):
    """A step could not be completed.  The message is meant for the author."""

    def __init__(self, message: str, *, reason: str = "", step: "Step | None" = None):
        super().__init__(message)
        self.reason = reason
        self.step = step


class Status(Enum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"
    UNCHECKED = "unchecked"  # dry run: nothing to verify without acting


@dataclass
class Step:
    verb: str
    argument: Any
    modifiers: dict[str, Any] = field(default_factory=dict)
    index: int = 0
    source: str = ""  # 画面に出す短い名前
    file: Path | None = None  # 実体の場所。画像部品を引く基点になる

    @property
    def say(self) -> str:
        return str(self.modifiers.get("say") or "")

    @property
    def label(self) -> str:
        head = f"step {self.index}"
        return f"{head} 「{self.say}」" if self.say else head

    @property
    def timeout(self) -> float:
        return float(self.modifiers.get("timeout", DEFAULT_TIMEOUT))


@dataclass
class Scenario:
    name: str
    title: str
    description: str
    inputs: dict[str, Any]
    outputs: dict[str, Any]
    options: dict[str, Any]
    steps: list[Step]
    path: Path | None = None


@dataclass
class Diagnostic:
    severity: str  # "error" | "warning"
    message: str
    where: str = ""

    def __str__(self) -> str:
        mark = "✗" if self.severity == "error" else "!"
        return f"  {mark} {self.where + ': ' if self.where else ''}{self.message}"


@dataclass
class StepOutcome:
    step: Step
    status: Status
    detail: str = ""
    elapsed: float = 0.0
    reason: str = ""  # 失敗したときの種類（not_found / timeout / …）


@dataclass
class RunResult:
    ok: bool
    outcomes: list[StepOutcome]
    outputs: dict[str, Any]
    reads: dict[str, Any]
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def failed(self) -> list[StepOutcome]:
        return [o for o in self.outcomes if o.status is Status.FAILED]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _as_steps(raw: Any, source: str, file: Path | None = None) -> list[Step]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ScenarioError(f"{source}: steps はリストである必要があります")
    steps: list[Step] = []
    for i, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise ScenarioError(f"{source}: step {i} がマッピングではありません")
        verbs = [k for k in entry if k in VERBS]
        # `window` alone on a step is the verb; alongside another verb it scopes
        # that step only.
        if len(verbs) > 1 and "window" in verbs:
            verbs = [v for v in verbs if v != "window"]
        if not verbs:
            known = ", ".join(sorted(entry))
            raise ScenarioError(
                f"{source}: step {i} に動詞がありません（キー: {known}）\n"
                f"  使える動詞: {', '.join(VERBS)}"
            )
        if len(verbs) > 1:
            raise ScenarioError(
                f"{source}: step {i} に動詞が複数あります: {', '.join(verbs)}\n"
                "  1 ステップ = 動詞 1 つです"
            )
        verb = verbs[0]
        modifiers = {k: v for k, v in entry.items() if k != verb}
        steps.append(Step(verb, entry[verb], modifiers, i, source, file))
    return steps


def load_scenario(path: str | Path) -> Scenario:
    import yaml

    file = Path(path)
    if not file.exists():
        raise ScenarioError(f"シナリオが見つかりません: {file}")
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ScenarioError(f"{file.name}: YAML として読めません\n{exc}") from exc
    if not isinstance(data, dict):
        raise ScenarioError(f"{file.name}: 最上位はマッピングである必要があります")

    return Scenario(
        name=str(data.get("name") or file.stem),
        title=str(data.get("title") or data.get("name") or file.stem),
        description=str(data.get("description") or ""),
        inputs=dict(data.get("inputs") or {}),
        outputs=dict(data.get("outputs") or {}),
        options=dict(data.get("options") or {}),
        steps=_as_steps(data.get("steps"), file.name, file),
        path=file,
    )


def resolve_fragment(target: str, origin: Path | None) -> Path:
    """Find a fragment referenced by ``uses``.

    Paths are written relative to the scenarios root (``fragments/x.yaml``) but
    scenarios live in subdirectories, so the search walks upward.  Keeping this
    forgiving matters: the path is typed by someone in a chat window who cannot
    see the tree.
    """
    candidate = Path(target)
    if candidate.is_absolute() and candidate.exists():
        return candidate
    bases: list[Path] = []
    if origin is not None:
        here = origin.parent if origin.is_file() else origin
        bases.extend([here, *here.parents[:3]])
    bases.append(Path.cwd())
    bases.append(Path.cwd() / "scenarios")
    for base in bases:
        found = base / candidate
        if found.exists():
            return found
    tried = "\n".join(f"    {b / candidate}" for b in bases)
    raise ScenarioError(f"共有部品が見つかりません: {target}\n  探した場所:\n{tried}")


def flatten(scenario: Scenario, *, _seen: tuple[str, ...] = ()) -> list[Step]:
    """Expand every ``uses`` in place, refusing to loop."""
    key = str(scenario.path.resolve()) if scenario.path else scenario.name
    if key in _seen:
        chain = " -> ".join([*_seen, key])
        raise ScenarioError(f"共有部品が循環しています:\n  {chain}")

    out: list[Step] = []
    for step in scenario.steps:
        if step.verb != "uses":
            out.append(step)
            continue
        spec = step.argument
        if isinstance(spec, dict):
            target = spec.get("fragment")
            args = dict(spec.get("with") or {})
        else:
            target, args = spec, {}
        if not target:
            raise ScenarioError(f"{step.label}: uses にファイルが指定されていません")

        fragment = load_scenario(resolve_fragment(str(target), scenario.path))
        for name, value in args.items():
            fragment.inputs.setdefault(name, {})
            if isinstance(fragment.inputs[name], dict):
                fragment.inputs[name]["default"] = value
            else:
                fragment.inputs[name] = {"default": value}
        inner = flatten(fragment, _seen=(*_seen, key))
        for child in inner:
            merged = dict(child.modifiers)
            # A modifier on the `uses` step applies to everything it pulls in,
            # unless the fragment already said otherwise.
            for mod in ("in_section", "window"):
                if mod in step.modifiers:
                    merged.setdefault(mod, step.modifiers[mod])
            child.modifiers = merged
            child.source = f"{fragment.path.name if fragment.path else target}"
            child.file = fragment.path
            out.append(child)
    for i, step in enumerate(out, start=1):
        step.index = i
    return out


# ---------------------------------------------------------------------------
# Static validation — everything checkable without a screen
# ---------------------------------------------------------------------------


def _check_locator(value: Any, where: str, out: list[Diagnostic],
                   folder: Path | None = None) -> None:
    if isinstance(value, (str, list)):
        return
    if isinstance(value, dict):
        unknown = set(value) - set(LOCATOR_KEYS)
        if unknown:
            out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))
        if "image" in value:
            if "offset" in value:
                # 押さない動詞に押す位置は要らない。書けると「効くのかも」と
                # 思わせるので、その場で断る。
                out.append(Diagnostic(
                    "error", "offset は image（押す）にだけ書けます。"
                             "wait / wait_gone / scroll_until は探すだけです",
                    where))
            if "text" in value:
                out.append(Diagnostic(
                    "error", "text と image は同時に書けません。どちらか一方に"
                             "してください（探すのと押すのは同じ目で／D-032）", where))
            _check_part(value.get("image"), where, out, folder)
            return
        if "text" not in value:
            out.append(Diagnostic("error", "text か image がありません", where))
        return
    out.append(Diagnostic("error", f"文字列か辞書である必要があります: {value!r}", where))


def _check_part(name: Any, where: str, out: list[Diagnostic],
                folder: Path | None) -> None:
    """画像部品が実際に置かれているか。撮り忘れは保存時に分かるべき。"""
    if not isinstance(name, str) or not name.strip():
        out.append(Diagnostic("error", "image は画像部品の名前です", where))
        return
    if folder is not None and template.find_part(folder, name) is None:
        names = "、".join(p.stem for p in template.parts_in(folder))
        out.append(Diagnostic(
            "error",
            f"画像「{name}」がフォルダにありません（あるのは: {names or 'なし'}）"
            "  → 管理画面の「スキャン」で撮ってください", where))


def _check_cell(spec: Any, where: str, out: list[Diagnostic]) -> None:
    if not isinstance(spec, dict):
        out.append(Diagnostic("error", f"辞書である必要があります: {spec!r}", where))
        return
    unknown = set(spec) - set(CELL_KEYS)
    if unknown:
        out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))
    if "image" in spec:
        # 画像しか手がかりが無い画面でも値を返せるようにする。画像が出ていた
        # ことが答えなので、返すのは決め打ちの値でよい（D-036）。
        if not str(spec.get("value", "")).strip():
            out.append(Diagnostic(
                "error", "image で読むときは value（画像が出ていたら返す値）が"
                         "要ります", where))
        for key in ("in_row", "right_of", "left_of", "text"):
            if key in spec:
                out.append(Diagnostic(
                    "error", f"image と {key} は同時に書けません", where))
        return
    if not any(k in spec for k in ("in_row", "right_of", "left_of", "text")):
        out.append(Diagnostic(
            "error",
            "どこを読むかがありません。表なら in_row + column、ラベルの隣なら "
            "right_of / left_of、画面に出ている文字そのものなら text、"
            "文字が無いなら image + value",
            where))
    if "in_row" in spec and "column" not in spec:
        out.append(Diagnostic("error", "in_row には column が必要です", where))
    if spec.get("as") not in (None, "text", "number", "duration"):
        out.append(
            Diagnostic("error", f"as は text/number/duration です: {spec.get('as')!r}", where)
        )

    # The rules that exist because they were observed to break (SPEC §5).
    anchor = spec.get("in_row")
    if isinstance(anchor, dict):
        anchor = anchor.get("text")
    anchors = anchor if isinstance(anchor, list) else [anchor]
    if any(isinstance(a, str) and "${today" in a for a in anchors if a):
        if not spec.get("in_section"):
            out.append(
                Diagnostic(
                    "warning",
                    "日付を行の目印にするなら in_section で節を絞ってください"
                    "（同じ日付が別の表にも出て、解決できなくなります）",
                    where,
                )
            )


def _check_table(spec: dict[str, Any], where: str, out: list[Diagnostic]) -> None:
    """Rules for ``read: {名前: {rows: true, ...}}``.

    The one rule worth arguing about is that every column named in ``where``
    must also appear in ``expect``.  Filtering on an OCR'd value without a
    catalogue drops the rows the OCR mangled *silently* — the scenario reports
    "3 rows" when there were 4, and nobody ever learns which one went missing.
    Requiring the catalogue turns that into a loud failure on the bad cell.
    """
    unknown = set(spec) - set(TABLE_KEYS)
    if unknown:
        out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))

    if "in_table" not in spec:
        out.append(Diagnostic(
            "error", "in_table がありません（表の見出しをひとつ挙げてください）", where))

    columns = spec.get("columns")
    if not isinstance(columns, dict) or not columns:
        out.append(Diagnostic("error", "columns は {取り出す名前: 見出し} が必要です", where))
        columns = {}

    expect = spec.get("expect")
    if expect is not None and not isinstance(expect, dict):
        out.append(Diagnostic(
            "error", "rows のときの expect は {列名: [候補]} です（一覧全体ではなく列ごと）",
            where))
        expect = {}
    expect = expect or {}
    for name in expect:
        if name not in columns:
            out.append(Diagnostic("error", f"expect の {name} が columns にありません", where))

    condition = spec.get("where")
    if condition is not None and not isinstance(condition, dict):
        out.append(Diagnostic("error", "where は {列名: 値} が必要です", where))
        condition = {}
    for name in (condition or {}):
        if name not in columns:
            out.append(Diagnostic("error", f"where の {name} が columns にありません", where))
        elif name not in expect:
            out.append(Diagnostic(
                "error",
                f"where で絞る {name} には expect の候補一覧が要ります"
                "（OCR が崩れた行を黙って落とさないため）",
                where,
            ))


def _check_judge(spec: Any, where: str, out: list[Diagnostic]) -> None:
    """``judge:`` の書き方を見る。**選ばせるものが無い judge は書き損じ。**"""
    if not isinstance(spec, dict):
        out.append(Diagnostic(
            "error", "judge は {question:, choices: […]} か {question:, rows: {…}} です",
            where))
        return
    unknown = set(spec) - set(JUDGE_KEYS)
    if unknown:
        out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))
    if not str(spec.get("question") or "").strip():
        out.append(Diagnostic(
            "error", "question がありません。何を決めたいのかを日本語で書いてください",
            where))

    has_choices = isinstance(spec.get("choices"), list) and spec["choices"]
    rows = spec.get("rows")
    if has_choices and rows:
        out.append(Diagnostic(
            "error", "choices と rows は同時に書けません。どちらか 1 つです", where))
    elif has_choices:
        if len(spec["choices"]) < 2:
            out.append(Diagnostic(
                "error", "choices は 2 つ以上必要です（1 つなら判断ではありません）",
                where))
        if len(spec["choices"]) > MAX_MARKS:
            out.append(Diagnostic(
                "error", f"choices が多すぎます（{MAX_MARKS} 個まで）", where))
    elif rows:
        if not isinstance(rows, dict):
            out.append(Diagnostic("error", "rows は {in_table: 見出し} です", where))
        else:
            bad = set(rows) - set(ROWS_KEYS)
            if bad:
                out.append(Diagnostic(
                    "error", f"rows の不明なキー: {', '.join(sorted(bad))}", where))
            if not str(rows.get("in_table") or "").strip():
                out.append(Diagnostic(
                    "error", "rows に in_table がありません（表の列見出しを 1 つ）",
                    where))
    else:
        out.append(Diagnostic(
            "error", "choices か rows のどちらかが要ります", where))


def validate(scenario: Scenario, steps: Sequence[Step] | None = None) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    items = list(steps if steps is not None else scenario.steps)

    # outputs が無い実行要素は **Action-only element**（窓を出す・最大化する・
    # キーを押す、など）。最後の手順まで通れば成功で、値は返さない（D-070）。
    # 以前はここで「Capability になれません」と警告していたので、警告を消す
    # ためだけに read を足し、その OCR の読み違いで正しい操作が止まった。
    # **outputs を書いたなら**、それを作る手順が要る（下の検査、これまでどおり）。

    for step in items:
        where = step.label
        unknown = set(step.modifiers) - set(MODIFIERS) - {"window"}
        if unknown:
            out.append(
                Diagnostic("error", f"不明な修飾子: {', '.join(sorted(unknown))}", where)
            )

        if step.verb == "window" and isinstance(step.argument, dict):
            unknown = set(step.argument) - set(WINDOW_KEYS)
            if unknown:
                out.append(Diagnostic(
                    "error", f"不明なキー: {', '.join(sorted(unknown))}", where))
            if not (step.argument.get("app") or step.argument.get("title")):
                out.append(Diagnostic(
                    "error", "window に app（または title）がありません", where))

        if step.verb == "scroll_until" and "retry" in step.modifiers:
            out.append(Diagnostic(
                "warning",
                f"スクロールの回数は scrolls で指定します（既定 {DEFAULT_SCROLLS}）。"
                "retry はステップ全体の再試行なので、両方効いて回数が掛け算に"
                "なります",
                where))

        origin = step.file or scenario.path
        folder = origin.parent if origin else None
        if step.verb in ("click", "wait", "wait_gone", "scroll_until", "stop_if_visible"):
            _check_locator(step.argument, where, out, folder)
        elif step.verb == "click_near":
            if not isinstance(step.argument, dict):
                out.append(Diagnostic("error", "click_near は辞書が必要です", where))
            else:
                if "text" not in step.argument:
                    out.append(Diagnostic("error", "click_near に text がありません", where))
                side = step.argument.get("side", "right")
                if side not in layout.SIDES:
                    out.append(
                        Diagnostic("error", f"side が不正です: {side!r}", where)
                    )
        elif step.verb in ("click_cell",):
            _check_cell(step.argument, where, out)
        elif step.verb == "read":
            if not isinstance(step.argument, dict) or not step.argument:
                out.append(Diagnostic("error", "read は {名前: セル指定} が必要です", where))
            else:
                for name, spec in step.argument.items():
                    if isinstance(spec, dict) and spec.get("rows"):
                        _check_table(spec, f"{where} / read.{name}", out)
                    else:
                        _check_cell(spec, f"{where} / read.{name}", out)
        elif step.verb == "image":
            name = step.argument
            if isinstance(name, dict):
                unknown = set(name) - set(IMAGE_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"不明なキー: {', '.join(sorted(unknown))}", where))
                try:
                    _offset(name.get("offset"))
                except ScenarioError as exc:
                    out.append(Diagnostic("error", str(exc), where))
                name = name.get("name")
            if not isinstance(name, str) or not name.strip():
                out.append(Diagnostic(
                    "error", 'image は画像部品の名前です（{name:, occurrence:} でも可）',
                    where))
            else:
                _check_part(name, where, out, folder)
        elif step.verb == "browser":
            spec = step.argument
            if not isinstance(spec, dict):
                out.append(Diagnostic(
                    "error", "browser は {account:, url:} です", where))
            else:
                unknown = set(spec) - set(BROWSER_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"browser の不明なキー: {', '.join(sorted(unknown))}", where))
                for key in ("account", "url"):
                    if not str(spec.get(key) or "").strip():
                        out.append(Diagnostic("error", f"browser に {key} がありません", where))
                url = str(spec.get("url") or "")
                if url and not url.startswith(("https://", "${")):
                    out.append(Diagnostic("error", "browser の url は https:// で始めます",
                                          where))
        elif step.verb == "copy":
            spec = step.argument
            name = spec.get("name") if isinstance(spec, dict) else spec
            if isinstance(spec, dict):
                unknown = set(spec) - set(COPY_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"copy の不明なキー: {', '.join(sorted(unknown))}", where))
            if not isinstance(name, str) or not name.strip():
                out.append(Diagnostic(
                    "error", "copy は読んだ中身を入れる名前です（例: copy: 入力欄の中身）",
                    where))
        elif step.verb == "paste" and isinstance(step.argument, dict):
            spec = step.argument
            unknown = set(spec) - set(PASTE_KEYS)
            if unknown:
                out.append(Diagnostic(
                    "error", f"paste の不明なキー: {', '.join(sorted(unknown))}", where))
            if not str(spec.get("markdown") or "").strip():
                out.append(Diagnostic(
                    "error", 'paste は貼る文字か {markdown: "${input.本文}", as:} です', where))
        elif step.verb == "paste_image":
            spec = step.argument
            if isinstance(spec, dict):
                unknown = set(spec) - set(PASTE_IMAGE_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"paste_image の不明なキー: {', '.join(sorted(unknown))}",
                        where))
                spec = spec.get("path")
            if not isinstance(spec, str) or not spec.strip():
                out.append(Diagnostic(
                    "error",
                    "paste_image は画像のパスです（例: paste_image: 挿絵.png、"
                    'または {path: "${input.挿絵}"}）', where))
        elif step.verb == "choose_file":
            spec = step.argument
            if isinstance(spec, dict):
                unknown = set(spec) - set(CHOOSE_FILE_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"choose_file の不明なキー: {', '.join(sorted(unknown))}",
                        where))
                spec = spec.get("path")
            if not isinstance(spec, str) or not spec.strip():
                out.append(Diagnostic(
                    "error",
                    "choose_file はファイルのパスです（例: choose_file: 見出し.png、"
                    'または {path: "${input.見出し画像}"}）', where))
        elif step.verb == "shot":
            spec = step.argument
            if isinstance(spec, dict):
                unknown = set(spec) - set(SHOT_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"shot の不明なキー: {', '.join(sorted(unknown))}",
                        where))
                spec = spec.get("path")
            if not isinstance(spec, str) or not spec.strip():
                out.append(Diagnostic(
                    "error",
                    "shot は保存する画像のパスです（例: shot: 確認.png、"
                    'または {path: "${input.確認の画像}"}）', where))
        elif step.verb == "close_tab":
            if step.argument not in (None, "", {}):
                out.append(Diagnostic(
                    "error", "close_tab は引数を取りません（例: close_tab:）", where))
        elif step.verb == "verify_account" and isinstance(step.argument, dict):
            spec = step.argument
            unknown = set(spec) - set(ACCOUNT_KEYS)
            if unknown:
                out.append(Diagnostic(
                    "error", f"verify_account の不明なキー: {', '.join(sorted(unknown))}",
                    where))
            if not str(spec.get("handle") or "").strip():
                out.append(Diagnostic("error", "verify_account に handle がありません", where))
            if str(spec.get("area") or "left_bottom") not in AREAS:
                out.append(Diagnostic(
                    "error", f"verify_account の area は {' / '.join(AREAS)} です", where))
        elif step.verb in ("verify_article", "verify_unpublished"):
            spec = step.argument
            if not isinstance(spec, dict) or not str(spec.get("url") or "").strip():
                out.append(Diagnostic(
                    "error", 'verify_article は {url: "https://note.com/…/n/", title:, as:} です',
                    where))
            else:
                unknown = set(spec) - set(ARTICLE_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"verify_article の不明なキー: {', '.join(sorted(unknown))}",
                        where))
                if not str(spec.get("url")).startswith(("https://", "${")):
                    out.append(Diagnostic(
                        "error", "verify_article の url は https:// で始めます", where))
                if not str(spec.get("title") or "").strip():
                    out.append(Diagnostic(
                        "error", "verify_article に title（ページで確かめる題名）がありません",
                        where))
        elif step.verb == "verify_posted":
            spec = step.argument
            if not isinstance(spec, dict) or not str(spec.get("text") or "").strip():
                out.append(Diagnostic(
                    "error", 'verify_posted は {text: "${input.本文}", handle:, url:} です',
                    where))
            else:
                unknown = set(spec) - set(POSTED_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"verify_posted の不明なキー: {', '.join(sorted(unknown))}",
                        where))
                urls = spec.get("url") or []
                for url in urls if isinstance(urls, list) else [urls]:
                    if not str(url).startswith(("https://", "${")):
                        out.append(Diagnostic(
                            "error", "verify_posted の url は https:// で始めます", where))
                        break
        elif step.verb == "point":
            spec = step.argument
            if isinstance(spec, dict):
                unknown = set(spec) - set(POINT_KEYS)
                if unknown:
                    out.append(Diagnostic(
                        "error", f"point の不明なキー: {', '.join(sorted(unknown))}", where))
                spec = spec.get("what")
            if not isinstance(spec, str) or not spec.strip():
                out.append(Diagnostic(
                    "error", 'point は押すものの説明です（例: point: "青い『送信』ボタン"）',
                    where))
        elif step.verb == "judge":
            if not isinstance(step.argument, dict) or not step.argument:
                out.append(Diagnostic(
                    "error", "judge は {名前: 判断の指定} が必要です", where))
            else:
                for name, spec in step.argument.items():
                    _check_judge(spec, f"{where} / judge.{name}", out)
        elif step.verb == "verify":
            if not isinstance(step.argument, (dict, str, list)):
                out.append(Diagnostic("error", "verify の書き方が不正です", where))
        elif step.verb == "sleep":
            try:
                float(step.argument)
            except (TypeError, ValueError):
                out.append(Diagnostic("error", "sleep は秒数です", where))
            else:
                out.append(
                    Diagnostic("warning", "sleep より wait を使ってください（SPEC.md §5.3）", where)
                )
        elif step.verb == "scroll":
            if isinstance(step.argument, dict):
                side = step.argument.get("direction", "down")
                if side not in ("up", "down", "left", "right"):
                    out.append(Diagnostic("error", f"direction が不正です: {side!r}", where))

    produced = {
        name
        for step in items
        if step.verb in ("read", "judge") and isinstance(step.argument, dict)
        for name in step.argument
    }
    # copy: と browser: も値を作る（copy は名前、browser は as の名前）
    for step in items:
        if step.verb == "copy":
            spec = step.argument
            produced.add(str(spec.get("name") if isinstance(spec, dict) else spec))
        elif step.verb == "browser" and isinstance(step.argument, dict):
            produced.add(str(step.argument.get("as") or "アカウント"))
        elif step.verb == "verify_article" and isinstance(step.argument, dict):
            produced.add(str(step.argument.get("as") or "記事のURL"))
        elif (step.verb == "verify_posted" and isinstance(step.argument, dict)
              and step.argument.get("as")):
            produced.add(str(step.argument["as"]))
        elif step.verb == "paste" and isinstance(step.argument, dict) and step.argument.get("as"):
            produced.add(str(step.argument["as"]))
    for name in scenario.outputs:
        if name not in produced:
            out.append(
                Diagnostic("error", f"outputs の {name} を read しているステップがありません")
            )
    return out


# ---------------------------------------------------------------------------
# Failure reporting — the text that goes back into the chat
# ---------------------------------------------------------------------------

REASON_HINTS = {
    MatchStatus.NOT_FOUND: "表記を確認してください。`r10 scan` の結果を貼ると確実です",
    MatchStatus.AMBIGUOUS: "より具体的な文字にするか、in_section で範囲を絞ってください",
    MatchStatus.MULTIPLE: "occurrence を指定するか、in_section で範囲を絞ってください",
    MatchStatus.FEATURELESS: "その画像には模様がありません。周囲を広めに含めて撮り直してください",
}


def describe(step: Step, what: str, result: MatchResult, region: Region | None) -> str:
    scope = region.label if region is not None else "画面全体"
    lines = [
        f"✗ {step.label}: {what} を解決できません",
        f"  理由: {result.status.value.upper()}",
        f"  探索範囲: {scope}",
    ]
    near = result.near_misses()
    if near:
        lines.append("  画面で近かった文字:")
        for candidate in near:
            box = candidate.box
            lines.append(
                f"      「{box.text}」  類似 {candidate.score:.2f}  at ({box.cx}, {box.cy})"
            )
    else:
        lines.append("  画面に文字が見つかりませんでした")
    hint = REASON_HINTS.get(result.status)
    if hint:
        lines.append(f"  対処: {hint}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def _offset(value: Any) -> tuple[int, int]:
    """``offset: [20, 10]`` を (x, y) にする。

    **基準は画像の中心**。既定の押し方（中心）からの差なので、「いままで
    押していたところから右に 20、下に 10」がそのまま書ける（D-040）。
    """
    if value is None:
        return (0, 0)
    if isinstance(value, dict):
        unknown = set(value) - {"x", "y"}
        if unknown:
            raise ScenarioError(
                f"offset に書けるのは x と y です: {', '.join(sorted(unknown))}")
        pair = (value.get("x", 0), value.get("y", 0))
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        pair = (value[0], value[1])
    else:
        raise ScenarioError(f"offset は [x, y] です: {value!r}")
    try:
        return (int(pair[0]), int(pair[1]))
    except (TypeError, ValueError):
        raise ScenarioError(f"offset は数字 2 つです: {value!r}") from None


def _short(value: Any, limit: int = 60) -> str:
    """判定器と記録に渡す短い形。長い一覧を丸ごと渡さないための刈り込み。"""
    if isinstance(value, dict):
        text = "、".join(f"{k}={v}" for k, v in value.items() if v != "")
    elif isinstance(value, list):
        text = f"（{len(value)} 行）"
    else:
        text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _row_note(entry: Any, columns: Sequence[str] | None) -> str:
    cells = getattr(entry, "cells", {}) or {}
    if columns:
        return "、".join(f"{c}={cells.get(str(c), '')}" for c in columns)
    return "、".join(f"{k}={v}" for k, v in cells.items() if v)


def _row_value(entry: Any, columns: Sequence[str] | None) -> dict[str, str]:
    cells = dict(getattr(entry, "cells", {}) or {})
    if columns:
        return {str(c): cells.get(str(c), "") for c in columns}
    return cells


def _row_anchor(value: Any) -> tuple[Any, Any]:
    """``in_row`` is either the text, or {text, column} to pin it to a column."""
    if isinstance(value, dict):
        return value.get("text"), value.get("column")
    return value, None


def default_confirm(message: str) -> bool:  # pragma: no cover - interactive
    print(f"\n[確認] {message}")
    answer = input("続行しますか？ [y/N] ").strip().lower()
    return answer in ("y", "yes")


def default_ask(label: str) -> str:  # pragma: no cover - interactive
    return input(f"[入力] {label}: ").strip()


def leave_dialog_in(windows: Any) -> Any:
    """一覧から「このサイトを離れますか？」の窓を選ぶ。無ければ None。

    題名の一部で見る。Chrome の窓は日本語版と英語版で題名が違う。
    """
    for window in windows or ():
        title = normalize(str(getattr(window, "title", "") or ""))
        if any(normalize(needle) in title for needle in LEAVE_DIALOG_TITLES):
            return window
    return None


def leave_button_in(boxes: Any) -> Any:
    """OCR の箱から「離れる」のボタンを選ぶ。無ければ None。

    同じ語が複数読めたときは、いちばん下（ボタンの並び）の、いちばん右を選ぶ。
    確認の窓の中だけを読む前提なので、本文の「離れる」は入ってこない。
    """
    wanted = {normalize(label) for label in LEAVE_LABELS}
    hits = [box for box in boxes or () if normalize(str(box.text or "")) in wanted]
    if not hits:
        return None
    return max(hits, key=lambda box: (box.y, box.x))


def is_file_dialog_title(title: str) -> bool:
    """前面の窓が Windows のファイル選択の窓か。

    ``開く`` を部分一致で見ると「OpenAI」のような題名にも当たる。日本語の
    題名は「ファイルを開く」「ファイルを選択」を含むもの、英語は題名そのものが
    ``Open`` のものだけを認める。
    """
    text = normalize(title)
    if not text:
        return False
    if any(normalize(needle) in text
           for needle in ("ファイルを開く", "ファイルを選択")):
        return True
    return text in ("open", "開く")


def _x_window(title: str) -> bool:
    title = title.casefold().removesuffix(" - google chrome").rstrip()
    return title == "x" or title.endswith((" / x", " / twitter", " on x:", " on twitter:"))


class Runner:
    def __init__(
        self,
        eyes,
        hands,
        *,
        dry: bool = False,
        step_mode: bool = False,
        assume_yes: bool = False,
        confirm: Callable[[str], bool] | None = None,
        ask: Callable[[str], str] | None = None,
        log: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        activate_windows: bool = True,
        now: "datetime | None" = None,
        control: "Any | None" = None,
        on_step: "Callable[[StepOutcome], None] | None" = None,
        on_begin: "Callable[[Step], None] | None" = None,
        judge: "Any | None" = None,
        situation: "Callable[[], Any] | None" = None,
        wall: Callable[[], float] = time.time,
        x_work_id: str | None = None,
        x_account: str | None = None,
        aim: "Any | None" = None,
    ) -> None:
        # 押す場所の手伝い（r10.aim、D-095）。無ければ今までどおり
        self.aim = None if dry else aim
        self.eyes = eyes
        self.hands = hands
        self.dry = dry
        self.step_mode = step_mode
        self.assume_yes = assume_yes
        self.confirm = confirm or default_confirm
        self.ask = ask
        self.log = log or (lambda _: None)
        self.clock = clock
        # 時計の時刻（UNIX 秒）。投稿の URL の ID に入っている時刻と比べる（D-090）。
        # clock は経過を測る時計で、日時とは比べられない。
        self.wall = wall
        self._run_wall: float | None = None
        self.sleeper = sleeper
        self.activate_windows = activate_windows
        # Pinning "now" makes a run reproducible: ${today} is otherwise read
        # from the wall clock, and a scenario asserted against a fixed calendar
        # silently changes meaning at midnight.
        self.now = now
        # 止まってよい場所を、上位層と同じ合図で見る。丸をクリックしたときに
        # 手順の切れ目で止まるのはこれ。
        self.control = control
        self.on_step = on_step
        # 手を出す直前に呼ぶ。終わったあとの on_step だけでは、押しかけて止まった
        # 一手（投稿など、戻れないもの）を「打っていない」と取り違える。
        self.on_begin = on_begin
        # 判定器。**印の付いた手順（judge:）でしか触らない。** 無いまま印の
        # ある手順に来たら、黙って進まずに止まる（D-042）。
        self.judge = judge
        self.situation = situation
        # 狙っている窓。手を出す前に毎回これが前面にあるか確かめる。
        self.window_handle: int | None = None
        # 見るだけの手順で窓を取り返した回数。人が使っている PC で r10 が前面を
        # 奪い合わないよう、1 回の実行で RECLAIMS 回まで（D-063）。
        self._reclaims = 0
        self.window_title: str = ""
        self.capture_region: Region | None = None
        self.reads: dict[str, Any] = {}
        self.ctx = Context(ask=ask)
        self._default_section: Any = None
        self._default_until: Any = None
        self.source: Path | None = None  # 画像部品を引く基点
        self.x_work_id = x_work_id
        self.x_account = x_account
        self.x_budget: x_safety.PageBudget | None = None
        self.x_hold = ""

    # -- helpers ------------------------------------------------------------

    def _look(self, fresh: bool = False) -> Screen:
        # 見るときも窓を確かめる。覆われた窓の矩形を撮ると、別のアプリの
        # ピクセルを読んで「文字が見つかりません」と報告してしまう。的外れな
        # 失敗を 30 秒待ってから出すより、その場で理由を言う方がいい。
        problem = self._guard_for_looking()
        if problem:
            raise StepFailure("✗ " + problem, reason="wrong_window")
        screen = self.eyes.look(self.capture_region, fresh=fresh)
        self._check_x_screen(screen)
        return screen

    def _check_x_screen(self, screen: Screen) -> None:
        if self.x_budget is None or self.window_handle is None:
            return
        from r10 import window as win

        self._check_x_text([win.title_of(self.window_handle) or self.window_title,
                            *(box.text for box in screen.boxes)])

    def _check_x_text(self, lines: list[str]) -> None:
        if self.x_budget is None:
            return
        reason = x_safety.human_check(lines)
        if reason:
            self.x_hold = x_safety.hold_line(self.x_budget.account, reason)
            self.log(self.x_hold)
            try:
                self.x_budget.block_work()
            except x_safety.SafetyStop as exc:
                self.log(str(exc))
            raise x_safety.SafetyStop("human_check", reason)

    def _before_x_input(self) -> None:
        if self.x_budget is None:
            return
        self.x_budget.check()
        if self.window_handle is None:
            raise x_safety.SafetyStop("x_safety_unavailable", "X の対象ウィンドウがありません")
        self._look(fresh=True)

    def _preflight_x(self, scenario: Scenario, steps: Sequence[Step]) -> None:
        if self.dry:
            return
        from r10 import accounts

        def known(value: Any) -> str:
            try:
                return str(expand(value, self.ctx) or "")
            except VariableError:
                return ""

        declared = known(scenario.options.get("x_account") or self.x_account
                         or os.environ.get(x_safety.ACCOUNT_ENV) or "")
        refs: set[str] = set()
        is_x = (scenario.name.lower().startswith(("x.", "x-", "twitter."))
                or _x_window(known(scenario.options.get("window"))))
        has_browser = False
        raw_x_url = False
        for step in steps:
            if step.verb == "browser":
                has_browser = True
                ref = known(step.argument.get("account"))
                url = known(step.argument.get("url"))
                account = accounts.get(ref) if ref else None
                if ref.lower().startswith(("x-", "x/")) or x_safety.X_URL.search(url) or (
                        account and account.platform == "x"):
                    is_x = True
                    if ref:
                        refs.add(ref)
            elif step.verb == "verify_posted":
                is_x = True
            elif step.verb in ("window", "launch", "paste", "type"):
                target = known(step.argument)
                if step.verb in ("paste", "type"):
                    raw_x_url |= bool(x_safety.X_URL.match(target.strip()))
                elif x_safety.X_URL.search(target) or _x_window(target):
                    is_x = True
        is_x |= raw_x_url and not has_browser
        if declared and (is_x or not has_browser):
            refs.add(declared)
        if not (refs or is_x):
            return
        if len(refs) != 1:
            raise x_safety.SafetyStop("x_safety_unavailable", "X の対象アカウントを一つ指定してください")
        ref = next(iter(refs))
        account = accounts.get(ref)
        if account is None or account.platform != "x":
            raise x_safety.SafetyStop("no_account", "X の登録アカウントを確認できません")
        self.x_budget = x_safety.PageBudget(ref, self.x_work_id)
        self.x_budget.preflight()
        self.window_handle = None
        self.window_title = ""

    def _reserve_x_page(self) -> None:
        if self.x_budget is not None:
            self.x_budget.reserve()

    def _section(
        self, screen: Screen, heading: Any, base: Region | None, until: Any = None
    ) -> Region:
        region, hit = layout.section_region(
            screen, heading, until=until, region=base or FULL_SCREEN
        )
        if region is None:
            raise StepFailure(
                f"  節「{heading}」が画面に見つかりません",
                reason=hit.status.value,
            )
        return region

    def _scope(
        self,
        step: Step,
        screen: Screen,
        extra_section: Any = None,
        until: Any = None,
    ) -> Region | None:
        base = self.capture_region
        heading = extra_section or step.modifiers.get("in_section") or self._default_section
        if heading:
            stop = until or step.modifiers.get("until") or self._default_until
            return self._section(
                screen,
                expand(heading, self.ctx),
                base,
                expand(stop, self.ctx) if stop else None,
            )
        return base

    def _locator(self, value: Any) -> tuple[Any, Any, Any, int | None]:
        """Normalise a locator into (text, section, until, occurrence)."""
        value = expand_deep(value, self.ctx)
        if isinstance(value, dict):
            return (
                value.get("text"),
                value.get("in_section"),
                value.get("until"),
                value.get("occurrence"),
            )
        return value, None, None, None

    def _find(
        self, step: Step, value: Any, intent: Intent = Intent.LOCATE, *, fresh: bool = False
    ) -> tuple[MatchResult, Region | None, Screen]:
        screen = self._look(fresh=fresh)
        text, section, until, occurrence = self._locator(value)
        region = self._scope(step, screen, section, until)
        result = find(
            screen,
            text,
            policy=MatchPolicy.for_intent(intent),
            region=region,
            occurrence=occurrence,
        )
        return result, region, screen

    def _require(self, step: Step, value: Any, what: str) -> tuple[Any, Region | None]:
        result, region, _ = self._find(step, value)
        if not result.ok or result.box is None:
            raise StepFailure(describe(step, what, result, region), reason=result.status.value)
        return result.box, region

    def _visible(self, step: Step, value: Any) -> bool:
        result, _, _ = self._find(step, value)
        return result.ok

    # -- cells --------------------------------------------------------------

    def _read_cell(self, step: Step, name: str, spec: dict[str, Any]) -> Any:
        spec = expand_deep(spec, self.ctx)
        if "image" in spec:
            return self._read_image(step, name, spec)
        screen = self._look()
        region = self._scope(step, screen, spec.get("in_section"), spec.get("until"))
        where = f"read.{name}"

        if "text" in spec:
            # 画面に出ている文字そのものを読む。表でもラベルの隣でもない、
            # 「その語が出たか」を値として持ち帰りたいときのため。
            box, _ = self._require(step, spec["text"], f"{where} の {spec['text']!r}")
            raw = box.text
        elif "in_row" in spec:
            anchor, row_column = _row_anchor(spec["in_row"])
            result = layout.cell(
                screen,
                in_row=anchor,
                column=spec["column"],
                region=region,
                occurrence=spec.get("occurrence"),
                row_column=row_column,
            )
            if not result.ok:
                detail = result.detail or MatchResult(result.status, str(spec.get("in_row")))
                raise StepFailure(
                    describe(step, f"{where}（行 {spec.get('in_row')!r} / 列 "
                                   f"{spec.get('column')!r}）", detail, region)
                    + "\n" + layout.explain_table(screen, row_column or spec.get("column"),
                                                   region),
                    reason=result.status.value,
                )
            raw = result.text
        else:
            side = "right" if "right_of" in spec else "left"
            anchor_text = spec.get("right_of") or spec.get("left_of")
            anchor, region = self._require(step, anchor_text, f"{where} の基準 {anchor_text!r}")
            neighbours = [
                b
                for b in (screen.within(region) if region else screen).boxes
                if b is not anchor and b.overlaps_y(anchor)
            ]
            if side == "right":
                pick = min((b for b in neighbours if b.x >= anchor.x1), key=lambda b: b.x, default=None)
            else:
                pick = max((b for b in neighbours if b.x1 <= anchor.x), key=lambda b: b.x1, default=None)
            raw = pick.text if pick is not None else ""

        return self._coerce(step, name, raw, spec)

    def _read_rows(self, step: Step, name: str, spec: dict[str, Any]) -> list[dict]:
        """``read: {名前: {rows: true, ...}}`` — the whole table, as a list.

        This is the only read that produces something the upper layer can loop
        over.  Everything that can go wrong goes wrong loudly: a header that
        cannot be resolved stops the step, and so does a cell whose text does
        not fit its ``expect`` catalogue.  The alternative — dropping the row —
        would turn an OCR miss into a business decision nobody made.
        """
        spec = expand_deep(spec, self.ctx)
        screen = self._look()
        region = self._scope(step, screen, spec.get("in_section"), spec.get("until"))
        where = f"read.{name}"

        result = layout.table(screen, in_table=spec["in_table"], region=region)
        if not result.ok:
            detail = result.detail or MatchResult(result.status, str(spec["in_table"]))
            raise StepFailure(
                describe(step, f"{where}（表 {spec['in_table']!r}）", detail, region),
                reason=result.status.value,
            )

        wanted: dict[str, layout.Column] = {}
        for out_name, header in spec["columns"].items():
            band = result.band(str(header))
            if band is None:
                raise StepFailure(
                    f"✗ {step.label}: {where} の列「{header}」が表にありません\n"
                    f"  表にある列: {'、'.join(c.name for c in result.columns)}\n"
                    "  対処: columns の見出しを画面の表記に合わせてください",
                    reason=MatchStatus.NOT_FOUND.value,
                )
            wanted[out_name] = band

        catalogue = spec.get("expect") or {}
        condition = {k: str(v) for k, v in (spec.get("where") or {}).items()}

        rows: list[dict] = []
        for index, entry in enumerate(result.rows, start=1):
            values = {n: entry.cells.get(band.name, "") for n, band in wanted.items()}
            for column, candidates in catalogue.items():
                values[column] = self._snap_cell(
                    step, where, index, column, values[column],
                    [str(c) for c in candidates])
            if all(values.get(k) == v for k, v in condition.items()):
                rows.append(values)
        return rows

    def _snap_cell(self, step: Step, where: str, index: int, column: str,
                   raw: str, candidates: list[str]) -> str:
        outcome = snap(raw, candidates)
        if outcome.ok:
            return outcome.value or raw
        lines = [
            f"✗ {step.label}: {where} の {index} 行目、列「{column}」を判定できません",
            f"  理由: {outcome.status.value.upper()}",
            f"  画面の読み取り: 「{raw}」",
            "  候補との近さ:",
        ]
        for value, score in outcome.scores:
            lines.append(f"      「{value}」  {score:.2f}")
        lines.append(
            "  対処: expect の候補が実際の表記と合っているか確認してください。"
            "行の切り出しがずれている場合は in_section で表を絞ってください")
        raise StepFailure("\n".join(lines), reason=outcome.status.value)

    def _read_image(self, step: Step, name: str, spec: dict[str, Any]) -> Any:
        """画像が出ていることを、値として持ち帰る。

        文字がまったく読めない画面でも、実行要素が何かを返せるようにするため
        （docs/DECISIONS.md D-036）。**画像が出ていたこと自体が答え**なので、
        返すのは作者が決めた値でよい。出ていなければ止まる。
        """
        picture, found = self._image_here(step, spec)
        if found.status is MatchStatus.MULTIPLE:
            raise StepFailure(f"✗ {step.label}:\n" + template.describe_many(picture, found),
                              reason=found.status.value)
        if not found.ok:
            folder = self._part_folder(step)
            raise StepFailure(
                f"✗ {step.label}: read.{name}\n"
                + template.describe_miss(picture, found, folder),
                reason=found.status.value)
        return spec.get("value")

    def _coerce(self, step: Step, name: str, raw: str, spec: dict[str, Any]) -> Any:
        expected = spec.get("expect")
        if expected:
            outcome = snap(raw, [str(e) for e in expected])
            if not outcome.ok:
                lines = [
                    f"✗ {step.label}: read.{name} の値を判定できません",
                    f"  理由: {outcome.status.value.upper()}",
                    f"  画面の読み取り: 「{raw}」",
                    "  候補との近さ:",
                ]
                for value, score in outcome.scores:
                    lines.append(f"      「{value}」  {score:.2f}")
                lines.append(
                    "  対処: expect の候補が実際の表記と合っているか確認してください。"
                    "OCR が崩れている場合は列や節の指定を見直してください"
                )
                raise StepFailure("\n".join(lines), reason=outcome.status.value)
            raw = outcome.value or raw

        kind = spec.get("as", "text")
        if kind == "number":
            value = to_number(raw)
            if value is None:
                raise StepFailure(
                    f"✗ {step.label}: read.{name} を数値として読めません: 「{raw}」",
                    reason="parse",
                )
            return int(value) if float(value).is_integer() else value
        if kind == "duration":
            minutes = to_minutes(raw)
            if minutes is None:
                raise StepFailure(
                    f"✗ {step.label}: read.{name} を時間として読めません: 「{raw}」\n"
                    "  期待する形式: HH:MM",
                    reason="parse",
                )
            return minutes
        return raw

    # -- verbs --------------------------------------------------------------

    def _do_launch(self, step: Step) -> str:
        target = expand(step.argument, self.ctx)
        if self.dry:
            return f"（dry のため起動しません: {target}）"
        from r10 import window as win

        if self.x_budget is not None:
            raise x_safety.SafetyStop("x_safety_unavailable", "X の窓は登録アカウントから開いてください")
        app = win.launch(str(target))
        # 起動すると前面が変わる。次の window: で掴み直すまで、窓の見張りは外す。
        self.window_handle = None
        self.hands.guard = None
        self.eyes.blink()
        return app.describe()

    def _do_window(self, step: Step) -> str:
        """狙った窓を前面に出す。無ければ起動してもよい。

        「もう開いていたか」は業務の関心事ではないので、上位層の `if` にしない。
        **「この画面を出せ」という 1 つの意図**の中に畳む（docs/DECISIONS.md
        D-034）。新しい制御構文をひとつも増やさずに済む。
        """
        from r10 import window as win

        if self.x_budget is not None and self.window_handle is None:
            raise x_safety.SafetyStop("x_safety_unavailable", "X の窓は登録アカウントから開いてください")
        spec = expand_deep(step.argument, self.ctx)
        if isinstance(spec, dict):
            title = str(spec.get("app") or spec.get("title") or "")
            start = spec.get("launch")
        else:
            title, start = str(spec), None

        info, note = self._grab_window(title, step.timeout)
        if info is None and start and not self.dry:
            # 起動するのは**候補が 1 つも無いとき**だけ。題名が少し違うだけで
            # 2 個目を立ち上げると実害が出る。
            if self.x_budget is not None:
                raise x_safety.SafetyStop("x_safety_unavailable", "X の窓は登録アカウントから開いてください")
            app = win.launch(title if start is True else str(start))
            self.log(f"  「{title}」が無いので起動しました: {app.describe()}")
            # 起動したものの**本当の名前**でも探す。人の呼び名（Codex）と
            # 画面に出る名前（ChatGPT）が違うことがあるため。
            for needle in dict.fromkeys([title, app.label]):
                info, note = self._grab_window(needle, max(step.timeout, 20.0))
                if info is not None:
                    break
        if info is None:
            raise StepFailure(self._no_window(step, title, note), reason="not_found")
        if note:
            self.log("  " + note)
        if self.activate_windows and not self.dry:
            # Re-read the rectangle: a restored window is not where a minimised
            # one said it was.
            if self.x_budget is not None:
                self.x_budget.check()
                if self.window_handle is not None and self.window_handle != info.handle:
                    raise x_safety.SafetyStop("x_safety_unavailable", "X の対象窓を変更できません")
            elif _x_window(info.title) or x_safety.X_URL.search(info.title):
                raise x_safety.SafetyStop("x_safety_unavailable", "X の窓を使うには対象アカウントを指定してください")
            info = win.activate(info)
            self.window_handle = info.handle
            self.window_title = info.title
            self.hands.guard = self._guard_for_pressing
        self.capture_region = info.region
        self.eyes.blink()
        self._before_x_input()
        return f"{info.title}  {info.region}"

    def _grab_window(self, title: str, timeout: float):
        """時間内に窓を掴む。掴めない理由（別アプリ混在など）も一緒に返す。"""
        from r10 import window as win

        deadline = self.clock() + timeout
        while True:
            info, note = win.pick(win.match_windows(title))
            if info is not None or self.clock() >= deadline or self.dry:
                return info, note
            self.sleeper(POLL_INTERVAL)

    @staticmethod
    def _no_window(step: Step, title: str, note: str) -> str:
        from r10 import window as win

        opened = "\n".join(
            f"      「{w.title}」{f'  [{w.process}]' if w.process else ''}"
            for w in win.list_windows()[:14])
        lines = [f"✗ {step.label}: ウィンドウ「{title}」が見つかりません"]
        if note and "候補がありません" not in note:
            lines.append("  " + note)
        lines.append("  開いているウィンドウ:")
        lines.append(opened or "      (なし)")
        lines.append("  題名でも実行ファイル名でも指定できます。起動していない"
                     "なら window に launch: true を足してください")
        return "\n".join(lines)

    def _do_click(self, step: Step) -> str:
        # A page can finish loading and move a target after wait succeeds,
        # without any input invalidating Eyes' cache (note's title field).
        # Resolve against a new capture immediately before clicking.
        # 手伝いのモデルには、その前に聞く（答えに数秒かかり、そのあいだに画面が動きうる）
        guess = self.aim.ask(step, self._aim_frame) if self.aim is not None else None
        result, region, _ = self._find(step, step.argument, fresh=True)
        if not result.ok or result.box is None:
            point = self.aim.rescue(step, guess, self._aim_frame) if self.aim is not None else None
            if point is not None:
                self.hands.click(*point)
                self.eyes.blink()
                return f"「{guess.want}」 {point}（文字では見つからず、手伝いのモデルが指した所）"
            raise StepFailure(describe(step, f"click {step.argument!r}", result, region),
                              reason=result.status.value)
        # OCR が隣のボタンとつないで読んだら、その真ん中ではなく探した文字の所を押す
        box = narrow(result.box, result.needle)
        x, y = box.center
        if self.dry:
            return f"解決: 「{box.text}」 ({x}, {y})"
        if self.aim is not None:
            x, y = self.aim.settle(step, (box.x, box.y, box.x1, box.y1), (x, y), guess,
                                   self._aim_frame)
        self.hands.click(x, y)
        self.eyes.blink()
        return f"「{box.text}」 ({x}, {y})"

    def _aim_frame(self):
        """手伝いのモデルに見せる、いまの画面（見るときと同じ見張りを通す）。"""
        problem = self._guard_for_looking()
        if problem:
            raise RuntimeError(problem.splitlines()[0])
        return self.eyes.capturer(self.capture_region)

    def _do_browser(self, step: Step) -> str:
        """``browser: {account:, url:}`` — 登録したアカウントの窓で URL を開く（D-063）。

        4 つの Chrome がそれぞれ X を開いていると、題名で窓を探すと**どれでも
        当たる**。題名では探さない。そのアカウントのプロファイルに新しいタブを
        開かせ、**そのとき前面に出た窓**を掴む。以後の手順はその窓だけに打つ
        （窓の見張りが付く）。

        アカウントは登録簿（:mod:`r10.accounts`）の ref の完全一致。見つから
        なければ止まる。見つかったアカウントは ``as``（既定「アカウント」）に
        入り、``${read.アカウント.handle}`` で照合に使える。
        """
        from r10 import accounts
        from r10 import window as win

        spec = expand_deep(step.argument, self.ctx)
        ref = str(spec.get("account") or "").strip()
        url = str(spec.get("url") or "").strip()
        hint = str(spec.get("title") or "")
        name = str(spec.get("as") or "アカウント")
        account = accounts.get(ref)
        if account is None:
            known = "、".join(f"{a.ref}（{a.label}）" for a in accounts.load()) or "なし"
            raise StepFailure(
                f"✗ {step.label}: アカウント「{ref}」が登録されていません\n"
                f"  登録されているもの: {known}\n"
                "  対処: 管理画面の「つなぎ先」か `r10 accounts add` で登録してください",
                reason="no_account")
        self.reads[name] = account.as_read()
        self.ctx.reads[name] = account.as_read()
        if self.dry:
            return f"（dry のため開きません: {account.choice} で {url}）"
        if account.platform == "x" or x_safety.X_URL.search(url):
            if self.x_budget is None or account.platform != "x" or (
                    self.x_budget.account != x_safety.account_key(account.ref)):
                raise x_safety.SafetyStop("x_safety_unavailable", "X の対象アカウントが変わりました")
            if self.window_handle is not None:
                self._before_x_input()
            self._reserve_x_page()
        elif self.x_budget is not None:
            raise x_safety.SafetyStop("x_safety_unavailable", "X の作業中は別のアカウントを開けません")
        resume_window = str(spec.get("resume_window") or "")
        resume_url = str(spec.get("resume_url") or "")
        resume = bool(resume_window or resume_url)
        if resume:
            if not resume_window or not resume_url:
                raise StepFailure("再開する窓とURLの両方が要ります", reason="parse")
            # The stopped window may have been closed since (it was, on
            # 2026-10-29). Then there is no tab to reuse: open the registered
            # profile once, as for a saved draft. A window that is still there
            # is always reused, and stops here if it shows another page.
            if self._grab_window(resume_window, 3.0)[0] is None:
                resume = False
                self.log(f"  再開する窓「{resume_window}」がもう無いので、"
                         "登録したプロファイルで1つだけ開きます")
        if resume:
            self._do_window(Step("window", resume_window, step.modifiers, step.index))
            from r10.input import InputError

            self.hands.key("ctrl+l")
            try:
                seen = self.hands.copy_all(after="escape").strip()
            except InputError:
                seen = ""
            if seen != resume_url:
                raise StepFailure("再開元のURLが違います。新しいタブを開かず停止しました",
                                  reason="wrong_window")
            self.hands.key("ctrl+l")
            self.hands.paste(url)
            self.hands.key("enter")
            self.eyes.blink()
            return f"{account.choice} の既存タブを再開しました（アカウントは続く画面で照合）"
        try:
            info = accounts.open_window(account, url, hint=hint,
                                        timeout=max(step.timeout, 15.0),
                                        clock=self.clock, sleep=self.sleeper)
        except accounts.WindowMixUp as exc:
            raise StepFailure(f"✗ {step.label}: {exc}", reason="wrong_window") from exc
        except accounts.AccountError as exc:
            raise StepFailure(f"✗ {step.label}: {exc}", reason="wrong_window") from exc
        if self.x_budget is not None:
            self.x_budget.check()
            self._check_x_text([info.title])
        if self.activate_windows:
            info = win.activate(info)
        self.window_handle = info.handle
        self.window_title = info.title
        self.hands.guard = self._guard_for_pressing
        self.capture_region = info.region
        self.eyes.blink()
        self._before_x_input()
        return f"{account.choice} の窓: {info.title}"

    def _do_verify_account(self, step: Step) -> str:
        """``verify_account: "${read.アカウント.handle}"`` — 画面の @ID で照合する。

        **違うアカウントで投稿しない**ための最後の関所（D-063）。

        * 探すのは**アカウントの場所**（既定は窓の左下 = X の自分のアカウント
          表示）。タイムラインに出てくる他人の @ID と取り違えない
        * @ の後ろの**ひとかたまり全体**が一致すること。「@moru」は
          「@moru_novel」に含まれるが、一致とはみなさない
        * OCR が取り違えやすい字（0 と o、1 と l）だけは同じとみなす。実測で
          「@openceo2025」が「@0PenCe02025」と読まれた
        """
        spec = expand_deep(step.argument, self.ctx)
        handle = str(spec.get("handle") if isinstance(spec, dict) else spec).strip()
        area = str(spec.get("area", "left_bottom")) if isinstance(spec, dict) else "left_bottom"
        # note は @ID を出さない。設定のページに ID だけが出る（prefix: ""、D-083）
        prefix = "@"
        if isinstance(spec, dict) and spec.get("prefix") is not None:
            prefix = str(spec.get("prefix"))
        handle = handle.lstrip("@")
        if not handle:
            raise StepFailure(f"✗ {step.label}: 照合する @ID がありません", reason="parse")
        # 一致するまで読み直す。note の設定のページは、左の一覧が出てから
        # ID の欄が遅れて出る（実機: 「お支払先」の直後に読むと ID が無かった）。
        # 別のアカウントの ID はいくら待っても一致しないので、締め切りで止まる。
        deadline = self.clock() + step.timeout
        fresh = False
        while True:
            screen = self._look(fresh=fresh)
            seen = handles_in(screen.boxes, self.capture_region, area, prefix)
            if _same_handle(handle, seen, underscore=prefix != ""):
                return f"{prefix}{handle} を確かめました"
            if self.dry or self.clock() >= deadline:
                break
            self.sleeper(POLL_INTERVAL)
            self._checkpoint()
            fresh = True
        if self.dry:
            return f"（dry: {prefix}{handle} は画面に見えていません。見えたもの: {seen}）"
        if prefix == "" and area == "anywhere" and self._verify_note_settings_id(handle, step):
            return f"{handle} をnote設定のID欄と正確なURLで確かめました"
        raise StepFailure(
            f"✗ {step.label}: アカウントが {prefix}{handle} であることを確かめられません\n"
            f"  画面（{AREAS.get(area, area)}）に見えた ID: "
            f"{'、'.join(prefix + h for h in seen) or 'なし'}\n"
            "  違うアカウントで投稿しないよう、ここで止めました。\n"
            "  対処: 窓を広げて左下にアカウントが出るようにするか、登録した"
            "プロファイルと @ID の組み合わせを確かめてください",
            reason="wrong_account")

    def _verify_note_settings_id(self, handle: str, step: Step) -> bool:
        """Keyboard-copy fallback for a misread note ID, never a fuzzy match.

        Read the exact settings URL before and after; only the single `note ID`
        field counts. An expected ID elsewhere in the page is not evidence.
        """
        from r10.input import InputError

        url = "https://note.com/settings/account"
        try:
            self.hands.key("escape escape")
            self.hands.key("ctrl+l")
            if self.hands.copy_all(after="escape").strip() != url:
                return False
            # Dismiss both IME/suggestions and address focus. Do not click
            # settings labels: note makes the entire setting row a link.
            self.hands.key("escape escape")
            text = self.hands.copy_all(after="escape").replace("\r\n", "\n")
            fields = re.findall(r"(?:^|\n)note ID[ \t]*\n(?:[ \t]*\n)*([^\s]+)[ \t]*(?=\n|$)", text)
            if fields != [handle]:
                return False
            self.hands.key("ctrl+l")
            return self.hands.copy_all(after="escape").strip() == url
        except (InputError, StepFailure):
            return False

    def _feed_point(self) -> tuple[int, int] | None:
        """投稿の一覧（画面の左寄りの中央）とみられる点。窓が分からなければ None。

        X の一覧は、窓の左寄り（ナビの右、右の欄の左）に縦に並ぶ。広い窓でも
        狭い窓でも、幅の 45%・高さの 55% は一覧の上になる。ここでホイールを
        回すと一覧が送られる（右の欄の上で回すと、右の欄だけが動く）。
        """
        region = self.capture_region
        if region is None:
            return None
        return (region.x + int(region.w * 0.45), region.y + int(region.h * 0.55))

    def _do_verify_posted(self, step: Step) -> str:
        """``verify_posted: {text:, handle:, url:, as:}`` — 投稿が**載った**ことを確かめる。

        「送信しました」の知らせは数秒で消え、見逃す（実測: 投稿は載ったのに
        20 秒待って見つからなかった）。見逃したら「送ったかどうか分からない」に
        なる。そこで、知らせではなく**結果**を見る（D-065）。

        ``url``（自分の投稿の並ぶページ。いくつか書けば、見つかるまで順に開き
        直す）をいまのタブで開き、次の 3 つがそろった投稿を探す（D-087）。

        * 本文の**書き出し**の字が、数行の中に順に読める（URL は X が t.co に
          書き換え、絵文字は OCR が読めないので、それより前の読める部分。最大
          POSTED_HEAD 文字。名前の行と交ぜて読んだ字・読み違えた字があってよい）
        * そのあたりに ``handle`` の @ID がある（他人の投稿のリポストではない）
        * 時刻が**いま**（now・N 秒・数分以内）。前に同じ書き出しで投稿して
          いても、それを今回の投稿と取り違えない。``recent: false`` なら見ない
          （前に出した投稿の URL を読み直すとき）

        ``as`` があれば、その投稿の本文を押して投稿のページを開き、アドレス欄が
        ``handle`` の ``/status/`` の URL になったこと・そのページに書き出しが
        読めることを確かめて、URL を ``as`` に入れる（Publisher に返す）。

        ``as`` と ``recent`` があれば、「いま」かは**URL の ID の時刻**で決める
        （D-090）。画面の「2分」は本文の字と交ぜて読まれ、読めないことが多い
        （実測 2026-11-13〜15 の もるすこ）。そこで時刻の読めない投稿も開いてみて、
        ID の時刻がこの実行の始まり（``POSTED_SKEW`` 秒の余裕）より前なら、
        書き出しの似た**前の投稿**として使わず、一覧に戻って次を探す。

        一覧は 1 画面に収まらない。固定した投稿やリポストが上にあると、新しい
        投稿が折り返しの下に隠れる（実機 2026-11-10）。見つからないあいだは
        一覧を下へ送って探し、送り切ったら上へ戻る（``POSTED_SCROLLS``）。

        本文そのものはログに書かない（Publisher の依頼の本文を伏せる約束）。
        """
        from r10.input import InputError

        spec = expand_deep(step.argument, self.ctx)
        spec = spec if isinstance(spec, dict) else {"text": spec}
        head = posted_head(str(spec.get("text") or ""))
        handle = str(spec.get("handle") or "").strip().lstrip("@")
        pages = spec.get("url") or []
        pages = [str(u).strip() for u in (pages if isinstance(pages, list) else [pages])
                 if str(u).strip()]
        name = str(spec.get("as") or "").strip()
        recent = spec.get("recent", True) not in (False, "false", "no", "いいえ")
        if not head:
            raise StepFailure(
                f"✗ {step.label}: 本文に、画面の文字で確かめられる部分がありません"
                "（URL や絵文字だけ）", reason="unverifiable")
        if any(not u.startswith("https://") for u in pages):
            raise StepFailure(f"✗ {step.label}: url は https:// で始めます", reason="parse")
        if name and not handle:
            raise StepFailure(f"✗ {step.label}: as を使うときは handle が要ります",
                              reason="parse")
        shown = " / ".join(pages) or "いまの画面"
        if self.dry:
            return f"（dry のため確かめません: {shown}）"

        def go(url: str) -> None:
            self._before_x_input()
            self._reserve_x_page()
            self.hands.key("ctrl+l")
            self.hands.paste(url)
            self.hands.key("enter")
            self.eyes.blink()

        def address() -> str:
            self.hands.key("ctrl+l")
            try:
                seen = self.hands.copy_all(after="escape").strip()
            except InputError:
                return ""
            self._check_x_text([seen])
            return seen

        who = f"@{handle} の" if handle else ""
        what = "いまの投稿" if recent else "投稿"
        # いまかを URL の ID の時刻で確かめる（開いて URL を読むときだけ）
        by_id = bool(name) and recent
        since = (self._run_wall if self._run_wall is not None else self.wall()) - POSTED_SKEW
        # 1 つのページで待つ長さ。検索は載るのが遅れることがあるので、次の
        # ページを開き、それでも無ければ最初から開き直す
        stay = step.timeout / max(1, len(pages)) if len(pages) > 1 else step.timeout
        state = {"at": 0, "seen": False, "scrolled": 0, "older": "",
                 "rejected": set()}
        # 一覧（投稿の並ぶ欄）の上とみられる点。ここでホイールを回して下を見る。
        # 見当が付かないときは、いまのカーソルの下を回す（`scroll` の手順と同じ）
        feed = self._feed_point()

        def find(deadline: float):
            """投稿を見つける。押す字は、2 回続けて同じ所に見えてから返す。

            X は記事の札の絵をあとから読み込み、その分だけ下の投稿がずれる。
            見つけた直後に押すと、ずれたあとの上の投稿を押してしまった
            （実機 2026-11-01）。
            """
            turn = self.clock() + stay
            last = None
            depth = 0
            while True:
                screen = self._look(fresh=True)
                matched, found = posted_candidates(screen, self.capture_region, head,
                                                   handle, recent=recent)
                if by_id:
                    # 時刻が読めなくても開いて ID で確かめる。開いて前の投稿だった
                    # もの（押した本文の字で見分ける）は飛ばす
                    pool = [item for item in found
                            if item[0] is None or _fold(item[0].text) not in state["rejected"]]
                else:
                    pool = [item for item in found if item[1]]
                confirmed = bool(pool)
                target = pool[0][0] if pool else None
                state["seen"] = state["seen"] or matched
                if confirmed:
                    spot = target.center if target is not None else None
                    if not name or (spot is not None and last is not None
                                    and abs(spot[0] - last[0]) <= 4
                                    and abs(spot[1] - last[1]) <= 4):
                        return target
                    last = spot
                else:
                    last = None
                if self.clock() >= deadline:
                    if confirmed or last is not None:
                        return target  # 載ってはいる。押す字が決まらなければ下で止まる
                    why = ("書き出しの読める投稿はありましたが、" + who
                           + ("いまの投稿（now・N 秒・数分以内）とは" if recent else "投稿とは")
                           + "確かめられませんでした") if state["seen"] else \
                        "書き出しの読める投稿が、ページに見つかりません"
                    if state["older"]:
                        why += ("\n  開いたのは、書き出しの似た前の投稿でした（今回の投稿では"
                                "ありません）")
                    raise StepFailure(
                        f"✗ {step.label}: 投稿が載ったことを確かめられません\n"
                        f"  {why}\n"
                        f"  一覧を下へ {state['scrolled']} 回送って探しました\n"
                        f"  見たページ: {shown}\n"
                        "  送ったかどうか r10 には分かりません。二重に投稿しないよう、自動で"
                        "投稿し直さず、人が画面で確かめてください",
                        reason="not_confirmed")
                if len(pages) > 1 and self.clock() >= turn:
                    state["at"] = (state["at"] + 1) % len(pages)
                    go(pages[state["at"]])
                    turn = self.clock() + stay
                    last = None
                    depth = 0
                elif not confirmed:
                    # 画面に無いときは一覧を下へ送って探す。送り切ったら、また
                    # 上へ戻って待つ（検索は載るのが遅れるので、上に現れるのを
                    # 見逃さない）。載った投稿を押す直前（confirmed）は送らない。
                    if depth < POSTED_SCROLLS:
                        self.hands.scroll("down", POSTED_SCROLL_NOTCHES, at=feed)
                        depth += 1
                        state["scrolled"] += 1
                        # 送った先が読み込まれる前に次を送ると、読み込み中の
                        # 画面を 4 枚見て終わる。1 画面ずつ確かめる
                        self.sleeper(POLL_INTERVAL)
                    elif depth:
                        # 下りた分だけ戻す（上端より上は動かない）
                        self.hands.scroll("up", depth * POSTED_SCROLL_NOTCHES, at=feed)
                        depth = 0
                        # 上へ戻ったら、載った投稿が先頭に現れるのを待つ
                        self.sleeper(POLL_INTERVAL * 3)
                    else:
                        self.sleeper(POLL_INTERVAL)
                    self.eyes.blink()
                    last = None
                else:
                    self.sleeper(POLL_INTERVAL)
                self._checkpoint()

        def opened(target, wait: float) -> tuple[str, str, str]:
            """本文の字を押して投稿のページを開く。(URL, 開けなかった理由, アドレス欄)。"""
            x, y = target.center
            self._before_x_input()
            self._reserve_x_page()
            self.hands.click(x, y)
            self.eyes.blink()
            # 押したのは本文の字なので、開くのは投稿のページ。別のページなら止まる
            url, last = "", ""
            while not url:
                last = address()
                url = status_url(last, handle)
                if url:
                    break
                if self.clock() >= wait:
                    return "", f"押したあと、{who}投稿のページ（/status/）に移りません", last
                self.sleeper(POLL_INTERVAL * 2)
                self._checkpoint()
            # 開いたページが、確かめた投稿か（押す場所を取り違えていないか）
            while not head_seen(self._look(fresh=True), self.capture_region, head):
                if self.clock() >= wait:
                    return "", "開いた投稿のページに、本文の書き出しが読めません", url
                self.sleeper(POLL_INTERVAL)
                self._checkpoint()
            if status_url(address(), handle) != url:
                return "", "投稿のページに留まっていません", url
            if by_id:
                posted = status_time(url)
                if posted is None or posted < since:
                    # 書き出しの似た前の投稿（P24）。この URL は返さない
                    state["rejected"].add(_fold(target.text))
                    state["older"] = url
                    when = (datetime.fromtimestamp(posted).strftime("%m/%d %H:%M")
                            if posted is not None else "時刻の読めない")
                    return "", (f"開いた投稿は {when} の、書き出しの似た前の投稿で、"
                                "今回の投稿ではありません"), url
            return url, "", url

        def unread(why: str, seen_url: str = "") -> StepFailure:
            if seen_url and seen_url == state["older"]:
                # 開けたのが前の投稿だけ。今回の投稿が載ったかは分からない
                return StepFailure(
                    f"✗ {step.label}: 投稿が載ったことを確かめられません\n  {why}\n"
                    f"  開いた前の投稿: {seen_url[:120]}（今回の投稿の URL ではありません）\n"
                    "  送ったかどうか r10 には分かりません。二重に投稿しないよう、自動で"
                    "投稿し直さず、人が画面で確かめてください",
                    reason="not_confirmed")
            return StepFailure(
                f"✗ {step.label}: {who}{what}は載っていましたが、投稿の URL を確かめられ"
                f"ません\n  {why}\n"
                + (f"  アドレス欄: {seen_url[:120]}\n" if seen_url.startswith("http") else "")
                + "  投稿は載っています。二重に投稿しないよう、自動で投稿し直さず、人が"
                "画面で URL を確かめてください",
                reason="not_confirmed")

        if pages:
            go(pages[0])
        target = find(self.clock() + step.timeout)
        if not name:
            return f"{who}{what}を確かめました（書き出し {len(head)} 文字）"
        for attempt in range(OPEN_TRIES):
            if target is None:
                raise unread("投稿を開くために押せる本文の字が見つかりません")
            url, why, seen_url = opened(target, self.clock() + max(10.0, step.timeout / 3))
            if url:
                self.reads[name] = url
                self.ctx.reads[name] = url
                return f"{who}{what}を確かめました（書き出し {len(head)} 文字）: {url}"
            if attempt + 1 == OPEN_TRIES or not pages:
                raise unread(why, seen_url)
            # 違う投稿を開いた。一覧に戻って、もう一度探して押す（何も送らない）
            go(pages[state["at"]])
            target = find(self.clock() + max(15.0, step.timeout / 2))
        raise AssertionError("unreachable")

    def _do_verify_unpublished(self, step: Step) -> str:
        """同じ記事のURLで404か、note自身の公開前バナーを確認する。"""
        from r10.input import InputError

        spec = expand_deep(step.argument, self.ctx)
        url = str(spec.get("url") or "")
        head = posted_head(str(spec.get("title") or ""))
        if not re.fullmatch(r"https://note\.com/[A-Za-z0-9_]+/n/n[0-9a-f]{12}", url) or not head:
            raise StepFailure("未公開確認のURLまたは題名が不正です", reason="parse")
        if self.dry:
            return "（dry のため未公開を確かめません）"
        self.hands.key("ctrl+l")
        self.hands.paste(url)
        self.hands.key("enter")
        self.eyes.blink()
        target = normalize(head)
        floor = MatchPolicy().min_score(target)
        missing = {normalize(s) for s in (
            "ページが見つかりません", "ページが見つかりませんでした",
            "お探しのページが見つかりませんでした", "お探しのページは見つかりませんでした")}
        deadline = self.clock() + step.timeout
        confirmations = 0
        while True:
            screen = self._look(fresh=True)
            scoped = screen.within(self.capture_region) if self.capture_region else screen
            # The tab strip itself names the article while loading. Never count
            # its title as body content; a missing-page claim must appear below it.
            top = (self.capture_region.y if self.capture_region else 0) + 90
            candidates = [box for box in fused_candidates(scoped) if box.y >= top]
            # Logged-in authors see the draft, including its title, at the same
            # URL. Only note's exact banner in the header area proves that case;
            # an article body merely mentioning drafts is not evidence.
            draft_banner = any(normalize(box.text) == normalize("これは公開前の下書きです。")
                               and box.y <= top + 210 for box in candidates)
            if not draft_banner and any(contains_similarity(normalize(box.text), target) >= floor
                                        for box in candidates):
                raise StepFailure("公開URLに題名が出ています。再投稿せず照合してください",
                                  reason="already_published")
            confirmations = confirmations + 1 if draft_banner or any(
                normalize(b.text) in missing for b in candidates) else 0
            if confirmations >= 2:
                break
            if self.clock() >= deadline:
                raise StepFailure("未公開を画面で確認できません。自動再送しません",
                                  reason="publication_unverified")
            self.sleeper(POLL_INTERVAL)
            self._checkpoint()
        self.hands.key("ctrl+l")
        try:
            landed = self.hands.copy_all(after="escape").strip()
        except InputError:
            landed = ""
        if landed != url:
            raise StepFailure("未公開確認中にURLが違っています", reason="publication_unverified")
        return "承認された記事キーの公開URLで未公開を確認しました"

    def _do_verify_article(self, step: Step) -> str:
        """``verify_article: {url:, title:, as:}`` — 記事が**公開された**ことを確かめる。

        note で「投稿する」を押し、公開の知らせの窓を待ったあとに使う（D-083）。

        1. アドレス欄の URL を読む（ctrl+l → 全部コピー → esc）。``url``
           （``https://note.com/{note ID}/n/``）の下の記事の URL か、公開設定の
           画面（``editor.note.com/notes/{鍵}/publish/``）になるまで待つ。note は
           投稿しても公開設定の画面に残る（実機、2026-10-17）ので、そこでは鍵を
           取って ``url`` + 鍵 を記事の URL とする。編集画面（``/edit/``）や、
           問い合わせの付いた下書きのプレビューは通さない
        2. その URL を開き、ページに**題名の書き出し**が出ることを確かめる
        3. もう一度アドレス欄を読み、まだその URL（**登録した ID の下**）に
           いることを確かめる。別の場所へ移されていたら成功としない
        4. URL を ``as``（既定「記事のURL」）に入れる——Publisher に返す

        確かめられなければ止まる。押したあとなので「公開したかもしれない」。
        """
        from r10.article import article_url, published_key
        from r10.input import InputError

        spec = expand_deep(step.argument, self.ctx)
        prefix = str(spec.get("url") or "").strip()
        head = posted_head(str(spec.get("title") or ""))
        name = str(spec.get("as") or "記事のURL")
        if not prefix.startswith("https://"):
            raise StepFailure(f"✗ {step.label}: url は https:// で始めます", reason="parse")
        if not head:
            raise StepFailure(
                f"✗ {step.label}: 題名に、画面の文字で確かめられる部分がありません",
                reason="unverifiable")
        if self.dry:
            return f"（dry のため確かめません: {prefix}…）"

        def address() -> str:
            self.hands.key("ctrl+l")
            try:
                return self.hands.copy_all(after="escape")
            except InputError:
                return ""

        def unconfirmed(what: str, seen: str) -> StepFailure:
            shown = seen.strip()[:120] if seen.strip().startswith("http") else "（読めません）"
            return StepFailure(
                f"✗ {step.label}: {what}\n"
                f"  待った URL: {prefix}（記事の鍵）\n"
                f"  アドレス欄: {shown}\n"
                "  公開したかどうか r10 には分かりません。二重に公開しないよう、自動で"
                "やり直さず、人が画面で確かめてください",
                reason="not_confirmed")

        deadline = self.clock() + step.timeout
        url, last = "", ""
        while True:
            last = address()
            key = published_key(last)
            url = article_url(last, prefix) or (article_url(prefix + key, prefix) if key else "")
            if url or self.clock() >= deadline:
                break
            self.sleeper(POLL_INTERVAL * 2)
            self._checkpoint()
        if not url:
            raise unconfirmed("公開された記事の URL を確かめられません", last)
        self.hands.key("ctrl+l")
        self.hands.paste(url)
        self.hands.key("enter")
        self.eyes.blink()
        target = normalize(head)
        floor = MatchPolicy().min_score(target)
        deadline = max(deadline, self.clock() + 10.0)
        while True:
            screen = self._look(fresh=True)
            scoped = screen.within(self.capture_region) if self.capture_region else screen
            top = (self.capture_region.y if self.capture_region else 0) + 90
            if any(normalize(box.text) == normalize("これは公開前の下書きです。")
                   and top <= box.y <= top + 210 for box in fused_candidates(scoped)):
                raise unconfirmed("記事に公開前の下書き表示があります", url)
            if any(contains_similarity(normalize(box.text), target) >= floor
                   for box in fused_candidates(scoped)):
                break
            if self.clock() >= deadline:
                raise StepFailure(
                    f"✗ {step.label}: 記事のページに題名が見つかりません\n"
                    f"  開いたページ: {url}\n"
                    "  公開したかどうか r10 には分かりません。自動でやり直さず、人が"
                    "画面で確かめてください",
                    reason="not_confirmed")
            self.sleeper(POLL_INTERVAL)
            self._checkpoint()
        landed = address()
        if article_url(landed, prefix) != url:
            raise unconfirmed(f"記事のページ（{url}）に留まっていません", landed)
        self.reads[name] = url
        self.ctx.reads[name] = url
        return f"公開された記事を確かめました: {url}"

    def _do_copy(self, step: Step) -> str:
        """``copy: 名前`` — いまの入力欄の中身を全部コピーして ``名前`` に入れる。

        ``verify: {名前: "${input.本文}"}`` と組み合わせて、入れた文字が**その
        まま**欄に入っているかを確かめる（残っていたメンションや、変換で変わった
        文字を見つけるため、D-063）。改行は \\n にそろえ、末尾の改行は落とす。
        """
        from r10.input import InputError

        spec = step.argument
        name = str(spec.get("name") if isinstance(spec, dict) else spec).strip()
        after = str(spec.get("after", "end")) if isinstance(spec, dict) else "end"
        # visible: true は書式付きの欄（note の本文）。空行・箇条書きの印を
        # そろえてから入れる（字は寄せない、r10.article.visible）。
        loose = bool(spec.get("visible")) if isinstance(spec, dict) else False
        if self.dry:
            return f"（dry のためコピーしません: {name}）"
        if self.x_budget is not None and after not in ("", "none", "end", "escape", "home"):
            raise x_safety.SafetyStop("x_safety_unavailable", "X の操作キーは key: に分けてください")
        try:
            text = self.hands.copy_all(after=after if after != "none" else "")
        except InputError as exc:
            raise StepFailure(f"✗ {step.label}: {exc}", reason="not_found") from exc
        text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if loose:
            from r10.article import visible

            text = visible(text)
        self.reads[name] = text
        self.ctx.reads[name] = text
        return f"{name}: {len(text)} 文字"

    def _do_clear_field(self, step: Step) -> str:
        """``clear_field: 投稿欄`` — 欄を空にし、本当に空になったかをコピーで確かめる。

        カーソルが欄に無いと Ctrl+A は**ページ全体**を選ぶ。消せないので、続く
        貼り付けは行き場がなく、コピーではページ全文が返る（2026-11-06: X の広告の
        案内が投稿欄の上にかぶさり、2236 字を読んだ）。消したあとにもう一度コピー
        して何も残っていなければ、選んでいたのは消せる欄＝入力欄だったと分かる。
        残っていたら、本文を貼る手前で止まる。
        """
        from r10.input import InputError

        what = str(step.argument or "入力欄").strip()
        if self.dry:
            return f"（dry のため消しません: {what}）"
        self.hands.key("ctrl+a delete")
        try:
            left = self.hands.copy_all()
        except InputError:
            left = ""  # 空の欄を選んでもクリップボードは変わらない
        rest = left.replace("​", "").replace("﻿", "").strip()
        if not rest:
            return f"{what}を空にしました（コピーして空を確かめました）"
        head = rest.replace("\r\n", "\n").replace("\n", " ")[:80]
        raise StepFailure(
            f"✗ {step.label}: {what}を空にできませんでした（{len(rest)} 文字が残っています）\n"
            f"  コピーした中身の始め: 「{head}」\n"
            f"  カーソルが{what}になく、ページの文字を選んでいる見込みです。"
            "画面の案内（広告の設定など）が欄の上にかぶさっていることがあります。\n"
            "  本文を貼る手前で止めました（何も投稿していません）",
            reason="no_field")

    def _do_stop_if_visible(self, step: Step) -> str:
        """``stop_if_visible: [文字, ...]`` — どれかが見えたら、何も押さずに止まる。

        入力を横取りする案内（X の広告の設定など）は、選ぶのは持ち主の判断。
        r10 は選ばず、閉じず、そこで止まって何が出ているかを言う。
        """
        result, region, _ = self._find(step, step.argument, fresh=True)
        if not result.ok or result.box is None:
            return "かぶさる案内は出ていません"
        raise StepFailure(
            f"✗ {step.label}: 画面に「{result.box.text}」が出ています\n"
            "  入力を横取りする案内です。r10 は選ばず、閉じずに止めました"
            "（何も押していません）。\n"
            "  対処: 人がその窓で案内に答えて閉じてから、もう一度依頼してください",
            reason="blocked")

    def _do_point(self, step: Step) -> str:
        """``point: "説明"`` — 判定器に場所を探させて押す（D-059）。

        画面を 4 つに割って「どれにあるか」を選ばせ、選ばれた区画をまた割る。
        絞れたら、その区画の中を OCR で読んで**書いてある文字で確かめる**。
        文字で確かめられず、途中で迷ってもいたなら押さない——当てずっぽうの
        場所を押すくらいなら止まるほうがいい（``unsure: click`` で押させられる）。

        文字で指せるものは ``click:`` のほうが速くて確か。これは、文字の無い
        アイコンや「左の一覧のいちばん上」のように、言葉でしか言えない場所の
        ための道。
        """
        from r10.judge.locate import locate, snap

        spec = expand_deep(step.argument, self.ctx)
        what = str(spec.get("what") if isinstance(spec, dict) else spec).strip()
        unsure = str(spec.get("unsure", "stop")) if isinstance(spec, dict) else "stop"
        if self.judge is None:
            if self.dry:
                return f"（判定器が無いので未解決: {what}）"
            raise StepFailure(self._no_judge(step), reason="no_judge")
        frame = self._frame(step)
        if frame.image is None:
            raise StepFailure(f"✗ {step.label}: 画面を撮れませんでした", reason="not_found")
        found = locate(self.judge, frame.image, what, origin=frame.origin,
                       context=self._situation(step, "point"))
        found = snap(found, frame.image, what, self.eyes.ocr, origin=frame.origin)
        self.log(f"point  {step.label}: {found.describe()}")
        if found.point is None or (not found.sure and unsure != "click"):
            raise StepFailure(
                f"✗ {step.label}: 「{what}」の場所を決められませんでした\n"
                f"  {found.describe()}\n"
                "  対処: 押すものの文字を「」で書く（例: 「送信」ボタン）か、"
                "image: で絵を撮ってください", reason="not_found")
        x, y = found.point
        if self.dry:
            return f"解決: 「{what}」 ({x}, {y})"
        self.hands.click(x, y)
        self.eyes.blink()
        return f"「{what}」 ({x}, {y}){'　文字で確認' if found.snapped else ''}"

    def _do_image(self, step: Step) -> str:
        """``image: "名前"`` — 切り抜いた絵を画面から探して、その中心を押す。

        文字で指せないものだけのための逃げ道。探すのは**その手順を書いた
        ファイルと同じフォルダに置かれた絵**だけで、上へは遡らない。
        """
        spec = expand_deep(step.argument, self.ctx)
        if isinstance(spec, dict):
            name, occurrence = str(spec.get("name", "")), spec.get("occurrence")
            offset = _offset(spec.get("offset"))
        else:
            name, occurrence, offset = str(spec), None, (0, 0)
        folder = self._part_folder(step)
        part = template.find_part(folder, name)
        if part is None:
            available = "、".join(p.stem for p in template.parts_in(folder)) if folder else ""
            raise StepFailure(
                f"✗ {step.label}: 画像「{name}」がこの実行要素のフォルダにありません\n"
                f"  あるのは: {available or '（1 枚もありません）'}\n"
                "  対処: 管理画面の「スキャン」→「範囲を選ぶ」で撮ってください",
                reason=MatchStatus.NOT_FOUND.value,
            )

        from PIL import Image

        # ずらして押す手（offset）は、絵そのものの場所を押すのではないので手伝わせない
        aim = self.aim if offset == (0, 0) else None
        guess = aim.ask(step, self._aim_frame) if aim is not None else None
        frame = self._frame(step)
        with Image.open(part) as opened:
            needle = opened.convert("RGB")
        found = template.find_image(frame.image, needle, occurrence=occurrence)

        if aim is not None and (not found.ok or found.peak is None):
            point = aim.rescue(step, guess, self._aim_frame)
            if point is not None:
                self.hands.click(*point)
                self.eyes.blink()
                return f"「{guess.want}」 {point}（絵では見つからず、手伝いのモデルが指した所）"
        if found.status is MatchStatus.MULTIPLE:
            raise StepFailure(
                f"✗ {step.label}:\n" + template.describe_many(name, found),
                reason=found.status.value)
        if found.status is MatchStatus.FEATURELESS:
            raise StepFailure(
                f"✗ {step.label}: 画像「{name}」には模様がありません。"
                "画面じゅうと一致してしまうので押せません\n"
                "  対処: 周囲を広めに含めて撮り直してください",
                reason=found.status.value)
        if not found.ok or found.peak is None:
            raise StepFailure(
                f"✗ {step.label}:\n" + template.describe_miss(name, found, folder),
                reason=found.status.value)

        cx, cy = found.peak.centre
        left, top = frame.origin
        centre = (cx + left, cy + top)
        x, y = centre[0] + offset[0], centre[1] + offset[1]

        if offset != (0, 0):
            # ずらした先が撮った枠から出ていたら押さない。窓の外を押すと
            # 別のアプリを操作してしまう（D-040）。
            if not (left <= x < left + frame.width and top <= y < top + frame.height):
                raise StepFailure(
                    f"✗ {step.label}: 画像「{name}」から offset {offset} だけ"
                    f"ずらすと ({x}, {y}) になり、見ている範囲の外に出ます\n"
                    f"  範囲: ({left}, {top}) から {frame.width}x{frame.height}\n"
                    "  対処: offset を小さくするか、押したいものを含めて撮り直して"
                    "ください",
                    reason="out_of_range")

        box = found.peak.box
        detail = (f"画像「{name}」 矩形 ({box[0] + left}, {box[1] + top})-"
                  f"({box[2] + left}, {box[3] + top}) 中心 {centre}"
                  + (f" offset {offset} → ({x}, {y})" if offset != (0, 0) else "")
                  + f" 一致度 {found.peak.score:.2f}")
        if self.dry:
            return "解決: " + detail
        if aim is not None:
            x, y = aim.settle(step, (box[0] + left, box[1] + top, box[2] + left, box[3] + top),
                              (x, y), guess, self._aim_frame)
        self.hands.click(x, y)
        self.eyes.blink()
        return detail

    def _part_folder(self, step: Step) -> Path | None:
        """その手順を書いたファイルのフォルダ。

        ``uses`` で差し込まれた手順は別のファイルから来るので、シナリオでは
        なく**ステップの出どころ**を見る。呼ばれた側の絵は呼ばれた側の隣に
        ある、という素直な規則にしておく。
        """
        origin = step.file or self.source
        return Path(origin).parent if origin else None

    def _frame(self, step: Step):
        """画素そのものを撮る。見るときと同じ見張りを通す。

        節（`in_section`）を使わないなら **OCR を回さない**。画像で待つときは
        0.4 秒ごとにここへ来るので、1 回 8 秒の OCR を挟むと待つこと自体が
        できなくなる。
        """
        problem = self._guard_for_looking()
        if problem:
            raise StepFailure("✗ " + problem, reason="wrong_window")
        heading = step.modifiers.get("in_section") or self._default_section
        region = self._scope(step, self._look()) if heading else self.capture_region
        return self.eyes.capturer(region)

    def _image_spec(self, value: Any) -> dict | None:
        """ロケータが画像を指しているなら、その指定を返す。"""
        if isinstance(value, dict) and "image" in value:
            return value
        return None

    def _image_here(self, step: Step, spec: dict):
        """画像がいま画面にあるか。見つかった山（無ければ None）を返す。

        待つ・スクロールするために使う。**押すときと同じ照合**を通すので、
        「探すときは見つかったのに押せない」が起きない（D-032）。
        """
        name = str(expand(spec.get("image"), self.ctx))
        folder = self._part_folder(step)
        part = template.find_part(folder, name)
        if part is None:
            available = "、".join(p.stem for p in template.parts_in(folder)) if folder else ""
            raise StepFailure(
                f"✗ {step.label}: 画像「{name}」がこの実行要素のフォルダにありません\n"
                f"  あるのは: {available or '（1 枚もありません）'}",
                reason=MatchStatus.NOT_FOUND.value,
            )
        from PIL import Image

        frame = self._frame(step)
        with Image.open(part) as opened:
            needle = opened.convert("RGB")
        found = template.find_image(frame.image, needle,
                                    occurrence=spec.get("occurrence"))
        if found.status is MatchStatus.FEATURELESS:
            raise StepFailure(
                f"✗ {step.label}: 画像「{name}」には模様がありません。"
                "画面じゅうと一致してしまうので使えません",
                reason=found.status.value)
        return name, found

    def _do_click_near(self, step: Step) -> str:
        spec = expand_deep(step.argument, self.ctx)
        anchor, region = self._require(step, spec.get("text"), f"click_near {spec.get('text')!r}")
        screen = self._look()
        x, y = layout.near_point(
            screen,
            anchor,
            spec.get("side", "right"),
            offset=spec.get("offset"),
            region=region,
        )
        self.hands.click(x, y)
        self.eyes.blink()
        return f"「{anchor.text}」の{spec.get('side', 'right')} ({x}, {y})"

    def _do_click_cell(self, step: Step) -> str:
        spec = expand_deep(step.argument, self.ctx)
        screen = self._look()
        region = self._scope(step, screen, spec.get("in_section"), spec.get("until"))
        anchor, row_column = _row_anchor(spec["in_row"])
        result = layout.cell(
            screen,
            in_row=anchor,
            column=spec["column"],
            region=region,
            occurrence=spec.get("occurrence"),
            row_column=row_column,
        )
        if not result.ok or result.click_point is None:
            detail = result.detail or MatchResult(result.status, str(spec.get("in_row")))
            raise StepFailure(
                describe(step, f"click_cell（行 {spec.get('in_row')!r}）", detail, region)
                + "\n" + layout.explain_table(screen, row_column or spec.get("column"),
                                               region),
                reason=result.status.value,
            )
        x, y = result.click_point
        self.hands.click(x, y)
        self.eyes.blink()
        return f"セル ({x}, {y})"

    def _do_type(self, step: Step) -> str:
        text = str(expand(step.argument, self.ctx))
        if self.x_budget is not None and any(ord(char) < 32 or ord(char) == 127 for char in text):
            raise x_safety.SafetyStop("x_safety_unavailable", "X の操作キーは key: に分けてください")
        self.hands.type_text(text)
        self.eyes.blink()
        return repr(text)

    def _do_paste(self, step: Step) -> str:
        if isinstance(step.argument, dict):
            return self._do_paste_markdown(step)
        text = str(expand(step.argument, self.ctx))
        self.hands.paste(text)
        self.eyes.blink()
        return repr(text)

    def _do_paste_markdown(self, step: Step) -> str:
        """``paste: {markdown: "${input.本文}", as: 名前}`` — 書式付きで貼る（D-083）。

        note の本文欄は書式付きの欄で、文字だけを貼ると見出しも箇条書きも消える。
        本文（Markdown）を HTML にしてクリップボードに入れて貼る。``as`` には、
        貼った本文が欄に入ったときの形（:func:`r10.article.visible`）を入れる。
        ``copy: {name:, visible: true}`` で読んだ欄の中身と ``verify`` で比べる。

        本文はログに書かない（文字数だけ）。
        """
        from r10 import article

        spec = expand_deep(step.argument, self.ctx)
        markdown = str(spec.get("markdown") or "")
        name = str(spec.get("as") or "").strip()
        refused = article.problems(markdown)
        if refused:
            raise StepFailure(f"✗ {step.label}: {refused[0]}", reason="unsupported")
        fragment, text = article.render(markdown)
        if name:
            expected = article.visible(text)
            self.reads[name] = expected
            self.ctx.reads[name] = expected
        self.hands.paste_html(fragment, text)
        self.eyes.blink()
        return f"<本文 {len(markdown)} 文字を書式付きで貼りました>"

    def _do_paste_image(self, step: Step) -> str:
        """``paste_image: パス`` — 画像をクリップボード経由で貼る。

        パスは変数を展開し、相対パスなら**その手順を書いたファイルのフォルダ**
        から見る（画像部品と同じ規則）。無ければ not_found で止まる。画像の
        中身はログに出さず、名前だけを出す。
        """
        spec = expand_deep(step.argument, self.ctx)
        raw = spec.get("path") if isinstance(spec, dict) else spec
        text = str(raw or "").strip()
        if not text:
            raise StepFailure(
                f"✗ {step.label}: paste_image のパスが空です", reason="not_found")
        path = Path(os.path.expandvars(os.path.expanduser(text)))
        if not path.is_absolute():
            folder = self._part_folder(step)
            if folder is not None:
                path = folder / path
        if not path.is_file():
            raise StepFailure(
                f"✗ {step.label}: 貼る画像「{text}」がありません\n"
                f"  探した場所: {path}\n"
                "  対処: パスを確かめるか、先に画像を作ってください",
                reason="not_found")
        self.hands.paste_image(str(path))
        self.eyes.blink()
        return f"<画像 {path.name} を貼りました>"

    def _do_close_tab(self, step: Step) -> str:
        """``close_tab:`` — いまのタブを閉じる。確認が出たら「離れる」を押す。

        以前は ``ctrl+w`` のあと Escape を押していた。Escape は「このサイトを
        離れますか？」の窓を閉じるだけで、**タブは閉じない**。だから編集の
        タブが残り、次の記事の作業で同じ下書きのタブが増えていった（D-084）。

        確認の窓はトップレベルの窓として出る。窓を掴んでから、その窓の中だけを
        OCR する。本文にも「離れる」は出うるが、窓の外は読まないので取り違え
        ない。見つからない・押せないときは Escape でごまかさず、タブを開いた
        まま止まる。**保存が済んだことを確かめた場面でだけ使う。**
        """
        if self.dry:
            return "（dry のため ctrl+w を送りません）"
        from r10 import window as win

        timeout = float(step.modifiers.get("timeout", CLOSE_TAB_TIMEOUT))
        saved = (self.window_handle, self.window_title, self.capture_region,
                 self.hands.guard)
        reclaim = False
        try:
            self.hands.key("ctrl+w")
            self.eyes.blink()
            dialog = self._wait_for_leave_dialog(timeout)
            if dialog is None:
                reclaim = True
                return "確認は出なかった（タブを閉じました）"
            dialog = win.activate(dialog)
            self.window_handle = dialog.handle
            self.window_title = dialog.title
            self.capture_region = dialog.region
            self.hands.guard = self._guard_for_pressing
            # 窓は出た直後まだ滑り込んでいる。すぐ読むとボタンの位置が数 px
            # ずれていて、押しても反応しないことがあった（2026-10-19 の実機）。
            # 落ち着いてから読む。
            self.sleeper(DIALOG_SETTLE)
            button = self._leave_button(step)
            self.hands.click(*button.center)
            self.eyes.blink()
            self._wait_for_window_gone(
                step, dialog.handle, timeout,
                "「離れる」を押しましたが、確認の窓が消えません。タブは開いたままです")
            reclaim = True
            return f"確認の窓で「{button.text}」を押してタブを閉じました"
        finally:
            self.window_handle, self.window_title, self.capture_region, \
                self.hands.guard = saved
            # 失敗したときは前面を奪い返さない（確認の窓を閉じてしまわないため）。
            if reclaim:
                self._reclaim_window()

    def _wait_for_leave_dialog(self, timeout: float):
        """「このサイトを離れますか？」の窓が出るまで待つ。出なければ None。"""
        from r10 import window as win

        deadline = self.clock() + timeout
        while True:
            dialog = leave_dialog_in(win.list_windows())
            if dialog is not None:
                return dialog
            if self.clock() >= deadline:
                return None
            self.sleeper(POLL_INTERVAL)

    def _leave_button(self, step: Step):
        """確認の窓の中だけを読み、「離れる」のボタンを返す。無ければ止まる。

        本文にも「離れる」は出うる。だから窓の矩形だけを撮る。同じ語が複数
        読めたときは、いちばん下（ボタンの並び）の、いちばん右を選ぶ。
        """
        screen = self._look(fresh=True)
        button = leave_button_in(screen.boxes)
        if button is None:
            seen = "、".join(f"「{b.text}」" for b in screen.boxes[:12]) or "（文字なし）"
            raise StepFailure(
                f"✗ {step.label}: 閉じる確認の窓は出ましたが、「離れる」が"
                "見つかりません\n"
                f"  窓で読めた文字: {seen}\n"
                "  タブは開いたままです。押さずに止めました（Escape では閉じません）",
                reason="not_found",
            )
        return button

    def _wait_for_window_gone(self, step: Step, handle: int, timeout: float,
                              message: str) -> None:
        """その窓が一覧から消えるまで待つ。消えなければ止まる。"""
        from r10 import window as win

        deadline = self.clock() + timeout
        while True:
            if not any(w.handle == handle for w in win.list_windows()):
                return
            if self.clock() >= deadline:
                raise StepFailure(f"✗ {step.label}: {message}", reason="timeout")
            self.sleeper(POLL_INTERVAL)

    def _wait_for_file_dialog(self, step: Step, win):
        """ファイル選択の窓が前面に出て、掴めるようになるまで待つ。

        押した直後は窓の表示が遅れることがある。待つのは**前面の窓の題名**だけで、
        キーは送らない。違う窓のままなら、推測で打たずに ``wrong_window`` で止まる。
        """
        deadline = self.clock() + step.timeout
        title = ""
        while True:
            handle = win.foreground_handle()
            title = win.title_of(handle)
            if is_file_dialog_title(title):
                dialog = next(
                    (w for w in win.list_windows() if w.handle == handle), None)
                if dialog is not None:
                    return dialog
            if self.clock() >= deadline:
                break
            self.sleeper(POLL_INTERVAL)
        if is_file_dialog_title(title):
            raise StepFailure(
                f"✗ {step.label}: 前面のファイル選択の窓を掴めませんでした\n"
                f"  前面の窓: 「{title}」\n"
                "  推測でキーは送っていません",
                reason="wrong_window",
            )
        raise StepFailure(
            f"✗ {step.label}: 前面の窓はファイル選択のダイアログでは"
            "ありません\n"
            f"  前面の窓: 「{title or '（不明）'}」\n"
            "  対処: ファイルを選ぶボタンを押して、ダイアログが出てから"
            "実行してください\n"
            "  推測でキーは送っていません",
            reason="wrong_window",
        )

    def _do_choose_file(self, step: Step) -> str:
        """``choose_file: パス`` — Windows の「ファイルを開く」の窓で選ぶ。

        画像を本文に貼るのではなく、note の見出し画像のように**ファイル選択の
        窓から選ばせる**画面のため（D-084）。前面の窓がファイル選択の窓で
        なければ、推測でキーを送らずに止まる。選び終わったら、直前のブラウザの
        窓と撮る範囲を復元して、続きの手順が同じ窓に打てるようにする。

        相対パスは ``paste_image`` と同じく、手順を書いたファイルのフォルダが基点。
        """
        spec = expand_deep(step.argument, self.ctx)
        raw = spec.get("path") if isinstance(spec, dict) else spec
        text = str(raw or "").strip()
        if not text:
            raise StepFailure(
                f"✗ {step.label}: choose_file のパスが空です", reason="not_found")
        path = Path(os.path.expandvars(os.path.expanduser(text)))
        if not path.is_absolute():
            folder = self._part_folder(step)
            if folder is not None:
                path = folder / path
        # ファイル選択の窓は**その窓が見ているフォルダ**を基準にパスを解く。
        # 相対パスのまま渡すと、別のフォルダを見ていて「パスが存在しません」で
        # 止まる（2026-10-19 の実機）。窓には絶対パスを貼る。
        path = path.resolve()
        if not path.is_file():
            raise StepFailure(
                f"✗ {step.label}: 選ぶファイル「{text}」がありません\n"
                f"  探した場所: {path}\n"
                "  対処: パスを確かめるか、先に画像を作ってください",
                reason="not_found")
        if self.dry:
            return f"（dry のためファイルを選びません: {path.name}）"

        from r10 import window as win

        dialog = self._wait_for_file_dialog(step, win)
        title = dialog.title

        saved = (self.window_handle, self.window_title, self.capture_region,
                 self.hands.guard)
        reclaim = False
        try:
            dialog = win.activate(dialog)
            self.window_handle = dialog.handle
            self.window_title = dialog.title
            self.capture_region = dialog.region
            self.hands.guard = self._guard_for_pressing
            # Alt+N は Windows のファイル選択の「ファイル名(N):」に移る。
            # 欄に残っている文字があっても混ざらないよう、貼る前に全部選ぶ。
            self.hands.key("alt+n")
            self.hands.key("ctrl+a")
            self.hands.paste(str(path))
            self.hands.key("enter")
            self.eyes.blink()
            self._wait_for_window_gone(
                step, dialog.handle, step.timeout,
                "ファイルを選びましたが、ファイル選択の窓が消えません")
            reclaim = True
            return f"ファイル「{path.name}」を選びました"
        finally:
            self.window_handle, self.window_title, self.capture_region, \
                self.hands.guard = saved
            if reclaim:
                self._reclaim_window()


    def _do_shot(self, step: Step) -> str:
        """``shot: パス`` — いま見えている画面を PNG に残す。

        1記事=1回の実行で「設定した見出し画像が題名の上に横長で入っている」
        「本文が変わっていない」を目で確かめるため（D-084）。撮る範囲は
        いまの窓（ガード付き）。相対パスは手順を書いたファイルのフォルダが基点。
        """
        spec = expand_deep(step.argument, self.ctx)
        raw = spec.get("path") if isinstance(spec, dict) else spec
        text = str(raw or "").strip()
        if not text:
            raise StepFailure(
                f"✗ {step.label}: shot のパスが空です", reason="not_found")
        path = Path(os.path.expandvars(os.path.expanduser(text)))
        if not path.is_absolute():
            folder = self._part_folder(step)
            if folder is not None:
                path = folder / path
        path = path.resolve()
        if self.dry:
            return f"（dry のため撮りません: {path.name}）"
        frame = self._frame(step)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.image.save(path)
        except OSError as error:
            raise StepFailure(
                f"✗ {step.label}: 画面を保存できません\n"
                f"  保存先: {path}\n"
                f"  理由: {error}",
                reason="error",
            ) from error
        width, height = frame.image.size
        return f"画面を保存しました: {path}（{width}×{height}）"

    def _do_key(self, step: Step) -> str:
        combo = str(expand(step.argument, self.ctx))
        if self.x_budget is None:
            self.hands.key(combo)
        else:
            for key in combo.lower().split():
                if key in x_safety.ADDRESS_KEYS:
                    self.x_budget.reserve(check_only=True)
                elif key not in x_safety.SAME_PAGE_KEYS:
                    self._reserve_x_page()
                self._before_x_input()
                self.hands.key(key)
                self.eyes.blink()
                if key == "ctrl+w":
                    self.window_handle = None
                else:
                    self._before_x_input()
        self.eyes.blink()
        return combo

    def _wait_for(self, step: Step, value: Any, *, gone: bool) -> str:
        spec = self._image_spec(value)
        if spec is not None:
            return self._wait_for_image(step, spec, gone=gone)
        deadline = self.clock() + step.timeout
        last: MatchResult | None = None
        region: Region | None = None
        missed = 0
        while True:
            result, region, _ = self._find(step, value, fresh=True)
            last = result
            if not gone and result.ok:
                return "見つかりました"
            # 「消えた」は 2 回続けて見えなかったときだけ。OCR は 1 枚で字を
            # 読み落とすことがある。1 回で決めると、X の投稿欄がまだ送っている
            # 途中でページを移り、送信を切ってしまう（D-065）。
            missed = missed + 1 if gone and not result.ok else 0
            if gone and missed >= GONE_LOOKS:
                return "消えました"
            # 締め切りでも、1 回見えなかった直後なら確かめのもう 1 回は見る。
            confirming = gone and missed > 0
            if self.dry or (self.clock() >= deadline and not confirming):
                break
            self.sleeper(POLL_INTERVAL)
            self._checkpoint()
        if self.dry:
            raise StepFailure(
                describe(step, f"wait {value!r}", last, region)
                + "\n  （dry のため 1 回だけ確認しました。画面が進んでいないだけの可能性があります）",
                reason=last.status.value if last else "timeout",
            )
        if gone:
            raise StepFailure(
                f"✗ {step.label}: 「{value}」が {step.timeout:.0f} 秒以内に消えませんでした",
                reason="timeout",
            )
        raise StepFailure(
            describe(step, f"wait {value!r}", last, region)
            + f"\n  {step.timeout:.0f} 秒待ちましたが現れませんでした",
            reason="timeout",
        )

    def _wait_for_image(self, step: Step, spec: dict, *, gone: bool) -> str:
        """画像が出る（消える）まで待つ。文字の `wait` と同じ意味論。"""
        deadline = self.clock() + step.timeout
        best = 0.0
        while True:
            name, found = self._image_here(step, spec)
            best = max(best, found.best)
            if found.ok != gone:
                return ("画像「%s」が消えました" % name if gone else
                        "画像「%s」を見つけました 一致度 %.2f" % (name, found.best))
            if self.clock() >= deadline or self.dry:
                break
            self.sleeper(POLL_INTERVAL)
            self._checkpoint()
        if gone:
            raise StepFailure(
                f"✗ {step.label}: 画像「{name}」が {step.timeout:.0f} 秒以内に"
                "消えませんでした", reason="timeout")
        raise StepFailure(
            f"✗ {step.label}: 画像「{name}」が {step.timeout:.0f} 秒待っても"
            f"現れませんでした\n"
            f"  いちばん近かった一致度: {best:.2f}（必要 {template.MIN_SCORE:.2f}）",
            reason="timeout")

    def _do_scroll(self, step: Step) -> str:
        spec = step.argument if isinstance(step.argument, dict) else {"amount": step.argument}
        direction = spec.get("direction", "down")
        amount = int(spec.get("amount", 3))
        self.hands.scroll(direction, amount)
        self.eyes.blink()
        return f"{direction} x{amount}"

    def _do_scroll_until(self, step: Step) -> str:
        spec = self._image_spec(step.argument)
        if spec is not None:
            return self._scroll_until_image(step, spec)
        limit = self._scroll_limit(step)
        for attempt in range(limit):
            result, _, _ = self._find(step, step.argument, fresh=True)
            if result.ok:
                return f"{attempt} 回スクロールして「{result.box.text}」が見えました"                     if result.box is not None else f"{attempt} 回スクロールして見つかりました"
            if self.dry:
                break
            self.hands.scroll("down", 3)
            self.eyes.blink()
        result, region, _ = self._find(step, step.argument, fresh=True)
        if result.ok:
            return "見つかりました"
        raise StepFailure(
            describe(step, f"scroll_until {step.argument!r}", result, region),
            reason=result.status.value,
        )

    @staticmethod
    def _scroll_limit(step: Step) -> int:
        """何回スクロールするか。`retry` とは別の目盛り。"""
        try:
            return max(1, int(step.modifiers.get("scrolls", DEFAULT_SCROLLS)))
        except (TypeError, ValueError):
            return DEFAULT_SCROLLS

    def _scroll_until_image(self, step: Step, spec: dict) -> str:
        """画像が見えるまでスクロールする。

        押すときと同じ照合で探すので、ここで見つかったなら `image:` でも
        押せる。文字で探して画素で押す、という食い違いが起きない（D-032）。
        """
        limit = self._scroll_limit(step)
        best = 0.0
        for attempt in range(limit):
            name, found = self._image_here(step, spec)
            best = max(best, found.best)
            if found.ok:
                return f"{attempt} 回スクロールして画像「{name}」が見えました"
            if self.dry:
                break
            self.hands.scroll("down", 3)
            self.eyes.blink()
        raise StepFailure(
            f"✗ {step.label}: 画像「{name}」が {limit} 回スクロールしても"
            f"見えませんでした\n"
            f"  いちばん近かった一致度: {best:.2f}（必要 {template.MIN_SCORE:.2f}）\n"
            "  対処: 上下の向きが逆でないか、撮ったときと拡大率が同じかを"
            "確かめてください",
            reason=MatchStatus.NOT_FOUND.value)

    def _do_read(self, step: Step) -> str:
        got: dict[str, Any] = {}
        for name, spec in step.argument.items():
            if isinstance(spec, dict) and spec.get("rows"):
                got[name] = self._read_rows(step, name, spec)
            else:
                got[name] = self._read_cell(step, name, spec)
        self.reads.update(got)
        self.ctx.reads.update(got)
        return ", ".join(
            f"{k}=（{len(v)} 行）" if isinstance(v, list) else f"{k}=「{v}」"
            for k, v in got.items()
        )

    # -- 判断（印を付けた場所だけ） -----------------------------------------

    def _do_judge(self, step: Step) -> str:
        """``judge:`` — ここだけで SLM に聞く。

        返ってくるのは選択肢のどれか 1 つで、それは ``read`` と同じ入れ物に
        入る。**選ぶのは判定器、動くのは r10** なので、選ばれた行を押すのは
        このあとの ``click_cell`` の仕事（docs/DECISIONS.md D-042）。
        """
        if self.judge is None:
            if self.dry:
                names = "、".join(step.argument)
                return f"（判定器が無いので未判断: {names}）"
            raise StepFailure(self._no_judge(step), reason="no_judge")

        got: dict[str, Any] = {}
        for name, spec in step.argument.items():
            got[name] = self._judge_one(step, name, dict(spec))
        self.reads.update(got)
        self.ctx.reads.update(got)
        return "、".join(f"{k}=「{_short(v)}」" for k, v in got.items())

    def _no_judge(self, step: Step) -> str:
        from r10.judge.server import explain

        return (f"✗ {step.label}: この手順は判定器（SLM）に聞く印が付いていますが、"
                "判定器がありません\n" + explain("この実行では用意されていません"))

    def _judge_one(self, step: Step, name: str, spec: dict[str, Any]) -> Any:
        spec = expand_deep(spec, self.ctx)
        question = str(spec.get("question") or name)
        margin = spec.get("margin")
        allow_ask = spec.get("ask", True) is not False

        if spec.get("rows"):
            choices, payloads, images = self._judge_rows(step, name, spec)
        else:
            choices = [str(c) for c in spec["choices"]]
            payloads = list(choices)
            images = self._judge_picture(step, spec)

        if len(choices) == 1:
            # **決められる場所でモデルを呼ばない。** where で 1 行に絞れたなら
            # それが答で、判定器に聞く余地はない。聞けば、聞いただけ遅くなり、
            # 外す目まで増える（D-042）。
            self.log(f"judge  {step.label} {name}: 候補が 1 つなので"
                     f"そのまま使いました（{_short(choices[0])}）")
            return payloads[0]

        decision = self.judge.choose(
            question, choices, context=self._situation(step, name),
            images=images, allow_ask=allow_ask,
            margin=float(margin) if margin is not None else None,
            kind=f"{step.say or name}")
        if decision.ask:
            decision = self._ask_the_human(step, name, question, choices,
                                           images, decision)
        self.log(f"judge  {step.label} {name}: {decision.reason}")
        return payloads[decision.index] if decision.index >= 0 else ""

    def _judge_picture(self, step: Step, spec: dict[str, Any]) -> list[bytes]:
        """判断のときに見せる画面。``look: false`` で外せる。

        既定で見せるのは、判断の印が付くのは**画面を見ないと決まらない場所**
        だから。文字だけで決まるなら、そもそも判定器は要らない。
        """
        if spec.get("look") is False:
            return []
        from r10.judge.marks import to_png

        frame = self._frame(step)
        return [to_png(frame.image)] if frame.image is not None else []

    def _judge_rows(self, step: Step, name: str,
                    spec: dict[str, Any]) -> tuple[list[str], list[Any], list[bytes]]:
        """表の行に印を付けて選ばせる（Set-of-Mark）。

        行の切り出しは r10 の表読みをそのまま使う。だから**判定器が選んだ行
        を、r10 が同じ座標で押せる**。座標を言わせない理由がこれ（D-043）。
        """
        from r10.judge import ALPHABET, paint, rows_as_marks, to_png

        rows = dict(spec["rows"])
        screen = self._look()
        region = self._scope(step, screen,
                             rows.get("in_section") or spec.get("in_section"),
                             rows.get("until") or spec.get("until"))
        found = layout.table(screen, in_table=rows["in_table"], region=region)
        if not found.ok:
            detail = found.detail or MatchResult(found.status, str(rows["in_table"]))
            raise StepFailure(
                describe(step, f"judge.{name}（表 {rows['in_table']!r}）", detail, region),
                reason=found.status.value)

        entries = [row for row in found.rows if not row.blank]
        condition = {k: str(v) for k, v in (rows.get("where") or {}).items()}
        if condition:
            entries = [e for e in entries
                       if all(e.cells.get(k) == v for k, v in condition.items())]
        if not entries:
            raise StepFailure(
                f"✗ {step.label}: judge.{name} に選ばせる行がありません\n"
                + layout.explain_table(screen, rows["in_table"], region),
                reason=MatchStatus.NOT_FOUND.value)
        if len(entries) > MAX_MARKS:
            raise StepFailure(
                f"✗ {step.label}: judge.{name} の候補が {len(entries)} 行あります"
                f"（{MAX_MARKS} 行まで）\n"
                "  対処: rows.where で絞るか、in_section で表を狭めてください。"
                "人が確かめられない数の選択肢は、判定器にも選ばせません",
                reason=MatchStatus.AMBIGUOUS.value)

        wanted = rows.get("columns")
        # 名前を `describe` にしない。**この関数はモジュールの describe() を
        # 上で呼んでいる**ので、同じ名前で束ねると表を掴めなかったときに
        # UnboundLocalError になる（pyflakes が見つけた）。
        note_of = (lambda e: _row_note(e, wanted)) if wanted else None
        values = [_row_value(entry, wanted) for entry in entries]

        frame = self.eyes.capturer(region)
        if frame.image is None:  # 画素の無い実行（--replay）
            marks = rows_as_marks(entries, ALPHABET, describe=note_of)
            return [m.note for m in marks], values, []

        # 枠は**表の中身に沿わせる**。見出し行まで含めて幅を取るのは、
        # 右端の列が空のとき、データ行だけ見ると枠が足りなくなるため。
        left = min([e.row.x0 for e in entries]
                   + ([found.header.x0] if found.header else []))
        right = max([e.row.x1 for e in entries]
                    + ([found.header.x1] if found.header else []))
        marks = rows_as_marks(entries, ALPHABET, left=left, right=right,
                              describe=note_of)
        marked = paint(frame.image, marks, origin=frame.origin)
        return [m.note for m in marks], values, [to_png(marked)]

    def _situation(self, step: Step, name: str):
        """判定器に渡す周りの事情。パンくずと教わったことは外から来る。"""
        import dataclasses

        from r10.judge.prompt import Context as JudgeContext

        base = self.situation() if self.situation else JudgeContext()
        variables = {str(k): str(v) for k, v in self.ctx.inputs.items()}
        for key, value in self.reads.items():
            variables[str(key)] = _short(value)
        where = base.where or (str(self.source.parent.name) if self.source else "")
        return dataclasses.replace(
            base, where=f"{where} / {step.say or name}".strip(" /"),
            variables={**base.variables, **variables})

    def _ask_the_human(self, step: Step, name: str, question: str,
                       choices: list[str], images: list[bytes], decision):
        """判定器が決められなかった。人に聞いて、その返事ごともう一度聞く。

        返事をそのまま答にしないのは、人が「半休で」と言ったとき、その言葉が
        どの選択肢に当たるかを決めるのは、やはり画面を見ている側だから。
        **人の言葉は文脈として渡し、選ぶのは同じ道を通す。**
        """
        import dataclasses

        if self.ask is None:
            raise StepFailure(
                f"✗ {step.label}: judge.{name} を決められず、聞く相手もいません\n"
                f"  聞きたかったこと: {decision.question or question}\n"
                "  候補と点数:\n"
                + "\n".join(f"      {v:+.2f}  {k}" for k, v in decision.scores.items())
                + "\n  対処: 選択肢を分けるか、この画面のことを教えてください（教える）",
                reason="undecided")
        answer = str(self.ask(decision.question or question) or "").strip()
        self.log(f"ask    {decision.question or question} → 「{answer}」")
        situation = self._situation(step, name)
        situation = dataclasses.replace(
            situation, note=f"利用者に「{decision.question or question}」と聞いたところ、"
                            f"「{answer}」と答えた。これに従うこと。")
        return self.judge.choose(question, choices, context=situation,
                                 images=images, allow_ask=False,
                                 kind=f"{step.say or name}（返事のあと）")

    def _do_verify(self, step: Step) -> str:
        argument = step.argument
        if isinstance(argument, (str, list)):
            result, region, _ = self._find(step, argument, Intent.READ)
            if not result.ok:
                raise StepFailure(
                    describe(step, f"verify {argument!r}", result, region),
                    reason="verify_failed",
                )
            return f"「{argument}」を確認しました"

        problems: list[str] = []
        for name, expected in argument.items():
            expected = expand(expected, self.ctx)
            if name not in self.reads:
                problems.append(f"  {name} はまだ read されていません")
                continue
            actual = self.reads[name]
            if str(actual) != str(expected):
                problems.append(f"  {name}: 期待「{expected}」 実際「{actual}」")
        if problems:
            raise StepFailure(
                f"✗ {step.label}: verify に失敗しました\n"
                + "\n".join(problems)
                + "\n  シナリオは正しく動作している可能性があります。"
                "業務処理側が失敗していないか確認してください（SPEC.md §7）",
                reason="verify_failed",
            )
        return ", ".join(f"{k}=「{v}」" for k, v in argument.items())

    def _do_confirm(self, step: Step) -> str:
        message = str(expand(step.argument, self.ctx))
        if self.dry:
            return "（dry のため確認を省略）"
        if self.assume_yes:
            return "（--yes により自動承認）"
        if not self.confirm(message):
            raise StepFailure(f"✗ {step.label}: 操作者が中止しました", reason="aborted")
        # 確認の窓に前面を取られている。承認されたのだから、戻す。
        self._reclaim_window()
        return "承認されました"

    def _do_sleep(self, step: Step) -> str:
        seconds = float(step.argument)
        if not self.dry:
            self.sleeper(seconds)
            self.eyes.blink()
        return f"{seconds} 秒"

    # -- driver -------------------------------------------------------------

    def run(self, scenario: Scenario, inputs: dict[str, Any] | None = None) -> RunResult:
        self.source = scenario.path
        self._run_wall = self.wall()
        steps = flatten(scenario)
        diagnostics = validate(scenario, steps)
        self._default_section = scenario.options.get("section")
        self._default_until = scenario.options.get("until")

        self.ctx = Context(inputs={}, ask=self.ask)
        if self.now is not None:
            self.ctx.now = self.now
        self.ctx.inputs = self._initial_inputs(scenario, inputs or {})

        if any(d.severity == "error" for d in diagnostics):
            return RunResult(False, [], {}, {}, diagnostics)

        self.capture_region = None
        self.x_budget = None
        self.x_hold = ""
        outcomes: list[StepOutcome] = []
        ok = True

        try:
            self._preflight_x(scenario, steps)
        except x_safety.SafetyStop as exc:
            start = Step("browser", "", {"say": "X の操作前の確認"}, 0)
            self.log(str(exc))
            return RunResult(False, [StepOutcome(start, Status.FAILED, str(exc), 0.0,
                                                 reason=exc.reason)], {}, {}, diagnostics)

        if self.aim is not None:
            # 確認の手がこの先にあるあいだだけ、モデルの点だけで押すことを許す
            self.aim.confirmed = not any(step.verb == "confirm" for step in steps)

        default_window = scenario.options.get("window")
        if default_window and not self.dry:
            window_step = Step("window", default_window, {"say": "既定のウィンドウ"}, 0)
            try:
                self._do_window(window_step)
            except (StepFailure, x_safety.SafetyStop) as exc:
                self.log(str(exc))
                return RunResult(False, [StepOutcome(window_step, Status.FAILED, str(exc),
                                                     0.0, reason=exc.reason)], {}, {}, diagnostics)

        for step in steps:
            started = self.clock()
            try:
                if self.x_budget is not None:
                    self.x_budget.check()
                    if self.window_handle is not None:
                        self._before_x_input()
                if self.on_begin is not None:
                    self.on_begin(step)
                status, detail = self._execute(step)
            except x_safety.SafetyStop as exc:
                outcomes.append(StepOutcome(step, Status.FAILED, str(exc),
                                            self.clock() - started, reason=exc.reason))
                self.log(str(exc))
                ok = False
                break
            except StepFailure as exc:
                if step.modifiers.get("optional"):
                    status, detail = Status.SKIPPED, f"optional のため継続: {exc.reason}"
                elif self.dry:
                    # The screen never advanced, because nothing was pressed, so
                    # a later step's locator legitimately cannot resolve yet.
                    # Reporting that as a failure would bury the real mistakes.
                    outcomes.append(
                        StepOutcome(step, Status.UNCHECKED, str(exc), self.clock() - started)
                    )
                    self.log(str(exc))
                    continue
                else:
                    outcomes.append(
                        StepOutcome(step, Status.FAILED, str(exc), self.clock() - started,
                                    reason=exc.reason)
                    )
                    self.log(str(exc))
                    ok = False
                    break
            except VariableError as exc:
                outcomes.append(
                    StepOutcome(step, Status.FAILED, f"✗ {step.label}: {exc}",
                                self.clock() - started)
                )
                self.log(f"✗ {step.label}: {exc}")
                ok = False
                break
            outcome = StepOutcome(step, status, detail, self.clock() - started)
            outcomes.append(outcome)
            self.log(f"{'✓' if status is Status.OK else '·'} {step.label}: {detail}")
            if self.on_step is not None:
                self.on_step(outcome)

        outputs = {name: self.reads.get(name) for name in scenario.outputs}
        return RunResult(ok, outcomes, outputs, dict(self.reads), diagnostics)

    def _initial_inputs(self, scenario: Scenario, given: dict[str, Any]) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for name, spec in scenario.inputs.items():
            if name in given:
                resolved[name] = given[name]
            elif isinstance(spec, dict) and "default" in spec:
                resolved[name] = expand(spec["default"], self.ctx)
            else:
                resolved[name] = given.get(name)
        resolved.update({k: v for k, v in given.items() if k not in resolved})
        return resolved

    def _reclaim_window(self) -> None:
        """人に問いかけたあとなど、意図的に前面を渡した場面から戻る。

        **ハンドルで探す。** 題名で探していたころは、browser: で掴んだ窓（掴んだ
        瞬間の題名は「x.com/compose/post」のような読み込み中のもの）を二度と
        見つけられなかった（D-063）。
        """
        if self.window_handle is None or self.dry:
            return
        if self.x_budget is not None:
            self.x_budget.check()
        from r10 import window as win

        info = next((w for w in win.list_windows() if w.handle == self.window_handle), None)
        if info is not None:
            try:
                win.activate(info)
            except win.WindowError:
                pass

    def _guard_for_looking(self) -> str | None:
        """見るだけの手順の前の見張り。前面を外れていたら**一度だけ取り返す**。

        待っている間に人がほかの窓を触ることはある（実際に、別のアカウントの
        Chrome の窓が前に出て、待つ手順がその場で止まった）。見るだけなら取り
        返してよい。ただし 1 回の実行で RECLAIMS 回まで——人がその PC を使って
        いるなら、r10 は前面を奪い合わずに止まる。押す・打つ手順は、これまで
        どおり 1 回でも外れていれば止まる（Hands の見張り）。
        """
        problem = self._window_guard()
        if not problem or self._reclaims >= RECLAIMS or self.dry or self.x_budget is not None:
            return problem
        self._reclaims += 1
        self.log(f"  前面を外れていたので、窓を取り返しました（{self._reclaims}/{RECLAIMS}）")
        self._reclaim_window()
        self.sleeper(0.3)
        return self._window_guard()

    def _guard_for_pressing(self) -> str | None:
        """押す・打つ手順の前の見張り。前面が **r10 自身の窓**なら取り返す（D-069）。

        人に問いかけて答をもらったあと（入力・確認の窓）、r10 の管理画面が前面に
        残り、投稿のあとの Ctrl+L が「r10 が前面にあります」で止められた。r10
        自身の窓が前にいるのは r10 のせいで、人がほかの仕事をしているのではない
        ので、取り返してよい。**ほかのアプリの窓なら、これまでどおり止まる。**
        取り返すのは、見るだけの手順と合わせて 1 回の実行で RECLAIMS 回まで。
        """
        if self.x_budget is not None:
            self._before_x_input()
            return None
        problem = self._window_guard()
        if not problem or self.dry or self._reclaims >= RECLAIMS:
            return problem
        from r10 import window as win

        if not win.ours(win.foreground_handle()):
            return problem
        self._reclaims += 1
        self.log(f"  r10 の窓が前面にあったので、窓を取り返しました（{self._reclaims}/{RECLAIMS}）")
        self._reclaim_window()
        self.sleeper(0.3)
        return self._window_guard()

    def _window_guard(self) -> str | None:
        """手を出してよいか。狙った窓が前面にあるときだけ。

        前面化が失敗していたことに気づかず、続くクリックとキー入力が別のアプリへ
        飛んだことがある。人が使っている PC で走る以上、これは事故ではなく
        設計の穴だった。押す前に毎回確かめる。
        """
        if self.window_handle is None:
            return None
        from r10 import window as win

        current = win.foreground_handle()
        if current == self.window_handle:
            return None
        other = win.title_of(current) or "（不明）"
        return (f"「{self.window_title}」が前面にありません。"
                f"いま前面にあるのは「{other}」です。\n"
                "  別のアプリを操作してしまう手前で止めました")

    def _checkpoint(self) -> None:
        if self.control is not None:
            self.control.checkpoint()

    def _execute(self, step: Step) -> tuple[Status, str]:
        self._checkpoint()
        if "when_visible" in step.modifiers:
            if not self._visible(step, expand(step.modifiers["when_visible"], self.ctx)):
                return Status.SKIPPED, "when_visible が満たされないため省略"
        if "unless_visible" in step.modifiers:
            if self._visible(step, expand(step.modifiers["unless_visible"], self.ctx)):
                return Status.SKIPPED, "unless_visible により省略"

        if self.step_mode and not self.dry:  # pragma: no cover - interactive
            if not self.confirm(f"{step.label}: {step.verb} を実行します"):
                return Status.SKIPPED, "操作者が省略しました"

        if step.verb != "window" and "window" in step.modifiers:
            self._do_window(Step("window", step.modifiers["window"], {}, step.index))

        attempts = int(step.modifiers.get("retry", 0)) + 1
        last: StepFailure | None = None
        for attempt in range(attempts):
            try:
                if step.verb in ("click", "click_near", "click_cell", "point", "image"):
                    self._reserve_x_page()
                result = self._dispatch(step)
                if step.verb in ("click", "click_near", "click_cell", "point", "image"):
                    self._before_x_input()
                if step.verb == "confirm" and self.aim is not None:
                    self.aim.confirmed = True  # ここから先は取り消せない手がある
                return result
            except StepFailure as exc:
                last = exc
                if attempt + 1 < attempts:
                    self.eyes.blink()
                    self.sleeper(POLL_INTERVAL)
        assert last is not None
        raise last

    def _dispatch(self, step: Step) -> tuple[Status, str]:
        verb = step.verb
        if verb == "launch":
            return Status.OK, self._do_launch(step)
        if verb == "window":
            return Status.OK, self._do_window(step)
        if verb in ("wait", "wait_gone"):
            gone = verb == "wait_gone"
            if self.dry:
                result, region, _ = self._find(step, step.argument, fresh=True)
                if result.ok != gone:
                    return Status.OK, "現在の画面で確認できました"
                return Status.UNCHECKED, describe(
                    step, f"{verb} {step.argument!r}", result, region
                )
            return Status.OK, self._wait_for(step, step.argument, gone=gone)
        if verb == "read":
            return Status.OK, self._do_read(step)
        if verb == "judge":
            return Status.OK, self._do_judge(step)
        if verb == "verify":
            if self.dry:
                # Nothing has been clicked, so the screen never advanced to the
                # state this assertion is about.
                return Status.UNCHECKED, "（dry のため未検証）"
            return Status.OK, self._do_verify(step)
        if verb == "confirm":
            return Status.OK, self._do_confirm(step)
        if verb == "sleep":
            return Status.OK, self._do_sleep(step)

        # Verbs below act on the machine.  In dry mode the locator is still
        # resolved — that is the whole point of --dry — but nothing is pressed.
        if verb == "click":
            return Status.OK, self._do_click(step)
        if verb == "point":
            return Status.OK, self._do_point(step)
        if verb == "browser":
            return Status.OK, self._do_browser(step)
        if verb == "copy":
            return Status.OK, self._do_copy(step)
        if verb == "clear_field":
            return Status.OK, self._do_clear_field(step)
        if verb == "stop_if_visible":
            return Status.OK, self._do_stop_if_visible(step)
        if verb == "verify_account":
            return Status.OK, self._do_verify_account(step)
        if verb == "verify_posted":
            return Status.OK, self._do_verify_posted(step)
        if verb == "verify_article":
            return Status.OK, self._do_verify_article(step)
        if verb == "verify_unpublished":
            return Status.OK, self._do_verify_unpublished(step)
        if verb == "click_near":
            return Status.OK, self._do_click_near(step)
        if verb == "click_cell":
            return Status.OK, self._do_click_cell(step)
        if verb == "image":
            return Status.OK, self._do_image(step)
        if verb == "type":
            return Status.OK, self._do_type(step)
        if verb == "paste":
            return Status.OK, self._do_paste(step)
        if verb == "paste_image":
            return Status.OK, self._do_paste_image(step)
        if verb == "choose_file":
            return Status.OK, self._do_choose_file(step)
        if verb == "shot":
            return Status.OK, self._do_shot(step)
        if verb == "close_tab":
            if self.x_budget is not None:
                return Status.OK, self._do_key(Step("key", "ctrl+w", step.modifiers, step.index))
            return Status.OK, self._do_close_tab(step)
        if verb == "key":
            return Status.OK, self._do_key(step)
        if verb == "scroll":
            return Status.OK, self._do_scroll(step)
        if verb == "scroll_until":
            return Status.OK, self._do_scroll_until(step)
        raise StepFailure(f"✗ {step.label}: 未実装の動詞です: {verb}", reason="internal")


# ---------------------------------------------------------------------------
# アカウントの照合（verify_account、D-063）
# ---------------------------------------------------------------------------

AREAS = {"left_bottom": "左下", "anywhere": "窓全体"}
_HANDLE = re.compile(r"@([A-Za-z0-9_]{1,30})")
_BARE_HANDLE = re.compile(r"^([A-Za-z0-9_]{3,30})$")
# OCR が取り違える字だけを寄せる。これ以外の違いは違うアカウントとみなす。
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l"})


def handles_in(boxes, region, area: str = "left_bottom", prefix: str = "@") -> list[str]:
    """画面の文字から ID を拾う。``area`` の中の箱だけ。

    ``prefix`` は ID の前に付く印。X は ``@``。空なら、文字のかたまり**全体**が
    ID の形のときだけ拾う（note の設定のページ。実測で「note ID」の下に
    「joyous_fenne1522」とだけ読めた）。文の中の英数字は拾わない。OCR は同じ ID
    を「joyous」「fenne1522」と _ で割って読むこともあったので、同じ行で隣り
    合う ID の形のかたまりは _ でつないだものも拾う。
    """
    if prefix == "":
        return _bare_handles(boxes)
    if prefix == "@":
        pattern = _HANDLE
    else:
        pattern = re.compile(
            re.escape(prefix.replace(" ", "")) + r"([A-Za-z0-9_]{1,30})", re.IGNORECASE)
    out: list[str] = []
    for box in boxes:
        if region is not None and area == "left_bottom":
            if box.x > region.x + region.w * 0.35 or box.y < region.y + region.h * 0.6:
                continue
        for found in pattern.findall(box.text.replace(" ", "")):
            if found not in out:
                out.append(found)
    return out


def _bare_handles(boxes) -> list[str]:
    """文字のかたまり全体が ID の形のものを拾い、同じ行で隣り合うものはつなぐ。"""
    tokens = sorted((b for b in boxes if _BARE_HANDLE.match(b.text.replace(" ", ""))),
                    key=lambda b: (b.y, b.x))
    out: list[str] = []
    run: list = []

    def flush() -> None:
        if len(run) > 1:
            joined = "_".join(b.text.replace(" ", "") for b in run)
            if joined not in out:
                out.append(joined)
        run.clear()

    for box in tokens:
        text = box.text.replace(" ", "")
        if text not in out:
            out.append(text)
        if run:
            last = run[-1]
            same_line = abs((box.y + box.h / 2) - (last.y + last.h / 2)) <= max(box.h, last.h) / 2
            near = 0 <= box.x - (last.x + last.w) <= max(box.h, last.h) * 2
            if not (same_line and near):
                flush()
        run.append(box)
    flush()
    return out


def _same_handle(expected: str, seen: list[str], *, underscore: bool = True) -> bool:
    """``underscore=False`` は _ を見ない（OCR が _ を落とす・割り目にする note の ID）。"""
    def key(text: str) -> str:
        text = text.lower().translate(_LOOKALIKE)
        return text if underscore else text.replace("_", "")

    return any(key(token) == key(expected) for token in seen)


# ---------------------------------------------------------------------------
# 投稿が載ったかの確かめ（verify_posted、D-065）
# ---------------------------------------------------------------------------

# 本文の書き出しを何文字まで照らすか。長いと画面で折り返して 1 行に収まらない。
POSTED_HEAD = 16
# 「いまの投稿」とみなす古さ（分）。投稿してから確かめるまでの余裕。
RECENT_MINUTES = 5
_URL = re.compile(r"(?:https?://|www\.)\S+")
# OCR が時刻の数字を読み違える字だけを寄せる（59s → 59S、1m → lm）。
_DIGITISH = str.maketrans({"o": "0", "l": "1", "i": "1", "|": "1"})
_AGO = re.compile(r"^([0-9]{1,2})(s|秒|m|分)$")
_NOW = ("now", "たった今", "今")
_SEPARATORS = re.compile(r"[\s・·•,]+")
# 本文の 1 行目と交ぜて読んだ箱の頭の時刻（「12m浮かべて、」）。
_AGO_LEAD = re.compile(r"^([0-9]{1,2})(s|秒|m|分)(?![a-z])")
_NOW_LEAD = re.compile(r"^(?:now|たった今)(?![a-z])")
# 時刻の字と本文の字を、x の順に交ぜて読んだ箱（実測 2026-11-09 19:24、検索の
# 最新の投稿:「7法分案が、」= 7分 + 法案が、「n法o案wが、」= now + 法案が、）。
# 時刻の字の間に本文の字が 1〜2 字はさまる。数字は読み違えた l・| も 1 とみる
# （英文の "is" を 1 秒と読まないよう、i は数字にしない）。
_MIXED = r"(?:\S{0,2}?)"
_AGO_MIXED = re.compile(
    rf"^([0-9l|]){_MIXED}([0-9l|])?{_MIXED}(s|秒|m|分)(?![a-z])")
_NOW_MIXED = re.compile(rf"^n{_MIXED}o{_MIXED}w(?![a-z])")
_TAIMA_MIXED = re.compile(rf"^た{_MIXED}っ{_MIXED}た{_MIXED}今")
# 書き出しの字のうち、この割合が順に読めれば「載っている」とみなす。
POSTED_SHARE = 0.8
# 書き出しを探す幅（行）。名前の行・本文の 1 行目・折り返した 2 行目。
POSTED_ROWS = 3
# 投稿の欄の幅（px、実測で 520 ほど）。右の欄や知らせの窓の字を交ぜない。
POSTED_COLUMN = 560
# 見つけた投稿を開き直す回数。違う投稿・前の似た投稿を開いたら、一覧に戻って
# もう一度押す。P61 の5ページ（検索1＋開く2＋戻る2）に収まる2回まで。3回目の
# 開き直しは6ページ目になるため、上限に当たる前にここで止める（D-090、P61）。
OPEN_TRIES = 2
# 投稿の URL の ID（Snowflake）に入っている時刻の基点（ミリ秒、X の決まり）。
X_EPOCH_MS = 1288834974657
# 「今回の投稿」とみなす、実行の始まりより前の余裕（秒）。PC と X の時計の
# ずれの分。投稿は実行の始まりから数秒あとに出るので、前の投稿は入らない
# （にっちは 30 秒おきに出すので、それより短くする。D-090）。
POSTED_SKEW = 15
# 投稿の一覧を下へ送って探す回数と、1 回に送る量（ノッチ）。投稿は 1 画面に
# 収まらない。固定した投稿やリポストが上にあると、新しい投稿が折り返しの
# 下に隠れる（2026-11-10 07:34 実測: プロフィールの先頭は 2025-03-25 の
# 固定投稿で、その日の投稿は画面の外だった）。送り切ったら上へ戻る。
POSTED_SCROLLS = 4
POSTED_SCROLL_NOTCHES = 3
# 投稿のページの URL。問い合わせ（?s=20 など）は落とす。
_STATUS = re.compile(r"https://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,30})/status/"
                     r"([0-9]{5,25})/?(?:[?#].*)?", re.IGNORECASE)


# OCR が取り違える字を 1 つに寄せる（D-090）。実測 2026-11-15:「ボジョレー」を
# 「ホジ」「コ」「レー」、「二礼二拍手」を「ニ礼ニ抱手」、「なぜ」を「なせ」、
# 「｜」を「ー」と読んだ。濁点・半濁点は落とし、小さい字は大きい字にし、
# 記号（句読点・｜・/・？）は数えない。両方を同じに寄せてから比べる。
_FOLD = str.maketrans({
    "ニ": "二", "ロ": "口", "ー": "一", "―": "一", "−": "一", "—": "一", "-": "一",
    "カ": "力", "エ": "工", "ハ": "八", "タ": "夕", "ト": "卜", "ヘ": "へ",
    "ぁ": "あ", "ぃ": "い", "ぅ": "う", "ぇ": "え", "ぉ": "お", "っ": "つ",
    "ゃ": "や", "ゅ": "ゆ", "ょ": "よ", "ゎ": "わ",
    "ァ": "ア", "ィ": "イ", "ゥ": "ウ", "ェ": "エ", "ォ": "オ", "ッ": "ツ",
    "ャ": "ヤ", "ュ": "ユ", "ョ": "ヨ", "ヮ": "ワ",
    "o": "0", "l": "1", "i": "1",
})


def _fold(text: str) -> str:
    """書き出しを比べるための形。読み違えやすい字を寄せ、記号を落とす。"""
    plain = unicodedata.normalize("NFKD", normalize(text))
    # 濁点・半濁点（NFKD で分かれた結合文字 M）と記号（P・S）・空白（Z）を落とす
    kept = "".join(ch for ch in plain if unicodedata.category(ch)[0] not in "PSZM")
    return unicodedata.normalize("NFKC", kept).translate(_FOLD).translate(_FOLD)


def status_time(url: str) -> float | None:
    """投稿の URL の ID に入っている、投稿の時刻（UNIX 秒）。読めなければ None。

    X の投稿の ID は Snowflake で、上位のビットが投稿のミリ秒の時刻（D-090）。
    画面の「2分」「now」は本文と交ぜて読まれて崩れる（実測 2026-11-13:
    「、6分今日13日から…」）が、ID は崩れない。
    """
    found = _STATUS.fullmatch(str(url or "").strip())
    if not found:
        return None
    return ((int(found.group(2)) >> 22) + X_EPOCH_MS) / 1000.0


def _readable(ch: str) -> bool:
    """OCR が字として読めるもの。絵文字・異体字セレクタ・結合文字は読めない。"""
    if ch.isspace():
        return True
    return unicodedata.category(ch) not in ("So", "Sk", "Cs", "Co", "Cn", "Cf", "Mn", "Cc")


def posted_head(text: str, size: int = POSTED_HEAD) -> str:
    """本文の書き出しのうち、画面の文字で照らせる部分（無ければ空）。

    URL は X が短く書き換えるので使わない。絵文字は OCR が読めないので、
    そこで区切る。区切ったうち最初の、2 文字以上ある塊を size 文字まで。
    """
    for line in str(text).splitlines():
        for piece in _URL.split(line):
            run: list[str] = []
            for ch in piece + "\uffff":  # 番兵（読めない字として塊を閉じる）
                if ch != "\uffff" and _readable(ch):
                    run.append(ch)
                    continue
                chunk = " ".join("".join(run).split())
                if len(chunk.replace(" ", "")) >= 2:
                    return chunk[:size].rstrip()
                run = []
    return ""


def _recent_token(token: str) -> bool:
    """かたまり 1 つが「いま」の時刻か。"""
    if token in _NOW or _NOW_LEAD.match(token):
        return True
    head, unit = token[:-1], token[-1:]
    # 読み違えた数字（1m → lm）を寄せるのは、数字があるか 1 字の l だけ。
    # 英文の "is" を 1 秒と読まない
    found = (_AGO.match(head.translate(_DIGITISH) + unit)
             if re.search(r"[0-9]", head) or head in ("l", "|") else None)
    if not found:
        # 本文の 1 行目と交ぜて読んだ箱（「12m浮かべて、」）。字の読み違いまでは
        # 寄せない（英文の "is" を 1 秒と読まない）。数字で始まるときだけ
        found = _AGO_LEAD.match(token)
    if not found:
        # 時刻の字の間に本文の字がはさまった箱（実測 2026-11-09:「7法分案が、」
        # 「n法o案wが、」）。時刻の字は頭から 1〜2 字おきに出てくる
        mixed = _AGO_MIXED.match(token)
        if mixed:
            number = (mixed.group(1) + (mixed.group(2) or "")).translate(_DIGITISH)
            return (mixed.group(3) in ("s", "秒")
                    or int(number) <= RECENT_MINUTES)
        return bool(_NOW_MIXED.match(token) or _TAIMA_MIXED.match(token))
    return found.group(2) in ("s", "秒") or int(found.group(1)) <= RECENT_MINUTES


def _recent(texts: Sequence[str]) -> bool:
    """時刻の表示が「いま」か（now・N 秒・RECENT_MINUTES 分以内）。"""
    for text in texts:
        for token in _SEPARATORS.split(unicodedata.normalize("NFKC", text).strip()):
            token = token.strip(".。").lower()
            if token and _recent_token(token):
                return True
    return False


def _in_order(head: str, text: str) -> int:
    """``head`` の字のうち、``text`` の中に**順に**読める字の数（最長共通部分列）。

    間に別の字が交ざってもよく、読み違えた字はそこだけ数えない。
    """
    if not head or not text:
        return 0
    row = [0] * (len(text) + 1)
    for ch in head:
        prev = 0
        for j, other in enumerate(text, start=1):
            keep = row[j]
            row[j] = prev + 1 if ch == other else max(row[j], row[j - 1])
            prev = keep
    return row[-1]


def _needed(head: str) -> int:
    """書き出しのうち、順に読めなければならない字の数。"""
    n = len(head)
    return n if n <= 3 else max(3, math.ceil(n * POSTED_SHARE))


def _head_windows(boxes: Sequence[Box], head: str):
    """書き出しの読める、数行ずつの幅。(その幅の箱, 順に読めた字の数) を上から。

    X の投稿は名前・@ID・時刻の行と本文の 1 行目が近く、Windows OCR は 2 つを
    1 つの箱に交ぜて読む（実測 2026-10-30・31:「openceo考えごとを@0PenCe02025
    星のように宇宙へ・」「12m浮かべて、」）。書き出しが箱 1 つに続けて読めるとは
    限らないので、ある箱から右へ投稿の欄の幅・下へ POSTED_ROWS 行をつないだ字の
    中に、書き出しの字が順に並んでいるかで見る。欄の外（右の欄・知らせの窓）の
    字は交ぜない。
    """
    target = _fold(head) or normalize(head)
    need = _needed(target)
    chars = set(target)
    tried: set[tuple[int, ...]] = set()
    for anchor in sorted(boxes, key=lambda b: (b.y, b.x)):
        if not set(_fold(anchor.text)) & chars and "@" not in anchor.text:
            continue
        near = [b for b in boxes if b.y >= anchor.y - 2
                and anchor.x - 60 <= b.x <= anchor.x + POSTED_COLUMN]
        span = [box for row in group_rows(near)[:POSTED_ROWS] for box in row.boxes]
        key = tuple(sorted(id(b) for b in span))
        if key in tried:
            continue
        tried.add(key)
        got = _in_order(target, "".join(_fold(b.text) for b in span))
        if got >= need:
            yield span, got


def head_seen(screen: Screen, region: Region | None, head: str) -> bool:
    """画面のどこかに、書き出しが順に読めるか（開いた投稿のページで使う）。"""
    scoped = screen.within(region) if region is not None else screen
    return any(True for _ in _head_windows(scoped.boxes, head))


def _linkish(text: str) -> bool:
    """押すと別のページへ移る字（@ID・#タグ・URL）。"""
    return bool(re.search(r"[@#＠＃]|https?:|www[.]|[.](?:com|jp|net|org|co)(?![a-z])",
                          text, re.I))


def _same_posted_handle(expected: str, seen: list[str]) -> bool:
    """投稿の見出しの @ID が ``expected`` か。

    OCR は名前・@ID・時刻の行と本文の 1 行目を交ぜて読む。そのとき本文の数字が
    @ID の直後につく（実測 2026-11-09:「@morusukochan8%から」= @morusukochan +
    本文の 8%）。**数字だけ**は本文の書き出しと重なって見えるので切り落として
    比べる。英字と _ は別の ID の字なので、そのまま比べる（@moru は @moru_novel
    ではない、D-063）。
    """
    def key(text: str) -> str:
        return text.lower().translate(_LOOKALIKE)

    target = key(expected)
    for token in seen:
        got = key(token)
        if got == target:
            return True
        # 後ろの数字は、寄せる**前**の字で見る。寄せると本文の「1」が「l」になり、
        # 「@morusukochan1%にする…」の @ID を落としていた（実測 2026-11-13、D-090）
        if got.startswith(target) and token[len(target):].isdigit():
            return True
    return False


def posted_candidates(screen: Screen, region: Region | None, head: str, handle: str = "",
                      recent: bool = True) -> tuple[bool, list[tuple[Box | None, bool]]]:
    """画面にある、書き出しが ``head`` の ``handle`` の投稿。

    返すのは (書き出しの読める字はあった, [(押す箱, 時刻が「いま」と読めたか)])。
    並びは、時刻が「いま」と読めたものが先、あとは上から（新しい順）。
    書き出しの読める幅の 1 行目と、その少し上（名前・@ID・時刻が並ぶ行）を
    見て、@ID と時刻を確かめる。``recent=False`` なら時刻は見ない（どれも True）。
    押す箱は本文の字で、@ID・#タグ・URL ではないもの。
    """
    scoped = screen.within(region) if region is not None else screen
    seen = False
    found: list[tuple[float, bool, Box | None]] = []
    posts: set[int] = set()
    for span, _got in _head_windows(scoped.boxes, head):
        seen = True
        first = min(span, key=lambda b: (b.y, b.x))
        top = min(b.y for b in span if b.y <= first.y1)
        # 横の範囲は 1 行目の**左端**から。y が 1px 上の右の箱（交ぜて読んだ時刻
        # 「、6分今日13日から…」）を基にすると、左の @ID の箱が範囲の外に出て、
        # 載った投稿を「@ID が無い」で落としていた（実測 2026-11-13、D-090）
        left = min(b.x for b in span if b.y <= first.y1)
        reach = max(first.h, 12) * 3
        above = [b for b in scoped.boxes
                 if top - reach <= b.y and b.y <= first.y1
                 and left - 120 <= b.x <= left + 900]
        header = [b for b in above if handles_in([b], None, "anywhere")]
        if handle:
            header = [b for b in header
                      if _same_posted_handle(handle, handles_in([b], None, "anywhere"))]
        if handle and not header:
            continue
        # 同じ投稿を、別の箱から始めた幅で 2 度数えない（@ID の箱で見分ける）
        mark = id(min(header, key=lambda b: (b.y, b.x))) if header else int(top) // 40
        if mark in posts:
            continue
        posts.add(mark)
        fresh = _recent([b.text for b in above]) if recent else True
        # 押すのは本文のいちばん上の字。リンクの札（記事の題名）は本文より下にある
        line = min((b.cy for b in header), default=top)
        body = [b for b in span if b.cy > line + 3 and not _linkish(b.text)
                and len(normalize(b.text)) >= 2]
        found.append((top, fresh, min(body, key=lambda b: (b.y, b.x), default=None)))
    found.sort(key=lambda item: (not item[1], item[0]))
    return seen, [(box, fresh) for _top, fresh, box in found]


def find_posted(screen: Screen, region: Region | None, head: str, handle: str = "",
                recent: bool = True) -> tuple[bool, bool, Box | None]:
    """画面に、書き出しが ``head`` の「いまの投稿」があるか。

    返すのは (確かめられた, 書き出しの読める字はあった, 投稿を開くために押す箱)。
    ``recent`` なら、時刻が「いま」と読めた投稿だけを確かめられたとする。
    """
    seen, found = posted_candidates(screen, region, head, handle, recent)
    for box, fresh in found:
        if fresh:
            return True, True, box
    return False, seen, None


def posted_in(screen: Screen, region: Region | None, head: str,
              handle: str = "") -> tuple[bool, bool]:
    """画面に、書き出しが ``head`` の「いまの投稿」があるか。

    返すのは (確かめられた, 書き出しの一致する字はあった)。
    """
    confirmed, matched, _box = find_posted(screen, region, head, handle)
    return confirmed, matched


def status_url(seen: str, handle: str) -> str:
    """アドレス欄が ``handle`` の投稿のページなら、その URL（x.com の形に寄せる）。"""
    found = _STATUS.fullmatch(str(seen or "").strip())
    if not found or found.group(1).lower() != handle.lower():
        return ""
    return f"https://x.com/{handle}/status/{found.group(2)}"
