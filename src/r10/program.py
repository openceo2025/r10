"""上位層のインタプリタ — 変数・条件・繰り返しだけを担う層。

書き方は **Python の部分集合**にしてある。新しい文法を覚えさせるより、ChatGPT が
既に完璧に書ける文法を狭める方が、精度もトークン効率も上だからだ。

    \"\"\"日次処理

    @schedule 毎日 09:00
    @input 対象日 = 今日
    @output 状態
    \"\"\"

    ログイン()
    結果 = 日次計算(日付=対象日)

    if 結果.状態 != "本確":
        エラー記録(理由=結果.状態)

本物の Python としては実行しない。``ast`` で構文木にして、**許可した節点だけ**を
解釈する。import も式評価も通らないので、シナリオが何でもできてしまうことはない。

呼べるのは直下の子だけ（``r10.studio.model`` を参照）。名前で探しに行かないので、
ここでの名前解決はフォルダを 1 段見るだけで終わる。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from r10.control import Aborted, Control
from r10.studio.model import Program, Ref, Workspace
from r10.variables import format_date, shift

# while と関数定義を入れないので、繰り返しは必ず有限。回数の上限は保険。
DEFAULT_LIMIT = 100

ALLOWED_STATEMENTS = (ast.Expr, ast.Assign, ast.If, ast.For, ast.Pass)
ALLOWED_EXPRESSIONS = (
    ast.Call, ast.Name, ast.Attribute, ast.Constant, ast.Compare, ast.BoolOp,
    ast.UnaryOp, ast.List, ast.Tuple, ast.JoinedStr, ast.FormattedValue,
)
COMPARISONS = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}
REFUSED = {
    ast.While: "while は使えません。繰り返しは for だけです（必ず終わるように）",
    ast.Import: "import は使えません",
    ast.ImportFrom: "import は使えません",
    ast.FunctionDef: "関数定義は使えません。処理を分けたいなら子プログラムにしてください",
    ast.ClassDef: "クラス定義は使えません",
    ast.Lambda: "lambda は使えません",
    ast.Try: "try は使えません。止まった理由は「要対応」に積まれます",
    ast.With: "with は使えません",
    ast.ListComp: "内包表記は使えません。for で書いてください",
    ast.DictComp: "内包表記は使えません",
    ast.SetComp: "内包表記は使えません",
    ast.GeneratorExp: "内包表記は使えません",
}


class ProgramError(Exception):
    """プログラムの書き方か、実行の結果が受け入れられない。"""

    def __init__(self, message: str, line: int | None = None, where: str = ""):
        super().__init__(message)
        self.line = line
        self.where = where

    def __str__(self) -> str:
        head = f"{self.where}" if self.where else ""
        if self.line:
            head += f" {self.line} 行目"
        return (head + ": " if head else "") + super().__str__()


class InputMissing(ProgramError):
    """入力が決まらず、**始める前に**止めた（D-067）。

    ``why`` は人に見せる理由（「x のアカウントが 1 つも登録されていません
    （見た場所: …）」など）。実行のあとの「済んだか」「なぜ済んでいないか」は
    判定器に聞かない——画面にはまだ何もしていない。
    """

    def __init__(self, name: str, why: str = "", where: str = ""):
        super().__init__(f"入力「{name}」が決まりませんでした" + (f"。{why}" if why else ""),
                         where=where)
        self.name = name
        self.why = why


class NoOutput:
    """出力を持たない実行要素（Action-only element）を呼んだ結果（D-070）。

    ``窓を最大化する()`` と文として呼ぶのは正しい。``結果 = 窓を最大化する()``
    のように**値として使おうとしたら**、使い方の誤りとして止める——黙って空の
    値を渡すと、その先の ``結果.状態`` で何が悪いのか分からない。
    """

    def __init__(self, name: str):
        self.name = name

    def refusal(self) -> str:
        return (f"「{self.name}」には出力がありません。戻り値を使わず、\n"
                f"  {self.name}()\nのように呼び出してください")


def declared_outputs(folder: Path) -> list[str] | None:
    """実行要素（element.yaml）が宣言している outputs の名前。読めなければ None。"""
    import yaml

    try:
        data = yaml.safe_load((Path(folder) / "element.yaml").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 読めないものは、宣言があるとみなす（止めない）
        return None
    if not isinstance(data, dict):
        return None
    outputs = data.get("outputs")
    return list(outputs) if isinstance(outputs, dict) else []


class Record:
    """実行要素やプログラムが返した値。``結果.状態`` と書くためのもの。"""

    def __init__(self, values: dict[str, Any]):
        self._values = dict(values)

    def __getattr__(self, name: str) -> Any:
        try:
            return self._values[name]
        except KeyError:
            known = "、".join(self._values) or "（何も返していません）"
            raise ProgramError(
                f"「{name}」は返り値にありません。あるのは: {known}") from None

    def __getitem__(self, name: str) -> Any:
        return self.__getattr__(name)

    def __contains__(self, name: str) -> bool:
        return name in self._values

    def __iter__(self):
        return iter(self._values.values())

    def keys(self):
        return self._values.keys()

    def __repr__(self) -> str:
        inner = ", ".join(f"{k}={v!r}" for k, v in self._values.items())
        return f"{{{inner}}}"


# ---------------------------------------------------------------------------
# 組み込み
# ---------------------------------------------------------------------------

_OFFSET = re.compile(r"^(今日|昨日|明日)(?:\s*([+-])\s*(\d+)\s*(日|週|月|年))?$")
_UNIT = {"日": "d", "週": "w", "月": "M", "年": "y"}


@dataclass(frozen=True)
class AskFor:
    """既定値の代わりに「人に聞く」印。``@input 本文 = 聞く`` など（D-063）。

    ``kind`` は聞き方:
        text     文章を聞く（書くか話す）
        account  登録したアカウントから選ぶ（``arg`` は x / youtube …）
    渡されていれば聞かない——Publisher から届いた依頼は全部そろっている。
    """

    kind: str
    arg: str = ""

    def __str__(self) -> str:  # ログに出るとき
        return f"（聞く: {self.kind}{' ' + self.arg if self.arg else ''}）"


_ACCOUNT = re.compile(r"^アカウント\(\s*([a-z]+)\s*\)$")


def default_value(text: str, now: datetime) -> Any:
    """``@input 対象日 = 今日`` の右側を値にする。

    日本語の日付語だけを特別扱いし、それ以外はそのまま文字列。上位層に式評価を
    持ち込まないための割り切り。``聞く`` と ``アカウント(x)`` は値ではなく
    「走らせるときに人に聞く」印（:class:`AskFor`）。
    """
    text = text.strip()
    if text == "聞く":
        return AskFor("text")
    account = _ACCOUNT.match(text)
    if account:
        return AskFor("account", account.group(1))
    if text.startswith(("'", '"')) and text[-1:] == text[:1]:
        return text[1:-1]
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    match = _OFFSET.match(text)
    if match:
        word, sign, amount, unit = match.groups()
        base = now
        if word == "昨日":
            base = base - timedelta(days=1)
        elif word == "明日":
            base = base + timedelta(days=1)
        if sign:
            base = shift(base, sign, int(amount), _UNIT[unit])
        return base.date()
    return text


def as_text(value: Any, fmt: str | None = None) -> str:
    if isinstance(value, (date, datetime)):
        moment = (value if isinstance(value, datetime)
                  else datetime.combine(value, datetime.min.time()))
        return format_date(moment, fmt)
    return "" if value is None else str(value)


# ---------------------------------------------------------------------------
# 実行
# ---------------------------------------------------------------------------


def _without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        return body[1:]
    return body


@dataclass
class Call:
    """実行要素を 1 つ動かす、という依頼。実際に動かすのは呼び出し側。"""

    name: str
    folder: Path
    inputs: dict[str, Any]


RunElement = Callable[[Call], dict[str, Any]]


@dataclass
class Interpreter:
    workspace: Workspace
    run_element: RunElement
    control: Control = field(default_factory=Control)
    ask: Callable[[str, Any], Any] | None = None
    log: Callable[[str], None] = lambda _message: None
    now: datetime = field(default_factory=datetime.now)
    depth_limit: int = 8

    def run(self, program: Program, inputs: dict[str, Any] | None = None,
            _depth: int = 0) -> dict[str, Any]:
        if _depth > self.depth_limit:
            raise ProgramError(f"入れ子が深すぎます（{self.depth_limit} 段まで）",
                               where=program.address)

        tree = self._parse(program)
        env = self._inputs(program, inputs or {})
        self.log(f"run    {program.address}  " +
                 "  ".join(f"{k}={v}" for k, v in env.items()))

        budget = [program.limit or DEFAULT_LIMIT]
        # 先頭の docstring はメタ情報であって手順ではない。数に入れると、
        # 何もしないうちから丸が 1/N だけ満ちる（D-038）。
        self._block(_without_docstring(tree.body), env, program, budget, _depth)

        outputs = {}
        for name in self._outputs(program):
            if name not in env:
                raise ProgramError(f"@output の「{name}」が最後まで作られていません",
                                   where=program.address)
            outputs[name] = env[name]
        return outputs

    # -- 準備 ---------------------------------------------------------------

    def _parse(self, program: Program) -> ast.Module:
        try:
            source = program.file.read_text(encoding="utf-8")
        except OSError as exc:
            raise ProgramError(f"読めません: {exc}", where=program.address) from exc
        try:
            return ast.parse(source, filename=str(program.file))
        except SyntaxError as exc:
            raise ProgramError(f"書き方が正しくありません: {exc.msg}",
                               line=exc.lineno, where=program.address) from exc

    def _inputs(self, program: Program, given: dict[str, Any]) -> dict[str, Any]:
        env: dict[str, Any] = {}
        for spec in program.inputs:
            name, _sep, default = (part.strip() for part in
                                   spec.partition("="))
            value = default_value(default, self.now) if default else None
            if name in given:
                env[name] = given[name]
            elif default and not isinstance(value, AskFor):
                env[name] = value
            elif self.ask is not None:
                try:
                    answer = self.ask(name, value)
                except InputMissing as exc:
                    exc.where = exc.where or program.address
                    raise
                if answer is None or answer == "":
                    raise InputMissing(name, where=program.address)
                env[name] = answer
            else:
                raise ProgramError(
                    f"入力「{name}」が渡されていません", where=program.address)
        for name, value in given.items():
            env.setdefault(name, value)
        return env

    @staticmethod
    def _outputs(program: Program) -> list[str]:
        text = program.file.read_text(encoding="utf-8") if program.file.exists() else ""
        return re.findall(r"^@output\s+(\S+)", text, re.MULTILINE)

    # -- 文 -----------------------------------------------------------------

    def _block(self, body: list[ast.stmt], env: dict, program: Program,
               budget: list[int], depth: int) -> None:
        self.control.enter(len(body) or 1)
        try:
            for index, node in enumerate(body):
                self.control.checkpoint()
                self._statement(node, env, program, budget, depth)
                self.control.advance(index + 1)
        finally:
            self.control.leave()

    def _statement(self, node: ast.stmt, env: dict, program: Program,
                   budget: list[int], depth: int) -> None:
        refusal = REFUSED.get(type(node))
        if refusal:
            raise ProgramError(refusal, node.lineno, program.address)
        if not isinstance(node, ALLOWED_STATEMENTS):
            raise ProgramError(f"ここでは使えない書き方です: {type(node).__name__}",
                               node.lineno, program.address)

        if isinstance(node, ast.Pass):
            return

        if isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Call):
                # 文として呼ぶ。戻り値は使わないので、出力が無くてもよい（D-070）
                self._call(node.value, env, program, budget, depth)
            else:
                self._value(node.value, env, program, budget, depth)
            return

        if isinstance(node, ast.Assign):
            if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                raise ProgramError("代入は「名前 = 値」の形だけです",
                                   node.lineno, program.address)
            env[node.targets[0].id] = self._value(node.value, env, program,
                                                  budget, depth)
            return

        if isinstance(node, ast.If):
            branch = (node.body if self._truth(node.test, env, program, budget, depth)
                      else node.orelse)
            if branch:
                self._block(branch, env, program, budget, depth)
            return

        if isinstance(node, ast.For):
            self._loop(node, env, program, budget, depth)

    def _loop(self, node: ast.For, env: dict, program: Program,
              budget: list[int], depth: int) -> None:
        if not isinstance(node.target, ast.Name):
            raise ProgramError("for は「for 名前 in ...」の形だけです",
                               node.lineno, program.address)
        if node.orelse:
            raise ProgramError("for に else は付けられません",
                               node.lineno, program.address)

        items = self._value(node.iter, env, program, budget, depth)
        if isinstance(items, Record):
            # 一覧を返す実行要素をそのまま回せるように。返り値が一つで、それが
            # 並びなら、その中身を回す（`for 行 in 未処理一覧():` と書ける）。
            values = list(items)
            items = (values[0] if len(values) == 1 and isinstance(values[0], list)
                     else values)
        if items is None:
            items = []
        if not isinstance(items, (list, tuple)):
            raise ProgramError(
                f"繰り返せるものではありません: {type(items).__name__}"
                "（一覧を返す実行要素を使ってください）",
                node.lineno, program.address)

        self.control.enter(len(items) or 1)
        try:
            for index, item in enumerate(items):
                self.control.checkpoint()
                budget[0] -= 1
                if budget[0] < 0:
                    raise ProgramError(
                        f"繰り返しが上限（{program.limit}）を超えました。"
                        "@limit で増やせます", node.lineno, program.address)
                # 表の一行は辞書で来る。`行.日付` と書けるように包む。
                env[node.target.id] = Record(item) if isinstance(item, dict) else item
                self._block(node.body, env, program, budget, depth)
                self.control.advance(index + 1)
        finally:
            self.control.leave()

    # -- 式 -----------------------------------------------------------------

    def _truth(self, node: ast.expr, env: dict, program: Program,
               budget: list[int], depth: int) -> bool:
        return bool(self._value(node, env, program, budget, depth))

    def _value(self, node: ast.expr, env: dict, program: Program,
               budget: list[int], depth: int) -> Any:
        refusal = REFUSED.get(type(node))
        if refusal:
            raise ProgramError(refusal, node.lineno, program.address)
        if not isinstance(node, ALLOWED_EXPRESSIONS):
            raise ProgramError(f"ここでは使えない書き方です: {type(node).__name__}",
                               node.lineno, program.address)

        if isinstance(node, ast.Constant):
            return node.value

        if isinstance(node, ast.Name):
            if node.id not in env:
                known = "、".join(env) or "（まだ何もありません）"
                raise ProgramError(f"「{node.id}」がありません。あるのは: {known}",
                                   node.lineno, program.address)
            return env[node.id]

        if isinstance(node, ast.Attribute):
            owner = self._value(node.value, env, program, budget, depth)
            if isinstance(owner, Record):
                try:
                    return getattr(owner, node.attr)
                except ProgramError as exc:
                    raise ProgramError(str(exc), node.lineno, program.address) from None
            raise ProgramError(f"「.{node.attr}」を取り出せる値ではありません",
                               node.lineno, program.address)

        if isinstance(node, (ast.List, ast.Tuple)):
            return [self._value(item, env, program, budget, depth)
                    for item in node.elts]

        if isinstance(node, ast.JoinedStr):
            return "".join(self._value(part, env, program, budget, depth)
                           for part in node.values)

        if isinstance(node, ast.FormattedValue):
            value = self._value(node.value, env, program, budget, depth)
            fmt = None
            if node.format_spec is not None:
                fmt = self._value(node.format_spec, env, program, budget, depth)
            return as_text(value, fmt)

        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, ast.Not):
                raise ProgramError("使えるのは not だけです",
                                   node.lineno, program.address)
            return not self._truth(node.operand, env, program, budget, depth)

        if isinstance(node, ast.BoolOp):
            values = [self._truth(v, env, program, budget, depth)
                      for v in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)

        if isinstance(node, ast.Compare):
            left = self._value(node.left, env, program, budget, depth)
            for operator, right_node in zip(node.ops, node.comparators):
                compare = COMPARISONS.get(type(operator))
                if compare is None:
                    raise ProgramError(f"使えない比較です: {type(operator).__name__}",
                                       node.lineno, program.address)
                right = self._value(right_node, env, program, budget, depth)
                if not compare(left, right):
                    return False
                left = right
            return True

        result = self._call(node, env, program, budget, depth)
        if isinstance(result, NoOutput):
            # 値として使われる場所（代入・.属性・for・比較 …）で呼んだ
            raise ProgramError(result.refusal(), node.lineno, program.address)
        return result

    # -- 呼び出し -----------------------------------------------------------

    def _call(self, node: ast.Call, env: dict, program: Program,
              budget: list[int], depth: int) -> Any:
        if not isinstance(node.func, ast.Name):
            raise ProgramError(
                "呼べるのは直下の子だけです。名前 1 つで書いてください",
                node.lineno, program.address)
        name = node.func.id
        if node.args:
            raise ProgramError("引数は「名前=値」の形で書いてください",
                               node.lineno, program.address)

        target = program.callable_names.get(name)
        if target is None:
            known = "、".join(program.callable_names) or "（直下に何もありません）"
            raise ProgramError(
                f"「{name}」は直下にありません。呼べるのは: {known}\n"
                "  参照（.ref）を置くか、子プログラムを作ってください",
                node.lineno, program.address)

        inputs = {}
        for keyword in node.keywords:
            if keyword.arg is None:
                raise ProgramError("** は使えません", node.lineno, program.address)
            inputs[keyword.arg] = self._value(keyword.value, env, program,
                                              budget, depth)

        self.control.checkpoint()
        if isinstance(target, Program):
            return Record(self.run(target, inputs, _depth=depth + 1))

        assert isinstance(target, Ref)
        if target.kind == "missing":
            raise ProgramError(f"参照「{name}」の先が見つかりません: {target.shown}",
                               node.lineno, program.address)
        if target.kind == "program":
            child = self.workspace.program(target.target)
            if child is None:
                raise ProgramError(f"参照「{name}」の先を読めません",
                                   node.lineno, program.address)
            return Record(self.run(child, inputs, _depth=depth + 1))

        self.log(f"call   {name}  " + "  ".join(f"{k}={v}" for k, v in inputs.items()))
        outputs = self.run_element(Call(name, target.target, inputs))
        if declared_outputs(target.target) == []:
            return NoOutput(name)  # Action-only element（D-070）
        return Record(outputs or {})


__all__ = ["Aborted", "Call", "InputMissing", "Interpreter", "NoOutput", "ProgramError",
           "Record", "declared_outputs", "default_value"]
