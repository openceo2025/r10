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

import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Sequence

from r10 import layout
from r10.matching import Intent, MatchPolicy, MatchResult, MatchStatus, find, snap
from r10.normalize import to_minutes, to_number
from r10.types import FULL_SCREEN, Region, Screen
from r10.variables import Context, VariableError, expand, expand_deep

VERBS = (
    "launch", "window", "click", "click_near", "click_cell", "type", "paste",
    "key", "wait", "wait_gone", "scroll", "scroll_until", "read", "verify",
    "confirm", "sleep", "uses",
)
MODIFIERS = (
    "say", "timeout", "retry", "optional", "in_section", "until",
    "when_visible", "unless_visible",
)
# `window` is both a verb and a modifier; the parser decides by context.
LOCATOR_KEYS = ("text", "in_section", "until", "occurrence")
CELL_KEYS = (
    "in_row", "column", "right_of", "left_of", "in_section", "until", "expect",
    "as", "occurrence", "side", "offset",
)
DEFAULT_TIMEOUT = 10.0
POLL_INTERVAL = 0.4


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
    source: str = ""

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


def _as_steps(raw: Any, source: str) -> list[Step]:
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
        steps.append(Step(verb, entry[verb], modifiers, i, source))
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
        steps=_as_steps(data.get("steps"), file.name),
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
            out.append(child)
    for i, step in enumerate(out, start=1):
        step.index = i
    return out


# ---------------------------------------------------------------------------
# Static validation — everything checkable without a screen
# ---------------------------------------------------------------------------


def _check_locator(value: Any, where: str, out: list[Diagnostic]) -> None:
    if isinstance(value, (str, list)):
        return
    if isinstance(value, dict):
        unknown = set(value) - set(LOCATOR_KEYS)
        if unknown:
            out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))
        if "text" not in value:
            out.append(Diagnostic("error", "text がありません", where))
        return
    out.append(Diagnostic("error", f"文字列か辞書である必要があります: {value!r}", where))


def _check_cell(spec: Any, where: str, out: list[Diagnostic]) -> None:
    if not isinstance(spec, dict):
        out.append(Diagnostic("error", f"辞書である必要があります: {spec!r}", where))
        return
    unknown = set(spec) - set(CELL_KEYS)
    if unknown:
        out.append(Diagnostic("error", f"不明なキー: {', '.join(sorted(unknown))}", where))
    if not any(k in spec for k in ("in_row", "right_of", "left_of")):
        out.append(
            Diagnostic("error", "in_row / right_of / left_of のいずれかが必要です", where)
        )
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


def validate(scenario: Scenario, steps: Sequence[Step] | None = None) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    items = list(steps if steps is not None else scenario.steps)

    if not scenario.outputs:
        out.append(
            Diagnostic(
                "warning",
                "outputs がありません。何も返さない自動化は Capability になれません"
                "（SPEC.md §1）",
            )
        )

    for step in items:
        where = step.label
        unknown = set(step.modifiers) - set(MODIFIERS) - {"window"}
        if unknown:
            out.append(
                Diagnostic("error", f"不明な修飾子: {', '.join(sorted(unknown))}", where)
            )

        if step.verb in ("click", "wait", "wait_gone", "scroll_until"):
            _check_locator(step.argument, where, out)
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
                    _check_cell(spec, f"{where} / read.{name}", out)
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
        if step.verb == "read" and isinstance(step.argument, dict)
        for name in step.argument
    }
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
    ) -> None:
        self.eyes = eyes
        self.hands = hands
        self.dry = dry
        self.step_mode = step_mode
        self.assume_yes = assume_yes
        self.confirm = confirm or default_confirm
        self.ask = ask
        self.log = log or (lambda _: None)
        self.clock = clock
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
        # 狙っている窓。手を出す前に毎回これが前面にあるか確かめる。
        self.window_handle: int | None = None
        self.window_title: str = ""
        self.capture_region: Region | None = None
        self.reads: dict[str, Any] = {}
        self.ctx = Context(ask=ask)
        self._default_section: Any = None
        self._default_until: Any = None

    # -- helpers ------------------------------------------------------------

    def _look(self, fresh: bool = False) -> Screen:
        # 見るときも窓を確かめる。覆われた窓の矩形を撮ると、別のアプリの
        # ピクセルを読んで「文字が見つかりません」と報告してしまう。的外れな
        # 失敗を 30 秒待ってから出すより、その場で理由を言う方がいい。
        problem = self._window_guard()
        if problem:
            raise StepFailure("✗ " + problem, reason="wrong_window")
        return self.eyes.look(self.capture_region, fresh=fresh)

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
        screen = self._look()
        region = self._scope(step, screen, spec.get("in_section"), spec.get("until"))
        where = f"read.{name}"

        if "in_row" in spec:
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
                                   f"{spec.get('column')!r}）", detail, region),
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

        win.launch(str(target))
        # 起動すると前面が変わる。次の window: で掴み直すまで、窓の見張りは外す。
        self.window_handle = None
        self.hands.guard = None
        self.eyes.blink()
        return str(target)

    def _do_window(self, step: Step) -> str:
        from r10 import window as win

        title = expand(step.argument, self.ctx)
        deadline = self.clock() + step.timeout
        info = None
        while True:
            info = win.find_window(str(title))
            if info is not None or self.clock() >= deadline:
                break
            self.sleeper(POLL_INTERVAL)
        if info is None:
            titles = "\n".join(f"      「{w.title}」" for w in win.list_windows()[:12])
            raise StepFailure(
                f"✗ {step.label}: ウィンドウ「{title}」が見つかりません\n"
                f"  開いているウィンドウ:\n{titles or '      (なし)'}",
                reason="not_found",
            )
        if self.activate_windows and not self.dry:
            # Re-read the rectangle: a restored window is not where a minimised
            # one said it was.
            info = win.activate(info)
            self.window_handle = info.handle
            self.window_title = info.title
            self.hands.guard = self._window_guard
        self.capture_region = info.region
        self.eyes.blink()
        return f"{info.title}  {info.region}"

    def _do_click(self, step: Step) -> str:
        box, _ = self._require(step, step.argument, f"click {step.argument!r}")
        x, y = box.center
        if self.dry:
            return f"解決: 「{box.text}」 ({x}, {y})"
        self.hands.click(x, y)
        self.eyes.blink()
        return f"「{box.text}」 ({x}, {y})"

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
                describe(step, f"click_cell（行 {spec.get('in_row')!r}）", detail, region),
                reason=result.status.value,
            )
        x, y = result.click_point
        self.hands.click(x, y)
        self.eyes.blink()
        return f"セル ({x}, {y})"

    def _do_type(self, step: Step) -> str:
        text = str(expand(step.argument, self.ctx))
        self.hands.type_text(text)
        self.eyes.blink()
        return repr(text)

    def _do_paste(self, step: Step) -> str:
        text = str(expand(step.argument, self.ctx))
        self.hands.paste(text)
        self.eyes.blink()
        return repr(text)

    def _do_key(self, step: Step) -> str:
        combo = str(expand(step.argument, self.ctx))
        self.hands.key(combo)
        self.eyes.blink()
        return combo

    def _wait_for(self, step: Step, value: Any, *, gone: bool) -> str:
        deadline = self.clock() + step.timeout
        last: MatchResult | None = None
        region: Region | None = None
        while True:
            result, region, _ = self._find(step, value, fresh=True)
            last = result
            if result.ok != gone:
                return f"{'消えました' if gone else '見つかりました'}"
            if self.clock() >= deadline or self.dry:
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

    def _do_scroll(self, step: Step) -> str:
        spec = step.argument if isinstance(step.argument, dict) else {"amount": step.argument}
        direction = spec.get("direction", "down")
        amount = int(spec.get("amount", 3))
        self.hands.scroll(direction, amount)
        self.eyes.blink()
        return f"{direction} x{amount}"

    def _do_scroll_until(self, step: Step) -> str:
        limit = int(step.modifiers.get("retry", 12)) or 12
        for attempt in range(limit):
            result, _, _ = self._find(step, step.argument, fresh=True)
            if result.ok:
                return f"{attempt} 回スクロールして見つかりました"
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

    def _do_read(self, step: Step) -> str:
        got: dict[str, Any] = {}
        for name, spec in step.argument.items():
            got[name] = self._read_cell(step, name, spec)
        self.reads.update(got)
        self.ctx.reads.update(got)
        return ", ".join(f"{k}=「{v}」" for k, v in got.items())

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
        outcomes: list[StepOutcome] = []
        ok = True

        default_window = scenario.options.get("window")
        if default_window and not self.dry:
            try:
                self._do_window(Step("window", default_window, {"say": "既定のウィンドウ"}, 0))
            except StepFailure as exc:
                self.log(str(exc))

        for step in steps:
            started = self.clock()
            try:
                status, detail = self._execute(step)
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
                        StepOutcome(step, Status.FAILED, str(exc), self.clock() - started)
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
        """人に問いかけたあとなど、意図的に前面を渡した場面から戻る。"""
        if self.window_handle is None or self.dry:
            return
        from r10 import window as win

        info = win.find_window(self.window_title)
        if info is not None and info.handle == self.window_handle:
            try:
                win.activate(info)
            except win.WindowError:
                pass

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
                return self._dispatch(step)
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
        if verb == "click_near":
            return Status.OK, self._do_click_near(step)
        if verb == "click_cell":
            return Status.OK, self._do_click_cell(step)
        if verb == "type":
            return Status.OK, self._do_type(step)
        if verb == "paste":
            return Status.OK, self._do_paste(step)
        if verb == "key":
            return Status.OK, self._do_key(step)
        if verb == "scroll":
            return Status.OK, self._do_scroll(step)
        if verb == "scroll_until":
            return Status.OK, self._do_scroll_until(step)
        raise StepFailure(f"✗ {step.label}: 未実装の動詞です: {verb}", reason="internal")
