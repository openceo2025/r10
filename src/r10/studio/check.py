"""保存したものを、その場で検査する。

ChatGPT との往復では、往復の回数がそのまま待ち時間になる。書式の誤りや
呼べない名前は、チャットに戻る前にエディタで分かった方がいい。ここは
その 1 往復を減らすためだけにある。

**実行はしない。** 画面を見ないで分かることだけを言う。動くかどうかは
動かしてみるまで分からない、という立場は変えない。
"""

from __future__ import annotations

import ast
from pathlib import Path

from r10.studio.model import ELEMENT_FILE, PROGRAM_FILE, Workspace

LIMIT = 12  # これ以上並べても読まない


def check_file(path: Path, workspace: Workspace) -> list[str]:
    path = Path(path)
    if path.name == ELEMENT_FILE:
        return _element(path)[:LIMIT]
    if path.name == PROGRAM_FILE:
        return _program(path, workspace)[:LIMIT]
    return []


def _element(path: Path) -> list[str]:
    from r10.engine import ScenarioError, load_scenario, validate

    try:
        scenario = load_scenario(path)
    except ScenarioError as exc:
        return [f"✗ 読めません: {exc}"]
    except Exception as exc:  # YAML そのものが壊れている
        return [f"✗ YAML として読めません: {exc}"]
    problems = [str(d).strip() for d in validate(scenario)]

    # 指定した OCR がこの PC で使えるか。書いた時点で分かれば、走らせて
    # ログインまで済ませてから止まる、を避けられる（D-041）。
    engine = scenario.options.get("ocr")
    if engine:
        from r10 import ocr as ocr_module

        try:
            ocr_module.select(str(engine))
        except ocr_module.OcrUnavailable as exc:
            first, *_ = ocr_module.explain_unavailable(str(engine), str(exc)).splitlines()
            problems.append(f"! {first}（走らせると止まります）")
    return problems


def _program(path: Path, workspace: Workspace) -> list[str]:
    from r10.program import REFUSED

    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"✗ 読めません: {exc}"]

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"✗ {exc.lineno} 行目: {exc.msg}"]

    out: list[str] = []
    for node in ast.walk(tree):
        refusal = REFUSED.get(type(node))
        if refusal:
            line = getattr(node, "lineno", "?")
            out.append(f"✗ {line} 行目: {refusal}")

    program = workspace.program(path.parent)
    if program is not None:
        known = "、".join(program.callable_names) or "（何もありません）"
        for name in program.unresolved:
            out.append(
                f"✗ 「{name}」は直下にありません。呼べるのは: {known}"
                "  → 参照（.ref）を置くか、子プログラムを作ってください"
            )
        out.extend(_uses_of_nothing(tree, program))
    return out


def _uses_of_nothing(tree: ast.AST, program) -> list[str]:
    """出力の無い実行要素（Action-only element）の戻り値を使っている所（D-070）。

    ``窓を最大化する()`` と文として呼ぶのはよい。``結果 = 窓を最大化する()`` や
    ``窓を最大化する().状態`` は、走らせる前にここで止める。
    """
    from r10.program import NoOutput, declared_outputs

    silent: set[str] = set()
    for name, thing in program.callable_names.items():
        target = getattr(thing, "target", None)
        if getattr(thing, "kind", "") == "element" and target is not None \
                and declared_outputs(target) == []:
            silent.add(name)
    if not silent:
        return []
    alone = {id(node.value) for node in ast.walk(tree)
             if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)}
    out: list[str] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in silent and id(node) not in alone):
            message = NoOutput(node.func.id).refusal().replace("\n", " ")
            out.append(f"✗ {node.lineno} 行目: {message}")
    return out
