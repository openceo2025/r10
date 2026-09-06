"""ワークスペースの読み取り — 画面の下にあるのは、ただのフォルダとファイル。

r10 のドメイン構造は、データベースでも索引ファイルでもなく **Windows のフォルダ
そのもの**である。エクスプローラで開いて動かせば、それがそのまま構造の変更になる。
この方針の代償は、名前の一意性やリンクの整合を機械が保証できないこと。得るものは、
人間が慣れた道具で全部いじれることと、壊れたときに手で直せること。

    programs/      業務ツリー。1 プログラム = 1 ファイル (.r10)
    elements/      システムツリー。1 実行要素 = 1 フォルダ（画像部品も同居）

プログラムがファイルで実行要素がフォルダなのは、実行要素だけが画像部品を抱えるから。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

PROGRAM_SUFFIX = ".r10"
# 同じ時刻に走るものの順番。小さいほど先。同値なら名前順。
# 日ごとに違う順序は持てない — 順序はプログラムの属性であって日の属性ではない、
# という設計判断。ある日は A→B、別の日は B→A、という状態を作らせない。
DEFAULT_ORDER = 100
ELEMENT_FILE = "element.yaml"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp")
LINK_SUFFIX = ".lnk"

# 日本語の識別子を許しているので、単語文字だけでは足りない
_WORD = r"[^\W\d]\w*"
_CALL = re.compile(rf"({_WORD}(?:\.{_WORD})+)\s*\(", re.UNICODE)
_META = re.compile(r"^@(\w+)\s+(.*)$")

WEEKDAYS = "月火水木金土日"


# ---------------------------------------------------------------------------
# 予定
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Schedule:
    """`毎日 09:00` `毎週 月 08:30` `毎月 末日 17:00` `手動` を解釈したもの。"""

    kind: str = "手動"  # 毎日 / 毎週 / 毎月 / 手動
    weekday: int | None = None  # 0=月
    day: int | None = None  # 1..31、末日は -1
    time: str = ""
    raw: str = "手動"

    @classmethod
    def parse(cls, text: str | None) -> "Schedule":
        raw = (text or "手動").strip()
        parts = raw.split()
        if not parts or parts[0] == "手動":
            return cls(raw=raw or "手動")
        kind = parts[0]
        clock = parts[-1] if ":" in parts[-1] else ""
        if kind == "毎日":
            return cls("毎日", time=clock, raw=raw)
        if kind == "毎週":
            weekday = None
            for token in parts[1:]:
                if token and token[0] in WEEKDAYS:
                    weekday = WEEKDAYS.index(token[0])
                    break
            return cls("毎週", weekday=weekday, time=clock, raw=raw)
        if kind == "毎月":
            day = None
            for token in parts[1:]:
                if "末" in token:
                    day = -1
                    break
                digits = "".join(c for c in token if c.isdigit())
                if digits:
                    day = int(digits)
                    break
            return cls("毎月", day=day, time=clock, raw=raw)
        return cls(raw=raw)

    def occurs_on(self, when: date) -> bool:
        if self.kind == "毎日":
            return True
        if self.kind == "毎週":
            return self.weekday is not None and when.weekday() == self.weekday
        if self.kind == "毎月":
            if self.day == -1:
                nxt = when + timedelta(days=1)
                return nxt.day == 1
            return self.day is not None and when.day == self.day
        return False

    @property
    def scheduled(self) -> bool:
        return self.kind != "手動"


# ---------------------------------------------------------------------------
# プログラム（上位層）
# ---------------------------------------------------------------------------


@dataclass
class Program:
    path: Path
    root: Path
    title: str = ""
    description: str = ""
    schedule: Schedule = field(default_factory=Schedule)
    inputs: list[str] = field(default_factory=list)
    limit: int = 100
    order: int = DEFAULT_ORDER
    calls: list[str] = field(default_factory=list)
    is_link: bool = False
    target: Path | None = None

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def domain(self) -> str:
        rel = self.path.parent.relative_to(self.root)
        return "" if str(rel) == "." else str(rel).replace("\\", " / ")

    @property
    def address(self) -> str:
        rel = self.path.relative_to(self.root).with_suffix("")
        return str(rel).replace("\\", ".")


def parse_program(path: Path, root: Path) -> Program:
    """`.r10` の先頭 docstring からメタ情報を、本文から呼び出し先を拾う。

    メタをコメントではなく docstring に置いてあるのは、ファイルが 1 本で済み、
    かつ Python として構文解析できる形を保つため。ChatGPT にはファイルを丸ごと
    渡すので、説明と予定と本文が同じ場所にある方が扱いやすい。
    """
    program = Program(path=path, root=root)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return program

    doc = ""
    stripped = text.lstrip()
    for quote in ('"""', "'''"):
        if stripped.startswith(quote):
            end = stripped.find(quote, 3)
            if end != -1:
                doc = stripped[3:end]
            break

    lines = [line.rstrip() for line in doc.splitlines()]
    body: list[str] = []
    for i, line in enumerate(lines):
        meta = _META.match(line.strip())
        if meta:
            key, value = meta.group(1), meta.group(2).strip()
            if key == "schedule":
                program.schedule = Schedule.parse(value)
            elif key == "input":
                program.inputs.append(value)
            elif key == "limit":
                try:
                    program.limit = int(value)
                except ValueError:
                    pass
            elif key == "order":
                try:
                    program.order = int(value)
                except ValueError:
                    pass
            continue
        if i == 0 and line.strip():
            program.title = line.strip()
        elif line.strip():
            body.append(line.strip())
    program.description = " ".join(body)
    if not program.title:
        program.title = path.stem

    seen: list[str] = []
    for match in _CALL.finditer(text):
        call = match.group(1)
        if call not in seen:
            seen.append(call)
    program.calls = seen
    return program


# ---------------------------------------------------------------------------
# 実行要素
# ---------------------------------------------------------------------------


@dataclass
class Element:
    folder: Path
    root: Path
    title: str = ""
    description: str = ""
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    steps: int = 0
    parts: list[Path] = field(default_factory=list)

    @property
    def file(self) -> Path:
        return self.folder / ELEMENT_FILE

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def address(self) -> str:
        rel = self.folder.relative_to(self.root)
        return str(rel).replace("\\", ".")

    @property
    def file_count(self) -> int:
        return len([p for p in self.folder.iterdir() if p.is_file()])


def parse_element(folder: Path, root: Path) -> Element:
    element = Element(folder=folder, root=root)
    element.parts = sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )
    try:
        import yaml

        data = yaml.safe_load(element.file.read_text(encoding="utf-8")) or {}
    except Exception:
        element.title = folder.name
        return element
    element.title = str(data.get("title") or data.get("name") or folder.name)
    element.description = str(data.get("description") or "").strip()
    element.inputs = list((data.get("inputs") or {}).keys())
    element.outputs = list((data.get("outputs") or {}).keys())
    element.steps = len(data.get("steps") or [])
    return element


# ---------------------------------------------------------------------------
# 書き戻し
# ---------------------------------------------------------------------------

QUOTES = ('"""', "'''")


def write_meta(path: Path, key: str, value: str | None) -> None:
    """先頭 docstring の ``@key`` を書き換える。無ければ足す。``None`` で消す。

    予定も順序も、索引ファイルではなく**その単位のファイルそのもの**に書く。
    フォルダをコピーすれば設定ごと付いてくるし、ChatGPT に渡すときも 1 ファイル
    で完結する。索引を別に持つと、エクスプローラでフォルダを動かした瞬間に
    索引と実体がずれる — そしてこの木は、人が Windows 上で動かすものである。
    """
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    offset = len(text) - len(stripped)

    quote = next((q for q in QUOTES if stripped.startswith(q)), None)
    if quote is None:
        if value is None:
            return
        header = '"""' + path.stem + "\n\n@" + key + " " + value + '\n"""\n\n'
        path.write_text(header + text, encoding="utf-8")
        return

    end = stripped.find(quote, len(quote))
    if end == -1:
        return
    body = stripped[len(quote):end]
    trailing = "\n" if body.endswith("\n") else ""
    lines = body.splitlines()

    pattern = re.compile(r"^\s*@" + re.escape(key) + r"\b")
    out: list[str] = []
    replaced = False
    for line in lines:
        if pattern.match(line):
            if value is not None and not replaced:
                out.append(f"@{key} {value}")
                replaced = True
            continue
        out.append(line)

    if value is not None and not replaced:
        # 他の @行 の直後に置く。無ければ本文の末尾（空行の前）。
        last_meta = max((i for i, line in enumerate(out)
                         if _META.match(line.strip())), default=None)
        if last_meta is not None:
            insert_at = last_meta + 1
        else:
            insert_at = len(out)
            while insert_at > 0 and not out[insert_at - 1].strip():
                insert_at -= 1
        out.insert(insert_at, f"@{key} {value}")

    rebuilt = "\n".join(out) + trailing
    path.write_text(text[:offset] + quote + rebuilt + stripped[end:],
                    encoding="utf-8")


def slot_of(program: "Program") -> str:
    """同じ時刻に走るものをまとめる鍵。順序の入れ替えはこの中でだけ意味を持つ。"""
    return program.schedule.time or ""


def sort_key(program: "Program") -> tuple:
    return (slot_of(program), program.order, program.name)


def reorder(shown: list["Program"], moving: "Program", delta: int) -> bool:
    """画面に並んでいる同時刻の組の中で、隣と入れ替える。

    書かれるのは 2 つの ``@order`` の交換だけ。順序はプログラムの属性なので、
    ここでの入れ替えは**全ての日に効く**。まだ差が無い（既定値のまま）組は、
    先に連番を振ってから交換する。
    """
    same = sorted((p for p in shown if slot_of(p) == slot_of(moving)),
                  key=sort_key)
    if moving not in same:
        return False
    index = same.index(moving)
    target = index + delta
    if not 0 <= target < len(same):
        return False
    other = same[target]

    if moving.order == other.order:
        for position, program in enumerate(same, start=1):
            program.order = position * 10
            write_meta(program.path, "order", str(program.order))

    moving.order, other.order = other.order, moving.order
    write_meta(moving.path, "order", str(moving.order))
    write_meta(other.path, "order", str(other.order))
    return True


# ---------------------------------------------------------------------------
# ワークスペース
# ---------------------------------------------------------------------------


def resolve_link(path: Path) -> Path | None:
    """Windows のショートカットを辿る。流用はこれで代用する、という設計。"""
    try:
        import win32com.client  # type: ignore

        shell = win32com.client.Dispatch("WScript.Shell")
        target = shell.CreateShortCut(str(path)).Targetpath
        return Path(target) if target else None
    except Exception:
        return None


@dataclass
class Workspace:
    root: Path
    programs: list[Program] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)

    @property
    def programs_root(self) -> Path:
        return self.root / "programs"

    @property
    def elements_root(self) -> Path:
        return self.root / "elements"

    @classmethod
    def load(cls, root: Path | str) -> "Workspace":
        root = Path(root)
        workspace = cls(root=root)
        workspace.reload()
        return workspace

    def reload(self) -> None:
        self.programs = []
        self.elements = []
        if self.programs_root.exists():
            for path in sorted(self.programs_root.rglob(f"*{PROGRAM_SUFFIX}")):
                self.programs.append(parse_program(path, self.programs_root))
            for path in sorted(self.programs_root.rglob(f"*{LINK_SUFFIX}")):
                target = resolve_link(path)
                program = Program(path=path, root=self.programs_root,
                                  title=path.stem, is_link=True, target=target)
                if target and target.exists() and target.suffix == PROGRAM_SUFFIX:
                    real = parse_program(target, self.programs_root)
                    program.description = real.description
                    program.schedule = real.schedule
                    program.calls = real.calls
                self.programs.append(program)
        if self.elements_root.exists():
            for path in sorted(self.elements_root.rglob(ELEMENT_FILE)):
                self.elements.append(parse_element(path.parent, self.elements_root))

    # -- 逆引き -------------------------------------------------------------

    def element(self, address: str) -> Element | None:
        for element in self.elements:
            if element.address == address:
                return element
        return None

    def callers_of(self, address: str) -> list[Program]:
        """この実行要素を呼んでいるプログラム。

        要素は全て共有される前提なので、直す前にこれが見えないと触れない。
        """
        return [p for p in self.programs if address in p.calls]

    def unresolved_calls(self) -> list[tuple[Program, str]]:
        known = {e.address for e in self.elements}
        out: list[tuple[Program, str]] = []
        for program in self.programs:
            for call in program.calls:
                if call not in known:
                    out.append((program, call))
        return out

    def unused_elements(self) -> list[Element]:
        used = {c for p in self.programs for c in p.calls}
        return [e for e in self.elements if e.address not in used]

    def due_on(self, when: date) -> list[Program]:
        """その日に走るもの。時刻順、同時刻なら order 順、同値なら名前順。"""
        return sorted((p for p in self.programs if p.schedule.occurs_on(when)),
                      key=sort_key)

    def programs_under(self, folder: Path) -> list[Program]:
        """フォルダ配下の全プログラム。どの階層でも実行できる、の実体。"""
        folder = folder.resolve()
        out = []
        for program in self.programs:
            try:
                program.path.resolve().relative_to(folder)
            except ValueError:
                continue
            out.append(program)
        return out


def agenda(workspace: Workspace, start: date, days: int) -> list[tuple[date, list[Program]]]:
    """日付が土日も含めて連続で並ぶ表。予定タブの中身。"""
    out: list[tuple[date, list[Program]]] = []
    for offset in range(days):
        when = start + timedelta(days=offset)
        out.append((when, workspace.due_on(when)))
    return out


def iter_tree(folder: Path, suffixes: Iterable[str]) -> list[Path]:
    keep = tuple(suffixes)
    entries = sorted(folder.iterdir(), key=lambda p: (p.is_file(), p.name))
    return [p for p in entries if p.is_dir() or p.suffix.lower() in keep]
