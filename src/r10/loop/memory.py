"""記憶 — 知識の木・日誌・押した場所の絵。人は触らない（D-072）。

``memory/`` の中:

``tree.json``          知識の木。この会社が何をどういう決まりでやっているか。
                       書き直すのは夢（:mod:`r10.loop.dream`）だけ
``tree-history/``      書き直す前の木。間違った夢を巻き戻せるように
``journal/日付.jsonl``  日誌。依頼・一手・人の一言・結果が 1 行ずつ
``seen/``              押した場所の周りの絵と、何を押したか（``index.jsonl``）
``episodes/依頼/``      依頼ごとの画面（縮めた JPEG）。人が見返す用
``state.json``         最後に夢を見た時刻など

**木は丸ごと渡す。** 以前の r10 は木を 1 階層ずつ、先を見せずに降りた
（選ばせる判定器が一度に数個しか比べられなかったため、D-043）。それでは
モデルのアテンションに全体を見せられない。いまは全体を文にして渡し、
大きくなりすぎたら深いところの手順から省く。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

ROOT_ID = "root"
# 押した場所の絵を、誰が決めたか
TAUGHT = "人が教えた"  # 人がクリックで指した
CONFIRMED = "人が確かめた"  # モデルが探し、人が「合っている」と言った
# 木を文にしたときの上限（字）。これを超えたら深いところの手順から省く。
TREE_BUDGET = 6000


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


@dataclass
class Node:
    id: str
    title: str
    notes: list[str] = field(default_factory=list)  # 覚えていること
    how: list[str] = field(default_factory=list)  # やり方（手順）
    images: list[str] = field(default_factory=list)  # seen/ の絵
    children: list["Node"] = field(default_factory=list)

    @classmethod
    def of(cls, raw: Any) -> "Node | None":
        if not isinstance(raw, dict) or not raw.get("title"):
            return None
        kids = [n for n in (cls.of(c) for c in raw.get("children") or []) if n]
        return cls(id=str(raw.get("id") or new_id()), title=str(raw["title"]),
                   notes=[str(n) for n in raw.get("notes") or [] if str(n).strip()],
                   how=[str(h) for h in raw.get("how") or [] if str(h).strip()],
                   images=[str(i) for i in raw.get("images") or []], children=kids)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "title": self.title}
        if self.notes:
            out["notes"] = list(self.notes)
        if self.how:
            out["how"] = list(self.how)
        if self.images:
            out["images"] = list(self.images)
        if self.children:
            out["children"] = [c.as_json() for c in self.children]
        return out

    def walk(self, depth: int = 0) -> Iterable[tuple["Node", int]]:
        yield self, depth
        for child in self.children:
            yield from child.walk(depth + 1)

    def count(self) -> int:
        return sum(1 for _ in self.walk())


def new_id() -> str:
    return "n" + uuid.uuid4().hex[:6]


def empty_tree() -> Node:
    return Node(ROOT_ID, "この会社の仕事")


class Tree:
    """知識の木。``find``・``parent_of`` と、夢が使う書き換えだけを持つ。"""

    def __init__(self, root: Node | None = None):
        self.root = root or empty_tree()

    def find(self, node_id: str) -> Node | None:
        for node, _ in self.root.walk():
            if node.id == node_id:
                return node
        return None

    def parent_of(self, node_id: str) -> Node | None:
        for node, _ in self.root.walk():
            if any(c.id == node_id for c in node.children):
                return node
        return None

    def render(self, budget: int = TREE_BUDGET, *, ids: bool = False) -> str:
        """モデルに渡す文。入りきらなければ、深いところの手順から省く。"""
        for keep_how in (99, 2, 1, 0):
            text = self._render(keep_how, ids)
            if len(text) <= budget:
                return text
        return text[:budget] + "\n…（ここから先は省きました）"

    def _render(self, keep_how: int, ids: bool) -> str:
        lines: list[str] = []
        for node, depth in self.root.walk():
            pad = "  " * depth
            tag = f"[{node.id}] " if ids else ""
            lines.append(f"{pad}- {tag}{node.title}")
            for note in node.notes:
                lines.append(f"{pad}    ・{note}")
            if node.how and depth <= keep_how + 1:
                steps = " → ".join(node.how)
                lines.append(f"{pad}    やり方: {steps}")
        return "\n".join(lines)

    def as_json(self) -> dict[str, Any]:
        return {"version": 1, "root": self.root.as_json()}


class Memory:
    """``memory/`` フォルダ 1 つ。"""

    def __init__(self, folder: Path | str):
        self.folder = Path(folder)

    # -- 木 -----------------------------------------------------------------

    @property
    def tree_path(self) -> Path:
        return self.folder / "tree.json"

    def tree(self) -> Tree:
        try:
            raw = json.loads(self.tree_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return Tree()
        root = Node.of(raw.get("root") if isinstance(raw, dict) else None)
        return Tree(root)

    def save_tree(self, tree: Tree, *, why: str = "") -> None:
        """書き直す前の木を ``tree-history/`` に残してから書く。"""
        self.folder.mkdir(parents=True, exist_ok=True)
        if self.tree_path.exists():
            history = self.folder / "tree-history"
            history.mkdir(exist_ok=True)
            stamp = now().strftime("%Y%m%d-%H%M%S")
            (history / f"{stamp}.json").write_text(
                self.tree_path.read_text(encoding="utf-8"), encoding="utf-8")
        body = tree.as_json()
        if why:
            body["why"] = why
        body["at"] = now().isoformat()
        self.tree_path.write_text(json.dumps(body, ensure_ascii=False, indent=1),
                                  encoding="utf-8")

    def learn_procedure(self, name: str, steps: list[str], note: str = "") -> int:
        """教える時間で教わった手順を、名前を付けて木に入れる（夢を待たずに。D-074）。

        「教わった手順」の節の下に置く。同じ名前があれば、やり方を書き直す。
        """
        tree = self.tree()
        holder = next((c for c in tree.root.children if c.title == PROCEDURES), None)
        if holder is None:
            holder = Node(new_id(), PROCEDURES)
            tree.root.children.append(holder)
        node = next((c for c in holder.children if c.title == name), None)
        if node is None:
            node = Node(new_id(), name)
            holder.children.append(node)
        node.how = [_bare(step) for step in steps]
        if note and note not in node.notes:
            node.notes.append(note)
        self.save_tree(tree, why=f"教わった手順: {name}")
        return len(node.how)

    # -- 日誌 ---------------------------------------------------------------

    def journal_path(self, day: datetime | None = None) -> Path:
        return self.folder / "journal" / f"{(day or now()):%Y-%m-%d}.jsonl"

    def write(self, kind: str, **detail: Any) -> dict[str, Any]:
        entry = {"at": now().isoformat(), "kind": kind,
                 **{k: _plain(v) for k, v in detail.items() if v not in (None, "")}}
        path = self.journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def entries(self, since: datetime | None = None, limit: int = 0) -> list[dict[str, Any]]:
        folder = self.folder / "journal"
        out: list[dict[str, Any]] = []
        for path in sorted(folder.glob("*.jsonl")) if folder.exists() else []:
            if since and path.stem < f"{since:%Y-%m-%d}":
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                if since and str(entry.get("at", "")) <= since.isoformat():
                    continue
                out.append(entry)
        return out[-limit:] if limit else out

    # -- 状態 ---------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        try:
            raw = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def set_state(self, **values: Any) -> None:
        state = {**self.state(), **values}
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")

    def dreamed_at(self) -> datetime | None:
        try:
            return datetime.fromisoformat(str(self.state().get("dreamed_at")))
        except ValueError:
            return None

    # -- 押した場所の絵 -------------------------------------------------------

    def remember_spot(self, image, point: tuple[int, int], target: str, *,
                      origin: tuple[int, int] = (0, 0), errand: str = "",
                      by: str = TAUGHT, size: tuple[int, int] = (220, 120)) -> str:
        """押した点の周りを切り抜いて残す。返すのは ``seen/`` からの名前。

        **覚えるのは人が決めた場所だけ**（``by``: 人が教えた／人が確かめた）。
        モデルの「うまくいった」だけで覚えると、間違った場所が「前はこう見えた」
        として次から見せられる（2026-10-04、「Codex」の見出しの絵が 7 枚溜まった）。
        """
        folder = self.folder / "seen"
        folder.mkdir(parents=True, exist_ok=True)
        # 画面の外の点でも落ちないよう、点を画面の中に寄せてから切り抜く
        x = min(max(0, point[0] - origin[0]), image.width - 1)
        y = min(max(0, point[1] - origin[1]), image.height - 1)
        w, h = size
        box = (max(0, x - w // 2), max(0, y - h // 2),
               min(image.width, x + w // 2 + 1), min(image.height, y + h // 2 + 1))
        name = f"{now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}.png"
        image.crop(box).save(folder / name)
        with (folder / "index.jsonl").open("a", encoding="utf-8") as sink:
            sink.write(json.dumps({"at": now().isoformat(), "file": name, "target": target,
                                   "key": key_of(target), "point": list(point),
                                   "errand": errand, "by": by}, ensure_ascii=False) + "\n")
        return name

    def taught(self, limit: int = 8) -> list[dict[str, Any]]:
        """人が教えた・確かめた場所（新しい順、押すものの名前ごとに 1 つ）。"""
        index = self.folder / "seen" / "index.jsonl"
        if not index.exists():
            return []
        out: list[dict[str, Any]] = []
        keys: set[str] = set()
        for line in reversed(index.read_text(encoding="utf-8").splitlines()):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict) or entry.get("by") not in (TAUGHT, CONFIRMED):
                continue
            if entry.get("key") in keys or not entry.get("target"):
                continue
            keys.add(str(entry.get("key")))
            out.append(entry)
            if len(out) >= limit:
                break
        return out

    def spots_for(self, target: str, limit: int = 1) -> list[Path]:
        """同じものを前に押したときの絵（新しい順）。

        絵どうしの一致率は測らない。**何を押したか（言葉）**で引き、絵は
        モデルに「前はこう見えた」と見せるだけにする。
        """
        index = self.folder / "seen" / "index.jsonl"
        if not index.exists():
            return []
        wanted = key_of(target)
        found: list[Path] = []
        for line in reversed(index.read_text(encoding="utf-8").splitlines()):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("key") == wanted:
                path = self.folder / "seen" / str(entry.get("file"))
                if path.exists():
                    found.append(path)
            if len(found) >= limit:
                break
        return found

    def save_screen(self, image, errand: str, step: int, width: int = 960) -> str:
        folder = self.folder / "episodes" / errand
        folder.mkdir(parents=True, exist_ok=True)
        scale = width / max(image.width, 1)
        small = image.convert("RGB").resize((width, max(1, int(image.height * scale))))
        name = f"{step:02d}.jpg"
        small.save(folder / name, quality=70)
        return f"episodes/{errand}/{name}"


PROCEDURES = "教わった手順"
_STEP_NO = re.compile(r"^\d+\.\s*")


def _bare(step: str) -> str:
    """流れの 1 行から、番号と結果（「→ うまくいった」）を外した手順の言葉。"""
    return _STEP_NO.sub("", step.split(" → ")[0]).strip()


def key_of(target: str) -> str:
    """押すものの言葉を、引くための鍵にする（空白と記号の違いを無視する）。"""
    return re.sub(r"[\s　「」『』\"'()（）、。・]", "", target).lower()


def _plain(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return str(value)
