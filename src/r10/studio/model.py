"""ワークスペースの読み取り — 画面の下にあるのは、ただのフォルダとファイル。

r10 のドメイン構造は、データベースでも索引ファイルでもなく **Windows のフォルダ
そのもの**である。エクスプローラで開いて動かせば、それがそのまま構造の変更になる。

    programs/     業務ツリー。program.r10 を持つフォルダがプログラム
    elements/     システムツリー。element.yaml を持つフォルダが実行要素

判定はこれだけ:

    program.r10 がある   → プログラム。実行できる
    element.yaml がある  → 実行要素
    どちらも無い          → ただのグルーピング。実行できない

**規則は 1 本しかない: 呼べるのは自分の直下の子だけ。** 孫は見えないし、名前で
探しにも行かない。子プログラム（入れ子のフォルダ）でも、他所にある要素やプログラム
への参照（``.ref``）でも、扱いは同じ。だからフォルダを開けば、そのプログラムが
何を呼べるかが全部分かる。

参照は ``.ref``（中身 1 行のテキスト）だけ。``.lnk`` は**受け付けない**。
バイナリなので ChatGPT に渡しても中身が分からず、絶対パスを持つのでマシンを
越えると壊れ、人が直せない。エクスプローラで Alt+ドラッグして ``.lnk`` を
作ってしまっても、r10 はそれを見ない。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

PROGRAM_FILE = "program.r10"
ELEMENT_FILE = "element.yaml"
REF_SUFFIX = ".ref"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp")

# 同じ時刻に走るものの順番。小さいほど先。同値なら名前順。
# 日ごとに違う順序は持てない — 順序はプログラムの属性であって日の属性ではない、
# という設計判断。ある日は A→B、別の日は B→A、という状態を作らせない。
DEFAULT_ORDER = 100

# 中身が多すぎるフォルダは、その単位が仕事を抱えすぎている合図。
# 超えたら「分けなさい」と促す。禁止はしない。
FILE_BUDGET = 10

# 日本語の識別子を許しているので、単語文字だけでは足りない
_WORD = r"[^\W\d]\w*"
_CALL = re.compile(rf"(?<![.\w])({_WORD})\s*\(", re.UNICODE)
_META = re.compile(r"^@(\w+)\s+(.*)$")

NL = chr(10)
CR = chr(13)

WEEKDAYS = "月火水木金土日"
ILLEGAL_NAME = re.compile(r'[\\/:*?"<>|.]')


def check_name(name: str) -> str | None:
    """フォルダ名として使えるか。使えなければ理由を返す。

    ``.`` を禁じているのは、名前空間の区切りと衝突するため。
    """
    name = name.strip()
    if not name:
        return "名前が空です"
    if ILLEGAL_NAME.search(name):
        return r'\ / : * ? " < > | と . は使えません'
    if name.startswith("_"):
        return "先頭の _ は予約しています"
    return None


# ---------------------------------------------------------------------------
# 予定
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Schedule:
    """`毎日 09:00` `毎週 月 08:30` `毎月 末日 17:00` `手動` を解釈したもの。"""

    kind: str = "手動"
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
                return (when + timedelta(days=1)).day == 1
            return self.day is not None and when.day == self.day
        return False

    @property
    def scheduled(self) -> bool:
        return self.kind != "手動"


# ---------------------------------------------------------------------------
# 参照
# ---------------------------------------------------------------------------


@dataclass
class Ref:
    """直下に置かれた「これを呼べる」という宣言。

    ファイル名（拡張子を除いた部分）がそのままコード中の呼び名になる。同じ実体を
    別のプログラムから別の名前で呼んでもよい。
    """

    path: Path
    target: Path | None
    root: Path

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def kind(self) -> str:
        if self.target is None or not self.target.exists():
            return "missing"
        if (self.target / ELEMENT_FILE).exists():
            return "element"
        if (self.target / PROGRAM_FILE).exists():
            return "program"
        return "missing"

    @property
    def shown(self) -> str:
        if self.target is None:
            return "（参照先が読めません）"
        try:
            return str(self.target.relative_to(self.root)).replace("\\", "/")
        except ValueError:
            return str(self.target)


def read_ref(path: Path, root: Path) -> Ref:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return Ref(path, (root / line).resolve(), root)
    except OSError:
        pass
    return Ref(path, None, root)


def write_ref(folder: Path, name: str, target: Path, root: Path) -> Path:
    path = folder / f"{name}{REF_SUFFIX}"
    relative = str(target.resolve().relative_to(root.resolve())).replace("\\", "/")
    path.write_text(relative + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# プログラム
# ---------------------------------------------------------------------------


@dataclass
class Program:
    folder: Path
    root: Path
    title: str = ""
    description: str = ""
    schedule: Schedule = field(default_factory=Schedule)
    inputs: list[str] = field(default_factory=list)
    limit: int = 100
    order: int = DEFAULT_ORDER
    calls: list[str] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    children: list["Program"] = field(default_factory=list)

    @property
    def file(self) -> Path:
        return self.folder / PROGRAM_FILE

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def address(self) -> str:
        return str(self.folder.relative_to(self.root)).replace("\\", ".")

    @property
    def parent_path(self) -> str:
        rel = self.folder.parent.relative_to(self.root)
        return "" if str(rel) == "." else str(rel).replace("\\", " / ")

    @property
    def callable_names(self) -> dict[str, object]:
        """このプログラムから呼べるもの。直下の子だけ。"""
        names: dict[str, object] = {child.name: child for child in self.children}
        for ref in self.refs:
            names[ref.name] = ref
        return names

    @property
    def unresolved(self) -> list[str]:
        known = self.callable_names
        return [call for call in self.calls if call not in known]

    @property
    def unused(self) -> list[str]:
        return [name for name in self.callable_names if name not in self.calls]

    @property
    def entry_count(self) -> int:
        try:
            return len(list(self.folder.iterdir()))
        except OSError:
            return 0


def parse_program(folder: Path, root: Path) -> Program:
    """フォルダ 1 つをプログラムとして読む。

    メタをコメントではなく docstring に置いてあるのは、ファイルが 1 本で済み、
    かつ Python として構文解析できる形を保つため。
    """
    program = Program(folder=folder, root=root)
    try:
        text = program.file.read_text(encoding="utf-8")
    except OSError:
        program.title = folder.name
        return program

    doc = ""
    stripped = text.lstrip()
    for quote in ('"""', "'''"):
        if stripped.startswith(quote):
            end = stripped.find(quote, 3)
            if end != -1:
                doc = stripped[3:end]
            break

    body: list[str] = []
    for index, line in enumerate(doc.splitlines()):
        meta = _META.match(line.strip())
        if meta:
            key, value = meta.group(1), meta.group(2).strip()
            if key == "schedule":
                program.schedule = Schedule.parse(value)
            elif key == "input":
                program.inputs.append(value)
            elif key in ("limit", "order"):
                try:
                    setattr(program, key, int(value))
                except ValueError:
                    pass
            continue
        if index == 0 and line.strip():
            program.title = line.strip()
        elif line.strip():
            body.append(line.strip())
    program.description = " ".join(body)
    if not program.title:
        program.title = folder.name

    seen: list[str] = []
    for match in _CALL.finditer(text[len(doc) + 6:] if doc else text):
        call = match.group(1)
        if call not in seen and call not in ("if", "for", "while", "print"):
            seen.append(call)
    program.calls = seen

    for entry in sorted(folder.iterdir(), key=lambda p: p.name):
        if entry.is_dir() and (entry / PROGRAM_FILE).exists():
            program.children.append(parse_program(entry, root))
        elif entry.is_file() and entry.suffix.lower() == REF_SUFFIX:
            program.refs.append(read_ref(entry, root.parent))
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
        return str(self.folder.relative_to(self.root)).replace("\\", ".")

    @property
    def entry_count(self) -> int:
        try:
            return len([p for p in self.folder.iterdir() if p.is_file()])
        except OSError:
            return 0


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
    フォルダをコピーすれば設定ごと付いてくるし、索引を別に持つと、エクスプローラで
    フォルダを動かした瞬間に索引と実体がずれる。
    """
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    offset = len(text) - len(stripped)

    quote = next((q for q in QUOTES if stripped.startswith(q)), None)
    if quote is None:
        if value is None:
            return
        header = '"""' + path.parent.name + "\n\n@" + key + " " + value + '\n"""\n\n'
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
        last_meta = max((i for i, line in enumerate(out)
                         if _META.match(line.strip())), default=None)
        if last_meta is not None:
            insert_at = last_meta + 1
        else:
            insert_at = len(out)
            while insert_at > 0 and not out[insert_at - 1].strip():
                insert_at -= 1
        out.insert(insert_at, f"@{key} {value}")

    path.write_text(text[:offset] + quote + "\n".join(out) + trailing + stripped[end:],
                    encoding="utf-8")


def rename_calls(path: Path, old: str, new: str) -> int:
    """``program.r10`` の中の呼び出し名を付け替える。戻り値は置換数。

    呼べるのは直下の子だけなので、名前の変更が波及する先は**その親 1 つ**に
    閉じている。全ファイル検索は要らない。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    pattern = re.compile(r"(?<![.\w])" + re.escape(old) + r"(?=\s*\()")
    replaced, count = pattern.subn(new, text)
    if count:
        path.write_text(replaced, encoding="utf-8")
    return count


def slot_of(program: Program) -> str:
    return program.schedule.time or ""


def sort_key(program: Program) -> tuple:
    return (slot_of(program), program.order, program.name)


def reorder(shown: list[Program], moving: Program, delta: int) -> bool:
    """画面に並んでいる同時刻の組の中で、隣と入れ替える。

    書かれるのは 2 つの ``@order`` の交換だけ。順序はプログラムの属性なので、
    ここでの入れ替えは**全ての日に効く**。
    """
    same = sorted((p for p in shown if slot_of(p) == slot_of(moving)), key=sort_key)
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
            write_meta(program.file, "order", str(program.order))

    moving.order, other.order = other.order, moving.order
    write_meta(moving.file, "order", str(moving.order))
    write_meta(other.file, "order", str(other.order))
    return True


# ---------------------------------------------------------------------------
# ワークスペース
# ---------------------------------------------------------------------------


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
        workspace = cls(root=Path(root))
        workspace.reload()
        return workspace

    def reload(self) -> None:
        self.programs = []
        self.elements = []
        if self.programs_root.exists():
            self._scan_programs(self.programs_root)
        if self.elements_root.exists():
            for path in sorted(self.elements_root.rglob(ELEMENT_FILE)):
                self.elements.append(parse_element(path.parent, self.elements_root))

    def _scan_programs(self, folder: Path) -> None:
        for entry in sorted(folder.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            if (entry / PROGRAM_FILE).exists():
                program = parse_program(entry, self.programs_root)
                self._collect(program)
            else:
                self._scan_programs(entry)

    def _collect(self, program: Program) -> None:
        self.programs.append(program)
        for child in program.children:
            self._collect(child)

    # -- 逆引き -------------------------------------------------------------

    def element(self, address: str) -> Element | None:
        return next((e for e in self.elements if e.address == address), None)

    def program(self, folder: Path) -> Program | None:
        folder = folder.resolve()
        return next((p for p in self.programs if p.folder.resolve() == folder), None)

    def refs_to(self, target: Path) -> list[tuple[Program, Ref]]:
        """この実体を直下に置いているプログラム。改名や移動の影響範囲。"""
        target = target.resolve()
        out: list[tuple[Program, Ref]] = []
        for program in self.programs:
            for ref in program.refs:
                if ref.target is not None and ref.target.resolve() == target:
                    out.append((program, ref))
        return out

    def parent_of(self, program: Program) -> Program | None:
        return self.program(program.folder.parent)

    def unresolved_calls(self) -> list[tuple[Program, str]]:
        return [(p, call) for p in self.programs for call in p.unresolved]

    def broken_refs(self) -> list[tuple[Program, Ref]]:
        return [(p, r) for p in self.programs for r in p.refs if r.kind == "missing"]

    def unused_elements(self) -> list[Element]:
        used = {r.target.resolve() for _p, r in
                ((p, r) for p in self.programs for r in p.refs)
                if r.target is not None}
        return [e for e in self.elements if e.folder.resolve() not in used]

    def due_on(self, when: date) -> list[Program]:
        """その日に走るもの。時刻順、同時刻なら order 順、同値なら名前順。"""
        return sorted((p for p in self.programs if p.schedule.occurs_on(when)),
                      key=sort_key)

    # -- 構造の変更 ---------------------------------------------------------

    def rename(self, folder: Path, new_name: str) -> list[str]:
        """フォルダ名を変える。名前空間の変更でもあり、呼び名の変更でもある。

        書き換えるのは親の ``program.r10`` の呼び出しと、この実体を指している
        ``.ref`` だけ。呼べるのが直下の子に限られているので、影響はそこで閉じる。
        """
        folder = folder.resolve()
        old_name = folder.name
        problem = check_name(new_name)
        if problem:
            raise ValueError(problem)
        destination = folder.parent / new_name
        if destination.exists():
            raise ValueError(f"「{new_name}」は既にあります")

        notes: list[str] = []
        parent = self.program(folder.parent)
        if parent is not None:
            count = rename_calls(parent.file, old_name, new_name)
            if count:
                notes.append(f"{parent.name} の呼び出し {count} 箇所")

        holders = self.refs_to(folder)
        folder.rename(destination)
        for program, ref in holders:
            write_ref(ref.path.parent, ref.name, destination, self.root)
            notes.append(f"{program.name} の参照「{ref.name}」")

        self.reload()
        return notes

    def move(self, source: Path, into: Path) -> list[str]:
        """フォルダを別の親の下へ動かす。参照は追従させる。"""
        source = source.resolve()
        into = into.resolve()
        if into == source or into.is_relative_to(source):
            raise ValueError("自分の中へは動かせません")
        destination = into / source.name
        if destination.exists():
            raise ValueError(f"移動先に「{source.name}」が既にあります")

        notes: list[str] = []
        holders = self.refs_to(source)
        parent = self.program(source.parent)
        shutil.move(str(source), str(destination))
        if parent is not None and parent.folder.resolve() != into:
            notes.append(f"{parent.name} からは呼べなくなりました"
                         f"（呼びたければ .ref を置いてください）")
        for program, ref in holders:
            write_ref(ref.path.parent, ref.name, destination, self.root)
            notes.append(f"{program.name} の参照「{ref.name}」を追従")
        self.reload()
        return notes

    def copy(self, source: Path, into: Path) -> Path:
        """まるごと複製する。別物になるので参照は追従させない。"""
        source = source.resolve()
        destination = _free_name(into.resolve() / source.name)
        shutil.copytree(source, destination)
        self.reload()
        return destination

    def make_ref(self, target: Path, into: Path, name: str | None = None) -> Path:
        """「これを呼べる」という宣言を直下に置く。"""
        target = target.resolve()
        name = name or target.name
        path = _free_name(into.resolve() / f"{name}{REF_SUFFIX}")
        write_ref(path.parent, path.stem, target, self.root)
        self.reload()
        return path

    def make_group(self, into: Path, name: str) -> Path:
        problem = check_name(name)
        if problem:
            raise ValueError(problem)
        folder = into / name
        if folder.exists():
            raise ValueError(f"「{name}」は既にあります")
        folder.mkdir(parents=True)
        self.reload()
        return folder

    def make_item(self, into: Path, name: str, kind: str) -> Path:
        """空のフォルダではなく、**中身のあるもの**を作る。

        管理画面から新しく作れるのがグループ（ただのフォルダ）だけだと、
        最初の 1 ファイルを作る手段が無くなる。木の上で作ったものがすぐ開けて、
        すぐ ChatGPT の返事で置き換えられる状態にしておく。

        雛形は最小限にする。どうせ丸ごと置き換わるものに、覚えることを
        増やさない。
        """
        folder = self.make_group(into, name)
        target = folder / (PROGRAM_FILE if kind == "program" else ELEMENT_FILE)
        try:
            address = ".".join(folder.relative_to(self.elements_root).parts)
        except ValueError:
            address = name
        target.write_text(_seed(name, address, kind), encoding="utf-8")
        self.reload()
        return target

    def trash(self, path: Path) -> Path:
        """消さずに ``_trash/`` へ退ける。取り返しのつく操作にしておく。"""
        bin_folder = self.root / "_trash"
        bin_folder.mkdir(exist_ok=True)
        destination = _free_name(bin_folder / path.name)
        shutil.move(str(path), str(destination))
        self.reload()
        return destination


def _free_name(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(2, 100):
        candidate = path.with_name(f"{stem}のコピー{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise ValueError("名前が決められません")


def agenda(workspace: Workspace, start: date, days: int) -> list[tuple[date, list[Program]]]:
    return [(start + timedelta(days=offset),
             workspace.due_on(start + timedelta(days=offset)))
            for offset in range(days)]


# 新しく作ったプログラムの説明欄に入れておく雛形。**説明ではない。**
PLACEHOLDER = "（何をするプログラムか、1 行で）"


def _seed(name: str, address: str, kind: str) -> str:
    """新しく作ったものの中身。**そのまま実行できる必要はない** — 出発点。"""
    if kind == "program":
        return (
            f'"""{name}' + NL + NL
            + PLACEHOLDER + NL + NL
            + "@schedule 手動" + NL
            + '"""' + NL + NL
        )
    # 実行要素の name は、フォルダの位置がそのまま使える
    return (
        "# ChatGPT が出した element.yaml で、丸ごと置き換えて使う。" + NL
        + "# エディタの「ChatGPT の返事を貼る」で置き換わる。" + NL
        + f"name: {address}" + NL
        + f"title: {name}" + NL
        + "steps: []" + NL
    )


FENCE = "```"


def strip_fence(text: str) -> str:
    """チャットからコピーした文字列を、ファイルに書ける形にする。

    「コピー」ボタンは中身だけをくれるが、手で選択すると柵ごと付いてくる。
    どちらで来ても同じ結果になるようにしておく。
    """
    lines = text.replace(CR + NL, NL).split(NL)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[0].lstrip().startswith(FENCE):
        lines.pop(0)
        if lines and lines[-1].strip().startswith(FENCE):
            lines.pop()
    return NL.join(lines) + NL
